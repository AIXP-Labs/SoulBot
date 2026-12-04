"""Tests for CronScheduler — add/remove/pause/resume, tick, concurrency."""

import asyncio
import threading
from datetime import datetime

import pytest

from soulbot.scheduler.cron import CronScheduler
from soulbot.scheduler.triggers import BaseTrigger, IntervalTrigger, OnceTrigger


class TestJobManagement:
    @pytest.mark.parametrize(
        "timeout",
        [0, -1, float("inf"), float("nan"), "bad"],
    )
    def test_rejects_invalid_shutdown_timeout(self, timeout):
        with pytest.raises(ValueError, match="positive finite"):
            CronScheduler(shutdown_timeout=timeout)

    def test_add_job(self):
        scheduler = CronScheduler()
        job_id = scheduler.add_job("j1", lambda: None, IntervalTrigger(seconds=10))
        assert job_id == "j1"
        assert scheduler.get_job("j1") is not None

    def test_add_job_accepts_explicit_timeout(self):
        scheduler = CronScheduler()
        scheduler.add_job(
            "j1",
            lambda: None,
            IntervalTrigger(seconds=10),
            timeout=42,
        )

        assert scheduler.get_job("j1").timeout == 42

    @pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan"), "bad"])
    def test_add_job_rejects_invalid_timeout(self, timeout):
        scheduler = CronScheduler()

        with pytest.raises(ValueError, match="positive finite"):
            scheduler.add_job(
                "j1",
                lambda: None,
                IntervalTrigger(seconds=10),
                timeout=timeout,
            )

    def test_add_duplicate_raises(self):
        scheduler = CronScheduler()
        scheduler.add_job("j1", lambda: None, IntervalTrigger(seconds=10))
        with pytest.raises(ValueError, match="already exists"):
            scheduler.add_job("j1", lambda: None, IntervalTrigger(seconds=10))

    def test_add_duplicate_replace(self):
        scheduler = CronScheduler()
        scheduler.add_job("j1", lambda: None, IntervalTrigger(seconds=10))
        scheduler.add_job("j1", lambda: None, IntervalTrigger(seconds=20), replace_existing=True)
        assert scheduler.get_job("j1").trigger.interval == 20

    def test_remove_job(self):
        scheduler = CronScheduler()
        scheduler.add_job("j1", lambda: None, IntervalTrigger(seconds=10))
        assert scheduler.remove_job("j1") is True
        assert scheduler.get_job("j1") is None

    def test_remove_nonexistent(self):
        scheduler = CronScheduler()
        assert scheduler.remove_job("nope") is False

    def test_pause_job(self):
        scheduler = CronScheduler()
        scheduler.add_job("j1", lambda: None, IntervalTrigger(seconds=10))
        assert scheduler.pause_job("j1") is True
        assert scheduler.get_job("j1").status == "paused"

    def test_pause_already_paused(self):
        scheduler = CronScheduler()
        scheduler.add_job("j1", lambda: None, IntervalTrigger(seconds=10))
        scheduler.pause_job("j1")
        assert scheduler.pause_job("j1") is False

    def test_resume_job(self):
        scheduler = CronScheduler()
        scheduler.add_job("j1", lambda: None, IntervalTrigger(seconds=10))
        scheduler.pause_job("j1")
        assert scheduler.resume_job("j1") is True
        job = scheduler.get_job("j1")
        assert job.status == "active"
        assert job.next_run is None  # recalculate

    def test_resume_active_noop(self):
        scheduler = CronScheduler()
        scheduler.add_job("j1", lambda: None, IntervalTrigger(seconds=10))
        assert scheduler.resume_job("j1") is False

    def test_get_jobs(self):
        scheduler = CronScheduler()
        scheduler.add_job("a", lambda: None, IntervalTrigger(seconds=5))
        scheduler.add_job("b", lambda: None, IntervalTrigger(seconds=10))
        assert len(scheduler.get_jobs()) == 2

    def test_get_stats(self):
        scheduler = CronScheduler()
        scheduler.add_job("a", lambda: None, IntervalTrigger(seconds=5))
        scheduler.add_job("b", lambda: None, IntervalTrigger(seconds=10))
        scheduler.pause_job("b")
        stats = scheduler.get_stats()
        assert stats["total_jobs"] == 2
        assert stats["active"] == 1
        assert stats["paused"] == 1
        assert stats["running_jobs"] == 0
        assert stats["sync_workers"] == 0
        assert stats["detached_sync_workers"] == 0


