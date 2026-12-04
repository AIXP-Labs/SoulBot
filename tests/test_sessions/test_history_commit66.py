"""History commits share Session lifetime admission; no models or network."""
from __future__ import annotations
from contextlib import closing

import asyncio
import json
import os
import sys
import textwrap

import pytest

from soulbot.agents import BaseAgent
from soulbot.cli import _build_schedule_pipeline
from soulbot.events import Content, Event, Part
from soulbot.history.sqlite_history_service import SqliteChatHistoryService
from soulbot.runners import Runner
from soulbot.sessions import DatabaseSessionService


_CHILD = '''
import asyncio, json, logging, sys
from pathlib import Path
import httpx
from fastapi import FastAPI
from soulbot.agents import LlmAgent
from soulbot.history.sqlite_history_service import SqliteChatHistoryService
from soulbot.models.acp_llm import ACPLlm
from soulbot.runners import Runner
from soulbot.runs import SQLiteRunStore, SessionRunManager
from soulbot.server.app_state import ServerRuntime
from soulbot.server.routes.sessions import create_session_router
from soulbot.sessions import DatabaseSessionService

async def main():
    task = Path(sys.argv[1])
    svc = DatabaseSessionService(str(task / 'sessions.db'))
    history = SqliteChatHistoryService(str(task / 'history.db'))
    store = SQLiteRunStore(task / 'runs.db')
    manager = SessionRunManager(store, enable_heartbeat=False)
    agent = LlmAgent(name='Agent', model='', engine_backend=None)
    runner = Runner(agent=agent, app_name='App', session_service=svc, history_service=history)
    runtime = ServerRuntime(agents_dir=None, loader=None, session_service=svc, cli_name='App',
        loaded_agents={'Agent':agent}, runners={'Agent':runner}, bus=None, cmd_executor=None,
        history_service=history, run_manager=manager, runner_factory=Runner, startup_scan_done=True)
    ACPLlm.set_provider_session_store(None)
    app = FastAPI()
    app.include_router(create_session_router(runtime=runtime, max_message_parts=20,
        max_message_bytes=100000, max_stream_queue=100, logger=logging.getLogger('test66')))
    await manager.start()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://fixture') as client:
            (task / 'child_ready').write_text('ready')
            response = await client.delete('/apps/Agent/users/u/sessions/same')
            result = {'delete_status':response.status_code, 'receipt':response.json()}
            if response.status_code == 200:
                response = await client.post('/apps/Agent/users/u/sessions', json={'session_id':'same'})
                assert response.status_code == 200, response.text
                current = await svc.get_session('App','u','same')
                result['generation'] = current.lifecycle_id
                result['history_rows'] = len(await history.get_session_history('same',user_id='u'))
    finally:
        await manager.shutdown()
        await store.close()
    print('RESULT66=' + json.dumps(result))
asyncio.run(main())
'''


