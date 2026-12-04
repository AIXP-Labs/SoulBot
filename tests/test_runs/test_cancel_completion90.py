"""Stop's orphan fallback must not contradict a naturally committed terminal."""
import asyncio
import sqlite3
import threading
import time
from typing import Any

import pytest

from soulbot.agents import BaseAgent, RunConfig
from soulbot.events import Content, Event, Part
from soulbot.runners import Runner
from soulbot.runs import RunNotFoundError, RunOwnershipError, RunStatus, SessionKey, SessionRunManager, SQLiteRunStore
from soulbot.sessions import DatabaseSessionService


KEY = SessionKey("app", "alice", "same")


class ControlledAgent(BaseAgent):
    calls: int = 0
    ready: Any = None
    release: Any = None
    end: str = "complete"

    async def _run_async_impl(self, ctx):
        self.calls += 1
        yield Event(author=self.name, invocation_id=ctx.invocation_id, partial=True,
                    content=Content(parts=[Part(text="synthetic partial")]))
        self.ready.set()
        await self.release.wait()
        if self.end == "cancelled":
            raise asyncio.CancelledError
        if self.end in {"failed", "interrupted", "acp_failed"}:
            yield Event(author=self.name, invocation_id=ctx.invocation_id,
                        error_code={"failed": "SYNTHETIC_FAILURE", "interrupted": "SUPPLY_INTERRUPTED",
                                    "acp_failed": "ACP_PROMPT_INTERRUPTED"}[self.end])
            return
        yield Event(author=self.name, invocation_id=ctx.invocation_id,
                    content=Content(parts=[Part(text="synthetic final")]))


class ReadAckGateStore(SQLiteRunStore):
    def __init__(self, path):
        super().__init__(path)
        self.read_entered, self.read_release = asyncio.Event(), asyncio.Event()
        self.cleanup_entered = asyncio.Event()
        self.producer = None
        self.read_snapshot_status = None
        self.fail_finalization = False
        self.orphan_conflict = False
        self.fail_fresh_read = False
        self.hold_fresh_read = False
        self.fresh_entered, self.fresh_release = asyncio.Event(), asyncio.Event()
        self.stop_read_calls = 0

    async def get_run(self, *args, **kwargs):
        record = await super().get_run(*args, **kwargs)
        if asyncio.current_task().get_name() == "test-stop":
            self.stop_read_calls += 1
            if self.stop_read_calls == 2:
                self.fresh_entered.set()
                if self.hold_fresh_read:
                    await self.fresh_release.wait()
                if self.fail_fresh_read:
                    raise sqlite3.OperationalError("synthetic current read acknowledgement failed")
        if (asyncio.current_task().get_name() == "test-stop"
                and record is not None and not record.status.terminal
                and not self.read_entered.is_set()):
            self.read_snapshot_status = record.status.value
            self.read_entered.set()
            await self.read_release.wait()
        return record

    async def finalize_from_event(self, *args, **kwargs):
        if self.fail_finalization:
            raise sqlite3.OperationalError("synthetic bounded finalization failure")
        return await super().finalize_from_event(*args, **kwargs)

    async def finish_run(self, run_id, **kwargs):
        if self.orphan_conflict and kwargs.get("status") is RunStatus.INTERRUPTED:
            self.orphan_conflict = False
            # A real competing metadata commit, not a fabricated SQL return.
            await super().finish_run(run_id, owner_instance_id=kwargs["owner_instance_id"],
                                     status=RunStatus.FAILED, error_code="SYNTHETIC_CONFLICT")
        return await super().finish_run(run_id, **kwargs)

    async def prune_own_deletion_receipts(self, *args, **kwargs):
        self.producer = asyncio.current_task()
        self.cleanup_entered.set()
        return await super().prune_own_deletion_receipts(*args, **kwargs)


@pytest.fixture
async def subject(tmp_path):
    store = ReadAckGateStore(tmp_path / "runs.db")
    manager = SessionRunManager(store, enable_heartbeat=False)
    sessions = DatabaseSessionService(str(tmp_path / "sessions.db"))
    agent = ControlledAgent(name="Synthetic", engine_backend=None,
                            ready=asyncio.Event(), release=asyncio.Event())
    runner = Runner(agent=agent, app_name=KEY.app_name, session_service=sessions)
    tasks = []
    yield manager, store, sessions, agent, runner, tasks
    agent.release.set()
    store.read_release.set()
    store.fresh_release.set()
    store.fail_finalization = False
    await asyncio.gather(*tasks, return_exceptions=True)
    if store.producer is not None:
        await asyncio.gather(store.producer, return_exceptions=True)
    if not store._closed:
        # Baseline red retains its true conflicting intent. Close only this
        # disposable Store, without erasing or relabelling that intent.
        await store.stop_instance(manager.instance_id)
        await store.close()


