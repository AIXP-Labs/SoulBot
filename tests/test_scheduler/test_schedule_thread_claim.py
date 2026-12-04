"""Execution claims never wait on an asyncio lock owned by another loop."""

import asyncio
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest

from soulbot.scheduler.cron import CronScheduler
from soulbot.scheduler.schedule_service import ScheduleService


@pytest.mark.parametrize('debug', [False, True])
def test_same_entry_atomic_claim_across_two_thread_loops(monkeypatch, debug):
    service = ScheduleService(CronScheduler())  # not started: no loop owner
    rendezvous = threading.Barrier(2)
    start = threading.Barrier(2)
    guard = threading.Lock()
    original = asyncio.Lock
    calls, failures, loops = [], [], []

    class RacingOldLock(original):
        """Force the old locked()/acquire() gap; unused by an atomic thread claim."""
        checks = 0

        def locked(self):
            snapshot = super().locked()
            with guard:
                self.checks += 1
                synchronize = self.checks <= 2
            if synchronize:
                rendezvous.wait(timeout=2)
            return snapshot

        async def acquire(self):
            # Reject a foreign-loop waiter before creating it so the expected
            # red failure cannot strand an uncancellable asyncio Task.
            with guard:
                if self._locked:
                    raise RuntimeError('Non-atomic claim attempted to wait on another loop')
                self._locked = True
                return True

    monkeypatch.setattr(asyncio, 'Lock', RacingOldLock)

    async def body(entry_id):
        with guard:
            calls.append(entry_id)
        await asyncio.sleep(.05)

    service._on_fired_inner = body

    def run():
        async def invoke():
            loops.append(asyncio.get_running_loop())
            start.wait(timeout=2)
            await asyncio.wait_for(service.fire_now('one'), timeout=.5)
        try:
            asyncio.run(invoke(), debug=debug)
        except BaseException as exc:
            failures.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=.8)
    stalled = any(thread.is_alive() for thread in threads)
    if stalled:
        for loop in loops:
            if not loop.is_closed():
                def cancel_pending(loop=loop):
                    for task in asyncio.all_tasks(loop):
                        task.cancel()
                loop.call_soon_threadsafe(cancel_pending)
        for thread in threads:
            thread.join(timeout=2)
    assert not any(thread.is_alive() for thread in threads)
    assert not stalled, 'An observer waited for a foreign-loop wakeup instead of skipping'
    assert failures == []
    assert calls == ['one']
    assert service._entry_locks == {}


@pytest.mark.parametrize('debug', [False, True])
def test_different_entries_can_overlap_across_thread_loops(debug):
    service = ScheduleService(CronScheduler())
    inside = threading.Barrier(2)
    calls, failures = [], []

    async def body(entry_id):
        calls.append(entry_id)
        inside.wait(timeout=2)  # both enter before either returns
        await asyncio.sleep(0)

    service._on_fired_inner = body

    def run(entry_id):
        try:
            asyncio.run(service.fire_now(entry_id), debug=debug)
        except BaseException as exc:
            failures.append(exc)

    threads = [threading.Thread(target=run, args=(entry,)) for entry in ['one', 'two']]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)
    assert not any(thread.is_alive() for thread in threads)
    assert failures == []
    assert sorted(calls) == ['one', 'two']
    assert service._entry_locks == {}


@pytest.mark.parametrize('debug', [False, True])
def test_started_real_cron_rejects_foreign_loop_without_side_effects(debug):
    service = ScheduleService(CronScheduler())
    service._on_fired_inner = AsyncMock()
    ready, stop = threading.Event(), threading.Event()
    failures = []

    def owner():
        async def run():
            await service._cron.start()
            ready.set()
            try:
                while not stop.is_set():
                    await asyncio.sleep(.005)
            finally:
                await service._cron.stop()
        try:
            asyncio.run(run(), debug=debug)
        except BaseException as exc:
            failures.append(exc)

    thread = threading.Thread(target=owner)
    thread.start()
    try:
        assert ready.wait(timeout=2)
        with pytest.raises(RuntimeError, match='owner.*loop'):
            asyncio.run(service.fire_now('one'), debug=debug)
        service._on_fired_inner.assert_not_awaited()
        assert service._entry_locks == {} and service._entries == {}
    finally:
        stop.set()
        thread.join(timeout=3)
    assert not thread.is_alive()
    assert failures == []


@pytest.mark.parametrize('failure', [RuntimeError, asyncio.CancelledError])
async def test_exception_and_cancellation_release_claim(failure):
    service = ScheduleService(MagicMock(spec=CronScheduler))
    service._on_fired_inner = AsyncMock(side_effect=failure())
    with pytest.raises(failure):
        await service.fire_now('one')
    assert service._entry_locks == {}
    service._on_fired_inner = AsyncMock()
    await service.fire_now('one')
    service._on_fired_inner.assert_awaited_once_with('one')
    assert service._entry_locks == {}


async def test_mock_owner_loop_is_not_an_actual_loop_binding():
    service = ScheduleService(CronScheduler())
    service._cron._loop = MagicMock(spec=asyncio.AbstractEventLoop)
    service._on_fired_inner = AsyncMock()
    await service.fire_now('one')
    service._on_fired_inner.assert_awaited_once_with('one')
    assert service._entry_locks == {}
