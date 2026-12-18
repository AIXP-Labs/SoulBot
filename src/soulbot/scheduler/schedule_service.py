"""ScheduleService — bridge between CommandExecutor and CronScheduler.

Receives parsed schedule commands from AI output, creates CronJobs,
and publishes results back via EventBus when tasks fire.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import threading
import time
import uuid
from copy import deepcopy
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable

from ..input_origin import scheduled_input_context
from ..observability.trace_carrier import (
    attach_trace_carrier,
    detach_trace_carrier,
    normalize_trace_carrier,
)
from ..privacy import public_exception_summary
from ..runner_outcome import RunnerOutcomeCollector, RunnerOutcomeError
from .cron import JOB_DEFERRED, _claim_service_attempt, _mark_service_attempt
from .triggers import BaseTrigger, CronTrigger, IntervalTrigger, OnceTrigger

if TYPE_CHECKING:
    from .cron import CronScheduler
    from .heartbeat_store import HeartbeatStore
    from .sqlite_store import SqliteScheduleStore
    from ..bus.event_bus import EventBus

logger = logging.getLogger(__name__)
_MANUAL_DISPATCH = ContextVar("soulbot_schedule_manual_dispatch", default=None)
_SERVICE_CRON_PHASE = ContextVar('service_cron_phase', default=None)
_SERVICE_INVOCATION = ContextVar('service_schedule_invocation', default=None)
_CANCELLED_UNKNOWN = 'SCHEDULE_CANCELLED_OUTCOME_UNKNOWN'

MAX_SCHEDULE_PAYLOAD_BYTES = 1024 * 1024
_SCHEDULE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
DEFAULT_SCHEDULE_EXECUTION_TIMEOUT = 300.0
SCHEDULE_FINALIZATION_GRACE = 30.0


class HeartbeatNoFinalResponseError(RuntimeError):
    """A heartbeat completed without its required textual terminal response."""


class _TaskRaisedTimeoutError(Exception):
    """Distinguish an upstream TimeoutError from the schedule deadline."""


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class ScheduleEntry:
    """A scheduled task entry."""

    id: str
    trigger_config: dict
    aisop: list = field(default_factory=list)
    task: dict = field(default_factory=dict)
    status: str = "active"
    origin_channel: str = ""
    origin_user: str = ""
    from_agent: str = ""
    to_agent: str = ""
    created_at: str = ""
    last_run: str | None = None
    run_count: int = 0
    last_result: str | None = None
    last_error: str | None = None
    otel_headers: dict[str, str] = field(default_factory=dict, repr=False)


@dataclass
class _ScheduleInvocation:
    service: object
    entry: ScheduleEntry
    previous_count: int
    previous_last_run: str | None
    cron_attempt: object = None
    started: bool = False
    cancelled: bool = False
    active: bool = True
    last_result: str | None = None
    typed_error: str | None = None
    receiver_completed: bool = False


@dataclass
class _RestoreTicket:
    entry: ScheduleEntry | None
    definition: object
    snapshot: ScheduleEntry | None


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class ScheduleService:
    """Schedule service registered with CommandExecutor as 'schedule'.

    Methods correspond to schedule_guide.md actions:
    add, list, get, cancel, pause, resume, modify.
    """

    def __init__(
        self,
        cron: CronScheduler,
        bus: EventBus | None = None,
        runner_factory: Callable | None = None,
        store: SqliteScheduleStore | None = None,
        heartbeat_store: HeartbeatStore | None = None,
        execution_timeout: float = DEFAULT_SCHEDULE_EXECUTION_TIMEOUT,
        heartbeat_preflight: Callable[[ScheduleEntry], str | None] | None = None,
    ) -> None:
        self._cron = cron
        self._bus = bus
        self._runner_factory = runner_factory
        self._store = store
        self._heartbeat_store = heartbeat_store
        self._heartbeat_preflight = heartbeat_preflight
        self._execution_timeout = float(execution_timeout)
        if not math.isfinite(self._execution_timeout) or self._execution_timeout <= 0:
            raise ValueError("Schedule execution timeout must be a positive finite number")
        self._cron_timeout = self._execution_timeout + SCHEDULE_FINALIZATION_GRACE
        self._entries: dict[str, ScheduleEntry] = {}
        self._entry_locks: dict[str, threading.Lock] = {}
        # Status-only pause/resume keeps a definition. Replacing its trigger or
        # cancelling it invalidates only the old completion, not its real task.
        self._definitions: dict[str, object] = {}
        self._executing_definitions: dict[str, tuple[ScheduleEntry, object]] = {}
        # Body-free, process-local cancellation write fences only. The entry
        # already owns its bounded result; this is not a durable retry outbox.
        self._pending_once_settlements: dict[str, object] = {}
        self._restore_epoch = object()
        # Command execution may arrive from FastAPI and Telegram threads.
        # Protect synchronous CRUD/persistence transitions without holding the
        # lock across LLM execution awaits.
        self._state_lock = threading.RLock()
        # Task identities only: never retain another copy of a task's body.
        # This lock is never held over IO or await, unlike the CRUD state lock.
        self._metadata_lock = threading.Lock()
        self._metadata_tasks: set[asyncio.Task] = set()
        self._receiver_tasks: set[asyncio.Task] = set()
        self._metadata_failures = 0
        self._closing = False

    @property
    def agent_activity(self):
        """Expose the factory's Host activity dependency without copying it."""
        return getattr(self._runner_factory, 'agent_activity', None)

    @asynccontextmanager
    async def _async_state(self):
        """Wait cooperatively for a worker-owned RLock; never hold it across an await.

        An RLock is owned by its thread, not an asyncio Task. Every caller's
        critical body is synchronous so another loop task cannot reenter it
        while this task is suspended inside the state transition.
        """
        while not self._state_lock.acquire(blocking=False):
            await asyncio.sleep(.005)
        try:
            yield
        finally:
            self._state_lock.release()

    @staticmethod
    async def _settle_owned_operation(operation, *, operation_name: str, on_created=None):
        """Observe real completion despite repeated cancellation, then propagate it."""
        worker = asyncio.create_task(operation)
        if on_created is not None:
            on_created(worker)
        cancellation = None
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError as exc:
                cancellation = cancellation or exc
            except Exception:
                break
        try:
            result = worker.result()
        except Exception as exc:
            if cancellation is not None:
                logger.error("Schedule %s failed during cancellation: %s",
                             operation_name, public_exception_summary(exc))
                raise cancellation from exc
            raise
        if cancellation is not None:
            raise cancellation
        return result

    def _register_terminal_task(self, task: asyncio.Task) -> None:
        """Publish a mandatory metadata owner before its first await."""
        owner = asyncio.current_task()
        with self._metadata_lock:
            self._metadata_tasks.add(task)
            self._receiver_tasks.discard(owner)

        def finished(completed):
            failed = completed.cancelled() or completed.exception() is not None
            with self._metadata_lock:
                self._metadata_tasks.discard(completed)
                self._metadata_failures += int(failed)

        task.add_done_callback(finished)

    async def begin_shutdown(self) -> None:
        """Close execution admission before the Host stops its clock.

        This is a final Host shutdown, not ordinary Cron.stop/start reuse.
        Existing receivers retain their normal cancellation/settlement owner.
        """
        async with self._async_state():
            self._closing = True

    async def drain_metadata(self) -> dict[str, int]:
        """Join registered local metadata only, never arbitrary receivers.

        Official Host shutdown runs on the owning loop. A foreign unfinished
        task is rejected without attaching to it or cancelling it. SQLite IO
        may outlast bounded Cron.stop; third-party permanently blocked IO has
        no additional hard shutdown deadline here.
        """
        async def drain():
            loop = asyncio.get_running_loop()
            while True:
                with self._metadata_lock:
                    pending = [task for task in self._metadata_tasks if not task.done()]
                    receivers = sum(not task.done() for task in self._receiver_tasks)
                    failures = self._metadata_failures
                if any(task.get_loop() is not loop for task in pending):
                    raise RuntimeError('Schedule metadata must drain on its owner event loop')
                if not pending:
                    return {'metadata_pending': 0, 'metadata_failures': failures,
                            'unsettled_receiver_operations': receivers}
                await asyncio.gather(*pending, return_exceptions=True)

        return await self._settle_owned_operation(drain(), operation_name='Host metadata drain')

    def _reconcile_heartbeat_seed(self, name: str, trigger: dict | None, *, reason: str = "configuration"):
        """Persist one host-owned seed and its bounded audit without touching user jobs."""
        from .heartbeat import HEARTBEAT_OWNER, _same_heartbeat_clock, is_host_heartbeat_seed

        if trigger is not None:
            self._build_trigger(trigger)
        entry_id = f"hb_{name}"
        with self._state_lock:
            previous = self._entries.get(entry_id)
            if previous is not None and not is_host_heartbeat_seed(previous, name):
                logger.warning("Heartbeat seed ID %s belongs to a custom schedule; left unchanged", entry_id)
                return False, None
            if previous is None and trigger is None:
                return False, None
            marker = dict(previous.task.get(HEARTBEAT_OWNER) or {}) if previous else {}
            was_disabled = bool(marker.get("disabled_by_config"))
            now = datetime.now(timezone.utc).isoformat()
            if trigger is None:
                if marker.get("disabled_by_config"):
                    return False, previous
                marker.update(disabled_by_config=True, status_before_disable=previous.status)
                status, action = "completed", "disabled"
                updated = replace(previous, status=status)
            else:
                status = previous.status if previous else "active"
                if marker.get("disabled_by_config"):
                    status = marker.get("status_before_disable", "active")
                if previous is not None and previous.trigger_config == trigger \
                        and previous.status == status and "effective_since" in marker and not was_disabled:
                    if status == "paused":
                        self._install_heartbeat_job(previous)
                    return False, previous
                marker["disabled_by_config"] = False
                action = "created" if previous is None else "updated" if previous.trigger_config != trigger else "migrated"
                updated = replace(previous, trigger_config=dict(trigger), status=status) if previous else ScheduleEntry(
                    id=entry_id, trigger_config=dict(trigger), origin_channel="heartbeat",
                    from_agent=name, to_agent=name, created_at=now)
                if previous is None:
                    marker["effective_since"] = updated.created_at
                elif was_disabled or not _same_heartbeat_clock(previous.trigger_config, trigger):
                    marker["effective_since"] = now
                elif "effective_since" not in marker:
                    marker["effective_since"] = previous.created_at
            marker["schema"] = "host.heartbeat_seed.v1"
            changes = list(marker.get("changes", []))
            changes.append({"at": now, "action": action, "reason": reason,
                            "previous_status": previous.status if previous else None, "status": updated.status,
                            "previous_trigger": dict(previous.trigger_config) if previous else None,
                            "trigger": dict(updated.trigger_config)})
            marker["changes"] = changes[-100:]
            updated.task = {"id": entry_id, "message": "heartbeat wakeup", HEARTBEAT_OWNER: marker}
            self._persist(updated)
            try:
                self._install_heartbeat_job(updated)
            except Exception:
                self._rollback_persisted(previous, entry_id)
                try:
                    if previous is not None:
                        self._install_heartbeat_job(previous)
                    else:
                        self._cron.remove_job(f"sched:{entry_id}")
                except Exception as exc:
                    logger.error("Failed to restore heartbeat Cron state for %s: %s", entry_id,
                                 public_exception_summary(exc))
                raise
            if (previous is None or previous.trigger_config != updated.trigger_config
                    or previous.status == "completed" or updated.status == "completed"):
                self._definitions[entry_id] = object()
            self._entries[entry_id] = updated
        self._emit("heartbeat.seed.reconciled", {"entry_id": entry_id, "action": action, "status": updated.status})
        return previous is None, updated

    def _install_heartbeat_job(self, entry: ScheduleEntry) -> None:
        if entry.status not in ("active", "paused"):
            self._cron.remove_job(f"sched:{entry.id}")
            return
        self._cron.add_job(f"sched:{entry.id}", self._on_fired, self._build_trigger(entry.trigger_config),
                           kwargs={"entry_id": entry.id}, replace_existing=True, timeout=self._cron_timeout)
        if entry.status == "paused" and not self._cron.pause_job(f"sched:{entry.id}"):
            raise RuntimeError("Heartbeat Cron job could not preserve its paused state")

    # ------------------------------------------------------------------
    # CRUD actions (called by CommandExecutor)
    # ------------------------------------------------------------------

    def add(
        self,
        trigger: dict,
        aisop: list | None = None,
        task: dict | None = None,
        origin_channel: str = "",
        origin_user: str = "",
        from_agent: str = "",
        to_agent: str = "",
        otel_headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> dict:
        """Create a task from owned JSON values, detached from caller templates.

        Callers must not mutate inputs while this synchronous admission is
        running. After it returns, reusing those inputs cannot edit this task.
        """
        if aisop is None:
            aisop = []
        if task is None:
            task = {}
        if not isinstance(aisop, list) or not all(isinstance(item, dict) for item in aisop):
            raise ValueError("Schedule aisop must be a list of objects")
        if not isinstance(task, dict):
            raise ValueError("Schedule task must be an object")
        try:
            payload_json = json.dumps(
                {"trigger": trigger, "aisop": aisop, "task": task},
                ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError, RecursionError) as exc:
            raise ValueError("Schedule payload must be JSON serializable") from exc
        if len(payload_json) > MAX_SCHEDULE_PAYLOAD_BYTES:
            raise ValueError(f"Schedule payload exceeds {MAX_SCHEDULE_PAYLOAD_BYTES} bytes")

        # The same ordered JSON values authorize the ID, timer, in-memory
        # definition and durable row. Do not sort opaque program/task keys.
        payload = json.loads(payload_json)
        trigger, aisop, task = payload["trigger"], payload["aisop"], payload["task"]

        # Default: to_agent falls back to from_agent (self-to-self)
        if not to_agent:
            to_agent = from_agent

        # Extract ID from AISOP describe or task dict
        entry_id = task.get("id")
        if entry_id in (None, ""):
            entry_id = _extract_aisop_id(aisop)
        if entry_id in (None, ""):
            entry_id = f"s_{uuid.uuid4().hex}"
        if not isinstance(entry_id, str) or not _SCHEDULE_ID_RE.fullmatch(entry_id):
            raise ValueError("Schedule id must be 1-128 characters of [A-Za-z0-9_.-]")

        trigger_obj = self._build_trigger(trigger)
        trace_carrier = normalize_trace_carrier(otel_headers)

        entry = ScheduleEntry(
            id=entry_id,
            trigger_config=trigger,
            aisop=aisop,
            task=task,
            origin_channel=origin_channel,
            origin_user=origin_user,
            from_agent=from_agent,
            to_agent=to_agent,
            otel_headers=trace_carrier,
            created_at=datetime.now().isoformat(),
        )
        with self._state_lock:
            if entry_id in self._entries and self._entries[entry_id].status in (
                "active",
                "paused",
            ):
                raise ValueError(f"Schedule '{entry_id}' already exists")
            previous = self._entries.get(entry_id)
            self._persist(entry)
            try:
                self._cron.add_job(
                    f"sched:{entry_id}",
                    self._on_fired,
                    trigger_obj,
                    kwargs={"entry_id": entry_id},
                    replace_existing=True,
                    timeout=self._cron_timeout,
                )
            except Exception:
                self._rollback_persisted(previous, entry_id)
                raise
            self._entries[entry_id] = entry
            self._definitions[entry_id] = object()
            self._pending_once_settlements.pop(entry_id, None)
        self._emit("schedule.created", {"entry_id": entry_id})
        logger.info("Schedule created: %s (trigger_type=%s)", entry_id, type(trigger_obj).__name__)
        return {"entry_id": entry_id, "status": "active"}

    def list(self, status: str | None = None, **kwargs: Any) -> dict:
        """List scheduled tasks."""
        with self._state_lock:
            entries = list(self._entries.values())
            if status:
                entries = [e for e in entries if e.status == status]
            return {
                "entries": [self._public_entry(e) for e in entries],
                "count": len(entries),
            }

    def get(self, id: str, **kwargs: Any) -> dict:
        """Get a single scheduled task."""
        with self._state_lock:
            entry = self._entries.get(id)
            if not entry:
                raise ValueError(f"Schedule '{id}' not found")
            return self._public_entry(entry)

    def _public_entry(self, entry: ScheduleEntry) -> dict:
        result = _entry_to_public_dict(entry)
        if (entry.id in self._pending_once_settlements
                and self._pending_once_settlements[entry.id] is self._definitions.get(entry.id)):
            result['persistence_pending'] = True
        return result

    def cancel(self, id: str, **kwargs: Any) -> dict:
        """Cancel a scheduled task."""
        with self._state_lock:
            entry = self._entries.get(id)
            if not entry:
                raise ValueError(f"Schedule '{id}' not found")
            updated = replace(entry, status="completed")
            from .heartbeat import HEARTBEAT_OWNER, is_host_heartbeat_seed
            marker = entry.task.get(HEARTBEAT_OWNER, {})
            if isinstance(marker, dict) and is_host_heartbeat_seed(entry) and marker.get("disabled_by_config"):
                # An explicit user cancellation supersedes the state saved for config re-enable.
                updated.task = dict(entry.task, **{HEARTBEAT_OWNER: dict(marker, status_before_disable="completed")})
            self._persist(updated)
            try:
                self._cron.remove_job(f"sched:{id}")
            except Exception:
                self._rollback_persisted(entry, id)
                raise
            self._entries[id] = updated
            self._definitions[id] = object()
            self._pending_once_settlements.pop(id, None)
        self._emit("schedule.cancelled", {"entry_id": id})
        logger.info("Schedule cancelled: %s", id)
        return {"entry_id": id, "status": "completed"}

    def pause(self, id: str, **kwargs: Any) -> dict:
        """Pause a scheduled task."""
        with self._state_lock:
            entry = self._entries.get(id)
            if not entry or entry.status != "active":
                raise ValueError(f"Schedule '{id}' not active")
            updated = replace(entry, status="paused")
            self._persist(updated)
            try:
                if not self._cron.pause_job(f"sched:{id}"):
                    raise RuntimeError("Cron job could not be paused")
            except Exception:
                self._rollback_persisted(entry, id)
                raise
            self._entries[id] = updated
        return {"entry_id": id, "status": "paused"}

    def resume(self, id: str, **kwargs: Any) -> dict:
        """Resume a paused scheduled task."""
        with self._state_lock:
            entry = self._entries.get(id)
            if not entry or entry.status != "paused":
                raise ValueError(f"Schedule '{id}' not paused")
            job_id = f"sched:{id}"
            missing_job = self._cron.get_job(job_id) is None
            trigger = None
            if missing_job:
                trigger = self._build_trigger(entry.trigger_config)
                if isinstance(trigger, OnceTrigger):
                    if "run_at" not in entry.trigger_config or trigger.run_at is None:
                        raise ValueError("Cannot reconstruct a relative Once deadline after restart")
                    if trigger.run_at <= datetime.now():
                        raise ValueError("Cannot resume an expired Once deadline")
            updated = replace(entry, status="active")
            self._heartbeat_activation_boundary(entry, updated, "resumed")
            self._persist(updated)
            try:
                if missing_job:
                    self._cron.add_job(job_id, self._on_fired, trigger,
                        kwargs={"entry_id": id}, replace_existing=False, timeout=self._cron_timeout)
                elif not self._cron.resume_job(job_id):
                    raise RuntimeError("Cron job could not be resumed")
            except Exception:
                try:
                    if missing_job:
                        installed = self._cron.get_job(job_id)
                        if installed is not None and installed.func == self._on_fired \
                                and installed.kwargs == {"entry_id": id}:
                            self._cron.remove_job(job_id)
                finally:
                    self._rollback_persisted(entry, id)
                raise
            self._entries[id] = updated
        return {"entry_id": id, "status": "active"}

    def modify(self, id: str, trigger: dict, **kwargs: Any) -> dict:
        """Modify an active/paused task; terminal work requires an explicit new add."""
        # Validate before touching the active Cron job.
        trigger_obj = self._build_trigger(trigger)
        with self._state_lock:
            entry = self._entries.get(id)
            if not entry:
                raise ValueError(f"Schedule '{id}' not found")
            if entry.status == "completed":
                raise ValueError(f"Schedule '{id}' is completed; create a new schedule instead")
            updated = replace(
                entry,
                trigger_config=dict(trigger),
                status="active" if entry.status == "paused" else entry.status,
            )
            from .heartbeat import _same_heartbeat_clock
            if entry.status == "paused" or not _same_heartbeat_clock(entry.trigger_config, trigger):
                self._heartbeat_activation_boundary(entry, updated, "modified")
            self._persist(updated)
            try:
                self._cron.add_job(
                    f"sched:{id}",
                    self._on_fired,
                    trigger_obj,
                    kwargs={"entry_id": id},
                    replace_existing=True,
                    timeout=self._cron_timeout,
                )
            except Exception:
                self._rollback_persisted(entry, id)
                raise
            self._entries[id] = updated
            self._definitions[id] = object()
        return {"entry_id": id, "status": updated.status}

    # ------------------------------------------------------------------
    # Cron callback
    # ------------------------------------------------------------------

    @staticmethod
    def _heartbeat_activation_boundary(previous: ScheduleEntry, updated: ScheduleEntry, action: str) -> None:
        from .heartbeat import HEARTBEAT_OWNER, is_host_heartbeat_seed

        if not is_host_heartbeat_seed(previous):
            return
        now = datetime.now(timezone.utc).isoformat()
        marker = dict(previous.task.get(HEARTBEAT_OWNER) or {})
        marker.update(schema="host.heartbeat_seed.v1", effective_since=now)
        changes = list(marker.get("changes", []))
        changes.append({"at": now, "action": action, "reason": "manual_activation",
                        "previous_status": previous.status, "status": updated.status,
                        "previous_trigger": dict(previous.trigger_config), "trigger": dict(updated.trigger_config)})
        marker["changes"] = changes[-100:]
        updated.task = dict(previous.task, **{HEARTBEAT_OWNER: marker})

    async def fire_now(self, entry_id: str) -> None:
        """Explicit catch-up/debug; terminal observations do not rearm old work."""
        from .cron import CronScheduler

        if issubclass(type(self._cron), CronScheduler):
            owner = self._cron._loop
            if issubclass(type(owner), asyncio.AbstractEventLoop) and owner is not asyncio.get_running_loop():
                raise RuntimeError("Schedule fire_now must use the Cron owner event loop")
        token = _MANUAL_DISPATCH.set((self, entry_id, asyncio.current_task()))
        try:
            await self._on_fired(entry_id=entry_id)
        finally:
            _MANUAL_DISPATCH.reset(token)

    async def _on_fired(self, entry_id: str) -> Any:
        """Called by CronScheduler when a job fires."""
        attempt = _claim_service_attempt(self._on_fired, entry_id)
        token = _SERVICE_CRON_PHASE.set((self, entry_id, asyncio.current_task(), attempt))
        try:
            return await self._on_fired_claimed(entry_id)
        finally:
            _SERVICE_CRON_PHASE.reset(token)

    async def _on_fired_claimed(self, entry_id: str) -> Any:
        async with self._async_state():
            lock = self._entry_locks.setdefault(entry_id, threading.Lock())
            if not lock.acquire(blocking=False):
                logger.warning("Entry %s already executing, skipping", entry_id)
                return JOB_DEFERRED
        try:
            return await self._on_fired_inner(entry_id)
        finally:
            # Entries can be created dynamically and OnceTriggers never run
            # again. Retaining every per-entry lock would grow this map forever.
            async def release_claim():
                async with self._async_state():
                    lock.release()
                    if self._entry_locks.get(entry_id) is lock:
                        self._entry_locks.pop(entry_id, None)
                    self._executing_definitions.pop(entry_id, None)

            await self._settle_owned_operation(release_claim(), operation_name="entry release")

    async def _on_fired_inner(self, entry_id: str) -> Any:
        """Inner implementation — must be called under per-entry lock."""
        async with self._async_state():
            entry = self._entries.get(entry_id)
            if not entry:
                return
            from .heartbeat import is_host_heartbeat_seed
            if is_host_heartbeat_seed(entry) and entry.status != "active":
                return JOB_DEFERRED
            scope = _MANUAL_DISPATCH.get()
            # Child tasks inherit ContextVars, but never inherit this explicit
            # invocation's permission to execute an inactive entry.
            manual = (scope is not None and scope[0] is self and scope[1] == entry_id
                      and scope[2] is asyncio.current_task())
            if self._closing:
                if manual:
                    raise RuntimeError('Schedule Service is shutting down')
                return JOB_DEFERRED
            if not manual and entry.status != "active":
                return JOB_DEFERRED
            if entry.status == "completed":
                # Explicit debug can observe terminal work, but must not alter
                # its original in-memory/durable execution facts. The existing
                # completed/generation finalizer fence rejects this snapshot.
                entry = replace(entry)
            self._executing_definitions[entry_id] = (entry, self._definitions.setdefault(entry_id, object()))
            phase = _SERVICE_CRON_PHASE.get()
            cron_attempt = (phase[3] if phase is not None and phase[:3] ==
                            (self, entry_id, asyncio.current_task()) else None)
            invocation = _ScheduleInvocation(self, entry, entry.run_count, entry.last_run, cron_attempt)
            entry.run_count += 1
            entry.last_run = datetime.now(timezone.utc).isoformat()

        invocation_token = _SERVICE_INVOCATION.set(invocation)
        trace_token = attach_trace_carrier(entry.otel_headers)
        started_at = time.monotonic()
        receiver_owner = asyncio.current_task()
        with self._metadata_lock:
            self._receiver_tasks.add(receiver_owner)
        try:
            result: str | None = None
            error_summary: str | None = None
            try:
                result = await self._execute_task_with_timeout(entry)
            except asyncio.CancelledError as cancellation:
                invocation.cancelled = True
                try:
                    if invocation.started:
                        error = invocation.typed_error or _CANCELLED_UNKNOWN
                        await self._settle_owned_operation(asyncio.to_thread(
                            self._finalize_execution, entry, invocation.last_result, error,
                        ), operation_name='cancelled finalization', on_created=self._register_terminal_task)
                        try:
                            self._emit('schedule.failed', {'entry_id': entry_id, 'error': error,
                                                          'outcome_unknown': True,
                                                          'failure_stage': ('notification' if invocation.receiver_completed
                                                                            else 'receiver')})
                        except Exception as exc:
                            logger.warning('Cancelled schedule notification failed: %s', public_exception_summary(exc))
                    else:
                        await self._settle_owned_operation(asyncio.to_thread(
                            self._rollback_unstarted_execution, invocation,
                        ), operation_name='unstarted cancellation', on_created=self._register_terminal_task)
                except Exception as exc:
                    logger.error('Cancelled schedule settlement failed: %s', public_exception_summary(exc))
                    raise cancellation from exc
                raise
            except _TaskRaisedTimeoutError as exc:
                cause = exc.__cause__ if exc.__cause__ is not None else exc
                error_summary = public_exception_summary(cause)
                if invocation.receiver_completed:
                    error_summary = f"Schedule notification failed: {error_summary}"
                logger.error(
                    "Schedule %s execution failed: %s",
                    entry_id,
                    error_summary,
                )
                self._emit(
                    "schedule.failed",
                    {
                        "entry_id": entry_id,
                        "error": error_summary,
                        "failure_stage": "notification" if invocation.receiver_completed else "receiver",
                    },
                )
            except asyncio.TimeoutError:
                stage = "notification" if invocation.receiver_completed else "execution"
                error_summary = f"Schedule {stage} timed out after {self._execution_timeout:g}s"
                logger.error(
                    "Schedule %s execution failed: %s",
                    entry_id,
                    error_summary,
                )
                self._emit(
                    "schedule.failed",
                    {
                        "entry_id": entry_id,
                        "error": error_summary,
                        "failure_stage": "notification" if invocation.receiver_completed else "receiver",
                    },
                )
            except Exception as exc:
                error_summary = exc.summary if isinstance(exc, RunnerOutcomeError) else public_exception_summary(exc)
                if invocation.receiver_completed:
                    error_summary = f"Schedule notification failed: {error_summary}"
                logger.error(
                    "Schedule %s execution failed: %s",
                    entry_id,
                    error_summary,
                )
                self._emit(
                    "schedule.failed",
                    {
                        "entry_id": entry_id,
                        "error": error_summary,
                        "failure_stage": "notification" if invocation.receiver_completed else "receiver",
                    },
                )

            if invocation.receiver_completed and error_summary is not None:
                # Delivery is inside the overall deadline, but cannot erase
                # a bounded final observed from the completely drained receiver.
                result = invocation.last_result

            async def settle_terminal():
                # One owner must finish both writes before remembered caller
                # cancellation can leave this definition eligible to fire again.
                terminal_error = error_summary
                if entry.origin_channel == "heartbeat" and self._heartbeat_store:
                    duration_ms = int((time.monotonic() - started_at) * 1000)
                    skipped = bool(result and "[heartbeat:skip]" in result.lower().replace(" ", ""))
                    status = "failed" if terminal_error else ("skipped" if skipped else "completed")
                    try:
                        await asyncio.to_thread(
                            self._heartbeat_store.record,
                            agent_name=entry.to_agent,
                            entry_id=entry.id,
                            result=result[:2000] if result else "",
                            skipped=skipped,
                            status=status,
                            error=terminal_error or "",
                            duration_ms=duration_ms,
                        )
                    except Exception as exc:
                        history_error = public_exception_summary(exc)
                        logger.error(
                            "Heartbeat history persistence failed for %s: %s",
                            entry_id,
                            history_error,
                        )
                        if terminal_error is None:
                            terminal_error = f"Heartbeat history persistence failed: {history_error}"

                # Blocking finalization runs off-loop; the existing definition
                # and pending-write fences still decide what it may publish.
                await asyncio.to_thread(self._finalize_execution, entry, result, terminal_error)

            await self._settle_owned_operation(settle_terminal(), operation_name="finalization",
                                               on_created=self._register_terminal_task)
        finally:
            with self._metadata_lock:
                self._receiver_tasks.discard(receiver_owner)
            detach_trace_carrier(trace_token)
            invocation.active = False
            _SERVICE_INVOCATION.reset(invocation_token)

    async def _execute_task_with_timeout(self, entry: ScheduleEntry) -> str | None:
        """Execute before the Cron deadline so final state remains durable."""

        async def invoke() -> str | None:
            try:
                return await self._execute_task(entry)
            except asyncio.TimeoutError as exc:
                raise _TaskRaisedTimeoutError from exc

        task = asyncio.create_task(invoke())
        try:
            # Keep repeated caller cancellations on the waiting shell. This
            # owner cancels the receiver once, then drains its real cleanup.
            return await asyncio.wait_for(asyncio.shield(task), timeout=self._execution_timeout)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            if not task.done() and not task.cancelling():
                task.cancel()
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            # Observe cleanup failures without replacing the original caller
            # cancellation/deadline or abandoning a resumable receiver task.
            if not task.cancelled():
                try:
                    task.result()
                except Exception as exc:
                    logger.warning('Schedule receiver cleanup failed: %s', public_exception_summary(exc))
            raise

    async def _execute_task(self, entry: ScheduleEntry) -> str | None:
        """Execute the task via runner_factory and publish result.

        If the entry has an ``aisop`` payload, it is serialized to JSON
        and sent as the user message (matching newsoulbot's approach).
        Falls back to ``task.message`` for backward compatibility.
        """
        if entry.origin_channel == "heartbeat" and self._heartbeat_preflight is not None:
            async with self._async_state():
                other_pending = any(other.id != entry.id and other.to_agent == entry.to_agent
                                    and other.origin_channel == "heartbeat" and other.status == "active"
                                    for other in self._entries.values())
            reason = None if other_pending else await asyncio.to_thread(self._heartbeat_preflight, entry)
            if reason is not None:
                logger.info("Heartbeat host skip for %s: %s", entry.to_agent, reason)
                return f"[heartbeat:skip] {reason}"
        if not self._runner_factory:
            logger.warning("Schedule %s: no runner_factory, cannot execute", entry.id)
            return None

        # AISOP payload takes priority
        if entry.aisop:
            message = json.dumps(entry.aisop, ensure_ascii=False)
        else:
            message = entry.task.get("message", entry.task.get("description", ""))

        if not message:
            logger.warning("Schedule %s: no aisop or message in task", entry.id)
            return None

        is_heartbeat = entry.origin_channel == "heartbeat"

        context = {
            "type": "scheduled",
            "entry_id": entry.id,
            "origin_channel": entry.origin_channel,
            "origin_user": entry.origin_user,
            "to_agent": entry.to_agent,
        }
        # Allow heartbeat tasks to create follow-up OnceTriggers
        if is_heartbeat:
            context["allow_nested_schedule"] = True
        context = scheduled_input_context(context, entry_id=entry.id)

        result_text = ""
        outcome = RunnerOutcomeCollector()
        invocation = self._invocation_for(entry)
        if invocation is not None:
            invocation.started = True
            _mark_service_attempt(invocation.cron_attempt, started=True)
        try:
            async for event in self._runner_factory(entry.to_agent, message, context):
                outcome.observe(event)
                if invocation is not None and outcome.failure is not None:
                    invocation.typed_error = outcome.failure.summary
                if event.is_final_response() and event.content:
                    # doc 293: message channel only - reasoning is not a result.
                    result_text = " ".join(
                        p.text
                        for p in event.content.parts
                        if p.text and getattr(p, "thought", None) is not True
                    )
                    if invocation is not None:
                        invocation.last_result = result_text[:2000] or None
        except Exception:
            outcome.raise_for_error()
            raise

        outcome.raise_for_error()
        if is_heartbeat and not result_text.strip():
            raise HeartbeatNoFinalResponseError("Heartbeat produced no non-empty final response")
        if invocation is not None:
            # Only a completely consumed, error-free stream is past receiver
            # execution. A child/partial final never establishes this boundary.
            invocation.receiver_completed = True

        # Heartbeat skip check
        is_skipped = is_heartbeat and "[heartbeat:skip]" in result_text.lower().replace(" ", "")

        if is_skipped:
            logger.info("Heartbeat skipped for %s (entry=%s)", entry.to_agent, entry.id)
            return result_text

        # Chain break detection: non-skip heartbeat should create follow-up
        if is_heartbeat:
            async with self._async_state():
                entries = list(self._entries.values())
            has_follow_up = any(
                e.origin_channel == "heartbeat"
                and e.to_agent == entry.to_agent
                and e.id != entry.id
                and e.status == "active"
                for e in entries
            )
            if not has_follow_up:
                logger.warning(
                    "Heartbeat chain break: %s produced no follow-up OnceTrigger. "
                    "Next daily seed will recover.",
                    entry.to_agent,
                )

        # Publish result for channel delivery
        if self._bus:
            from ..bus.events import BusEvent

            await self._bus.publish(
                BusEvent(
                    type="schedule.executed",
                    data={
                        "entry_id": entry.id,
                        "from_agent": entry.from_agent,
                        "to_agent": entry.to_agent,
                        "origin_channel": entry.origin_channel,
                        "origin_user": entry.origin_user,
                        "result": result_text[:2000] if result_text else None,
                    },
                    source="schedule_service",
                )
            )

        return result_text

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _invocation_for(self, entry: ScheduleEntry) -> _ScheduleInvocation | None:
        invocation = _SERVICE_INVOCATION.get()
        if (invocation is not None and invocation.active and invocation.service is self
                and invocation.entry is entry):
            return invocation
        return None

    def _rollback_unstarted_execution(self, invocation: _ScheduleInvocation) -> None:
        entry = invocation.entry
        with self._state_lock:
            current = self._entries.get(entry.id)
            execution = self._executing_definitions.get(entry.id)
            if (current is None or current.status == 'completed' or execution is None
                    or execution[0] is not entry or execution[1] is not self._definitions.get(entry.id)):
                return
            current.run_count = invocation.previous_count
            current.last_run = invocation.previous_last_run
            self._persist(current)

    def _finalize_execution(
        self,
        entry: ScheduleEntry,
        result: str | None,
        error_summary: str | None,
    ) -> None:
        """Atomically publish one execution result to memory and SQLite."""
        invocation = self._invocation_for(entry)
        with self._state_lock:
            current = self._entries.get(entry.id)
            execution = self._executing_definitions.get(entry.id)
            if (current is None or current.status == "completed"
                    or current is not entry and (execution is None or execution[0] is not entry
                        or execution[1] is not self._definitions.get(entry.id))):
                logger.info(
                    "Discarding stale completion for concurrently changed schedule %s",
                    entry.id,
                )
                if invocation is not None:
                    _mark_service_attempt(invocation.cron_attempt, settled=True)
                return
            # Pause/resume changes state but does not create fresh work. Merge
            # that execution's bounded observations without rearming its Once.
            current.last_result = result[:2000] if result else None
            current.last_error = error_summary
            current.last_run = entry.last_run
            current.run_count = max(current.run_count, entry.run_count)
            if current.trigger_config.get("type") == "once":
                current.status = "completed"
                from .cron import CronScheduler

                if issubclass(type(self._cron), CronScheduler):
                    self._cron.remove_job(f"sched:{current.id}", cancel_running=False)
                else:
                    # Injected legacy clocks have no owned async wrapper and
                    # retain their original minimal removal interface.
                    self._cron.remove_job(f"sched:{current.id}")
            try:
                self._persist(current)
            except Exception:
                if invocation is not None and invocation.started and current.trigger_config.get('type') == 'once':
                    self._pending_once_settlements[current.id] = self._definitions[current.id]
                raise
            if self._pending_once_settlements.get(current.id) is self._definitions.get(current.id):
                self._pending_once_settlements.pop(current.id, None)
            if invocation is not None:
                _mark_service_attempt(invocation.cron_attempt, settled=True, interrupted=invocation.cancelled)

    def _persist(self, entry: ScheduleEntry) -> None:
        """Save a single entry to the store (if available)."""
        if self._store:
            self._store.save_entry(entry)

    def _rollback_persisted(
        self,
        previous: ScheduleEntry | None,
        entry_id: str,
    ) -> None:
        """Best-effort restore durable state after Cron mutation fails."""
        if not self._store:
            return
        try:
            if previous is None:
                self._store.delete_entry(entry_id)
            else:
                self._store.save_entry(previous)
        except Exception as exc:
            logger.critical(
                "Schedule persistence rollback failed for %s: %s",
                entry_id,
                public_exception_summary(exc),
            )

    def restore(self) -> int:
        """Restore without superseding newer live definitions or executions."""
        if not self._store:
            return 0

        with self._state_lock:
            epoch = self._restore_epoch = object()
            observed = {entry_id: _RestoreTicket(entry, self._definitions.get(entry_id), deepcopy(entry))
                        for entry_id, entry in self._entries.items()}
            pending = list(self._pending_once_settlements.items())
        for entry_id, definition in pending:
            ticket = observed.get(entry_id)
            if ticket is None or ticket.definition is not definition:
                continue
            self._restore_pending_terminal(epoch, entry_id, ticket)

        # Never hold a Service state lock while a SQLite reader is blocked.
        persisted_entries = self._store.list_entries()
        restored = 0
        for persisted in persisted_entries:
            entry_id = persisted.id
            ticket = observed.get(entry_id, _RestoreTicket(None, None, None))
            with self._state_lock:
                if not self._restore_matches(epoch, entry_id, ticket):
                    continue
                if self._pending_once_settlements.get(entry_id) is ticket.definition \
                        and entry_id in self._pending_once_settlements:
                    continue
                # A live definition is authoritative. In-place execution facts
                # and direct Store changes must not be merged by guesswork.
                if ticket.entry is not None and ticket.snapshot != persisted:
                    continue
                entry = deepcopy(persisted)
                if entry.status != 'active':
                    if ticket.entry is None:
                        self._entries[entry_id] = entry
                        self._definitions[entry_id] = object()
                    continue
            try:
                tc = entry.trigger_config
                trigger = self._build_trigger(tc)
            except Exception as exc:
                logger.warning('Failed to build restored schedule %s: %s', entry_id, public_exception_summary(exc))
                self._restore_terminal(epoch, entry_id, ticket, entry, persisted)
                continue
            # Validation remains outside the state lock. Recheck its complete
            # authority before retaining a live clock or applying cold rules.
            with self._state_lock:
                if not self._restore_matches(epoch, entry_id, ticket):
                    continue
                if ticket.entry is not None:
                    owned = self._restore_owned_timer(entry_id)
                    if owned is not None:
                        restored += int(owned)
                        continue
            if isinstance(trigger, OnceTrigger):
                if 'run_at' not in tc or trigger.run_at is None or trigger.run_at <= datetime.now():
                    self._restore_terminal(epoch, entry_id, ticket, entry, persisted)
                    continue
            failure = None
            with self._state_lock:
                if not self._restore_matches(epoch, entry_id, ticket):
                    continue
                if ticket.entry is not None:
                    owned = self._restore_owned_timer(entry_id)
                    if owned is not None:
                        restored += int(owned)
                        continue
                    entry = ticket.entry
                else:
                    self._entries[entry_id] = entry
                    self._definitions[entry_id] = object()
                    ticket = _RestoreTicket(entry, self._definitions[entry_id], deepcopy(entry))
                try:
                    self._cron.add_job(f'sched:{entry_id}', self._on_fired, trigger,
                        kwargs={'entry_id': entry_id}, replace_existing=True, timeout=self._cron_timeout)
                except Exception as exc:
                    failure = exc
                if not self._restore_matches(epoch, entry_id, ticket) or failure is not None:
                    installed = self._cron.get_job(f'sched:{entry_id}')
                    if installed is not None and installed.trigger is trigger \
                            and installed.func == self._on_fired:
                        self._cron.remove_job(f'sched:{entry_id}')
                else:
                    restored += 1
            if failure is not None:
                logger.warning('Failed to restore schedule %s: %s', entry_id, public_exception_summary(failure))
                self._restore_terminal(epoch, entry_id, ticket, entry, persisted)
        if restored:
            logger.info("Restored %d scheduled tasks", restored)
        return restored

    def _restore_owned_timer(self, entry_id: str) -> bool | None:
        """Under the state lock: keep this Service's clock, never rearm it.

        None means no owned clock can be proved, so cold reconstruction policy
        still applies. False means an owned clock is inactive/consumed: its
        existence does not authorize a fresh attempt.
        """
        installed = self._cron.get_job(f'sched:{entry_id}')
        if (installed is None or installed.func != self._on_fired
                or installed.kwargs != {'entry_id': entry_id}):
            return None
        return (installed.status == 'active'
                and (not isinstance(installed.trigger, OnceTrigger) or not installed.trigger.fired))

    def _restore_matches(self, epoch, entry_id: str, ticket: _RestoreTicket) -> bool:
        """Caller holds the short state lock; a read never grants future authority."""
        return (self._restore_epoch is epoch
                and self._entries.get(entry_id) is ticket.entry
                and self._definitions.get(entry_id) is ticket.definition
                and (ticket.entry is None or ticket.entry == ticket.snapshot)
                and entry_id not in self._executing_definitions)

    def _restore_conditional_write(self, entry: ScheduleEntry, expected: ScheduleEntry) -> bool:
        writer = getattr(self._store, 'save_entry_if_unchanged', None)
        if not callable(writer):
            logger.warning('Schedule Store does not support conditional recovery writes')
            raise RuntimeError('Schedule Store does not support conditional recovery writes')
        return writer(entry, expected) is True

    def _restore_terminal(self, epoch, entry_id, ticket, entry, expected) -> None:
        terminal = replace(entry, status='completed')
        with self._state_lock:
            if not self._restore_matches(epoch, entry_id, ticket):
                return
        try:
            committed = self._restore_conditional_write(terminal, expected)
        except Exception as exc:
            logger.error('Failed to persist disabled schedule %s: %s', entry_id, public_exception_summary(exc))
            return
        with self._state_lock:
            if committed and self._restore_matches(epoch, entry_id, ticket):
                self._entries[entry_id] = terminal
                self._definitions[entry_id] = object()

    def _restore_pending_terminal(self, epoch, entry_id, ticket) -> None:
        try:
            expected = self._store.get_entry(entry_id)
            current = ticket.snapshot
            # Recovery may update its own old execution facts, never a new
            # payload/creation identity or another confirmed terminal result.
            identity_fields = ('id', 'created_at', 'trigger_config',
                               'from_agent', 'to_agent', 'origin_channel', 'origin_user', 'otel_headers')
            if expected is None or any(getattr(expected, key) != getattr(current, key) for key in identity_fields):
                return
            if json.dumps([expected.aisop, expected.task], ensure_ascii=False, allow_nan=False) != \
                    json.dumps([current.aisop, current.task], ensure_ascii=False, allow_nan=False):
                return  # Ordered opaque payload identity is not Python dict equality.
            if expected.run_count > current.run_count or expected.status == 'completed' and expected != current:
                return
            with self._state_lock:
                if (not self._restore_matches(epoch, entry_id, ticket)
                        or self._pending_once_settlements.get(entry_id) is not ticket.definition):
                    return
            committed = self._restore_conditional_write(current, expected)
            with self._state_lock:
                if committed and self._restore_matches(epoch, entry_id, ticket):
                    self._pending_once_settlements.pop(entry_id, None)
        except Exception as exc:
            logger.error('Once terminal persistence still pending for %s: %s',
                         entry_id, public_exception_summary(exc))

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _build_trigger(config: dict) -> BaseTrigger:
        """Build a Trigger object from JSON config."""
        if not isinstance(config, dict):
            raise ValueError("Trigger config must be an object")
        trigger_type = config.get("type", "")
        if trigger_type == "once":
            if "run_at" in config:
                return OnceTrigger(run_at=datetime.fromisoformat(config["run_at"]))
            return OnceTrigger(delay=config.get("delay", 60))
        if trigger_type == "interval":
            return IntervalTrigger(
                seconds=config.get("seconds", 0),
                minutes=config.get("minutes", 0),
                hours=config.get("hours", 0),
            )
        if trigger_type == "cron":
            return CronTrigger(
                minute=config.get("minute"),
                hour=config.get("hour"),
                day_of_week=config.get("day_of_week"),
                timezone=config.get("timezone"),
            )
        raise ValueError(f"Unknown trigger type: {trigger_type}")

    def _emit(self, event_type: str, data: dict) -> None:
        """Fire-and-forget event publish."""
        if not self._bus:
            return
        from ..bus.events import BusEvent

        try:
            self._bus.publish_background(
                BusEvent(
                    type=event_type,
                    data=data,
                    source="schedule_service",
                )
            )
        except Exception as exc:
            logger.warning('Schedule observer notification %s was not queued: %s',
                           event_type, public_exception_summary(exc))


def _extract_aisop_id(aisop: list) -> str | None:
    """Extract the schedule ID from AISOP system content ``id`` field."""
    for msg in aisop:
        if not isinstance(msg, dict) or msg.get("role") != "system":
            continue
        content = msg.get("content", {})
        entry_id = content.get("id") if isinstance(content, dict) else None
        if isinstance(entry_id, str) and entry_id:
            return entry_id
    return None


def _entry_to_public_dict(entry: ScheduleEntry) -> dict[str, Any]:
    """Return an API/LLM-safe schedule view without internal trace metadata."""
    data = asdict(entry)
    data.pop("otel_headers", None)
    return data
