"""SQLite-backed, byte-preserving Session run journal."""

from __future__ import annotations

import asyncio
import inspect
import ipaddress
import os
import socket
import sqlite3
import stat
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import math
from pathlib import Path
from typing import Any, TypeVar

from .models import (
    ACTIVE_RUN_STATUSES,
    ActiveRunError,
    FunctionalStatus,
    RunEventRecord,
    RunDeletionCapacityError,
    RunDeletionReconciliationPendingError,
    RunIntegrityError,
    RunJournalDeleteResult,
    RunNotFoundError,
    RunOwnershipError,
    RunRecord,
    RunStatus,
    SessionKey,
)
from .process_identity import process_identity as _process_identity
from .constants import DEFAULT_RUNTIME_STALE_SECONDS
from .deletion_receipt import (
    DeletionReservationIntent, RunDeletionReceipt, TERMINAL_PRUNE_MARKER, reservation_signature,
    session_key_hash, terminal_signature,
)


_T = TypeVar("_T")


@dataclass(frozen=True, slots=True)
class _ReceiptCleanupEnvelope:
    owner_instance_id: str
    candidates: tuple[RunDeletionReceipt, ...]


_ACTIVE_VALUES = tuple(status.value for status in ACTIVE_RUN_STATUSES)
_STATUS_VALUES = tuple(status.value for status in RunStatus)
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0", "::"})  # nosec B104: stored bind-host identity comparison, not a listener


async def _drain_reservation_call(awaitable, *, cancellation_first: bool = False):
    """Do not abandon a SQLite worker when its direct async caller is cancelled."""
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
        except Exception as exc:
            if cancelled and cancellation_first:
                raise asyncio.CancelledError from exc
            raise


def _is_local_host(host: str | None, local_host: str) -> bool:
    """True when a runtime instance row belongs to this machine, so its PID can be checked directly.

    register_instance stores the server's bind host (usually 127.0.0.1 or 0.0.0.0), not socket.gethostname(); comparing the two
    made every local owner look remote, so a killed local server was judged only by heartbeat age (04 series doc 135 §7 C2: a
    restart within the stale window could not re-enter the interrupted engine run - ActiveRunError)."""
    def normalized(value: str) -> str:
        return value.strip().casefold().removeprefix('[').removesuffix(']').rstrip('.')

    def address(value: str):
        try:
            parsed = ipaddress.ip_address(value.split('%', 1)[0])
            return getattr(parsed, 'ipv4_mapped', None) or parsed
        except ValueError:
            return None

    if not host:
        return False
    host, local_host = normalized(host), normalized(local_host)
    candidate = address(host)
    if (host == local_host or host in _LOOPBACK_HOSTS
            or candidate is not None and (candidate.is_loopback or candidate.is_unspecified)):
        return True
    try:
        canonical, aliases, ipv4 = socket.gethostbyname_ex(local_host)
        if host in {normalized(value) for value in (canonical, *aliases)}:
            return True
        if candidate is not None and candidate in {address(value) for value in ipv4}:
            return True
    except OSError:
        pass
    if candidate is None:
        return False
    try:
        # Only resolve our machine identity, never an arbitrary remote owner.
        # The old IPv4-only lookup missed legitimate IPv6-only bind addresses.
        return candidate in {
            address(row[4][0]) for row in socket.getaddrinfo(local_host, None, socket.AF_UNSPEC, socket.SOCK_STREAM)
        }
    except OSError:
        return False


def _pid_is_alive(pid: int) -> bool:
    """Return local PID liveness without signaling a process on Windows."""
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [
            wintypes.DWORD,
            wintypes.BOOL,
            wintypes.DWORD,
        ]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        process = kernel32.OpenProcess(0x1000, False, pid)
        if not process:
            # Access denied still proves that a process owns this PID.
            return ctypes.get_last_error() == 5
        try:
            exit_code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(process, ctypes.byref(exit_code)):
                # An inconclusive probe must not authorize destructive takeover.
                return True
            return exit_code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(process)

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        # Fail closed: duplicate delivery is worse than a retained conflict.
        return True
    return True


