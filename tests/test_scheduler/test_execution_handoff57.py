"""An old execution must settle before its replacement consumes a timer."""
from __future__ import annotations

import asyncio
from contextlib import suppress

import pytest

from soulbot.events import Content, Event, Part
from soulbot.scheduler import cron as cron_module
from soulbot.scheduler.cron import CronScheduler
from soulbot.scheduler.schedule_service import ScheduleService
from soulbot.scheduler.sqlite_store import SqliteScheduleStore


async def wait_until(predicate):
    async def wait():
        while not predicate():
            await asyncio.sleep(.002)
    await asyncio.wait_for(wait(), timeout=4)


@pytest.fixture(autouse=True)
def local_ticks(monkeypatch):
    monkeypatch.setattr(cron_module, 'SCHEDULER_TICK_SECONDS', .01)


def setup_service(tmp_path, receiver, trigger=None, *, shutdown_timeout=1):
    cron = CronScheduler(shutdown_timeout=shutdown_timeout)
    store = SqliteScheduleStore(str(tmp_path / 'schedules.db'))
    service = ScheduleService(cron, store=store, runner_factory=receiver)
    service.add(trigger=trigger or {'type': 'interval', 'seconds': 60},
                task={'id': 'ordinary', 'message': 'synthetic'}, from_agent='Sender',
                to_agent='Receiver', origin_channel='web')
    return cron, service, store


@pytest.mark.asyncio
@pytest.mark.parametrize('operation', ['modify', 'cancel_readd', 'modify_twice'])
async def test_replacement_once_waits_until_original_finally_is_drained(tmp_path, operation):
    started, cleaning, release, replacement = (asyncio.Event() for _ in range(4))
    calls, active, peak = [], 0, 0

    async def receiver(_name, _message, _context):
        nonlocal active, peak
        calls.append(len(calls) + 1)
        active += 1
        peak = max(peak, active)
        try:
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
        finally:
            active -= 1

    cron, service, store = setup_service(tmp_path, receiver)
    await cron.start()
    try:
        await asyncio.wait_for(started.wait(), timeout=4)
        original = cron._job_tasks['sched:ordinary']
        if operation == 'cancel_readd':
            service.cancel('ordinary')
            service.add(trigger={'type': 'once', 'delay': 0},
                        task={'id': 'ordinary', 'message': 'synthetic'}, from_agent='Sender', to_agent='Receiver')
        else:
            service.modify('ordinary', {'type': 'once', 'delay': 0})
        await asyncio.wait_for(cleaning.wait(), timeout=4)
        if operation == 'modify_twice':
            service.modify('ordinary', {'type': 'once', 'delay': 0})
        await asyncio.sleep(.06)  # Leave the retiring execution across several real local ticks.
        job = cron.get_job('sched:ordinary')
        assert calls == [1] and not original.done()
        assert job.status == 'active' and job.trigger.fired is False and job.run_count == 0
        assert cron.get_stats()['detached_async_jobs'] == 1
        release.set()
        with suppress(asyncio.CancelledError):
            await original
        await asyncio.wait_for(replacement.wait(), timeout=4)
        await wait_until(lambda: store.get_entry('ordinary').status == 'completed')
        assert calls == [1, 2] and peak == 1
        assert store.get_entry('ordinary').last_result == 'replacement final'
        await wait_until(lambda: cron.get_stats()['detached_async_jobs'] == 0)
        assert cron.get_stats()['detached_async_jobs'] == 0
    finally:
        release.set()
        await cron.stop()
        assert not cron._job_tasks and not cron._detached_async_tasks and not service._entry_locks


@pytest.mark.asyncio
@pytest.mark.parametrize('resume_before_finish', [False, True])
async def test_pause_running_once_settles_without_rearming_consumed_work(tmp_path, resume_before_finish):
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def receiver(_name, _message, _context):
        calls.append(1)
        started.set()
        await release.wait()
        yield Event(author='Receiver', content=Content(parts=[Part(text='once final')]))

    cron, service, store = setup_service(tmp_path, receiver, {'type': 'once', 'delay': 0})
    await cron.start()
    try:
        await asyncio.wait_for(started.wait(), timeout=4)
        service.pause('ordinary')
        if resume_before_finish:
            service.resume('ordinary')
        release.set()
        await wait_until(lambda: not service._entry_locks)
        row = store.get_entry('ordinary')
        assert row.status == 'completed' and row.last_result == 'once final' and row.run_count == 1
        with pytest.raises(ValueError, match='not paused'):
            service.resume('ordinary')
        await asyncio.sleep(.03)
        assert calls == [1] and cron.get_job('sched:ordinary') is None
    finally:
        release.set()
        await cron.stop()


