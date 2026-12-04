"""A cancelled shutdown must not lose real Cron task ownership."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import threading

import pytest

from soulbot.events import Content, Event, Part
from soulbot.scheduler import cron as cron_module
from soulbot.scheduler.cron import CronScheduler
from soulbot.scheduler.schedule_service import ScheduleService
from soulbot.scheduler.sqlite_store import SqliteScheduleStore
from soulbot.scheduler.triggers import OnceTrigger


@pytest.fixture(autouse=True)
def local_ticks(monkeypatch):
    monkeypatch.setattr(cron_module, 'SCHEDULER_TICK_SECONDS', .005)


async def until(predicate):
    async def wait():
        while not predicate():
            await asyncio.sleep(.002)
    await asyncio.wait_for(wait(), timeout=3)


class AsyncJob:
    def __init__(self):
        self.started = asyncio.Event()
        self.cleaning = asyncio.Event()
        self.release = asyncio.Event()
        self.finished = asyncio.Event()
        self.replacement = asyncio.Event()
        self.calls = []

    async def old(self):
        self.calls.append('old_started')
        self.started.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.calls.append('old_finally_started')
            self.cleaning.set()
            await self.release.wait()
            self.calls.append('old_finally_finished')
            self.finished.set()

    async def new(self):
        self.calls.append('replacement_started')
        self.replacement.set()


async def running_job():
    cron, job = CronScheduler(shutdown_timeout=.03), AsyncJob()
    cron.add_job('same', job.old, OnceTrigger(delay=0))
    await cron.start()
    await asyncio.wait_for(job.started.wait(), timeout=3)
    return cron, job, cron._job_tasks['same']


async def cancel_stop(cron, job, *, early=False, repeated=False):
    stop = asyncio.create_task(cron.stop())
    if early:
        # stop first runs through its synchronous ownership transfer, then its
        # first tick-task await is interrupted by the caller's cancellation.
        asyncio.get_running_loop().call_soon(stop.cancel)
    else:
        await asyncio.wait_for(job.cleaning.wait(), timeout=3)
        stop.cancel()
    if repeated:
        stop.cancel()
        stop.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(stop, timeout=3)
    await asyncio.wait_for(job.cleaning.wait(), timeout=3)


@pytest.mark.asyncio
@pytest.mark.parametrize('early,repeated', [(False, False), (False, True), (True, False)])
async def test_cancelled_stop_keeps_owner_until_same_id_replacement_can_run(early, repeated):
    cron, job, old = await running_job()
    try:
        await cancel_stop(cron, job, early=early, repeated=repeated)
        assert not old.done() and cron.get_stats()['detached_async_jobs'] == 1
        cron.add_job('same', job.new, OnceTrigger(delay=0), replace_existing=True)
        await cron.start()
        await asyncio.sleep(.04)
        assert not job.replacement.is_set() and not job.finished.is_set()
        job.release.set()
        await asyncio.wait_for(job.replacement.wait(), timeout=3)
        await until(lambda: old.done() and cron.get_stats()['detached_async_jobs'] == 0)
        assert job.calls.index('old_finally_finished') < job.calls.index('replacement_started')
        assert job.calls.count('replacement_started') == 1
    finally:
        job.release.set()
        await cron.stop()
        await asyncio.gather(old, return_exceptions=True)


@pytest.mark.asyncio
async def test_normal_bounded_stop_and_repeated_stop_do_not_recancel_cleanup():
    cron, job, old = await running_job()
    try:
        await asyncio.wait_for(cron.stop(), timeout=3)
        assert job.cleaning.is_set() and not old.done()
        cancellation_count = old.cancelling()
        await asyncio.wait_for(cron.stop(), timeout=3)
        assert old.cancelling() == cancellation_count
        assert not job.finished.is_set() and cron.get_stats()['detached_async_jobs'] == 1
        cron.add_job('same', job.new, OnceTrigger(delay=0), replace_existing=True)
        await cron.start()
        await asyncio.sleep(.04)
        assert not job.replacement.is_set()
        job.release.set()
        await asyncio.wait_for(job.replacement.wait(), timeout=3)
        assert job.calls.index('old_finally_finished') < job.calls.index('replacement_started')
    finally:
        job.release.set()
        await cron.stop()
        await asyncio.gather(old, return_exceptions=True)


@pytest.mark.asyncio
async def test_old_stop_cannot_clear_new_start_owner_loop():
    cron, job, old = await running_job()
    stop = asyncio.create_task(cron.stop())
    try:
        await asyncio.wait_for(job.cleaning.wait(), timeout=3)
        await cron.start()
        new_tick = cron._tick_task
        await asyncio.wait_for(stop, timeout=3)
        assert cron.is_running and cron._tick_task is new_tick and not new_tick.done()
        assert cron._loop is asyncio.get_running_loop()
        assert cron.get_stats()['detached_async_jobs'] == 1
    finally:
        job.release.set()
        await stop
        await cron.stop()
        await asyncio.gather(old, return_exceptions=True)


@pytest.mark.asyncio
async def test_foreign_loop_rejected_until_retiring_owner_really_finishes():
    cron, job, old = await running_job()

    def foreign_action(action):
        async def attempt():
            try:
                await getattr(cron, action)()
            except RuntimeError:
                return 'rejected'
            if action == 'start':
                await cron.stop()
            return 'accepted'
        return asyncio.run(attempt())

    try:
        await cancel_stop(cron, job)
        assert await asyncio.to_thread(foreign_action, 'start') == 'rejected'
        assert await asyncio.to_thread(foreign_action, 'stop') == 'rejected'
        job.release.set()
        await asyncio.gather(old, return_exceptions=True)
        await cron.stop()
        assert await asyncio.to_thread(foreign_action, 'start') == 'accepted'
    finally:
        job.release.set()
        await cron.stop()
        await asyncio.gather(old, return_exceptions=True)


@pytest.mark.asyncio
async def test_service_entry_claim_and_definition_still_settle_after_cancelled_stop(tmp_path):
    started, cleaning, release, replacement = [asyncio.Event() for _ in range(4)]
    calls = []

    async def receiver(_name, _message, _context):
        calls.append(1)
        if len(calls) == 1:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaning.set()
                await release.wait()
        else:
            replacement.set()
        yield Event(author='Receiver', content=Content(parts=[Part(text='replacement final')]))

    cron = CronScheduler(shutdown_timeout=.03)
    store = SqliteScheduleStore(str(tmp_path / 'schedules.db'))
    service = ScheduleService(cron, store=store, runner_factory=receiver)
    service.add(trigger={'type': 'once', 'delay': 0}, task={'id': 'same', 'message': 'fixture'},
                from_agent='Sender', to_agent='Receiver')
    await cron.start()
    await asyncio.wait_for(started.wait(), timeout=3)
    old = cron._job_tasks['sched:same']
    try:
        stop = asyncio.create_task(cron.stop())
        await asyncio.wait_for(cleaning.wait(), timeout=3)
        stop.cancel()
        with suppress(asyncio.CancelledError):
            await stop
        service.modify('same', {'type': 'once', 'delay': 0})
        await cron.start()
        await asyncio.sleep(.04)
        assert calls == [1] and not replacement.is_set()
        release.set()
        await asyncio.wait_for(replacement.wait(), timeout=3)
        await until(lambda: store.get_entry('same').status == 'completed')
        assert calls == [1, 1] and store.get_entry('same').last_result == 'replacement final'
        await until(lambda: not service._entry_locks)
        assert not service._entry_locks
    finally:
        release.set()
        await cron.stop()
        await asyncio.gather(old, return_exceptions=True)


@pytest.mark.asyncio
async def test_sync_worker_guard_survives_cancelled_stop_and_restart():
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    replacement = asyncio.Event()

    def worker():
        started.set()
        try:
            assert release.wait(3)
        finally:
            finished.set()

    async def new():
        assert finished.is_set()
        replacement.set()

    cron = CronScheduler(shutdown_timeout=.03)
    cron.add_job('same', worker, OnceTrigger(delay=0))
    await cron.start()
    try:
        assert await asyncio.to_thread(started.wait, 3)
        stop = asyncio.create_task(cron.stop())
        asyncio.get_running_loop().call_soon(stop.cancel)
        with suppress(asyncio.CancelledError):
            await stop
        assert cron.get_stats()['sync_workers'] == 1 and not finished.is_set()
        cron.add_job('same', new, OnceTrigger(delay=0), replace_existing=True)
        await cron.start()
        await asyncio.sleep(.04)
        assert not replacement.is_set()
        release.set()
        await asyncio.wait_for(replacement.wait(), timeout=3)
        await until(lambda: cron.get_stats()['sync_workers'] == 0)
    finally:
        release.set()
        await cron.stop()
