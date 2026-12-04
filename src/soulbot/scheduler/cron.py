"""CronScheduler — AI-driven task scheduler with concurrent protection."""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import threading
import time
from dataclasses import dataclass, field
from contextvars import ContextVar
from datetime import datetime
from typing import TYPE_CHECKING, Any, Callable

from ..privacy import public_exception_summary
from .triggers import BaseTrigger, OnceTrigger

if TYPE_CHECKING:
    from ..bus.event_bus import EventBus

logger = logging.getLogger(__name__)


DEFAULT_JOB_TIMEOUT: float = 300.0  # 5 minutes
DEFAULT_SHUTDOWN_TIMEOUT: float = 5.0
SCHEDULER_TICK_SECONDS: float = 0.25


class JobDeferred:
    """A callback did not execute; keep its current trigger eligible."""

    __slots__ = ()


JOB_DEFERRED = JobDeferred()


@dataclass
class CronJob:
    """A scheduled job."""

    id: str
    func: Callable
    trigger: BaseTrigger
    args: tuple = ()
    kwargs: dict = field(default_factory=dict)
    timeout: float = DEFAULT_JOB_TIMEOUT
    status: str = "active"  # active / paused / completed
    created_at: float = field(default_factory=time.time)
    last_run: float | None = None
    next_run: datetime | None = None
    run_count: int = 0
    error_count: int = 0
    last_error: str | None = None
    is_running: bool = False  # concurrency guard


@dataclass
class _JobAttempt:
    scheduler: Any
    job: CronJob
    callback_task: asyncio.Task | None = None
    started: bool = False
    managed: bool = False
    settled: bool = False
    interrupted: bool = False
    active: bool = True


_CURRENT_ATTEMPT: ContextVar[_JobAttempt | None] = ContextVar('cron_attempt', default=None)


def _claim_service_attempt(callback, entry_id: str) -> _JobAttempt | None:
    """Only the scheduled callback task can hand phase tracking to its Service."""
    attempt = _CURRENT_ATTEMPT.get()
    if (attempt is None or not attempt.active or attempt.callback_task is not asyncio.current_task()
            or attempt.job.func != callback or attempt.job.kwargs != {'entry_id': entry_id}):
        return None
    with attempt.scheduler._state_lock:
        attempt.managed = True
        attempt.started = False
    return attempt


def _mark_service_attempt(attempt: _JobAttempt | None, *, started=False, settled=False,
                          interrupted=False) -> None:
    if attempt is not None:
        with attempt.scheduler._state_lock:
            if attempt.active and attempt.managed:
                attempt.started = attempt.started or started
                attempt.settled = attempt.settled or settled
                attempt.interrupted = attempt.interrupted or interrupted


@dataclass
class _SyncWorkerState:
    """State shared by the event loop and one synchronous worker thread."""

    job: CronJob
    started: bool = False
    finished: bool = False
    detached: bool = False


class _JobRaisedTimeoutError(Exception):
    """Distinguish a job's own TimeoutError from the scheduler deadline."""