@pytest.mark.asyncio
async def test_pause_interval_keeps_pause_but_settles_current_result(tmp_path):
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def receiver(_name, _message, _context):
        calls.append(1)
        started.set()
        await release.wait()
        yield Event(author='Receiver', content=Content(parts=[Part(text='interval final')]))

    cron, service, store = setup_service(tmp_path, receiver)
    await cron.start()
    try:
        await asyncio.wait_for(started.wait(), timeout=4)
        service.pause('ordinary')
        release.set()
        await wait_until(lambda: not service._entry_locks)
        row = store.get_entry('ordinary')
        assert row.status == 'paused' and row.last_result == 'interval final'
        assert cron.get_job('sched:ordinary').status == 'paused'
        service.resume('ordinary')
        assert service.get('ordinary')['status'] == 'active'
        assert store.get_entry('ordinary').last_result == 'interval final' and calls == [1]
    finally:
        release.set()
        await cron.stop()


@pytest.mark.asyncio
async def test_busy_manual_execution_defers_once_without_consuming_new_definition(tmp_path):
    started, release, second, deferred = (asyncio.Event() for _ in range(4))
    calls = []

    async def receiver(_name, _message, _context):
        calls.append(len(calls) + 1)
        if len(calls) == 1:
            started.set()
            await release.wait()
            text = 'old final'
        else:
            second.set()
            text = 'new final'
        yield Event(author='Receiver', content=Content(parts=[Part(text=text)]))

    cron, service, store = setup_service(tmp_path, receiver)
    original_emit = cron._emit

    def emit(kind, data):
        if kind == 'cron.job.deferred':
            deferred.set()
        return original_emit(kind, data)

    cron._emit = emit
    manual = asyncio.create_task(service.fire_now('ordinary'))
    try:
        await asyncio.wait_for(started.wait(), timeout=4)
        service.modify('ordinary', {'type': 'once', 'delay': 0})
        await cron.start()
        await asyncio.sleep(.06)
        job = cron.get_job('sched:ordinary')
        assert job.status == 'active' and job.trigger.fired is False and job.run_count == 0
        assert deferred.is_set() and calls == [1]
        release.set()
        await manual
        await asyncio.wait_for(second.wait(), timeout=4)
        await wait_until(lambda: store.get_entry('ordinary').status == 'completed')
        assert calls == [1, 2] and store.get_entry('ordinary').last_result == 'new final'
    finally:
        release.set()
        with suppress(asyncio.CancelledError):
            await manual
        await cron.stop()


@pytest.mark.asyncio
async def test_cancelled_old_generation_cannot_overwrite_cancelled_entry(tmp_path):
    started, cleaning, release = (asyncio.Event() for _ in range(3))

    async def receiver(_name, _message, _context):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaning.set()
            await release.wait()
        yield Event(author='Receiver', content=Content(parts=[Part(text='unreachable')]))

    cron, service, store = setup_service(tmp_path, receiver)
    await cron.start()
    try:
        await asyncio.wait_for(started.wait(), timeout=4)
        task = cron._job_tasks['sched:ordinary']
        service.cancel('ordinary')
        await asyncio.wait_for(cleaning.wait(), timeout=4)
        release.set()
        with suppress(asyncio.CancelledError):
            await task
        assert store.get_entry('ordinary').status == 'completed'
        assert store.get_entry('ordinary').last_result is None
        assert cron.get_job('sched:ordinary') is None
    finally:
        release.set()
        await cron.stop()


@pytest.mark.asyncio
async def test_stop_retains_replaced_task_until_its_cleanup_really_finishes(tmp_path):
    started, cleaning, release, replacement = (asyncio.Event() for _ in range(4))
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
            yield Event(author='Receiver', content=Content(parts=[Part(text='new final')]))

    cron, service, _store = setup_service(tmp_path, receiver, shutdown_timeout=.03)
    await cron.start()
    try:
        await asyncio.wait_for(started.wait(), timeout=4)
        task = cron._job_tasks['sched:ordinary']
        service.modify('ordinary', {'type': 'once', 'delay': 0})
        await asyncio.wait_for(cleaning.wait(), timeout=4)
        await cron.stop()
        assert not task.done() and cron.get_stats()['detached_async_jobs'] == 1
        assert calls == [1]
        release.set()
        with suppress(asyncio.CancelledError):
            await task
        await cron.start()
        await asyncio.wait_for(replacement.wait(), timeout=4)
        assert calls == [1, 1]
    finally:
        release.set()
        await cron.stop()