async def _wait_file(path):
    async with asyncio.timeout(15):
        while not path.exists():
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_cli_history_commit_blocks_cross_process_delete_then_is_cleared(tmp_path, monkeypatch):
    """An actual ordinary CLI Runner has no managed active-run row."""
    monkeypatch.setenv('SOULBOT_ENABLE_MESSAGING', 'false')
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    class Barrier(SqliteChatHistoryService):
        async def add_message(self, user_id, agent, session_id, role, content, l2_json='', *, app_name=None):
            if role == 'assistant':
                entered.set()
                await release.wait()
            return await super().add_message(user_id, agent, session_id, role, content, l2_json, app_name=app_name)

    class Receiver(BaseAgent):
        async def _run_async_impl(self, ctx):
            calls.append(ctx.session.lifecycle_id)
            yield Event(author=self.name, invocation_id=ctx.invocation_id,
                content=Content(role='model', parts=[Part(text='old completion')]))

    svc = DatabaseSessionService(str(tmp_path / 'sessions.db'))
    old = await svc.create_session('App', 'u', agent_name='Agent', session_id='same')
    history = Barrier(str(tmp_path / 'history.db'))
    agents = tmp_path / 'agents'
    agents.mkdir()
    _, _, cron, schedule, _, _ = _build_schedule_pipeline(
        {'Agent': Receiver(name='Agent', engine_backend=None)}, svc,
        agents_dir=str(agents), cli_name='App', history_service=history)

    async def consume():
        async for _ in schedule._runner_factory('Agent', 'input',
                {'origin_channel': 'schedule', 'origin_user': 'u'}):
            pass

    running = asyncio.create_task(consume())
    process = None
    try:
        await asyncio.wait_for(entered.wait(), 10)
        assert len((await svc.get_session('App', 'u', 'same')).events) == 2
        child = tmp_path / 'delete_child.py'
        child.write_text(textwrap.dedent(_CHILD), encoding='utf-8')
        process = await asyncio.create_subprocess_exec(sys.executable, '-B', '-X', 'utf8', str(child), str(tmp_path),
            cwd=tmp_path, env={**os.environ, 'PYTHONPATH': os.pathsep.join(sys.path),
                              'PYTHONDONTWRITEBYTECODE': '1'},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        communicate = asyncio.create_task(process.communicate())
        await _wait_file(tmp_path / 'child_ready')
        await asyncio.sleep(0.25)
        waited = not communicate.done()
        release.set()
        await asyncio.wait_for(running, 10)
        stdout, stderr = await asyncio.wait_for(communicate, 15)
        assert process.returncode == 0, stderr.decode(errors='replace')
        result = json.loads(next(row[9:] for row in stdout.decode().splitlines() if row.startswith('RESULT66=')))
        assert waited, 'DELETE crossed an already admitted History commit'
        assert result['delete_status'] == 200
        assert result['receipt']['history_deleted'] == 2
        assert result['generation'] != old.lifecycle_id
        assert result['history_rows'] == 0
        assert calls == [old.lifecycle_id]
    finally:
        release.set()
        await asyncio.gather(running, return_exceptions=True)
        if process is not None and process.returncode is None:
            process.kill()
            await process.wait()
        await cron.stop()


@pytest.mark.asyncio
async def test_runner_rejects_history_after_another_service_recreates_session(tmp_path):
    """Pause before admission, after the old Session event has committed."""
    from soulbot.sessions.base_session_service import SessionLifecycleChangedError

    other = DatabaseSessionService(str(tmp_path / 'sessions.db'))
    class CommitBarrier(DatabaseSessionService):
        async def append_event(self, session, event):
            committed = await super().append_event(session, event)
            if event.author == 'Agent':
                # The original Session write completed legitimately first.
                await other.delete_session('App', 'u', 'same')
                await other.create_session('App', 'u', agent_name='Agent', session_id='same')
            return committed

    svc = CommitBarrier(str(tmp_path / 'sessions.db'))
    old = await svc.create_session('App', 'u', agent_name='Agent', session_id='same')
    calls = []
    history = SqliteChatHistoryService(str(tmp_path / 'history.db'))

    class Receiver(BaseAgent):
        async def _run_async_impl(self, ctx):
            calls.append(1)
            yield Event(author=self.name, invocation_id=ctx.invocation_id,
                content=Content(role='model', parts=[Part(text='old completion')]))

    runner = Runner(agent=Receiver(name='Agent', engine_backend=None), app_name='App',
        session_service=svc, history_service=history)
    with pytest.raises(SessionLifecycleChangedError):
        async for _ in runner.run(user_id='u', session_id='same', message='input'):
            pass
    assert calls == [1]
    assert (await svc.get_session('App', 'u', 'same')).lifecycle_id != old.lifecycle_id
    assert not any(row.content == 'old completion' for row in await history.get_session_history('same', user_id='u'))


@pytest.mark.parametrize('kind', ['sqlite', 'memory'])
async def test_qualified_history_same_generation_and_recreated_rejection(tmp_path, kind):
    from soulbot.sessions import InMemorySessionService
    from soulbot.sessions.base_session_service import SessionLifecycleChangedError

    svc = DatabaseSessionService(str(tmp_path / 'sessions.db')) if kind == 'sqlite' else InMemorySessionService()
    old = await svc.create_session('App', 'u', agent_name='Agent', session_id='same')
    calls = []

    async def write():
        calls.append('written')
        return 17

    assert await svc.commit_history_for_session(old, write) == 17
    await svc.delete_session('App', 'u', 'same')
    await svc.create_session('App', 'u', agent_name='Agent', session_id='same')
    with pytest.raises(SessionLifecycleChangedError):
        await svc.commit_history_for_session(old, write)
    assert calls == ['written']


async def test_legacy_empty_requires_the_current_row_to_still_be_empty(tmp_path):
    import sqlite3
    from soulbot.sessions.base_session_service import SessionLifecycleChangedError

    svc = DatabaseSessionService(str(tmp_path / 'sessions.db'))
    await svc.create_session('App', 'u', agent_name='Agent', session_id='same')
    with closing(sqlite3.connect(svc.db_path)) as db, db:
        db.execute("UPDATE sessions SET lifecycle_id='' WHERE id='same'")
    old = await svc.get_session_metadata('App', 'u', 'same')
    calls = []

    async def write():
        calls.append(1)

    await svc.commit_history_for_session(old, write)
    await svc.delete_session('App', 'u', 'same')
    await svc.create_session('App', 'u', agent_name='Agent', session_id='same')
    with pytest.raises(SessionLifecycleChangedError):
        await svc.commit_history_for_session(old, write)
    assert calls == [1]


async def test_cancelled_history_drains_before_other_service_can_delete(tmp_path):
    svc = DatabaseSessionService(str(tmp_path / 'sessions.db'))
    other = DatabaseSessionService(svc.db_path)
    old = await svc.create_session('App', 'u', agent_name='Agent', session_id='same')
    history = SqliteChatHistoryService(str(tmp_path / 'history.db'))
    entered, release = asyncio.Event(), asyncio.Event()

    async def write():
        entered.set()
        await release.wait()
        await history.add_message('u', 'Agent', 'same', 'assistant', 'one commit')

    pending = asyncio.create_task(svc.commit_history_for_session(old, write))
    try:
        await entered.wait()
        pending.cancel()
        await asyncio.sleep(0)
        pending.cancel()
        deleting = asyncio.create_task(other.delete_session('App', 'u', 'same'))
        await asyncio.sleep(0.05)
        assert not pending.done() and not deleting.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await pending
        await asyncio.wait_for(deleting, 5)
        assert len(await history.get_session_history('same', user_id='u')) == 1
        # Bare service deletion intentionally does not own a separate History DB.
        await history.delete_session_history('same', user_id='u')
    finally:
        release.set()
        await asyncio.gather(pending, return_exceptions=True)


async def test_cancellation_has_priority_when_admitted_writer_later_fails(tmp_path):
    svc = DatabaseSessionService(str(tmp_path / 'sessions.db'))
    session = await svc.create_session('App', 'u', agent_name='Agent', session_id='same')
    entered, release = asyncio.Event(), asyncio.Event()

    async def write():
        entered.set()
        await release.wait()
        raise OSError('synthetic commit failure after cancellation')

    pending = asyncio.create_task(svc.commit_history_for_session(session, write))
    try:
        await entered.wait()
        pending.cancel()
        await asyncio.sleep(0)
        assert not pending.done()
        release.set()
        with pytest.raises(asyncio.CancelledError) as caught:
            await pending
        assert isinstance(caught.value.__cause__, OSError)
    finally:
        release.set()
        await asyncio.gather(pending, return_exceptions=True)
    await svc.delete_session('App', 'u', 'same')


async def test_cancelled_waiter_never_starts_writer_or_leaks_db_connection(tmp_path, monkeypatch):
    svc = DatabaseSessionService(str(tmp_path / 'sessions.db'))
    other = DatabaseSessionService(svc.db_path)
    session = await svc.create_session('App', 'u', agent_name='Agent', session_id='same')
    await other.get_session_metadata('App', 'u', 'same')
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def hold():
        async with svc.session_history_lock('App', 'u', 'same'):
            entered.set()
            await release.wait()

    async def never():
        calls.append(1)

    holder = asyncio.create_task(hold())
    try:
        await entered.wait()
        original = other._get_db

        async def counted():
            calls.append('connection')
            return await original()

        monkeypatch.setattr(other, '_get_db', counted)
        waiter = asyncio.create_task(other.commit_history_for_session(session, never))
        await asyncio.sleep(0.03)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert calls == []
    finally:
        release.set()
        await holder
    await other.commit_history_for_session(session, never)
    assert calls == ['connection', 1]


async def test_same_task_reentry_child_inheritance_and_post_release_child(tmp_path):
    svc = DatabaseSessionService(str(tmp_path / 'sessions.db'))
    await svc.create_session('App', 'u', agent_name='Agent', session_id='same')
    delayed = asyncio.Event()

    async def later():
        await delayed.wait()
        async with svc.session_history_lock('App', 'u', 'same'):
            return 'fresh ownership'

    async with svc.session_history_lock('App', 'u', 'same'):
        async with svc.session_history_lock('App', 'u', 'same'):
            pass
        with pytest.raises(RuntimeError, match='child task cannot inherit'):
            await asyncio.create_task(svc.delete_session('App', 'u', 'same'))
        child = asyncio.create_task(later())
    delayed.set()
    assert await child == 'fresh ownership'


async def test_failing_writer_and_rejected_task_factory_release_admission(tmp_path, monkeypatch):
    from soulbot.sessions import history_commit

    svc = DatabaseSessionService(str(tmp_path / 'sessions.db'))
    session = await svc.create_session('App', 'u', agent_name='Agent', session_id='same')

    async def failure():
        raise OSError('synthetic storage failure')

    with pytest.raises(OSError, match='synthetic'):
        await svc.commit_history_for_session(session, failure)
    operation = failure()

    def reject(_):
        raise RuntimeError('synthetic task factory refusal')

    with monkeypatch.context() as patch:
        patch.setattr(history_commit.asyncio, 'ensure_future', reject)
        with pytest.raises(RuntimeError, match='factory refusal'):
            await svc.commit_history_for_session(session, lambda: operation)
    assert operation.cr_frame is None  # no unawaited coroutine on creation failure
    await svc.delete_session('App', 'u', 'same')


async def test_sqlite_stripes_are_bounded_without_schema_change(tmp_path):
    import sqlite3

    svc = DatabaseSessionService(str(tmp_path / 'sessions.db'))
    await svc.create_session('App', 'u', agent_name='Agent', session_id='same')
    with closing(sqlite3.connect(svc.db_path)) as db, db:
        before = db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall()
    async with svc.session_history_lock('App', 'u', 'same'):
        pass
    directory = tmp_path / '.sessions.db.history-commit.lifecycle'
    assert len(list(directory.iterdir())) == 1
    assert all(path.suffix == '.lock' and len(path.stem) == 2 for path in directory.iterdir())
    with closing(sqlite3.connect(svc.db_path)) as db, db:
        assert db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall() == before


async def test_alias_lock_file_fails_closed_before_history_body(tmp_path):
    svc = DatabaseSessionService(str(tmp_path / 'sessions.db'))
    session = await svc.create_session('App', 'u', agent_name='Agent', session_id='same')
    directory = tmp_path / '.sessions.db.history-commit.lifecycle'
    lock = next(directory.iterdir())
    lock.unlink()
    outside = tmp_path / 'synthetic-alias'
    outside.write_bytes(b'\0')
    os.link(outside, lock)
    calls = []

    async def write():
        calls.append(1)

    with pytest.raises(RuntimeError, match='identity'):
        await svc.commit_history_for_session(session, write)
    assert calls == []


async def test_cancelled_create_waiter_does_not_open_a_connection(tmp_path, monkeypatch):
    svc = DatabaseSessionService(str(tmp_path / 'sessions.db'))
    await svc.create_session('App', 'u', agent_name='Agent', session_id='same')
    entered, release = asyncio.Event(), asyncio.Event()

    async def hold():
        async with svc.session_history_lock('App', 'u', 'new'):
            entered.set()
            await release.wait()

    holder = asyncio.create_task(hold())
    try:
        await entered.wait()
        async def no_connection():
            pytest.fail('waiting CRUD must not open a connection')
        with monkeypatch.context() as patch:
            patch.setattr(svc, '_get_db', no_connection)
            waiting = asyncio.create_task(svc.create_session('App', 'u', agent_name='Agent', session_id='new'))
            await asyncio.sleep(0.03)
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
    finally:
        release.set()
        await holder


async def test_process_exit_releases_os_admission_without_unlinking_stripe(tmp_path):
    svc = DatabaseSessionService(str(tmp_path / 'sessions.db'))
    session = await svc.create_session('App', 'u', agent_name='Agent', session_id='same')
    source = '''
import asyncio, sys
from soulbot.sessions import DatabaseSessionService
async def main():
    svc=DatabaseSessionService(sys.argv[1])
    async with svc.session_history_lock('App','u','same'):
        print('LOCKED66',flush=True)
        await asyncio.Event().wait()
asyncio.run(main())
'''
    process = await asyncio.create_subprocess_exec(sys.executable, '-B', '-X', 'utf8', '-c', source, svc.db_path,
        cwd=tmp_path, env={**os.environ, 'PYTHONPATH': os.pathsep.join(sys.path), 'PYTHONDONTWRITEBYTECODE': '1'},
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    directory = tmp_path / '.sessions.db.history-commit.lifecycle'
    before = {path.name: path.stat().st_ino for path in directory.iterdir()}
    try:
        assert (await asyncio.wait_for(process.stdout.readline(), 15)).strip() == b'LOCKED66'
    finally:
        if process.returncode is None:
            process.kill()
        await process.communicate()

    async def write():
        return 'committed after owner exit'

    assert await asyncio.wait_for(svc.commit_history_for_session(session, write), 5) == 'committed after owner exit'
    assert {path.name: path.stat().st_ino for path in directory.iterdir()} == before
