"""alpha.104 (04 series doc 256 H2): run_manager.cancel_run writes the engine stop mark on the task's own loop BEFORE cancelling the
task (the stop fence is on disk before the process tree is torn down), reconciles once, rotates the provider session before
finish_run when the callback asks for it, and a repeated cancel never marks or cancels twice; a shutdown neither marks nor rotates."""
from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest

from soulbot.agents.invocation_context import RunConfig
from soulbot.events import Content, Event, Part
from soulbot.runners import runner as runner_module
from soulbot.runs import RunStatus, SessionKey, SessionRunManager, SQLiteRunStore


class _Runner:
    """test_run_manager.BlockingRunner with a cancel branch that lingers, so a second task.cancel() would land inside it."""

    class Agent:
        name = "agent"

    agent = Agent()
    app_name = "app"

    def __init__(self, cancel_delay: float = 0.0) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.closed = asyncio.Event()
        self.cancel_delay = cancel_delay

    async def run(self, **_kwargs):
        try:
            self.started.set()
            yield Event(author="agent", invocation_id="invocation", content=Content(parts=[Part(text="prefix")]), partial=True)
            await self.release.wait()
            yield Event(author="agent", invocation_id="invocation", content=Content(parts=[Part(text="prefix final")]))
        except asyncio.CancelledError:
            self.cancelled.set()
            if self.cancel_delay:
                await asyncio.sleep(self.cancel_delay)
            raise
        finally:
            self.closed.set()


STOPPED = {"action": "STOPPED", "run_state": "RUNNING", "stop_id": "s-1", "rotate_provider_session": True, "phase": "request"}
ALREADY_STOPPED = {"action": "ALREADY_STOPPED", "run_state": "RUNNING", "stop_id": "s-1", "rotate_provider_session": True, "phase": "reconcile"}


class _StopPolicy:
    """The shape engine_hooks.build_engine_cancel_callback returns on an alpha.104 engine: the reconcile callable carrying
    on_stop_request (the pre-cancel mark) and stop_capable. Records what it saw, including whether the runner had already been cancelled."""

    def __init__(self, runner: _Runner, *, request: dict | None = None, reconcile: dict | None = None, request_error: Exception | None = None) -> None:
        self.runner = runner
        self.calls: list[dict] = []
        self.stop_calls: list[dict] = []
        self.request = dict(STOPPED if request is None else request)
        self.reconcile = dict(ALREADY_STOPPED if reconcile is None else reconcile)
        self.request_error = request_error
        self.stop_capable = True

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return dict(self.reconcile)

    def on_stop_request(self, **kwargs):
        self.stop_calls.append({**kwargs, "runner_cancelled": self.runner.cancelled.is_set()})
        if self.request_error is not None:
            raise self.request_error
        return dict(self.request)


def _runner(policy_kwargs: dict | None = None, cancel_delay: float = 0.0) -> tuple[_Runner, _StopPolicy]:
    runner = _Runner(cancel_delay)
    policy = _StopPolicy(runner, **(policy_kwargs or {}))
    runner.agent = SimpleNamespace(name="agent", cancel_callback=policy)
    return runner, policy


@pytest.fixture
async def manager(tmp_path):
    value = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    yield value
    await value.shutdown()


@pytest.fixture
def order(monkeypatch) -> list[tuple]:
    """provider-session rotations, recorded through the module attribute the manager calls (as test_runner_crash_resume does)"""
    events: list[tuple] = []

    async def fake_rotate(agent, *, user_id, session_id, app_name, lifecycle_id=""):
        assert app_name == "app"
        events.append(("rotate", agent.name, user_id, session_id))
        return True

    monkeypatch.setattr(runner_module, "_rotate_provider_session", fake_rotate)
    return events


def _record_finish_run(manager, events: list[tuple], monkeypatch) -> None:
    original = manager.store.finish_run

    async def finish_run(run_id, **kwargs):
        events.append(("finish_run", kwargs.get("status")))
        return await original(run_id, **kwargs)

    monkeypatch.setattr(manager.store, "finish_run", finish_run)


async def _start(manager, runner, key):
    run = await manager.start_run(runner=runner, key=key, message="hello", source_channel="web", run_config=RunConfig(streaming=True))
    await runner.started.wait()
    return run


