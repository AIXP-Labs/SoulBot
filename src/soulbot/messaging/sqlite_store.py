"""SQLite-backed storage for AgentMessageEntry.

Mirrors scheduler/sqlite_store.py in style. Lives in its own DB file
(soulbot_messages.db) for independent backup and failure isolation.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import hashlib
import os
import time
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path

from .._json import loads_strict
from ..observability.trace_carrier import (
    decode_trace_carrier,
    encode_trace_carrier,
    normalize_trace_carrier,
)
from ..privacy import opaque_runtime_ref, public_exception_summary
from .message_entry import (
    STATUS_PENDING,
    STATUS_PROCESSING,
    STATUS_DELIVERED,
    STATUS_CANCELLED,
    AgentMessageEntry,
    TERMINAL_STATUSES,
    TerminalMessageUpdate,
)

logger = logging.getLogger(__name__)


def _dump_json(value: object) -> str:
    """Serialize durable payloads as standards-compliant JSON."""
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _load_json(payload: str) -> object:
    """Decode durable JSON without accepting ambiguous extensions."""
    return loads_strict(payload)

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS agent_messages (
    id            TEXT PRIMARY KEY,
    from_agent    TEXT NOT NULL,
    to_agent      TEXT NOT NULL,
    aisop         TEXT NOT NULL DEFAULT '[]',
    status        TEXT NOT NULL DEFAULT 'pending',
    reply_mode    TEXT NOT NULL DEFAULT 'none',
    parent_id     TEXT,
    depth         INTEGER NOT NULL DEFAULT 0,
    origin_channel TEXT NOT NULL DEFAULT '',
    origin_user    TEXT NOT NULL DEFAULT '',
    otel_headers   TEXT NOT NULL DEFAULT '{}',
    created_at    TEXT NOT NULL,
    delivered_at  TEXT,
    result        TEXT,
    error         TEXT
);
"""

_CREATE_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_messages_from ON agent_messages(from_agent, created_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_messages_to ON agent_messages(to_agent, status);",
    "CREATE INDEX IF NOT EXISTS idx_messages_parent ON agent_messages(parent_id);",
    "CREATE INDEX IF NOT EXISTS idx_messages_status_created ON agent_messages(status, created_at);",
]

# B1.1 audit fix (v1.8): single-row table acting as advisory lock for
# multi-process restore() safety. holder_pid + acquired_at let us detect
# stale locks (e.g. crashed worker) and reclaim after STALE_LOCK_SECONDS.
_CREATE_LOCK_TABLE = """
CREATE TABLE IF NOT EXISTS agent_messages_locks (
    name        TEXT PRIMARY KEY,
    holder_pid  INTEGER NOT NULL,
    acquired_at REAL NOT NULL
);
"""
_RESTORE_LOCK_NAME = "restore"
_STALE_LOCK_SECONDS = 600  # 10 minutes
_ADMISSION_PREFIX = 'message.admission.v1:'
_EXECUTION_PREFIX = 'message.execution.v1:'
_EXECUTION_CALL: ContextVar[tuple | None] = ContextVar('message_execution_call', default=None)
_RESTORE_OWNER_PREFIX = 'message.restore-owner.v1:'
_RESTORE_CALL: ContextVar[tuple[str, bool] | None] = ContextVar('message_restore_call', default=None)


def _identity(entry: AgentMessageEntry) -> str:
    """Body-free digest of immutable request identity, not terminal fields."""
    values = (entry.id, entry.from_agent, entry.to_agent, entry.aisop, entry.reply_mode,
              entry.parent_id, entry.depth, entry.origin_channel, entry.origin_user,
              normalize_trace_carrier(entry.otel_headers), entry.created_at)
    raw = json.dumps(values, ensure_ascii=False, sort_keys=True, allow_nan=False).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def _id_digest(entry_id: str) -> str:
    return hashlib.sha256(entry_id.encode('utf-8')).hexdigest()


def _prefix_range(prefix: str) -> tuple[str, str]:
    # Operational namespaces end in ASCII ':'. The next code point bounds
    # exactly that prefix while using SQLite's existing primary-key index.
    if not prefix.endswith(':'):
        raise ValueError('Invalid message metadata prefix')
    return prefix, prefix[:-1] + ';'


def _hex(value: str, length: int) -> bool:
    return isinstance(value, str) and len(value) == length and all(char in '0123456789abcdef' for char in value)


