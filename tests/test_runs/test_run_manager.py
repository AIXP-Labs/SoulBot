import asyncio
import queue
import threading
import time

import pytest

from soulbot.agents.invocation_context import RunConfig
from soulbot.events import Content, Event, Part
from soulbot.runs import (
    ActiveRunError,
    FunctionalStatus,
    RunOwnershipError,
    RunStatus,
    SQLiteRunStore,
    SessionKey,
    SessionRunManager,
)
from soulbot.runs.models import ENGINE_FUNCTIONAL_OUTCOME_STATE_KEY

import logging
from types import SimpleNamespace



class BlockingRunner:
    class Agent:
        name = "agent"

    agent = Agent()
    app_name = "app"

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.closed = asyncio.Event()

    async def run(self, **_kwargs):
        try:
            self.started.set()
            yield Event(
                author="agent",
                invocation_id="invocation",
                content=Content(parts=[Part(text="prefix")]),
                partial=True,
            )
            await self.release.wait()
            yield Event(
                author="agent",
                invocation_id="invocation",
                content=Content(parts=[Part(text="prefix final")]),
            )
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        finally:
            self.closed.set()


class FunctionalOutcomeRunner:
    class Agent:
        name = "agent"

    agent = Agent()
    app_name = "app"

    async def run(self, **_kwargs):
        yield Event(
            author="agent",
            invocation_id="functional-invocation",
            content=Content(parts=[Part(text="raw ACP final response")]),
        )
        callback = Event(author="agent", invocation_id="functional-invocation")
        callback.actions.state_delta[ENGINE_FUNCTIONAL_OUTCOME_STATE_KEY] = {
            "functional_status": "FAIL",
            "functional_error_code": "ROUTER_BYPASS_DETECTED",
            "provenance_owner": "execute_engine_after_agent_callback",
        }
        yield callback


async def wait_for_status(manager, run_id, key, status):
    for _ in range(200):
        record = await manager.get_run(run_id, key=key)
        if record is not None and record.status is status:
            return record
        await asyncio.sleep(0.01)
    raise AssertionError(f"run did not reach {status}")


@pytest.fixture
async def manager(tmp_path):
    value = SessionRunManager(
        SQLiteRunStore(tmp_path / "runs.db"),
        enable_heartbeat=False,
    )
    yield value
    await value.shutdown()


@pytest.mark.asyncio
async def test_registration_notification_failure_keeps_run_and_redacts_error(manager, caplog):
    async def fail_publish(_event):
        raise RuntimeError("SYNTHETIC_PRIVATE_EVENT")

    runner = BlockingRunner()
    runner.bus = SimpleNamespace(publish=fail_publish)
    key = SessionKey("app", "user", "session")
    run = await manager.start_run(
        runner=runner, key=key, message="hello", source_channel="web", run_config=RunConfig(streaming=True),
    )
    runner.release.set()
    completed = await wait_for_status(manager, run.run_id, key, RunStatus.COMPLETED)
    assert completed.last_seq == 2
    records = [r for r in caplog.records if "Run registration notification failed" in r.getMessage()]
    assert len(records) == 1 and records[0].exc_info is None
    assert "SYNTHETIC_PRIVATE_EVENT" not in caplog.text


@pytest.mark.asyncio
async def test_detaching_subscriber_does_not_cancel_runner(manager):
    runner = BlockingRunner()
    key = SessionKey("app", "user", "session")
    run = await manager.start_run(
        runner=runner,
        key=key,
        message="hello",
        source_channel="web",
        run_config=RunConfig(streaming=True),
    )
    await runner.started.wait()

    stream = manager.subscribe(run.run_id, key=key)
    first = await anext(stream)
    await stream.aclose()
    assert b"prefix" in first.event_json
    assert not runner.cancelled.is_set()

    runner.release.set()
    completed = await wait_for_status(manager, run.run_id, key, RunStatus.COMPLETED)
    assert completed.last_seq == 2