class SQLiteRunStore:
    """Serialize all journal access through one SQLite connection.

    The connection is guarded by a process-local lock and may be called from
    the Web loop and Telegram's private loop. Async callers never execute
    blocking SQLite work on their event loop.
    """

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        self._connection: sqlite3.Connection | None = None
        self._lock = threading.RLock()
        self._closed = False
        self._lifecycle_path: Path | None = None
        self._lifecycle_file_identity: tuple[int, int] | None = None
        self._deletion_receipt_limit = 10000
        self._deletion_reservation: ContextVar[str | None] = ContextVar("run_deletion_reservation", default=None)
        self._reservation_state_lock = threading.RLock()
        self._deletion_reservation_intents: dict[str, DeletionReservationIntent] = {}
        self._deletion_reservation_intent_limit = 10000
        self._receipt_cleanup: ContextVar[_ReceiptCleanupEnvelope | None] = ContextVar(
            "run_receipt_cleanup_candidates", default=None,
        )

    def lifecycle_lock_identity(self) -> tuple[object, Path | None]:
        """Identity of the opened DB, not a later interpretation of relative cwd.

        SQLite does not support independent WAL filenames for hardlink aliases.
        Fail closed on those aliases or replacement of the opened DB file.
        Callers initialize the store before requesting its lifecycle fence.
        """
        if self.db_path == ":memory:":
            return self, None
        path = self._lifecycle_path
        if path is None:
            raise RuntimeError("Run store must be initialized before lifecycle access")
        value = path.lstat()
        if (
            not stat.S_ISREG(value.st_mode)
            or getattr(value, "st_file_attributes", 0) & 0x400
            or value.st_nlink != 1
            or (value.st_dev, value.st_ino) != self._lifecycle_file_identity
        ):
            raise RuntimeError("Run journal file identity changed or has hardlink aliases")
        return os.path.normcase(str(path)), path

    async def initialize(self) -> None:
        await self._call(self._initialize_sync)

    async def close(self) -> None:
        await self._call(self._close_sync, allow_closed=True)

    async def register_instance(
        self,
        instance_id: str,
        *,
        pid: int,
        host: str,
        port: int | None,
        now: float | None = None,
    ) -> None:
        await self._call(
            self._register_instance_sync,
            instance_id,
            pid,
            host,
            port,
            now or time.time(),
        )

    async def heartbeat_instance(
        self,
        instance_id: str,
        *,
        now: float | None = None,
    ) -> None:
        await self._call(
            self._heartbeat_instance_sync,
            instance_id,
            now or time.time(),
        )

    def heartbeat_instance_blocking(
        self,
        instance_id: str,
        *,
        now: float | None = None,
    ) -> None:
        """Refresh a lease from the manager's dedicated heartbeat thread."""
        self._heartbeat_instance_sync(instance_id, now or time.time())

    async def stop_instance(
        self,
        instance_id: str,
        *,
        now: float | None = None,
    ) -> None:
        await self._call(
            self._stop_instance_sync,
            instance_id,
            now or time.time(),
        )

    async def recover_stale_runs(
        self,
        *,
        current_instance_id: str,
        stale_before: float,
        now: float | None = None,
    ) -> int:
        return await self._call(
            self._recover_stale_runs_sync,
            current_instance_id,
            stale_before,
            now or time.time(),
        )

    async def latest_session_runs(
        self,
        app_name: str,
        *,
        current_instance_id: str,
        stale_before: float,
    ) -> dict[str, dict[str, Any]]:
        """04 series doc 262 A2: the async twin of latest_session_runs_sync."""
        return await self._call(
            lambda: self.latest_session_runs_sync(
                app_name,
                current_instance_id=current_instance_id,
                stale_before=stale_before,
            )
        )

    async def interrupted_sessions(
        self,
        app_name: str,
        *,
        current_instance_id: str,
        stale_before: float,
    ) -> dict[str, dict[str, Any]]:
        """04 series doc 262 A2: the async twin of interrupted_sessions_sync."""
        return await self._call(
            lambda: self.interrupted_sessions_sync(
                app_name,
                current_instance_id=current_instance_id,
                stale_before=stale_before,
            )
        )

    async def create_run(
        self,
        *,
        run_id: str,
        key: SessionKey,
        source_channel: str,
        owner_instance_id: str,
        now: float | None = None,
        stale_before: float | None = None,
    ) -> RunRecord:
        return await self._call(
            self._create_run_sync,
            run_id,
            key,
            source_channel,
            owner_instance_id,
            now or time.time(),
            stale_before,
        )

    async def mark_running(
        self,
        run_id: str,
        *,
        owner_instance_id: str,
    ) -> RunRecord:
        return await self._call(
            self._mark_running_sync,
            run_id,
            owner_instance_id,
        )

    async def append_event(
        self,
        run_id: str,
        *,
        owner_instance_id: str,
        event_id: str,
        invocation_id: str,
        event_json: bytes,
        terminal_status: RunStatus | None = None,
        error_code: str | None = None,
        now: float | None = None,
    ) -> RunEventRecord:
        return await self._call(
            self._append_event_sync,
            run_id,
            owner_instance_id,
            event_id,
            invocation_id,
            event_json,
            terminal_status,
            error_code,
            now or time.time(),
        )

    async def finish_run(
        self,
        run_id: str,
        *,
        owner_instance_id: str,
        status: RunStatus,
        error_code: str | None = None,
        now: float | None = None,
    ) -> RunRecord:
        return await self._call(
            self._finish_run_sync,
            run_id,
            owner_instance_id,
            status,
            error_code,
            now or time.time(),
        )

    async def finalize_from_event(
        self,
        run_id: str,
        *,
        owner_instance_id: str,
        terminal_seq: int,
        canonical_event_id: str,
        status: RunStatus,
        error_code: str | None = None,
        functional_status: FunctionalStatus | None = None,
        functional_error_code: str | None = None,
        now: float | None = None,
    ) -> RunRecord:
        return await self._call(
            self._finalize_from_event_sync,
            run_id,
            owner_instance_id,
            terminal_seq,
            canonical_event_id,
            status,
            error_code,
            functional_status,
            functional_error_code,
            now or time.time(),
        )

    async def get_run(
        self,
        run_id: str,
        *,
        key: SessionKey | None = None,
    ) -> RunRecord | None:
        return await self._call(self._get_run_sync, run_id, key)

    async def get_active_run(self, key: SessionKey) -> RunRecord | None:
        return await self._call(self._get_active_run_sync, key)

    async def list_runs(self, key: SessionKey, *, limit: int = 50) -> list[RunRecord]:
        return await self._call(self._list_runs_sync, key, limit)

    async def list_active_runs(self) -> list[RunRecord]:
        return await self._call(self._list_active_runs_sync)

    async def list_events(
        self,
        run_id: str,
        *,
        key: SessionKey,
        after_seq: int = 0,
        limit: int = 500,
        through_seq: int | None = None,
    ) -> list[RunEventRecord]:
        return await self._call(
            self._list_events_sync,
            run_id,
            key,
            after_seq,
            limit,
            through_seq,
        )

    async def delete_session(self, key: SessionKey) -> int:
        result = await self.delete_session_data(key)
        return result.runs_deleted

    async def delete_session_data(self, key: SessionKey) -> RunJournalDeleteResult:
        """Delete one inactive Session journal and return content-free counts."""
        return await self._call(self._delete_session_data_sync, key)

    async def get_deletion_receipt(self, run_id: str) -> RunDeletionReceipt | None:
        return await self._call(self._get_deletion_receipt_sync, run_id)

    @asynccontextmanager
    async def deletion_capacity_reservation(self, key: SessionKey, owner_instance_id: str):
        """Reserve metadata capacity before an external Session delete callback."""
        reservation = str(uuid.uuid4())
        intent = DeletionReservationIntent(reservation, owner_instance_id, key)
        # This registration precedes the first await/worker handoff, including
        # the window where COMMIT succeeds but its acknowledgement is lost.
        with self._reservation_state_lock:
            if self._closed:
                raise RuntimeError("Run store is closed")
            if reservation in self._deletion_reservation_intents:
                raise RunIntegrityError("Deletion reservation operation id is already owned")
            if len(self._deletion_reservation_intents) >= self._deletion_reservation_intent_limit:
                raise RunDeletionCapacityError("Deletion metadata recovery capacity reached; no Session callback was called")
            self._deletion_reservation_intents[reservation] = intent
        token = None
        cancelled = False
        try:
            _, cancelled = await _drain_reservation_call(
                self._call(self._reserve_deletion_sync, key, owner_instance_id, reservation),
            )
            if cancelled:
                raise asyncio.CancelledError
            with self._reservation_state_lock:
                intent.phase = "IN_FLIGHT"
            token = self._deletion_reservation.set(reservation)
            yield
        finally:
            if token is not None:
                self._deletion_reservation.reset(token)
            with self._reservation_state_lock:
                intent.phase = "RELEASE_PENDING"
            try:
                _, release_cancelled = await _drain_reservation_call(
                    self._call(self._release_deletion_reservation_sync, reservation),
                )
            except Exception as exc:
                raise RunDeletionReconciliationPendingError(
                    "Deletion reservation metadata is still pending; the Session callback will not be replayed",
                ) from exc
            if cancelled or release_cancelled:
                raise asyncio.CancelledError

    async def reconcile_deletion_reservations(
        self, owner_instance_id: str, *, key: SessionKey | None = None, limit: int = 100,
    ) -> int:
        """Settle only locally owned, ended operations; never resume their work."""
        limit = min(max(limit, 1), 1000)
        with self._reservation_state_lock:
            pending = tuple(intent.reservation_id for intent in self._deletion_reservation_intents.values()
                            if intent.owner_instance_id == owner_instance_id and intent.phase == "RELEASE_PENDING"
                            and (key is None or intent.key == key))[:limit]
        for reservation in pending:
            _, cancelled = await _drain_reservation_call(
                self._call(self._release_deletion_reservation_sync, reservation),
            )
            if cancelled:
                raise asyncio.CancelledError
        with self._reservation_state_lock:
            return sum(intent.owner_instance_id == owner_instance_id and intent.phase == "RELEASE_PENDING"
                       and (key is None or intent.key == key)
                       for intent in self._deletion_reservation_intents.values())

    def deletion_reservation_intent_count(self, owner_instance_id: str | None = None) -> int:
        with self._reservation_state_lock:
            return sum(owner_instance_id is None or intent.owner_instance_id == owner_instance_id
                       for intent in self._deletion_reservation_intents.values())

    async def prune_own_deletion_receipts(
        self, owner_instance_id: str, protected_run_ids: frozenset[str], *, limit: int = 1000,
    ) -> int:
        """Legacy negative-set cleanup; its caller owns the protection lifetime.

        Managed callers use the candidate wrapper below, which keeps this
        public operation and its worker as the real fault/cancellation seam.
        """
        result, cancelled = await _drain_reservation_call(
            self._call(self._prune_own_deletion_receipts_sync, owner_instance_id, protected_run_ids, limit),
            cancellation_first=True,
        )
        if cancelled:
            raise asyncio.CancelledError
        return result

    async def get_own_deletion_receipt_candidates(
        self, owner_instance_id: str,
    ) -> tuple[RunDeletionReceipt, ...]:
        result, cancelled = await _drain_reservation_call(
            self._call(self._get_own_deletion_receipt_candidates_sync, owner_instance_id),
            cancellation_first=True,
        )
        if cancelled:
            raise asyncio.CancelledError
        return result

    def get_own_deletion_receipt_candidates_blocking(
        self, owner_instance_id: str,
    ) -> tuple[RunDeletionReceipt, ...]:
        if self._closed:
            raise RuntimeError("Run store is closed")
        return self._get_own_deletion_receipt_candidates_sync(owner_instance_id)

    async def prune_deletion_receipt_candidates(
        self, owner_instance_id: str, candidates: tuple[RunDeletionReceipt, ...], *, limit: int = 1000,
    ) -> int:
        envelope = self._receipt_cleanup_envelope(owner_instance_id, candidates)
        token = self._receipt_cleanup.set(envelope)
        try:
            # None is legacy authority; even an empty tuple is a closed managed
            # candidate set. The original public method drains its SQL worker.
            return await self.prune_own_deletion_receipts(owner_instance_id, frozenset(), limit=limit)
        finally:
            self._receipt_cleanup.reset(token)

    def prune_deletion_receipt_candidates_blocking(
        self, owner_instance_id: str, candidates: tuple[RunDeletionReceipt, ...], *, limit: int = 1000,
    ) -> int:
        envelope = self._receipt_cleanup_envelope(owner_instance_id, candidates)
        token = self._receipt_cleanup.set(envelope)
        try:
            return self.prune_own_deletion_receipts_blocking(owner_instance_id, frozenset(), limit=limit)
        finally:
            self._receipt_cleanup.reset(token)

    @staticmethod
    def _receipt_cleanup_envelope(owner: str, candidates: tuple[RunDeletionReceipt, ...]) -> _ReceiptCleanupEnvelope:
        if type(candidates) is not tuple or len(candidates) > 10000:
            raise RunIntegrityError("Receipt cleanup requires a bounded frozen candidate snapshot")
        seen = set()
        for receipt in candidates:
            if (type(receipt) is not RunDeletionReceipt or receipt.owner_instance_id != owner
                    or receipt.receipt_version != 1 or receipt.deletion_kind not in {"SESSION_DELETE", "TERMINAL_PRUNE"}
                    or receipt.run_id in seen or not math.isfinite(receipt.deleted_at)):
                raise RunIntegrityError("Receipt cleanup candidate identity is incompatible")
            seen.add(receipt.run_id)
        return _ReceiptCleanupEnvelope(owner, candidates)

    def prune_own_deletion_receipts_blocking(
        self, owner_instance_id: str, protected_run_ids: frozenset[str], *, limit: int = 1000,
    ) -> int:
        if self._closed:
            raise RuntimeError("Run store is closed")
        return self._prune_own_deletion_receipts_sync(owner_instance_id, protected_run_ids, limit)

    async def prune_terminal_runs(
        self,
        *,
        older_than: float,
        limit: int = 500,
    ) -> int:
        result, cancelled = await _drain_reservation_call(
            self._call(self._prune_terminal_runs_sync, older_than, limit), cancellation_first=True,
        )
        if cancelled:
            raise asyncio.CancelledError
        return result

    async def prune_runtime_instances(
        self,
        *,
        older_than: float,
        limit: int = 500,
    ) -> int:
        """Remove expired leases that no longer own an active run."""
        return await self._call(
            self._prune_runtime_instances_sync,
            older_than,
            limit,
        )

    async def get_stats(
        self,
        *,
        active_after: float | None = None,
    ) -> dict[str, Any]:
        """Return content-free journal counts and physical size."""
        return await self._call(self._get_stats_sync, active_after)

    async def _call(
        self,
        func: Callable[..., _T],
        *args: Any,
        allow_closed: bool = False,
    ) -> _T:
        if self._closed and not allow_closed:
            raise RuntimeError("Run store is closed")
        return await asyncio.to_thread(func, *args)

    def _connect(self) -> sqlite3.Connection:
        if self._connection is not None:
            return self._connection
        if self._closed:
            raise RuntimeError("Run store is closed")
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(
            self.db_path,
            timeout=30,
            isolation_level=None,
            check_same_thread=False,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        if self.db_path != ":memory:":
            mode = connection.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if str(mode).lower() != "wal":
                connection.close()
                raise RuntimeError(f"Run journal WAL unavailable: {mode}")
        connection.execute("PRAGMA synchronous=FULL")
        if self.db_path != ":memory:":
            filename = connection.execute("PRAGMA database_list").fetchone()[2]
            self._lifecycle_path = Path(filename).resolve(strict=True)
            value = self._lifecycle_path.stat()
            self._lifecycle_file_identity = value.st_dev, value.st_ino
        self._connection = connection
        return connection

    def _initialize_sync(self) -> None:
        with self._lock:
            connection = self._connect()
            if connection.execute("PRAGMA user_version").fetchone()[0] > 3:
                raise RunIntegrityError("Run journal schema is newer than this runtime")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS session_runs (
                    run_id TEXT PRIMARY KEY,
                    session_app TEXT NOT NULL,
                    session_user TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    invocation_id TEXT,
                    source_channel TEXT NOT NULL,
                    owner_instance_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN (
                        'STARTING', 'RUNNING', 'COMPLETED', 'FAILED',
                        'CANCELLED', 'INTERRUPTED'
                    )),
                    started_at REAL NOT NULL,
                    ended_at REAL,
                    last_seq INTEGER NOT NULL DEFAULT 0 CHECK(last_seq >= 0),
                    terminal_seq INTEGER CHECK(terminal_seq IS NULL OR terminal_seq > 0),
                    canonical_event_id TEXT,
                    finalized_at REAL,
                    error_code TEXT,
                    functional_status TEXT CHECK(functional_status IS NULL OR functional_status IN (
                        'PASS', 'PARTIAL', 'DEGRADED', 'FAIL',
                        'WAITING_USER', 'UNVERIFIED'
                    )),
                    functional_error_code TEXT
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_runs_invocation
                    ON session_runs(invocation_id)
                    WHERE invocation_id IS NOT NULL;
                CREATE UNIQUE INDEX IF NOT EXISTS idx_runs_one_active_session
                    ON session_runs(session_app, session_user, session_id)
                    WHERE status IN ('STARTING', 'RUNNING');
                CREATE INDEX IF NOT EXISTS idx_runs_session_started
                    ON session_runs(
                        session_app, session_user, session_id, started_at DESC
                    );
                CREATE INDEX IF NOT EXISTS idx_runs_status_started
                    ON session_runs(status, started_at);

                CREATE TABLE IF NOT EXISTS session_run_events (
                    run_id TEXT NOT NULL,
                    seq INTEGER NOT NULL CHECK(seq > 0),
                    event_id TEXT NOT NULL,
                    event_json BLOB NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY(run_id, seq),
                    UNIQUE(run_id, event_id),
                    FOREIGN KEY(run_id) REFERENCES session_runs(run_id)
                        ON DELETE CASCADE
                ) WITHOUT ROWID;

                CREATE TABLE IF NOT EXISTS runtime_instances (
                    instance_id TEXT PRIMARY KEY,
                    pid INTEGER NOT NULL,
                    host TEXT NOT NULL,
                    port INTEGER,
                    started_at REAL NOT NULL,
                    heartbeat_at REAL NOT NULL,
                    stopped_at REAL,
                    process_identity TEXT
                );

                -- Additive, independently versioned metadata. Old schema-3
                -- runtimes can still open the DB and ignore this table.
                CREATE TABLE IF NOT EXISTS session_run_deletions (
                    run_id TEXT PRIMARY KEY NOT NULL,
                    owner_instance_id TEXT NOT NULL,
                    session_key_hash TEXT NOT NULL CHECK(length(session_key_hash)=64),
                    terminal_seq INTEGER CHECK(terminal_seq IS NULL OR terminal_seq>0),
                    terminal_signature TEXT NOT NULL CHECK(length(terminal_signature)=64),
                    deleted_at REAL NOT NULL,
                    receipt_version INTEGER NOT NULL CHECK(receipt_version=1),
                    deletion_kind TEXT NOT NULL CHECK(deletion_kind IN ('DELETE_RESERVED', 'SESSION_DELETE')),
                    reservation_id TEXT,
                    reservation_owner_instance_id TEXT
                );
                """
            )
            connection.execute("BEGIN IMMEDIATE")
            try:
                columns = {str(row['name']) for row in connection.execute('PRAGMA table_info(session_runs)')}
                if "functional_status" not in columns:
                    connection.execute("ALTER TABLE session_runs ADD COLUMN functional_status TEXT")
                if "functional_error_code" not in columns:
                    connection.execute("ALTER TABLE session_runs ADD COLUMN functional_error_code TEXT")
                owner_columns = {str(row['name']) for row in connection.execute('PRAGMA table_info(runtime_instances)')}
                if 'process_identity' not in owner_columns:
                    connection.execute('ALTER TABLE runtime_instances ADD COLUMN process_identity TEXT')
                self._validate_deletion_schema(connection)
                # Legacy identities stay unknown; never invent an old birth
                # identity by probing a PID that may already have been reused.
                connection.execute("PRAGMA user_version=3")
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    @staticmethod
    def _validate_deletion_schema(connection: sqlite3.Connection) -> None:
        columns = connection.execute("PRAGMA table_info(session_run_deletions)").fetchall()
        actual = [(row["name"], row["type"], row["notnull"], row["pk"]) for row in columns]
        expected = [
            ("run_id", "TEXT", 1, 1), ("owner_instance_id", "TEXT", 1, 0),
            ("session_key_hash", "TEXT", 1, 0), ("terminal_seq", "INTEGER", 0, 0),
            ("terminal_signature", "TEXT", 1, 0), ("deleted_at", "REAL", 1, 0),
            ("receipt_version", "INTEGER", 1, 0), ("deletion_kind", "TEXT", 1, 0),
            ("reservation_id", "TEXT", 0, 0), ("reservation_owner_instance_id", "TEXT", 0, 0),
        ]
        if actual != expected:
            raise RunIntegrityError("Run deletion receipt schema is incompatible")
        if connection.execute(
            "SELECT 1 FROM session_run_deletions WHERE receipt_version != 1 "
            "OR deletion_kind NOT IN ('SESSION_DELETE', 'DELETE_RESERVED') "
            "OR (deletion_kind='SESSION_DELETE' AND (reservation_owner_instance_id IS NOT NULL "
            "OR (reservation_id IS NOT NULL AND reservation_id != ?))) "
            "OR (deletion_kind='DELETE_RESERVED' AND (reservation_id IS NULL OR reservation_owner_instance_id IS NULL)) LIMIT 1",
            (TERMINAL_PRUNE_MARKER,),
        ).fetchone() is not None:
            raise RunIntegrityError("Run deletion receipt version is incompatible")

    def _get_deletion_receipt_sync(self, run_id: str) -> RunDeletionReceipt | None:
        with self._lock:
            row = self._connect().execute(
                "SELECT * FROM session_run_deletions WHERE run_id=?", (run_id,),
            ).fetchone()
            return self._deletion_receipt_from_row(row)

    @staticmethod
    def _deletion_receipt_from_row(row: sqlite3.Row | None) -> RunDeletionReceipt | None:
        if row is None:
            return None
        if row["deletion_kind"] == "DELETE_RESERVED" and row["receipt_version"] == 1:
            return None
        if row["receipt_version"] != 1 or row["deletion_kind"] != "SESSION_DELETE":
            raise RunIntegrityError("Run deletion receipt version is incompatible")
        for name in ("session_key_hash", "terminal_signature"):
            value = row[name]
            if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
                raise RunIntegrityError("Run deletion receipt has an invalid signature")
        marker = row["reservation_id"]
        if row["reservation_owner_instance_id"] is not None or marker not in (None, TERMINAL_PRUNE_MARKER):
            raise RunIntegrityError("Committed deletion has unresolved reservation metadata")
        values = {name: row[name] for name in RunDeletionReceipt.__dataclass_fields__}
        values["deletion_kind"] = "TERMINAL_PRUNE" if marker == TERMINAL_PRUNE_MARKER else "SESSION_DELETE"
        return RunDeletionReceipt(**values)

    def _get_own_deletion_receipt_candidates_sync(self, owner: str) -> tuple[RunDeletionReceipt, ...]:
        with self._lock:
            rows = self._connect().execute(
                "SELECT * FROM session_run_deletions WHERE owner_instance_id=? AND deletion_kind='SESSION_DELETE' "
                "ORDER BY deleted_at, run_id LIMIT 10000", (owner,),
            ).fetchall()
            return tuple(self._deletion_receipt_from_row(row) for row in rows)

    def _prune_own_deletion_receipts_sync(
        self, owner_instance_id: str, protected_run_ids: frozenset[str], limit: int,
    ) -> int:
        limit = min(max(limit, 1), 5000)
        envelope = self._receipt_cleanup.get()
        if envelope is not None:
            if type(envelope) is not _ReceiptCleanupEnvelope or envelope.owner_instance_id != owner_instance_id:
                raise RunIntegrityError("Receipt cleanup operation owner is incompatible")
            self._receipt_cleanup_envelope(owner_instance_id, envelope.candidates)

        def operation(connection: sqlite3.Connection) -> int:
            if envelope is not None:
                candidates = [row for row in envelope.candidates if row.run_id not in protected_run_ids][:limit]
                cursor = connection.executemany(
                    "DELETE FROM session_run_deletions WHERE run_id=? AND owner_instance_id=? "
                    "AND session_key_hash=? AND terminal_seq IS ? AND terminal_signature=? "
                    "AND deleted_at=? AND receipt_version=? AND deletion_kind='SESSION_DELETE' "
                    "AND reservation_id IS ? AND reservation_owner_instance_id IS NULL",
                    [(row.run_id, row.owner_instance_id, row.session_key_hash, row.terminal_seq,
                      row.terminal_signature, row.deleted_at, row.receipt_version,
                      TERMINAL_PRUNE_MARKER if row.deletion_kind == "TERMINAL_PRUNE" else None)
                     for row in candidates],
                )
                return cursor.rowcount
            rows = connection.execute(
                "SELECT run_id FROM session_run_deletions WHERE owner_instance_id=? AND deletion_kind='SESSION_DELETE' "
                "ORDER BY deleted_at LIMIT 10000", (owner_instance_id,),
            ).fetchall()
            removable = [row["run_id"] for row in rows if row["run_id"] not in protected_run_ids][:limit]
            connection.executemany(
                "DELETE FROM session_run_deletions WHERE run_id=? AND owner_instance_id=? AND deletion_kind='SESSION_DELETE'",
                [(run_id, owner_instance_id) for run_id in removable],
            )
            return len(removable)

        return self._transaction(operation)

    def _prune_dead_deletion_receipts(self, connection: sqlite3.Connection, now: float) -> None:
        owners = connection.execute(
            "SELECT DISTINCT CASE WHEN deletion_kind='DELETE_RESERVED' THEN reservation_owner_instance_id "
            "ELSE owner_instance_id END AS owner_instance_id FROM session_run_deletions LIMIT 10000",
        ).fetchall()
        for owner in owners:
            instance_id = owner["owner_instance_id"]
            row = connection.execute(
                "SELECT * FROM runtime_instances WHERE instance_id=?", (instance_id,),
            ).fetchone()
            if self._owner_row_is_dead(row, now - DEFAULT_RUNTIME_STALE_SECONDS, socket.gethostname()):
                connection.execute(
                    "DELETE FROM session_run_deletions WHERE "
                    "(deletion_kind='SESSION_DELETE' AND owner_instance_id=?) OR "
                    "(deletion_kind='DELETE_RESERVED' AND reservation_owner_instance_id=?)", (instance_id, instance_id),
                )

    @staticmethod
    def _deletion_values(record: RunRecord, now: float, *, deletion_kind: str = "SESSION_DELETE") -> tuple:
        return (
            record.run_id, record.owner_instance_id, session_key_hash(record.key), record.terminal_seq,
            terminal_signature(
                run_id=record.run_id, owner_instance_id=record.owner_instance_id,
                key=record.key, status=record.status, error_code=record.error_code,
                terminal_seq=record.terminal_seq, canonical_event_id=record.canonical_event_id,
                functional_status=record.functional_status,
                functional_error_code=record.functional_error_code,
                deletion_kind=deletion_kind,
            ), now,
        )

    def _reserve_deletion_sync(self, key: SessionKey, owner: str, reservation: str) -> None:
        def operation(connection):
            self._require_instance_lease(connection, owner)
            active = self._get_active_run_from_connection(connection, key)
            if active is not None:
                raise ActiveRunError(active)
            records = [self._row_to_run(row) for row in connection.execute(
                "SELECT * FROM session_runs WHERE session_app=? AND session_user=? AND session_id=?",
                (key.app_name, key.user_id, key.session_id),
            )]
            now = time.time()
            self._prune_dead_deletion_receipts(connection, now)
            count = connection.execute("SELECT COUNT(*) FROM session_run_deletions").fetchone()[0]
            if count + len(records) > self._deletion_receipt_limit:
                raise RunDeletionCapacityError("Run deletion receipt capacity reached; no Session callback was called")
            values = [self._deletion_values(record, now) for record in records]
            with self._reservation_state_lock:
                intent = self._deletion_reservation_intents.get(reservation)
                if intent is not None:
                    if intent.owner_instance_id != owner or intent.key != key or intent.phase != "RESERVING":
                        raise RunIntegrityError("Deletion reservation operation identity changed")
                    intent.row_signature = reservation_signature([row[:5] for row in values])
            for row in values:
                connection.execute(
                    "INSERT INTO session_run_deletions VALUES (?, ?, ?, ?, ?, ?, 1, 'DELETE_RESERVED', ?, ?)",
                    (*row, reservation, owner),
                )
        self._transaction(operation)

    def _release_deletion_reservation_sync(self, reservation: str) -> None:
        with self._lock:
            with self._reservation_state_lock:
                intent = self._deletion_reservation_intents.get(reservation)
                if intent is None:
                    return  # An exact concurrent settlement already confirmed it.
                if intent.phase != "RELEASE_PENDING":
                    raise RunIntegrityError("An in-flight deletion reservation cannot be released")

            def validate(connection):
                rows = connection.execute(
                    "SELECT * FROM session_run_deletions WHERE reservation_id=?", (reservation,),
                ).fetchall()
                for row in rows:
                    if (row["reservation_owner_instance_id"] != intent.owner_instance_id
                            or row["session_key_hash"] != session_key_hash(intent.key)
                            or row["receipt_version"] != 1 or row["deletion_kind"] != "DELETE_RESERVED"):
                        raise RunIntegrityError("Deletion reservation binding changed")
                if rows:
                    actual = reservation_signature([
                        (row["run_id"], row["owner_instance_id"], row["session_key_hash"],
                         row["terminal_seq"], row["terminal_signature"]) for row in rows
                    ])
                    if actual != intent.row_signature:
                        raise RunIntegrityError("Deletion reservation original metadata changed")
                return rows

            # A successful commit already consumed this reservation. Do not
            # introduce a new write/COMMIT failure after that user deletion.
            if validate(self._connect()):
                def release(connection):
                    validate(connection)
                    connection.execute(
                        "DELETE FROM session_run_deletions WHERE deletion_kind='DELETE_RESERVED' AND reservation_id=?",
                        (reservation,),
                    )
                self._transaction(release)
            with self._reservation_state_lock:
                if self._deletion_reservation_intents.get(reservation) is intent:
                    self._deletion_reservation_intents.pop(reservation)

    def _close_sync(self) -> None:
        with self._lock:
            if self._closed:
                return
            with self._reservation_state_lock:
                if self._deletion_reservation_intents:
                    raise RunDeletionReconciliationPendingError("Deletion reservation metadata must settle before closing storage")
                self._closed = True
            if self._connection is not None:
                try:
                    self._connection.execute("PRAGMA wal_checkpoint(PASSIVE)")
                finally:
                    self._connection.close()
                    self._connection = None

    def _get_stats_sync(self, active_after: float | None) -> dict[str, Any]:
        with self._lock:
            connection = self._connect()
            status_rows = connection.execute(
                "SELECT status, COUNT(*) AS count FROM session_runs GROUP BY status"
            ).fetchall()
            status_counts = {status.value: 0 for status in RunStatus}
            status_counts.update(
                {str(row["status"]): int(row["count"]) for row in status_rows}
            )
            event_count = int(
                connection.execute(
                    "SELECT COUNT(*) FROM session_run_events"
                ).fetchone()[0]
            )
            event_payload_bytes = int(
                connection.execute(
                    "SELECT COALESCE(SUM(LENGTH(event_json)), 0) "
                    "FROM session_run_events"
                ).fetchone()[0]
            )
            runtime_instance_count = int(
                connection.execute(
                    "SELECT COUNT(*) FROM runtime_instances"
                ).fetchone()[0]
            )
            deletion_counts = dict(connection.execute(
                "SELECT deletion_kind, COUNT(*) FROM session_run_deletions GROUP BY deletion_kind",
            ).fetchall())
            open_instances = int(
                connection.execute(
                    "SELECT COUNT(*) FROM runtime_instances WHERE stopped_at IS NULL"
                ).fetchone()[0]
            )
            if active_after is None:
                active_instances = open_instances
                stale_instances = 0
            else:
                active_instances = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM runtime_instances "
                        "WHERE stopped_at IS NULL AND heartbeat_at >= ?",
                        (active_after,),
                    ).fetchone()[0]
                )
                stale_instances = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM runtime_instances "
                        "WHERE stopped_at IS NULL AND heartbeat_at < ?",
                        (active_after,),
                    ).fetchone()[0]
                )
            page_size = int(connection.execute("PRAGMA page_size").fetchone()[0])
            page_count = int(connection.execute("PRAGMA page_count").fetchone()[0])
            freelist_count = int(
                connection.execute("PRAGMA freelist_count").fetchone()[0]
            )

        file_bytes = {"main_database_bytes": 0, "wal_bytes": 0, "shm_bytes": 0}
        if self.db_path != ":memory:":
            for field, suffix in (
                ("main_database_bytes", ""),
                ("wal_bytes", "-wal"),
                ("shm_bytes", "-shm"),
            ):
                try:
                    file_bytes[field] = Path(f"{self.db_path}{suffix}").stat().st_size
                except FileNotFoundError:
                    continue
        return {
            "database_bytes": sum(file_bytes.values()),
            **file_bytes,
            "page_size": page_size,
            "page_count": page_count,
            "freelist_count": freelist_count,
            "reclaimable_bytes": page_size * freelist_count,
            "event_count": event_count,
            "event_payload_bytes": event_payload_bytes,
            "run_count": sum(status_counts.values()),
            "status_counts": status_counts,
            "runtime_instance_count": runtime_instance_count,
            "deletion_receipts": deletion_counts.get("SESSION_DELETE", 0),
            "deletion_reservations": deletion_counts.get("DELETE_RESERVED", 0),
            "deletion_receipt_capacity": self._deletion_receipt_limit,
            "local_deletion_reservation_intents": self.deletion_reservation_intent_count(),
            "open_runtime_instances": open_instances,
            "active_runtime_instances": active_instances,
            "stale_runtime_instances": stale_instances,
        }

    def _transaction(self, operation: Callable[[sqlite3.Connection], _T]) -> _T:
        with self._lock:
            connection = self._connect()
            connection.execute("BEGIN IMMEDIATE")
            try:
                result = operation(connection)
            except BaseException:
                connection.rollback()
                raise
            connection.commit()
            return result

    def _register_instance_sync(
        self,
        instance_id: str,
        pid: int,
        host: str,
        port: int | None,
        now: float,
    ) -> None:
        identity = _process_identity(pid) if _is_local_host(host, socket.gethostname()) else None
        if pid == os.getpid() and _is_local_host(host, socket.gethostname()) and identity is None:
            raise RunOwnershipError('Cannot establish this runtime process birth identity')

        def operation(connection: sqlite3.Connection) -> None:
            existing = connection.execute('SELECT * FROM runtime_instances WHERE instance_id=?', (instance_id,)).fetchone()
            if existing is not None:
                if (existing['stopped_at'] is not None or existing['pid'] != pid
                        or existing['host'] != host or existing['port'] != port
                        or existing['process_identity'] is not None
                        and identity != existing['process_identity']):
                    raise RunOwnershipError('Runtime instance token cannot be reassigned or revived')
                connection.execute('UPDATE runtime_instances SET heartbeat_at=? WHERE instance_id=?', (now, instance_id))
                return
            connection.execute(
                """
                INSERT INTO runtime_instances(
                    instance_id, pid, host, port, started_at, heartbeat_at, stopped_at, process_identity
                ) VALUES (?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (instance_id, pid, host, port, now, now, identity),
            )

        self._transaction(operation)

    def _heartbeat_instance_sync(self, instance_id: str, now: float) -> None:
        def operation(connection: sqlite3.Connection) -> None:
            self._require_instance_lease(connection, instance_id)
            cursor = connection.execute(
                """
                UPDATE runtime_instances
                SET heartbeat_at=?
                WHERE instance_id=? AND stopped_at IS NULL
                """,
                (now, instance_id),
            )
            if cursor.rowcount != 1:
                raise RunOwnershipError("Runtime instance lease is not active")

        self._transaction(operation)

    def _stop_instance_sync(self, instance_id: str, now: float) -> None:
        def operation(connection: sqlite3.Connection) -> None:
            connection.execute(
                """
                UPDATE runtime_instances
                SET heartbeat_at=CASE WHEN stopped_at IS NULL THEN ? ELSE heartbeat_at END,
                    stopped_at=COALESCE(stopped_at, ?)
                WHERE instance_id=?
                """,
                (now, now, instance_id),
            )
            connection.execute(
                "DELETE FROM session_run_deletions WHERE "
                "(deletion_kind='SESSION_DELETE' AND owner_instance_id=?) OR "
                "(deletion_kind='DELETE_RESERVED' AND reservation_owner_instance_id=?)", (instance_id, instance_id),
            )

        self._transaction(operation)

    def _recover_stale_runs_sync(
        self,
        current_instance_id: str,
        stale_before: float,
        now: float,
    ) -> int:
        local_host = socket.gethostname()

        def operation(connection: sqlite3.Connection) -> int:
            rows = connection.execute(
                """
                SELECT DISTINCT r.owner_instance_id, i.pid, i.host,
                                i.heartbeat_at, i.stopped_at, i.process_identity
                FROM session_runs AS r
                LEFT JOIN runtime_instances AS i
                    ON i.instance_id = r.owner_instance_id
                WHERE r.status IN ('STARTING', 'RUNNING')
                  AND r.owner_instance_id <> ?
                """,
                (current_instance_id,),
            ).fetchall()
            # 04 series doc 262 A2: ONE owner-liveness criterion (_owner_row_is_dead), shared with the create_run take-over and with the
            # read-only journal preview latest_session_runs_sync that the host's startup scan runs before this sweep - so what the scan
            # calls "journal-interrupted" is exactly what this sweep marks INTERRUPTED a moment later.
            stale_owners = [
                row["owner_instance_id"]
                for row in rows
                if self._owner_row_is_dead(row, stale_before, local_host)
            ]
            if not stale_owners:
                return 0
            updated = 0
            for owner_instance_id in stale_owners:
                cursor = connection.execute(
                    """
                    UPDATE session_runs
                    SET status='INTERRUPTED', ended_at=?, finalized_at=?,
                        error_code='RUNTIME_INTERRUPTED'
                    WHERE status IN ('STARTING', 'RUNNING')
                      AND owner_instance_id=?
                    """,
                    (now, now, owner_instance_id),
                )
                updated += cursor.rowcount
            return updated

        return self._transaction(operation)

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> RunRecord:
        return RunRecord(
            run_id=row["run_id"],
            session_app=row["session_app"],
            session_user=row["session_user"],
            session_id=row["session_id"],
            invocation_id=row["invocation_id"],
            source_channel=row["source_channel"],
            owner_instance_id=row["owner_instance_id"],
            status=RunStatus(row["status"]),
            started_at=float(row["started_at"]),
            ended_at=float(row["ended_at"]) if row["ended_at"] is not None else None,
            last_seq=int(row["last_seq"]),
            terminal_seq=(
                int(row["terminal_seq"]) if row["terminal_seq"] is not None else None
            ),
            canonical_event_id=row["canonical_event_id"],
            finalized_at=(
                float(row["finalized_at"])
                if row["finalized_at"] is not None
                else None
            ),
            error_code=row["error_code"],
            functional_status=(
                FunctionalStatus(row["functional_status"])
                if row["functional_status"] is not None
                else None
            ),
            functional_error_code=row["functional_error_code"],
        )

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> RunEventRecord:
        return RunEventRecord(
            run_id=row["run_id"],
            seq=int(row["seq"]),
            event_id=row["event_id"],
            event_json=bytes(row["event_json"]),
            created_at=float(row["created_at"]),
        )

    def _select_run(
        self,
        connection: sqlite3.Connection,
        run_id: str,
    ) -> RunRecord | None:
        row = connection.execute(
            "SELECT * FROM session_runs WHERE run_id=?",
            (run_id,),
        ).fetchone()
        return self._row_to_run(row) if row is not None else None

    def _create_run_sync(
        self,
        run_id: str,
        key: SessionKey,
        source_channel: str,
        owner_instance_id: str,
        now: float,
        stale_before: float | None = None,
    ) -> RunRecord:
        def operation(connection: sqlite3.Connection) -> RunRecord:
            self._require_instance_lease(connection, owner_instance_id, stale_before=stale_before)
            if connection.execute(
                "SELECT 1 FROM session_run_deletions WHERE run_id=?", (run_id,),
            ).fetchone() is not None:
                raise RunIntegrityError("A retained deleted Run identity cannot be reused")
            try:
                connection.execute(
                    """
                    INSERT INTO session_runs(
                        run_id, session_app, session_user, session_id,
                        source_channel, owner_instance_id, status, started_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'STARTING', ?)
                    """,
                    (
                        run_id,
                        key.app_name,
                        key.user_id,
                        key.session_id,
                        source_channel,
                        owner_instance_id,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                active = self._get_active_run_from_connection(connection, key)
                if active is not None:
                    # doc 263: a run orphaned by a crashed owner used to block
                    # this session until the next restart's stale sweep. Apply
                    # the sweep's own dead-owner criteria inline and take over.
                    if stale_before is not None and self._owner_is_dead(
                        connection, active.owner_instance_id, stale_before
                    ):
                        connection.execute(
                            """
                            UPDATE session_runs
                            SET status='INTERRUPTED', ended_at=?, finalized_at=?,
                                error_code='RUNTIME_INTERRUPTED'
                            WHERE run_id=? AND status IN ('STARTING', 'RUNNING')
                            """,
                            (now, now, active.run_id),
                        )
                        connection.execute(
                            """
                            INSERT INTO session_runs(
                                run_id, session_app, session_user, session_id,
                                source_channel, owner_instance_id, status, started_at
                            ) VALUES (?, ?, ?, ?, ?, ?, 'STARTING', ?)
                            """,
                            (
                                run_id,
                                key.app_name,
                                key.user_id,
                                key.session_id,
                                source_channel,
                                owner_instance_id,
                                now,
                            ),
                        )
                    else:
                        raise ActiveRunError(active) from exc
                else:
                    raise
            record = self._select_run(connection, run_id)
            if record is None:
                raise RunIntegrityError("Created run cannot be read back")
            return record

        return self._transaction(operation)

    @staticmethod
    def _owner_row_is_dead(row, stale_before: float, local_host: str) -> bool:
        """The one owner-liveness criterion (04 series doc 262 A2): the stale sweep, the create_run take-over (doc 263) and the read-only
        journal preview all decide by it. `row` carries the owner's runtime_instances columns (pid, host, heartbeat_at, stopped_at) or is
        None / pid-less for an owner never registered (or pruned): dead. A stopped lease (stopped_at) is dead. A local owner (bind host of
        this machine) is dead when its pid has exited or a known birth identity differs. Unknown identity is inconclusive; a live legacy PID
        remains protected, however old its heartbeat. A remote owner
        is dead when its heartbeat is older than stale_before."""
        if row is None or row["pid"] is None or row["stopped_at"] is not None:
            return True
        if _is_local_host(row["host"], local_host):
            pid = int(row['pid'])
            if not _pid_is_alive(pid):
                return True
            expected = row['process_identity'] if 'process_identity' in row.keys() else None
            observed = _process_identity(pid) if expected else None
            return expected is not None and observed is not None and observed != expected
        return float(row["heartbeat_at"]) < stale_before

    def latest_session_runs_sync(
        self,
        app_name: str,
        *,
        current_instance_id: str,
        stale_before: float,
        user_id: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        """04 series doc 262 A2 (the alpha.105 incident, doc 261): a READ-ONLY preview of one app's session journal, as the next
        run_manager.start() will see it - {session_id: the session's latest run}, each with the verdict the stale sweep would give.

        For every session_runs row with session_app == app_name the latest run per session_id is taken (ORDER BY started_at DESC,
        rowid DESC; without user_id a session_id under two users keeps its latest run overall for legacy callers).
        With user_id, filter that exact namespace BEFORE picking the latest row. The entry carries session_user, run_id, status,
        error_code, owner_instance_id, started_at, owner_dead (the shared criterion _owner_row_is_dead; False for this instance's own
        runs) and interrupted: True when the latest run (a) is already INTERRUPTED (RUNTIME_INTERRUPTED at a graceful shutdown,
        SUPPLY_WAITING / SUPPLY_INTERRUPTED of alpha.105 - these count, or the supply waiter's takeover and the re-post of an undelivered
        question would regress) or (b) is STARTING / RUNNING under another instance whose owner is dead by EXACTLY the criterion of
        _recover_stale_runs_sync, which will mark exactly these runs INTERRUPTED when this instance starts. A latest run that is
        COMPLETED / FAILED / CANCELLED, or active under a live owner, or a session without a row, is not interrupted.

        Called by create_app's startup scan BEFORE run_manager.start() initialised the schema, so the idempotent CREATE TABLE IF NOT
        EXISTS of _initialize_sync runs first: a fresh journal file or ":memory:" answers with an empty dict, never an exception. Nothing
        else is written."""
        local_host = socket.gethostname()
        with self._lock:
            self._initialize_sync()
            rows = self._connect().execute(
                """
                SELECT r.run_id, r.session_user, r.session_id, r.status, r.error_code,
                       r.owner_instance_id, r.started_at,
                       i.pid, i.host, i.heartbeat_at, i.stopped_at, i.process_identity
                FROM session_runs AS r
                LEFT JOIN runtime_instances AS i
                    ON i.instance_id = r.owner_instance_id
                WHERE r.session_app = ? AND (? IS NULL OR r.session_user = ?)
                ORDER BY r.session_id ASC, r.started_at DESC, r.rowid DESC
                """,
                (app_name, user_id, user_id),
            ).fetchall()
        latest: dict[str, dict[str, Any]] = {}
        for row in rows:
            session_id = str(row["session_id"])
            if session_id in latest:
                continue   # the first row of a session is its latest run
            owner = str(row["owner_instance_id"])
            status = str(row["status"])
            own = owner == current_instance_id
            owner_dead = False if own else self._owner_row_is_dead(row, stale_before, local_host)
            latest[session_id] = {
                "session_user": str(row["session_user"]),
                "run_id": str(row["run_id"]),
                "status": status,
                "error_code": row["error_code"],
                "owner_instance_id": owner,
                "started_at": float(row["started_at"]),
                "owner_dead": owner_dead,
                "interrupted": status == "INTERRUPTED"
                or (status in ("STARTING", "RUNNING") and not own and owner_dead),
            }
        return latest

    def interrupted_sessions_sync(
        self,
        app_name: str,
        *,
        current_instance_id: str,
        stale_before: float,
        user_id: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        """04 series doc 262 A2: the journal-interrupted sessions of one app - the entries of latest_session_runs_sync whose latest run
        is interrupted by (a) or (b) above. Read-only apart from the idempotent schema creation; empty for a fresh journal."""
        return {
            session_id: info
            for session_id, info in self.latest_session_runs_sync(
                app_name,
                current_instance_id=current_instance_id,
                stale_before=stale_before,
                user_id=user_id,
            ).items()
            if info["interrupted"]
        }

    def _owner_is_dead(
        self,
        connection: sqlite3.Connection,
        owner_instance_id: str,
        stale_before: float,
    ) -> bool:
        row = connection.execute(
            """
            SELECT pid, host, heartbeat_at, stopped_at, process_identity
            FROM runtime_instances
            WHERE instance_id=?
            """,
            (owner_instance_id,),
        ).fetchone()
        return self._owner_row_is_dead(row, stale_before, socket.gethostname())

    def _require_instance_lease(self, connection, instance_id, *, stale_before=None) -> None:
        row = connection.execute('SELECT * FROM runtime_instances WHERE instance_id=?', (instance_id,)).fetchone()
        if row is None or row['stopped_at'] is not None:
            raise RunOwnershipError('Runtime instance lease is not active')
        if _is_local_host(row['host'], socket.gethostname()):
            expected = row['process_identity']
            if (not _pid_is_alive(int(row['pid']))
                    or expected is not None and _process_identity(int(row['pid'])) != expected):
                raise RunOwnershipError('Runtime instance process identity is not current')
        elif stale_before is not None and row['heartbeat_at'] < stale_before:
            raise RunOwnershipError('Runtime instance lease has expired')

    def _require_owned_active(
        self,
        connection: sqlite3.Connection,
        run_id: str,
        owner_instance_id: str,
    ) -> RunRecord:
        record = self._select_run(connection, run_id)
        if record is None:
            raise RunNotFoundError(run_id)
        if record.owner_instance_id != owner_instance_id:
            raise RunOwnershipError(f"Run {run_id} belongs to another runtime")
        if record.status.terminal:
            raise RunIntegrityError(f"Run {run_id} is already {record.status.value}")
        self._require_instance_lease(connection, owner_instance_id)
        return record

    def _mark_running_sync(
        self,
        run_id: str,
        owner_instance_id: str,
    ) -> RunRecord:
        def operation(connection: sqlite3.Connection) -> RunRecord:
            record = self._require_owned_active(connection, run_id, owner_instance_id)
            if record.status is RunStatus.STARTING:
                connection.execute(
                    "UPDATE session_runs SET status='RUNNING' WHERE run_id=?",
                    (run_id,),
                )
            updated = self._select_run(connection, run_id)
            if updated is None:
                raise RunIntegrityError("Running run cannot be read back")
            return updated

        return self._transaction(operation)

    def _append_event_sync(
        self,
        run_id: str,
        owner_instance_id: str,
        event_id: str,
        invocation_id: str,
        event_json: bytes,
        terminal_status: RunStatus | None,
        error_code: str | None,
        now: float,
    ) -> RunEventRecord:
        if not event_id:
            raise RunIntegrityError("Run events require an event_id")
        if terminal_status is not None and not terminal_status.terminal:
            raise RunIntegrityError("terminal_status must be terminal")

        def operation(connection: sqlite3.Connection) -> RunEventRecord:
            record = self._require_owned_active(connection, run_id, owner_instance_id)
            duplicate = connection.execute(
                """
                SELECT run_id, seq, event_id, event_json, created_at
                FROM session_run_events WHERE run_id=? AND event_id=?
                """,
                (run_id, event_id),
            ).fetchone()
            if duplicate is not None:
                existing = self._row_to_event(duplicate)
                if existing.event_json != event_json:
                    raise RunIntegrityError("Duplicate event_id has different bytes")
                return existing

            bound_invocation = record.invocation_id
            if bound_invocation and invocation_id != bound_invocation:
                raise RunIntegrityError("Run invocation_id changed or became empty")
            if bound_invocation is None and invocation_id:
                collision = connection.execute(
                    "SELECT run_id FROM session_runs WHERE invocation_id=?",
                    (invocation_id,),
                ).fetchone()
                if collision is not None and collision["run_id"] != run_id:
                    raise RunIntegrityError("invocation_id already belongs to another run")
                bound_invocation = invocation_id

            seq = record.last_seq + 1
            connection.execute(
                """
                INSERT INTO session_run_events(
                    run_id, seq, event_id, event_json, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (run_id, seq, event_id, sqlite3.Binary(event_json), now),
            )
            if terminal_status is None:
                connection.execute(
                    """
                    UPDATE session_runs
                    SET invocation_id=?, last_seq=?, status='RUNNING'
                    WHERE run_id=?
                    """,
                    (bound_invocation, seq, run_id),
                )
            else:
                connection.execute(
                    """
                    UPDATE session_runs
                    SET invocation_id=?, last_seq=?, terminal_seq=?,
                        canonical_event_id=?, status=?, ended_at=?,
                        finalized_at=?, error_code=?
                    WHERE run_id=?
                    """,
                    (
                        bound_invocation,
                        seq,
                        seq,
                        event_id,
                        terminal_status.value,
                        now,
                        now,
                        error_code,
                        run_id,
                    ),
                )
            return RunEventRecord(run_id, seq, event_id, event_json, now)

        return self._transaction(operation)

    def _finish_run_sync(
        self,
        run_id: str,
        owner_instance_id: str,
        status: RunStatus,
        error_code: str | None,
        now: float,
    ) -> RunRecord:
        if not status.terminal:
            raise RunIntegrityError("finish_run requires a terminal status")

        def operation(connection: sqlite3.Connection) -> RunRecord:
            record = self._select_run(connection, run_id)
            if record is None:
                raise RunNotFoundError(run_id)
            if record.owner_instance_id != owner_instance_id:
                raise RunOwnershipError(f"Run {run_id} belongs to another runtime")
            if not record.status.terminal:
                connection.execute(
                    """
                    UPDATE session_runs
                    SET status=?, ended_at=?, finalized_at=?, error_code=?
                    WHERE run_id=?
                    """,
                    (status.value, now, now, error_code, run_id),
                )
            updated = self._select_run(connection, run_id)
            if updated is None:
                raise RunIntegrityError("Finalized run cannot be read back")
            return updated

        return self._transaction(operation)

    def _finalize_from_event_sync(
        self,
        run_id: str,
        owner_instance_id: str,
        terminal_seq: int,
        canonical_event_id: str,
        status: RunStatus,
        error_code: str | None,
        functional_status: FunctionalStatus | None,
        functional_error_code: str | None,
        now: float,
    ) -> RunRecord:
        if not status.terminal:
            raise RunIntegrityError("finalize_from_event requires a terminal status")

        def operation(connection: sqlite3.Connection) -> RunRecord:
            record = self._select_run(connection, run_id)
            if record is None:
                raise RunNotFoundError(run_id)
            if record.owner_instance_id != owner_instance_id:
                raise RunOwnershipError(f"Run {run_id} belongs to another runtime")
            event = connection.execute(
                "SELECT event_id FROM session_run_events WHERE run_id=? AND seq=?",
                (run_id, terminal_seq),
            ).fetchone()
            if event is None or event["event_id"] != canonical_event_id:
                raise RunIntegrityError("Terminal event identity does not match journal")
            if record.status.terminal:
                if (
                    record.status == status and record.error_code == error_code
                    and record.terminal_seq == terminal_seq
                    and record.canonical_event_id == canonical_event_id
                    and record.functional_status == functional_status
                    and record.functional_error_code == functional_error_code
                ):
                    return record
                raise RunIntegrityError("Terminal finalization conflicts with committed metadata")
            self._require_instance_lease(connection, owner_instance_id)
            if terminal_seq > record.last_seq:
                raise RunIntegrityError("Terminal seq exceeds durable watermark")
            connection.execute(
                """
                UPDATE session_runs
                SET terminal_seq=?, canonical_event_id=?, status=?, ended_at=?,
                    finalized_at=?, error_code=?, functional_status=?,
                    functional_error_code=?
                WHERE run_id=?
                """,
                (
                    terminal_seq,
                    canonical_event_id,
                    status.value,
                    now,
                    now,
                    error_code,
                    functional_status.value if functional_status is not None else None,
                    functional_error_code,
                    run_id,
                ),
            )
            updated = self._select_run(connection, run_id)
            if updated is None:
                raise RunIntegrityError("Finalized run cannot be read back")
            return updated

        return self._transaction(operation)

    def _get_run_sync(
        self,
        run_id: str,
        key: SessionKey | None,
    ) -> RunRecord | None:
        with self._lock:
            record = self._select_run(self._connect(), run_id)
            if record is None:
                return None
            if key is not None and record.key != key:
                return None
            return record

    def _get_active_run_from_connection(
        self,
        connection: sqlite3.Connection,
        key: SessionKey,
    ) -> RunRecord | None:
        row = connection.execute(
            """
            SELECT * FROM session_runs
            WHERE session_app=? AND session_user=? AND session_id=?
              AND status IN ('STARTING', 'RUNNING')
            ORDER BY started_at DESC LIMIT 1
            """,
            (key.app_name, key.user_id, key.session_id),
        ).fetchone()
        return self._row_to_run(row) if row is not None else None

    def _get_active_run_sync(self, key: SessionKey) -> RunRecord | None:
        with self._lock:
            return self._get_active_run_from_connection(self._connect(), key)

    def _list_runs_sync(self, key: SessionKey, limit: int) -> list[RunRecord]:
        limit = min(max(limit, 1), 500)
        with self._lock:
            rows = self._connect().execute(
                """
                SELECT * FROM session_runs
                WHERE session_app=? AND session_user=? AND session_id=?
                ORDER BY started_at DESC LIMIT ?
                """,
                (key.app_name, key.user_id, key.session_id, limit),
            ).fetchall()
            return [self._row_to_run(row) for row in rows]

    def _list_active_runs_sync(self) -> list[RunRecord]:
        with self._lock:
            rows = self._connect().execute(
                """
                SELECT * FROM session_runs
                WHERE status IN ('STARTING', 'RUNNING')
                ORDER BY started_at
                """
            ).fetchall()
            return [self._row_to_run(row) for row in rows]

    def _list_events_sync(
        self,
        run_id: str,
        key: SessionKey,
        after_seq: int,
        limit: int,
        through_seq: int | None = None,
    ) -> list[RunEventRecord]:
        if after_seq < 0:
            raise ValueError("after_seq must be non-negative")
        if through_seq is not None and through_seq < after_seq:
            raise ValueError("through_seq must not precede after_seq")
        limit = min(max(limit, 1), 2000)
        with self._lock:
            connection = self._connect()
            record = self._select_run(connection, run_id)
            if record is None or record.key != key:
                raise RunNotFoundError(run_id)
            rows = connection.execute(
                """
                SELECT run_id, seq, event_id, event_json, created_at
                FROM session_run_events
                WHERE run_id=? AND seq>? AND (? IS NULL OR seq<=?)
                ORDER BY seq LIMIT ?
                """,
                (run_id, after_seq, through_seq, through_seq, limit),
            ).fetchall()
            return [self._row_to_event(row) for row in rows]

    def _delete_session_data_sync(
        self,
        key: SessionKey,
    ) -> RunJournalDeleteResult:
        def operation(connection: sqlite3.Connection) -> RunJournalDeleteResult:
            active = self._get_active_run_from_connection(connection, key)
            if active is not None:
                raise ActiveRunError(active)
            records = [self._row_to_run(row) for row in connection.execute(
                "SELECT * FROM session_runs WHERE session_app=? AND session_user=? AND session_id=?",
                (key.app_name, key.user_id, key.session_id),
            )]
            now = time.time()
            reservation = self._deletion_reservation.get()
            if reservation is None:
                self._prune_dead_deletion_receipts(connection, now)
                retained = connection.execute("SELECT COUNT(*) FROM session_run_deletions").fetchone()[0]
                if retained + len(records) > self._deletion_receipt_limit:
                    raise RunDeletionCapacityError("Run deletion receipt capacity reached; no Run was deleted")
            for record in records:
                # This evidence and the cascading deletion share one SQLite
                # transaction. No prompt, Event, error text, SID or user is kept.
                values = self._deletion_values(record, now)
                if reservation is None:
                    connection.execute(
                        "INSERT INTO session_run_deletions VALUES (?, ?, ?, ?, ?, ?, 1, 'SESSION_DELETE', NULL, NULL)", values,
                    )
                else:
                    updated = connection.execute(
                        "UPDATE session_run_deletions SET deletion_kind='SESSION_DELETE', deleted_at=?, "
                        "reservation_id=NULL, reservation_owner_instance_id=NULL "
                        "WHERE run_id=? AND owner_instance_id=? AND session_key_hash=? AND terminal_seq IS ? "
                        "AND terminal_signature=? AND receipt_version=1 AND deletion_kind='DELETE_RESERVED' AND reservation_id=?",
                        (now, *values[:5], reservation),
                    )
                    if updated.rowcount != 1:
                        raise RunIntegrityError("Run deletion reservation no longer matches terminal metadata")
            event_row = connection.execute(
                """
                SELECT COUNT(*) AS event_count,
                       COALESCE(SUM(LENGTH(event_json)), 0) AS payload_bytes
                FROM session_run_events
                WHERE run_id IN (
                    SELECT run_id FROM session_runs
                    WHERE session_app=? AND session_user=? AND session_id=?
                )
                """,
                (key.app_name, key.user_id, key.session_id),
            ).fetchone()
            cursor = connection.execute(
                """
                DELETE FROM session_runs
                WHERE session_app=? AND session_user=? AND session_id=?
                """,
                (key.app_name, key.user_id, key.session_id),
            )
            return RunJournalDeleteResult(
                runs_deleted=cursor.rowcount,
                run_events_deleted=int(event_row["event_count"]),
                event_payload_bytes_deleted=int(event_row["payload_bytes"]),
            )

        return self._transaction(operation)

    def _prune_terminal_runs_sync(self, older_than: float, limit: int) -> int:
        limit = min(max(limit, 1), 5000)

        def operation(connection: sqlite3.Connection) -> int:
            now = time.time()
            self._prune_dead_deletion_receipts(connection, now)
            records = [self._row_to_run(row) for row in connection.execute(
                """
                SELECT * FROM session_runs
                WHERE status IN ('COMPLETED', 'FAILED', 'CANCELLED')
                  AND finalized_at IS NOT NULL
                  AND finalized_at < ?
                  AND NOT EXISTS (
                      SELECT 1 FROM session_run_deletions AS deletion
                      WHERE deletion.run_id=session_runs.run_id
                        AND deletion.deletion_kind='DELETE_RESERVED'
                  )
                ORDER BY finalized_at LIMIT ?
                """,
                (older_than, limit),
            )]
            count = connection.execute("SELECT COUNT(*) FROM session_run_deletions").fetchone()[0]
            if count + len(records) > self._deletion_receipt_limit:
                raise RunDeletionCapacityError("Run deletion receipt capacity reached; no Run was pruned")
            for record in records:
                # A committed maintenance proof, not a Session deletion or a
                # callback reservation. Keep the schema-3 physical carrier and
                # bind the distinct logical cause in its terminal signature.
                connection.execute(
                    "INSERT INTO session_run_deletions VALUES (?, ?, ?, ?, ?, ?, 1, 'SESSION_DELETE', ?, NULL)",
                    (*self._deletion_values(record, now, deletion_kind="TERMINAL_PRUNE"), TERMINAL_PRUNE_MARKER),
                )
            cursor = connection.executemany(
                "DELETE FROM session_runs WHERE run_id=?", [(record.run_id,) for record in records],
            )
            if cursor.rowcount != len(records):
                raise RunIntegrityError("Terminal prune did not preserve its selected journal identity")
            return len(records)

        return self._transaction(operation)

    def _prune_runtime_instances_sync(self, older_than: float, limit: int) -> int:
        limit = min(max(limit, 1), 5000)

        def operation(connection: sqlite3.Connection) -> int:
            rows = connection.execute(
                """
                    SELECT candidate.* FROM runtime_instances AS candidate
                    WHERE COALESCE(candidate.stopped_at, candidate.heartbeat_at) < ?
                      AND NOT EXISTS (
                          SELECT 1 FROM session_runs AS run
                          WHERE run.owner_instance_id = candidate.instance_id
                            AND run.status IN ('STARTING', 'RUNNING')
                      )
                    ORDER BY COALESCE(candidate.stopped_at, candidate.heartbeat_at)
                """,
                (older_than,),
            )
            local_host = socket.gethostname()
            removable = []
            for row in rows:
                if self._owner_row_is_dead(row, older_than, local_host):
                    removable.append(row['instance_id'])
                    if len(removable) >= limit:
                        break
            connection.executemany('DELETE FROM runtime_instances WHERE instance_id=?', [(item,) for item in removable])
            return len(removable)

        return self._transaction(operation)


__all__ = ["SQLiteRunStore"]