def _execution_owner_alive(pid: int) -> bool:
    try:
        return _pid_is_alive(pid)
    except Exception:
        # Inability to prove death never authorizes crash recovery.
        return True


class _MessageSnapshot(list):
    """List-compatible rows and atomic admission identities; no DTO mutation."""

    def __init__(self):
        super().__init__()
        self.admissions: dict[int, tuple[str, str | None]] = {}


def _pid_is_alive(pid: int) -> bool:
    """Best-effort local PID liveness check without adding a dependency."""
    import os

    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        process_query_limited_information = 0x1000
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.GetExitCodeProcess.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(
            process_query_limited_information,
            False,
            pid,
        )
        if handle:
            try:
                exit_code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(
                    handle,
                    ctypes.byref(exit_code),
                ):
                    return True
                return exit_code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        # Access denied still proves that a process owns the PID.
        return ctypes.get_last_error() == 5

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        # Fail closed on an unfamiliar platform error: duplicate delivery is
        # worse than requiring an operator to clear a stale advisory row.
        return True
    return True


class SqliteMessageStore:
    """SQLite-backed storage for AgentMessageEntry."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._ensure_table()

    request_identity = staticmethod(_identity)

    @staticmethod
    def _restore_owner(conn, lease):
        rows = conn.execute('SELECT * FROM agent_messages_locks WHERE name>=? AND name<?',
                            ('message.restore-owner.', 'message.restore-owner/')).fetchall()
        if not rows:
            return None  # A legacy restore lease has no Service identity.
        if len(rows) != 1 or lease is None:
            raise RuntimeError('Ambiguous message restore owner')
        row = rows[0]
        owner = row['name'][len(_RESTORE_OWNER_PREFIX):]
        if (not row['name'].startswith(_RESTORE_OWNER_PREFIX) or not _hex(owner, 32)
                or row['holder_pid'] != lease['holder_pid']
                or row['acquired_at'] != lease['acquired_at']):
            raise RuntimeError('Message restore owner identity mismatch')
        return owner

    @staticmethod
    def _write_restore_owner(conn, owner, pid, acquired_at):
        conn.execute('DELETE FROM agent_messages_locks WHERE name>=? AND name<?',
                     _prefix_range(_RESTORE_OWNER_PREFIX))
        if owner is not None:
            conn.execute('INSERT INTO agent_messages_locks VALUES (?,?,?)',
                         (_RESTORE_OWNER_PREFIX + owner, pid, acquired_at))

    def try_acquire_restore_lock_owned(self, owner: str, *, allow_existing: bool = False) -> bool:
        """Keep the public no-argument acquisition as the real fault boundary."""
        if not _hex(owner, 32):
            raise ValueError('Invalid message restore owner')
        token = _RESTORE_CALL.set((owner, allow_existing))
        try:
            return self.try_acquire_restore_lock()
        finally:
            _RESTORE_CALL.reset(token)

    def release_restore_lock_owned(self, owner: str) -> None:
        """Release only this Service's lease; another Service is never ours."""
        if not _hex(owner, 32):
            raise ValueError('Invalid message restore owner')
        token = _RESTORE_CALL.set((owner, False))
        try:
            self.release_restore_lock()
            conn = self._connect()
            try:
                conn.execute('BEGIN')
                lease = conn.execute('SELECT * FROM agent_messages_locks WHERE name=?',
                                     (_RESTORE_LOCK_NAME,)).fetchone()
                if self._restore_owner(conn, lease) == owner:
                    raise RuntimeError('Message restore lease release is unconfirmed')
            finally:
                conn.close()
        finally:
            _RESTORE_CALL.reset(token)

    @staticmethod
    def _admission(conn, entry: AgentMessageEntry) -> str | None:
        prefix = _ADMISSION_PREFIX + _id_digest(entry.id) + ':'
        rows = conn.execute('SELECT name, holder_pid FROM agent_messages_locks WHERE name>=? AND name<?',
                            _prefix_range(prefix)).fetchall()
        if not rows:
            return None  # pre-owner metadata legacy row
        if len(rows) != 1:
            raise RuntimeError('Ambiguous message admission identity')
        parts = rows[0]['name'][len(prefix):].split(':')
        if (len(parts) != 2 or not _hex(parts[0], 64) or not _hex(parts[1], 32)
                or rows[0]['holder_pid'] != 0 or parts[0] != _identity(entry)):
            raise RuntimeError('Message admission identity mismatch')
        return parts[1]

    @staticmethod
    def _execution_rows(conn, entry_id: str):
        prefix = _EXECUTION_PREFIX + _id_digest(entry_id) + ':'
        rows = conn.execute('SELECT * FROM agent_messages_locks WHERE name>=? AND name<?',
                            _prefix_range(prefix)).fetchall()
        result = []
        for row in rows:
            parts = row['name'][len(_EXECUTION_PREFIX):].split(':')
            if (len(parts) != 5 or not _hex(parts[0], 64) or not _hex(parts[1], 64)
                    or not (parts[2] == 'legacy' or _hex(parts[2], 32))
                    or not _hex(parts[3], 32) or not _hex(parts[4], 32)
                    or type(row['holder_pid']) is not int or row['holder_pid'] < 0):
                raise RuntimeError('Unrecognized message execution identity')
            result.append((row, parts))
        return result

    @staticmethod
    def _execution_key(entry: AgentMessageEntry, admission: str | None, owner: str, claim: str):
        if not _hex(owner, 32) or not _hex(claim, 32):
            raise ValueError('Invalid message execution owner')
        return (_EXECUTION_PREFIX + _id_digest(entry.id) + ':' + _identity(entry) + ':'
                + (admission or 'legacy') + ':' + owner + ':' + claim)

    @staticmethod
    def snapshot_admission(entries, entry: AgentMessageEntry) -> str | None:
        if not isinstance(entries, _MessageSnapshot):
            raise RuntimeError('Message snapshot has no admission identity')
        identity, token = entries.admissions[id(entry)]
        if identity != _identity(entry):
            raise RuntimeError('Message snapshot identity changed')
        return token

    @classmethod
    def _live_execution(cls, conn, entry: AgentMessageEntry, admission: str | None) -> bool:
        live = False
        for row, parts in cls._execution_rows(conn, entry.id):
            if parts[1] != _identity(entry) or parts[2] != (admission or 'legacy'):
                raise RuntimeError('Message execution belongs to another admission')
            if row['holder_pid'] > 0 and _execution_owner_alive(row['holder_pid']):
                live = True
        return live

    @classmethod
    def _delete_metadata(cls, conn, entry_id: str) -> None:
        for prefix in (_ADMISSION_PREFIX, _EXECUTION_PREFIX):
            conn.execute('DELETE FROM agent_messages_locks WHERE name>=? AND name<?',
                         _prefix_range(prefix + _id_digest(entry_id) + ':'))

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def save_entry(self, entry: AgentMessageEntry) -> str:
        """Insert a new entry and return its opaque admission token.

        Existing callers may continue ignoring the return value. The token is
        operational metadata, never a public message/receiver payload field.
        """
        conn = self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            existing = conn.execute('SELECT 1 FROM agent_messages WHERE id=?', (entry.id,)).fetchone()
            if existing is None:
                for claim, _parts in self._execution_rows(conn, entry.id):
                    if claim['holder_pid'] > 0 and _execution_owner_alive(claim['holder_pid']):
                        raise sqlite3.IntegrityError('Message id still has an active execution')
                prefix = _ADMISSION_PREFIX + _id_digest(entry.id) + ':'
                for metadata in conn.execute('SELECT name,holder_pid FROM agent_messages_locks WHERE name>=? AND name<?',
                                             _prefix_range(prefix)).fetchall():
                    parts = metadata['name'][len(prefix):].split(':')
                    if (len(parts) != 2 or not _hex(parts[0], 64) or not _hex(parts[1], 32)
                            or metadata['holder_pid'] != 0):
                        raise RuntimeError('Unrecognized orphan message admission')
                self._delete_metadata(conn, entry.id)
            token = uuid.uuid4().hex
            conn.execute(
                """INSERT INTO agent_messages
                   (id, from_agent, to_agent, aisop, status, reply_mode,
                    parent_id, depth, origin_channel, origin_user, otel_headers,
                    created_at, delivered_at, result, error)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                self._entry_to_row(entry),
            )
            conn.execute('INSERT INTO agent_messages_locks (name,holder_pid,acquired_at) VALUES (?,?,?)',
                         (_ADMISSION_PREFIX + _id_digest(entry.id) + ':' + _identity(entry) + ':' + token,
                          0, time.time()))
            conn.commit()
            return token
        finally:
            conn.close()

    def claim_entry(self, entry_id: str) -> bool:
        """Acknowledge one PENDING -> PROCESSING commit before receiver dispatch."""
        conn = self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            context = _EXECUTION_CALL.get()
            if context is not None:
                store, expected_id, identity, admission, owner, claim = context
                if store is not self or expected_id != entry_id:
                    raise RuntimeError('Message execution context mismatch')
                found = conn.execute('SELECT * FROM agent_messages WHERE id=?', (entry_id,)).fetchone()
                if found is None:
                    return False
                current = self._row_to_entry(found)
                if _identity(current) != identity or self._admission(conn, current) != admission:
                    return False
            cursor = conn.execute(
                "UPDATE agent_messages SET status=? WHERE id=? AND status=?",
                (STATUS_PROCESSING, entry_id, STATUS_PENDING),
            )
            claimed = cursor.rowcount == 1
            if claimed and context is not None:
                conn.execute('INSERT INTO agent_messages_locks (name,holder_pid,acquired_at) VALUES (?,?,?)',
                             (self._execution_key(current, admission, owner, claim), os.getpid(), time.time()))
            conn.commit()
            return claimed
        finally:
            conn.close()

    def claim_entry_owned(self, entry: AgentMessageEntry, admission: str | None,
                          owner: str, claim: str) -> bool:
        """Bind only this synchronous claim call; preserve claim_entry(id) ABI."""
        token = _EXECUTION_CALL.set((self, entry.id, _identity(entry), admission, owner, claim))
        try:
            return self.claim_entry(entry.id)
        finally:
            _EXECUTION_CALL.reset(token)

    def update_entry_owned(self, entry: TerminalMessageUpdate, context: tuple) -> None:
        token = _EXECUTION_CALL.set((self, entry.id, *context))
        try:
            self.update_entry(entry)
        finally:
            _EXECUTION_CALL.reset(token)

    def get_entry_owned(self, entry_id: str, context: tuple):
        token = _EXECUTION_CALL.set((self, entry_id, *context))
        try:
            return self.get_entry(entry_id)
        finally:
            _EXECUTION_CALL.reset(token)

    def _validate_call(self, conn, entry_id: str, current: AgentMessageEntry) -> None:
        context = _EXECUTION_CALL.get()
        if context is not None:
            store, expected_id, identity, admission, _owner, _claim = context
            if (store is not self or expected_id != entry_id or _identity(current) != identity
                    or self._admission(conn, current) != admission):
                raise RuntimeError('Message operation admission identity mismatch')

    def retire_execution_claim(self, entry: AgentMessageEntry, admission: str | None,
                               owner: str, claim: str) -> None:
        """Only the settled execution owner may retire its exact claim."""
        name = self._execution_key(entry, admission, owner, claim)
        conn = self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT status FROM agent_messages WHERE id=?', (entry.id,)).fetchone()
            if row is None or row['status'] in TERMINAL_STATUSES:
                conn.execute('DELETE FROM agent_messages_locks WHERE name=? AND holder_pid IN (?,0)',
                             (name, os.getpid()))
            else:
                conn.execute('UPDATE agent_messages_locks SET holder_pid=0 WHERE name=? AND holder_pid=?',
                             (name, os.getpid()))
            conn.commit()
        finally:
            conn.close()

    def retire_owner_claims(self, owner: str) -> None:
        """Called after this Service's receiver/iterator/finalizer drain only."""
        if not _hex(owner, 32):
            raise ValueError('Invalid message owner')
        conn = self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            rows = conn.execute('SELECT name FROM agent_messages_locks WHERE name>=? AND name<? AND name LIKE ?',
                                (*_prefix_range(_EXECUTION_PREFIX), '%:' + owner + ':%')).fetchall()
            for row in rows:
                parts = row['name'][len(_EXECUTION_PREFIX):].split(':')
                if (len(parts) != 5 or parts[3] != owner or not _hex(parts[0], 64)
                        or not _hex(parts[1], 64) or not (parts[2] == 'legacy' or _hex(parts[2], 32))
                        or not _hex(parts[4], 32)):
                    raise RuntimeError('Unrecognized owned message claim')
                conn.execute('UPDATE agent_messages_locks SET holder_pid=0 WHERE name=? AND holder_pid=?',
                             (row['name'], os.getpid()))
            conn.commit()
        finally:
            conn.close()

    def cancel_pending_admission(self, entry: AgentMessageEntry, admission: str,
                                 *, error: str = 'service_closed'):
        """Shutdown cleanup never cancels a replacement's processing/terminal row."""
        if not _hex(admission, 32):
            raise RuntimeError('Message shutdown admission identity is unconfirmed')
        conn = self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            found = conn.execute('SELECT * FROM agent_messages WHERE id=?', (entry.id,)).fetchone()
            if found is None:
                return None, False
            current = self._row_to_entry(found)
            if _identity(current) != _identity(entry) or self._admission(conn, current) != admission:
                raise RuntimeError('Message admission was replaced')
            changed = current.status == STATUS_PENDING
            if changed:
                conn.execute('UPDATE agent_messages SET status=?,delivered_at=?,error=? WHERE id=? AND status=?',
                             (STATUS_CANCELLED, datetime.now(timezone.utc).isoformat(), error,
                              entry.id, STATUS_PENDING))
            result = self._row_to_entry(conn.execute('SELECT * FROM agent_messages WHERE id=?', (entry.id,)).fetchone())
            conn.commit()
            return result, changed
        finally:
            conn.close()

    def recover_processing(self, entry: AgentMessageEntry, admission: str | None):
        """Settle only an unchanged orphan; a live/unknown execution is not a crash."""
        conn = self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            found = conn.execute('SELECT * FROM agent_messages WHERE id=?', (entry.id,)).fetchone()
            if found is None:
                return None, False
            current = self._row_to_entry(found)
            if _identity(current) != _identity(entry) or self._admission(conn, current) != admission:
                raise RuntimeError('Message recovery admission was replaced')
            recovered = False
            if current.status == STATUS_PROCESSING and not self._live_execution(conn, current, admission):
                conn.execute('UPDATE agent_messages SET status=?,delivered_at=?,result=NULL,error=? '
                             'WHERE id=? AND status=?',
                             ('failed', datetime.now(timezone.utc).isoformat(), 'shutdown_or_crash',
                              entry.id, STATUS_PROCESSING))
                for row, _parts in self._execution_rows(conn, entry.id):
                    conn.execute('DELETE FROM agent_messages_locks WHERE name=?', (row['name'],))
                recovered = True
            result = self._row_to_entry(conn.execute('SELECT * FROM agent_messages WHERE id=?', (entry.id,)).fetchone())
            conn.commit()
            return result, recovered
        finally:
            conn.close()

    def update_entry(self, entry: AgentMessageEntry | TerminalMessageUpdate) -> None:
        """UPDATE a single entry by id."""
        if isinstance(entry, TerminalMessageUpdate):
            self._update_terminal(entry)
            return
        conn = self._connect()
        try:
            cursor = conn.execute(
                """UPDATE agent_messages SET
                   from_agent=?, to_agent=?, aisop=?, status=?, reply_mode=?,
                   parent_id=?, depth=?, origin_channel=?, origin_user=?,
                   otel_headers=?, created_at=?, delivered_at=?, result=?, error=?
                   WHERE id=?""",
                (
                    entry.from_agent,
                    entry.to_agent,
                    _dump_json(entry.aisop),
                    entry.status,
                    entry.reply_mode,
                    entry.parent_id,
                    entry.depth,
                    entry.origin_channel,
                    entry.origin_user,
                    encode_trace_carrier(entry.otel_headers),
                    entry.created_at,
                    entry.delivered_at,
                    entry.result,
                    entry.error,
                    entry.id,
                ),
            )
            if cursor.rowcount != 1:
                conn.rollback()
                raise KeyError(f"Message entry not found: {entry.id}")
            conn.commit()
        finally:
            conn.close()

    def cancel_entry(self, entry_id: str) -> AgentMessageEntry | None:
        """Commit cancellation only while nonterminal; return the winning row.

        This is a durable transition, not a claim that a receiver was stopped.
        Terminal facts and immutable request fields are never rewritten here.
        """
        conn = self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            conn.execute(
                'UPDATE agent_messages SET status=?, delivered_at=? '
                'WHERE id=? AND status IN (?, ?)',
                (STATUS_CANCELLED, datetime.now(timezone.utc).isoformat(), entry_id,
                 STATUS_PENDING, STATUS_PROCESSING),
            )
            row = conn.execute('SELECT * FROM agent_messages WHERE id=?', (entry_id,)).fetchone()
            result = self._row_to_entry(row) if row is not None else None
            conn.commit()
            return result
        finally:
            conn.close()

    def _update_terminal(self, entry: TerminalMessageUpdate) -> None:
        """Write only terminal facts; do not overwrite a concurrent terminal row."""
        if entry.status not in TERMINAL_STATUSES:
            raise ValueError("Expected a terminal message status")
        conn = self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            found = conn.execute('SELECT * FROM agent_messages WHERE id=?', (entry.id,)).fetchone()
            if found is None:
                raise KeyError(f"Message entry not found: {entry.id}")
            self._validate_call(conn, entry.id, self._row_to_entry(found))
            cursor = conn.execute(
                "UPDATE agent_messages SET status=?, delivered_at=?, result=?, error=? "
                "WHERE id=? AND status=?",
                (entry.status, entry.delivered_at, entry.result, entry.error, entry.id, STATUS_PROCESSING),
            )
            if cursor.rowcount != 1:
                row = conn.execute("SELECT * FROM agent_messages WHERE id=?", (entry.id,)).fetchone()
                if row is None:
                    raise KeyError(f"Message entry not found: {entry.id}")
                if not entry.matches(self._row_to_entry(row)):
                    raise RuntimeError("Message terminal update conflicts with durable state")
            conn.commit()
        finally:
            conn.close()

    def get_entry(self, entry_id: str) -> AgentMessageEntry | None:
        """Get a single entry by id."""
        conn = self._connect()
        try:
            conn.execute('BEGIN')
            row = conn.execute(
                "SELECT * FROM agent_messages WHERE id=?", (entry_id,)
            ).fetchone()
            if row is None:
                return None
            current = self._row_to_entry(row)
            self._validate_call(conn, entry_id, current)
            return current
        finally:
            conn.close()

    def list_entries(
        self,
        *,
        status: str | None = None,
        from_agent: str | None = None,
        to_agent: str | None = None,
        parent_id: str | None = None,
        limit: int = 100,
    ) -> list[AgentMessageEntry]:
        """List entries with optional filters, ordered by created_at DESC."""
        try:
            bounded_limit = max(1, min(int(limit), 1000))
        except (TypeError, ValueError) as exc:
            raise ValueError("limit must be an integer") from exc

        conn = self._connect()
        try:
            conn.execute('BEGIN')
            rows = conn.execute(
                "SELECT * FROM agent_messages "
                "WHERE (? IS NULL OR status=?) "
                "AND (? IS NULL OR from_agent=?) "
                "AND (? IS NULL OR to_agent=?) "
                "AND (? IS NULL OR parent_id=?) "
                "ORDER BY created_at DESC LIMIT ?",
                (
                    status,
                    status,
                    from_agent,
                    from_agent,
                    to_agent,
                    to_agent,
                    parent_id,
                    parent_id,
                    bounded_limit,
                ),
            ).fetchall()
            entries = _MessageSnapshot()
            for row in rows:
                try:
                    entry = self._row_to_entry(row)
                    admission = self._admission(conn, entry)
                    entries.append(entry)
                    entries.admissions[id(entry)] = (_identity(entry), admission)
                except (json.JSONDecodeError, KeyError, TypeError, ValueError, RecursionError) as exc:
                    logger.warning(
                        "Skipping corrupt persisted message row: %s",
                        public_exception_summary(exc),
                    )
            return entries
        finally:
            conn.close()

    def delete_entry(self, entry_id: str) -> bool:
        """Delete a single entry. Returns True if a row was removed."""
        conn = self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            found = conn.execute('SELECT * FROM agent_messages WHERE id=?', (entry_id,)).fetchone()
            if found is not None:
                entry = self._row_to_entry(found)
                if self._live_execution(conn, entry, self._admission(conn, entry)):
                    return False
            cursor = conn.execute(
                "DELETE FROM agent_messages WHERE id=?", (entry_id,)
            )
            if cursor.rowcount:
                self._delete_metadata(conn, entry_id)
            conn.commit()
            return cursor.rowcount > 0
        finally:
            conn.close()

    def delete_terminal_before(self, cutoff_iso: str) -> int:
        """Delete entries with terminal status created before cutoff_iso.

        Used by AgentMessageService.cleanup().
        Pending / processing entries are NEVER deleted (audit safety).
        Returns number of rows deleted.

        W1 audit fix (v1.10): also runs ``PRAGMA wal_checkpoint(PASSIVE)``
        opportunistically after deletion to prevent unbounded WAL file
        growth in high-volume deployments. PASSIVE mode never blocks
        readers / writers; if checkpoint cannot complete, it just returns
        without error.
        """
        terminal_list = tuple(sorted(TERMINAL_STATUSES))
        if len(terminal_list) != 3:
            raise RuntimeError("terminal message status set must contain three values")
        conn = self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            candidates = conn.execute(
                "SELECT * FROM agent_messages "
                "WHERE status IN (?, ?, ?) AND created_at < ?",
                (*terminal_list, cutoff_iso),
            ).fetchall()
            deleted = 0
            for found in candidates:
                entry = self._row_to_entry(found)
                if self._live_execution(conn, entry, self._admission(conn, entry)):
                    continue
                deleted += conn.execute('DELETE FROM agent_messages WHERE id=?', (entry.id,)).rowcount
                self._delete_metadata(conn, entry.id)
            conn.commit()
            try:
                conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
            except sqlite3.OperationalError as exc:
                logger.debug(
                    "wal_checkpoint skipped: %s",
                    public_exception_summary(exc),
                )
            return deleted
        finally:
            conn.close()

    def count(self, *, status: str | None = None) -> int:
        """Count entries, optionally filtered by status."""
        conn = self._connect()
        try:
            if status is not None:
                row = conn.execute(
                    "SELECT COUNT(*) AS c FROM agent_messages WHERE status=?",
                    (status,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) AS c FROM agent_messages"
                ).fetchone()
            return int(row["c"]) if row else 0
        finally:
            conn.close()

    def status_counts(self) -> dict[str, int]:
        """Return a transactionally consistent count for every status."""
        counts = {
            "pending": 0,
            "processing": 0,
            "delivered": 0,
            "failed": 0,
            "cancelled": 0,
            "total": 0,
        }
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS c FROM agent_messages GROUP BY status"
            ).fetchall()
            for row in rows:
                count = int(row["c"])
                counts["total"] += count
                if row["status"] in counts:
                    counts[row["status"]] = count
            return counts
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _ensure_table(self) -> None:
        conn = self._connect()
        try:
            # F5 audit fix (v1.9): integrity check on startup. Logs warning
            # if the WAL/SHM is corrupted so operators see it at boot rather
            # than via cryptic query errors at first read.
            try:
                row = conn.execute("PRAGMA integrity_check").fetchone()
                if row and row[0] != "ok":
                    logger.warning(
                        "SQLite integrity_check reported a problem (database_ref=%s); "
                        "consider restoring from backup.",
                        opaque_runtime_ref(self._db_path),
                    )
            except sqlite3.OperationalError as exc:
                logger.warning(
                    "Could not run PRAGMA integrity_check (database_ref=%s): %s",
                    opaque_runtime_ref(self._db_path),
                    public_exception_summary(exc),
                )
            conn.execute(_CREATE_TABLE)
            columns = {
                row[1] for row in conn.execute("PRAGMA table_info(agent_messages)")
            }
            if "origin_channel" not in columns:
                conn.execute(
                    "ALTER TABLE agent_messages "
                    "ADD COLUMN origin_channel TEXT NOT NULL DEFAULT ''"
                )
            if "origin_user" not in columns:
                conn.execute(
                    "ALTER TABLE agent_messages "
                    "ADD COLUMN origin_user TEXT NOT NULL DEFAULT ''"
                )
            if "otel_headers" not in columns:
                try:
                    conn.execute(
                        "ALTER TABLE agent_messages ADD COLUMN "
                        "otel_headers TEXT NOT NULL DEFAULT '{}'"
                    )
                except sqlite3.OperationalError as exc:
                    if "duplicate column name" not in str(exc).casefold():
                        raise
            conn.execute(_CREATE_LOCK_TABLE)  # B1.1 audit fix
            for idx_sql in _CREATE_INDEXES:
                conn.execute(idx_sql)
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Multi-process restore lock (B1.1 audit fix, v1.8)
    # ------------------------------------------------------------------

    def try_acquire_restore_lock(self) -> bool:
        """Attempt to claim the restore advisory lock.

        Returns True if THIS process now owns the lock, False if another
        live process holds it. An expired lock is reclaimed only after its
        recorded local process is no longer alive.

        Uses ``BEGIN IMMEDIATE`` to make the read-then-write atomic so
        two workers calling this concurrently don't both win.
        """
        import os
        import time as _time
        my_pid = os.getpid()
        now = _time.time()
        cutoff = now - _STALE_LOCK_SECONDS

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT holder_pid, acquired_at FROM agent_messages_locks WHERE name=?",
                (_RESTORE_LOCK_NAME,),
            ).fetchone()
            context = _RESTORE_CALL.get()
            owner = context[0] if context else None
            existing_owner = self._restore_owner(conn, row)
            if (row is not None and context is not None and context[1]
                    and existing_owner == owner and row['holder_pid'] == my_pid):
                conn.rollback()
                return True
            if row is None:
                conn.execute(
                    "INSERT INTO agent_messages_locks (name, holder_pid, acquired_at) "
                    "VALUES (?, ?, ?)",
                    (_RESTORE_LOCK_NAME, my_pid, now),
                )
                self._write_restore_owner(conn, owner, my_pid, now)
                conn.commit()
                return True
            if row["acquired_at"] < cutoff and not _pid_is_alive(
                int(row["holder_pid"])
            ):
                # Expired lease whose owner is no longer alive — reclaim.
                conn.execute(
                    "UPDATE agent_messages_locks SET holder_pid=?, acquired_at=? "
                    "WHERE name=?",
                    (my_pid, now, _RESTORE_LOCK_NAME),
                )
                self._write_restore_owner(conn, owner, my_pid, now)
                conn.commit()
                logger.warning(
                    "Reclaimed stale restore lock (was held by pid %s for %.0fs)",
                    row["holder_pid"], now - row["acquired_at"],
                )
                return True
            if row["acquired_at"] < cutoff:
                logger.warning(
                    "Restore lock lease is old but holder pid %s is still alive; "
                    "refusing duplicate restore",
                    row["holder_pid"],
                )
            conn.rollback()
            return False
        except sqlite3.DatabaseError as exc:
            # W4 audit fix (v1.10): broaden to DatabaseError so
            # IntegrityError, ProgrammingError, etc. also degrade
            # gracefully (treat as "held by another holder") instead of
            # crashing service init. OperationalError covers the common
            # `database is locked` path.
            logger.info(
                "restore lock contention: %s; treating as held",
                public_exception_summary(exc),
            )
            try:
                conn.rollback()
            except Exception as rollback_exc:
                logger.debug(
                    "Message restore lock rollback failed: %s",
                    public_exception_summary(rollback_exc),
                )
            return False
        finally:
            conn.close()

    def release_restore_lock(self) -> None:
        """Release the restore lock held by this process. Best-effort."""
        import os
        my_pid = os.getpid()
        conn = self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            lease = conn.execute('SELECT * FROM agent_messages_locks WHERE name=?',
                                 (_RESTORE_LOCK_NAME,)).fetchone()
            existing_owner = self._restore_owner(conn, lease)
            context = _RESTORE_CALL.get()
            owner = context[0] if context else None
            if existing_owner != owner:
                # Bare legacy release is intentionally a no-op for an owned
                # lease, including another Service in this very same process.
                conn.rollback()
                return
            conn.execute(
                "DELETE FROM agent_messages_locks WHERE name=? AND holder_pid=?",
                (_RESTORE_LOCK_NAME, my_pid),
            )
            if lease is not None and lease['holder_pid'] == my_pid:
                self._write_restore_owner(conn, None, my_pid, lease['acquired_at'])
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _entry_to_row(entry: AgentMessageEntry) -> tuple:
        return (
            entry.id,
            entry.from_agent,
            entry.to_agent,
            _dump_json(entry.aisop),
            entry.status,
            entry.reply_mode,
            entry.parent_id,
            entry.depth,
            entry.origin_channel,
            entry.origin_user,
            encode_trace_carrier(entry.otel_headers),
            entry.created_at,
            entry.delivered_at,
            entry.result,
            entry.error,
        )

    @staticmethod
    def _row_to_entry(row: sqlite3.Row) -> AgentMessageEntry:
        aisop = _load_json(row["aisop"])
        if not isinstance(aisop, list):
            raise ValueError("message aisop is not a list")
        return AgentMessageEntry(
            id=row["id"],
            from_agent=row["from_agent"],
            to_agent=row["to_agent"],
            aisop=aisop,
            status=row["status"],
            reply_mode=row["reply_mode"],
            parent_id=row["parent_id"],
            depth=int(row["depth"]),
            origin_channel=row["origin_channel"],
            origin_user=row["origin_user"],
            otel_headers=decode_trace_carrier(row["otel_headers"]),
            created_at=row["created_at"],
            delivered_at=row["delivered_at"],
            result=row["result"],
            error=row["error"],
        )


# Re-export for convenience: STATUS_DELIVERED is referenced by service for
# typical "completed" filter queries.
__all__ = ["SqliteMessageStore", "STATUS_DELIVERED"]
