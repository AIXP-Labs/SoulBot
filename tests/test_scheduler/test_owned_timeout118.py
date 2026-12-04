"""Owned Cron deadlines keep cancellation cleanup alive across Python versions."""
import asyncio
import inspect

import pytest

from soulbot.scheduler.cron import CronScheduler
from soulbot.scheduler.triggers import OnceTrigger


@pytest.fixture(autouse=True)
def fast_tick(monkeypatch):
    monkeypatch.setattr("soulbot.scheduler.cron.SCHEDULER_TICK_SECONDS", .003)


async def until(predicate):
    async def wait():
        while not predicate():
            await asyncio.sleep(.002)
    await asyncio.wait_for(wait(), 3)


async def test_repeated_caller_cancel_drains_real_callback_cleanup():
    entered, cleanup, release, finished = [asyncio.Event() for _ in range(4)]

    async def work():
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleanup.set()
            await release.wait()
            finished.set()

    cron = CronScheduler(shutdown_timeout=.02)
    cron.add_job("owned", work, OnceTrigger(delay=0))
    await cron.start()
    try:
        await asyncio.wait_for(entered.wait(), 3)
        wrapper = cron._job_tasks["owned"]
        wrapper.cancel()
        await asyncio.wait_for(cleanup.wait(), 3)
        wrapper.cancel()
        await asyncio.sleep(0)
        assert not wrapper.done() and not finished.is_set()
        release.set()
        result = await asyncio.gather(wrapper, return_exceptions=True)
        assert isinstance(result[0], asyncio.CancelledError)
        assert finished.is_set()
    finally:
        release.set()
        await cron.stop()


@pytest.mark.parametrize("late_cancel", [False, True])
async def test_deadline_cleanup_and_later_caller_cancel_are_distinct(late_cancel):
    entered, cleanup, release, finished = [asyncio.Event() for _ in range(4)]

    async def work():
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleanup.set()
            await release.wait()
            finished.set()

    cron = CronScheduler(shutdown_timeout=.02)
    cron.add_job("owned", work, OnceTrigger(delay=0), timeout=.02)
    await cron.start()
    try:
        await asyncio.wait_for(entered.wait(), 3)
        wrapper = cron._job_tasks["owned"]
        await asyncio.wait_for(cleanup.wait(), 3)
        if late_cancel:
            wrapper.cancel()
            await asyncio.sleep(0)
            wrapper.cancel()
        await asyncio.sleep(0)
        assert not wrapper.done()
        release.set()
        result = await asyncio.gather(wrapper, return_exceptions=True)
        assert finished.is_set()
        if late_cancel:
            assert isinstance(result[0], asyncio.CancelledError)
        else:
            assert result == [None] and not wrapper.cancelled()
            assert "timed out" in cron.get_job("owned").last_error
    finally:
        release.set()
        await cron.stop()


async def test_repeated_bounded_stop_keeps_old_owner_until_new_generation():
    entered, cleanup, release, finished, replacement = [asyncio.Event() for _ in range(5)]
    calls = []

    async def old():
        calls.append("old")
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleanup.set()
            await release.wait()
            finished.set()

    async def new():
        calls.append("new")
        replacement.set()

    cron = CronScheduler(shutdown_timeout=.02)
    cron.add_job("owned", old, OnceTrigger(delay=0))
    await cron.start()
    try:
        await asyncio.wait_for(entered.wait(), 3)
        wrapper = cron._job_tasks["owned"]
        await asyncio.wait_for(cron.stop(), 1)
        await asyncio.wait_for(cleanup.wait(), 3)
        await asyncio.wait_for(cron.stop(), 1)
        assert not wrapper.done() and cron.get_stats()["detached_async_jobs"] == 1
        cron.add_job("owned", new, OnceTrigger(delay=0), replace_existing=True)
        await cron.start()
        await asyncio.sleep(.03)
        assert calls == ["old"] and not replacement.is_set()
        release.set()
        await asyncio.wait_for(replacement.wait(), 3)
        assert finished.is_set() and calls == ["old", "new"]
        await until(lambda: cron.get_job("owned").run_count == 1)
        assert cron.get_job("owned").error_count == 0
    finally:
        release.set()
        await cron.stop()


async def test_synchronous_task_factory_failure_closes_unowned_coroutine():
    loop = asyncio.get_running_loop()
    previous = loop.get_task_factory()
    captured, calls = [], []

    def factory(loop, coroutine, **kwargs):
        if coroutine.cr_code.co_name == "_invoke_job":
            captured.append(coroutine)
            raise RuntimeError("synthetic invocation task rejection")
        if previous is not None:
            return previous(loop, coroutine, **kwargs)
        return asyncio.Task(coroutine, loop=loop, **kwargs)

    async def work():
        calls.append(1)

    cron = CronScheduler(shutdown_timeout=.02)
    cron.add_job("owned", work, OnceTrigger(delay=0))
    loop.set_task_factory(factory)
    try:
        await cron.start()
        await until(lambda: cron.get_job("owned").error_count == 1)
        assert calls == [] and len(captured) == 1
        assert inspect.getcoroutinestate(captured[0]) == inspect.CORO_CLOSED
    finally:
        loop.set_task_factory(previous)
        await cron.stop()
