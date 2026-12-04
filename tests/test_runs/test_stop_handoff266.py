"""Real two-loop manager/SQLite handoffs; Engine stop effects are synthetic."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import threading
from types import SimpleNamespace

import pytest

from soulbot.agents.invocation_context import RunConfig
from soulbot.events import Content, Event, Part
from soulbot.runs import RunStatus, SessionKey, SessionRunManager, SQLiteRunStore
from soulbot.runs import run_manager as module


KEY = SessionKey("handoff266", "synthetic", "session")
_FIXTURE_WAIT_SECONDS = 10


class _LoopThread:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run)

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.ready.set()
        self.loop.run_forever()
        pending = asyncio.all_tasks(self.loop)
        for task in pending:
            task.cancel()
        self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        self.loop.run_until_complete(self.loop.shutdown_asyncgens())
        self.loop.close()

    def __enter__(self):
        self.thread.start()
        assert self.ready.wait(2)
        return self

    def __exit__(self, *_args):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(3)
        assert not self.thread.is_alive()


class _Runner:
    def __init__(self, label, current):
        self.label, self.current = label, current
        self.started = asyncio.Event()
        self.test_loop = asyncio.get_running_loop()
        self.finished = threading.Event()
        self.release = asyncio.Event()
        self.agent = SimpleNamespace(name="synthetic", cancel_callback=None)

    async def run(self, **_kwargs):
        self.current["cache"] = self.label
        self.test_loop.call_soon_threadsafe(self.started.set)
        try:
            yield Event(
                author="synthetic",
                invocation_id=self.label,
                content=Content(parts=[Part(text="prefix")]),
                partial=True,
            )
            await self.release.wait()
            yield Event(
                author="synthetic",
                invocation_id=self.label,
                content=Content(parts=[Part(text="final")]),
            )
        finally:
            self.finished.set()


class _Stop:
    def __init__(self, current):
        self.current, self.targets = current, []

    def on_stop_request(self, **_kwargs):
        self.targets.append(self.current["cache"])
        return {"action": "STOPPED"}

    def __call__(self, **_kwargs):
        return {"action": "skipped", "rotate_provider_session": False}


async def _until(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0.005)


@asynccontextmanager
async def _subject(tmp_path):
    manager = SessionRunManager(SQLiteRunStore(tmp_path / "handoff.db"), enable_heartbeat=False)
    await manager.start()
    with _LoopThread() as owner:
        current = {"cache": "none"}
        runner = _Runner("old", current)
        policy = _Stop(current)
        runner.agent.cancel_callback = policy
        run = await asyncio.wrap_future(
            asyncio.run_coroutine_threadsafe(
                manager.start_run(
                    runner=runner,
                    key=KEY,
                    message="synthetic",
                    source_channel="web",
                    run_config=RunConfig(),
                ),
                owner.loop,
            )
        )
        await asyncio.wait_for(runner.started.wait(), _FIXTURE_WAIT_SECONDS)
        try:
            yield manager, owner, runner, policy, run
        finally:
            owner.loop.call_soon_threadsafe(runner.release.set)
            await manager.shutdown(timeout=3)


def _queue_stop(monkeypatch, owner):
    original = owner.loop.call_soon_threadsafe
    captured = []
    queued = asyncio.Event()
    caller = asyncio.get_running_loop()

    def delay(callback, *args, **kwargs):
        if getattr(callback, "__name__", "") == "mark_then_cancel":
            captured.append((callback, args, kwargs))
            caller.call_soon_threadsafe(queued.set)
            return SimpleNamespace(cancel=lambda: None)
        return original(callback, *args, **kwargs)

    monkeypatch.setattr(owner.loop, "call_soon_threadsafe", delay)
    return captured, original, queued


@pytest.mark.parametrize("during_cleanup", [False, True])
async def test_foreign_stop_keeps_registration_fenced_until_owner_ack(
    tmp_path, monkeypatch, during_cleanup
):
    # This scenario holds a live ticket until explicit acknowledgement. The
    # revoked-handoff test below covers expiry with its own scoped deadline.
    monkeypatch.setattr(module, "_STOP_HANDOFF_SECONDS", 30)
    async with _subject(tmp_path) as (manager, owner, runner, policy, run):
        captured, original, queued = _queue_stop(monkeypatch, owner)
        caller = asyncio.get_running_loop()
        producer = manager._tasks[run.run_id].task
        owner_done, entering_cleanup, cleanup = asyncio.Event(), asyncio.Event(), asyncio.Event()
        original(producer.add_done_callback, lambda _: caller.call_soon_threadsafe(owner_done.set))
        real_prune = manager._prune_own_deletion_receipts
        lifecycle_lock = manager._session_lifecycle_lock
        request_stop = manager._request_stop_then_cancel
        tickets = []
        successor_entering, successor_acquired = asyncio.Event(), asyncio.Event()
        successor = None

        async def prune(*, completed_producer=None):
            if during_cleanup and completed_producer == run.run_id:
                caller.call_soon_threadsafe(entering_cleanup.set)
                await cleanup.wait()
            return await real_prune(completed_producer=completed_producer)

        def observe_handoff(owned, **kwargs):
            ticket = request_stop(owned, **kwargs)
            tickets.append(ticket)
            return ticket

        @asynccontextmanager
        async def observe_registration(key):
            is_successor = asyncio.current_task() is successor
            if is_successor:
                successor_entering.set()
            async with lifecycle_lock(key):
                if is_successor:
                    successor_acquired.set()
                yield

        monkeypatch.setattr(manager, "_prune_own_deletion_receipts", prune)
        monkeypatch.setattr(manager, "_session_lifecycle_lock", observe_registration)
        monkeypatch.setattr(manager, "_request_stop_then_cancel", observe_handoff)
        stopping = asyncio.create_task(manager.cancel_run(run.run_id, key=KEY))
        next_runner = _Runner("next", runner.current)
        try:
            await asyncio.wait_for(queued.wait(), _FIXTURE_WAIT_SECONDS)
            original(runner.release.set)
            if during_cleanup:
                await asyncio.wait_for(entering_cleanup.wait(), _FIXTURE_WAIT_SECONDS)
                assert manager._tasks[run.run_id].task is producer and not producer.done()
            else:
                await asyncio.wait_for(owner_done.wait(), _FIXTURE_WAIT_SECONDS)
                producer.result()
                assert run.run_id not in manager._tasks
            assert (await manager.store.get_run(run.run_id)).status is RunStatus.COMPLETED
            successor = asyncio.create_task(
                manager.start_run(
                    runner=next_runner,
                    key=KEY,
                    message="next",
                    source_channel="web",
                    run_config=RunConfig(),
                )
            )
            await asyncio.wait_for(successor_entering.wait(), _FIXTURE_WAIT_SECONDS)
            assert len(captured) == len(tickets) == 1
            ticket = tickets[0]
            assert not ticket.done() and not stopping.done(), "the original Stop ticket expired"
            assert not successor_acquired.is_set() and not successor.done()
            assert not next_runner.started.is_set(), "new registration escaped while Stop was queued"
            callback, args, kwargs = captured.pop()
            original(callback, *args, **kwargs)
            assert (await asyncio.wait_for(stopping, _FIXTURE_WAIT_SECONDS)).status is RunStatus.COMPLETED
            assert ticket.done() and not ticket.cancelled() and ticket.result() is during_cleanup
            await asyncio.wait_for(successor, _FIXTURE_WAIT_SECONDS)
            assert successor_acquired.is_set()
            await asyncio.wait_for(next_runner.started.wait(), _FIXTURE_WAIT_SECONDS)
            assert "next" not in policy.targets
            assert run.run_id not in manager._cancel_status
        finally:
            for callback, args, kwargs in captured:
                original(callback, *args, **kwargs)
            original(cleanup.set)
            next_runner.release.set()
            await asyncio.gather(
                stopping, *([successor] if successor else []), return_exceptions=True
            )


@pytest.mark.parametrize("cancel_waiter", [False, True])
async def test_unclaimed_handoff_is_revoked_before_fence_release(
    tmp_path, monkeypatch, cancel_waiter
):
    async with _subject(tmp_path) as (manager, owner, _runner, policy, run):
        captured, original, queued = _queue_stop(monkeypatch, owner)
        with monkeypatch.context() as first_stop:
            if not cancel_waiter:
                first_stop.setattr(module, "_STOP_HANDOFF_SECONDS", 0.05)
            stopping = asyncio.create_task(manager.cancel_run(run.run_id, key=KEY))
            await asyncio.wait_for(queued.wait(), _FIXTURE_WAIT_SECONDS)
            if cancel_waiter:
                stopping.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await stopping
            else:
                assert (await asyncio.wait_for(stopping, 1)).status is RunStatus.RUNNING
        assert run.run_id not in manager._cancel_status
        callback, args, kwargs = captured.pop()
        late_callback_dispatched = asyncio.Event()
        caller = asyncio.get_running_loop()
        original(callback, *args, **kwargs)
        original(caller.call_soon_threadsafe, late_callback_dispatched.set)
        await asyncio.wait_for(late_callback_dispatched.wait(), 2)
        assert policy.targets == [] and not manager._tasks[run.run_id].task.cancelling()
        monkeypatch.setattr(owner.loop, "call_soon_threadsafe", original)
        assert (await manager.cancel_run(run.run_id, key=KEY)).status is RunStatus.CANCELLED
        await _until(lambda: run.run_id not in manager._tasks)
        assert policy.targets == ["old"] and run.run_id not in manager._cancel_status


async def test_owner_loop_closes_between_check_and_post_without_sticky_cancel(
    tmp_path, monkeypatch
):
    async with _subject(tmp_path) as (manager, owner, _runner, policy, run):
        original = owner.loop.call_soon_threadsafe

        def closed_after_check(callback, *args, **kwargs):
            if getattr(callback, "__name__", "") == "mark_then_cancel":
                raise RuntimeError("Event loop is closed")
            return original(callback, *args, **kwargs)

        monkeypatch.setattr(owner.loop, "call_soon_threadsafe", closed_after_check)
        assert (
            await asyncio.wait_for(manager.cancel_run(run.run_id, key=KEY), 1)
        ).status is RunStatus.RUNNING
        assert not policy.targets and run.run_id not in manager._cancel_status
        monkeypatch.setattr(owner.loop, "call_soon_threadsafe", original)
        assert (await manager.cancel_run(run.run_id, key=KEY)).status is RunStatus.CANCELLED


async def test_already_closed_owner_loop_refuses_handoff_without_claiming_stop(tmp_path):
    async with _subject(tmp_path) as (manager, _owner, _runner, policy, run):
        owned = manager._tasks[run.run_id]
        real_loop = owned.loop
        closed_loop = asyncio.new_event_loop()
        closed_loop.close()
        # Controlled ownership-edge seam; actual record/producer stay in the live
        # second loop, so teardown can still drain them without orphaned Tasks.
        owned.loop = closed_loop
        try:
            assert (
                await asyncio.wait_for(manager.cancel_run(run.run_id, key=KEY), 1)
            ).status is RunStatus.RUNNING
            assert not policy.targets and run.run_id not in manager._cancel_status
        finally:
            owned.loop = real_loop
        assert (await manager.cancel_run(run.run_id, key=KEY)).status is RunStatus.CANCELLED


@pytest.mark.parametrize("callback_aborts", [False, True])
async def test_cancelled_waiter_drains_claimed_callback_before_releasing_fence(
    tmp_path, callback_aborts
):
    async with _subject(tmp_path) as (manager, _owner, _runner, policy, run):
        entered, release = threading.Event(), threading.Event()
        original = policy.on_stop_request

        def blocking(**kwargs):
            entered.set()
            assert release.wait(2)
            if callback_aborts:
                raise asyncio.CancelledError
            return original(**kwargs)

        manager._tasks[run.run_id].stop_request = blocking
        stopping = asyncio.create_task(manager.cancel_run(run.run_id, key=KEY))
        acquired = asyncio.Event()

        async def register_probe():
            async with manager._session_lifecycle_lock(KEY):
                acquired.set()

        probe = None
        try:
            await _until(entered.is_set)
            stopping.cancel()
            probe = asyncio.create_task(register_probe())
            await asyncio.sleep(0.03)
            assert not stopping.done() and not acquired.is_set()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(stopping, 2)
            await asyncio.wait_for(probe, 2)
            if callback_aborts:
                assert (await manager.store.get_run(run.run_id)).status is RunStatus.RUNNING
                assert not policy.targets and run.run_id not in manager._cancel_status
                manager._tasks[run.run_id].stop_request = original
                assert (await manager.cancel_run(run.run_id, key=KEY)).status is RunStatus.CANCELLED
            await _until(lambda: run.run_id not in manager._tasks)
            assert (await manager.store.get_run(run.run_id)).status is RunStatus.CANCELLED
            assert policy.targets == ["old"] and run.run_id not in manager._cancel_status
        finally:
            release.set()
            await asyncio.gather(stopping, *([probe] if probe else []), return_exceptions=True)


async def test_policy_cancellation_does_not_become_an_endless_ack_wait(tmp_path):
    async with _subject(tmp_path) as (manager, _owner, _runner, policy, run):
        owned = manager._tasks[run.run_id]
        original = owned.stop_request

        def aborted(**_kwargs):
            raise asyncio.CancelledError

        owned.stop_request = aborted
        assert (
            await asyncio.wait_for(manager.cancel_run(run.run_id, key=KEY), 1)
        ).status is RunStatus.RUNNING
        assert not policy.targets and run.run_id not in manager._cancel_status
        owned.stop_request = original
        assert (await manager.cancel_run(run.run_id, key=KEY)).status is RunStatus.CANCELLED
