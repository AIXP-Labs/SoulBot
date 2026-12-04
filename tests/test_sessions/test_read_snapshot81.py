"""Public SQLite Session read snapshots; disposable databases, no models/network."""
from __future__ import annotations

import asyncio
import logging
import sqlite3

from fastapi import FastAPI
import httpx
import pytest

from soulbot.agents import BaseAgent
from soulbot.events import Content, Event, EventActions, Part
from soulbot.runners import Runner
from soulbot.runs import SessionRunManager, SQLiteRunStore
from soulbot.server.app_state import ServerRuntime
from soulbot.server.routes.sessions import create_session_router
from soulbot.sessions import DatabaseSessionService


def event(label, *, timestamp=None):
    values = {} if timestamp is None else {'timestamp': timestamp}
    return Event(author='Agent', content=Content(parts=[Part(text=label)]),
                 actions=EventActions(state_delta={label: True}), **values)


def texts(session):
    return [part.text for item in session.events for part in item.content.parts]


class ConnectionView:
    def __init__(self, db, *, before_events=None, release_events=None,
                 before_close=None, release_close=None, fail_events=False):
        self.db = db
        self.before_events = before_events
        self.release_events = release_events
        self.before_close = before_close
        self.release_close = release_close
        self.fail_events = fail_events
        self.event_selects = 0
        self.closed = False

    def __getattr__(self, name):
        return getattr(self.db, name)

    async def execute(self, sql, *args):
        if 'SELECT data FROM events' in sql:
            self.event_selects += 1
            if self.before_events:
                self.before_events.set()
            if self.release_events:
                await self.release_events.wait()
            if self.fail_events:
                raise sqlite3.OperationalError('synthetic events read failure')
        return await self.db.execute(sql, *args)

    async def close(self):
        if self.before_close:
            self.before_close.set()
        if self.release_close:
            await self.release_close.wait()
        await self.db.close()
        self.closed = True


async def seeded(tmp_path):
    writer = DatabaseSessionService(str(tmp_path / 'sessions.db'))
    reader = DatabaseSessionService(writer.db_path)
    old = await writer.create_session('App', 'user', agent_name='Agent', session_id='same',
        state={'generation': 'old'}, title='old title')
    await writer.append_event(old, event('old_event'))
    await reader.get_session_metadata('App', 'user', 'same')
    return writer, reader, old


def instrument(reader, monkeypatch, **kwargs):
    original = reader._get_db
    opened = []

    async def get_db():
        view = ConnectionView(await original(), **kwargs)
        opened.append(view)
        return view

    monkeypatch.setattr(reader, '_get_db', get_db)
    return opened


class NeverAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        raise AssertionError('Read-only GET must not execute an Agent/model')
        yield  # pragma: no cover


@pytest.mark.parametrize('transport', ['service', 'asgi'])
@pytest.mark.parametrize('change', ['stable', 'append', 'recreate'])
async def test_metadata_and_events_are_one_committed_snapshot(tmp_path, monkeypatch, transport, change):
    writer, reader, old = await seeded(tmp_path)
    reached, release = asyncio.Event(), asyncio.Event()
    opened = instrument(reader, monkeypatch, before_events=reached, release_events=release)
    manager = client = None
    if transport == 'service':
        pending = asyncio.create_task(reader.get_session('App', 'user', 'same'))
    else:
        store = SQLiteRunStore(tmp_path / 'runs.db')
        manager = SessionRunManager(store, enable_heartbeat=False)
        agent = NeverAgent(name='Agent', engine_backend=None)
        runner = Runner(agent=agent, app_name='App', session_service=reader)
        runtime = ServerRuntime(agents_dir=None, loader=None, session_service=reader, cli_name='App',
            loaded_agents={'Agent': agent}, runners={'Agent': runner}, bus=None, cmd_executor=None,
            history_service=None, run_manager=manager, runner_factory=Runner, startup_scan_done=True)
        app = FastAPI()
        app.include_router(create_session_router(runtime=runtime, max_message_parts=20,
            max_message_bytes=10000, max_stream_queue=20, logger=logging.getLogger('snapshot81')))
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://fixture')
        pending = asyncio.create_task(client.get('/apps/Agent/users/user/sessions/same'))
    try:
        await asyncio.wait_for(reached.wait(), 5)
        if change == 'append':
            await asyncio.wait_for(writer.append_event(old, event('new_event')), 5)
        elif change == 'recreate':
            await asyncio.wait_for(writer.delete_session('App', 'user', 'same'), 5)
            new = await writer.create_session('App', 'user', agent_name='Agent', session_id='same',
                state={'generation': 'new'}, title='new title')
            assert new.lifecycle_id != old.lifecycle_id
            await asyncio.wait_for(writer.append_event(new, event('new_event')), 5)
        release.set()
        observed = await asyncio.wait_for(pending, 5)
        # The row was already fetched before the public writer changed it;
        # this read must keep the complete old aggregate, not mix generations.
        if transport == 'service':
            assert observed.lifecycle_id == old.lifecycle_id
            assert observed.title == 'old title'
            assert observed.state.to_dict() == {'generation': 'old', 'old_event': True}
            assert texts(observed) == ['old_event']
        else:
            assert observed.status_code == 200
            body = observed.json()
            assert body['title'] == 'old title'
            assert body['state'] == {'generation': 'old', 'old_event': True}
            assert [part['text'] for item in body['events'] for part in item['content']['parts']] == ['old_event']
        latest = await writer.get_session('App', 'user', 'same')
        assert texts(latest) == (['old_event', 'new_event'] if change == 'append'
                                  else ['new_event'] if change == 'recreate' else ['old_event'])
        assert opened and all(view.closed for view in opened)
    finally:
        release.set()
        await asyncio.gather(pending, return_exceptions=True)
        if client:
            await client.aclose()
            await manager.shutdown()
            await store.close()


