"""Background ownership and durable fan-out for Session runs."""

from __future__ import annotations

import asyncio
import concurrent.futures
import inspect
import logging
import os
import socket
import threading
import time
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass
from typing import Any, TypeVar

from ..agents.invocation_context import RunConfig
from ..events.event import Event
from ..privacy import public_exception_summary
from .constants import (
    DEFAULT_RUN_RETENTION_DAYS,
    DEFAULT_RUNTIME_HEARTBEAT_SECONDS,
    DEFAULT_RUNTIME_STALE_SECONDS,
)
from .models import (
    ActiveRunError,
    ENGINE_FUNCTIONAL_OUTCOME_STATE_KEY,
    FunctionalStatus,
    RunDeletionReconciliationPendingError,
    RunEventRecord,
    RunIntegrityError,
    RunJournalDeleteResult,
    RunNotFoundError,
    RunOwnershipError,
    RunRecord,
    RunStatus,
    SessionKey,
    TerminalReconciliationPendingError,
)
from .sqlite_run_store import SQLiteRunStore
from .lifecycle_lock import session_lifecycle_lock
from .deletion_receipt import session_key_hash, terminal_signature


logger = logging.getLogger(__name__)
_SessionActionResult = TypeVar("_SessionActionResult")

# alpha.105 (04 series doc 259, spec §2.5): the runner ends a host run with one of these codes when the engine asked the human
# (SUPPLY_INTERRUPTED, a question was posted) or waits for its supply by itself (SUPPLY_WAITING, a notice / a probe); the run is
# INTERRUPTED, not FAILED - RunStatus and the sqlite CHECK constraint gain no value, error_code is the discriminator the UI reads.
SUPPLY_INTERRUPTION_CODES = frozenset({"SUPPLY_INTERRUPTED", "SUPPLY_WAITING"})
EXECUTION_INTERRUPTION_CODES = frozenset({"ENGINE_FAULT_PAUSED", "ENGINE_NO_PROGRESS"})
_STOP_HANDOFF_SECONDS = 10.0
_STOP_ROTATION_SECONDS = 5.0


def _functional_outcome_from_callback_event(
    event: Event, *, terminal_seen: bool
) -> tuple[FunctionalStatus, str | None] | None:
    """Accept only a post-final, content-free Engine callback state marker."""
    if not terminal_seen or event.content is not None or event.error_code or event.partial:
        return None
    marker = event.actions.state_delta.get(ENGINE_FUNCTIONAL_OUTCOME_STATE_KEY)
    if not isinstance(marker, dict):
        return None
    if marker.get("provenance_owner") not in ("execute_engine_after_agent_callback","execute_engine_recovery_checkpoint"):
        logger.warning("Ignored untrusted Engine functional outcome marker")
        return None
    try:
        status = FunctionalStatus(str(marker.get("functional_status") or ""))
    except ValueError:
        logger.warning("Ignored Engine functional outcome marker with invalid status")
        return None
    error_code = marker.get("functional_error_code")
    if error_code is not None and (
        not isinstance(error_code, str) or not error_code or len(error_code) > 200
    ):
        logger.warning("Ignored Engine functional outcome marker with invalid error code")
        return None
    return status, error_code


@dataclass(slots=True)
class _OwnedTask:
    loop: asyncio.AbstractEventLoop
    task: asyncio.Task[None]
    runner_name: str
    # alpha.104 (04 series doc 256 H2): the agent's cancel policy's on_stop_request, called before task.cancel();
    # None for an agent without one (a legacy engine, or the test doubles), which keeps the old cancel path.
    stop_request: Callable[..., dict] | None = None


@dataclass(eq=False, slots=True)
class _Subscriber:
    loop: asyncio.AbstractEventLoop
    event: asyncio.Event


@dataclass(eq=False, slots=True)
class _LifecycleOperation:
    loop: asyncio.AbstractEventLoop
    task: asyncio.Task


@dataclass(frozen=True, slots=True)
class _TerminalIntent:
    """Content-free metadata, never an instruction to repeat execution."""

    status: RunStatus
    error_code: str | None = None
    terminal_seq: int | None = None
    canonical_event_id: str | None = None
    functional_status: FunctionalStatus | None = None
    functional_error_code: str | None = None
    # A Host failure append atomically finalizes its row. If its COMMIT reply
    # was lost, recognize that exact Event instead of demanding another result.
    failure_event_id: str | None = None
    failure_event_error_code: str | None = None


async def _drain_lifecycle(awaitable: Awaitable[Any]) -> tuple[Any, bool]:
    """Resolve a started mutation before cancellation releases its outer fence.

    Cancelling to_thread only cancels the waiter, not its SQLite worker. Shield
    alone is insufficient: we must retain and drain the result as well. No new
    producer is launched for a cancelled registration.
    """
    try:
        task = asyncio.ensure_future(awaitable)
    except BaseException:
        if inspect.iscoroutine(awaitable):
            awaitable.close()
        raise
    cancelled = False
    while True:
        try:
            return await asyncio.shield(task), cancelled
        except asyncio.CancelledError:
            if task.cancelled():
                raise
            cancelled = True