async def launch(subject):
    manager, _, _, agent, runner, _ = subject
    record = await manager.start_run(runner=runner, key=KEY, message="synthetic input",
                                      source_channel="test", run_config=RunConfig())
    await asyncio.wait_for(agent.ready.wait(), 5)
    return record


async def finish(subject):
    _, store, _, agent, _, _ = subject
    agent.release.set()
    await asyncio.wait_for(store.cleanup_entered.wait(), 5)
    if agent.end == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await store.producer
    else:
        await store.producer


@pytest.mark.parametrize("mode", ["cancel_active_control", "already_completed_control", "read_then_completion"])
async def test_original89_three_controls(subject, mode):
    manager, store, sessions, agent, _, tasks = subject
    record = await launch(subject)
    if mode == "already_completed_control":
        await finish(subject)
        result = await manager.cancel_run(record.run_id, key=KEY)
    elif mode == "cancel_active_control":
        result = await manager.cancel_run(record.run_id, key=KEY)
    else:
        stop = asyncio.create_task(manager.cancel_run(record.run_id, key=KEY), name="test-stop")
        tasks.append(stop)
        await asyncio.wait_for(store.read_entered.wait(), 5)
        await finish(subject)
        assert (await store.get_run(record.run_id, key=KEY)).status.value == "COMPLETED"
        store.read_release.set()
        result = await stop
    expected = "CANCELLED" if mode == "cancel_active_control" else "COMPLETED"
    assert result.status.value == expected
    durable = await store.get_run(record.run_id, key=KEY)
    assert durable.status.value == expected
    assert (await manager.get_stats())["pending_terminal_reconciliations"] == 0
    assert agent.calls == 1
    journal = await store.list_events(record.run_id, key=KEY)
    assert len(journal) == len({event.event_id for event in journal}) == (1 if mode == "cancel_active_control" else 2)
    session = await sessions.get_session(KEY.app_name, KEY.user_id, KEY.session_id)
    assert len(session.events) == (1 if mode == "cancel_active_control" else 2)
    await manager.shutdown(timeout=1)
    assert manager._shutdown_complete and store._closed


@pytest.mark.parametrize("end,status", [
    ("complete", RunStatus.COMPLETED), ("failed", RunStatus.FAILED),
    ("interrupted", RunStatus.INTERRUPTED), ("cancelled", RunStatus.CANCELLED),
    ("acp_failed", RunStatus.FAILED),
])
async def test_late_active_read_respects_exact_natural_terminal_and_repeat_stop(subject, end, status):
    manager, store, _, agent, _, tasks = subject
    agent.end = end
    record = await launch(subject)
    stop = asyncio.create_task(manager.cancel_run(record.run_id, key=KEY), name="test-stop")
    tasks.append(stop)
    await asyncio.wait_for(store.read_entered.wait(), 5)
    await finish(subject)
    original = await store.get_run(record.run_id, key=KEY)
    original_events = await store.list_events(record.run_id, key=KEY)
    assert original.status is status
    store.read_release.set()
    returned = await stop
    assert returned == original
    assert await manager.cancel_run(record.run_id, key=KEY) == original
    assert await store.list_events(record.run_id, key=KEY) == original_events
    assert agent.calls == 1 and (await manager.get_stats())["pending_terminal_reconciliations"] == 0
    await manager.shutdown(timeout=1)


async def create_orphan(manager, store, *, run_id="orphan", owner=None):
    await manager.start()
    owner = owner or manager.instance_id
    await store.create_run(run_id=run_id, key=KEY, source_channel="test", owner_instance_id=owner)
    await store.mark_running(run_id, owner_instance_id=owner)
    return run_id


async def test_true_missing_task_still_settles_interrupted_without_events(subject):
    manager, store, _, agent, _, _ = subject
    run_id = await create_orphan(manager, store)
    result = await manager.cancel_run(run_id, key=KEY)
    assert result.status is RunStatus.INTERRUPTED and result.error_code == "RUN_TASK_MISSING"
    assert await manager.cancel_run(run_id, key=KEY) == result
    assert await store.list_events(run_id, key=KEY) == [] and agent.calls == 0
    assert (await manager.get_stats())["pending_terminal_reconciliations"] == 0
    await manager.shutdown(timeout=1)