@pytest.mark.asyncio
async def test_replay_then_live_has_no_gap_or_duplicate(manager):
    runner = BlockingRunner()
    key = SessionKey("app", "user", "session")
    run = await manager.start_run(
        runner=runner,
        key=key,
        message="hello",
        source_channel="telegram",
        run_config=RunConfig(streaming=True),
    )
    await runner.started.wait()

    received = []

    async def collect():
        async for event in manager.subscribe(run.run_id, key=key):
            received.append(event.seq)

    subscriber = asyncio.create_task(collect())
    await asyncio.sleep(0.02)
    runner.release.set()
    await asyncio.wait_for(subscriber, timeout=2)

    assert received == [1, 2]
    replay = []
    async for event in manager.subscribe(run.run_id, key=key, after_seq=1):
        replay.append(event.seq)
    assert replay == [2]


@pytest.mark.asyncio
async def test_post_final_engine_outcome_is_persisted_without_replacing_canonical_event(
    manager,
):
    key = SessionKey("app", "user", "functional-session")
    run = await manager.start_run(
        runner=FunctionalOutcomeRunner(),
        key=key,
        message="hello",
        source_channel="web",
        run_config=RunConfig(streaming=True),
    )

    completed = await wait_for_status(manager, run.run_id, key, RunStatus.COMPLETED)
    events = await manager.store.list_events(run.run_id, key=key)

    assert completed.status is RunStatus.COMPLETED
    assert completed.functional_status is FunctionalStatus.FAIL
    assert completed.functional_error_code == "ROUTER_BYPASS_DETECTED"
    assert completed.terminal_seq == 1
    assert completed.canonical_event_id == events[0].event_id
    assert b"raw ACP final response" in events[0].event_json
    assert completed.last_seq == 2


@pytest.mark.asyncio
async def test_explicit_cancel_is_terminal_and_idempotent(manager):
    runner = BlockingRunner()
    key = SessionKey("app", "user", "session")
    run = await manager.start_run(
        runner=runner,
        key=key,
        message="hello",
        source_channel="web",
        run_config=RunConfig(streaming=True),
    )
    await runner.started.wait()

    cancelled = await manager.cancel_run(run.run_id, key=key)
    assert cancelled.status is RunStatus.CANCELLED
    assert runner.closed.is_set()
    assert (await manager.get_stats())["local_active_tasks"] == 0
    repeated = await manager.cancel_run(run.run_id, key=key)
    assert repeated.status is RunStatus.CANCELLED


@pytest.mark.asyncio
async def test_session_delete_is_serialized_with_run_registration(manager):
    key = SessionKey("app", "user", "lifecycle-session")
    delete_entered = asyncio.Event()
    release_delete = asyncio.Event()

    async def delete_persisted_session() -> None:
        delete_entered.set()
        await release_delete.wait()

    delete_task = asyncio.create_task(
        manager.delete_session(
            key,
            delete_persisted_session=delete_persisted_session,
        )
    )
    await delete_entered.wait()

    runner = BlockingRunner()
    start_task = asyncio.create_task(
        manager.start_run(
            runner=runner,
            key=key,
            message="hello",
            source_channel="web",
            run_config=RunConfig(streaming=True),
        )
    )
    await asyncio.sleep(0.03)
    assert not start_task.done()

    release_delete.set()
    assert await delete_task == 0
    run = await asyncio.wait_for(start_task, timeout=1)
    await runner.started.wait()

    with pytest.raises(ActiveRunError):
        await manager.delete_session(key)

    runner.release.set()
    await wait_for_status(manager, run.run_id, key, RunStatus.COMPLETED)


@pytest.mark.asyncio
async def test_one_manager_fans_out_across_web_and_telegram_event_loops(manager):
    started = threading.Event()
    release = threading.Event()
    result_queue: queue.Queue = queue.Queue()
    key = SessionKey("app", "shared-user", "shared-session")

    class ThreadRunner:
        class Agent:
            name = "agent"

        agent = Agent()

        async def run(self, **_kwargs):
            started.set()
            yield Event(
                author="agent",
                invocation_id="cross-loop",
                content=Content(parts=[Part(text="telegram prefix")]),
                partial=True,
            )
            await asyncio.to_thread(release.wait)
            yield Event(
                author="agent",
                invocation_id="cross-loop",
                content=Content(parts=[Part(text="telegram prefix final")]),
            )

    def telegram_loop() -> None:
        async def run() -> None:
            record = await manager.start_run(
                runner=ThreadRunner(),
                key=key,
                message="hello",
                source_channel="telegram",
                run_config=RunConfig(streaming=True),
            )
            result_queue.put(record)
            await wait_for_status(
                manager,
                record.run_id,
                key,
                RunStatus.COMPLETED,
            )

        asyncio.run(run())

    thread = threading.Thread(target=telegram_loop)
    thread.start()
    record = await asyncio.to_thread(result_queue.get, True, 2)
    assert await asyncio.to_thread(started.wait, 2)

    received = []

    async def collect():
        async for event in manager.subscribe(record.run_id, key=key):
            received.append(event.seq)

    subscriber = asyncio.create_task(collect())
    await asyncio.sleep(0.02)
    release.set()
    await asyncio.wait_for(subscriber, timeout=2)
    await asyncio.to_thread(thread.join, 2)

    assert not thread.is_alive()
    assert received == [1, 2]


