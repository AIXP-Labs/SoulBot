"""Journal maintenance preserves exact terminal settlement, never execution work."""

import asyncio
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time
import uuid

import pytest

from soulbot.agents import BaseAgent, RunConfig
from soulbot.events import Content, Event, Part
from soulbot.runners import Runner
from soulbot.runs import RunDeletionCapacityError, RunStatus, SessionKey, SessionRunManager, SQLiteRunStore
from soulbot.runs.deletion_receipt import TERMINAL_PRUNE_MARKER, session_key_hash, terminal_signature
from soulbot.runs.models import RunIntegrityError
from soulbot.sessions import DatabaseSessionService


KEY = SessionKey("app", "alice", "prune-settlement")


class FinalAgent(BaseAgent):
    calls: int = 0

    async def _run_async_impl(self, ctx):
        self.calls += 1
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            content=Content(parts=[Part(text="synthetic final body")]),
        )


@pytest.fixture
async def owned(tmp_path):
    managers = []
    releases = []

    async def make(*, db_path=None, retention_days=30):
        index = len(managers)
        store = SQLiteRunStore(db_path or tmp_path / f"runs-{index}.db")
        manager = SessionRunManager(store, enable_heartbeat=False, retention_days=retention_days)
        manager._terminal_retry_attempts = 2
        manager._terminal_retry_delay = .001
        managers.append(manager)
        await manager.start()
        return manager

    yield make, releases
    for release in releases:
        release.set()
    for manager in managers:
        await wait_idle(manager)
        if not manager.store._closed:
            # Baseline-red and corruption controls keep their unresolved intent.
            # Only this disposable owner's public Store is closed; do not erase it.
            await manager.store.stop_instance(manager.instance_id)
            await manager.store.close()


async def wait_idle(manager):
    async def wait():
        while manager._tasks:
            await asyncio.sleep(.001)

    await asyncio.wait_for(wait(), 5)


async def current_cutoff(record):
    async def wait():
        while time.time() <= record.finalized_at:
            await asyncio.sleep(.001)

    await asyncio.wait_for(wait(), 2)
    return time.time()


async def held_final(manager, releases, tmp_path, *, lose_ack, key=KEY):
    session_service = DatabaseSessionService(str(tmp_path / f"sessions-{key.session_id}.db"))
    agent = FinalAgent(name="AuditAgent", engine_backend=None)
    runner = Runner(agent=agent, app_name=key.app_name, session_service=session_service)
    original = SQLiteRunStore.finalize_from_event.__get__(manager.store)
    committed, release = asyncio.Event(), asyncio.Event()
    releases.append(release)

    async def delayed(*args, **kwargs):
        result = await original(*args, **kwargs)
        committed.set()
        await release.wait()
        if lose_ack:
            raise sqlite3.OperationalError("synthetic post-COMMIT acknowledgement loss")
        return result

    manager.store.finalize_from_event = delayed
    record = await manager.start_run(
        runner=runner, key=key, message="synthetic input", source_channel="test", run_config=RunConfig(),
    )
    producer = manager._tasks.get(record.run_id)
    assert producer is not None, "producer exited before the fixture observed its terminal commit"
    commit_waiter = asyncio.create_task(committed.wait())
    try:
        # This bounds fixture setup. The explicit Stop and cleanup budgets below
        # still measure the operation under test.
        done, _ = await asyncio.wait(
            {commit_waiter, producer.task}, timeout=15, return_when=asyncio.FIRST_COMPLETED,
        )
        if producer.task in done:
            producer.task.result()
            pytest.fail("producer exited without holding a committed terminal run")
        assert commit_waiter in done, "fixture did not observe terminal commit within setup budget"
    finally:
        commit_waiter.cancel()
        await asyncio.gather(commit_waiter, return_exceptions=True)
    terminal = await manager.store.get_run(record.run_id)
    assert terminal.status.terminal and agent.calls == 1
    return record, terminal, release, agent, session_service


@pytest.mark.parametrize("prune,lose_ack", [(False, True), (True, False), (True, True)])
async def test_real_commit_prune_ack_controls(owned, tmp_path, prune, lose_ack):
    make, releases = owned
    manager = await make()
    record, terminal, release, agent, sessions = await held_final(
        manager, releases, tmp_path, lose_ack=lose_ack,
    )
    if prune:
        assert await manager.store.prune_terminal_runs(older_than=await current_cutoff(terminal)) == 1
    release.set()
    await wait_idle(manager)
    assert (await manager.get_stats())["pending_terminal_reconciliations"] == 0
    current = await sessions.get_session(KEY.app_name, KEY.user_id, KEY.session_id)
    assert len(current.events) == 2 and agent.calls == 1
    assert manager.retention_days == 30
    await manager.shutdown(timeout=1)
    assert manager.store._closed and manager._shutdown_complete
    assert record.run_id not in manager._terminal_intents


