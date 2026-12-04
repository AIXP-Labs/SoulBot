"""SQLite store for heartbeat execution history (heartbeat.db)."""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS heartbeat_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_name TEXT NOT NULL,
    entry_id TEXT NOT NULL,
    fired_at TEXT NOT NULL,
    result TEXT NOT NULL DEFAULT '',
    skipped INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'completed',
    error TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER
);
"""

_CREATE_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_hb_agent ON heartbeat_history(agent_name);",
    "CREATE INDEX IF NOT EXISTS idx_hb_fired ON heartbeat_history(fired_at);",
]

_VALID_STATUSES = frozenset({"completed", "skipped", "failed", "unknown"})
MAX_HEARTBEAT_QUERY_OFFSET = (1 << 63) - 1


class HeartbeatStore:
    """SQLite-backed heartbeat execution history."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._ensure_table()

    def _ensure_table(self) -> None:
        with closing(self._connect()) as conn:
            conn.execute(_CREATE_TABLE)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(heartbeat_history)")}
            added_status = "status" not in columns
            if added_status:
                self._add_column(
                    conn,
                    "ALTER TABLE heartbeat_history "
                    "ADD COLUMN status TEXT NOT NULL DEFAULT 'completed'",
                )
            if "error" not in columns:
                self._add_column(
                    conn,
                    "ALTER TABLE heartbeat_history ADD COLUMN error TEXT NOT NULL DEFAULT ''",
                )
            if "duration_ms" not in columns:
                self._add_column(
                    conn,
                    "ALTER TABLE heartbeat_history ADD COLUMN duration_ms INTEGER",
                )
            if added_status:
                # Old rows with no terminal response were not distinguishable
                # from success. Preserve that uncertainty instead of inventing
                # a successful outcome during migration.
                conn.execute(
                    "UPDATE heartbeat_history SET status = CASE "
                    "WHEN skipped = 1 THEN 'skipped' "
                    "WHEN TRIM(result) = '' THEN 'unknown' "
                    "ELSE 'completed' END"
                )
            for idx in _CREATE_INDEXES:
                conn.execute(idx)
            conn.commit()

    @staticmethod
    def _add_column(conn: sqlite3.Connection, sql: str) -> None:
        """Apply one additive migration despite a concurrent initializer."""
        try:
            conn.execute(sql)
        except sqlite3.OperationalError as exc:
            # Two SoulBot processes can both observe the legacy schema before
            # either ALTER commits. The losing ALTER is already satisfied.
            if "duplicate column name" not in str(exc).casefold():
                raise

    def record(
        self,
        agent_name: str,
        entry_id: str,
        result: str = "",
        skipped: bool = False,
        status: str | None = None,
        error: str = "",
        duration_ms: int | None = None,
    ) -> None:
        """Record a heartbeat execution."""
        resolved_status = status or ("skipped" if skipped else "completed")
        if resolved_status not in _VALID_STATUSES:
            raise ValueError(f"Invalid heartbeat status: {resolved_status}")
        if duration_ms is not None:
            duration_ms = max(0, int(duration_ms))
        with closing(self._connect()) as conn:
            conn.execute(
                "INSERT INTO heartbeat_history "
                "(agent_name, entry_id, fired_at, result, skipped, status, error, duration_ms) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    agent_name,
                    entry_id,
                    datetime.now().isoformat(),
                    result,
                    1 if skipped else 0,
                    resolved_status,
                    error[:2000],
                    duration_ms,
                ),
            )
            conn.commit()

    def query(
        self,
        agent_name: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Query heartbeat history.

        Args:
            agent_name: Filter by agent name (None = all agents).
            limit: Max number of records.
            offset: Skip first N records.

        Returns:
            List of history records as dicts.
        """
        limit = max(1, min(limit, 1000))
        # sqlite3 binds Python integers as signed 64-bit values. Keep direct
        # Store callers inside that domain as well as validating the HTTP API.
        offset = max(0, min(offset, MAX_HEARTBEAT_QUERY_OFFSET))
        with closing(self._connect()) as conn:
            if agent_name:
                rows = conn.execute(
                    "SELECT * FROM heartbeat_history WHERE agent_name = ? "
                    "ORDER BY id DESC LIMIT ? OFFSET ?",
                    (agent_name, limit, offset),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM heartbeat_history ORDER BY id DESC LIMIT ? OFFSET ?",
                    (limit, offset),
                ).fetchall()

        return [dict(r) for r in rows]

    def count(self, agent_name: str | None = None) -> int:
        """Count heartbeat records."""
        with closing(self._connect()) as conn:
            if agent_name:
                row = conn.execute(
                    "SELECT COUNT(*) FROM heartbeat_history WHERE agent_name = ?",
                    (agent_name,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) FROM heartbeat_history",
                ).fetchone()
            return row[0] if row else 0

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA journal_mode=WAL")
        return conn
