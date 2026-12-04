"""SQLite-backed storage for ScheduleEntry."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from pathlib import Path

from .._json import loads_strict
from ..observability.trace_carrier import (
    decode_trace_carrier,
    encode_trace_carrier,
)
from ..privacy import public_exception_summary
from .schedule_service import ScheduleEntry, _SCHEDULE_ID_RE

logger = logging.getLogger(__name__)

_MAX_MIGRATION_BYTES = 10 * 1024 * 1024


def _dump_json(value: object) -> str:
    """Serialize durable payloads as standards-compliant JSON."""
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _load_json(payload: str) -> object:
    """Decode durable JSON without accepting ambiguous extensions."""
    return loads_strict(payload)

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS schedules (
    id TEXT PRIMARY KEY,
    trigger_config TEXT NOT NULL,
    aisop TEXT NOT NULL DEFAULT '[]',
    task TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'active',
    origin_channel TEXT NOT NULL DEFAULT '',
    origin_user TEXT NOT NULL DEFAULT '',
    from_agent TEXT NOT NULL DEFAULT '',
    to_agent TEXT NOT NULL DEFAULT '',
    otel_headers TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    last_run TEXT,
    run_count INTEGER NOT NULL DEFAULT 0,
    last_result TEXT,
    last_error TEXT
);
"""

_CREATE_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_sched_status ON schedules(status);",
    "CREATE INDEX IF NOT EXISTS idx_sched_agent ON schedules(from_agent);",
]