async def test_cancel_marks_the_engine_run_before_cancelling_and_rotates_before_finish_run(manager, order, monkeypatch, caplog):
    runner, policy = _runner()
    _record_finish_run(manager, order, monkeypatch)
    key = SessionKey("app", "user", "session-stop")
    run = await _start(manager, runner, key)
    assert manager._tasks[run.run_id].stop_request is not None   # start_run picked the policy's on_stop_request up

    with caplog.at_level(logging.INFO, logger="soulbot.runs.run_manager"):
        cancelled = await manager.cancel_run(run.run_id, key=key)
    assert cancelled.status is RunStatus.CANCELLED and cancelled.error_code == "RUN_CANCELLED" and runner.closed.is_set()
    # the mark was requested before the task saw CancelledError, with the session and run identity
    assert policy.stop_calls == [{"session_id": "session-stop", "run_id": run.run_id, "error_code": "RUN_CANCELLED", "user_id": "user", "app_name": "app", "runner_cancelled": False}]
    # the reconcile ran once, with the unchanged D1 call shape
    assert policy.calls == [{"session_id": "session-stop", "run_id": run.run_id, "error_code": "RUN_CANCELLED", "user_id": "user", "app_name": "app"}]
    # exactly one rotation, and it happened before finish_run released the session
    rotations = [event for event in order if event[0] == "rotate"]
    assert rotations == [("rotate", "agent", "user", "session-stop")]
    assert order.index(rotations[0]) < order.index(("finish_run", RunStatus.CANCELLED))
    assert any("Engine stop request for run" in record.getMessage() for record in caplog.records)
    assert (await manager.get_stats())["local_active_tasks"] == 0


async def test_a_repeated_cancel_neither_marks_nor_cancels_twice(manager, order):
    runner, policy = _runner(cancel_delay=0.2)
    key = SessionKey("app", "user", "session-twice")
    run = await _start(manager, runner, key)
    task = manager._tasks[run.run_id].task   # Task.cancelling() counts the cancel requests the task received

    first, second = await asyncio.gather(manager.cancel_run(run.run_id, key=key), manager.cancel_run(run.run_id, key=key))
    assert first.status is RunStatus.CANCELLED and second.status is RunStatus.CANCELLED and runner.closed.is_set()
    assert task.cancelling() == 1
    assert len(policy.stop_calls) == 1 and len(policy.calls) == 1 and len(order) == 1

    third = await manager.cancel_run(run.run_id, key=key)   # after the fact: the terminal record, nothing else happens
    assert third.status is RunStatus.CANCELLED
    assert len(policy.stop_calls) == 1 and len(policy.calls) == 1 and len(order) == 1


@pytest.mark.parametrize("outcome", [
    {"action": "skipped", "reason": "no engine cache for the session", "run_state": None, "stop_id": None, "rotate_provider_session": False},
    {"action": "identity_mismatch", "reason": {"index_session": "x", "lifecycle_session": "y", "index_trace": "t", "lifecycle_trace": "u"},
     "run_state": None, "stop_id": None, "rotate_provider_session": False},
    {"action": "error", "reason": "mark_stop failed: OSError", "run_state": None, "stop_id": None, "rotate_provider_session": False},
])
async def test_no_rotation_unless_the_engine_run_was_stopped(manager, order, outcome):
    runner, policy = _runner({"request": outcome, "reconcile": outcome})
    key = SessionKey("app", "user", f"session-{outcome['action']}")
    run = await _start(manager, runner, key)
    cancelled = await manager.cancel_run(run.run_id, key=key)
    assert cancelled.status is RunStatus.CANCELLED and cancelled.error_code == "RUN_CANCELLED"
    assert len(policy.stop_calls) == 1 and len(policy.calls) == 1 and order == []


async def test_a_rotation_failure_never_undoes_the_cancel(manager, monkeypatch, caplog):
    async def failing_rotate(agent, *, user_id, session_id, app_name):
        assert app_name == "app"
        raise RuntimeError("provider session store down")

    monkeypatch.setattr(runner_module, "_rotate_provider_session", failing_rotate)
    runner, policy = _runner()
    key = SessionKey("app", "user", "session-rotate-error")
    run = await _start(manager, runner, key)
    with caplog.at_level(logging.WARNING, logger="soulbot.runs.run_manager"):
        cancelled = await manager.cancel_run(run.run_id, key=key)
    assert cancelled.status is RunStatus.CANCELLED and cancelled.error_code == "RUN_CANCELLED"
    assert len(policy.calls) == 1 and any("rotation after stop" in record.getMessage() for record in caplog.records)
    assert (await manager.get_stats())["local_active_tasks"] == 0