async def test_foreign_active_owner_is_not_adopted_as_an_orphan(subject):
    manager, store, _, agent, _, _ = subject
    other = SessionRunManager(SQLiteRunStore(store.db_path), enable_heartbeat=False)
    try:
        await other.start()
        run_id = await create_orphan(manager, store, owner=other.instance_id)
        before = await store.get_run(run_id, key=KEY)
        with pytest.raises(RunOwnershipError):
            await manager.cancel_run(run_id, key=KEY)
        assert await store.get_run(run_id, key=KEY) == before
        assert (await manager.get_stats())["pending_terminal_reconciliations"] == 0
        assert agent.calls == 0
        await other.cancel_run(run_id, key=KEY)
    finally:
        await other.shutdown(timeout=1)


async def test_existing_pending_completion_is_retried_exactly_not_changed_to_interrupted(subject):
    manager, store, _, agent, _, _ = subject
    store.fail_finalization = True
    record = await launch(subject)
    await finish(subject)
    original_events = await store.list_events(record.run_id, key=KEY)
    assert (await manager.get_stats())["pending_terminal_reconciliations"] == 1
    assert (await store.get_run(record.run_id, key=KEY)).status is RunStatus.RUNNING
    store.fail_finalization = False
    result = await manager.cancel_run(record.run_id, key=KEY)
    assert result.status is RunStatus.COMPLETED and result.error_code is None
    assert await store.list_events(record.run_id, key=KEY) == original_events
    assert agent.calls == 1 and (await manager.get_stats())["pending_terminal_reconciliations"] == 0
    await manager.shutdown(timeout=1)


async def test_pending_created_after_initial_read_keeps_original_completion_intent(subject):
    manager, store, _, agent, _, tasks = subject
    store.fail_finalization = True
    record = await launch(subject)
    stop = asyncio.create_task(manager.cancel_run(record.run_id, key=KEY), name="test-stop")
    tasks.append(stop)
    await asyncio.wait_for(store.read_entered.wait(), 5)
    await finish(subject)
    original_events = await store.list_events(record.run_id, key=KEY)
    assert (await manager.get_stats())["pending_terminal_reconciliations"] == 1
    assert (await store.get_run(record.run_id, key=KEY)).status is RunStatus.RUNNING
    store.fail_finalization = False
    store.read_release.set()
    result = await stop
    assert result.status is RunStatus.COMPLETED and result.error_code is None
    assert await store.list_events(record.run_id, key=KEY) == original_events
    assert agent.calls == 1 and (await manager.get_stats())["pending_terminal_reconciliations"] == 0
    await manager.shutdown(timeout=1)


async def test_real_competing_terminal_does_not_certify_an_existing_conflicting_intent(subject):
    manager, store, _, agent, _, _ = subject
    run_id = await create_orphan(manager, store)
    store.orphan_conflict = True
    result = await manager.cancel_run(run_id, key=KEY)
    assert result.status is RunStatus.FAILED and result.error_code == "SYNTHETIC_CONFLICT"
    assert (await manager.get_stats())["pending_terminal_reconciliations"] == 1
    assert await manager.cancel_run(run_id, key=KEY) == result
    assert (await manager.get_stats())["pending_terminal_reconciliations"] == 1
    assert await store.list_events(run_id, key=KEY) == [] and agent.calls == 0
    with pytest.raises(TimeoutError, match="terminal"):
        await manager.shutdown(timeout=.1)
    assert not manager._shutdown_complete


async def test_current_read_missing_row_does_not_become_success_or_new_intent(subject):
    manager, store, _, agent, _, tasks = subject
    record = await launch(subject)
    stop = asyncio.create_task(manager.cancel_run(record.run_id, key=KEY), name="test-stop")
    tasks.append(stop)
    await asyncio.wait_for(store.read_entered.wait(), 5)
    await finish(subject)
    terminal = await store.get_run(record.run_id, key=KEY)

    async def clock_advanced():
        while time.time() <= terminal.finalized_at:
            await asyncio.sleep(.001)

    await asyncio.wait_for(clock_advanced(), 2)
    assert await store.prune_terminal_runs(older_than=time.time()) == 1
    store.read_release.set()
    with pytest.raises(RunNotFoundError):
        await stop
    assert (await manager.get_stats())["pending_terminal_reconciliations"] == 0 and agent.calls == 1
    await manager.shutdown(timeout=1)