class SqliteScheduleStore:
    """SQLite-backed storage for ScheduleEntry."""

    def __init__(self, db_path: str, *, migrate_json: str | None = None) -> None:
        self._db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._ensure_table()
        if migrate_json:
            self._migrate_from_json(migrate_json)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def save_entry(self, entry: ScheduleEntry) -> None:
        """INSERT OR REPLACE a single entry."""
        conn = self._connect()
        try:
            conn.execute(
                """INSERT OR REPLACE INTO schedules
                   (id, trigger_config, aisop, task, status,
                    origin_channel, origin_user, from_agent, to_agent, otel_headers,
                    created_at, last_run, run_count, last_result, last_error)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                self._entry_to_row(entry),
            )
            conn.commit()
        finally:
            conn.close()

    def update_entry(self, entry: ScheduleEntry) -> None:
        """UPDATE a single entry by id."""
        conn = self._connect()
        try:
            cursor = conn.execute(
                """UPDATE schedules SET
                   trigger_config=?, aisop=?, task=?, status=?,
                   origin_channel=?, origin_user=?, from_agent=?, to_agent=?,
                   otel_headers=?,
                   created_at=?, last_run=?, run_count=?, last_result=?, last_error=?
                   WHERE id=?""",
                (
                    _dump_json(entry.trigger_config),
                    _dump_json(entry.aisop),
                    _dump_json(entry.task),
                    entry.status,
                    entry.origin_channel,
                    entry.origin_user,
                    entry.from_agent,
                    entry.to_agent,
                    encode_trace_carrier(entry.otel_headers),
                    entry.created_at,
                    entry.last_run,
                    entry.run_count,
                    entry.last_result,
                    entry.last_error,
                    entry.id,
                ),
            )
            if cursor.rowcount != 1:
                conn.rollback()
                raise KeyError(f"Schedule entry not found: {entry.id}")
            conn.commit()
        finally:
            conn.close()

    def save_entry_if_unchanged(self, entry: ScheduleEntry, expected: ScheduleEntry) -> bool:
        """Update an exact existing row, normalizing only framework-owned maps.

        Recovery reads are deliberately outside the Service state lock. This
        short write transaction prevents their later terminal write from
        overwriting a newer acknowledged row or resurrecting a deleted ID.
        """
        if entry.id != expected.id:
            raise ValueError('Conditional schedule update requires the same id')
        expected_row = self._semantic_entry_row(expected)
        updated_row = self._entry_to_row(entry)
        conn = self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT * FROM schedules WHERE id=?', (entry.id,)).fetchone()
            if row is None or self._semantic_entry_row(self._row_to_entry(row)) != expected_row:
                conn.rollback()
                return False
            conn.execute(
                '''UPDATE schedules SET trigger_config=?, aisop=?, task=?, status=?,
                   origin_channel=?, origin_user=?, from_agent=?, to_agent=?, otel_headers=?,
                   created_at=?, last_run=?, run_count=?, last_result=?, last_error=? WHERE id=?''',
                (*updated_row[1:], updated_row[0]),
            )
            conn.commit()
            return True
        finally:
            conn.close()

    @classmethod
    def _semantic_entry_row(cls, entry: ScheduleEntry) -> tuple:
        """Host trigger/carrier maps are unordered; program/task payload is opaque."""
        row = list(cls._entry_to_row(entry))
        for index in (1, 9):
            row[index] = json.dumps(_load_json(row[index]), ensure_ascii=False,
                                    allow_nan=False, sort_keys=True)
        return tuple(row)

    def get_entry(self, entry_id: str) -> ScheduleEntry | None:
        """Get a single entry by id."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM schedules WHERE id=?", (entry_id,)
            ).fetchone()
            if row is None:
                return None
            return self._row_to_entry(row)
        finally:
            conn.close()

    def list_entries(self, status: str | None = None) -> list[ScheduleEntry]:
        """List entries, optionally filtered by status."""
        conn = self._connect()
        try:
            if status:
                rows = conn.execute(
                    "SELECT * FROM schedules WHERE status=? ORDER BY created_at",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM schedules ORDER BY created_at"
                ).fetchall()
            entries: list[ScheduleEntry] = []
            for row in rows:
                try:
                    entries.append(self._row_to_entry(row))
                except (json.JSONDecodeError, KeyError, TypeError, ValueError, RecursionError) as exc:
                    logger.warning(
                        "Skipping corrupt persisted schedule row: %s",
                        public_exception_summary(exc),
                    )
            return entries
        finally:
            conn.close()

    def delete_entry(self, entry_id: str) -> bool:
        """Delete a single entry. Returns True if found."""
        conn = self._connect()
        try:
            cursor = conn.execute("DELETE FROM schedules WHERE id=?", (entry_id,))
            conn.commit()
            return cursor.rowcount > 0
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Migration
    # ------------------------------------------------------------------

    def _migrate_from_json(self, json_path: str) -> int:
        """Atomically migrate a legacy JSON list, then rename it to ``.bak``."""
        source = Path(json_path)
        if not source.exists():
            return 0
        try:
            if source.stat().st_size > _MAX_MIGRATION_BYTES:
                logger.warning("Legacy schedule JSON exceeds the migration size limit")
                return 0
            with source.open(encoding="utf-8") as f:
                data = loads_strict(f.read())
        except (json.JSONDecodeError, OSError, RecursionError, ValueError) as exc:
            logger.warning(
                "Failed to read JSON for migration: %s",
                public_exception_summary(exc),
            )
            return 0

        if not isinstance(data, list):
            logger.warning("Legacy schedule JSON must contain a list")
            return 0

        entries: list[ScheduleEntry] = []
        for raw_item in data:
            if not isinstance(raw_item, dict):
                logger.warning("Legacy schedule JSON contains a non-object entry")
                return 0
            item = dict(raw_item)
            # Backward compat: migrate agent_name -> from_agent/to_agent
            if "agent_name" in item:
                old = item.pop("agent_name")
                item.setdefault("from_agent", old)
                item.setdefault("to_agent", old)
            try:
                entry = ScheduleEntry(**item)
                if (
                    not isinstance(entry.id, str)
                    or _SCHEDULE_ID_RE.fullmatch(entry.id) is None
                    or not isinstance(entry.trigger_config, dict)
                    or not isinstance(entry.aisop, list)
                    or not all(isinstance(value, dict) for value in entry.aisop)
                    or not isinstance(entry.task, dict)
                ):
                    raise ValueError("invalid schedule identity or payload shape")
                entries.append(entry)
            except (TypeError, ValueError) as exc:
                logger.warning(
                    "Failed to migrate schedule entry: %s",
                    public_exception_summary(exc),
                )
                return 0

        migrated = 0
        conn = self._connect()
        try:
            cursor = conn.executemany(
                """INSERT OR IGNORE INTO schedules
                   (id, trigger_config, aisop, task, status,
                    origin_channel, origin_user, from_agent, to_agent, otel_headers,
                    created_at, last_run, run_count, last_result, last_error)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [self._entry_to_row(entry) for entry in entries],
            )
            migrated = max(cursor.rowcount, 0)
            conn.commit()
        finally:
            conn.close()

        # Rename old file to .bak
        try:
            os.replace(source, Path(f"{source}.bak"))
        except OSError as exc:
            logger.warning(
                "Failed to rename JSON to .bak: %s",
                public_exception_summary(exc),
            )

        if migrated:
            logger.info("Migrated %d schedule entries from JSON to SQLite", migrated)
        return migrated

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
            conn.execute(_CREATE_TABLE)
            columns = {
                row[1] for row in conn.execute("PRAGMA table_info(schedules)")
            }
            if "otel_headers" not in columns:
                try:
                    conn.execute(
                        "ALTER TABLE schedules ADD COLUMN "
                        "otel_headers TEXT NOT NULL DEFAULT '{}'"
                    )
                except sqlite3.OperationalError as exc:
                    if "duplicate column name" not in str(exc).casefold():
                        raise
            for idx_sql in _CREATE_INDEXES:
                conn.execute(idx_sql)
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _entry_to_row(entry: ScheduleEntry) -> tuple:
        return (
            entry.id,
            _dump_json(entry.trigger_config),
            _dump_json(entry.aisop),
            _dump_json(entry.task),
            entry.status,
            entry.origin_channel,
            entry.origin_user,
            entry.from_agent,
            entry.to_agent,
            encode_trace_carrier(entry.otel_headers),
            entry.created_at,
            entry.last_run,
            entry.run_count,
            entry.last_result,
            entry.last_error,
        )

    @staticmethod
    def _row_to_entry(row: sqlite3.Row) -> ScheduleEntry:
        trigger_config = _load_json(row["trigger_config"])
        aisop = _load_json(row["aisop"])
        task = _load_json(row["task"])
        if not isinstance(trigger_config, dict):
            raise ValueError("schedule trigger_config is not an object")
        if not isinstance(aisop, list):
            raise ValueError("schedule aisop is not a list")
        if not isinstance(task, dict):
            raise ValueError("schedule task is not an object")
        return ScheduleEntry(
            id=row["id"],
            trigger_config=trigger_config,
            aisop=aisop,
            task=task,
            status=row["status"],
            origin_channel=row["origin_channel"],
            origin_user=row["origin_user"],
            from_agent=row["from_agent"],
            to_agent=row["to_agent"],
            otel_headers=decode_trace_carrier(row["otel_headers"]),
            created_at=row["created_at"],
            last_run=row["last_run"],
            run_count=row["run_count"],
            last_result=row["last_result"],
            last_error=row["last_error"],
        )