@pytest.mark.asyncio
async def test_foreign_runtime_cannot_live_subscribe(tmp_path):
    first = SessionRunManager(
        SQLiteRunStore(tmp_path / "shared-runs.db"),
        enable_heartbeat=False,
    )
    second = SessionRunManager(
        SQLiteRunStore(tmp_path / "shared-runs.db"),
        enable_heartbeat=False,
    )
    runner = BlockingRunner()
    key = SessionKey("app", "user", "foreign-session")
    try:
        run = await first.start_run(
            runner=runner,
            key=key,
            message="hello",
            source_channel="web",
            run_config=RunConfig(streaming=True),
        )
        await runner.started.wait()
        await second.start()

        stream = second.subscribe(run.run_id, key=key)
        with pytest.raises(RunOwnershipError):
            await anext(stream)

        runner.release.set()
        await wait_for_status(first, run.run_id, key, RunStatus.COMPLETED)
        replay = [
            event.seq
            async for event in second.subscribe(run.run_id, key=key)
        ]
        assert replay == [1, 2]
    finally:
        await second.shutdown()
        await first.shutdown()


@pytest.mark.asyncio
async def test_manager_start_prunes_expired_unowned_runtime_leases(tmp_path):
    store = SQLiteRunStore(tmp_path / "stale-runtime.db")
    await store.initialize()
    await store.register_instance(
        "abandoned",
        pid=999999,
        host="abandoned-host",
        port=2026,
        now=time.time() - 3600,
    )
    value = SessionRunManager(
        store,
        heartbeat_seconds=10,
        stale_seconds=30,
        enable_heartbeat=False,
    )
    try:
        await value.start()
        stats = await value.get_stats()

        assert stats["runtime_instance_count"] == 1
        assert stats["open_runtime_instances"] == 1
        assert stats["active_runtime_instances"] == 1
        assert stats["stale_runtime_instances"] == 0
    finally:
        await value.shutdown()


# --- D1 (04 series doc 38 §3.1): a human cancel hands the host's terminal fact to the agent's cancel policy -----------


class _CancelRecorder:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self.error = error

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return {"action": "TERMINATED", "run_state": "ABANDONED"}


def _runner_with_cancel_policy(recorder):
    runner = BlockingRunner()
    runner.agent = SimpleNamespace(name="agent", cancel_callback=recorder)
    return runner


async def _start_blocking(manager, runner, key):
    run = await manager.start_run(
        runner=runner,
        key=key,
        message="hello",
        source_channel="web",
        run_config=RunConfig(streaming=True),
    )
    await runner.started.wait()
    return run


@pytest.mark.asyncio
async def test_explicit_cancel_delivers_session_and_run_identity_to_the_cancel_policy(manager):
    """C-1 / C-2 (host side): one delivery per cancelled run, with the session and run identity and the host error code;
    a repeated cancel of the terminal run does not deliver again."""
    recorder = _CancelRecorder()
    runner = _runner_with_cancel_policy(recorder)
    key = SessionKey("app", "user", "session-d1")
    run = await _start_blocking(manager, runner, key)

    cancelled = await manager.cancel_run(run.run_id, key=key)
    assert cancelled.status is RunStatus.CANCELLED and cancelled.error_code == "RUN_CANCELLED"
    assert runner.closed.is_set()
    assert recorder.calls == [{"session_id": "session-d1", "run_id": run.run_id, "error_code": "RUN_CANCELLED", "user_id": "user", "app_name": "app"}]

    repeated = await manager.cancel_run(run.run_id, key=key)
    assert repeated.status is RunStatus.CANCELLED
    assert len(recorder.calls) == 1


