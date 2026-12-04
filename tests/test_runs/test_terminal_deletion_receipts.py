"""Legitimate deletion retires only exact, content-free terminal evidence."""
import asyncio
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
from types import SimpleNamespace
import uuid

import pytest

from soulbot.agents.invocation_context import RunConfig
from soulbot.events import Content, Event, Part
from soulbot.runs import (
    RunDeletionCapacityError, SQLiteRunStore, SessionKey, SessionRunManager,
    TerminalReconciliationPendingError,
)
from soulbot.runs.models import RunIntegrityError
from soulbot.runs.lifecycle_lock import _stripe


KEY = SessionKey("app", "alice", "terminal-delete")


class FinalRunner:
    def __init__(self):
        self.calls = 0
        self.agent = SimpleNamespace(name="synthetic")
        self.final = Event(author="synthetic", invocation_id=str(uuid.uuid4()), content=Content(parts=[Part(text="SYNTHETIC PRIVATE BODY")]))

    async def run(self, **_kwargs):
        self.calls += 1
        yield self.final


@pytest.fixture
async def managers(tmp_path):
    owned = []

    async def make():
        store = SQLiteRunStore(tmp_path / "runs.db")
        manager = SessionRunManager(store, enable_heartbeat=False)
        manager._terminal_retry_attempts = 3
        manager._terminal_retry_delay = .001
        originals = {name: getattr(store, name) for name in ("_finalize_from_event_sync", "get_run", "_stop_instance_sync")}
        owned.append((manager, originals))
        await manager.start()
        return manager

    yield make
    for manager, originals in owned:
        for name, method in originals.items():
            setattr(manager.store, name, method)
        # Old-code red cases deliberately leave an unresolvable in-memory
        # intent. This is teardown only, after the real assertions failed.
        manager._terminal_intents.clear()
        if not manager.store._closed:
            await manager.shutdown(timeout=2)


async def committed_but_unconfirmed(manager):
    store = manager.store
    finalize, get = store._finalize_from_event_sync, store.get_run
    committed = False

    def lost_reply(*args):
        nonlocal committed
        finalize(*args)
        committed = True
        raise sqlite3.OperationalError("synthetic commit response lost")

    async def unreadable(*args, **kwargs):
        if committed:
            raise sqlite3.OperationalError("synthetic confirmation read failed")
        return await get(*args, **kwargs)

    store._finalize_from_event_sync, store.get_run = lost_reply, unreadable
    runner = FinalRunner()
    record = await manager.start_run(runner=runner, key=KEY, message="synthetic", source_channel="test", run_config=RunConfig())
    async def wait():
        while record.run_id in manager._tasks:
            await asyncio.sleep(.005)
    await asyncio.wait_for(wait(), 3)
    store._finalize_from_event_sync, store.get_run = finalize, get
    assert (await store.get_run(record.run_id)).status.terminal
    assert record.run_id in manager._terminal_intents
    return record, runner


async def test_same_manager_delete_confirms_pending_before_removing_evidence(managers):
    manager = await managers()
    record, runner = await committed_but_unconfirmed(manager)
    result = await manager.delete_session_data(KEY)
    assert result.runs_deleted == result.run_events_deleted == 1
    assert record.run_id not in manager._terminal_intents
    await manager.shutdown(timeout=1)
    assert manager._shutdown_complete and runner.calls == 1


async def test_other_manager_delete_preserves_exact_resolution_receipt(managers):
    first, other = await managers(), await managers()
    record, runner = await committed_but_unconfirmed(first)
    result = await other.delete_session_data(KEY)
    assert result.runs_deleted == result.run_events_deleted == 1
    await first.shutdown(timeout=1)
    assert first._shutdown_complete and runner.calls == 1
    assert record.run_id not in first._terminal_intents


async def test_shutdown_retries_a_single_lease_stop_failure(managers):
    manager = await managers()
    original = manager.store._stop_instance_sync
    calls = 0

    def stop(*args):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise sqlite3.OperationalError("synthetic one-shot lease stop failure")
        return original(*args)

    manager.store._stop_instance_sync = stop
    with pytest.raises(sqlite3.OperationalError):
        await manager.shutdown(timeout=1)
    await manager.shutdown(timeout=1)
    assert manager._shutdown_complete and manager.store._closed
    assert calls == 2