async def terminal_row(manager, *, key=KEY, status=RunStatus.COMPLETED, now=None):
    run_id = str(uuid.uuid4())
    await manager.store.create_run(
        run_id=run_id, key=key, source_channel="test", owner_instance_id=manager.instance_id, now=now,
    )
    return await manager.store.finish_run(
        run_id, owner_instance_id=manager.instance_id, status=status, now=now,
    )


def receipt_count(store):
    with store._lock:
        return store._connect().execute("SELECT COUNT(*) FROM session_run_deletions").fetchone()[0]


async def test_cross_manager_maintenance_retains_original_owner_and_session(owned, tmp_path):
    make, releases = owned
    first = await make()
    record, terminal, release, agent, sessions = await held_final(first, releases, tmp_path, lose_ack=True)
    other = await make(db_path=first.store.db_path)
    assert await other.store.prune_terminal_runs(older_than=await current_cutoff(terminal)) == 1
    proof = await first.store.get_deletion_receipt(record.run_id)
    assert proof.owner_instance_id == first.instance_id != other.instance_id
    assert proof.session_key_hash == session_key_hash(KEY)
    assert proof.deletion_kind == "TERMINAL_PRUNE"
    await other.shutdown(timeout=1)
    assert await first.store.get_deletion_receipt(record.run_id) == proof
    release.set()
    await wait_idle(first)
    assert (await first.get_stats())["pending_terminal_reconciliations"] == 0
    assert agent.calls == 1 and len((await sessions.get_session(KEY.app_name, KEY.user_id, KEY.session_id)).events) == 2
    assert receipt_count(first.store) == 0
    await first.shutdown(timeout=1)


async def test_cross_process_prune_and_reopened_schema_reader(owned, tmp_path):
    make, releases = owned
    first = await make()
    record, terminal, release, agent, _ = await held_final(first, releases, tmp_path, lose_ack=True)
    await current_cutoff(terminal)
    code = """
import asyncio,json,sys,time
from soulbot.runs import SQLiteRunStore
async def main():
    store=SQLiteRunStore(sys.argv[1])
    await store.initialize()
    removed=await store.prune_terminal_runs(older_than=time.time())
    proof=await store.get_deletion_receipt(sys.argv[2])
    await store.close()
    print(json.dumps({'removed':removed,'kind':proof.deletion_kind,'owner':proof.owner_instance_id}))
asyncio.run(main())
"""
    root = Path(__file__).resolve().parents[2]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(root / "src") + os.pathsep + str(root))
    process = await asyncio.to_thread(
        subprocess.run, [sys.executable, "-B", "-X", "utf8", "-c", code, first.store.db_path, record.run_id],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=15, check=False,
    )
    assert process.returncode == 0, process.stderr
    assert json.loads(process.stdout) == {"removed": 1, "kind": "TERMINAL_PRUNE", "owner": first.instance_id}
    reader = SQLiteRunStore(first.store.db_path)
    try:
        await reader.initialize()
        assert (await reader.get_deletion_receipt(record.run_id)).deletion_kind == "TERMINAL_PRUNE"
        with reader._lock:
            assert reader._connect().execute("PRAGMA user_version").fetchone()[0] == 3
    finally:
        await reader.close()
    release.set()
    await wait_idle(first)
    assert agent.calls == 1 and not first._terminal_intents
    await first.shutdown(timeout=1)


