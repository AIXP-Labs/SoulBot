"""Owner birth identity, conservative migration and lost-lease execution fencing."""
from __future__ import annotations

import asyncio
import os
import sqlite3
import time
from types import SimpleNamespace

import pytest

from soulbot.runs import RunStatus, SQLiteRunStore, SessionKey
from soulbot.runs.models import RunOwnershipError
from soulbot.runs import sqlite_run_store as stores
from soulbot.runs.run_manager import SessionRunManager
from soulbot.agents.invocation_context import RunConfig
from tests._journal_seed import seed_run


KEY = SessionKey('synthetic-app', 'synthetic-user', 'synthetic-session')


@pytest.fixture
async def store(tmp_path):
    value = SQLiteRunStore(tmp_path / 'owners.db')
    await value.initialize()
    yield value
    await value.close()


def test_current_process_birth_identity_is_stable_and_not_a_command_line():
    from soulbot.runs.process_identity import process_identity
    identity = process_identity(os.getpid())
    assert identity and identity == process_identity(os.getpid())
    assert identity.startswith(('windows-filetime:', 'linux-boot-start:', 'darwin-lstart:'))
    assert process_identity(-1) is None


@pytest.mark.asyncio
async def test_known_birth_mismatch_recovers_despite_pid_still_alive(store, monkeypatch):
    monkeypatch.setattr(stores, '_process_identity', lambda pid: 'birth-A')
    await store.register_instance('old-token', pid=os.getpid(), host='127.0.0.1', port=2999)
    await store.create_run(run_id='orphan', key=KEY, source_channel='web', owner_instance_id='old-token')
    monkeypatch.setattr(stores, '_process_identity', lambda pid: 'birth-B')
    await store.register_instance('new-token', pid=os.getpid(), host='127.0.0.1', port=2999)
    assert await store.recover_stale_runs(current_instance_id='new-token', stale_before=time.time() - 45) == 1
    assert (await store.get_run('orphan')).status is RunStatus.INTERRUPTED
    new = await store.create_run(run_id='new', key=KEY, source_channel='web', owner_instance_id='new-token', stale_before=time.time() - 45)
    assert new.status is RunStatus.STARTING


@pytest.mark.asyncio
async def test_unknown_birth_never_authorizes_takeover_or_new_write(store, monkeypatch):
    await store.register_instance('old', pid=os.getpid(), host='127.0.0.1', port=None)
    await store.create_run(run_id='r1', key=KEY, source_channel='web', owner_instance_id='old')
    monkeypatch.setattr(stores, '_process_identity', lambda pid: None)
    assert await store.recover_stale_runs(current_instance_id='new', stale_before=time.time()) == 0
    assert await store.prune_runtime_instances(older_than=time.time() + 1) == 0
    with pytest.raises(RunOwnershipError):
        await store.create_run(run_id='r2', key=SessionKey('a','u','s2'), source_channel='web', owner_instance_id='old')
    with pytest.raises(RunOwnershipError):
        await store.register_instance('new', pid=os.getpid(), host='127.0.0.1', port=None)


@pytest.mark.asyncio
async def test_prune_preserves_alive_idle_owner_after_long_pause(store):
    now = time.time()
    await store.register_instance('alive', pid=os.getpid(), host='127.0.0.1', port=None, now=now - 3600)
    assert await store.prune_runtime_instances(older_than=now - 45) == 0
    await store.heartbeat_instance('alive', now=now)
    await store.create_run(run_id='still-owned', key=KEY, source_channel='web', owner_instance_id='alive')
    assert await store.recover_stale_runs(current_instance_id='other', stale_before=now) == 0


@pytest.mark.asyncio
async def test_alive_oldest_row_does_not_starve_pruning_dead_rows(store):
    await store.register_instance('alive', pid=os.getpid(), host='127.0.0.1', port=None, now=10)
    await store.register_instance('dead-remote', pid=999, host='remote.invalid', port=None, now=20)
    assert await store.prune_runtime_instances(older_than=30, limit=1) == 1
    await store.heartbeat_instance('alive')
    with pytest.raises(RunOwnershipError):
        await store.heartbeat_instance('dead-remote')


@pytest.mark.asyncio
@pytest.mark.parametrize('state', ['missing', 'stopped'])
async def test_missing_lease_cannot_create_or_heartbeat(store, state):
    if state == 'stopped':
        await store.register_instance('token', pid=os.getpid(), host='127.0.0.1', port=None)
        await store.stop_instance('token')
    with pytest.raises(RunOwnershipError):
        await store.create_run(run_id='unowned', key=KEY, source_channel='web', owner_instance_id='token')
    with pytest.raises(RunOwnershipError):
        await store.heartbeat_instance('token')
    assert await store.get_run('unowned') is None


@pytest.mark.asyncio
async def test_stopped_token_cannot_be_revived_or_changed(store):
    await store.register_instance('token', pid=os.getpid(), host='127.0.0.1', port=None)
    await store.register_instance('token', pid=os.getpid(), host='127.0.0.1', port=None)
    with pytest.raises(RunOwnershipError):
        await store.register_instance('token', pid=os.getpid(), host='127.0.0.1', port=2999)
    await store.stop_instance('token')
    with pytest.raises(RunOwnershipError):
        await store.register_instance('token', pid=os.getpid(), host='127.0.0.1', port=None)