@pytest.mark.asyncio
async def test_cancel_policy_failure_never_undoes_the_host_cancel(manager, caplog):
    """The host's own bookkeeping is authoritative: a raising policy is logged, the run still ends CANCELLED."""
    recorder = _CancelRecorder(error=RuntimeError("engine cache unreadable"))
    runner = _runner_with_cancel_policy(recorder)
    key = SessionKey("app", "user", "session-d1-error")
    run = await _start_blocking(manager, runner, key)

    with caplog.at_level(logging.ERROR, logger="soulbot.runs.run_manager"):
        cancelled = await manager.cancel_run(run.run_id, key=key)
    assert cancelled.status is RunStatus.CANCELLED and cancelled.error_code == "RUN_CANCELLED"
    assert len(recorder.calls) == 1
    assert any("cancel reconciliation raised" in record.getMessage() for record in caplog.records)
    assert (await manager.get_stats())["local_active_tasks"] == 0


class _SessionRunner(BlockingRunner):
    """BlockingRunner with a per-run invocation id (the journal binds an invocation id to one run)."""

    def __init__(self, invocation_id: str) -> None:
        super().__init__()
        self.invocation_id = invocation_id

    async def run(self, **_kwargs):
        try:
            self.started.set()
            yield Event(
                author="agent",
                invocation_id=self.invocation_id,
                content=Content(parts=[Part(text="prefix")]),
                partial=True,
            )
            await self.release.wait()
            yield Event(
                author="agent",
                invocation_id=self.invocation_id,
                content=Content(parts=[Part(text="prefix final")]),
            )
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        finally:
            self.closed.set()


@pytest.mark.asyncio
async def test_cancel_targets_only_the_cancelled_session(manager):
    """C-3 (host side): cancelling one session's run delivers to that run's policy only; the other run completes."""
    first, second = _CancelRecorder(), _CancelRecorder()
    runner_a, runner_b = _SessionRunner("invocation-a"), _SessionRunner("invocation-b")
    runner_a.agent = SimpleNamespace(name="agent", cancel_callback=first)
    runner_b.agent = SimpleNamespace(name="agent", cancel_callback=second)
    key_a, key_b = SessionKey("app", "user", "session-a"), SessionKey("app", "user", "session-b")
    run_a = await _start_blocking(manager, runner_a, key_a)
    run_b = await _start_blocking(manager, runner_b, key_b)

    cancelled = await manager.cancel_run(run_a.run_id, key=key_a)
    assert cancelled.status is RunStatus.CANCELLED
    assert [c["session_id"] for c in first.calls] == ["session-a"] and second.calls == []

    runner_b.release.set()
    completed = await wait_for_status(manager, run_b.run_id, key_b, RunStatus.COMPLETED)
    assert completed.status is RunStatus.COMPLETED and second.calls == []


@pytest.mark.asyncio
async def test_runtime_interruption_leaves_the_engine_run_resumable(tmp_path):
    """A shutdown interruption is not a human cancel: the run ends INTERRUPTED and the policy is not invoked, so the
    engine cache stays resumable after a restart."""
    recorder = _CancelRecorder()
    runner = _runner_with_cancel_policy(recorder)
    value = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    key = SessionKey("app", "user", "session-shutdown")
    run = await _start_blocking(value, runner, key)

    await value.shutdown()
    store = SQLiteRunStore(tmp_path / "runs.db")
    await store.initialize()
    try:
        record = await store.get_run(run.run_id, key=key)
    finally:
        await store.close()
    assert record is not None and record.status is RunStatus.INTERRUPTED
    assert record.error_code == "RUNTIME_INTERRUPTED"
    assert recorder.calls == []


@pytest.mark.asyncio
async def test_runner_without_a_cancel_policy_cancels_as_before(manager):
    runner = BlockingRunner()
    key = SessionKey("app", "user", "session-plain")
    run = await _start_blocking(manager, runner, key)
    cancelled = await manager.cancel_run(run.run_id, key=key)
    assert cancelled.status is RunStatus.CANCELLED and runner.closed.is_set()
