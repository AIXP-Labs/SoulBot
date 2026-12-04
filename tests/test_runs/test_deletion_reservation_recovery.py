"""Deletion metadata recovery never replays an external Session callback."""
import asyncio
import gc
import sqlite3
import threading
import uuid

import pytest

from soulbot.runs import (
    RunDeletionCapacityError, RunDeletionReconciliationPendingError,
    RunStatus, SQLiteRunStore, SessionKey, SessionRunManager,
)
from soulbot.runs.models import RunIntegrityError


@pytest.fixture
async def managers(tmp_path):
    owned = []

    async def make():
        store = SQLiteRunStore(tmp_path / 'runs.db')
        manager = SessionRunManager(store, enable_heartbeat=False)
        manager._terminal_retry_attempts = 2
        manager._terminal_retry_delay = .001
        await manager.start()
        owned.append(manager)
        return manager

    yield make
    for manager in owned:
        if not manager.store._closed:
            await manager.shutdown(timeout=2)


async def completed(manager, key):
    run_id = str(uuid.uuid4())
    await manager.store.create_run(run_id=run_id, key=key, source_channel='synthetic', owner_instance_id=manager.instance_id)
    await manager.store.finish_run(run_id, owner_instance_id=manager.instance_id, status=RunStatus.COMPLETED)
    return run_id


def reserved(store):
    with store._lock:
        return store._connect().execute("SELECT COUNT(*) FROM session_run_deletions WHERE deletion_kind='DELETE_RESERVED'").fetchone()[0]


def fail_release(store):
    with store._lock:
        store._connect().execute("CREATE TRIGGER fail_reservation_release BEFORE DELETE ON session_run_deletions WHEN OLD.deletion_kind='DELETE_RESERVED' BEGIN SELECT RAISE(ABORT, 'synthetic release unavailable'); END")


def restore_release(store):
    with store._lock:
        store._connect().execute('DROP TRIGGER fail_reservation_release')


async def test_release_write_failure_allows_normal_retry_when_storage_recovers(managers):
    manager = await managers()
    key = SessionKey('app', 'synthetic-user', 'release-retry')
    run_id = await completed(manager, key)
    calls = []

    async def failed_callback():
        calls.append('original')
        raise OSError('synthetic Session deletion failed')

    async def new_callback():
        calls.append('new-request')

    fail_release(manager.store)
    try:
        with pytest.raises(Exception):
            await manager.delete_session_data(key, delete_persisted_session=failed_callback)
    finally:
        restore_release(manager.store)
    assert reserved(manager.store) == 1
    assert await manager.store.get_run(run_id) is not None
    result = await manager.delete_session_data(key, delete_persisted_session=new_callback)
    assert result.runs_deleted == 1 and calls == ['original', 'new-request']
    assert reserved(manager.store) == 0


async def test_reservation_commit_reply_loss_keeps_owned_id_before_first_await(managers):
    manager = await managers()
    key = SessionKey('app', 'synthetic-user', 'commit-reply-loss')
    await completed(manager, key)
    original = manager.store._reserve_deletion_sync
    once = True

    def lost_reply(*args):
        nonlocal once
        original(*args)
        if once:
            once = False
            raise sqlite3.OperationalError('synthetic reserve COMMIT reply lost')

    manager.store._reserve_deletion_sync = lost_reply
    calls = []

    async def callback():
        calls.append('called')

    try:
        with pytest.raises(sqlite3.OperationalError, match='COMMIT reply lost'):
            await manager.delete_session_data(key, delete_persisted_session=callback)
    finally:
        manager.store._reserve_deletion_sync = original
    assert calls == []
    assert (await manager.delete_session_data(key, delete_persisted_session=callback)).runs_deleted == 1
    assert calls == ['called'] and reserved(manager.store) == 0


async def test_shutdown_does_not_ack_unresolved_release_but_can_be_retried(managers):
    manager = await managers()
    key = SessionKey('app', 'synthetic-user', 'shutdown-pending')
    await completed(manager, key)

    async def callback():
        raise OSError('synthetic callback failed')

    fail_release(manager.store)
    try:
        with pytest.raises(RunDeletionReconciliationPendingError):
            await manager.delete_session_data(key, delete_persisted_session=callback)
        with pytest.raises(RunDeletionReconciliationPendingError):
            await manager.shutdown(timeout=1)
        assert not manager._shutdown_complete and not manager.store._closed
        with manager.store._lock:
            row = manager.store._connect().execute('SELECT stopped_at FROM runtime_instances WHERE instance_id=?', (manager.instance_id,)).fetchone()
        assert row['stopped_at'] is None
    finally:
        restore_release(manager.store)
    await manager.shutdown(timeout=2)
    assert manager._shutdown_complete and manager.store._closed


