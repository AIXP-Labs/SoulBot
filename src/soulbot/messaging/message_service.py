"""AgentMessageService — async agent-to-agent message dispatch.

Mirrors scheduler/schedule_service.py in shape:
  - Persistent SQLite store (sqlite_store.py)
  - Runner invocation via shared runner_factory (cli.py)
  - EventBus publish for sent/delivered/failed (bus/events.py)

Adds (vs schedule):
  - parent_id / depth chain with three-layer loop guard (§4.7)
  - Per-sender rate limiter, default 10 msg/s (§4.8)
  - Tracked background dispatch tasks with cancel + close support (§4.4.1)
  - Persistent callback messages (NOT EventBus subscriptions) (§4.6)
  - 100KB payload size cap (§4.12)
  - 30-day retention via cleanup() (§4.11)
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
import time
import uuid
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator, Callable, TypedDict

from ..observability.trace_carrier import (
    attach_trace_carrier,
    detach_trace_carrier,
    normalize_trace_carrier,
)
from ..privacy import public_exception_summary
from ..runner_outcome import RunnerOutcomeCollector, RunnerOutcomeError
from .message_entry import (
    ERR_DEPTH_EXCEEDED,
    ERR_DUPLICATE_MESSAGE_ID,
    ERR_INVALID_MESSAGE_ID,
    ERR_PAYLOAD_TOO_LARGE,
    ERR_RATE_LIMITED,
    ERR_RECEIVER_UNKNOWN,
    ERR_SELF_LOOP,
    ERR_SERVICE_CLOSED,
    REPLY_MODE_CALLBACK,
    REPLY_MODE_NONE,
    STATUS_CANCELLED,
    STATUS_DELIVERED,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_PROCESSING,
    AgentMessageEntry,
    TerminalMessageUpdate,
    is_valid_message_id,
)
from .sqlite_store import SqliteMessageStore

logger = logging.getLogger(__name__)


# Type aliases for clarity
RunnerFactory = Callable[[str, str, dict], AsyncIterator[Any]]
KnownAgentCheck = Callable[[str], bool]


# F4 audit fix (v1.9): TypedDict return types for the public service API.
# These are documentation-grade (Python doesn't enforce TypedDict at runtime
# but mypy / pyright do). Keep keys in sync with _entry_to_dict() output.
class SendResult(TypedDict):
    message_id: str
    status: str  # one of STATUS_PENDING (immediately after send)
    depth: int


class CancelResult(TypedDict, total=False):
    entry_id: str
    status: str
    error: str  # only present if entry not found


class ListResult(TypedDict):
    entries: list[dict[str, Any]]
    count: int


class _RateLimiter:
    """Per-sender sliding-window limiter: max N messages per second.

    THREAD-SAFETY CONTRACT:
      ``allow()`` is a synchronous function with NO await inside.
      Caller MUST invoke it from the synchronous prelude of send()
      (before any await). Because asyncio is single-threaded and there
      is no yield point in allow(), concurrent send() coroutines cannot
      interleave inside this method.
      DO NOT add await inside allow() — it would break atomicity.

    A1 audit fix (v1.7): bounded by ``max_senders`` with simple LRU
    eviction. Without this, a malicious or buggy LLM could synthesize
    distinct ``from_agent`` strings and grow the bucket dict unbounded.
    Eviction targets the sender whose most-recent timestamp is oldest
    (i.e. least recently active).
    """

    DEFAULT_MAX_SENDERS = 1000

    def __init__(
        self,
        max_per_second: int = 10,
        max_senders: int = DEFAULT_MAX_SENDERS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if max_per_second < 0:
            raise ValueError("max_per_second must be non-negative")
        if max_senders < 1:
            raise ValueError("max_senders must be positive")
        self._max = max_per_second
        self._max_senders = max_senders
        self._clock = clock or time.monotonic
        self._buckets: dict[str, list[float]] = {}

    def allow(self, sender: str) -> bool:
        now = self._clock()
        bucket = self._buckets.get(sender)
        if bucket is None:
            # Cap dict growth: evict LRU sender if at capacity.
            if len(self._buckets) >= self._max_senders:
                # Find the sender whose last activity is oldest.
                lru_sender = min(
                    self._buckets,
                    key=lambda s: self._buckets[s][-1] if self._buckets[s] else 0.0,
                )
                self._buckets.pop(lru_sender, None)
            bucket = []
            self._buckets[sender] = bucket
        # Drop entries older than 1 second (no await; safe under asyncio)
        bucket[:] = [t for t in bucket if now - t < 1.0]
        if len(bucket) >= self._max:
            return False
        bucket.append(now)
        return True


class AgentMessageService:
    """Service for sending async messages between agents in this instance.

    EVENT INTERFACE CONTRACT (E1 audit fix, v1.7):
        ``runner_factory`` is expected to yield event objects with this
        duck-typed shape (matching ``soulbot.events.Event``):
          - ``event.is_final_response()`` → bool, callable
          - ``event.content`` → object with attribute ``parts`` (iterable)
          - each ``part`` has attribute ``text`` (str | None)
        Only events where ``is_final_response()`` returns True contribute
        to ``msg.result``. If the runner module changes this shape, the
        ``_dispatch`` method's text extraction must be updated.

    NAMING CONVENTION (D1 audit fix, v1.7):
        The same concept is referred to by three names depending on layer:
          - Service method args: ``id`` (Pythonic, short)
          - Return values:        ``message_id`` (explicit, unambiguous)
          - HTTP path params:     ``entry_id`` (consistent with /schedule)
        These are SYNONYMS; do not introduce a fourth.

    TASK LIFECYCLE (W5 audit fix, v1.10):
        ``self._tasks: dict[str, asyncio.Task]`` tracks in-flight dispatch
        tasks. Entries are removed by ``add_done_callback`` when each task
        completes. Edge case: if the event loop is forcefully torn down
        (e.g. ``asyncio.run()`` exits with pending tasks), the done_callback
        does not fire and the dict entry is "leaked". This is harmless
        because the task object becomes garbage-collectable along with the
        service instance. To shut down gracefully always call ``await
        service.close()`` first.
    """

    # All byte/count limits (D2 audit fix — single class-attr surface).
    # Each can be overridden via env var (C1.1 audit fix, v1.8) — see __init__.
    MAX_AISOP_BYTES: int = 100 * 1024     # 100 KB max payload per message (§4.12)
    RETENTION_DAYS: int = 30              # cleanup() retention horizon (§4.11)
    RESULT_MAX_CHARS: int = 2000          # truncate result before persisting
    ERROR_MAX_CHARS: int = 1000           # truncate error before persisting
    RESTORE_BATCH_SIZE: int = 100         # max tasks spawned per batch (A2 fix)
    RESTORE_BATCH_DELAY: float = 0.005    # 5ms gap between batches
    RESTORE_LIST_LIMIT: int = 10000       # max entries fetched in one restore
    SAVE_RETRY_ATTEMPTS: int = 3          # SQLite lock retry count (B1 fix)
    SAVE_RETRY_BASE_DELAY: float = 0.05   # base delay before exponential backoff
    DEFAULT_CLOSE_TIMEOUT: float = 5.0    # graceful shutdown wait (B2.1)
    MAX_DEPTH_INT: int = 2 ** 31 - 1      # G1.1: SQLite INTEGER overflow guard
    MAX_PENDING_TERMINAL_WRITES: int = 128
    MAX_PERSISTENCE_FAILURE_FACTS: int = 128

    @classmethod
    def _env_int(cls, name: str, default: int) -> int:
        """Read int env var, fall back to default. C1.1 audit fix."""
        import os
        try:
            return int(os.environ.get(f"SOULBOT_MESSAGE_{name}", default))
        except (TypeError, ValueError):
            return default

    @classmethod
    def _env_float(cls, name: str, default: float) -> float:
        import os
        try:
            return float(os.environ.get(f"SOULBOT_MESSAGE_{name}", default))
        except (TypeError, ValueError):
            return default

    def __init__(
        self,
        bus: Any | None = None,
        runner_factory: RunnerFactory | None = None,
        store: SqliteMessageStore | None = None,
        is_known_agent: KnownAgentCheck | None = None,
        max_depth: int = 5,
        rate_limit_per_second: int = 10,
    ) -> None:
        """Construct an AgentMessageService.

        IMPORTANT: ``runner_factory`` is captured by reference; once stored,
        do NOT swap it out from under a running service or pending dispatch
        tasks may invoke a stale callable. To rotate the factory, construct
        a fresh service after calling close() on the previous one.
        """
        self._state_lock = threading.RLock()
        self._bus = bus
        self._runner_factory = runner_factory
        self._store = store
        self._is_known_agent = is_known_agent
        self._max_depth = max_depth
        # C1.1 audit fix (v1.8): instance-level overrides from env vars.
        # Class attrs remain as defaults; instance attrs win lookup.
        self.MAX_AISOP_BYTES = self._env_int("MAX_AISOP_BYTES", self.MAX_AISOP_BYTES)
        self.RETENTION_DAYS = self._env_int("RETENTION_DAYS", self.RETENTION_DAYS)
        self.DEFAULT_CLOSE_TIMEOUT = self._env_float(
            "CLOSE_TIMEOUT", self.DEFAULT_CLOSE_TIMEOUT,
        )
        self._rate_limiter = _RateLimiter(rate_limit_per_second)
        self._tasks: dict[str, asyncio.Task] = {}
        self._execution_owner = uuid.uuid4().hex
        self._send_reservations: dict[str, tuple[asyncio.Task | None, object]] = {}
        self._restore_lease_owned = False
        self._restore_lease_pending = False
        self._restore_admission: asyncio.Task[int] | None = None
        self._restore_batch_gate: asyncio.Event | None = None
        self._restore_task: asyncio.Task[None] | None = None
        self._close_task: asyncio.Task[None] | None = None
        self._closed: bool = False
        self._restore_done: bool = False  # B1 audit fix: idempotent restore
        # Only capped terminal text and status facts are retained, never AISOP.
        self._pending_terminal_writes: dict[str, TerminalMessageUpdate] = {}
        # Body-free admission/owner identities share the existing bounded
        # pending-fact lifetime, plus currently tracked dispatch operations.
        self._terminal_contexts: dict[str, tuple] = {}
        self._claim_failures: set[str] = set()
        self._claim_failure_overflow = 0
        self._terminal_persistence_overflow = 0
        self._persistence_failures: deque[dict[str, Any]] = deque(maxlen=self.MAX_PERSISTENCE_FAILURE_FACTS)

    @property
    def agent_activity(self):
        """Optional framework factory owner, shared with Agent resource admission."""
        return getattr(self._runner_factory, "agent_activity", None)

    def __repr__(self) -> str:  # F3 audit fix (v1.9)
        with self._state_lock:
            return (
                f"AgentMessageService("
                f"store={'yes' if self._store else 'no'}, "
                f"in_flight={len(self._tasks)}, "
                f"closed={self._closed}, "
                f"restore_done={self._restore_done})"
            )

    # ------------------------------------------------------------------
    # Public API — invoked via SOULBOT_CMD service="message"
    # ------------------------------------------------------------------

    async def send(
        self,
        to_agent: str,
        aisop: list,
        from_agent: str = "",
        reply_mode: str = REPLY_MODE_NONE,
        parent_id: str | None = None,
        depth: int | None = None,
        origin_channel: str = "",
        origin_user: str = "",
        message_id: str | None = None,
        otel_headers: dict[str, str] | None = None,
        timeout: float | None = None,  # noqa: ARG002 - extracted by CommandExecutor
        **_kwargs: Any,
    ) -> SendResult:
        """Send an async message to another agent.

        Returns immediately with {"message_id", "status": "pending", "depth"}.
        Actual delivery runs as a tracked background task.

        Raises ValueError with one of the codes in message_entry.py:
          self_loop / depth_exceeded / rate_limited / receiver_unknown /
          payload_too_large / service_closed / duplicate_message_id /
          invalid_message_id
        """
        # --- Synchronous validation prelude (NO await before _RateLimiter.allow) ---
        with self._state_lock:
            if self._closed:
                raise ValueError(f"{ERR_SERVICE_CLOSED}: service is shutting down")

        # F2 audit fix (v1.9): strip whitespace before validation.
        # `from_agent="   "` would otherwise pass the truthiness check below.
        from_agent = (from_agent or "").strip()
        to_agent = (to_agent or "").strip()
        origin_channel = (
            origin_channel.strip() if isinstance(origin_channel, str) else ""
        )
        origin_user = origin_user.strip() if isinstance(origin_user, str) else ""
        if not from_agent:
            # from_agent should be auto-injected by CommandExecutor; defensive default
            raise ValueError(f"{ERR_RECEIVER_UNKNOWN}: from_agent is empty")
        if not to_agent:
            raise ValueError(f"{ERR_RECEIVER_UNKNOWN}: to_agent is empty")

        if to_agent == from_agent:
            raise ValueError(f"{ERR_SELF_LOOP}: from == to == {from_agent}")

        # depth defaults to 0 for root, parent.depth+1 for callbacks
        effective_depth = depth if depth is not None else 0
        if isinstance(effective_depth, bool) or not isinstance(effective_depth, int):
            raise ValueError(f"{ERR_DEPTH_EXCEEDED}: depth must be an integer")
        # N1 audit fix: reject negative depth — direct API callers (not LLM)
        # could otherwise inject depth=-1 to bypass the depth limit.
        if effective_depth < 0:
            raise ValueError(
                f"{ERR_DEPTH_EXCEEDED}: depth must be >= 0, got {effective_depth}"
            )
        # G1.1 audit fix (v1.8): SQLite INTEGER is 64-bit signed; reject
        # absurdly large depths well before they reach the DB.
        if effective_depth > self.MAX_DEPTH_INT:
            raise ValueError(
                f"{ERR_DEPTH_EXCEEDED}: depth {effective_depth} exceeds INTEGER limit"
            )
        if effective_depth > self._max_depth:
            raise ValueError(
                f"{ERR_DEPTH_EXCEEDED}: depth {effective_depth} > max {self._max_depth}"
            )

        entry_id = _generate_msg_id() if message_id is None else message_id
        if not is_valid_message_id(entry_id):
            raise ValueError(
                f"{ERR_INVALID_MESSAGE_ID}: message_id must be 1-64 "
                "characters of [A-Za-z0-9_.-]"
            )
        if parent_id is not None and not is_valid_message_id(parent_id):
            raise ValueError(
                f"{ERR_INVALID_MESSAGE_ID}: parent_id must be 1-64 "
                "characters of [A-Za-z0-9_.-]"
            )
        trace_carrier = normalize_trace_carrier(otel_headers)

        # N7 audit fix: minimal AISOP structure check.
        # Full schema validation lives in the runner; here we just catch the
        # obvious shape errors so they fail loudly at the dispatch boundary
        # instead of producing confusing runner errors later.
        if not isinstance(aisop, list):
            raise ValueError(
                f"{ERR_PAYLOAD_TOO_LARGE}: aisop must be a list, got {type(aisop).__name__}"
            )
        if aisop and not all(
            isinstance(part, dict) and "role" in part for part in aisop
        ):
            raise ValueError(
                f"{ERR_PAYLOAD_TOO_LARGE}: aisop entries must be dicts with a 'role' field"
            )

        with self._state_lock:
            if not self._rate_limiter.allow(from_agent):
                raise ValueError(
                    f"{ERR_RATE_LIMITED}: {from_agent} exceeded "
                    f"{self._rate_limiter._max}/s"
                )

        # Payload size check
        try:
            payload_size = len(
                json.dumps(
                    aisop,
                    ensure_ascii=False,
                    allow_nan=False,
                ).encode("utf-8")
            )
        except (TypeError, ValueError, RecursionError) as exc:
            raise ValueError(
                f"{ERR_PAYLOAD_TOO_LARGE}: aisop not serializable: "
                f"{public_exception_summary(exc)}"
            ) from None
        if payload_size > self.MAX_AISOP_BYTES:
            raise ValueError(
                f"{ERR_PAYLOAD_TOO_LARGE}: aisop is {payload_size} bytes, "
                f"max {self.MAX_AISOP_BYTES}"
            )

        # Receiver existence
        if self._is_known_agent and not self._is_known_agent(to_agent):
            raise ValueError(f"{ERR_RECEIVER_UNKNOWN}: agent '{to_agent}' not registered")

        # Validate the durable parent without blocking the event loop. This is
        # intentionally after the atomic rate-limit prelude, which must not
        # contain an await point.
        if parent_id and self._store:
            parent = await asyncio.to_thread(self._store.get_entry, parent_id)
            if parent is None:
                raise ValueError(
                    f"{ERR_RECEIVER_UNKNOWN}: parent_id '{parent_id}' not found"
                )

        # Chain-based loop detection was removed because it rejected the basic
        # A -> B -> A callback. Framework-generated callbacks are one-hop and
        # force reply_mode="none"; LLM-authored sends are independent roots.
        # Self-loop rejection and per-sender rate limiting remain active.

        # --- Construct entry ---
        entry = AgentMessageEntry(
            id=entry_id,
            from_agent=from_agent,
            to_agent=to_agent,
            aisop=aisop,
            status=STATUS_PENDING,
            reply_mode=reply_mode if reply_mode in (REPLY_MODE_NONE, REPLY_MODE_CALLBACK) else REPLY_MODE_NONE,
            parent_id=parent_id,
            depth=effective_depth,
            origin_channel=origin_channel,
            origin_user=origin_user,
            otel_headers=trace_carrier,
            created_at=_utc_now_iso(),
        )
        # B2 audit fix: persist BEFORE spawning the dispatch task, and
        # fail-fast if the DB write fails. Otherwise a disk-full or lock
        # error would leave a phantom in-memory task with no DB record.
        reservation = self._reserve_send(entry.id)
        try:
            admission = None
            if self._store:
                async def save():
                    nonlocal admission
                    admission = await self._safe_save(entry)
                try:
                    # Keep this ID reserved until a cancelled save worker has
                    # actually settled. Cancellation is not a rollback claim.
                    await self._drain_claim_write(save())
                except sqlite3.IntegrityError:
                    raise ValueError(
                        f"{ERR_DUPLICATE_MESSAGE_ID}: message_id already exists"
                    ) from None
            try:
                spawned = self._spawn_dispatch(entry, admission_token=admission)
            except Exception:
                if self._store:
                    winner, changed = await self._settle_unstarted(entry, admission, 'dispatch_not_started')
                    if not changed:
                        return self._admission_result(entry, winner)
                raise
            if not spawned:
                with self._state_lock:
                    closed = self._closed
                if self._store:
                    winner, changed = await self._settle_unstarted(
                        entry, admission, 'service_closed' if closed else 'dispatch_not_started',
                    )
                    if not changed:
                        return self._admission_result(entry, winner)
                if closed:
                    raise ValueError(f"{ERR_SERVICE_CLOSED}: service is shutting down")
                raise ValueError(f"{ERR_DUPLICATE_MESSAGE_ID}: message_id already in flight")

            self._emit("agent.message.sent", {
                "message_id": entry.id,
                "from_agent": entry.from_agent,
                "to_agent": entry.to_agent,
                "parent_id": entry.parent_id,
                "depth": entry.depth,
                "reply_mode": entry.reply_mode,
            })

            return {
                "message_id": entry.id,
                "status": entry.status,
                "depth": entry.depth,
            }
        finally:
            with self._state_lock:
                current = self._send_reservations.get(entry.id)
                if current is not None and current[1] is reservation:
                    self._send_reservations.pop(entry.id)

    def _reserve_send(self, entry_id):
        with self._state_lock:
            if self._closed:
                raise ValueError(f"{ERR_SERVICE_CLOSED}: service is shutting down")
            task = self._tasks.get(entry_id)
            if entry_id in self._send_reservations or task is not None and not task.done():
                raise ValueError(f"{ERR_DUPLICATE_MESSAGE_ID}: message_id already in flight")
            reservation = object()
            self._send_reservations[entry_id] = (asyncio.current_task(), reservation)
            return reservation

    @staticmethod
    def _admission_result(entry, winner):
        return {"message_id": entry.id, "status": winner.status if winner else "unknown",
                "depth": winner.depth if winner else entry.depth}

    async def _settle_unstarted(self, entry, admission, error):
        result = None
        async def settle():
            nonlocal result
            result = await self._retry_db_write_async(
                lambda current: self._store.cancel_pending_admission(current, admission, error=error),
                entry, label='unstarted-send',
            )
        await self._drain_claim_write(settle())
        return result

    def list(
        self,
        status: str | None = None,
        from_agent: str | None = None,
        to_agent: str | None = None,
        parent_id: str | None = None,
        limit: int = 100,
        **_kwargs: Any,
    ) -> ListResult:
        """List messages, sorted by created_at DESC. Returns {entries, count}."""
        if not self._store:
            return {"entries": [], "count": 0}
        entries = self._store.list_entries(
            status=status,
            from_agent=from_agent,
            to_agent=to_agent,
            parent_id=parent_id,
            limit=limit,
        )
        return {
            "entries": [_entry_to_dict(e) for e in entries],
            "count": len(entries),
        }

    def get(self, id: str, **_kwargs: Any) -> dict:
        """Get a single message entry as dict."""
        if not self._store:
            return {}
        entry = self._store.get_entry(id)
        if not entry:
            return {}
        return _entry_to_dict(entry)

    def get_health(self) -> dict[str, int | str]:
        """Return a thread-safe operational snapshot for health endpoints."""
        store = self._store
        if store is None:
            return {"status": "no_store"}
        with self._state_lock:
            in_flight = sum(1 for task in self._tasks.values() if not task.done())
            pending_terminal = len(self._pending_terminal_writes)
            claim_failures = len(self._claim_failures)
            overflow = self._terminal_persistence_overflow
            restore_pending = int(self._closed and (self._restore_lease_owned or self._restore_lease_pending))
            degraded = bool(pending_terminal or claim_failures or overflow or self._claim_failure_overflow or restore_pending)
            has_failures = bool(self._persistence_failures)
        health = {
            "status": "degraded" if degraded else "ok",
            **store.status_counts(),
            "in_flight_tasks": in_flight,
        }
        # Preserve the original healthy response; failure diagnostics are additive.
        if degraded or has_failures:
            health.update(pending_terminal_writes=pending_terminal, claim_persistence_failures=claim_failures,
                          claim_persistence_overflow=self._claim_failure_overflow, terminal_persistence_overflow=overflow)
        if restore_pending:
            health['restore_lease_pending'] = restore_pending
        return health

    async def cancel(self, id: str, **_kwargs: Any) -> CancelResult:
        """Best-effort cancel a pending or in-flight message.

        Behavior (B2 audit fix — deterministic completion):
        - If status is already terminal (delivered/failed/cancelled), returns
          current status (idempotent).
        - If task exists in _tasks (in-flight), task.cancel() is called and
          the call **awaits** the task's CancelledError-handler + finally
          block so the returned status reflects what's actually in the DB.
        - If no in-flight task, atomically cancels only a still-nonterminal
          row. A terminal writer that already committed keeps its facts.
        - Known terminal facts awaiting reconciliation are not recast as a
          cancelled receiver; report persistence pending until reconciled.

        Returns the status from the DB after the operation completes.
        """
        if not self._store:
            return {"entry_id": id, "status": "unknown", "error": "no store"}

        entry = await asyncio.to_thread(self._store.get_entry, id)
        if not entry:
            return {"entry_id": id, "status": "unknown", "error": "not found"}

        if entry.status in (STATUS_DELIVERED, STATUS_FAILED, STATUS_CANCELLED):
            return {"entry_id": id, "status": entry.status}

        with self._state_lock:
            task = self._tasks.get(id)
            pending_terminal = self._pending_terminal_writes.get(id)
        if task and not task.done():
            self._cancel_task(task)
            # Wait for _dispatch's CancelledError handler + finally block to
            # persist status='cancelled' to the store before we return.
            #
            # R1 audit fix (v1.5.1): only swallow CancelledError. Real
            # exceptions in _dispatch (e.g. bug in _emit) MUST propagate so
            # they get logged/raised rather than silently lost. _dispatch's
            # own try/except/finally handles its known failure modes; any
            # exception escaping that is genuinely unexpected.
            try:
                await self._await_task_completion(task)
            except Exception as exc:
                logger.error(
                    "Unexpected error from cancelled dispatch %s: %s",
                    id,
                    public_exception_summary(exc),
                )
                # do not re-raise — caller asked to cancel, status is in DB
        elif not task:
            if pending_terminal is not None:
                # The receiver already ended. Preserve its bounded outcome
                # facts; the existing reconciler owns their eventual write.
                final = await asyncio.to_thread(self._store.get_entry, id)
                if final is not None and final.status in (STATUS_DELIVERED, STATUS_FAILED, STATUS_CANCELLED):
                    return {"entry_id": id, "status": final.status}
                return {"entry_id": id, "status": final.status if final else "unknown",
                        "error": "terminal outcome persistence pending"}

            final = None

            async def transition():
                nonlocal final
                final = await self._retry_db_write_async(self._store.cancel_entry, id, label="cancel")

            # Cancellation of this caller must not abandon a worker that may
            # still commit. Drain it without retrying or dispatching a receiver.
            await self._drain_claim_write(transition())
            if final is None:
                return {"entry_id": id, "status": "unknown", "error": "not found"}
            return {"entry_id": id, "status": final.status}

        # Re-read from store to return the actual final status
        final = await asyncio.to_thread(self._store.get_entry, id)
        return {
            "entry_id": id,
            "status": final.status if final else STATUS_CANCELLED,
        }

    async def restore(self) -> int:
        """Re-spawn dispatch tasks for status='pending' entries on restart.

        status='processing' entries are treated as crashed and marked failed.
        Returns the pending count admitted to owned dispatch/batch orchestration,
        or zero if shutdown wins before that admission. A batch's receiver calls
        may still be pending when this method returns.

        IDEMPOTENT (B1 audit fix): If called twice (e.g. FastAPI startup hook
        firing more than once during dev hot-reload), the second call is a
        no-op. To force re-restore (e.g. after manual DB edits), reset
        ``_restore_done = False`` first.

        MULTI-PROCESS LOCK (B1.1 audit fix, v1.8): uses an advisory SQLite
        lock row so only one process actually runs the respawn even when
        the service is started under multiple uvicorn workers. Other
        processes return 0 immediately. Expired locks are reclaimed only when
        their recorded local process is no longer alive.

        ASYNC (R1.1 audit fix, v1.8): now async because _safe_update awaits
        on retry backoff. Callers must use ``await message_service.restore()``.
        """
        with self._state_lock:
            if self._closed:
                logger.debug("restore() ignored because the service is closed")
                return 0
            if not self._store:
                return 0
            if self._restore_admission is not None and not self._restore_admission.done():
                logger.debug("restore() admission is already running")
                return 0
            if self._restore_task is not None and not self._restore_task.done():
                logger.debug("restore() batch orchestration is already running")
                return 0
            if self._restore_done:
                logger.debug("restore() already ran; skipping (idempotent guard)")
                return 0
            # Own the whole operation before its first await. Tracking the
            # caller's Task would also capture unrelated work after restore().
            batch_gate = asyncio.Event()
            self._restore_batch_gate = batch_gate
            admission = asyncio.create_task(self._restore_admitted())
            self._restore_admission = admission

        try:
            return await self._settle_owned_task(admission, cancel_on_caller=True)
        finally:
            # Preserve restore's handoff: a registered batch coordinator may
            # begin after this public invocation returns, not while it joins
            # the admitted lease worker. Shutdown can cancel it while waiting.
            batch_gate.set()
            with self._state_lock:
                if self._restore_batch_gate is batch_gate:
                    self._restore_batch_gate = None
                if admission.done() and self._restore_admission is admission:
                    self._restore_admission = None

    async def _restore_admitted(self) -> int:
        """Acquire and publish restoration under shutdown-visible ownership."""
        retain_lease = False
        try:
            if not await self._try_acquire_restore_lock():
                logger.info("restore(): another process holds the restore lock; skipping")
                return 0
            with self._state_lock:
                self._restore_done = True
                if self._closed:
                    return 0
            count = await self._restore_owned_entries()
            retain_lease = True
            return count
        except asyncio.CancelledError:
            with self._state_lock:
                closed = self._closed
            if closed:
                return 0
            raise
        finally:
            if (self._restore_lease_owned and not retain_lease) or self._restore_lease_pending:
                try:
                    await self._release_owned_restore_lease()
                except Exception as exc:
                    # Keep _restore_done true on failure so close can retry the
                    # release; never pretend an unconfirmed lease was released.
                    logger.warning("Failed to release restore lock after restore error: %s",
                                   public_exception_summary(exc))

    async def _release_owned_restore_lease(self) -> None:
        """Observe the actual lease-release worker despite repeated cancellation."""
        release = asyncio.create_task(asyncio.to_thread(self._store.release_restore_lock_owned, self._execution_owner))
        while not release.done():
            try:
                await asyncio.shield(release)
            except asyncio.CancelledError:
                continue
        release.result()
        with self._state_lock:
            self._restore_done = False
            self._restore_lease_owned = False
            self._restore_lease_pending = False

    async def _try_acquire_restore_lock(self) -> bool:
        """Acquire the restore lease without leaking it on cancellation.

        Cancelling ``asyncio.to_thread()`` does not stop its worker. If that
        worker later acquired the SQLite lease after ``restore()`` had exited,
        no code remained to release it. Shield the worker, observe its final
        result, and release a late acquisition before propagating cancellation.
        """
        if self._store is None:
            raise RuntimeError("message store is required for restore")
        with self._state_lock:
            allow_existing = self._restore_lease_owned
            self._restore_lease_pending = True
        operation = asyncio.to_thread(self._store.try_acquire_restore_lock_owned,
            self._execution_owner, allow_existing=allow_existing)
        try:
            acquire_task = asyncio.create_task(operation)
        except BaseException:
            operation.close()
            raise
        cancellation = None
        while not acquire_task.done():
            try:
                await asyncio.shield(acquire_task)
            except asyncio.CancelledError as exc:
                cancellation = cancellation or exc
            except Exception:
                break
        try:
            acquired = acquire_task.result()
        except Exception as exc:
            if cancellation is not None:
                raise cancellation from exc
            raise
        if acquired is True:
            with self._state_lock:
                self._restore_lease_owned = True
                self._restore_lease_pending = False
        if cancellation is not None:
            raise cancellation
        return acquired is True

    async def _restore_owned_entries(self) -> int:
        """Recover persisted entries after this process acquires the lease."""
        if self._store is None:
            raise RuntimeError("message store is required for restore")

        # Mark crashed processing entries as failed
        crashed = await asyncio.to_thread(
            self._store.list_entries,
            status=STATUS_PROCESSING,
            limit=self.RESTORE_LIST_LIMIT,
        )
        recovered = 0
        for entry in crashed:
            admission = self._store.snapshot_admission(crashed, entry)
            recovery_result = None

            async def settle_recovery(entry=entry, admission=admission):
                nonlocal recovery_result
                recovery_result = await self._retry_db_write_async(
                    lambda current: self._store.recover_processing(current, admission), entry, label="recovery",
                )

            await self._drain_claim_write(settle_recovery())
            _current, changed = recovery_result
            recovered += int(changed)
        if recovered:
            logger.warning(
                "Marked %d processing message(s) as failed (crash recovery)",
                recovered,
            )

        # Re-spawn pending entries
        pending = await asyncio.to_thread(
            self._store.list_entries,
            status=STATUS_PENDING,
            limit=self.RESTORE_LIST_LIMIT,
        )
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.warning("restore() called outside event loop; skipping respawn")
            return 0

        # A2 audit fix: spawn in batches with a tiny yield between them so
        # we don't flood the event loop with thousands of simultaneous
        # create_task() calls. The yield (asyncio.sleep) lets other tasks
        # (e.g. server startup, runner init) make progress.
        if pending and len(pending) > self.RESTORE_BATCH_SIZE:
            logger.info(
                "Restoring %d pending message(s) in batches of %d",
                len(pending), self.RESTORE_BATCH_SIZE,
            )
            with self._state_lock:
                if self._closed:
                    return 0
                task = loop.create_task(self._spawn_restore_batches(
                    pending, admission_gate=self._restore_batch_gate,
                ))
                self._restore_task = task
            task.add_done_callback(self._restore_batches_done)
            return len(pending)
        else:
            spawned = 0
            for entry in pending:
                if self._spawn_dispatch(entry, admission_token=self._store.snapshot_admission(pending, entry)):
                    spawned += 1
            if spawned:
                logger.info("Restored %d pending message dispatch(es)", spawned)
            return spawned

    async def _spawn_restore_batches(
        self, pending: list[AgentMessageEntry], *, admission_gate: asyncio.Event | None = None,
    ) -> None:
        """Spawn restore tasks in size-bounded batches with yields between."""
        if admission_gate is not None:
            await admission_gate.wait()
        spawned = 0
        for start in range(0, len(pending), self.RESTORE_BATCH_SIZE):
            if self._is_closed():
                break
            for entry in pending[start:start + self.RESTORE_BATCH_SIZE]:
                if self._is_closed():
                    break
                if self._spawn_dispatch(entry, admission_token=self._store.snapshot_admission(pending, entry)):
                    spawned += 1
            if start + self.RESTORE_BATCH_SIZE < len(pending):
                await asyncio.sleep(self.RESTORE_BATCH_DELAY)
        logger.info(
            "Finished restoring %d/%d pending message(s)", spawned, len(pending),
        )

    def _restore_batches_done(self, task: asyncio.Task[None]) -> None:
        """Clear and observe the tracked restore coordinator."""
        with self._state_lock:
            if self._restore_task is task:
                self._restore_task = None
        if task.cancelled():
            return
        try:
            task.result()
        except Exception as exc:
            logger.error(
                "Pending-message restore coordinator failed: %s",
                public_exception_summary(exc),
            )

    def _dispatch_done(
        self,
        entry_id: str,
        task: asyncio.Task[None],
    ) -> None:
        """Remove and observe a completed dispatch task."""
        with self._state_lock:
            if self._tasks.get(entry_id) is task:
                self._tasks.pop(entry_id, None)
        if task.cancelled():
            return
        try:
            task.result()
        except Exception as exc:
            logger.error(
                "Unexpected dispatch task failure for %s: %s",
                entry_id,
                public_exception_summary(exc),
            )

    def _spawn_dispatch(self, entry: AgentMessageEntry, *, admission_token: str | None = None) -> bool:
        """Create + track a dispatch task for a single entry.

        A2.1 audit fix (v1.8): use ``get_running_loop()`` rather than the
        deprecated ``get_event_loop()`` (deprecated in Python 3.12+).
        """
        loop = asyncio.get_running_loop()
        with self._state_lock:
            if self._closed:
                return False
            reserved = self._send_reservations.get(entry.id)
            if reserved is not None and reserved[0] is not asyncio.current_task():
                return False
            existing = self._tasks.get(entry.id)
            if existing is not None and not existing.done():
                return False
            operation = self._dispatch(entry, admission_token=admission_token)
            try:
                task = loop.create_task(operation)
            except BaseException:
                operation.close()
                raise
            self._tasks[entry.id] = task
        task.add_done_callback(
            lambda completed, eid=entry.id: self._dispatch_done(eid, completed)
        )
        return True

    def reset_restore_guard(self) -> None:
        """Allow restore() to run again on the next call.

        N2 audit fix (v1.5.1): operations / tests sometimes need to force a
        re-restore after manual DB edits or resetting test state. Without this
        the only way was to construct a new service instance.
        """
        with self._state_lock:
            if not self._closed:
                self._restore_done = False

    def cleanup(self) -> int:
        """Delete terminal-status messages older than RETENTION_DAYS days.

        Pending / processing entries are NEVER deleted (audit safety).
        Returns count deleted. Intended to be invoked by cron daily.

        B audit fix (v1.9): synchronous because it has no awaits inside.
        Cron framework accepts both sync and async callables. If you need
        to invoke this from an async context, no `await` is needed.
        """
        if not self._store:
            return 0
        cutoff_dt = datetime.now(timezone.utc) - timedelta(days=self.RETENTION_DAYS)
        cutoff_iso = cutoff_dt.isoformat()
        deleted = self._store.delete_terminal_before(cutoff_iso)
        if deleted:
            logger.info(
                "Cleaned up %d agent_message entries older than %s",
                deleted, cutoff_iso,
            )
        return deleted

    async def close(self, timeout: float = 5.0) -> None:
        """Graceful shutdown across every loop that owns a dispatch task.

        A audit fix (v1.9): release the multi-process restore lock so a
        subsequent restart in the same process (or another worker) can
        reclaim it immediately rather than waiting for the 10-min stale
        timer. Best-effort — failure to release is logged but not raised
        because the stale-lock reclaim path will recover anyway.
        """
        with self._state_lock:
            close_task = self._close_task
            if close_task is None or close_task.done():
                close_task = asyncio.create_task(
                    self._close_impl(timeout),
                    name="agent-message-service-close",
                )
                self._close_task = close_task
        try:
            await self._settle_owned_task(close_task, cancel_on_caller=False)
        finally:
            with self._state_lock:
                if close_task.done() and self._close_task is close_task:
                    self._close_task = None

    async def _settle_owned_task(self, task: asyncio.Task, *, cancel_on_caller: bool):
        """Join an owned operation on either loop without abandoning its worker."""
        completion = asyncio.create_task(self._await_task_completion(task))
        cancellation: asyncio.CancelledError | None = None
        while not completion.done():
            try:
                await asyncio.shield(completion)
            except asyncio.CancelledError as exc:
                if cancellation is None:
                    cancellation = exc
                if cancel_on_caller and not task.cancelling():
                    self._cancel_task(task)
        completion.result()
        if not task.done():
            raise RuntimeError("Message lifecycle owner loop stopped before its operation settled")
        if cancellation is not None:
            raise cancellation
        if cancel_on_caller and task.cancelled():
            with self._state_lock:
                if self._closed:
                    # Shutdown can cancel admission before its coroutine body
                    # gets its first turn; there is no lease/work to retain.
                    return 0
        return task.result()

    async def _close_impl(self, timeout: float) -> None:
        """Perform the cancellation-resistant shutdown transaction."""
        with self._state_lock:
            self._closed = True
            admission = self._restore_admission
        if admission is not None and not admission.done():
            if not admission.cancelling():
                self._cancel_task(admission)
            await self._await_task_completion(admission)
            if not admission.done():
                raise RuntimeError("Message restore owner loop stopped before shutdown settled")
        with self._state_lock:
            if self._restore_admission is admission:
                self._restore_admission = None
            restore_task = self._restore_task
        if restore_task is not None and not restore_task.done():
            self._cancel_task(restore_task)
            await self._await_task_completion(restore_task)
        with self._state_lock:
            if self._restore_task is restore_task:
                self._restore_task = None

        with self._state_lock:
            tasks = list(self._tasks.values())
        if tasks:
            completion = asyncio.gather(
                *(self._await_task_completion(task) for task in tasks),
                return_exceptions=True,
            )
            try:
                await asyncio.wait_for(
                    asyncio.shield(completion),
                    timeout=timeout,
                )
            except asyncio.TimeoutError:
                for task in tasks:
                    self._cancel_task(task)
                # let CancelledError handlers in _dispatch run
                await completion
                logger.warning(
                    "close(): %d task(s) cancelled after %ss timeout",
                    sum(1 for task in tasks if task.cancelled()),
                    timeout,
                )
        with self._state_lock:
            unsettled = False
            for entry_id, task in list(self._tasks.items()):
                if task.done():
                    self._tasks.pop(entry_id, None)
                else:
                    unsettled = True
        if unsettled:
            # A stopped (not closed) foreign loop can resume its receiver.
            # Do not retire ownership or release the recovery lease on a
            # false assumption that absence of loop progress means completion.
            raise RuntimeError("Message dispatch owner loop stopped before receiver settlement")

        # A retry here writes only a known terminal patch, never the receiver.
        await self.reconcile_terminal_statuses()
        if self._store:
            # All this owner's iterators/tasks/finalizers are settled. Leave
            # unconfirmed terminal rows recoverable, without touching another
            # Service's claim or altering any message body/status here.
            await self._drain_claim_write(self._retry_db_write_async(
                self._store.retire_owner_claims, self._execution_owner, label="execution-retire",
            ))

        # Release multi-process restore lock if we hold it
        with self._state_lock:
            release_needed = self._restore_lease_owned or self._restore_lease_pending
        if self._store and release_needed:
            try:
                await self._release_owned_restore_lease()
            except Exception as exc:
                logger.warning(
                    "Failed to release restore lock during close: %s",
                    public_exception_summary(exc),
                )

    def _is_closed(self) -> bool:
        with self._state_lock:
            return self._closed

    @staticmethod
    def _cancel_task(task: asyncio.Task) -> None:
        """Cancel a task on its owner loop, including cross-thread callers."""
        if task.done():
            return
        owner_loop = task.get_loop()
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        if owner_loop is current_loop:
            task.cancel()
        elif not owner_loop.is_closed() and owner_loop.is_running():
            owner_loop.call_soon_threadsafe(task.cancel)

    @staticmethod
    async def _await_task_completion(task: asyncio.Task) -> None:
        """Await a task without attaching a Future to the wrong event loop."""
        if task.done():
            return
        current_loop = asyncio.get_running_loop()
        owner_loop = task.get_loop()
        if owner_loop is current_loop:
            await asyncio.gather(task, return_exceptions=True)
            return
        if owner_loop.is_closed() or not owner_loop.is_running():
            return

        async def wait_on_owner() -> None:
            await asyncio.gather(task, return_exceptions=True)

        cross_loop_future = asyncio.run_coroutine_threadsafe(
            wait_on_owner(),
            owner_loop,
        )
        try:
            await asyncio.wrap_future(cross_loop_future)
        except asyncio.CancelledError:
            cross_loop_future.cancel()
            raise

    # ------------------------------------------------------------------
    # Internal — dispatch + callback
    # ------------------------------------------------------------------

    async def _dispatch(self, entry: AgentMessageEntry, *, admission_token: str | None = None) -> None:
        """Run one dispatch under its persisted distributed-trace context."""
        trace_token = attach_trace_carrier(entry.otel_headers)
        try:
            await self._dispatch_attached(entry, admission_token=admission_token)
        finally:
            detach_trace_carrier(trace_token)

    @asynccontextmanager
    async def _receiver_stream(self, agent, message, context):
        iterator = self._runner_factory(agent, message, context)
        try:
            yield iterator
        finally:
            close = getattr(iterator, 'aclose', None)
            if callable(close):
                closing = asyncio.ensure_future(close())
                while not closing.done():
                    try:
                        await asyncio.shield(closing)
                    except asyncio.CancelledError:
                        continue
                closing.result()

    async def _retire_execution(self, entry, admission, claim):
        """Retire only after receiver iteration and terminal handling settled."""
        task = asyncio.create_task(self._retry_db_write_async(
            lambda current: self._store.retire_execution_claim(
                current, admission, self._execution_owner, claim,
            ), entry, label="execution-retire",
        ))
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        try:
            task.result()
        except Exception as exc:
            # The durable claim remains live and recoverers fail closed. The
            # post-drain close path can retry this owner's metadata retirement.
            logger.warning("Message execution retirement failed: %s", public_exception_summary(exc))

    async def _dispatch_attached(self, entry: AgentMessageEntry, *, admission_token: str | None = None) -> None:
        """Background task: feed AISOP to runner_factory, persist result, fire event.

        See class docstring "EVENT INTERFACE CONTRACT" for the expected
        shape of the events that ``runner_factory`` yields.
        """
        result_text = ""
        outcome = RunnerOutcomeCollector()
        claimed = self._store is None
        claim_rejected = False
        claim_token = uuid.uuid4().hex
        if self._store:
            with self._state_lock:
                self._terminal_contexts[entry.id] = (
                    self._store.request_identity(entry), admission_token, self._execution_owner, claim_token,
                )
        try:
            # Keep the initial persistence inside the cancellation/error
            # boundary. Cancellation during a locked database write must still
            # drive the entry to a terminal state in ``finally``.
            entry.status = STATUS_PROCESSING
            if self._store:
                async def acknowledge_claim():
                    nonlocal claimed
                    result = await self._retry_db_write_async(
                        lambda _id: self._store.claim_entry_owned(
                            entry, admission_token, self._execution_owner, claim_token,
                        ), entry.id, label="claim",
                    )
                    claimed = result is True

                await self._drain_claim_write(acknowledge_claim())
                if not claimed:
                    # A concurrent cancel/claim won. This dispatch owns no row
                    # transition and must not overwrite its durable outcome.
                    claim_rejected = True
                    return
                with self._state_lock:
                    self._claim_failures.discard(entry.id)

            if not self._runner_factory:
                raise RuntimeError("no runner_factory configured")

            message = json.dumps(entry.aisop, ensure_ascii=False)
            context = {
                "type": "message",
                "entry_id": entry.id,
                "from_agent": entry.from_agent,
                "to_agent": entry.to_agent,
                "origin_channel": entry.origin_channel or "internal",
                "origin_user": entry.origin_user,
                "parent_id": entry.parent_id,
                "depth": entry.depth,
                "reply_mode": entry.reply_mode,
            }

            # A3 audit fix: stream-truncate during accumulation rather than
            # joining a possibly-huge buffer first. We only need the first
            # RESULT_MAX_CHARS chars; once we have them, ignore the tail.
            saw_final_response = False
            async with self._receiver_stream(entry.to_agent, message, context) as receiver:
                async for event in receiver:
                    outcome.observe(event)
                    if not (
                        hasattr(event, "is_final_response")
                        and event.is_final_response()
                        and getattr(event, "content", None)
                    ):
                        continue
                    saw_final_response = True
                    if len(result_text) >= self.RESULT_MAX_CHARS:
                        continue  # already at cap; skip further accumulation
                    parts = getattr(event.content, "parts", []) or []
                    for p in parts:
                        txt = getattr(p, "text", None)
                        # doc 293: message channel only - reasoning is not a result.
                        if not txt or getattr(p, "thought", None) is True:
                            continue
                        if result_text:
                            result_text += " "
                        remaining = self.RESULT_MAX_CHARS - len(result_text)
                        result_text += txt[:remaining]
                        if len(result_text) >= self.RESULT_MAX_CHARS:
                            break

            # B3 audit fix: empty result + no final response = receiver was
            # silent (e.g. unknown agent → runner_factory yielded nothing).
            # That is a delivery failure, not a successful empty delivery.
            outcome.raise_for_error()
            if not saw_final_response and not result_text:
                raise RuntimeError(
                    f"no response from receiver '{entry.to_agent}' "
                    "(agent may be unregistered or runner produced no events)"
                )

            entry.status = STATUS_DELIVERED
            entry.result = result_text or None
            entry.error = None

        except asyncio.CancelledError:
            entry.status = STATUS_CANCELLED
            entry.error = "cancelled"
            logger.info("Message %s dispatch cancelled", entry.id)
            raise  # propagate so the task is marked cancelled at the asyncio level

        except Exception as exc:
            entry.status = STATUS_FAILED
            error_summary = (outcome.failure.summary if outcome.failure is not None else
                             exc.summary if isinstance(exc, RunnerOutcomeError) else public_exception_summary(exc))
            entry.error = error_summary[:self.ERROR_MAX_CHARS]
            logger.error("Message %s dispatch failed: %s", entry.id, error_summary)

        finally:
            entry.delivered_at = _utc_now_iso()
            confirmed = False
            try:
                if not claimed:
                    if not claim_rejected:
                        self._record_persistence_failure(entry, "claim", receiver_started=False)
                else:
                    confirmed = True
                    if self._store:
                        terminal = TerminalMessageUpdate(entry.id, entry.status, entry.delivered_at,
                            (entry.result[:self.RESULT_MAX_CHARS] if entry.result else None),
                            (entry.error[:self.ERROR_MAX_CHARS] if entry.error else None))
                        confirmed = await self._persist_terminal_status(terminal)
                        if not confirmed:
                            with self._state_lock:
                                if (entry.id in self._pending_terminal_writes
                                        or len(self._pending_terminal_writes) < self.MAX_PENDING_TERMINAL_WRITES):
                                    self._pending_terminal_writes[entry.id] = terminal
                                else:
                                    self._terminal_persistence_overflow += 1
                            self._record_persistence_failure(entry, "terminal", receiver_started=True)
                    if confirmed:
                        await self._publish_terminal(entry)
            finally:
                if self._store and (not claimed or confirmed):
                    await self._retire_execution(entry, admission_token, claim_token)
                with self._state_lock:
                    if entry.id not in self._pending_terminal_writes:
                        self._terminal_contexts.pop(entry.id, None)

    async def _publish_terminal(self, entry: AgentMessageEntry) -> None:
        """Notify/callback only after the exact terminal write is confirmed."""
        event_type = (
            "agent.message.delivered"
            if entry.status == STATUS_DELIVERED
            else "agent.message.failed"
        )
        self._emit(event_type, {
            "message_id": entry.id,
            "parent_id": entry.parent_id,
            "from_agent": entry.from_agent,
            "to_agent": entry.to_agent,
            "status": entry.status,
            "result": entry.result,
            "error": entry.error,
        })

        # Persistent callback: only on non-cancelled
        # so cancel() doesn't trigger a callback storm.
        if (
            entry.reply_mode == REPLY_MODE_CALLBACK
            and entry.status in (STATUS_DELIVERED, STATUS_FAILED)
            and not self._is_closed()
        ):
            try:
                callback_aisop = self._build_callback_aisop(entry)
                # B3 audit fix: defensive size guard in case future
                # _build_callback_aisop changes inflate the payload.
                # In practice this is well below 100KB (~2KB typical).
                cb_size = len(json.dumps(callback_aisop, ensure_ascii=False).encode("utf-8"))
                if cb_size > self.MAX_AISOP_BYTES:
                    logger.warning(
                        "Callback for %s skipped: callback aisop %d bytes > limit %d",
                        entry.id, cb_size, self.MAX_AISOP_BYTES,
                    )
                else:
                    await self.send(
                        to_agent=entry.from_agent,
                        from_agent=entry.to_agent,
                        aisop=callback_aisop,
                        reply_mode=REPLY_MODE_NONE,  # callback never triggers another callback
                        parent_id=entry.id,
                        depth=entry.depth + 1,
                        origin_channel=entry.origin_channel,
                        origin_user=entry.origin_user,
                        otel_headers=entry.otel_headers,
                    )
            except ValueError as exc:
                # Callback admission failures are logged without rewriting
                # the already-terminal parent message.
                logger.warning(
                    "Callback for %s rejected: %s",
                    entry.id,
                    public_exception_summary(exc),
                )

    def _record_persistence_failure(self, entry: AgentMessageEntry, stage: str, *, receiver_started: bool) -> None:
        fact = {"message_id": entry.id, "stage": stage, "terminal_status": entry.status,
                "persistence_confirmed": False, "receiver_started": receiver_started,
                "error_code": "MESSAGE_PERSISTENCE_UNCONFIRMED"}
        with self._state_lock:
            if stage == "claim" and entry.id not in self._claim_failures:
                if len(self._claim_failures) < self.MAX_PERSISTENCE_FAILURE_FACTS:
                    self._claim_failures.add(entry.id)
                else:
                    self._claim_failure_overflow += 1
            self._persistence_failures.append(fact)
        self._emit("agent.message.persistence_failed", fact)

    async def reconcile_terminal_statuses(self) -> int:
        """Retry bounded terminal writes only. Never dispatch or replay a receiver."""
        if self._store is None:
            return 0
        with self._state_lock:
            pending = list(self._pending_terminal_writes.items())
        reconciled = 0
        for entry_id, terminal in pending:
            if not await self._persist_terminal_status(terminal):
                continue
            try:
                with self._state_lock:
                    context = self._terminal_contexts.get(entry_id)
                entry = await asyncio.to_thread(
                    self._store.get_entry_owned if context else self._store.get_entry,
                    *([entry_id, context] if context else [entry_id]),
                )
            except Exception as exc:
                logger.error("Message reconciliation confirmation failed: %s", public_exception_summary(exc))
                continue
            if not terminal.matches(entry):
                continue
            with self._state_lock:
                if self._pending_terminal_writes.get(entry_id) is not terminal:
                    continue
                self._pending_terminal_writes.pop(entry_id)
                context = self._terminal_contexts.pop(entry_id, None)
            reconciled += 1
            if context:
                await self._retire_execution(entry, context[1], context[3])
            await self._publish_terminal(entry)
        return reconciled

    def _trace_senders(self, parent_id: str | None) -> set[str]:
        """Walk up parent chain via SQL store, collect from_agent only.

        NOTE: This was originally the Layer 3 loop detection, but the
        check was removed because it false-positives on legitimate callback
        patterns (A→B then B→A naturally puts A in the sender set). Kept as a
        diagnostic / observability utility — callers can use this to inspect
        the lineage of a chain without enforcing a policy.
        """
        senders: set[str] = set()
        if not self._store:
            return senders
        cur = parent_id
        steps = 0
        max_steps = self._max_depth + 2  # safety cap
        while cur and steps < max_steps:
            entry = self._store.get_entry(cur)
            if not entry:
                break
            senders.add(entry.from_agent)
            cur = entry.parent_id
            steps += 1
        return senders

    def _build_callback_aisop(self, msg: AgentMessageEntry) -> list:
        """Construct an AISOP payload that informs the original sender of completion."""
        return [
            {
                "role": "system",
                "content": {
                    "protocol": "AISOP V1.0.0",
                    "id": f"msg_callback.{msg.id}",
                    "describe": f"callback for {msg.id} from {msg.to_agent}",
                    "tools": [],
                    "system_prompt": "Process the callback result.",
                },
            },
            {
                "role": "user",
                "content": {
                    "instruction": "Execute aisop.main",
                    "aisop": {
                        "main": "graph TD; receive[receive callback] --> process[process result]; process --> endNode((End))",
                    },
                    "functions": {
                        "receive": {
                            "step1": f"You sent message {msg.id} to {msg.to_agent}.",
                            "step2": "Their response is in `result` (or `error` if it failed).",
                        },
                        "process": {
                            "step1": "Decide what to do with the result.",
                            "constraints": (
                                f"Result text: {(msg.result or msg.error or '(empty)')[:1000]}"
                            ),
                        },
                    },
                },
            },
        ]

    def _emit(self, event_type: str, data: dict) -> None:
        """Keep optional observer enqueue failures outside message ownership."""
        if not self._bus:
            return
        from ..bus.events import BusEvent

        try:
            self._bus.publish_background(
                BusEvent(
                    type=event_type,
                    data=data,
                    source="agent_message_service",
                )
            )
        except Exception as exc:
            logger.warning("Message observer notification %s was not queued: %s",
                           event_type, public_exception_summary(exc))

    # ------------------------------------------------------------------
    # SQLite write helpers with retry (B1 audit fix, v1.7)
    # ------------------------------------------------------------------

    async def _safe_save(self, entry: AgentMessageEntry) -> str:
        """``store.save_entry`` with retry on transient SQLite lock errors.

        R1.1 audit fix (v1.8): now async, uses ``await asyncio.sleep`` for
        backoff so we don't block the event loop for ~350ms on contention.

        Re-raises after exhausting attempts so the caller can fail loudly
        (e.g. the disk-full case is non-recoverable; B2 fix relies on this).
        """
        return await self._retry_db_write_async(
            self._store.save_entry, entry, label="save",
        )

    async def _safe_update(self, entry: AgentMessageEntry | TerminalMessageUpdate) -> bool:
        """``store.update_entry`` with retry on transient SQLite lock errors.

        On final failure inside ``_dispatch.finally``, log and continue —
        we cannot raise from finally without losing the original exception.
        """
        try:
            with self._state_lock:
                context = self._terminal_contexts.get(entry.id) if isinstance(entry, TerminalMessageUpdate) else None
            await self._retry_db_write_async(
                (lambda current: self._store.update_entry_owned(current, context))
                if context else self._store.update_entry, entry, label="update",
            )
            return True
        except Exception as exc:
            logger.error(
                "Failed to persist message %s status=%s after retries: %s",
                entry.id,
                entry.status,
                public_exception_summary(exc),
            )
            return False

    async def _persist_terminal_status(self, entry: TerminalMessageUpdate) -> bool:
        """Finish a dispatch's durable terminal write despite repeated cancel()."""
        async def confirm():
            if await self._safe_update(entry) is True:
                return True
            # COMMIT may have succeeded before its acknowledgement was lost.
            # Confirm only the exact terminal facts, without invoking Runner.
            try:
                with self._state_lock:
                    context = self._terminal_contexts.get(entry.id)
                stored = await asyncio.to_thread(
                    self._store.get_entry_owned if context else self._store.get_entry,
                    *([entry.id, context] if context else [entry.id]),
                )
            except Exception as exc:
                logger.error("Message terminal confirmation failed: %s", public_exception_summary(exc))
                return False
            return entry.matches(stored)

        update_task = asyncio.create_task(confirm())
        while not update_task.done():
            try:
                await asyncio.shield(update_task)
            except asyncio.CancelledError:
                continue
        return update_task.result()

    @staticmethod
    async def _drain_claim_write(operation) -> None:
        """Cancellation must observe the completed DB worker before finalizing."""
        try:
            task = asyncio.create_task(operation)
        except BaseException:
            operation.close()
            raise
        cancellation = None
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError as exc:
                cancellation = cancellation or exc
            except Exception:
                break
        try:
            task.result()
        except Exception as exc:
            if cancellation is not None:
                raise cancellation from exc
            raise
        if cancellation is not None:
            raise cancellation

    async def _retry_db_write_async(
        self, fn, entry: Any, *, label: str,
    ) -> Any:
        last_exc: Exception | None = None
        for attempt in range(self.SAVE_RETRY_ATTEMPTS):
            try:
                return await asyncio.to_thread(fn, entry)
            except sqlite3.OperationalError as exc:
                # "database is locked" / "database table is locked" are
                # the canonical transient errors that benefit from retry.
                msg = str(exc).lower()
                if "locked" not in msg and "busy" not in msg:
                    raise  # different operational error — fail loudly
                last_exc = exc
                delay = self.SAVE_RETRY_BASE_DELAY * (2 ** attempt)
                logger.warning(
                    "SQLite %s locked (attempt %d/%d); awaiting %.3fs",
                    label, attempt + 1, self.SAVE_RETRY_ATTEMPTS, delay,
                )
                await asyncio.sleep(delay)
        # Exhausted retries
        if last_exc:
            raise last_exc


# ---------------------------------------------------------------------------
# Module helpers
# ---------------------------------------------------------------------------

def _generate_msg_id() -> str:
    """Generate a collision-resistant message ID."""
    return f"msg_{uuid.uuid4().hex}"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _entry_to_dict(entry: AgentMessageEntry) -> dict:
    return {
        "id": entry.id,
        "from_agent": entry.from_agent,
        "to_agent": entry.to_agent,
        "aisop": entry.aisop,
        "status": entry.status,
        "reply_mode": entry.reply_mode,
        "parent_id": entry.parent_id,
        "depth": entry.depth,
        "origin_channel": entry.origin_channel,
        "origin_user": entry.origin_user,
        "created_at": entry.created_at,
        "delivered_at": entry.delivered_at,
        "result": entry.result,
        "error": entry.error,
    }