async def test_a_raising_stop_request_never_blocks_the_cancel(manager, order, caplog):
    runner, policy = _runner({"request_error": RuntimeError("engine cache unreadable")})
    key = SessionKey("app", "user", "session-request-error")
    run = await _start(manager, runner, key)
    with caplog.at_level(logging.ERROR, logger="soulbot.runs.run_manager"):
        cancelled = await manager.cancel_run(run.run_id, key=key)
    assert cancelled.status is RunStatus.CANCELLED and runner.closed.is_set()
    assert len(policy.stop_calls) == 1 and len(policy.calls) == 1   # the reconcile still runs and still asks for the rotation
    assert order == [("rotate", "agent", "user", "session-request-error")]
    assert any("Engine stop request raised" in record.getMessage() for record in caplog.records)


async def test_shutdown_neither_marks_nor_rotates(tmp_path, order):
    """A runtime interruption is not a human Stop: INTERRUPTED, no mark, no reconcile, no rotation - the cache stays resumable."""
    runner, policy = _runner()
    value = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    key = SessionKey("app", "user", "session-shutdown")
    run = await _start(value, runner, key)
    await value.shutdown()
    store = SQLiteRunStore(tmp_path / "runs.db")
    await store.initialize()
    try:
        record = await store.get_run(run.run_id, key=key)
    finally:
        await store.close()
    assert record is not None and record.status is RunStatus.INTERRUPTED and record.error_code == "RUNTIME_INTERRUPTED"
    assert policy.stop_calls == [] and policy.calls == [] and order == []


async def test_a_shutdown_during_the_rotation_still_finishes_the_run_as_cancelled(tmp_path, monkeypatch, caplog):
    """A shutdown that lands while the CancelledError handler awaits the rotation (<= 5 s) cancels the task a second time: the
    human's CANCELLED bookkeeping still lands (no record left to the store's stale-owner recovery), nothing is marked or rotated twice."""
    rotating = asyncio.Event()

    async def blocking_rotate(agent, *, user_id, session_id, app_name):
        assert app_name == "app"
        rotating.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(runner_module, "_rotate_provider_session", blocking_rotate)
    runner, policy = _runner()
    value = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    events: list[tuple] = []
    _record_finish_run(value, events, monkeypatch)
    key = SessionKey("app", "user", "session-shutdown-rotating")
    run = await _start(value, runner, key)
    with value._state_lock:   # the first cancel_run, without its polling loop (shutdown closes the store)
        owned = value._tasks[run.run_id]
        value._cancel_status[run.run_id] = RunStatus.CANCELLED
    value._request_stop_then_cancel(owned, key=key, run_id=run.run_id)
    await asyncio.wait_for(rotating.wait(), timeout=2)
    with caplog.at_level(logging.WARNING, logger="soulbot.runs.run_manager"):
        await value.shutdown()
    assert runner.closed.is_set() and events == [("finish_run", RunStatus.CANCELLED)]
    assert len(policy.stop_calls) == 1 and len(policy.calls) == 1
    assert any("interrupted by shutdown" in record.getMessage() for record in caplog.records)
    store = SQLiteRunStore(tmp_path / "runs.db")
    await store.initialize()
    try:
        record = await store.get_run(run.run_id, key=key)
    finally:
        await store.close()
    assert record is not None and record.status is RunStatus.CANCELLED and record.error_code == "RUN_CANCELLED"


async def test_a_policy_without_on_stop_request_takes_the_old_path(manager, order):
    """test_run_manager._CancelRecorder (an alpha.103 host callback): no pre-cancel mark, one reconcile, no rotation."""
    class _Recorder:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        def __call__(self, **kwargs):
            self.calls.append(kwargs)
            return {"action": "TERMINATED", "run_state": "ABANDONED"}

    runner, recorder = _Runner(), _Recorder()
    runner.agent = SimpleNamespace(name="agent", cancel_callback=recorder)
    key = SessionKey("app", "user", "session-legacy")
    run = await _start(manager, runner, key)
    assert manager._tasks[run.run_id].stop_request is None
    cancelled = await manager.cancel_run(run.run_id, key=key)
    assert cancelled.status is RunStatus.CANCELLED and runner.closed.is_set()
    assert recorder.calls == [{"session_id": "session-legacy", "run_id": run.run_id, "error_code": "RUN_CANCELLED", "user_id": "user", "app_name": "app"}] and order == []