async def test_direct_reserve_cancellation_drains_worker_before_cleanup(managers):
    manager = await managers()
    key = SessionKey('app', 'synthetic-user', 'direct-cancel')
    await completed(manager, key)
    entered, finish = threading.Event(), threading.Event()
    original = manager.store._reserve_deletion_sync

    def blocked(*args):
        entered.set()
        assert finish.wait(2)
        return original(*args)

    manager.store._reserve_deletion_sync = blocked
    body = []

    async def request():
        async with manager.store.deletion_capacity_reservation(key, manager.instance_id):
            body.append('entered')

    task = asyncio.create_task(request())
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        finish.set()
        manager.store._reserve_deletion_sync = original
        if not task.done():
            await asyncio.gather(task, return_exceptions=True)
    assert body == [] and reserved(manager.store) == 0


async def strand(manager, key):
    run_id = await completed(manager, key)
    fail_release(manager.store)

    async def callback():
        raise OSError('synthetic original callback failure')

    try:
        with pytest.raises(RunDeletionReconciliationPendingError) as failure:
            await manager.delete_session_data(key, delete_persisted_session=callback)
    finally:
        restore_release(manager.store)
    return run_id, failure.value


async def test_pending_error_retains_original_callback_and_cleanup_diagnostics(managers):
    manager = await managers()
    key = SessionKey('app', 'synthetic-user', 'diagnostics')
    _, failure = await strand(manager, key)
    assert failure.code == 'RUN_DELETION_RECONCILIATION_PENDING'
    assert isinstance(failure.__cause__, sqlite3.IntegrityError)
    assert isinstance(failure.__cause__.__context__, OSError)
    assert (await manager.store.get_stats())['local_deletion_reservation_intents'] == 1
    assert await manager.store.reconcile_deletion_reservations(manager.instance_id, key=key) == 0
    assert (await manager.store.get_stats())['local_deletion_reservation_intents'] == 0


async def test_direct_store_close_refuses_to_discard_pending_metadata_ownership(managers):
    manager = await managers()
    key = SessionKey('app', 'synthetic-user', 'close-pending')
    await strand(manager, key)
    with pytest.raises(RunDeletionReconciliationPendingError):
        await manager.store.close()
    assert not manager.store._closed
    await manager.shutdown(timeout=2)


async def test_inflight_and_other_owner_reservations_are_not_recovered(managers):
    manager = await managers()
    key = SessionKey('app', 'synthetic-user', 'inflight')
    await completed(manager, key)
    async with manager.store.deletion_capacity_reservation(key, manager.instance_id):
        assert reserved(manager.store) == 1
        assert await manager.store.reconcile_deletion_reservations(manager.instance_id) == 0
        assert await manager.store.reconcile_deletion_reservations('different-live-owner') == 0
        assert reserved(manager.store) == 1
    assert reserved(manager.store) == 0


async def test_other_store_cannot_recover_live_owners_stranded_reservation(managers):
    first, other = await managers(), await managers()
    key = SessionKey('app', 'synthetic-user', 'foreign-store')
    run_id, _ = await strand(first, key)
    assert await other.store.reconcile_deletion_reservations(first.instance_id, key=key) == 0
    assert reserved(other.store) == 1 and await other.store.get_run(run_id) is not None
    assert await first.store.reconcile_deletion_reservations(first.instance_id, key=key) == 0
    assert reserved(first.store) == 0


async def test_untracked_same_owner_reservation_is_not_guessed_or_cleared(managers):
    manager = await managers()
    key = SessionKey('app', 'synthetic-user', 'untracked')
    await completed(manager, key)
    reservation = str(uuid.uuid4())
    await manager.store._call(manager.store._reserve_deletion_sync, key, manager.instance_id, reservation)
    assert await manager.store.reconcile_deletion_reservations(manager.instance_id, key=key) == 0
    assert reserved(manager.store) == 1
    # Normal stop, not recovery guessing, is the existing dead/stopped-owner path.
    await manager.shutdown(timeout=2)


