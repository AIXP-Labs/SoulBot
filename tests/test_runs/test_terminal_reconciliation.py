"""Terminal journal recovery never reruns an accepted execution."""
import asyncio
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest

from soulbot.agents.invocation_context import RunConfig
from soulbot.events import Content, Event, Part
from soulbot.runs import ActiveRunError, RunStatus, SQLiteRunStore, SessionKey, SessionRunManager
from soulbot.runs.models import ENGINE_FUNCTIONAL_OUTCOME_STATE_KEY, FunctionalStatus, RunIntegrityError, RunOwnershipError


KEY = SessionKey("app", "user", "terminal-recovery")


class SyntheticRunner:
    def __init__(self):
        self.ready = asyncio.Event()
        self.release = asyncio.Event()
        self.closed = asyncio.Event()
        self.calls = 0
        self.effects = 0
        self.stop_calls = 0
        self.reconcile_calls = 0
        self.final = Event(author="agent", invocation_id="synthetic-terminal", content=Content(parts=[Part(text="synthetic final")]))
        self.agent = SimpleNamespace(name="agent", cancel_callback=self)

    def on_stop_request(self, **_kwargs):
        self.stop_calls += 1
        return {}

    def __call__(self, **_kwargs):
        self.reconcile_calls += 1
        return {}

    async def run(self, **_kwargs):
        self.calls += 1
        self.effects += 1
        try:
            yield Event(author="agent", invocation_id="synthetic-terminal", partial=True, content=Content(parts=[Part(text="synthetic prefix")]))
            self.ready.set()
            await self.release.wait()
            yield self.final
        finally:
            self.closed.set()