class TestSchedulerExecution:
    async def test_invalid_trigger_is_paused_without_stopping_scheduler(self):
        class BrokenTrigger(BaseTrigger):
            def next_fire_time(self, now):
                raise RuntimeError("private trigger detail")

        healthy_ran = asyncio.Event()

        async def healthy_job():
            healthy_ran.set()

        scheduler = CronScheduler()
        scheduler.add_job("broken", lambda: None, BrokenTrigger())
        scheduler.add_job("healthy", healthy_job, OnceTrigger(delay=0))
        await scheduler.start()
        try:
            await asyncio.wait_for(healthy_ran.wait(), timeout=1)
            broken = scheduler.get_job("broken")

            assert scheduler.is_running is True
            assert broken.status == "paused"
            assert broken.error_count == 1
            assert broken.last_error == "Trigger scheduling failed: RuntimeError"
        finally:
            await scheduler.stop()

    async def test_trigger_failure_after_execution_pauses_only_that_job(self):
        class BrokenAdvanceTrigger(BaseTrigger):
            def next_fire_time(self, now):
                return now

            def mark_fired(self, fire_time):
                raise RuntimeError("private trigger detail")

        job_ran = asyncio.Event()

        async def job():
            job_ran.set()

        scheduler = CronScheduler()
        scheduler.add_job("broken-advance", job, BrokenAdvanceTrigger())
        await scheduler.start()
        try:
            await asyncio.wait_for(job_ran.wait(), timeout=1)
            scheduled = scheduler.get_job("broken-advance")
            for _ in range(100):
                if scheduled.status == "paused":
                    break
                await asyncio.sleep(0.01)

            assert scheduler.is_running is True
            assert scheduled.run_count == 1
            assert scheduled.error_count == 1
            assert scheduled.status == "paused"
            assert scheduled.last_error == "Trigger scheduling failed: RuntimeError"
        finally:
            await scheduler.stop()

    async def test_stop_cancels_and_awaits_running_jobs(self):
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def long_job():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        scheduler = CronScheduler()
        scheduler.add_job("j1", long_job, OnceTrigger(delay=0))
        job = scheduler.get_job("j1")
        task = asyncio.create_task(scheduler._execute_job(job))
        scheduler._job_tasks["j1"] = task
        await started.wait()

        await scheduler.stop()

        assert task.done()
        assert cancelled.is_set()
        assert job.is_running is False

    async def test_stop_is_bounded_when_async_job_suppresses_cancellation(self):
        started = asyncio.Event()
        cancellation_seen = asyncio.Event()
        release = asyncio.Event()

        async def stubborn_job():
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancellation_seen.set()
                await release.wait()

        scheduler = CronScheduler(shutdown_timeout=0.05)
        scheduler.add_job("stubborn", stubborn_job, OnceTrigger(delay=0))
        job = scheduler.get_job("stubborn")
        task = asyncio.create_task(scheduler._execute_job(job))
        scheduler._job_tasks["stubborn"] = task
        task.add_done_callback(lambda completed: scheduler._job_task_done("stubborn", completed))
        await started.wait()

        try:
            await asyncio.wait_for(scheduler.stop(), timeout=0.5)

            assert cancellation_seen.is_set()
            assert task.done() is False
            assert job.is_running is True
            assert scheduler.get_stats()["detached_async_jobs"] == 1

            replacement_ran = asyncio.Event()

            async def replacement():
                replacement_ran.set()

            scheduler.add_job(
                "stubborn",
                replacement,
                OnceTrigger(delay=0),
                replace_existing=True,
            )
            await scheduler.start()
            await asyncio.sleep(0.3)
            assert replacement_ran.is_set() is False

            release.set()
            await asyncio.gather(task, return_exceptions=True)
            await asyncio.wait_for(replacement_ran.wait(), timeout=1)
            assert scheduler.get_stats()["detached_async_jobs"] == 0
        finally:
            release.set()
            if scheduler.is_running:
                await scheduler.stop()

    async def test_remove_cancels_running_job(self):
        started = asyncio.Event()

        async def long_job():
            started.set()
            await asyncio.Event().wait()

        scheduler = CronScheduler()
        scheduler.add_job("j1", long_job, OnceTrigger(delay=0))
        job = scheduler.get_job("j1")
        task = asyncio.create_task(scheduler._execute_job(job))
        scheduler._job_tasks["j1"] = task
        await started.wait()

        assert scheduler.remove_job("j1") is True
        await asyncio.gather(task, return_exceptions=True)

        assert task.cancelled()

    async def test_worker_thread_remove_cancels_on_owner_loop(self):
        started = asyncio.Event()

        async def long_job():
            started.set()
            await asyncio.Event().wait()

        scheduler = CronScheduler()
        scheduler.add_job("j1", long_job, OnceTrigger(delay=0))
        job = scheduler.get_job("j1")
        task = asyncio.create_task(scheduler._execute_job(job))
        scheduler._job_tasks["j1"] = task
        await started.wait()

        removed = await asyncio.to_thread(scheduler.remove_job, "j1")
        await asyncio.gather(task, return_exceptions=True)

        assert removed is True
        assert task.cancelled()

    async def test_sync_job_execution(self):
        results = []
        scheduler = CronScheduler()
        scheduler.add_job("j1", lambda: results.append("done"), OnceTrigger(delay=0))

        await scheduler.start()
        await asyncio.sleep(1.5)
        await scheduler.stop()

        assert "done" in results

    async def test_async_callable_object_is_awaited(self):
        results = []

        class AsyncCallable:
            async def __call__(self):
                await asyncio.sleep(0)
                results.append("awaited")

        scheduler = CronScheduler()
        scheduler.add_job("j1", AsyncCallable(), OnceTrigger(delay=0))
        job = scheduler.get_job("j1")

        await scheduler._execute_job(job)

        assert results == ["awaited"]
        assert job.run_count == 1

    async def test_sync_wrapper_returning_coroutine_is_awaited(self):
        results = []

        async def inner():
            await asyncio.sleep(0)
            results.append("awaited")

        def wrapper():
            return inner()

        scheduler = CronScheduler()
        scheduler.add_job("j1", wrapper, OnceTrigger(delay=0))
        job = scheduler.get_job("j1")

        await scheduler._execute_job(job)

        assert results == ["awaited"]
        assert job.run_count == 1

    @pytest.mark.parametrize("async_job", [False, True])
    async def test_job_timeout_error_is_not_misreported_as_deadline(self, async_job):
        def sync_failure():
            raise TimeoutError("private upstream timeout")

        async def async_failure():
            raise TimeoutError("private upstream timeout")

        scheduler = CronScheduler()
        scheduler.add_job(
            "j1",
            async_failure if async_job else sync_failure,
            OnceTrigger(delay=0),
        )
        job = scheduler.get_job("j1")

        await scheduler._execute_job(job)

        assert job.error_count == 1
        assert job.last_error == "TimeoutError"
        assert "timed out after" not in job.last_error

    async def test_timed_out_sync_job_blocks_replacement_until_worker_exits(self):
        started = threading.Event()
        release = threading.Event()
        old_calls = 0
        replacement_ran = asyncio.Event()

        def blocking_job():
            nonlocal old_calls
            old_calls += 1
            started.set()
            release.wait(timeout=2)

        async def replacement_job():
            replacement_ran.set()

        scheduler = CronScheduler()
        scheduler.add_job("j1", blocking_job, OnceTrigger(delay=0))
        original = scheduler.get_job("j1")
        original.timeout = 0.1

        try:
            await scheduler._execute_job(original)

            assert started.is_set()
            assert old_calls == 1
            assert original.is_running is True
            assert scheduler.get_stats()["detached_sync_workers"] == 1

            scheduler.add_job(
                "j1",
                replacement_job,
                OnceTrigger(delay=0),
                replace_existing=True,
            )
            await scheduler.start()
            await asyncio.sleep(0.35)
            assert replacement_ran.is_set() is False

            release.set()
            await asyncio.wait_for(replacement_ran.wait(), timeout=1.5)

            assert original.is_running is False
            assert scheduler.get_stats()["sync_workers"] == 0
        finally:
            release.set()
            if scheduler.is_running:
                await scheduler.stop()

    async def test_stop_keeps_sync_guard_until_worker_really_exits(self):
        started = threading.Event()
        release = threading.Event()

        def blocking_job():
            started.set()
            release.wait(timeout=2)

        scheduler = CronScheduler()
        scheduler.add_job("j1", blocking_job, OnceTrigger(delay=0))
        job = scheduler.get_job("j1")
        job.timeout = 10

        try:
            await scheduler.start()
            assert await asyncio.to_thread(started.wait, 1)

            await scheduler.stop()

            assert job.is_running is True
            assert scheduler.get_stats()["detached_sync_workers"] == 1

            release.set()
            for _ in range(100):
                if not job.is_running:
                    break
                await asyncio.sleep(0.01)

            assert job.is_running is False
            assert scheduler.get_stats()["sync_workers"] == 0
        finally:
            release.set()
            if scheduler.is_running:
                await scheduler.stop()

    async def test_async_job_execution(self):
        results = []

        async def async_task():
            results.append("async_done")

        scheduler = CronScheduler()
        scheduler.add_job("j1", async_task, OnceTrigger(delay=0))

        await scheduler.start()
        await asyncio.sleep(1.5)
        await scheduler.stop()

        assert "async_done" in results

    async def test_job_with_args(self):
        results = []

        def adder(a, b):
            results.append(a + b)

        scheduler = CronScheduler()
        scheduler.add_job(
            "j1",
            adder,
            OnceTrigger(delay=0),
            args=(3, 4),
        )

        await scheduler.start()
        await asyncio.sleep(1.5)
        await scheduler.stop()

        assert 7 in results

    async def test_job_error_increments_count(self):
        def bad():
            raise RuntimeError("boom")

        scheduler = CronScheduler()
        scheduler.add_job("j1", bad, OnceTrigger(delay=0))

        await scheduler.start()
        await asyncio.sleep(1.5)
        await scheduler.stop()

        job = scheduler.get_job("j1")
        assert job.error_count == 1
        assert job.last_error == "RuntimeError"
        assert job.status == "completed"
        assert job.next_run is None

    async def test_failed_interval_advances_instead_of_retrying_each_tick(self):
        def bad():
            raise RuntimeError("boom")

        scheduler = CronScheduler()
        scheduler.add_job("j1", bad, IntervalTrigger(seconds=60))
        job = scheduler.get_job("j1")
        await scheduler._execute_job(job)

        assert job.error_count == 1
        assert job.next_run is not None
        assert job.next_run > datetime.now()

    async def test_concurrency_guard(self):
        """A slow job should not be started again while running."""
        call_count = 0

        async def slow_task():
            nonlocal call_count
            call_count += 1
            await asyncio.sleep(3)

        scheduler = CronScheduler()
        scheduler.add_job("j1", slow_task, IntervalTrigger(seconds=1))

        await scheduler.start()
        await asyncio.sleep(2.5)
        await scheduler.stop()

        # Should only fire once because is_running blocks re-entry
        assert call_count == 1

    async def test_start_stop(self):
        scheduler = CronScheduler()
        assert scheduler.is_running is False
        await scheduler.start()
        assert scheduler.is_running is True
        await scheduler.stop()
        assert scheduler.is_running is False

    async def test_once_trigger_completes(self):
        scheduler = CronScheduler()
        scheduler.add_job("j1", lambda: None, OnceTrigger(delay=0))

        await scheduler.start()
        await asyncio.sleep(1.5)
        await scheduler.stop()

        job = scheduler.get_job("j1")
        assert job.status == "completed"