class CronScheduler:
    """Async task scheduler with interval, cron, and one-shot triggers.

    Features:
    - Three trigger types (Interval, Cron, Once)
    - Concurrency protection (same job won't run twice)
    - EventBus integration
    - Pause/resume support
    """

    def __init__(
        self,
        bus: EventBus | None = None,
        *,
        shutdown_timeout: float = DEFAULT_SHUTDOWN_TIMEOUT,
    ) -> None:
        try:
            resolved_shutdown_timeout = float(shutdown_timeout)
        except (TypeError, ValueError) as exc:
            raise ValueError("Scheduler shutdown timeout must be a positive finite number") from exc
        if not math.isfinite(resolved_shutdown_timeout) or resolved_shutdown_timeout <= 0:
            raise ValueError("Scheduler shutdown timeout must be a positive finite number")

        self._jobs: dict[str, CronJob] = {}
        self._bus = bus
        self._shutdown_timeout = resolved_shutdown_timeout
        self._running = False
        self._tick_task: asyncio.Task | None = None
        self._job_tasks: dict[str, asyncio.Task[None]] = {}
        # Async jobs can suppress cancellation inside third-party code. Keep a
        # job-ID guard after bounded shutdown returns so a replacement cannot
        # overlap work that is still unwinding.
        self._detached_async_tasks: dict[str, asyncio.Task[None]] = {}
        # A timed-out or cancelled asyncio wrapper cannot stop a synchronous
        # function already running in a thread. Keep the job ID reserved until
        # that function really returns so replace/remove/re-add cannot overlap it.
        self._sync_workers: dict[str, _SyncWorkerState] = {}
        self._detached_sync_tasks: set[asyncio.Task[Any]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        # Web mode accepts CRUD calls from Telegram polling threads while the
        # tick loop belongs to FastAPI. Only short in-memory transitions are
        # protected; no coroutine is awaited while this lock is held.
        self._state_lock = threading.RLock()

    # ------------------------------------------------------------------
    # Job management
    # ------------------------------------------------------------------

    def add_job(
        self,
        job_id: str,
        func: Callable,
        trigger: BaseTrigger,
        *,
        args: tuple = (),
        kwargs: dict[str, Any] | None = None,
        replace_existing: bool = False,
        timeout: float = DEFAULT_JOB_TIMEOUT,
    ) -> str:
        """Add a job to the scheduler.

        Raises:
            ValueError: Job already exists and *replace_existing* is False.
        """
        try:
            job_timeout = float(timeout)
        except (TypeError, ValueError) as exc:
            raise ValueError("Job timeout must be a positive finite number") from exc
        if not math.isfinite(job_timeout) or job_timeout <= 0:
            raise ValueError("Job timeout must be a positive finite number")

        job = CronJob(
            id=job_id,
            func=func,
            trigger=trigger,
            args=args,
            kwargs=kwargs or {},
            timeout=job_timeout,
        )
        running: asyncio.Task[None] | None = None
        with self._state_lock:
            if job_id in self._jobs and not replace_existing:
                raise ValueError(f"Job already exists: {job_id}")
            if replace_existing:
                running = self._job_tasks.pop(job_id, None)
                if running is not None and not running.done():
                    self._detached_async_tasks[job_id] = running
            self._jobs[job_id] = job
        self._cancel_task(running)
        self._emit("cron.job.registered", {"job_id": job_id})
        return job_id

    def remove_job(self, job_id: str, *, cancel_running: bool = True) -> bool:
        """Remove a timer; completion can retain its current wrapper without cancelling it."""
        with self._state_lock:
            found = self._jobs.pop(job_id, None) is not None
            running = self._job_tasks.pop(job_id, None) if found else None
            if running is not None and not running.done():
                self._detached_async_tasks[job_id] = running
        if not found:
            return False
        if cancel_running:
            self._cancel_task(running)
        self._emit("cron.job.removed", {"job_id": job_id})
        return True

    def pause_job(self, job_id: str) -> bool:
        """Pause an active job."""
        with self._state_lock:
            job = self._jobs.get(job_id)
            changed = bool(job and job.status == "active")
            if changed:
                job.status = "paused"
        if changed:
            self._emit("cron.job.paused", {"job_id": job_id})
        return changed

    def resume_job(self, job_id: str) -> bool:
        """Resume a paused job."""
        with self._state_lock:
            job = self._jobs.get(job_id)
            changed = bool(job and job.status == "paused")
            if changed:
                job.status = "active"
                job.next_run = None  # recalculate on next tick
        if changed:
            self._emit("cron.job.resumed", {"job_id": job_id})
        return changed

    def get_jobs(self) -> list[CronJob]:
        """Return all jobs."""
        with self._state_lock:
            return list(self._jobs.values())

    def get_job(self, job_id: str) -> CronJob | None:
        """Get a job by ID."""
        with self._state_lock:
            return self._jobs.get(job_id)

    def get_stats(self) -> dict[str, Any]:
        """Return scheduler statistics."""
        with self._state_lock:
            jobs = list(self._jobs.values())
            return {
                "total_jobs": len(jobs),
                "active": sum(1 for j in jobs if j.status == "active"),
                "paused": sum(1 for j in jobs if j.status == "paused"),
                "completed": sum(1 for j in jobs if j.status == "completed"),
                "total_runs": sum(j.run_count for j in jobs),
                "total_errors": sum(j.error_count for j in jobs),
                "running_jobs": sum(1 for j in jobs if j.is_running),
                "detached_async_jobs": len(self._detached_async_tasks),
                "sync_workers": len(self._sync_workers),
                "detached_sync_workers": sum(
                    1 for worker in self._sync_workers.values() if worker.detached
                ),
                "running": self._running,
            }

    # ------------------------------------------------------------------
    # Scheduler loop
    # ------------------------------------------------------------------

    def _check_job_owner_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Reject a new loop while live wrappers still belong to another one.

        The caller holds the state lock. A bounded or cancelled stop may leave
        real cleanup running after the tick loop has stopped.
        """
        for task in (*self._job_tasks.values(), *self._detached_async_tasks.values()):
            if not task.done() and task.get_loop() is not loop:
                raise RuntimeError("CronScheduler has stopping jobs on another event loop")

    async def start(self) -> None:
        """Start the scheduler tick loop (idempotent)."""
        loop = asyncio.get_running_loop()
        with self._state_lock:
            if self._running:
                if self._loop is not loop:
                    raise RuntimeError("CronScheduler already runs on another event loop")
                return
            self._check_job_owner_loop(loop)
            self._running = True
            self._loop = loop
            self._tick_task = loop.create_task(self._tick_loop())
        if self._bus is not None:
            self._bus.bind_current_loop()

    async def stop(self) -> None:
        """Stop the scheduler."""
        loop = asyncio.get_running_loop()
        caller = asyncio.current_task()
        cancellation_count = caller.cancelling() if caller is not None else 0
        with self._state_lock:
            if self._loop is not None and self._loop is not loop:
                raise RuntimeError("CronScheduler must be stopped on its owner event loop")
            self._check_job_owner_loop(loop)
            self._running = False
            tick_task = self._tick_task
            self._tick_task = None
            running = list({**self._detached_async_tasks, **self._job_tasks}.items())
            # Transfer ownership before the first cancellation point. Even if
            # stop itself is cancelled, replacement/start must see old cleanup.
            for job_id, task in running:
                if not task.done():
                    self._detached_async_tasks[job_id] = task
            self._job_tasks.clear()

        try:
            if tick_task:
                tick_task.cancel()
            for _, task in running:
                if not task.done() and not task.cancelling():
                    task.cancel()
            if tick_task:
                try:
                    await tick_task
                except asyncio.CancelledError:
                    # The tick's own cancellation is expected. A new caller
                    # cancellation must propagate without waiting indefinitely.
                    if caller is not None and caller.cancelling() > cancellation_count:
                        raise
            if running:
                tasks = [task for _, task in running]
                done, pending = await asyncio.wait(
                    tasks,
                    timeout=self._shutdown_timeout,
                )
                if done:
                    await asyncio.gather(*done, return_exceptions=True)
                if pending:
                    logger.warning(
                        "Cron scheduler shutdown timed out after %.1fs; "
                        "%d async job(s) are still stopping",
                        self._shutdown_timeout,
                        len(pending),
                    )
        finally:
            with self._state_lock:
                for job_id, task in running:
                    if task.done() and self._detached_async_tasks.get(job_id) is task:
                        self._detached_async_tasks.pop(job_id, None)
                # A new start may have published a tick while this stop was
                # awaiting cleanup. Its owner loop belongs to that new start.
                if not self._running and self._tick_task is None and self._loop is loop:
                    self._loop = None

    @property
    def is_running(self) -> bool:
        with self._state_lock:
            return self._running

    async def _tick_loop(self) -> None:
        """Check frequently enough that short intervals do not drift by a second."""
        while self._running:
            tick_start = time.monotonic()
            now = datetime.now()

            with self._state_lock:
                jobs = list(self._jobs.values())
            for job in jobs:
                task: asyncio.Task[None] | None = None
                trigger_error: str | None = None
                with self._state_lock:
                    if self._jobs.get(job.id) is not job:
                        continue
                    if (
                        job.status != "active"
                        or job.is_running
                        or job.id in self._detached_async_tasks
                        or job.id in self._sync_workers
                    ):
                        continue

                    try:
                        if job.next_run is None:
                            job.next_run = job.trigger.next_fire_time(now)
                        if job.next_run is not None and not isinstance(job.next_run, datetime):
                            raise TypeError("next_fire_time() must return datetime or None")

                        if job.next_run is None:
                            job.status = "completed"
                        elif (now.timestamp() >= job.next_run.timestamp()
                              if job.next_run.tzinfo is not None else now >= job.next_run):
                            job.is_running = True
                            task = asyncio.create_task(self._execute_job(job))
                            self._job_tasks[job.id] = task
                    except Exception as exc:
                        trigger_error = self._pause_for_trigger_error(job, exc)

                if trigger_error is not None:
                    self._emit(
                        "cron.job.failed",
                        {
                            "job_id": job.id,
                            "error": trigger_error,
                        },
                    )
                    logger.warning(
                        "Job %s paused because its trigger failed: %s",
                        job.id,
                        trigger_error,
                    )
                if task is not None:
                    task.add_done_callback(
                        lambda completed, job_id=job.id, owner_job=job: self._job_task_done(
                            job_id,
                            completed,
                            job=owner_job,
                        )
                    )

            elapsed = time.monotonic() - tick_start
            await asyncio.sleep(max(0, SCHEDULER_TICK_SECONDS - elapsed))

    def _job_task_done(self, job_id: str, task: asyncio.Task[None], *, job: CronJob | None = None) -> None:
        with self._state_lock:
            if self._job_tasks.get(job_id) is task:
                self._job_tasks.pop(job_id, None)
            if self._detached_async_tasks.get(job_id) is task:
                self._detached_async_tasks.pop(job_id, None)
            worker = self._sync_workers.get(job_id)
            if job is not None and not (worker is not None and worker.job is job and not worker.finished):
                # A wrapper cancelled before its coroutine's first turn never
                # reaches _execute_job.finally. Reset only that exact old job.
                job.is_running = False
        if task.cancelled():
            return
        try:
            task.result()
        except Exception as exc:
            logger.error(
                "Cron job task ended unexpectedly: %s",
                public_exception_summary(exc),
            )

    async def _execute_job(self, job: CronJob) -> None:
        """Execute a single job with concurrency guard and timeout."""
        with self._state_lock:
            if job.id in self._sync_workers:
                return
            job.is_running = True
        self._emit("cron.job.fired", {"job_id": job.id})
        failure_error: str | None = None
        failure_outcome_unknown = False
        attempt = _JobAttempt(self, job)

        try:
            result = await self._invoke_with_timeout(job, attempt)
            if isinstance(result, JobDeferred):
                self._emit("cron.job.deferred", {"job_id": job.id})
                return

            with self._state_lock:
                job.run_count += 1
                job.last_run = time.time()
                run_count = job.run_count
            self._emit(
                "cron.job.completed",
                {
                    "job_id": job.id,
                    "run_count": run_count,
                },
            )

            with self._state_lock:
                trigger_error = self._advance_after_attempt(
                    job,
                    job.last_run,
                    attempt_failed=False,
                )
                if trigger_error is not None:
                    failure_error = job.last_error

        except asyncio.CancelledError:
            with self._state_lock:
                worker = self._sync_workers.get(job.id)
                may_start_late = bool(worker is not None and worker.job is job and not worker.finished)
                admitted = attempt.started or may_start_late
                unknown = admitted and (not attempt.settled or attempt.interrupted)
                if unknown:
                    job.error_count += 1
                    job.last_error = 'JOB_CANCELLED_OUTCOME_UNKNOWN'
                    job.last_run = time.time()
                    self._advance_after_attempt(job, job.last_run, attempt_failed=True)
            try:
                self._emit('cron.job.cancelled', {
                    'job_id': job.id, 'callback_started': attempt.started,
                    'outcome_unknown': unknown, 'detached_worker_may_start': may_start_late,
                })
            except Exception as exc:
                logger.warning('Cron cancellation notification failed: %s', public_exception_summary(exc))
            raise
        except asyncio.TimeoutError:
            with self._state_lock:
                worker = self._sync_workers.get(job.id)
                failure_outcome_unknown = bool(
                    worker is not None and worker.job is job and worker.detached
                )
                job.error_count += 1
                job.last_error = f"Job timed out after {job.timeout}s"
                self._advance_after_attempt(
                    job,
                    time.time(),
                    attempt_failed=True,
                )
                failure_error = job.last_error
            if failure_outcome_unknown:
                logger.error(
                    "Job %s timed out after %.0fs; synchronous worker is still "
                    "running and its outcome is unknown",
                    job.id,
                    job.timeout,
                )
            else:
                logger.error("Job %s timed out after %.0fs", job.id, job.timeout)
        except Exception as exc:
            reported_exc = (
                exc.__cause__
                if isinstance(exc, _JobRaisedTimeoutError) and exc.__cause__ is not None
                else exc
            )
            error_summary = public_exception_summary(reported_exc)
            with self._state_lock:
                job.error_count += 1
                job.last_error = error_summary
                self._advance_after_attempt(
                    job,
                    time.time(),
                    attempt_failed=True,
                )
                failure_error = job.last_error
            logger.warning("Job %s failed: %s", job.id, error_summary)
        finally:
            with self._state_lock:
                attempt.active = False
                worker = self._sync_workers.get(job.id)
                if not (worker is not None and worker.job is job and worker.detached):
                    job.is_running = False

        if failure_error is not None:
            event_data: dict[str, Any] = {
                "job_id": job.id,
                "error": failure_error,
            }
            if failure_outcome_unknown:
                event_data["outcome_unknown"] = True
            self._emit("cron.job.failed", event_data)

    async def _invoke_with_timeout(self, job: CronJob, attempt: _JobAttempt) -> Any:
        """Own the callback through cancellation on every supported Python."""
        operation = self._invoke_job(job, attempt)
        try:
            task = asyncio.create_task(operation, name=f"cron-callback:{job.id}")
        except BaseException:
            operation.close()
            raise
        owner = asyncio.current_task()
        try:
            return await asyncio.wait_for(asyncio.shield(task), timeout=job.timeout)
        except (asyncio.CancelledError, asyncio.TimeoutError) as outcome:
            cancellation = outcome if isinstance(outcome, asyncio.CancelledError) else None
            # Preserve the stdlib completed-at-deadline result rule, including
            # a callback that deferred without admitting receiver work.
            if cancellation is None and task.done():
                return task.result()
            if not task.done() and not task.cancelling():
                task.cancel()
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError as exc:
                    if owner is not None and owner.cancelling():
                        cancellation = cancellation or exc
                except Exception:
                    break
            if not task.cancelled():
                try:
                    task.result()
                except Exception as exc:
                    logger.warning("Cron callback cleanup failed: %s", public_exception_summary(exc))
            if cancellation is not None:
                raise cancellation
            raise

    async def _invoke_job(self, job: CronJob, attempt: _JobAttempt | None = None) -> Any:
        """Invoke sync, async, and callable-object jobs under one deadline."""
        token = _CURRENT_ATTEMPT.set(attempt)
        if attempt is not None:
            attempt.callback_task = asyncio.current_task()
        try:
            call_method = job.func.__call__
            is_async_callable = inspect.iscoroutinefunction(
                job.func
            ) or inspect.iscoroutinefunction(call_method)
            if is_async_callable:
                if attempt is not None:
                    with self._state_lock:
                        attempt.started = True
                result = job.func(*job.args, **job.kwargs)
            else:
                result = await self._invoke_sync_job(job, attempt)
            if inspect.isawaitable(result):
                return await result
            return result
        except asyncio.TimeoutError as exc:
            raise _JobRaisedTimeoutError from exc
        finally:
            _CURRENT_ATTEMPT.reset(token)

    async def _invoke_sync_job(self, job: CronJob, attempt: _JobAttempt | None = None) -> Any:
        """Run a synchronous callable while retaining its real thread lifetime."""
        state = _SyncWorkerState(job=job)
        with self._state_lock:
            if job.id in self._sync_workers:
                raise RuntimeError(f"Synchronous cron worker already active: {job.id}")
            self._sync_workers[job.id] = state

        def invoke() -> Any:
            with self._state_lock:
                state.started = True
                if attempt is not None:
                    attempt.started = True
            try:
                return job.func(*job.args, **job.kwargs)
            finally:
                self._sync_worker_finished(job.id, state)

        try:
            task = asyncio.create_task(
                asyncio.to_thread(invoke),
                name=f"cron-sync:{job.id}",
            )
        except BaseException:
            with self._state_lock:
                if self._sync_workers.get(job.id) is state:
                    self._sync_workers.pop(job.id, None)
            raise

        try:
            result = await asyncio.shield(task)
        except BaseException:
            with self._state_lock:
                if state.finished:
                    if self._sync_workers.get(job.id) is state:
                        self._sync_workers.pop(job.id, None)
                else:
                    state.detached = True
            if state.detached or not task.done():
                self._track_detached_sync_task(job.id, state, task)
            raise
        else:
            with self._state_lock:
                if self._sync_workers.get(job.id) is state:
                    self._sync_workers.pop(job.id, None)
            return result

    def _sync_worker_finished(
        self,
        job_id: str,
        state: _SyncWorkerState,
    ) -> None:
        """Release a detached worker guard from the worker thread itself."""
        with self._state_lock:
            state.finished = True
            if state.detached:
                if self._sync_workers.get(job_id) is state:
                    self._sync_workers.pop(job_id, None)
                state.job.is_running = False

    def _track_detached_sync_task(
        self,
        job_id: str,
        state: _SyncWorkerState,
        task: asyncio.Task[Any],
    ) -> None:
        """Retain and observe a task whose underlying thread outlived its caller."""
        with self._state_lock:
            self._detached_sync_tasks.add(task)
        task.add_done_callback(
            lambda completed: self._detached_sync_task_done(
                job_id,
                state,
                completed,
            )
        )

    def _detached_sync_task_done(
        self,
        job_id: str,
        state: _SyncWorkerState,
        task: asyncio.Task[Any],
    ) -> None:
        with self._state_lock:
            self._detached_sync_tasks.discard(task)
            # Executor shutdown can cancel work before the wrapper starts, so
            # its thread-finally cleanup would never run.
            if not state.started and self._sync_workers.get(job_id) is state:
                state.finished = True
                self._sync_workers.pop(job_id, None)
                state.job.is_running = False
        if task.cancelled():
            return
        try:
            result = task.result()
        except Exception as exc:
            logger.warning(
                "Detached synchronous cron worker %s later failed: %s",
                job_id,
                public_exception_summary(exc),
            )
            return
        if inspect.iscoroutine(result):
            result.close()
            logger.warning(
                "Detached synchronous cron worker %s returned a coroutine "
                "after its caller ended; coroutine was not executed",
                job_id,
            )
        elif inspect.isawaitable(result):
            logger.warning(
                "Detached synchronous cron worker %s returned an awaitable "
                "after its caller ended; awaitable was not executed",
                job_id,
            )

    @staticmethod
    def _pause_for_trigger_error(job: CronJob, exc: BaseException) -> str:
        """Pause one malformed trigger without terminating the tick loop."""
        error = f"Trigger scheduling failed: {public_exception_summary(exc)}"
        job.error_count += 1
        job.last_error = error
        job.status = "paused"
        job.next_run = None
        job.is_running = False
        return error

    @staticmethod
    def _advance_after_attempt(
        job: CronJob,
        finished_at: float,
        *,
        attempt_failed: bool,
    ) -> str | None:
        """Advance every trigger after an attempt, successful or not.

        Without this, an interval failure leaves its previous deadline in the
        past and retries every scheduler tick; a failed OnceTrigger can do the
        same forever. Retry policy belongs above this timing primitive.
        """
        try:
            job.trigger.mark_fired(finished_at)
            if isinstance(job.trigger, OnceTrigger):
                job.status = "completed"
            job.next_run = job.trigger.next_fire_time(datetime.now())
            if job.next_run is not None and not isinstance(job.next_run, datetime):
                raise TypeError("next_fire_time() must return datetime or None")
            return None
        except Exception as exc:
            trigger_error = f"Trigger scheduling failed: {public_exception_summary(exc)}"
            if attempt_failed and job.last_error:
                job.last_error = f"{job.last_error}; {trigger_error}"
            else:
                job.error_count += 1
                job.last_error = trigger_error
            job.status = "paused"
            job.next_run = None
            return trigger_error

    @staticmethod
    def _cancel_task(task: asyncio.Task[None] | None) -> None:
        """Cancel a task on its owner loop, including cross-thread callers."""
        if task is None or task.done():
            return
        owner_loop = task.get_loop()
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        if current_loop is owner_loop:
            task.cancel()
        elif not owner_loop.is_closed():
            owner_loop.call_soon_threadsafe(task.cancel)

    # ------------------------------------------------------------------
    # EventBus
    # ------------------------------------------------------------------

    def _emit(self, event_type: str, data: dict[str, Any]) -> None:
        """Publish event to bus (fire-and-forget)."""
        if self._bus is None:
            return
        from ..bus.events import BusEvent

        try:
            self._bus.publish_background(
                BusEvent(
                    type=event_type,
                    data=data,
                    source="cron_scheduler",
                )
            )
        except Exception as exc:
            logger.warning('Cron observer notification %s was not queued: %s',
                           event_type, public_exception_summary(exc))