@pytest.mark.parametrize('column,value', [
    ('reservation_owner_instance_id', 'another-owner'),
    ('session_key_hash', 'f' * 64), ('terminal_signature', '0' * 64), ('terminal_seq', 999),
])
async def test_changed_reservation_binding_fails_closed_until_exact_original_is_restored(managers, column, value):
    manager = await managers()
    key = SessionKey('app', 'synthetic-user', 'binding-' + column)
    run_id, _ = await strand(manager, key)
    store = manager.store
    with store._lock:
        row = store._connect().execute('SELECT * FROM session_run_deletions WHERE run_id=?', (run_id,)).fetchone()
        store._connect().execute(f'UPDATE session_run_deletions SET {column}=? WHERE run_id=?', (value, run_id))
    calls = []

    async def callback():
        calls.append('new-request')

    try:
        with pytest.raises(RunDeletionReconciliationPendingError):
            await manager.delete_session_data(key, delete_persisted_session=callback)
        assert not calls and reserved(store) == 1 and await store.get_run(run_id) is not None
    finally:
        with store._lock:
            store._connect().execute(f'UPDATE session_run_deletions SET {column}=? WHERE run_id=?', (row[column], run_id))
    assert (await manager.delete_session_data(key, delete_persisted_session=callback)).runs_deleted == 1
    assert calls == ['new-request']


async def test_local_recovery_metadata_capacity_rejects_before_another_callback(managers):
    manager = await managers()
    first = SessionKey('app', 'synthetic-user', 'capacity-first')
    other = SessionKey('app', 'synthetic-user', 'capacity-other')
    await strand(manager, first)
    await completed(manager, other)
    manager.store._deletion_reservation_intent_limit = 1
    calls = []

    async def callback():
        calls.append('new-request')

    with pytest.raises(RunDeletionCapacityError):
        await manager.delete_session_data(other, delete_persisted_session=callback)
    assert not calls and manager.store.deletion_reservation_intent_count() == 1
    await manager.store.reconcile_deletion_reservations(manager.instance_id, key=first)
    assert (await manager.delete_session_data(other, delete_persisted_session=callback)).runs_deleted == 1
    assert calls == ['new-request']


async def test_release_commit_reply_loss_is_confirmed_without_replaying_callback(managers):
    manager = await managers()
    key = SessionKey('app', 'synthetic-user', 'release-ack-loss')
    await completed(manager, key)
    original = manager.store._release_deletion_reservation_sync
    once = True

    def lost_reply(*args):
        nonlocal once
        original(*args)
        if once:
            once = False
            raise sqlite3.OperationalError('synthetic release COMMIT reply lost')

    manager.store._release_deletion_reservation_sync = lost_reply
    calls = []

    async def callback():
        calls.append('original')
        raise OSError('synthetic callback failed')

    try:
        with pytest.raises(RunDeletionReconciliationPendingError):
            await manager.delete_session_data(key, delete_persisted_session=callback)
    finally:
        manager.store._release_deletion_reservation_sync = original
    assert calls == ['original'] and reserved(manager.store) == 0
    await manager.shutdown(timeout=2)
    assert calls == ['original']


async def test_direct_release_cancellation_drains_cleanup_before_returning(managers):
    manager = await managers()
    key = SessionKey('app', 'synthetic-user', 'release-cancel')
    await completed(manager, key)
    entered, finish = threading.Event(), threading.Event()
    original = manager.store._release_deletion_reservation_sync

    def blocked(*args):
        entered.set()
        assert finish.wait(2)
        return original(*args)

    manager.store._release_deletion_reservation_sync = blocked
    body = []

    async def request():
        async with manager.store.deletion_capacity_reservation(key, manager.instance_id):
            body.append('one-callback')

    task = asyncio.create_task(request())
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        finish.set()
        manager.store._release_deletion_reservation_sync = original
        if not task.done():
            await asyncio.gather(task, return_exceptions=True)
    assert body == ['one-callback'] and reserved(manager.store) == 0
    assert manager.store.deletion_reservation_intent_count() == 0