@pytest.mark.parametrize("column,value", [
    ("owner_instance_id", "wrong-owner"), ("session_key_hash", "f" * 64),
    ("terminal_signature", "0" * 64), ("terminal_seq", 99),
    ("reservation_id", None), ("reservation_id", "unknown-prune.v2"),
    ("reservation_owner_instance_id", "not-a-reservation"),
])
async def test_pruned_receipt_mismatch_cannot_retire_intent(owned, tmp_path, column, value):
    make, releases = owned
    manager = await make()
    record, terminal, release, agent, _ = await held_final(manager, releases, tmp_path, lose_ack=True)
    assert await manager.store.prune_terminal_runs(older_than=await current_cutoff(terminal)) == 1
    with manager.store._lock:
        original = dict(manager.store._connect().execute("SELECT * FROM session_run_deletions").fetchone())
    manager.store._transaction(lambda db: db.execute(f"UPDATE session_run_deletions SET {column}=?", (value,)))
    release.set()
    await wait_idle(manager)
    assert (await manager.get_stats())["pending_terminal_reconciliations"] == 1
    with pytest.raises(TimeoutError, match="terminal"):
        await manager.shutdown(timeout=.1)
    assert not manager._shutdown_complete and agent.calls == 1
    manager.store._transaction(lambda db: db.execute(
        f"UPDATE session_run_deletions SET {column}=?", (original[column],),
    ))
    await manager.shutdown(timeout=1)
    assert manager._shutdown_complete and record.run_id not in manager._terminal_intents


async def test_unknown_marker_is_rejected_when_store_reopens(owned):
    make, _ = owned
    manager = await make()
    terminal = await terminal_row(manager)
    await manager.store.prune_terminal_runs(older_than=await current_cutoff(terminal))
    manager.store._transaction(lambda db: db.execute(
        "UPDATE session_run_deletions SET reservation_id='unknown-prune.v2'",
    ))
    reader = SQLiteRunStore(manager.store.db_path)
    try:
        with pytest.raises(RunIntegrityError, match="version"):
            await reader.initialize()
    finally:
        await reader.close()


async def test_maintenance_carrier_and_signature_do_not_claim_session_deleted(owned):
    make, _ = owned
    manager = await make()
    terminal = await terminal_row(manager)
    await manager.store.prune_terminal_runs(older_than=await current_cutoff(terminal))
    proof = await manager.store.get_deletion_receipt(terminal.run_id)
    with manager.store._lock:
        physical = dict(manager.store._connect().execute("SELECT * FROM session_run_deletions").fetchone())
    assert physical["deletion_kind"] == "SESSION_DELETE"  # Existing schema-3 carrier, not logical cause.
    assert physical["reservation_id"] == TERMINAL_PRUNE_MARKER
    assert physical["reservation_owner_instance_id"] is None
    assert proof.deletion_kind == "TERMINAL_PRUNE"
    for private in (KEY.app_name, KEY.user_id, KEY.session_id, "synthetic final body"):
        assert private not in json.dumps(physical)
    values = dict(
        run_id=terminal.run_id, owner_instance_id=manager.instance_id, key=KEY,
        status=terminal.status, error_code=None, terminal_seq=None, canonical_event_id=None,
        functional_status=None, functional_error_code=None,
    )
    assert proof.terminal_signature == terminal_signature(**values, deletion_kind="TERMINAL_PRUNE")
    assert proof.terminal_signature != terminal_signature(**values)
    payload = {
        "version": 1, "run_id": terminal.run_id, "owner": manager.instance_id,
        "session_key_hash": session_key_hash(KEY), "status": terminal.status.value,
        "error_code": None, "terminal_seq": None, "canonical_event_id": None,
        "functional_status": None, "functional_error_code": None,
    }
    legacy_bytes = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()
    assert terminal_signature(**values) == hashlib.sha256(legacy_bytes).hexdigest()


async def test_capacity_failure_rolls_back_receipts_and_all_selected_runs(owned):
    make, _ = owned
    manager = await make()
    first = await terminal_row(manager)
    second = await terminal_row(manager)
    manager.store._deletion_receipt_limit = 1
    with pytest.raises(RunDeletionCapacityError, match="no Run was pruned"):
        await manager.store.prune_terminal_runs(older_than=await current_cutoff(second), limit=2)
    assert receipt_count(manager.store) == 0
    assert await manager.store.get_run(first.run_id) is not None
    assert await manager.store.get_run(second.run_id) is not None
    manager.store._deletion_receipt_limit = 2
    assert await manager.store.prune_terminal_runs(older_than=time.time(), limit=2) == 2


async def test_delete_worker_failure_rolls_back_new_receipt(owned):
    make, _ = owned
    manager = await make()
    terminal = await terminal_row(manager)
    manager.store._transaction(lambda db: db.execute(
        "CREATE TEMP TRIGGER fail_prune BEFORE DELETE ON session_runs "
        "BEGIN SELECT RAISE(ABORT, 'synthetic prune delete failure'); END",
    ))
    with pytest.raises(sqlite3.IntegrityError, match="synthetic prune"):
        await manager.store.prune_terminal_runs(older_than=await current_cutoff(terminal))
    assert receipt_count(manager.store) == 0
    assert await manager.store.get_run(terminal.run_id) is not None
    manager.store._transaction(lambda db: db.execute("DROP TRIGGER fail_prune"))
    assert await manager.store.prune_terminal_runs(older_than=time.time()) == 1