async def test_metadata_only_does_not_query_events_and_returns_original_dto(tmp_path, monkeypatch):
    _, reader, old = await seeded(tmp_path)
    opened = instrument(reader, monkeypatch, fail_events=True)
    observed = await reader.get_session_metadata('App', 'user', 'same', agent_name='Agent')
    assert observed.lifecycle_id == old.lifecycle_id and observed.title == old.title
    assert observed.state.to_dict() == old.state.to_dict() and observed.events == []
    assert opened[0].event_selects == 0 and opened[0].closed


@pytest.mark.parametrize(('app', 'user', 'sid', 'agent'), [
    ('Other', 'user', 'same', None), ('App', 'other', 'same', None),
    ('App', 'user', 'missing', None), ('App', 'user', 'same', 'Other'),
])
async def test_missing_or_filtered_session_never_reads_another_scopes_events(tmp_path, monkeypatch, app, user, sid, agent):
    _, reader, _ = await seeded(tmp_path)
    opened = instrument(reader, monkeypatch, fail_events=True)
    assert await reader.get_session(app, user, sid, agent_name=agent) is None
    assert opened[0].closed and opened[0].event_selects == 0


async def test_same_timestamp_insertion_order_and_snapshot_copies_are_unchanged(tmp_path):
    service = DatabaseSessionService(str(tmp_path / 'ordered.db'))
    session = await service.create_session('App', 'u', agent_name='Agent', session_id='same')
    for label in ['z', 'a', 'm']:
        await service.append_event(session, event(label, timestamp=100))
    observed = await service.get_session('App', 'u', 'same', agent_name='Agent')
    assert texts(observed) == ['z', 'a', 'm']
    observed.state['only_copy'] = True
    observed.events[0].content.parts[0].text = 'mutated_copy'
    fresh = await service.get_session('App', 'u', 'same')
    assert texts(fresh) == ['z', 'a', 'm'] and 'only_copy' not in fresh.state


@pytest.mark.parametrize('repeat_cancel', [False, True])
async def test_cancelled_snapshot_drains_close_before_return_and_writers_remain_usable(tmp_path, monkeypatch, repeat_cancel):
    writer, reader, old = await seeded(tmp_path)
    reached, release_events, closing, release_close = (asyncio.Event() for _ in range(4))
    opened = instrument(reader, monkeypatch, before_events=reached, release_events=release_events,
                        before_close=closing, release_close=release_close)
    reading = asyncio.create_task(reader.get_session('App', 'user', 'same'))
    try:
        await asyncio.wait_for(reached.wait(), 5)
        reading.cancel()
        await asyncio.wait_for(closing.wait(), 5)
        if repeat_cancel:
            reading.cancel()
            await asyncio.sleep(0)
            reading.cancel()
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(reading), .05)
        # A snapshot reader does not acquire a whole Session/Runner writer lock.
        await asyncio.wait_for(writer.append_event(old, event('during_close')), 5)
    finally:
        release_events.set()
        release_close.set()
    with pytest.raises(asyncio.CancelledError):
        await reading
    assert opened[0].closed
    assert texts(await writer.get_session('App', 'user', 'same')) == ['old_event', 'during_close']


async def test_failed_event_read_closes_snapshot_and_preserves_database(tmp_path, monkeypatch):
    writer, reader, old = await seeded(tmp_path)
    opened = instrument(reader, monkeypatch, fail_events=True)
    with pytest.raises(sqlite3.OperationalError, match='synthetic events read failure'):
        await reader.get_session('App', 'user', 'same')
    assert opened[0].closed
    await writer.append_event(old, event('after_error'))
    current = await writer.get_session('App', 'user', 'same')
    assert current.lifecycle_id == old.lifecycle_id
    assert texts(current) == ['old_event', 'after_error']