@pytest.fixture
async def subject(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs.db")
    manager = SessionRunManager(store, enable_heartbeat=False)
    manager._terminal_retry_attempts = 3
    manager._terminal_retry_delay = .001
    originals = {name: getattr(store, name) for name in ("_finish_run_sync", "_finalize_from_event_sync", "_append_event_sync")}
    yield manager, store
    for name, value in originals.items():
        setattr(store, name, value)
    await manager.shutdown()


async def launch(manager):
    runner = SyntheticRunner()
    run = await manager.start_run(runner=runner, key=KEY, message="synthetic", source_channel="test", run_config=RunConfig())
    await asyncio.wait_for(runner.ready.wait(), 3)
    return run, runner


async def settled(manager, run_id):
    async def poll():
        while run_id in manager._tasks:
            await asyncio.sleep(.005)
    await asyncio.wait_for(poll(), 4)


def fail_write(store, name, *, count=None, committed=False):
    original = getattr(store, name)
    calls = []

    def replacement(*args):
        calls.append(args)
        if count is None or len(calls) <= count:
            if committed:
                original(*args)
            raise sqlite3.OperationalError("synthetic transient write failure")
        return original(*args)

    setattr(store, name, replacement)
    return original, calls


async def test_single_cancel_finish_failure_reconciles_without_second_stop(subject):
    manager, store = subject
    run, runner = await launch(manager)
    _, calls = fail_write(store, "_finish_run_sync", count=1)
    result = await manager.cancel_run(run.run_id, key=KEY)
    assert result.status is RunStatus.CANCELLED
    assert result.error_code == "RUN_CANCELLED"
    assert len(calls) == 2
    assert runner.calls == runner.effects == runner.stop_calls == runner.reconcile_calls == 1
    stats = await manager.get_stats()
    assert stats["journal_write_failures_total"] == 1
    assert stats["journal_write_failures_by_phase"]["finish"] == 1
    assert stats["pending_terminal_reconciliations"] == 0


async def test_final_finalize_failure_keeps_original_canonical_and_outcome(subject):
    manager, store = subject
    run, runner = await launch(manager)
    _, calls = fail_write(store, "_finalize_from_event_sync", count=1)
    runner.release.set()
    await settled(manager, run.run_id)
    result = await store.get_run(run.run_id)
    assert result.status is RunStatus.COMPLETED
    assert result.canonical_event_id == runner.final.id
    events = await store.list_events(run.run_id, key=KEY)
    assert len(events) == 2
    assert events[-1].event_json == runner.final.model_dump_json().encode()
    assert len(calls) == 2
    assert runner.calls == runner.effects == 1
    assert (await manager.get_stats())["journal_write_failures_by_phase"]["finalize"] == 1


async def test_committed_finalization_lost_response_is_confirmed_without_rewrite(subject):
    manager, store = subject
    run, runner = await launch(manager)
    _, calls = fail_write(store, "_finalize_from_event_sync", count=1, committed=True)
    runner.release.set()
    await settled(manager, run.run_id)
    result = await store.get_run(run.run_id)
    assert result.status is RunStatus.COMPLETED
    assert result.canonical_event_id == runner.final.id
    assert len(await store.list_events(run.run_id, key=KEY)) == 2
    assert len(calls) <= 2
    assert (await manager.get_stats())["pending_terminal_reconciliations"] == 0


async def test_exhaustion_retains_intent_stop_only_retries_metadata(subject):
    manager, store = subject
    run, runner = await launch(manager)
    original, calls = fail_write(store, "_finish_run_sync")
    manager._tasks[run.run_id].task.cancel()
    await settled(manager, run.run_id)
    result = await store.get_run(run.run_id)
    assert result.status is RunStatus.RUNNING
    assert len(calls) == manager._terminal_retry_attempts
    stats = await manager.get_stats()
    assert stats["local_active_tasks"] == 0
    assert stats["pending_terminal_reconciliations"] == 1
    with pytest.raises(ActiveRunError):
        await launch(manager)
    store._finish_run_sync = original
    recovered = await manager.cancel_run(run.run_id, key=KEY)
    assert recovered.status is RunStatus.CANCELLED
    assert recovered.error_code == "RUN_CANCELLED"
    assert runner.calls == runner.effects == runner.reconcile_calls == 1
    assert runner.stop_calls == 0
    assert len(await store.list_events(run.run_id, key=KEY)) == 1


async def test_shutdown_exhausted_finalization_is_not_acknowledged_closed(subject):
    manager, store = subject
    run, runner = await launch(manager)
    original, _ = fail_write(store, "_finalize_from_event_sync")
    runner.release.set()
    await settled(manager, run.run_id)
    with pytest.raises(TimeoutError, match="terminal"):
        await manager.shutdown(timeout=.1)
    assert not manager._shutdown_complete
    assert not store._closed
    assert (await store.get_run(run.run_id)).status is RunStatus.RUNNING
    store._finalize_from_event_sync = original
    await manager.shutdown(timeout=1)
    assert store._closed and manager._shutdown_complete
    # A new reader proves shutdown retained and committed the completed outcome.
    reader = SQLiteRunStore(store.db_path)
    try:
        await reader.initialize()
        result = await reader.get_run(run.run_id)
        assert result.status is RunStatus.COMPLETED
        assert result.canonical_event_id == runner.final.id
    finally:
        await reader.close()


async def test_short_event_write_outage_recovers_failed_metadata_not_runner(subject):
    manager, store = subject
    run, runner = await launch(manager)
    fail_write(store, "_append_event_sync", count=2)
    fail_write(store, "_finish_run_sync", count=1)
    runner.release.set()
    await settled(manager, run.run_id)
    result = await store.get_run(run.run_id)
    assert result.status is RunStatus.FAILED
    assert result.error_code == "RUN_JOURNAL_FAILED"
    assert result.last_seq == 1
    stats = await manager.get_stats()
    assert stats["journal_write_failures_total"] == 3
    assert stats["journal_write_failures_by_phase"]["event_append"] == 1
    assert stats["journal_write_failures_by_phase"]["host_failure_event"] == 1
    assert stats["journal_write_failures_by_phase"]["finish"] == 1
    assert runner.calls == runner.effects == 1


async def test_committed_finish_lost_response_is_only_confirmed(subject):
    manager, store = subject
    run, runner = await launch(manager)
    _, calls = fail_write(store, "_finish_run_sync", count=1, committed=True)
    result = await manager.cancel_run(run.run_id, key=KEY)
    assert result.status is RunStatus.CANCELLED
    assert len(calls) == 1
    assert runner.calls == runner.effects == runner.stop_calls == runner.reconcile_calls == 1


async def test_pending_final_stop_preserves_completed_intent_not_native_stop(subject):
    manager, store = subject
    run, runner = await launch(manager)
    original, _ = fail_write(store, "_finalize_from_event_sync")
    runner.release.set()
    await settled(manager, run.run_id)
    assert (await manager.get_stats())["pending_terminal_reconciliations"] == 1
    # The retained dataclass contains metadata only, no Runner/Event/reply.
    assert "synthetic final" not in repr(manager._terminal_intents[run.run_id])
    store._finalize_from_event_sync = original
    result = await manager.cancel_run(run.run_id, key=KEY)
    assert result.status is RunStatus.COMPLETED
    assert result.canonical_event_id == runner.final.id
    assert runner.stop_calls == runner.reconcile_calls == 0
    assert runner.calls == runner.effects == 1


async def test_cancelled_stop_waiter_drains_existing_metadata_worker(subject):
    manager, store = subject
    run, runner = await launch(manager)
    entered, release = threading.Event(), threading.Event()
    original = store._finalize_from_event_sync

    def blocked(*args):
        entered.set()
        assert release.wait(4)
        return original(*args)

    store._finalize_from_event_sync = blocked
    runner.release.set()
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        stopping = asyncio.create_task(manager.cancel_run(run.run_id, key=KEY))
        await asyncio.sleep(.02)
        stopping.cancel()
        await asyncio.sleep(.02)
        assert not stopping.done()
        assert (await manager.get_stats())["terminal_reconciliation_workers"] == 1
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await stopping
        await settled(manager, run.run_id)
        assert (await store.get_run(run.run_id)).status is RunStatus.COMPLETED
        assert runner.stop_calls == runner.reconcile_calls == 0
    finally:
        release.set()


async def test_cross_loop_stop_joins_same_terminal_worker(subject):
    manager, store = subject
    run, runner = await launch(manager)
    entered, release = threading.Event(), threading.Event()
    original = store._finalize_from_event_sync
    calls = []

    def blocked(*args):
        calls.append(args)
        entered.set()
        assert release.wait(4)
        return original(*args)

    store._finalize_from_event_sync = blocked
    runner.release.set()
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        other_loop = asyncio.create_task(asyncio.to_thread(
            lambda: asyncio.run(manager.cancel_run(run.run_id, key=KEY)),
        ))
        await asyncio.sleep(.03)
        assert not other_loop.done()
        release.set()
        assert (await asyncio.wait_for(other_loop, 3)).status is RunStatus.COMPLETED
        await settled(manager, run.run_id)
        assert len(calls) == 1
        assert runner.stop_calls == runner.reconcile_calls == 0
    finally:
        release.set()


async def test_lease_loss_cannot_newly_certify_pending_completed(subject):
    manager, store = subject
    run, runner = await launch(manager)
    original = store._finalize_from_event_sync
    first = True

    def lost(*args):
        nonlocal first
        if first:
            first = False
            store._stop_instance_sync(manager.instance_id, time.time())
        return original(*args)

    store._finalize_from_event_sync = lost
    runner.release.set()
    await settled(manager, run.run_id)
    result = await store.get_run(run.run_id)
    assert result.status is RunStatus.INTERRUPTED
    assert result.error_code == "RUNTIME_LEASE_LOST"
    assert result.canonical_event_id is None
    assert manager._lease_lost and not manager._accepting
    assert (await manager.get_stats())["pending_terminal_reconciliations"] == 0
    assert len(await store.list_events(run.run_id, key=KEY)) == 2
    assert runner.calls == runner.effects == 1


async def test_actual_sqlite_full_fallback_is_counted_without_replay(subject):
    manager, store = subject
    run, runner = await launch(manager)
    runner.final = Event(author="agent", invocation_id="synthetic-terminal", content=Content(parts=[Part(text="x" * (1024 * 1024))]))
    pages = store._connection.execute("PRAGMA page_count").fetchone()[0]
    store._connection.execute(f"PRAGMA max_page_count={pages}")
    runner.release.set()
    await settled(manager, run.run_id)
    result = await store.get_run(run.run_id)
    assert result.status is RunStatus.FAILED and result.error_code == "RUN_FAILED"
    stats = await manager.get_stats()
    assert stats["journal_write_failures_by_phase"] == {"event_append": 1}
    assert stats["events_committed_total"] == stats["event_count"] == 2
    assert store._connection.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    assert runner.calls == runner.effects == 1


@pytest.mark.parametrize("change", ["status", "error_code", "terminal_seq", "canonical_event_id", "functional_status", "functional_error_code", "owner_instance_id"])
async def test_store_finalization_is_exact_idempotence_not_conflict_overwrite(subject, change):
    manager, store = subject
    await manager.start()
    await store.create_run(run_id="idempotence", key=KEY, source_channel="test", owner_instance_id=manager.instance_id)
    event = await store.append_event("idempotence", owner_instance_id=manager.instance_id, event_id="terminal", invocation_id="idempotence", event_json=b'{"synthetic":"immutable"}')
    args = dict(owner_instance_id=manager.instance_id, terminal_seq=event.seq, canonical_event_id=event.event_id, status=RunStatus.COMPLETED, error_code=None, functional_status=FunctionalStatus.FAIL, functional_error_code="SYNTHETIC_FUNCTIONAL_FAIL")
    first = await store.finalize_from_event("idempotence", **args)
    assert await store.finalize_from_event("idempotence", **args) == first
    alternatives = {"status": RunStatus.FAILED, "error_code": "changed", "terminal_seq": 2, "canonical_event_id": "changed", "functional_status": FunctionalStatus.PASS, "functional_error_code": None, "owner_instance_id": "foreign"}
    args[change] = alternatives[change]
    with pytest.raises((RunIntegrityError, RunOwnershipError)):
        await store.finalize_from_event("idempotence", **args)
    assert await store.get_run("idempotence") == first
    assert (await store.list_events("idempotence", key=KEY))[0].event_json == b'{"synthetic":"immutable"}'


async def test_strict_legacy_cancel_signature_is_unchanged(subject):
    manager, _ = subject
    runner = SyntheticRunner()
    calls = []

    def callback(session_id, run_id, error_code):
        calls.append((session_id, run_id, error_code))
        return {}

    callback.on_stop_request = callback
    runner.agent = SimpleNamespace(name="agent", cancel_callback=callback)
    run = await manager.start_run(runner=runner, key=KEY, message="synthetic", source_channel="test", run_config=RunConfig())
    await runner.ready.wait()
    assert (await manager.cancel_run(run.run_id, key=KEY)).status is RunStatus.CANCELLED
    assert calls == [(KEY.session_id, run.run_id, "RUN_CANCELLED")] * 2


async def test_failed_registration_handoff_retains_failed_not_missing_task(subject, monkeypatch):
    manager, store = subject
    await manager.start()
    original_create = asyncio.get_running_loop().create_task

    def reject_producer(coro, **kwargs):
        if kwargs.get("name", "").startswith("session-run:"):
            raise RuntimeError("synthetic task factory rejection")
        return original_create(coro, **kwargs)

    monkeypatch.setattr(asyncio.get_running_loop(), "create_task", reject_producer)
    fail_write(store, "_finish_run_sync", count=1)
    runner = SyntheticRunner()
    with pytest.raises(RuntimeError, match="task factory"):
        await manager.start_run(runner=runner, key=KEY, message="synthetic", source_channel="test", run_config=RunConfig())
    rows = await store.list_runs(KEY)
    assert len(rows) == 1
    assert rows[0].status is RunStatus.FAILED and rows[0].error_code == "RUN_TASK_START_FAILED"
    assert rows[0].last_seq == 0
    assert runner.calls == runner.effects == 0
    assert (await manager.get_stats())["pending_terminal_reconciliations"] == 0


async def test_finalize_retry_preserves_functional_failure_not_fake_pass(subject):
    manager, store = subject

    class FunctionalRunner(SyntheticRunner):
        async def run(self, **kwargs):
            async for event in super().run(**kwargs):
                yield event
            callback = Event(author="agent", invocation_id="synthetic-terminal")
            callback.actions.state_delta[ENGINE_FUNCTIONAL_OUTCOME_STATE_KEY] = {
                "functional_status": "FAIL", "functional_error_code": "SYNTHETIC_FAIL",
                "provenance_owner": "execute_engine_after_agent_callback",
            }
            yield callback

    runner = FunctionalRunner()
    run = await manager.start_run(runner=runner, key=KEY, message="synthetic", source_channel="test", run_config=RunConfig())
    await runner.ready.wait()
    fail_write(store, "_finalize_from_event_sync", count=1)
    runner.release.set()
    await settled(manager, run.run_id)
    result = await store.get_run(run.run_id)
    assert result.status is RunStatus.COMPLETED
    assert result.functional_status is FunctionalStatus.FAIL
    assert result.functional_error_code == "SYNTHETIC_FAIL"
    assert result.canonical_event_id == runner.final.id
    assert len(await store.list_events(run.run_id, key=KEY)) == 3


async def test_shutdown_interruption_retries_metadata_without_human_stop(subject):
    manager, store = subject
    run, runner = await launch(manager)
    fail_write(store, "_finish_run_sync", count=1)
    await manager.shutdown(timeout=1)
    assert runner.closed.is_set()
    assert runner.stop_calls == runner.reconcile_calls == 0
    assert runner.calls == runner.effects == 1
    reader = SQLiteRunStore(store.db_path)
    try:
        await reader.initialize()
        result = await reader.get_run(run.run_id)
        assert result.status is RunStatus.INTERRUPTED
        assert result.error_code == "RUNTIME_INTERRUPTED"
    finally:
        await reader.close()


async def test_host_failure_event_commit_response_loss_is_not_false_pending(subject):
    manager, store = subject
    run, runner = await launch(manager)
    original = store._append_event_sync
    calls = []

    def uncertain(*args):
        calls.append(args)
        if len(calls) == 1:
            raise sqlite3.OperationalError("synthetic ordinary append failure")
        result = original(*args)
        if len(calls) == 2:
            raise sqlite3.OperationalError("synthetic Host error committed, reply lost")
        return result

    store._append_event_sync = uncertain
    runner.release.set()
    await settled(manager, run.run_id)
    result = await store.get_run(run.run_id)
    assert result.status is RunStatus.FAILED and result.error_code == "RUN_FAILED"
    assert result.terminal_seq == 2
    assert (await manager.get_stats())["pending_terminal_reconciliations"] == 0
    assert len(await store.list_events(run.run_id, key=KEY)) == 2
    assert runner.calls == runner.effects == 1


async def test_user_filtered_latest_is_selected_before_same_sid_deduplication(subject):
    manager, store = subject
    await manager.start()
    alice = SessionKey("app", "alice", "same-sid")
    bob = SessionKey("app", "bob", "same-sid")
    await store.create_run(run_id="alice", key=alice, source_channel="test", owner_instance_id=manager.instance_id)
    await store.finish_run("alice", owner_instance_id=manager.instance_id, status=RunStatus.INTERRUPTED)
    await store.create_run(run_id="bob", key=bob, source_channel="test", owner_instance_id=manager.instance_id)
    await store.finish_run("bob", owner_instance_id=manager.instance_id, status=RunStatus.FAILED)
    args = dict(current_instance_id=manager.instance_id, stale_before=time.time())
    assert store.latest_session_runs_sync("app", **args)["same-sid"]["run_id"] == "bob"
    assert store.latest_session_runs_sync("app", user_id="alice", **args)["same-sid"]["run_id"] == "alice"
    assert store.latest_session_runs_sync("app", user_id="bob", **args)["same-sid"]["run_id"] == "bob"
    assert store.latest_session_runs_sync("app", user_id="unknown", **args) == {}
    assert store.interrupted_sessions_sync("app", **args) == {}
    assert store.interrupted_sessions_sync("app", user_id="alice", **args)["same-sid"]["session_user"] == "alice"
    assert store.interrupted_sessions_sync("app", user_id="bob", **args) == {}