async def test_other_process_delete_leaves_original_live_owner_receipt(managers, tmp_path):
    first = await managers()
    record, runner = await committed_but_unconfirmed(first)
    root = Path(__file__).resolve().parents[2]
    code = """
import asyncio,json,sys
from soulbot.runs import SQLiteRunStore,SessionKey,SessionRunManager
async def main():
    store=SQLiteRunStore(sys.argv[1]); manager=SessionRunManager(store,enable_heartbeat=False)
    result=await manager.delete_session_data(SessionKey('app','alice','terminal-delete'))
    await manager.shutdown()
    print(json.dumps({'deleted':result.runs_deleted,'closed':store._closed}))
asyncio.run(main())
"""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(root / "src") + os.pathsep + str(root))
    process = await asyncio.to_thread(
        subprocess.run, [sys.executable, "-B", "-X", "utf8", "-c", code, first.store.db_path],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=15,
    )
    assert process.returncode == 0, process.stderr
    assert json.loads(process.stdout) == {"deleted": 1, "closed": True}
    receipt = await first.store.get_deletion_receipt(record.run_id)
    assert receipt is not None and receipt.owner_instance_id == first.instance_id
    await first.shutdown(timeout=1)
    assert first._shutdown_complete and runner.calls == 1


async def test_receipt_contains_no_plaintext_payload_scope_or_error(managers):
    first, other = await managers(), await managers()
    record, _ = await committed_but_unconfirmed(first)
    await other.delete_session_data(KEY)
    with first.store._lock:
        row = first.store._connect().execute("SELECT * FROM session_run_deletions").fetchone()
    raw = json.dumps(dict(row))
    for private in ("SYNTHETIC PRIVATE BODY", KEY.app_name, KEY.user_id, KEY.session_id):
        assert private not in raw
    assert row["receipt_version"] == 1 and row["deletion_kind"] == "SESSION_DELETE"
    assert row["reservation_id"] is row["reservation_owner_instance_id"] is None
    assert row["terminal_seq"] == 1
    assert len(row["session_key_hash"]) == len(row["terminal_signature"]) == 64
    assert row["run_id"] == record.run_id


@pytest.mark.parametrize("column,value", [
    ("owner_instance_id", "different-owner"), ("session_key_hash", "f" * 64),
    ("terminal_signature", "0" * 64), ("terminal_seq", 99),
    ("receipt_version", 2), ("deletion_kind", "UNSUPPORTED"),
])
async def test_conflicting_or_future_receipt_cannot_retire_intent(managers, column, value):
    first, other = await managers(), await managers()
    record, runner = await committed_but_unconfirmed(first)
    await other.delete_session_data(KEY)
    def corrupt(connection):
        connection.execute("PRAGMA ignore_check_constraints=ON")
        try:
            connection.execute(f"UPDATE session_run_deletions SET {column}=?", (value,))
        finally:
            connection.execute("PRAGMA ignore_check_constraints=OFF")
    first.store._transaction(corrupt)
    assert not await first._settle_terminal(record.run_id)
    assert record.run_id in first._terminal_intents and runner.calls == 1


async def test_missing_run_without_receipt_is_not_a_success(managers):
    first = await managers()
    record, _ = await committed_but_unconfirmed(first)
    first.store._transaction(lambda db: db.execute("DELETE FROM session_runs"))
    assert await first.store.get_deletion_receipt(record.run_id) is None
    assert not await first._settle_terminal(record.run_id)
    assert record.run_id in first._terminal_intents


async def test_reserved_only_is_never_committed_deletion_evidence(managers):
    first, other = await managers(), await managers()
    record, _ = await committed_but_unconfirmed(first)
    async with other.store.deletion_capacity_reservation(KEY, other.instance_id):
        assert await other.store.get_deletion_receipt(record.run_id) is None
        # Unknown/manual disappearance, not the authorized commit transition.
        other.store._transaction(lambda db: db.execute("DELETE FROM session_runs"))
        assert not await first._settle_terminal(record.run_id)
    assert record.run_id in first._terminal_intents


async def test_same_manager_unconfirmed_intent_refuses_callback(managers):
    first = await managers()
    record, _ = await committed_but_unconfirmed(first)
    get = first.store.get_run
    async def unreadable(*_args, **_kwargs):
        raise sqlite3.OperationalError("synthetic still unreadable")
    first.store.get_run = unreadable
    calls = []
    async def callback():
        calls.append(True)
    with pytest.raises(TerminalReconciliationPendingError):
        await first.delete_session_data(KEY, delete_persisted_session=callback)
    first.store.get_run = get
    assert not calls and (await get(record.run_id)) is not None


async def test_capacity_refuses_before_external_session_callback(managers):
    first, other = await managers(), await managers()
    record, _ = await committed_but_unconfirmed(first)
    other.store._deletion_receipt_limit = 0
    calls = []
    async def callback():
        calls.append(True)
    with pytest.raises(RunDeletionCapacityError):
        await other.delete_session_data(KEY, delete_persisted_session=callback)
    assert not calls and await first.store.get_run(record.run_id) is not None
    assert record.run_id in first._terminal_intents
    assert await first.store.get_deletion_receipt(record.run_id) is None