async def test_current_read_failure_is_not_hidden_or_converted_to_an_orphan(subject):
    manager, store, _, agent, _, tasks = subject
    store.fail_fresh_read = True
    record = await launch(subject)
    stop = asyncio.create_task(manager.cancel_run(record.run_id, key=KEY), name="test-stop")
    tasks.append(stop)
    await asyncio.wait_for(store.read_entered.wait(), 5)
    await finish(subject)
    original = await store.get_run(record.run_id, key=KEY)
    store.read_release.set()
    with pytest.raises(sqlite3.OperationalError, match="current read"):
        await stop
    assert await store.get_run(record.run_id, key=KEY) == original
    assert (await manager.get_stats())["pending_terminal_reconciliations"] == 0 and agent.calls == 1
    await manager.shutdown(timeout=1)


async def test_caller_cancel_during_current_read_keeps_committed_terminal(subject):
    manager, store, _, agent, _, tasks = subject
    store.hold_fresh_read = True
    record = await launch(subject)
    stop = asyncio.create_task(manager.cancel_run(record.run_id, key=KEY), name="test-stop")
    tasks.append(stop)
    await asyncio.wait_for(store.read_entered.wait(), 5)
    await finish(subject)
    original = await store.get_run(record.run_id, key=KEY)
    store.read_release.set()
    await asyncio.wait_for(store.fresh_entered.wait(), 5)
    stop.cancel()
    stop.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stop
    assert await store.get_run(record.run_id, key=KEY) == original
    assert (await manager.get_stats())["pending_terminal_reconciliations"] == 0 and agent.calls == 1
    await manager.shutdown(timeout=1)


@pytest.mark.parametrize("worker_failure", [False, True])
async def test_cancelled_orphan_finish_drains_worker_and_shutdown(subject, worker_failure):
    manager, store, _, agent, _, tasks = subject
    run_id = await create_orphan(manager, store)
    original = store._finish_run_sync
    entered, release = threading.Event(), threading.Event()
    attempts = 0

    def blocked(*args):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            entered.set()
            assert release.wait(5)
            if worker_failure:
                raise sqlite3.OperationalError("synthetic retryable orphan finish failure")
        return original(*args)

    store._finish_run_sync = blocked
    stop = asyncio.create_task(manager.cancel_run(run_id, key=KEY))
    tasks.append(stop)
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        stop.cancel()
        stop.cancel()
        await asyncio.sleep(0)
        assert not stop.done()
        closing = asyncio.create_task(manager.shutdown(timeout=1))
        tasks.append(closing)
        await asyncio.sleep(0)
        assert not closing.done() and not store._closed
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await stop
        await closing
        assert store._closed and manager._shutdown_complete and agent.calls == 0
        reader = SQLiteRunStore(store.db_path)
        try:
            await reader.initialize()
            result = await reader.get_run(run_id, key=KEY)
            assert result.status is RunStatus.INTERRUPTED and result.error_code == "RUN_TASK_MISSING"
            assert await reader.list_events(run_id, key=KEY) == []
        finally:
            await reader.close()
    finally:
        release.set()
        store._finish_run_sync = original


class CancelObserver:
    def __init__(self):
        self.stop_requests = []
        self.reconciliations = []

    def on_stop_request(self, **kwargs):
        self.stop_requests.append(kwargs)
        return {"action": "synthetic"}

    def __call__(self, **kwargs):
        self.reconciliations.append(kwargs)
        return {"action": "synthetic", "rotate_provider_session": False}


async def test_normal_and_repeated_stop_preserve_callback_identity_and_single_delivery(subject):
    manager, store, _, agent, _, _ = subject
    observer = CancelObserver()
    agent.cancel_callback = observer
    record = await launch(subject)
    result = await manager.cancel_run(record.run_id, key=KEY)
    assert result.status is RunStatus.CANCELLED
    assert await manager.cancel_run(record.run_id, key=KEY) == result
    assert len(observer.stop_requests) == len(observer.reconciliations) == 1
    for values in [*observer.stop_requests, *observer.reconciliations]:
        assert values["session_id"] == KEY.session_id and values["run_id"] == record.run_id
        assert values["user_id"] == KEY.user_id and values["app_name"] == KEY.app_name
    assert agent.calls == 1 and len(await store.list_events(record.run_id, key=KEY)) == 1
    assert (await manager.get_stats())["pending_terminal_reconciliations"] == 0
    await manager.shutdown(timeout=1)