class SessionRunManager:
    """Own Runner tasks independently from Web or Telegram subscribers."""

    def __init__(
        self,
        store: SQLiteRunStore,
        *,
        instance_id: str | None = None,
        host: str | None = None,
        port: int | None = None,
        retention_days: int = DEFAULT_RUN_RETENTION_DAYS,
        heartbeat_seconds: float = DEFAULT_RUNTIME_HEARTBEAT_SECONDS,
        stale_seconds: float = DEFAULT_RUNTIME_STALE_SECONDS,
        enable_heartbeat: bool = True,
    ) -> None:
        if retention_days < 0:
            raise ValueError("retention_days must be non-negative")
        if heartbeat_seconds <= 0 or stale_seconds <= heartbeat_seconds:
            raise ValueError("Runtime heartbeat/stale intervals are invalid")
        self.store = store
        self.instance_id = instance_id or str(uuid.uuid4())
        self.host = host or socket.gethostname()
        self.port = port
        self.retention_days = retention_days
        self.heartbeat_seconds = heartbeat_seconds
        self.stale_seconds = stale_seconds
        self.enable_heartbeat = enable_heartbeat

        self._state_lock = threading.RLock()
        self._start_future: concurrent.futures.Future[None] | None = None
        self._initialization_task: asyncio.Task[None] | None = None
        self._initialization_body_task: asyncio.Task[None] | None = None
        self._instance_registered = False
        self._started = False
        self._accepting = True
        self._lease_lost = False
        self._shutdown = False
        self._tasks: dict[str, _OwnedTask] = {}
        self._cancel_status: dict[str, RunStatus] = {}
        self._subscribers: dict[str, set[_Subscriber]] = {}
        self._lifecycle_operations: set[_LifecycleOperation] = set()
        self._shutdown_future: concurrent.futures.Future[None] | None = None
        self._shutdown_complete = False
        self._heartbeat_stop = threading.Event()
        self._heartbeat_thread: threading.Thread | None = None
        self._last_prune_at = 0.0
        self._runs_started_total = 0
        self._events_committed_total = 0
        self._events_delivered_total = 0
        self._journal_write_failures_total = 0
        self._journal_write_seconds_total = 0.0
        self._journal_write_seconds_max = 0.0
        self._journal_write_failures_by_phase: dict[str, int] = {}
        self._terminal_intents: dict[str, _TerminalIntent] = {}
        self._terminal_keys: dict[str, SessionKey] = {}
        self._terminal_deleted_total = 0
        self._terminal_futures: dict[str, concurrent.futures.Future[bool]] = {}
        self._terminal_retry_attempts = 4
        self._terminal_retry_delay = 0.05
        self._terminal_retries_total = 0
        self._terminal_attempt_counts: dict[str, int] = {}

    async def start(self) -> None:
        """Wait for manager-owned initialization, without transferring cancellation."""
        with self._state_lock:
            if self._shutdown:
                raise RuntimeError("Run manager is shut down")
            if self._started:
                return
            if self._start_future is None:
                future: concurrent.futures.Future[None] = concurrent.futures.Future()
                self._start_future = future
                initializer = self._initialize_owner(future)
                try:
                    task = asyncio.get_running_loop().create_task(
                        initializer, name="session-run-initialization",
                    )
                except BaseException as exc:
                    initializer.close()
                    self._start_future = None
                    future.set_exception(exc)
                    raise
                if not task.done():
                    self._initialization_task = task
                start_future = future
            else:
                start_future = self._start_future

        await asyncio.shield(asyncio.wrap_future(start_future))
        with self._state_lock:
            if self._shutdown:
                raise RuntimeError("Run manager is shut down")

    async def _initialize_owner(self, future: concurrent.futures.Future[None]) -> None:
        """Only this task settles shared startup; cancelled callers cannot stop it."""
        try:
            _, cancelled = await _drain_lifecycle(self._initialize_store())
            if cancelled:
                raise asyncio.CancelledError
            with self._state_lock:
                self._started = True
                if not self._shutdown:
                    self._start_heartbeat_locked()
        except BaseException as exc:
            with self._state_lock:
                if self._start_future is future:
                    self._start_future = None
            future.set_exception(exc)
        else:
            future.set_result(None)
        finally:
            with self._state_lock:
                if self._initialization_task is asyncio.current_task():
                    self._initialization_task = None

    async def _initialize_store(self) -> None:
        with self._state_lock:
            self._initialization_body_task = asyncio.current_task()
        try:
            await self.store.initialize()
            now = time.time()
            await self.store.register_instance(
                self.instance_id, pid=os.getpid(), host=self.host, port=self.port, now=now,
            )
            with self._state_lock:
                self._instance_registered = True
            interrupted = await self.store.recover_stale_runs(
                current_instance_id=self.instance_id,
                stale_before=now - self.stale_seconds, now=now,
            )
            if interrupted:
                logger.warning("Recovered %d stale Session run(s) as INTERRUPTED", interrupted)
            await self._prune_runtime_instances(now)
            await self._prune_terminal_runs(now)
        finally:
            with self._state_lock:
                if self._initialization_body_task is asyncio.current_task():
                    self._initialization_body_task = None

    def _start_heartbeat_locked(self) -> None:
        if not self.enable_heartbeat or self._heartbeat_thread is not None:
            return

        def heartbeat() -> None:
            while not self._heartbeat_stop.wait(self.heartbeat_seconds):
                try:
                    self.store.heartbeat_instance_blocking(self.instance_id)
                    candidates = self.store.get_own_deletion_receipt_candidates_blocking(self.instance_id)
                    eligible = self._eligible_receipt_cleanup(candidates)
                    self.store.prune_deletion_receipt_candidates_blocking(self.instance_id, eligible)
                except RunOwnershipError:
                    self._lose_lease()
                    logger.error('Run manager lease lost; new runs are fenced and local producers interrupted')
                    break
                except Exception as exc:
                    logger.error(
                        "Run manager heartbeat failed: %s",
                        public_exception_summary(exc),
                    )

        self._heartbeat_thread = threading.Thread(
            target=heartbeat,
            daemon=True,
            name="soulbot-run-heartbeat",
        )
        self._heartbeat_thread.start()

    def _lose_lease(self) -> None:
        """Fence permanently until a new manager with a new instance token starts."""
        with self._state_lock:
            if self._lease_lost:
                return
            self._lease_lost = True
            self._accepting = False
            owned_tasks = tuple((run_id, task) for run_id, task in self._tasks.items()
                                if run_id not in self._terminal_intents)
            for run_id, _ in owned_tasks:
                self._cancel_status[run_id] = RunStatus.INTERRUPTED
        for _, owned in owned_tasks:
            try:
                if not owned.loop.is_closed():
                    owned.loop.call_soon_threadsafe(owned.task.cancel)
            except RuntimeError:
                # The loop may close after is_closed(). One disappearing loop
                # must not prevent cancellation on the remaining owner loops.
                logger.warning('Owner loop closed during lost-lease cancellation')

    async def start_run(
        self,
        *,
        runner: Any,
        key: SessionKey,
        message: str,
        source_channel: str,
        run_config: RunConfig,
    ) -> RunRecord:
        await self.start()
        async with self._lifecycle_operation(), self._session_lifecycle_lock(key):
            with self._state_lock:
                if not self._accepting:
                    raise RuntimeError('Run manager lease is lost' if self._lease_lost else 'Run manager is shutting down')

            # User-supplied Runner/Agent descriptors can raise. Validate all
            # task metadata before committing acceptance or scheduling work.
            runner_agent = getattr(runner, "agent", None)
            runner_name = getattr(runner_agent, "name", "")
            publication_owner = getattr(runner, "agent_name", None) or runner_name
            registration_bus = getattr(runner, "bus", None)
            stop_request = getattr(
                getattr(runner_agent, "cancel_callback", None), "on_stop_request", None,
            )
            try:
                # Validate before accepting work even when the heartbeat thread
                # has not observed a removed/stopped lease yet. create_run checks
                # again in its transaction, closing the check/create race.
                await self.store.heartbeat_instance(self.instance_id)
            except RunOwnershipError:
                self._lose_lease()
                raise

            if time.time() - self._last_prune_at >= 86400:
                now = time.time()
                await self._prune_runtime_instances(now)
                await self._prune_terminal_runs(now)
            run_id = str(uuid.uuid4())
            record, cancelled = await _drain_lifecycle(self.store.create_run(
                run_id=run_id,
                key=key,
                source_channel=source_channel,
                owner_instance_id=self.instance_id,
                stale_before=time.time() - self.stale_seconds,
            ))
            loop = asyncio.get_running_loop()
            task = None
            handoff_aborted = False
            try:
                with self._state_lock:
                    accepting = self._accepting
                    if cancelled or not accepting:
                        handoff_aborted = True
                        task = None
                    else:
                        # Atomic handoff relative to shutdown/lease loss: the
                        # accepted operation or its producer is always tracked.
                        producer = self._produce(
                            run_id=run_id, runner=runner, key=key,
                            message=message, run_config=run_config,
                            publication_owner=publication_owner,
                        )
                        try:
                            task = loop.create_task(producer, name=f"session-run:{run_id}")
                        except BaseException:
                            producer.close()
                            raise
                    if task is None:
                        error_code = (
                            "RUNTIME_LEASE_LOST" if self._lease_lost
                            else "RUNTIME_INTERRUPTED" if self._shutdown
                            else "RUN_REGISTRATION_CANCELLED"
                        )
                    else:
                        self._tasks[run_id] = _OwnedTask(
                            loop=loop,
                            task=task,
                            runner_name=runner_name,
                            stop_request=stop_request,
                        )
                if task is None:
                    await self._settle_terminal(run_id, _TerminalIntent(
                        RunStatus.INTERRUPTED, error_code,
                    ), key=key)
                    self._notify(run_id)
                    if cancelled:
                        raise asyncio.CancelledError
                    raise RuntimeError("Run manager stopped accepting during registration")
                with self._state_lock:
                    self._runs_started_total += 1
            except BaseException:
                if not handoff_aborted:
                    await self._settle_terminal(run_id, _TerminalIntent(
                        RunStatus.FAILED, "RUN_TASK_START_FAILED",
                    ), key=key)
                self._notify(run_id)
                raise
        bus = registration_bus
        if bus is not None:
            from ..bus.events import BusEvent, SESSION_UPDATED
            try:
                await bus.publish(BusEvent(type=SESSION_UPDATED, source='run_manager',
                    data=dict(app_name=key.app_name, user_id=key.user_id,
                              session_id=key.session_id, run_id=run_id)))
            except Exception as exc:
                logger.error('Run registration notification failed; durable run remains active: %s',
                             public_exception_summary(exc))
        return record

    @asynccontextmanager
    async def _lifecycle_operation(self) -> AsyncIterator[None]:
        loop = asyncio.get_running_loop()
        operation = _LifecycleOperation(loop, asyncio.current_task())
        with self._state_lock:
            if not self._accepting:
                raise RuntimeError(
                    "Run manager lease is lost" if self._lease_lost
                    else "Run manager is shutting down"
                )
            self._lifecycle_operations.add(operation)
        try:
            yield
        finally:
            with self._state_lock:
                self._lifecycle_operations.discard(operation)

    @asynccontextmanager
    async def _session_lifecycle_lock(
        self,
        key: SessionKey,
    ) -> AsyncIterator[None]:
        """Serialize managers/processes sharing one DB; never hold during a run."""
        namespace, path = self.store.lifecycle_lock_identity()
        async with session_lifecycle_lock(namespace, path, key):
            yield

    async def _produce(
        self,
        *,
        run_id: str,
        runner: Any,
        key: SessionKey,
        message: str,
        run_config: RunConfig,
        publication_owner: str | None = None,
    ) -> None:
        terminal_event: RunEventRecord | None = None
        terminal_status: RunStatus | None = None
        terminal_error_code: str | None = None
        functional_status: FunctionalStatus | None = None
        functional_error_code: str | None = None
        publication_run = None
        try:
            from ..host_publication import bind_run, reset_run
            publication_run = bind_run(run_id, key.session_id, publication_owner)
            await self.store.mark_running(
                run_id,
                owner_instance_id=self.instance_id,
            )
            self._notify(run_id)
            run = runner.run(
                user_id=key.user_id,
                session_id=key.session_id,
                message=message,
                run_config=run_config,
            )
            async with aclosing(run) as events:
                async for event in events:
                    after_error = terminal_error_code is not None
                    if after_error and _functional_outcome_from_callback_event(event, terminal_seen=True) is None:
                        break
                    event_terminal_status: RunStatus | None = None
                    if event.error_code:
                        event_terminal_status = (RunStatus.INTERRUPTED if event.error_code in SUPPLY_INTERRUPTION_CODES | EXECUTION_INTERRUPTION_CODES else RunStatus.FAILED)
                    elif event.is_final_response():
                        event_terminal_status = RunStatus.COMPLETED
                    payload = event.model_dump_json().encode("utf-8")
                    durable_event = await self._append_journal_event(
                        run_id, phase="event_append", event_id=event.id,
                        invocation_id=event.invocation_id, event_json=payload,
                    )
                    self._notify(run_id)
                    outcome = _functional_outcome_from_callback_event(
                        event, terminal_seen=terminal_event is not None
                    )
                    if outcome is not None:
                        functional_status, functional_error_code = outcome
                    if event_terminal_status is not None:
                        terminal_event = durable_event
                        terminal_status = event_terminal_status
                        terminal_error_code = event.error_code
                    if after_error:
                        break

            if terminal_event is not None and terminal_status is not None:
                await self._settle_terminal(run_id, _TerminalIntent(
                    terminal_status, terminal_error_code, terminal_event.seq,
                    terminal_event.event_id, functional_status, functional_error_code,
                ), key=key)
            else:
                await self._persist_host_failure(
                    run_id,
                    error_code="RUN_ENDED_WITHOUT_FINAL",
                    error_message="Agent execution ended without a final response",
                )
        except asyncio.CancelledError:
            with self._state_lock:
                status = self._cancel_status.get(
                    run_id,
                    RunStatus.INTERRUPTED if self._shutdown else RunStatus.CANCELLED,
                )
            error_code = (
                ("RUNTIME_LEASE_LOST" if self._lease_lost else "RUNTIME_INTERRUPTED")
                if status is RunStatus.INTERRUPTED
                else "RUN_CANCELLED"
            )
            try:
                if status is RunStatus.CANCELLED:
                    # alpha.104 (doc 256 H2): a human Stop only stops the engine run (stop mark, resumable);
                    # a runtime interruption (shutdown) neither marks nor rotates and keeps its cache resumable.
                    outcome = self._reconcile_cancelled_run(
                        runner=runner,
                        key=key,
                        run_id=run_id,
                        error_code=error_code,
                    )
                    if isinstance(outcome, dict) and outcome.get("rotate_provider_session"):
                        # before finish_run releases the session: a new turn must never read the old provider session
                        try:
                            await self._rotate_after_stop(runner, key=key, run_id=run_id)
                        except asyncio.CancelledError:
                            # shutdown() cancelled the task again while it rotated (<= 5 s): the human's CANCELLED
                            # bookkeeping below still lands instead of leaving the record to stale-owner recovery
                            logger.warning(
                                "provider session rotation after stop of run %s was interrupted by shutdown",
                                run_id,
                            )
                await self._settle_terminal(run_id, _TerminalIntent(status, error_code), key=key)
            except Exception as exc:
                logger.error(
                    "Failed to finalize cancelled run %s: %s",
                    run_id,
                    public_exception_summary(exc),
                )
            raise
        except Exception as exc:
            logger.error(
                "Background Session run failed: %s",
                public_exception_summary(exc),
            )
            try:
                await self._persist_host_failure(
                    run_id,
                    error_code="RUN_FAILED",
                    error_message=(
                        "Agent execution failed: "
                        f"{public_exception_summary(exc)}"
                    ),
                )
            except Exception as journal_exc:
                logger.error(
                    "Run journal failed closed for %s: %s",
                    run_id,
                    public_exception_summary(journal_exc),
                )
                await self._settle_terminal(run_id, _TerminalIntent(
                    RunStatus.FAILED, "RUN_JOURNAL_FAILED",
                ), key=key)
                self._notify(run_id)
        finally:
            try:
                if publication_run is not None:
                    reset_run(publication_run)
            finally:
                try:
                    # Stay registered while an accepted cleanup worker is drained.
                    # Only this confirmed producer may exclude itself from the
                    # otherwise unchanged task/intent protection set.
                    await self._prune_own_deletion_receipts(completed_producer=run_id)
                finally:
                    with self._state_lock:
                        self._tasks.pop(run_id, None)
                        self._cancel_status.pop(run_id, None)
                    self._notify(run_id)

    async def _persist_host_failure(
        self,
        run_id: str,
        *,
        error_code: str,
        error_message: str,
    ) -> None:
        record = await self.store.get_run(run_id)
        if record is None or record.status.terminal:
            return
        failure = Event(
            author="system",
            invocation_id=record.invocation_id or "",
            error_code=error_code,
            error_message=error_message,
        )
        try:
            await self._append_journal_event(
                run_id,
                phase="host_failure_event",
                event_id=failure.id,
                invocation_id=failure.invocation_id,
                event_json=failure.model_dump_json().encode("utf-8"),
                terminal_status=RunStatus.FAILED,
                error_code=error_code,
            )
        except Exception:
            await self._settle_terminal(run_id, _TerminalIntent(
                RunStatus.FAILED, "RUN_JOURNAL_FAILED",
                failure_event_id=failure.id, failure_event_error_code=error_code,
            ), key=record.key)
        self._notify(run_id)

    def _record_journal_failure(self, phase: str) -> None:
        with self._state_lock:
            self._journal_write_failures_total += 1
            self._journal_write_failures_by_phase[phase] = (
                self._journal_write_failures_by_phase.get(phase, 0) + 1
            )

    async def _append_journal_event(self, run_id: str, *, phase: str, **kwargs) -> RunEventRecord:
        started = time.perf_counter()
        try:
            result = await self.store.append_event(
                run_id, owner_instance_id=self.instance_id, **kwargs,
            )
        except BaseException:
            self._record_journal_failure(phase)
            raise
        elapsed = time.perf_counter() - started
        with self._state_lock:
            self._events_committed_total += 1
            self._journal_write_seconds_total += elapsed
            self._journal_write_seconds_max = max(self._journal_write_seconds_max, elapsed)
        return result

    @staticmethod
    def _matches_terminal(record: RunRecord, intent: _TerminalIntent) -> bool:
        if intent.failure_event_id is not None and (
            record.status is RunStatus.FAILED
            and record.error_code == intent.failure_event_error_code
            and record.canonical_event_id == intent.failure_event_id
            and record.terminal_seq is not None
            and record.functional_status is None and record.functional_error_code is None
        ):
            return True
        if record.status != intent.status or record.error_code != intent.error_code:
            return False
        if intent.terminal_seq is None:
            return (
                record.terminal_seq is None and record.canonical_event_id is None
                and record.functional_status is None and record.functional_error_code is None
            )
        return (
            record.terminal_seq == intent.terminal_seq
            and record.canonical_event_id == intent.canonical_event_id
            and record.functional_status == intent.functional_status
            and record.functional_error_code == intent.functional_error_code
        )

    async def _apply_terminal(self, run_id: str, intent: _TerminalIntent) -> bool:
        # A response may have been lost after COMMIT. Confirm exact metadata;
        # never overwrite another result or reappend a final Event.
        record = await self.store.get_run(run_id)
        if record is None:
            receipt = await self.store.get_deletion_receipt(run_id)
            if receipt is None:
                raise RunNotFoundError(run_id)
            if receipt.owner_instance_id != self.instance_id:
                raise RunIntegrityError("Deleted Run belongs to another reconciliation owner")
            if receipt.deletion_kind not in {"SESSION_DELETE", "TERMINAL_PRUNE"}:
                raise RunIntegrityError("Unsupported journal deletion cause")
            with self._state_lock:
                key = self._terminal_keys.get(run_id)
            if key is None or receipt.session_key_hash != session_key_hash(key):
                raise RunIntegrityError("Deleted Run Session does not match retained intent")
            normal_signature = terminal_signature(
                    run_id=run_id, owner_instance_id=self.instance_id, key=key,
                    status=intent.status, error_code=intent.error_code,
                    terminal_seq=intent.terminal_seq, canonical_event_id=intent.canonical_event_id,
                    functional_status=intent.functional_status,
                    functional_error_code=intent.functional_error_code,
                deletion_kind=receipt.deletion_kind,
                )
            signatures = {normal_signature} if receipt.terminal_seq == intent.terminal_seq else set()
            if intent.failure_event_id is not None and receipt.terminal_seq is not None:
                signatures.add(terminal_signature(
                    run_id=run_id, owner_instance_id=self.instance_id, key=key,
                    status=RunStatus.FAILED, error_code=intent.failure_event_error_code,
                    terminal_seq=receipt.terminal_seq, canonical_event_id=intent.failure_event_id,
                    functional_status=None, functional_error_code=None,
                    deletion_kind=receipt.deletion_kind,
                ))
            if receipt.terminal_signature not in signatures:
                raise RunIntegrityError("Deleted Run terminal metadata conflicts with retained intent")
            # The original journal is legally gone, not newly COMPLETED or
            # proof that its Session was deleted. Only the
            # exact prior owner's bookkeeping is retired; no Event is replayed.
            return True
        if record.owner_instance_id != self.instance_id:
            raise RunOwnershipError("Terminal metadata belongs to another owner")
        if record.status.terminal:
            if not self._matches_terminal(record, intent):
                raise RunIntegrityError("Terminal metadata conflicts with retained intent")
            return False
        phase = "finalize" if intent.terminal_seq is not None else "finish"
        try:
            if intent.terminal_seq is not None:
                result = await self.store.finalize_from_event(
                    run_id, owner_instance_id=self.instance_id,
                    terminal_seq=intent.terminal_seq,
                    canonical_event_id=intent.canonical_event_id,
                    status=intent.status, error_code=intent.error_code,
                    functional_status=intent.functional_status,
                    functional_error_code=intent.functional_error_code,
                )
            else:
                result = await self.store.finish_run(
                    run_id, owner_instance_id=self.instance_id,
                    status=intent.status, error_code=intent.error_code,
                )
        except BaseException:
            self._record_journal_failure(phase)
            raise
        if not self._matches_terminal(result, intent):
            raise RunIntegrityError("Terminal write did not preserve retained intent")
        return False

    async def _attempt_terminal(self, run_id: str, deadline: float | None = None) -> bool:
        # Bounded attempts/backoff, not a wall-clock cancellation of SQLite:
        # every started worker is drained before relinquishing ownership.
        for attempt in range(self._terminal_retry_attempts):
            if deadline is not None and asyncio.get_running_loop().time() >= deadline:
                break
            with self._state_lock:
                intent = self._terminal_intents[run_id]
                previous_attempts = self._terminal_attempt_counts.get(run_id, 0)
                self._terminal_attempt_counts[run_id] = previous_attempts + 1
                if previous_attempts:
                    self._terminal_retries_total += 1
            try:
                deleted = await self._apply_terminal(run_id, intent)
            except Exception as exc:
                if isinstance(exc, RunOwnershipError):
                    # A lost lease cannot newly certify COMPLETED. Retain only
                    # interruption bookkeeping; finish_run is allowed after loss.
                    self._lose_lease()
                    if intent.terminal_seq is not None:
                        with self._state_lock:
                            self._terminal_intents[run_id] = _TerminalIntent(
                                RunStatus.INTERRUPTED, "RUNTIME_LEASE_LOST",
                            )
                logger.error("Terminal reconciliation failed for %s: %s", run_id, public_exception_summary(exc))
                if isinstance(exc, (RunNotFoundError, RunIntegrityError)):
                    break
                if attempt + 1 < self._terminal_retry_attempts:
                    delay = self._terminal_retry_delay * 2 ** attempt
                    if deadline is not None:
                        delay = min(delay, max(0, deadline - asyncio.get_running_loop().time()))
                    await asyncio.sleep(delay)
            else:
                with self._state_lock:
                    self._terminal_intents.pop(run_id, None)
                    self._terminal_keys.pop(run_id, None)
                    self._terminal_attempt_counts.pop(run_id, None)
                    if deleted:
                        self._terminal_deleted_total += 1
                self._notify(run_id)
                return True
        return False

    async def _settle_terminal(
        self, run_id: str, intent: _TerminalIntent | None = None, *,
        propagate_cancel: bool = False, deadline: float | None = None, key: SessionKey | None = None,
    ) -> bool:
        """Retain one intent per accepted run; never retain reply/tool content."""
        if intent is not None and key is None:
            record = await self.store.get_run(run_id)
            if record is None:
                raise RunNotFoundError(run_id)
            key = record.key
        with self._state_lock:
            if intent is not None:
                existing = self._terminal_intents.get(run_id)
                if existing is not None and existing != intent:
                    raise RunIntegrityError("Conflicting terminal reconciliation intent")
                self._terminal_intents[run_id] = intent
                if key is not None:
                    known = self._terminal_keys.get(run_id)
                    if known is not None and known != key:
                        raise RunIntegrityError("Terminal reconciliation Session changed")
                    self._terminal_keys[run_id] = key
            if run_id not in self._terminal_intents:
                return True
            future = self._terminal_futures.get(run_id)
            owner = future is None
            if owner:
                future = concurrent.futures.Future()
                self._terminal_futures[run_id] = future
        if not owner:
            result, cancelled = await _drain_lifecycle(asyncio.wrap_future(future))
            if cancelled and propagate_cancel:
                raise asyncio.CancelledError
            return result
        success = False
        try:
            success, cancelled = await _drain_lifecycle(self._attempt_terminal(run_id, deadline))
            if cancelled and propagate_cancel:
                raise asyncio.CancelledError
            return success
        except Exception as exc:
            logger.error("Terminal worker failed for %s: %s", run_id, public_exception_summary(exc))
            return False
        finally:
            with self._state_lock:
                self._terminal_futures.pop(run_id, None)
                future.set_result(success)
            self._notify(run_id)

    async def get_run(self, run_id: str, *, key: SessionKey) -> RunRecord | None:
        await self.start()
        return await self.store.get_run(run_id, key=key)

    async def get_active_run(self, key: SessionKey) -> RunRecord | None:
        await self.start()
        return await self.store.get_active_run(key)

    async def list_runs(self, key: SessionKey, *, limit: int = 50) -> list[RunRecord]:
        await self.start()
        return await self.store.list_runs(key, limit=limit)

    async def list_active_runs(self) -> list[RunRecord]:
        await self.start()
        return await self.store.list_active_runs()

    async def get_stats(self) -> dict[str, Any]:
        """Return privacy-safe process and durable journal diagnostics."""
        await self.start()
        durable = await self.store.get_stats(
            active_after=time.time() - self.stale_seconds,
        )
        with self._state_lock:
            committed = self._events_committed_total
            write_total = self._journal_write_seconds_total
            process = {
                "writer_mode": "cross_loop_serialized_connection",
                "write_queue_depth": 0,
                "local_active_tasks": sum(run_id not in self._terminal_intents for run_id in self._tasks),
                "pending_terminal_reconciliations": len(self._terminal_intents),
                "terminal_reconciliation_workers": len(self._terminal_futures),
                "terminal_retries_total": self._terminal_retries_total,
                "terminal_reconciliations_legally_deleted": self._terminal_deleted_total,
                "journal_write_failures_by_phase": dict(self._journal_write_failures_by_phase),
                "active_subscribers": sum(
                    len(subscribers)
                    for subscribers in self._subscribers.values()
                ),
                "runs_started_total": self._runs_started_total,
                "events_committed_total": committed,
                "events_delivered_total": self._events_delivered_total,
                "journal_write_failures_total": self._journal_write_failures_total,
                "journal_write_seconds_avg": (
                    write_total / committed if committed else 0.0
                ),
                "journal_write_seconds_max": self._journal_write_seconds_max,
                "retention_days": self.retention_days,
                "lease_state": 'lost' if self._lease_lost else 'active',
            }
        return {**durable, **process}

    async def _prune_terminal_runs(self, now: float) -> None:
        if not self.retention_days:
            self._last_prune_at = now
            return
        while True:
            deleted = await self.store.prune_terminal_runs(
                older_than=now - self.retention_days * 86400,
                limit=500,
            )
            if deleted < 500:
                break
            await asyncio.sleep(0)
        self._last_prune_at = now

    async def _prune_runtime_instances(self, now: float) -> None:
        while True:
            deleted = await self.store.prune_runtime_instances(
                older_than=now - self.stale_seconds,
                limit=500,
            )
            if deleted < 500:
                break
            await asyncio.sleep(0)

    def has_local_run_for_agent(self, agent_name: str) -> bool:
        with self._state_lock:
            return any(
                owned.runner_name == agent_name for owned in self._tasks.values()
            )

    async def delete_session(
        self,
        key: SessionKey,
        *,
        delete_persisted_session: Callable[[], Awaitable[None]] | None = None,
    ) -> int:
        """Delete an inactive Session and its journal without a start race."""
        result = await self.delete_session_data(
            key,
            delete_persisted_session=delete_persisted_session,
        )
        return result.runs_deleted

    async def delete_session_data(
        self,
        key: SessionKey,
        *,
        delete_persisted_session: Callable[[], Awaitable[None]] | None = None,
    ) -> RunJournalDeleteResult:
        """Delete Session-owned stores under the run-registration lock."""
        async def delete() -> RunJournalDeleteResult:
            async with self.store.deletion_capacity_reservation(key, self.instance_id):
                if delete_persisted_session is not None:
                    await delete_persisted_session()
                return await self.store.delete_session_data(key)

        return await self.run_session_action(key, action=delete)

    async def _prune_own_deletion_receipts(self, *, completed_producer: str | None = None) -> None:
        try:
            candidates = await self.store.get_own_deletion_receipt_candidates(self.instance_id)
            eligible = self._eligible_receipt_cleanup(candidates, completed_producer=completed_producer)
            await self.store.prune_deletion_receipt_candidates(self.instance_id, eligible)
        except Exception as exc:
            # Receipt cleanup must never turn a committed user deletion into a
            # spurious retry of that callback. Capacity remains fail-closed.
            logger.warning("Run deletion receipt cleanup deferred: %s", public_exception_summary(exc))

    def _eligible_receipt_cleanup(self, candidates, *, completed_producer: str | None = None):
        """Qualify only observed receipts, never future IDs absent from a snapshot."""
        with self._state_lock:
            protected = frozenset(self._tasks) | frozenset(self._terminal_intents)
            owned = self._tasks.get(completed_producer)
            if (owned is not None and owned.task is asyncio.current_task()
                    and completed_producer not in self._terminal_intents):
                protected -= {completed_producer}
            return tuple(row for row in candidates if row.run_id not in protected)

    async def _reconcile_session_terminal(self, key: SessionKey) -> None:
        with self._state_lock:
            pending = tuple(run_id for run_id in self._terminal_intents if self._terminal_keys.get(run_id) == key)
        for run_id in pending:
            if not await self._settle_terminal(run_id):
                raise TerminalReconciliationPendingError("Session terminal metadata is still pending; no lifecycle callback was called")

    async def _reconcile_deletion_reservations(
        self, key: SessionKey | None = None, *, deadline: float | None = None,
    ) -> None:
        """Retry ended metadata operations only, with no callback/Runner replay."""
        last_error = None
        for attempt in range(self._terminal_retry_attempts):
            try:
                pending = await self.store.reconcile_deletion_reservations(self.instance_id, key=key)
            except Exception as exc:
                last_error = exc
            else:
                if not pending:
                    return
            if deadline is not None and asyncio.get_running_loop().time() >= deadline:
                break
            if attempt + 1 < self._terminal_retry_attempts:
                await asyncio.sleep(self._terminal_retry_delay)
        raise RunDeletionReconciliationPendingError(
            "Deletion reservation metadata is still pending; no lifecycle callback was called",
        ) from last_error

    async def run_session_action(
        self,
        key: SessionKey,
        *,
        action: Callable[[], Awaitable[_SessionActionResult]],
    ) -> _SessionActionResult:
        """Run an idle-Session mutation under the registration fence.

        The callback must not reacquire this non-reentrant fence. Its started
        work is drained before cancellation or shutdown can release the fence.
        """
        await self.start()

        async def mutate() -> _SessionActionResult:
            active = await self.store.get_active_run(key)
            if active is not None:
                raise ActiveRunError(active)
            await self._reconcile_session_terminal(key)
            await self._reconcile_deletion_reservations(key)
            await self._prune_own_deletion_receipts()
            result = await action()
            await self._prune_own_deletion_receipts()
            return result

        async with self._lifecycle_operation(), self._session_lifecycle_lock(key):
            result, cancelled = await _drain_lifecycle(mutate())
            if cancelled:
                raise asyncio.CancelledError
            return result

    async def subscribe(
        self,
        run_id: str,
        *,
        key: SessionKey,
        after_seq: int = 0,
        terminal_last_seq: int | None = None,
    ) -> AsyncGenerator[RunEventRecord, None]:
        """Replay committed events, or read through a previously observed terminal boundary."""
        await self.start()
        initial = await self.store.get_run(run_id, key=key)
        if initial is None:
            raise RunNotFoundError(run_id)
        if terminal_last_seq is not None and (not initial.status.terminal or initial.last_seq != terminal_last_seq):
            raise RunIntegrityError("Observed terminal Run boundary changed before subscription")
        if (
            not initial.status.terminal
            and initial.owner_instance_id != self.instance_id
        ):
            raise RunOwnershipError(
                f"Run {run_id} belongs to another runtime"
            )
        loop = asyncio.get_running_loop()
        subscriber = _Subscriber(loop=loop, event=asyncio.Event())
        with self._state_lock:
            self._subscribers.setdefault(run_id, set()).add(subscriber)
        cursor = after_seq
        try:
            while True:
                subscriber.event.clear()
                records = await self.store.list_events(
                    run_id,
                    key=key,
                    after_seq=cursor,
                )
                for record in records:
                    if record.seq <= cursor:
                        continue
                    cursor = record.seq
                    with self._state_lock:
                        self._events_delivered_total += 1
                    yield record

                if terminal_last_seq is not None and cursor >= terminal_last_seq:
                    return
                run = await self.store.get_run(run_id, key=key)
                if run is None:
                    if terminal_last_seq is None and cursor > after_seq:
                        # A completed Session may be explicitly deleted after
                        # its committed suffix was delivered to this subscriber.
                        return
                    raise RunNotFoundError(run_id)
                if run.status.terminal and cursor >= run.last_seq:
                    return
                if records:
                    continue
                if terminal_last_seq is not None:
                    raise RunIntegrityError("Terminal Run journal ended before its committed boundary")
                await subscriber.event.wait()
        finally:
            with self._state_lock:
                subscribers = self._subscribers.get(run_id)
                if subscribers is not None:
                    subscribers.discard(subscriber)
                    if not subscribers:
                        self._subscribers.pop(run_id, None)

    def _notify(self, run_id: str) -> None:
        stale: list[_Subscriber] = []
        with self._state_lock:
            subscribers = tuple(self._subscribers.get(run_id, ()))
        for subscriber in subscribers:
            if subscriber.loop.is_closed():
                stale.append(subscriber)
                continue
            try:
                subscriber.loop.call_soon_threadsafe(subscriber.event.set)
            except RuntimeError:
                # The loop may close between is_closed() and scheduling. A
                # detached delivery target must never fail the owned Run.
                stale.append(subscriber)
        if stale:
            with self._state_lock:
                current = self._subscribers.get(run_id)
                if current is not None:
                    current.difference_update(stale)

    def _reconcile_cancelled_run(
        self,
        *,
        runner: Any,
        key: SessionKey,
        run_id: str,
        error_code: str,
    ) -> dict | None:
        """D1 (04 series doc 38 §3.1): after the host has recorded a human cancel,
        hand that terminal fact to the agent's cancel policy (engine_hooks attaches
        one that, since alpha.104, marks the engine run of the session stopped and
        resumable). The manager delivers only session and run identity; policy,
        identity checks and idempotency live in the callback. Never raises: a
        reconciliation problem is logged and must not undo the host's own cancel
        bookkeeping. Returns the callback's outcome (alpha.104: run_manager reads
        its rotate_provider_session flag), None without a policy or on an error."""
        callback = getattr(getattr(runner, "agent", None), "cancel_callback", None)
        if callback is None:
            return None
        try:
            outcome = callback(**self._cancel_callback_arguments(
                callback, key=key, run_id=run_id, error_code=error_code,
            ))
        except Exception as exc:
            logger.error(
                "Engine cancel reconciliation raised for run %s: %s",
                run_id,
                public_exception_summary(exc),
            )
            return None
        logger.info("Engine cancel reconciliation for run %s: %s", run_id, outcome)
        return outcome

    @staticmethod
    def _cancel_callback_arguments(callback, *, key: SessionKey, run_id: str, error_code: str) -> dict:
        """Forward Host ownership to aware callbacks, retaining legacy signatures."""
        values = {"session_id": key.session_id, "run_id": run_id, "error_code": error_code}
        try:
            parameters = inspect.signature(callback).parameters
        except (TypeError, ValueError):
            return values
        accepts_kwargs = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values())
        for name, value in (("user_id", key.user_id), ("app_name", key.app_name)):
            parameter = parameters.get(name)
            if accepts_kwargs or parameter is not None and parameter.kind is not inspect.Parameter.POSITIONAL_ONLY:
                values[name] = value
        return values

    async def _rotate_after_stop(self, runner: Any, *, key: SessionKey, run_id: str) -> None:
        """alpha.104 (04 series doc 256 H2): after a human Stop the next turn must not resume the killed CLI transcript
        ("No response requested."). _rotate_provider_session is a module-level function of soulbot.runners.runner
        (runner.py:204), not a Runner method. Metadata and rotation share a 5 s
        admission deadline. Cancellation still drains backend/connection cleanup;
        uninterruptible custom cleanup can exceed it. CANCELLED bookkeeping stays owned."""
        from ..runners import runner as runner_mod  # noqa: PLC0415 - avoid an import cycle at module load

        agent = getattr(runner, "agent", None)
        if agent is None:
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _STOP_ROTATION_SECONDS

        async def rotate_before_deadline():
            lifecycle_id = ""
            service = getattr(runner, "session_service", None)
            reader = getattr(service, "get_session_metadata", None)
            if callable(reader):
                bounded_reader = getattr(service, "_get_session_metadata_for_stop", None)
                if callable(bounded_reader):
                    session = await bounded_reader(
                        key.app_name, key.user_id, key.session_id, deadline=deadline,
                    )
                else:
                    # Custom backends keep their existing public contract.
                    session = await reader(key.app_name, key.user_id, key.session_id)
                # A backend can suppress cancellation and return late. It cannot
                # turn that late metadata into a new provider-session mutation.
                if loop.time() >= deadline:
                    raise TimeoutError("Stop metadata deadline expired")
                if session is None:
                    return
                lifecycle_id = session.lifecycle_id
            if loop.time() >= deadline:
                raise TimeoutError("Stop rotation deadline expired")
            scope = {"lifecycle_id": lifecycle_id} if lifecycle_id else {}
            await runner_mod._rotate_provider_session(
                agent, user_id=key.user_id, session_id=key.session_id, app_name=key.app_name,
                **scope,
            )

        try:
            operation = asyncio.create_task(rotate_before_deadline())
            try:
                await asyncio.wait_for(
                    asyncio.shield(operation), max(0.0, deadline - loop.time()),
                )
            except (TimeoutError, asyncio.CancelledError):
                operation.cancel()
                try:
                    await _drain_lifecycle(operation)
                except asyncio.CancelledError:
                    pass  # The operation has finished its cancellation cleanup.
                except Exception as exc:
                    logger.warning("Stop rotation cleanup failed: %s", public_exception_summary(exc))
                raise
        except Exception as exc:  # noqa: BLE001 - never undoes the CANCELLED bookkeeping
            logger.warning(
                "provider session rotation after stop of run %s failed: %s",
                run_id,
                public_exception_summary(exc),
            )

    def _request_stop_then_cancel(
        self, owned: _OwnedTask, *, key: SessionKey, run_id: str,
    ) -> concurrent.futures.Future[bool]:
        """Mark then cancel on the owner loop; return a revocable queued handoff.

        The caller retains the Session registration fence until acknowledgment.
        A queued callback must claim this ticket before it can touch the Engine;
        cancellation of an unclaimed ticket makes a late callback a no-op.
        """
        handoff: concurrent.futures.Future[bool] = concurrent.futures.Future()

        def mark_then_cancel() -> None:
            if not handoff.set_running_or_notify_cancel():
                return
            try:
                with self._state_lock:
                    current = (self._tasks.get(run_id) is owned and not owned.task.done()
                               and self._cancel_status.get(run_id) is RunStatus.CANCELLED)
                if not current:
                    handoff.set_result(False)
                    return
                if owned.stop_request is not None:
                    try:
                        outcome = owned.stop_request(**self._cancel_callback_arguments(
                            owned.stop_request, key=key, run_id=run_id, error_code="RUN_CANCELLED",
                        ))
                    except Exception as exc:  # noqa: BLE001 - the mark must never block the cancel
                        logger.error(
                            "Engine stop request raised for run %s: %s",
                            run_id,
                            public_exception_summary(exc),
                        )
                    else:
                        logger.info("Engine stop request for run %s: %s", run_id, outcome)
                owned.task.cancel()
                handoff.set_result(True)
            except BaseException as exc:
                if isinstance(exc, asyncio.CancelledError):
                    # A synchronous policy may abort its own callback. Do not
                    # present that as cancellation of the acknowledgement
                    # waiter, or repeatedly drain the same exception forever.
                    handoff.set_result(False)
                else:
                    handoff.set_exception(exc)

        if owned.loop is asyncio.get_running_loop():
            mark_then_cancel()
        elif owned.loop.is_closed():
            handoff.set_result(False)
        else:
            try:
                owned.loop.call_soon_threadsafe(mark_then_cancel)
            except RuntimeError:
                # The loop can close after is_closed(). Revoke any still-queued
                # callback rather than leave a sticky accepted Stop flag.
                handoff.cancel()
        return handoff

    async def _await_stop_handoff(
        self, handoff: concurrent.futures.Future[bool], owned: _OwnedTask, *,
        run_id: str, deadline: float,
    ) -> bool:
        """Bound queued waiting; drain a synchronous callback already in progress.

        Arbitrary synchronous user callbacks cannot be physically interrupted.
        Once claimed, they must finish before this caller releases the fence.
        """
        def discard_unaccepted_stop() -> None:
            with self._state_lock:
                if (self._tasks.get(run_id) is owned
                        and self._cancel_status.get(run_id) is RunStatus.CANCELLED):
                    self._cancel_status.pop(run_id, None)

        if handoff.cancelled():
            discard_unaccepted_stop()
            return False
        wrapped = asyncio.wrap_future(handoff)
        try:
            result = await asyncio.wait_for(
                asyncio.shield(wrapped),
                max(0.0, deadline - asyncio.get_running_loop().time()),
            )
        except (TimeoutError, asyncio.CancelledError) as exc:
            if handoff.cancel():
                discard_unaccepted_stop()
                if isinstance(exc, asyncio.CancelledError):
                    raise
                return False
            try:
                result, _ = await _drain_lifecycle(wrapped)
            except BaseException:
                discard_unaccepted_stop()
                raise
            if not result:
                discard_unaccepted_stop()
            if isinstance(exc, asyncio.CancelledError):
                raise
        except BaseException:
            discard_unaccepted_stop()
            raise
        if not result:
            discard_unaccepted_stop()
        return result

    async def cancel_run(self, run_id: str, *, key: SessionKey) -> RunRecord:
        await self.start()
        async with self._lifecycle_operation():
            deadline = asyncio.get_running_loop().time() + _STOP_HANDOFF_SECONDS
            async with self._session_lifecycle_lock(key):
                record = await self.store.get_run(run_id, key=key)
                if record is None:
                    raise RunNotFoundError(run_id)
                with self._state_lock:
                    pending = run_id in self._terminal_intents
                if pending:
                    if record.owner_instance_id != self.instance_id:
                        raise RunOwnershipError(f"Run {run_id} belongs to another runtime")
                    await self._settle_terminal(run_id, propagate_cancel=True)
                    return await self.store.get_run(run_id, key=key)
                if record.status.terminal:
                    return record
                if record.owner_instance_id != self.instance_id:
                    raise RunOwnershipError(f"Run {run_id} belongs to another runtime")

                with self._state_lock:
                    owned = self._tasks.get(run_id)
                    # A committed registration still handing off under this fence
                    # is not an orphan. A repeated Stop never marks/cancels twice.
                    first = owned is not None and run_id not in self._cancel_status
                    if owned is not None:
                        self._cancel_status[run_id] = RunStatus.CANCELLED
                if owned is None:
                    # The first read can predate a producer's natural terminal
                    # commit and exit. Task absence is newer evidence: reread only
                    # after observing it, while registration still holds this fence.
                    # Do not put a speculative orphan intent ahead of a real final.
                    current = await self.store.get_run(run_id, key=key)
                    if current is None:
                        raise RunNotFoundError(run_id)
                    if current.key != key:
                        raise RunIntegrityError("Run Session does not match cancellation target")
                    if current.owner_instance_id != self.instance_id:
                        raise RunOwnershipError(f"Run {run_id} belongs to another runtime")
                    with self._state_lock:
                        pending = run_id in self._terminal_intents
                    if pending:
                        # A known intent keeps its exact matching rules; terminal
                        # status alone cannot certify an unrelated reconciliation.
                        await self._settle_terminal(run_id, propagate_cancel=True)
                    elif current.status.terminal:
                        return current
                    else:
                        await self._settle_terminal(run_id, _TerminalIntent(
                            RunStatus.INTERRUPTED, "RUN_TASK_MISSING",
                        ), propagate_cancel=True, key=key)
                    return await self.store.get_run(run_id, key=key)
                if first:
                    handoff = self._request_stop_then_cancel(owned, key=key, run_id=run_id)
                    accepted = await self._await_stop_handoff(
                        handoff, owned, run_id=run_id, deadline=deadline,
                    )
                    if not accepted:
                        current = await self.store.get_run(run_id, key=key)
                        if current is None:
                            raise RunNotFoundError(run_id)
                        return current

            while asyncio.get_running_loop().time() < deadline:
                current = await self.store.get_run(run_id, key=key)
                with self._state_lock:
                    task_finished = run_id not in self._tasks
                if current is not None and current.status.terminal and task_finished:
                    return current
                await asyncio.sleep(0.05)
            current = await self.store.get_run(run_id, key=key)
            if current is None:
                raise RunNotFoundError(run_id)
            return current

    async def shutdown(self, *, timeout: float = 10.0) -> None:
        initializer = False
        with self._state_lock:
            if self._shutdown_complete:
                return
            if asyncio.current_task() in (self._initialization_task, self._initialization_body_task):
                raise RuntimeError("Cannot shut down from initialization")
            if any(op.task is asyncio.current_task() for op in self._lifecycle_operations):
                raise RuntimeError("Cannot shut down from a lifecycle operation")
            self._shutdown = True
            self._accepting = False
            if self._shutdown_future is None:
                self._shutdown_future = concurrent.futures.Future()
                initializer = True
            future = self._shutdown_future
        if not initializer:
            _, cancelled = await _drain_lifecycle(asyncio.wrap_future(future))
            if cancelled:
                raise asyncio.CancelledError
            return
        try:
            _, cancelled = await _drain_lifecycle(self._shutdown_impl(timeout=timeout))
        except BaseException as exc:
            future.set_exception(exc)
            with self._state_lock:
                self._shutdown_future = None
            raise
        else:
            with self._state_lock:
                self._shutdown_complete = True
            future.set_result(None)
            if cancelled:
                raise asyncio.CancelledError

    async def _shutdown_impl(self, *, timeout: float) -> None:
        deadline = asyncio.get_running_loop().time() + timeout
        with self._state_lock:
            initialization = self._start_future
        if initialization is not None and not initialization.done():
            try:
                await asyncio.wait_for(
                    asyncio.shield(asyncio.wrap_future(initialization)),
                    max(0.0, deadline - asyncio.get_running_loop().time()),
                )
            except TimeoutError:
                raise TimeoutError("Run manager initialization did not finish before shutdown") from None
            except BaseException:
                # A failed initialization must still release its store and any
                # lease it registered. Do not swallow unrelated cancellation.
                if not initialization.done():
                    raise
        with self._state_lock:
            owned_tasks = tuple((run_id, task) for run_id, task in self._tasks.items()
                                if run_id not in self._terminal_intents)
            operations = tuple(self._lifecycle_operations)
            for run_id, _ in owned_tasks:
                self._cancel_status[run_id] = RunStatus.INTERRUPTED

        for owned in [*(value for _, value in owned_tasks), *operations]:
            try:
                if owned.loop.is_closed():
                    continue
                if owned.loop is asyncio.get_running_loop():
                    owned.task.cancel()
                else:
                    owned.loop.call_soon_threadsafe(owned.task.cancel)
            except RuntimeError:
                # The foreign loop may close after is_closed(). Still attempt
                # every other owner; the unchanged drain checks below decide
                # whether storage and the runtime lease can actually close.
                logger.warning("Owner loop closed during shutdown cancellation")

        while asyncio.get_running_loop().time() < deadline:
            with self._state_lock:
                if not self._tasks and not self._lifecycle_operations:
                    break
            await asyncio.sleep(0.05)

        with self._state_lock:
            if self._lifecycle_operations:
                # An accepted SQL worker/deletion callback still owns its
                # fence. Keep the lease/store alive; shutdown can be retried
                # once it settles, rather than falsely acknowledging closure.
                raise TimeoutError("Session lifecycle operations did not finish before shutdown")
            remaining = tuple(self._tasks)
            if any(run_id not in self._terminal_intents for run_id in remaining):
                raise TimeoutError("Run execution did not drain before shutdown; storage and lease remain open")
        for run_id in remaining:
            try:
                with self._state_lock:
                    pending = run_id in self._terminal_intents
                if not pending:
                    await self._settle_terminal(run_id, _TerminalIntent(
                        RunStatus.INTERRUPTED, "RUNTIME_INTERRUPTED",
                    ))
            except (RunIntegrityError, RunNotFoundError, RunOwnershipError):
                pass
            self._notify(run_id)

        with self._state_lock:
            pending_runs = tuple(self._terminal_intents)
        for run_id in pending_runs:
            if asyncio.get_running_loop().time() >= deadline:
                break
            await self._settle_terminal(run_id, deadline=deadline)
        with self._state_lock:
            if self._terminal_intents or self._terminal_futures:
                raise TimeoutError("Run terminal metadata is still pending; storage and lease remain open")

        await self._reconcile_deletion_reservations(deadline=deadline)
        if self.store.deletion_reservation_intent_count(self.instance_id):
            # Direct Store API users can still own an in-flight reservation,
            # outside the manager's lifecycle-operation task set. Never stop
            # their lease or close storage underneath that started operation.
            raise RunDeletionReconciliationPendingError("An owned deletion reservation is still in flight; storage and lease remain open")
        self._heartbeat_stop.set()
        thread = self._heartbeat_thread
        if thread is not None:
            await asyncio.to_thread(thread.join, self.heartbeat_seconds + 1.0)
        if self._instance_registered:
            # A failed lease-stop must leave storage available for a later
            # shutdown. stop_instance itself is idempotent after lost replies.
            await self.store.stop_instance(self.instance_id)
            self._instance_registered = False
        await self.store.close()


__all__ = [
    "ActiveRunError",
    "RunNotFoundError",
    "RunOwnershipError",
    "SessionRunManager",
]