async def test_callback_failure_releases_reservation_and_keeps_run(managers):
    first, other = await managers(), await managers()
    record, _ = await committed_but_unconfirmed(first)
    async def callback():
        raise RuntimeError("synthetic callback refused")
    with pytest.raises(RuntimeError, match="callback refused"):
        await other.delete_session_data(KEY, delete_persisted_session=callback)
    assert await first.store.get_run(record.run_id) is not None
    assert first.store._connect().execute("SELECT COUNT(*) FROM session_run_deletions").fetchone()[0] == 0


async def test_delete_rollback_does_not_publish_a_committed_receipt(managers):
    first, other = await managers(), await managers()
    record, _ = await committed_but_unconfirmed(first)
    other.store._connect().execute("CREATE TRIGGER fail_delete BEFORE DELETE ON session_runs BEGIN SELECT RAISE(ABORT, 'synthetic delete failure'); END")
    try:
        with pytest.raises(sqlite3.IntegrityError, match="synthetic delete failure"):
            await other.delete_session_data(KEY)
    finally:
        other.store._connect().execute("DROP TRIGGER fail_delete")
    assert await first.store.get_run(record.run_id) is not None
    assert await first.store.get_deletion_receipt(record.run_id) is None
    assert len(await first.store.list_events(record.run_id, key=KEY)) == 1


async def test_own_cleanup_keeps_pending_other_cleanup_cannot_drop_it(managers):
    first, other = await managers(), await managers()
    record, _ = await committed_but_unconfirmed(first)
    await other.delete_session_data(KEY)
    await first._prune_own_deletion_receipts()
    await other._prune_own_deletion_receipts()
    assert await first.store.get_deletion_receipt(record.run_id) is not None
    assert await first._settle_terminal(record.run_id)
    await first._prune_own_deletion_receipts()
    assert await first.store.get_deletion_receipt(record.run_id) is None


async def test_stop_response_loss_is_idempotent_and_retryable(managers):
    manager = await managers()
    original = manager.store._stop_instance_sync
    times = []
    def stop(*args):
        original(*args)
        stopped = manager.store._connect().execute("SELECT stopped_at FROM runtime_instances WHERE instance_id=?", (manager.instance_id,)).fetchone()[0]
        times.append(stopped)
        if len(times) == 1:
            raise sqlite3.OperationalError("synthetic stopped COMMIT reply lost")
    manager.store._stop_instance_sync = stop
    with pytest.raises(sqlite3.OperationalError):
        await manager.shutdown(timeout=1)
    assert not manager.store._closed and not manager._shutdown_complete
    await manager.shutdown(timeout=1)
    assert manager._shutdown_complete and times[0] == times[1]


@pytest.mark.parametrize("change", ["column", "version"])
async def test_auxiliary_schema_is_strict_without_bumping_old_user_version(tmp_path, change):
    path = tmp_path / "compat.db"
    store = SQLiteRunStore(path)
    await store.initialize()
    assert store._connect().execute("PRAGMA user_version").fetchone()[0] == 3
    if change == "column":
        store._connect().execute("ALTER TABLE session_run_deletions ADD COLUMN unsupported TEXT")
    else:
        store._connect().execute("PRAGMA ignore_check_constraints=ON")
        store._connect().execute("INSERT INTO session_run_deletions VALUES ('r','o',?,NULL,?,0,2,'SESSION_DELETE',NULL,NULL)", ("0" * 64, "1" * 64))
        store._connect().execute("PRAGMA ignore_check_constraints=OFF")
    await store.close()
    reopened = SQLiteRunStore(path)
    try:
        with pytest.raises(RunIntegrityError, match="incompatible"):
            await reopened.initialize()
    finally:
        await reopened.close()


async def completed(manager, key):
    runner = FinalRunner()
    record = await manager.start_run(runner=runner, key=key, message="synthetic", source_channel="test", run_config=RunConfig())
    async def wait():
        while record.run_id in manager._tasks:
            await asyncio.sleep(.005)
    await asyncio.wait_for(wait(), 3)
    assert (await manager.store.get_run(record.run_id)).status.terminal
    return record