async def test_reserve_task_factory_rejection_leaks_no_coroutine_or_metadata(managers, recwarn):
    manager = await managers()
    key = SessionKey('app', 'synthetic-user', 'factory-reject')
    await completed(manager, key)
    loop = asyncio.get_running_loop()
    previous = loop.get_task_factory()
    once = True

    def reject_once(loop, coroutine, **kwargs):
        nonlocal once
        if once:
            once = False
            raise RuntimeError('synthetic reserve task factory rejected')
        return asyncio.Task(coroutine, loop=loop, **kwargs)

    loop.set_task_factory(reject_once)
    try:
        with pytest.raises(RuntimeError, match='factory rejected'):
            async with manager.store.deletion_capacity_reservation(key, manager.instance_id):
                pytest.fail('callback must not be entered')
    finally:
        loop.set_task_factory(previous)
    assert reserved(manager.store) == 0 and manager.store.deletion_reservation_intent_count() == 0
    gc.collect()
    assert not [warning for warning in recwarn if 'was never awaited' in str(warning.message)]


async def test_ordinary_success_keeps_original_schema_and_consumes_local_metadata(managers):
    manager = await managers()
    key = SessionKey('app', 'synthetic-user', 'normal-schema')
    await completed(manager, key)
    with manager.store._lock:
        before = manager.store._connect().execute("SELECT sql FROM sqlite_master WHERE name='session_run_deletions'").fetchone()[0]
        assert manager.store._connect().execute('PRAGMA user_version').fetchone()[0] == 3
    assert (await manager.delete_session_data(key)).runs_deleted == 1
    assert manager.store.deletion_reservation_intent_count() == 0
    with manager.store._lock:
        assert manager.store._connect().execute("SELECT sql FROM sqlite_master WHERE name='session_run_deletions'").fetchone()[0] == before
        assert manager.store._connect().execute('PRAGMA user_version').fetchone()[0] == 3


async def test_shutdown_does_not_stop_lease_under_a_direct_inflight_store_operation(managers):
    manager = await managers()
    key = SessionKey('app', 'synthetic-user', 'direct-inflight-shutdown')
    await completed(manager, key)
    async with manager.store.deletion_capacity_reservation(key, manager.instance_id):
        with pytest.raises(RunDeletionReconciliationPendingError):
            await manager.shutdown(timeout=1)
        assert not manager.store._closed and reserved(manager.store) == 1
        with manager.store._lock:
            assert manager.store._connect().execute('SELECT stopped_at FROM runtime_instances WHERE instance_id=?', (manager.instance_id,)).fetchone()[0] is None
    await manager.shutdown(timeout=2)
    assert manager._shutdown_complete


async def test_pending_metadata_can_be_reconciled_from_another_loop(managers):
    manager = await managers()
    key = SessionKey('app', 'synthetic-user', 'another-loop')
    await strand(manager, key)

    def reconcile():
        return asyncio.run(manager.store.reconcile_deletion_reservations(manager.instance_id, key=key))

    assert await asyncio.to_thread(reconcile) == 0
    assert reserved(manager.store) == 0 and manager.store.deletion_reservation_intent_count() == 0
    assert (await manager.delete_session_data(key)).runs_deleted == 1


async def test_duplicate_local_operation_id_cannot_replace_pending_ownership(managers, monkeypatch):
    manager = await managers()
    key = SessionKey('app', 'synthetic-user', 'duplicate-id')
    await strand(manager, key)
    original_id = next(iter(manager.store._deletion_reservation_intents))
    monkeypatch.setattr(uuid, 'uuid4', lambda: original_id)

    with pytest.raises(RunIntegrityError, match='already owned'):
        async with manager.store.deletion_capacity_reservation(key, manager.instance_id):
            pytest.fail('a duplicate operation cannot enter the callback')
    assert list(manager.store._deletion_reservation_intents) == [original_id]
    assert reserved(manager.store) == 1
    await manager.store.reconcile_deletion_reservations(manager.instance_id, key=key)


async def test_closed_store_refuses_new_registration_without_leaking_metadata(managers):
    manager = await managers()
    await manager.shutdown(timeout=2)
    with pytest.raises(RuntimeError, match='closed'):
        async with manager.store.deletion_capacity_reservation(SessionKey('app', 'u', 'closed'), manager.instance_id):
            pytest.fail('closed storage cannot enter callback')
    assert manager.store.deletion_reservation_intent_count() == 0
