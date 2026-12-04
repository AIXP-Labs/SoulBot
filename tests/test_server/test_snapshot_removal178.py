"""A terminal journal disappearing during a real HTTP read is a404, not500."""
import asyncio
import time

import pytest
from httpx2 import ASGITransport, AsyncClient

from soulbot.agents import BaseAgent
from soulbot import engine_hooks
from soulbot.runs import RunStatus, SessionKey, SessionRunManager, SQLiteRunStore
from soulbot.server.api_server import create_app
from soulbot.sessions import InMemorySessionService


class NoExecutionAgent(BaseAgent):
    async def _run_async_impl(self, _ctx):
        raise AssertionError('Snapshot reads must never execute an agent')
        yield


@pytest.mark.asyncio
@pytest.mark.parametrize('removal', ['session_delete', 'retention_prune'])
async def test_snapshot_removed_after_record_read_returns404_with_actual_app(removal, monkeypatch):
    store = SQLiteRunStore(':memory:')
    manager = SessionRunManager(store, enable_heartbeat=False, retention_days=0)
    await manager.start()
    key = SessionKey('Snapshot178', 'synthetic-user', 'synthetic-session')
    sessions = InMemorySessionService()
    await sessions.create_session(key.app_name, key.user_id, agent_name=key.app_name, session_id=key.session_id)
    await store.create_run(run_id='synthetic-run', key=key, source_channel='test', owner_instance_id=manager.instance_id)
    await store.append_event('synthetic-run', owner_instance_id=manager.instance_id, invocation_id='synthetic-turn',
                             event_id='synthetic-event', event_json=b'{"author":"Snapshot178","content":{"parts":[{"text":"fixture"}]}}')
    await store.finish_run('synthetic-run', owner_instance_id=manager.instance_id, status=RunStatus.COMPLETED)
    app = create_app(agents={key.app_name: NoExecutionAgent(name=key.app_name, engine_backend=None)},
                     session_service=sessions, run_manager=manager, dev_ui=False)
    waiter = engine_hooks._SUPPLY_WAITER
    route = '/apps/Snapshot178/users/synthetic-user/sessions/synthetic-session/runs/synthetic-run/snapshot'
    entered, released = asyncio.Event(), asyncio.Event()
    original = store.list_events
    pending = None

    async def paused_read(*args, **kwargs):
        entered.set()
        await released.wait()
        return await original(*args, **kwargs)

    try:
        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url='http://test') as client:
            normal = await client.get(route)
            assert normal.status_code == 200 and len(normal.json()['events']) == 1
            monkeypatch.setattr(store, 'list_events', paused_read)
            pending = asyncio.create_task(client.get(route))
            await asyncio.wait_for(entered.wait(), 2)
            if removal == 'session_delete':
                deleted = await client.delete('/apps/Snapshot178/users/synthetic-user/sessions/synthetic-session')
                assert deleted.status_code == 200 and deleted.json()['runs_deleted'] == 1
            else:
                assert await store.prune_terminal_runs(older_than=time.time() + 1, limit=1) == 1
            released.set()
            raced = await asyncio.wait_for(pending, 2)
            assert raced.status_code == 404
            assert 'events' not in raced.json()  # No successful empty, falsely complete watermark.
            monkeypatch.setattr(store, 'list_events', original)
            assert (await client.get(route)).status_code == 404
    finally:
        released.set()
        if pending is not None:
            await asyncio.wait_for(asyncio.gather(pending, return_exceptions=True), 2)
        await manager.shutdown()
        engine_hooks.release_supply_waiter(waiter)