async def test_concurrent_capacity_reservation_refuses_second_callback(managers):
    owner, deleter = await managers(), await managers()
    second_key = next(SessionKey("app", "alice", f"other-{n}") for n in range(256) if _stripe(SessionKey("app", "alice", f"other-{n}")) != _stripe(KEY))
    first, second = await completed(owner, KEY), await completed(owner, second_key)
    deleter.store._deletion_receipt_limit = 1
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []
    async def first_callback():
        calls.append("first")
        entered.set()
        await release.wait()
    async def second_callback():
        calls.append("second")
    task = asyncio.create_task(deleter.delete_session_data(KEY, delete_persisted_session=first_callback))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        with pytest.raises(RunDeletionCapacityError):
            await deleter.delete_session_data(second_key, delete_persisted_session=second_callback)
        assert calls == ["first"]
        assert await owner.store.get_run(first.run_id) is not None
        assert await owner.store.get_run(second.run_id) is not None
    finally:
        release.set()
        await task
    assert await owner.store.get_run(first.run_id) is None
    await owner._prune_own_deletion_receipts()
    assert await owner.store.get_deletion_receipt(first.run_id) is None
    await deleter.delete_session_data(second_key, delete_persisted_session=second_callback)
    assert calls == ["first", "second"]


async def test_cancelled_delete_drains_exactly_one_reserved_callback(managers):
    owner, deleter = await managers(), await managers()
    record, runner = await committed_but_unconfirmed(owner)
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []
    async def callback():
        calls.append(True)
        entered.set()
        await release.wait()
    task = asyncio.create_task(deleter.delete_session_data(KEY, delete_persisted_session=callback))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        await asyncio.sleep(.02)
        assert not task.done() and await owner.store.get_run(record.run_id) is not None
        task.cancel()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert calls == [True] and runner.calls == 1
    assert await owner.store.get_run(record.run_id) is None
    assert await owner._settle_terminal(record.run_id)


async def test_crashed_reserver_is_not_proof_and_dead_reservation_is_reclaimed(managers, tmp_path):
    owner, deleter = await managers(), await managers()
    record = await completed(owner, KEY)
    root = Path(__file__).resolve().parents[2]
    code = """
import asyncio,os,sys
from soulbot.runs import SQLiteRunStore,SessionKey,SessionRunManager
async def main():
    store=SQLiteRunStore(sys.argv[1]); manager=SessionRunManager(store,enable_heartbeat=False)
    await manager.start()
    async with store.deletion_capacity_reservation(SessionKey('app','alice','terminal-delete'), manager.instance_id):
        os._exit(0)
asyncio.run(main())
"""
    process = await asyncio.to_thread(
        subprocess.run, [sys.executable, "-B", "-X", "utf8", "-c", code, owner.store.db_path],
        cwd=tmp_path, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(root / "src") + os.pathsep + str(root)),
        capture_output=True, text=True, timeout=15,
    )
    assert process.returncode == 0, process.stderr
    assert await owner.store.get_run(record.run_id) is not None
    assert await owner.store.get_deletion_receipt(record.run_id) is None
    assert owner.store._connect().execute("SELECT COUNT(*) FROM session_run_deletions WHERE deletion_kind='DELETE_RESERVED'").fetchone()[0] == 1
    deleter.store._deletion_receipt_limit = 1
    assert (await deleter.delete_session_data(KEY)).runs_deleted == 1
    assert await owner.store.get_deletion_receipt(record.run_id) is not None


async def test_retained_deleted_run_id_cannot_be_reused(managers):
    owner, other = await managers(), await managers()
    record, _ = await committed_but_unconfirmed(owner)
    await other.delete_session_data(KEY)
    with pytest.raises(RunIntegrityError, match="cannot be reused"):
        await owner.store.create_run(run_id=record.run_id, key=KEY, source_channel="test", owner_instance_id=owner.instance_id)


@pytest.mark.parametrize("column,value", [
    ("status", "FAILED"), ("error_code", "different-error"),
    ("canonical_event_id", "different-canonical"), ("functional_status", "FAIL"),
    ("functional_error_code", "different-functional-error"),
])
async def test_full_committed_terminal_signature_must_match_retained_intent(managers, column, value):
    owner, other = await managers(), await managers()
    record, _ = await committed_but_unconfirmed(owner)
    owner.store._transaction(lambda db: db.execute(f"UPDATE session_runs SET {column}=? WHERE run_id=?", (value, record.run_id)))
    await other.delete_session_data(KEY)
    assert not await owner._settle_terminal(record.run_id)
    assert record.run_id in owner._terminal_intents


async def test_cancelled_shutdown_drains_lease_stop_and_does_not_repeat_it(managers):
    manager = await managers()
    original = manager.store._stop_instance_sync
    entered, release = threading.Event(), threading.Event()
    calls = []
    def stop(*args):
        calls.append(True)
        entered.set()
        assert release.wait(3)
        return original(*args)
    manager.store._stop_instance_sync = stop
    task = asyncio.create_task(manager.shutdown(timeout=1))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        await asyncio.sleep(.02)
        assert not task.done() and not manager.store._closed
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert manager._shutdown_complete and manager.store._closed and calls == [True]
    await manager.shutdown()
    assert calls == [True]
