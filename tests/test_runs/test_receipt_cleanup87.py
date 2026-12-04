"""Managed receipt cleanup has closed positive eligibility, never future authority."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import os
import socket
import sqlite3
import threading
import time

import pytest

from soulbot.agents import BaseAgent, RunConfig
from soulbot.events import Content, Event, Part
from soulbot.runners import Runner
from soulbot.runs import RunStatus, SessionKey, SessionRunManager, SQLiteRunStore
from soulbot.runs.models import RunIntegrityError
from soulbot.sessions import DatabaseSessionService


class FinalAgent(BaseAgent):
    calls: int = 0

    async def _run_async_impl(self, ctx):
        self.calls += 1
        yield Event(author=self.name, invocation_id=ctx.invocation_id,
                    content=Content(parts=[Part(text="synthetic known final")]))


class PublicCallGateStore(SQLiteRunStore):
    """Pause real public methods; do not change SQL results or Manager state."""

    def __init__(self, path, *, lost_ack):
        super().__init__(path)
        self.lost_ack = lost_ack
        self.first_cleanup = True
        self.cleanup_entered, self.cleanup_release = asyncio.Event(), asyncio.Event()
        self.b_committed, self.b_ack_release = asyncio.Event(), asyncio.Event()
        self.producer_a = self.producer_b = None
        self.b_cleanup_entered = asyncio.Event()

    async def prune_own_deletion_receipts(self, owner_instance_id, protected_run_ids, *, limit=1000):
        if self.first_cleanup:
            self.first_cleanup = False
            self.producer_a = asyncio.current_task()
            self.cleanup_entered.set()
            await self.cleanup_release.wait()
        else:
            self.producer_b = asyncio.current_task()
            self.b_cleanup_entered.set()
        return await super().prune_own_deletion_receipts(owner_instance_id, protected_run_ids, limit=limit)

    async def finalize_from_event(self, *args, **kwargs):
        result = await super().finalize_from_event(*args, **kwargs)
        if result.key.session_id == "B":
            self.b_committed.set()
            await self.b_ack_release.wait()
            if self.lost_ack:
                raise sqlite3.OperationalError("synthetic acknowledgement lost after real COMMIT")
        return result


async def current_cutoff(record):
    async def waiting():
        while time.time() <= record.finalized_at:
            await asyncio.sleep(.001)

    await asyncio.wait_for(waiting(), 2)
    return time.time()


@pytest.mark.parametrize("late_cleanup,lost_ack,deletion", [
    (False, True, "explicit_prune"), (True, False, "explicit_prune"),
    (True, True, "explicit_prune"), (True, True, "session_delete"),
])
async def test_original86_four_controls(tmp_path, late_cleanup, lost_ack, deletion):
    store = PublicCallGateStore(tmp_path / "runs.db", lost_ack=lost_ack)
    manager = SessionRunManager(store, enable_heartbeat=False)
    sessions = DatabaseSessionService(str(tmp_path / "sessions.db"))
    agents = [FinalAgent(name="Synthetic", engine_backend=None) for _ in range(2)]
    runners = [Runner(agent=a, app_name="app", session_service=sessions) for a in agents]
    keys = [SessionKey("app", "alice", name) for name in ("A", "B")]
    maintenance = SQLiteRunStore(store.db_path)
    deleter = None
    try:
        await manager.start_run(runner=runners[0], key=keys[0], message="synthetic A",
                                source_channel="test", run_config=RunConfig())
        await asyncio.wait_for(store.cleanup_entered.wait(), 5)
        if not late_cleanup:
            store.cleanup_release.set()
            await store.producer_a
        record_b = await manager.start_run(runner=runners[1], key=keys[1], message="synthetic B",
                                           source_channel="test", run_config=RunConfig())
        await asyncio.wait_for(store.b_committed.wait(), 5)
        terminal = await store.get_run(record_b.run_id)
        if deletion == "explicit_prune":
            await maintenance.initialize()
            assert await maintenance.prune_terminal_runs(older_than=await current_cutoff(terminal)) == 2
        else:
            deleter = SessionRunManager(maintenance, enable_heartbeat=False)
            await deleter.start()
            deleted = await deleter.delete_session_data(
                keys[1], delete_persisted_session=lambda: sessions.delete_session("app", "alice", "B"),
            )
            assert deleted.runs_deleted == 1
        proof = await store.get_deletion_receipt(record_b.run_id)
        assert proof.owner_instance_id == manager.instance_id
        if late_cleanup:
            store.cleanup_release.set()
            await store.producer_a
        store.b_ack_release.set()
        await asyncio.wait_for(store.b_cleanup_entered.wait(), 5)
        await store.producer_b
        stats = await manager.get_stats()
        shutdown_error = None
        try:
            await manager.shutdown(timeout=.25)
        except TimeoutError as exc:
            shutdown_error = str(exc)
        assert stats["pending_terminal_reconciliations"] == 0
        assert shutdown_error is None
        assert [a.calls for a in agents] == [1, 1]
        assert len((await sessions.get_session("app", "alice", "A")).events) == 2
        b = await sessions.get_session("app", "alice", "B")
        assert b is None if deletion == "session_delete" else len(b.events) == 2
        assert manager.retention_days == 30
    finally:
        store.cleanup_release.set()
        store.b_ack_release.set()
        for producer in (store.producer_a, store.producer_b):
            if producer is not None:
                await asyncio.gather(producer, return_exceptions=True)
        if deleter is not None and not maintenance._closed:
            await deleter.shutdown(timeout=1)
        elif not maintenance._closed:
            await maintenance.close()
        if not store._closed:
            # Preserve unresolved baseline-red intent; close only this synthetic
            # owner's disposable Store through its public methods.
            await store.stop_instance(manager.instance_id)
            await store.close()


@pytest.fixture
async def store(tmp_path):
    value = SQLiteRunStore(tmp_path / "store.db")
    await value.initialize()
    for owner in ("owner-A", "owner-B"):
        await value.register_instance(owner, pid=os.getpid(), host=socket.gethostname(), port=None)
    yield value
    if not value._closed:
        await value.stop_instance("owner-A")
        await value.stop_instance("owner-B")
        await value.close()


async def make_proof(store, *, run_id="one", owner="owner-A", key=None,
                     status=RunStatus.COMPLETED, cause="prune"):
    key = key or SessionKey("app", "alice", run_id)
    await store.create_run(run_id=run_id, key=key, source_channel="test", owner_instance_id=owner)
    terminal = await store.finish_run(run_id, owner_instance_id=owner, status=status)
    if cause == "prune":
        await store.prune_terminal_runs(older_than=await current_cutoff(terminal))
    else:
        await store.delete_session_data(key)
    return await store.get_deletion_receipt(run_id)


@pytest.mark.parametrize("replacement", ["owner", "key", "status", "cause", "time"])
async def test_positive_candidate_does_not_authorize_replaced_receipt(store, replacement):
    first = await make_proof(store)
    candidates = await store.get_own_deletion_receipt_candidates("owner-A")
    assert candidates == (first,)
    assert await store.prune_own_deletion_receipts("owner-A", frozenset()) == 1
    kwargs = {
        "owner": "owner-B" if replacement == "owner" else "owner-A",
        "key": SessionKey("other-app", "bob", "different") if replacement == "key" else None,
        "status": RunStatus.FAILED if replacement == "status" else RunStatus.COMPLETED,
        "cause": "session" if replacement == "cause" else "prune",
    }
    # The time-only case uses the real clock, not a patched timestamp or SQL row.
    await current_cutoff(type("ReceiptClock", (), {"finalized_at": first.deleted_at})())
    current = await make_proof(store, **kwargs)
    assert current != first
    assert await store.prune_deletion_receipt_candidates("owner-A", candidates) == 0
    assert await store.get_deletion_receipt("one") == current


async def test_snapshot_excludes_future_receipts_and_empty_does_not_fallback(store):
    empty = await store.get_own_deletion_receipt_candidates("owner-A")
    assert empty == ()
    first = await make_proof(store)
    assert await store.prune_deletion_receipt_candidates("owner-A", empty) == 0
    assert await store.get_deletion_receipt("one") == first
    candidates = await store.get_own_deletion_receipt_candidates("owner-A")
    second = await make_proof(store, run_id="two")
    assert await store.prune_deletion_receipt_candidates("owner-A", candidates) == 1
    assert await store.get_deletion_receipt("one") is None
    assert await store.get_deletion_receipt("two") == second


@pytest.mark.parametrize("change", ["owner", "kind", "version", "duplicate", "mutable", "oversize"])
async def test_unknown_or_nonfrozen_candidate_authority_is_rejected(store, change):
    first = await make_proof(store)
    values = (first,)
    if change == "owner":
        values = (replace(first, owner_instance_id="owner-B"),)
    elif change == "kind":
        values = (replace(first, deletion_kind="UNKNOWN"),)
    elif change == "version":
        values = (replace(first, receipt_version=2),)
    elif change == "duplicate":
        values = (first, first)
    elif change == "mutable":
        values = [first]
    else:
        values = (first,) * 10001
    with pytest.raises(RunIntegrityError, match="candidate"):
        await store.prune_deletion_receipt_candidates("owner-A", values)
    assert await store.get_deletion_receipt("one") == first


async def test_unknown_or_owner_mismatched_envelope_never_falls_back(store):
    first = await make_proof(store)
    token = store._receipt_cleanup.set(object())  # Synthetic malformed protocol envelope, not production state.
    try:
        with pytest.raises(RunIntegrityError, match="operation owner"):
            await store.prune_own_deletion_receipts("owner-A", frozenset())
    finally:
        store._receipt_cleanup.reset(token)
    envelope = store._receipt_cleanup_envelope("owner-A", (first,))
    token = store._receipt_cleanup.set(envelope)
    try:
        with pytest.raises(RunIntegrityError, match="operation owner"):
            await store.prune_own_deletion_receipts("owner-B", frozenset())
    finally:
        store._receipt_cleanup.reset(token)
    assert await store.get_deletion_receipt("one") == first


async def test_bare_negative_cleanup_retains_its_explicit_legacy_contract(store):
    first = await make_proof(store)
    assert await store.prune_own_deletion_receipts("owner-A", frozenset({first.run_id})) == 0
    assert await store.prune_own_deletion_receipts("owner-B", frozenset()) == 0
    assert await store.prune_own_deletion_receipts("owner-A", frozenset()) == 1
    assert await store.get_deletion_receipt(first.run_id) is None


async def test_shared_store_concurrent_owners_do_not_share_candidate_context(store):
    one = await make_proof(store)
    two = await make_proof(store, run_id="two", owner="owner-B")
    results = await asyncio.gather(
        store.prune_deletion_receipt_candidates("owner-A", (one,)),
        store.prune_deletion_receipt_candidates("owner-B", (two,)),
    )
    assert results == [1, 1]
    assert await store.get_deletion_receipt("one") is None
    assert await store.get_deletion_receipt("two") is None
    assert store._receipt_cleanup.get() is None


async def test_to_thread_context_and_reused_worker_do_not_retain_empty_authority(tmp_path):
    loop = asyncio.get_running_loop()
    with ThreadPoolExecutor(max_workers=1) as executor:
        loop.set_default_executor(executor)
        store = SQLiteRunStore(tmp_path / "worker.db")
        try:
            await store.initialize()
            await store.register_instance("owner-A", pid=os.getpid(), host=socket.gethostname(), port=None)
            proof = await make_proof(store)
            original = store._prune_own_deletion_receipts_sync
            observed = []

            def traced(*args):
                envelope = store._receipt_cleanup.get()
                observed.append((threading.get_ident(), envelope is None,
                                 None if envelope is None else len(envelope.candidates)))
                return original(*args)

            store._prune_own_deletion_receipts_sync = traced
            assert await store.prune_deletion_receipt_candidates("owner-A", ()) == 0
            assert await store.get_deletion_receipt(proof.run_id) == proof
            assert await store.prune_own_deletion_receipts("owner-A", frozenset()) == 1
            assert observed[0][0] == observed[1][0]
            assert observed[0][1:] == (False, 0) and observed[1][1:] == (True, None)
            assert store._receipt_cleanup.get() is None
        finally:
            await store.stop_instance("owner-A")
            await store.close()


async def test_blocking_wrapper_reuses_public_seam_and_resets_context_after_failure(store):
    proof = await make_proof(store)
    original = store.prune_own_deletion_receipts_blocking
    observed = []

    def fail(*args, **kwargs):
        observed.append(store._receipt_cleanup.get())
        raise sqlite3.OperationalError("synthetic public blocking failure")

    store.prune_own_deletion_receipts_blocking = fail
    try:
        with pytest.raises(sqlite3.OperationalError, match="blocking failure"):
            store.prune_deletion_receipt_candidates_blocking("owner-A", (proof,))
        assert len(observed) == 1 and observed[0].candidates == (proof,)
        assert store._receipt_cleanup.get() is None
    finally:
        store.prune_own_deletion_receipts_blocking = original
    assert store.prune_deletion_receipt_candidates_blocking("owner-A", ()) == 0
    assert store.prune_own_deletion_receipts_blocking("owner-A", frozenset()) == 1


async def test_candidate_delete_failure_rolls_back_and_context_is_reset(store):
    one, two = await make_proof(store), await make_proof(store, run_id="two")
    store._transaction(lambda db: db.execute(
        "CREATE TEMP TRIGGER reject_cleanup BEFORE DELETE ON session_run_deletions "
        "WHEN OLD.run_id='two' BEGIN SELECT RAISE(ABORT,'synthetic cleanup failure'); END",
    ))
    with pytest.raises(sqlite3.IntegrityError, match="cleanup failure"):
        await store.prune_deletion_receipt_candidates("owner-A", (one, two))
    assert store._receipt_cleanup.get() is None
    assert await store.get_deletion_receipt("one") == one
    assert await store.get_deletion_receipt("two") == two
    store._transaction(lambda db: db.execute("DROP TRIGGER reject_cleanup"))
    assert await store.prune_deletion_receipt_candidates("owner-A", (one, two)) == 2


@pytest.mark.parametrize("worker_failure", [False, True])
async def test_managed_cleanup_cancel_drains_before_context_reset(store, worker_failure):
    proof = await make_proof(store)
    original = store._prune_own_deletion_receipts_sync
    entered, release = threading.Event(), threading.Event()
    observed = []

    def blocked(*args):
        entered.set()
        assert release.wait(5)
        observed.append(store._receipt_cleanup.get())
        result = original(*args)
        if worker_failure:
            raise sqlite3.OperationalError("synthetic acknowledgement failure")
        return result

    store._prune_own_deletion_receipts_sync = blocked
    task = asyncio.create_task(store.prune_deletion_receipt_candidates("owner-A", (proof,)))
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        task.cancel()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError) as cancelled:
            await task
        if worker_failure:
            assert isinstance(cancelled.value.__cause__, sqlite3.OperationalError)
        assert observed[0].candidates == (proof,)
        assert await store.get_deletion_receipt(proof.run_id) is None
        assert store._receipt_cleanup.get() is None
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        store._prune_own_deletion_receipts_sync = original


class HeartbeatGateStore(SQLiteRunStore):
    def __init__(self, path):
        super().__init__(path)
        self.first_blocking_cleanup = True
        self.heartbeat_entered, self.heartbeat_release = threading.Event(), threading.Event()
        self.heartbeat_finished = threading.Event()
        self.committed, self.ack_release = asyncio.Event(), asyncio.Event()

    def prune_own_deletion_receipts_blocking(self, *args, **kwargs):
        if self.first_blocking_cleanup:
            self.first_blocking_cleanup = False
            self.heartbeat_entered.set()
            assert self.heartbeat_release.wait(5)
            result = super().prune_own_deletion_receipts_blocking(*args, **kwargs)
            self.heartbeat_finished.set()
            return result
        return super().prune_own_deletion_receipts_blocking(*args, **kwargs)

    async def finalize_from_event(self, *args, **kwargs):
        await super().finalize_from_event(*args, **kwargs)
        self.committed.set()
        await self.ack_release.wait()
        raise sqlite3.OperationalError("synthetic post-COMMIT loss")


async def test_real_heartbeat_stale_empty_scan_cannot_delete_future_pending_receipt(tmp_path):
    store = HeartbeatGateStore(tmp_path / "heartbeat.db")
    manager = SessionRunManager(store, heartbeat_seconds=.01)
    sessions = DatabaseSessionService(str(tmp_path / "sessions.db"))
    agent = FinalAgent(name="Synthetic", engine_backend=None)
    runner = Runner(agent=agent, app_name="app", session_service=sessions)
    try:
        await manager.start()
        assert await asyncio.to_thread(store.heartbeat_entered.wait, 3)
        record = await manager.start_run(runner=runner, key=SessionKey("app", "alice", "B"),
                                         message="synthetic", source_channel="test", run_config=RunConfig())
        await asyncio.wait_for(store.committed.wait(), 5)
        terminal = await store.get_run(record.run_id)
        assert await store.prune_terminal_runs(older_than=await current_cutoff(terminal)) == 1
        store.heartbeat_release.set()
        assert await asyncio.to_thread(store.heartbeat_finished.wait, 3)
        assert await store.get_deletion_receipt(record.run_id) is not None
        store.ack_release.set()
        await manager.shutdown(timeout=2)
        assert manager._shutdown_complete and agent.calls == 1
    finally:
        store.heartbeat_release.set()
        store.ack_release.set()
        if not store._closed:
            await manager.shutdown(timeout=2)