@pytest.mark.asyncio
async def test_lost_lease_cannot_append_but_can_close_bookkeeping(store):
    await store.register_instance('token', pid=os.getpid(), host='127.0.0.1', port=None)
    await store.create_run(run_id='r', key=KEY, source_channel='web', owner_instance_id='token')
    await store.mark_running('r', owner_instance_id='token')
    await store.stop_instance('token')
    with pytest.raises(RunOwnershipError):
        await store.append_event('r', owner_instance_id='token', event_id='e', invocation_id='iv', event_json=b'{"text":"must not land"}')
    assert (await store.get_run('r')).last_seq == 0
    result = await store.finish_run('r', owner_instance_id='token', status=RunStatus.INTERRUPTED, error_code='RUNTIME_LEASE_LOST')
    assert result.status is RunStatus.INTERRUPTED


@pytest.mark.asyncio
async def test_legacy_unknown_birth_is_not_invented_or_stolen(store):
    await store.register_instance('legacy', pid=os.getpid(), host='127.0.0.1', port=None, now=10)
    store._transaction(lambda db: db.execute('UPDATE runtime_instances SET process_identity=NULL'))
    seed_run(store, app=KEY.app_name, user=KEY.user_id, session=KEY.session_id, owner='legacy', run_id='legacy-run')
    assert await store.recover_stale_runs(current_instance_id='new', stale_before=time.time()) == 0
    assert await store.prune_runtime_instances(older_than=time.time()) == 0
    assert store._connect().execute('SELECT process_identity FROM runtime_instances').fetchone()[0] is None


@pytest.mark.asyncio
async def test_schema2_migration_preserves_events_and_unknown_owner(tmp_path):
    path = tmp_path / 'v2.db'
    old = SQLiteRunStore(path)
    await old.initialize()
    await old.register_instance('legacy', pid=os.getpid(), host='127.0.0.1', port=None)
    await old.create_run(run_id='r', key=KEY, source_channel='web', owner_instance_id='legacy')
    raw = b'{ "opaque": "raw bytes preserved" }'
    await old.append_event('r', owner_instance_id='legacy', event_id='e', invocation_id='iv', event_json=raw)
    await old.close()
    db = sqlite3.connect(path)
    db.execute('ALTER TABLE runtime_instances DROP COLUMN process_identity')
    db.execute('PRAGMA user_version=2')
    db.commit()
    db.close()
    migrated = SQLiteRunStore(path)
    try:
        await migrated.initialize()
        assert (await migrated.list_events('r', key=KEY))[0].event_json == raw
        assert migrated._connect().execute('PRAGMA user_version').fetchone()[0] == 3
        assert migrated._connect().execute('SELECT process_identity FROM runtime_instances').fetchone()[0] is None
    finally:
        await migrated.close()


class WaitingRunner:
    agent_name = 'synthetic-owner'

    def __init__(self):
        self.entered = asyncio.Event()
        self.closed = asyncio.Event()

    async def run(self, **kwargs):
        self.entered.set()
        try:
            await asyncio.Event().wait()
            yield None
        finally:
            self.closed.set()


def test_lost_lease_cancels_other_loops_when_one_closes_during_dispatch(tmp_path):
    manager = SessionRunManager(SQLiteRunStore(tmp_path / 'loops.db'), enable_heartbeat=False)
    cancelled = []

    class ClosingLoop:
        def is_closed(self):
            return False

        def call_soon_threadsafe(self, callback):
            raise RuntimeError('Event loop is closed')

    class LiveLoop:
        def is_closed(self):
            return False

        def call_soon_threadsafe(self, callback):
            callback()

    manager._tasks = {
        'closing': SimpleNamespace(loop=ClosingLoop(), task=SimpleNamespace(cancel=lambda: cancelled.append('closing'))),
        'remaining': SimpleNamespace(loop=LiveLoop(), task=SimpleNamespace(cancel=lambda: cancelled.append('remaining'))),
    }
    manager._lose_lease()
    assert cancelled == ['remaining']
    assert manager._lease_lost and not manager._accepting
    assert all(value is RunStatus.INTERRUPTED for value in manager._cancel_status.values())


@pytest.mark.asyncio
async def test_manager_fences_before_heartbeat_thread_sees_lost_lease(tmp_path):
    manager = SessionRunManager(SQLiteRunStore(tmp_path / 'manager.db'), enable_heartbeat=False)
    await manager.start()
    await manager.store.stop_instance(manager.instance_id)
    try:
        with pytest.raises(RunOwnershipError):
            await manager.start_run(runner=WaitingRunner(), key=KEY, message='synthetic', source_channel='web', run_config=RunConfig())
        assert manager._lease_lost and not manager._accepting
        assert not await manager.list_active_runs()
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_heartbeat_lease_loss_interrupts_existing_producer(tmp_path):
    manager = SessionRunManager(SQLiteRunStore(tmp_path / 'active.db'), heartbeat_seconds=.02, stale_seconds=.2)
    runner = WaitingRunner()
    run = await manager.start_run(runner=runner, key=KEY, message='synthetic', source_channel='web', run_config=RunConfig())
    await asyncio.wait_for(runner.entered.wait(), 2)
    await manager.store.stop_instance(manager.instance_id)
    try:
        await asyncio.wait_for(runner.closed.wait(), 2)
        async def settled():
            while manager._tasks:
                await asyncio.sleep(.01)
        await asyncio.wait_for(settled(), 2)
        record = await manager.get_run(run.run_id, key=KEY)
        assert record.status is RunStatus.INTERRUPTED and record.error_code == 'RUNTIME_LEASE_LOST'
        assert (await manager.get_stats())['lease_state'] == 'lost'
        with pytest.raises(RuntimeError, match='lease is lost'):
            await manager.start_run(runner=WaitingRunner(), key=KEY, message='new', source_channel='web', run_config=RunConfig())
    finally:
        await manager.shutdown()