async def test_reserved_delete_is_skipped_without_starving_other_prunable_rows(owned):
    make, _ = owned
    manager = await make()
    reserved = await terminal_row(manager)
    other_key = SessionKey(KEY.app_name, KEY.user_id, "other-session")
    other = await terminal_row(manager, key=other_key)
    async with manager.store.deletion_capacity_reservation(KEY, manager.instance_id):
        assert await manager.store.prune_terminal_runs(older_than=await current_cutoff(other), limit=1) == 1
        assert await manager.store.get_run(reserved.run_id) is not None
        assert await manager.store.get_deletion_receipt(reserved.run_id) is None
        assert (await manager.store.get_deletion_receipt(other.run_id)).deletion_kind == "TERMINAL_PRUNE"
    assert await manager.store.prune_terminal_runs(older_than=time.time(), limit=1) == 1


@pytest.mark.parametrize("retention_days,removed", [(30, 1), (0, 0)])
async def test_default_and_disabled_manager_retention_are_unchanged(owned, retention_days, removed):
    make, _ = owned
    manager = await make(retention_days=retention_days)
    old = time.time() - 31 * 86400
    terminal = await terminal_row(manager, now=old)
    interrupted = await terminal_row(manager, status=RunStatus.INTERRUPTED, now=old)
    recent = await terminal_row(manager)
    await manager._prune_terminal_runs(time.time())
    assert (await manager.store.get_run(terminal.run_id) is None) is bool(removed)
    assert await manager.store.get_run(interrupted.run_id) is not None
    assert await manager.store.get_run(recent.run_id) is not None


async def test_no_heartbeat_producers_reclaim_confirmed_receipts_at_capacity(owned, tmp_path):
    make, releases = owned
    manager = await make()
    manager.store._deletion_receipt_limit = 1
    for index in range(3):
        key = SessionKey(KEY.app_name, KEY.user_id, f"repeat-{index}")
        _, terminal, release, agent, _ = await held_final(manager, releases, tmp_path, lose_ack=True, key=key)
        assert await manager.store.prune_terminal_runs(older_than=await current_cutoff(terminal)) == 1
        release.set()
        await wait_idle(manager)
        # Restore the public async seam before preparing another held request.
        manager.store.finalize_from_event = SQLiteRunStore.finalize_from_event.__get__(manager.store)
        assert receipt_count(manager.store) == 0 and agent.calls == 1
    assert not manager._terminal_intents


async def test_cleanup_failure_preserves_confirmed_outcome_and_allows_explicit_retry(owned, tmp_path):
    make, releases = owned
    manager = await make()
    _, terminal, release, agent, _ = await held_final(manager, releases, tmp_path, lose_ack=True)
    await manager.store.prune_terminal_runs(older_than=await current_cutoff(terminal))
    original = manager.store.prune_own_deletion_receipts

    async def failing(*_args, **_kwargs):
        raise sqlite3.OperationalError("synthetic cleanup failure")

    manager.store.prune_own_deletion_receipts = failing
    release.set()
    await wait_idle(manager)
    assert not manager._terminal_intents and agent.calls == 1
    assert receipt_count(manager.store) == 1
    manager.store.prune_own_deletion_receipts = original
    assert await manager.store.prune_own_deletion_receipts(manager.instance_id, frozenset()) == 1
    await manager.shutdown(timeout=1)
    assert manager._shutdown_complete


@pytest.mark.parametrize("worker_failure", [False, True])
async def test_cancelled_cleanup_stays_owned_and_drained_before_shutdown(owned, tmp_path, worker_failure):
    make, releases = owned
    manager = await make()
    record, terminal, release, agent, _ = await held_final(manager, releases, tmp_path, lose_ack=True)
    await manager.store.prune_terminal_runs(older_than=await current_cutoff(terminal))
    original = manager.store._prune_own_deletion_receipts_sync
    entered, unblock = threading.Event(), threading.Event()

    def blocked(*args):
        entered.set()
        assert unblock.wait(5)
        if worker_failure:
            raise sqlite3.OperationalError("synthetic cleanup failure after cancellation")
        return original(*args)

    manager.store._prune_own_deletion_receipts_sync = blocked
    try:
        release.set()
        assert await asyncio.to_thread(entered.wait, 3)
        producer = manager._tasks[record.run_id].task
        producer.cancel()
        producer.cancel()
        with pytest.raises(TimeoutError, match="execution did not drain"):
            await manager.shutdown(timeout=.05)
        assert record.run_id in manager._tasks and not producer.done()
        assert not manager.store._closed and not manager._shutdown_complete
        unblock.set()
        await wait_idle(manager)
        assert not manager._terminal_intents and agent.calls == 1
        assert producer.cancelled()
        await manager.shutdown(timeout=1)
        assert manager._shutdown_complete
    finally:
        unblock.set()
        manager.store._prune_own_deletion_receipts_sync = original


@pytest.mark.parametrize("worker_failure", [False, True])
async def test_cancelled_public_prune_drains_atomic_commit(owned, worker_failure):
    make, _ = owned
    manager = await make()
    terminal = await terminal_row(manager)
    cutoff = await current_cutoff(terminal)
    original = manager.store._prune_terminal_runs_sync
    entered, unblock = threading.Event(), threading.Event()

    def blocked(*args):
        entered.set()
        assert unblock.wait(5)
        result = original(*args)
        if worker_failure:
            raise sqlite3.OperationalError("synthetic prune acknowledgement failure after cancellation")
        return result

    manager.store._prune_terminal_runs_sync = blocked
    task = asyncio.create_task(manager.store.prune_terminal_runs(older_than=cutoff))
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        task.cancel()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        unblock.set()
        with pytest.raises(asyncio.CancelledError) as cancellation:
            await task
        if worker_failure:
            assert isinstance(cancellation.value.__cause__, sqlite3.OperationalError)
        assert await manager.store.get_run(terminal.run_id) is None
        assert (await manager.store.get_deletion_receipt(terminal.run_id)).deletion_kind == "TERMINAL_PRUNE"
    finally:
        unblock.set()
        await asyncio.gather(task, return_exceptions=True)
        manager.store._prune_terminal_runs_sync = original


async def test_live_external_owner_proof_requires_owner_cleanup(owned):
    make, _ = owned
    owner = await make()
    pruner = await make(db_path=owner.store.db_path)
    terminal = await terminal_row(owner)
    await pruner.store.prune_terminal_runs(older_than=await current_cutoff(terminal))
    assert await pruner.store.prune_own_deletion_receipts(pruner.instance_id, frozenset()) == 0
    assert await owner.store.prune_own_deletion_receipts(owner.instance_id, frozenset({terminal.run_id})) == 0
    assert await owner.store.prune_own_deletion_receipts(owner.instance_id, frozenset()) == 1


async def test_confirmed_producer_cleanup_protects_other_pending_run(owned, tmp_path):
    make, releases = owned
    manager = await make()
    one, first, release_one, agent_one, _ = await held_final(manager, releases, tmp_path, lose_ack=True)
    second_key = SessionKey(KEY.app_name, KEY.user_id, "still-pending")
    two, second, release_two, agent_two, _ = await held_final(
        manager, releases, tmp_path, lose_ack=True, key=second_key,
    )
    assert await manager.store.prune_terminal_runs(older_than=await current_cutoff(second)) == 2
    release_one.set()

    async def first_idle():
        while one.run_id in manager._tasks:
            await asyncio.sleep(.001)

    await asyncio.wait_for(first_idle(), 5)
    assert await manager.store.get_deletion_receipt(one.run_id) is None
    assert (await manager.store.get_deletion_receipt(two.run_id)).owner_instance_id == manager.instance_id
    assert two.run_id in manager._terminal_intents
    release_two.set()
    await wait_idle(manager)
    assert not manager._terminal_intents and receipt_count(manager.store) == 0
    assert agent_one.calls == agent_two.calls == 1
    assert first.run_id == one.run_id


async def test_prune_has_no_schema_or_journal_version_changes_and_keeps_limit_clamp(owned):
    make, _ = owned
    manager = await make()

    def schema():
        with manager.store._lock:
            db = manager.store._connect()
            return [tuple(row) for row in db.execute("SELECT * FROM sqlite_master ORDER BY type,name")]

    before = schema()
    await terminal_row(manager)
    last = await terminal_row(manager)
    assert await manager.store.prune_terminal_runs(older_than=await current_cutoff(last), limit=0) == 1
    assert await manager.store.prune_terminal_runs(older_than=time.time(), limit=1) == 1
    assert schema() == before
    with manager.store._lock:
        assert manager.store._connect().execute("PRAGMA user_version").fetchone()[0] == 3
