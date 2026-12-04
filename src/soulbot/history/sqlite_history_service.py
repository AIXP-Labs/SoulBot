"""SqliteChatHistoryService — SQLite-backed persistent chat history."""

from __future__ import annotations

import logging
import asyncio
import sqlite3
import time
from contextlib import asynccontextmanager
from typing import Optional

from .._async_once import CrossLoopAsyncOnce
from .base_history_service import (
    BaseChatHistoryService,
    ChatMessage,
    validate_history_limit,
    validate_history_app,
)

logger = logging.getLogger(__name__)


async def _journal_mode(db) -> None:
    """Avoid an unnecessary mode-change lock on an already-WAL History DB."""
    deadline = time.monotonic() + 30
    while True:
        try:
            cursor = await db.execute('PRAGMA journal_mode')
            try:
                rows = await cursor.fetchall()
            finally:
                await cursor.close()
            if rows and str(rows[0][0]).casefold() == 'wal':
                return
            cursor = await db.execute('PRAGMA journal_mode=WAL')
            try:
                await cursor.fetchall()
            finally:
                await cursor.close()
            return
        except sqlite3.OperationalError as exc:
            code = getattr(exc, 'sqlite_errorcode', None)
            if code is None or code & 0xff not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or time.monotonic() >= deadline:
                raise
            # Only journal-mode setup is rechecked; no writer or migration is
            # blindly repeated, and non-lock SQL failures remain visible.
            await asyncio.sleep(0.01)

_CREATE_TABLE = """\
CREATE TABLE IF NOT EXISTS chat_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL DEFAULT 'default',
    agent TEXT NOT NULL,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    l2_json TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    app_name TEXT DEFAULT NULL
);
"""

_MIGRATE_L2 = "ALTER TABLE chat_history ADD COLUMN l2_json TEXT NOT NULL DEFAULT ''"
_MIGRATE_APP = "ALTER TABLE chat_history ADD COLUMN app_name TEXT DEFAULT NULL"

_CREATE_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_chat_agent ON chat_history(user_id, agent, created_at DESC);",
    "CREATE INDEX IF NOT EXISTS idx_chat_session ON chat_history(session_id, created_at);",
    "CREATE INDEX IF NOT EXISTS idx_chat_session_owner "
    "ON chat_history(user_id, agent, session_id, created_at);",
    "CREATE INDEX IF NOT EXISTS idx_chat_app_owner "
    "ON chat_history(app_name, user_id, agent, session_id, created_at);",
]


class SqliteChatHistoryService(BaseChatHistoryService):
    """Stores chat history in a SQLite database.

    Args:
        db_path: Path to the SQLite database file.
    """

    supports_app_scope = True

    async def validate_app_scope(self) -> None:
        await self._ensure_db()

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._initialized = False
        self._init_once = CrossLoopAsyncOnce()

    @asynccontextmanager
    async def _connection(self):
        import aiosqlite

        db = await aiosqlite.connect(self._db_path, timeout=30)
        try:
            await db.execute("PRAGMA busy_timeout=30000")
            yield db
        finally:
            await db.close()

    async def _ensure_db(self):
        """Lazily create tables on first access."""
        if self._initialized:
            return

        await self._init_once.run(self._initialize_db)
        self._initialized = True

    async def _initialize_db(self) -> None:
        """Create and migrate the history schema for ``_init_once``."""
        async with self._connection() as db:
            await _journal_mode(db)
            synchronous = await db.execute("PRAGMA synchronous=NORMAL")
            await synchronous.close()
            await db.execute(_CREATE_TABLE)
            cursor = await db.execute("PRAGMA table_info(chat_history)")
            columns = {row[1] for row in await cursor.fetchall()}
            await cursor.close()
            if "l2_json" not in columns:
                try:
                    cursor = await db.execute(_MIGRATE_L2)
                    await cursor.close()
                except sqlite3.OperationalError as exc:
                    # Only the real duplicate of this additive column is a
                    # competing initializer. Never hide other SQL failures or
                    # accept an incompatible column supplied by another writer.
                    if (getattr(exc, 'sqlite_errorcode', None) != sqlite3.SQLITE_ERROR
                            or str(exc).casefold() != 'duplicate column name: l2_json'):
                        raise
                    cursor = await db.execute('PRAGMA table_info(chat_history)')
                    current = await cursor.fetchall()
                    await cursor.close()
                    compatible = any(row[1] == 'l2_json' and row[2].upper() == 'TEXT'
                                     and row[3] == 1 and row[4] == "''" and row[5] == 0
                                     for row in current)
                    if not compatible:
                        raise
            if "app_name" not in columns:
                try:
                    await db.execute(_MIGRATE_APP)
                except sqlite3.OperationalError as exc:
                    # Another service/process may have completed the same
                    # additive migration after our initial schema snapshot.
                    if 'duplicate column name' not in str(exc).casefold():
                        raise
            cursor = await db.execute('PRAGMA table_info(chat_history)')
            current = await cursor.fetchall()
            await cursor.close()
            column = next(row for row in current if row[1] == 'app_name')
            if column[2].upper() != 'TEXT' or column[3] != 0 or column[4] not in (None, 'NULL') or column[5] != 0:
                from .app_scope import HistoryAppSchemaError
                raise HistoryAppSchemaError()
            for idx_sql in _CREATE_INDEXES:
                await db.execute(idx_sql)
            await db.commit()

    async def add_message(
        self,
        user_id: str,
        agent: str,
        session_id: str,
        role: str,
        content: str,
        l2_json: str = "",
        *,
        app_name: str | None = None,
    ) -> None:
        validate_history_app(app_name)
        await self._ensure_db()
        now = int(time.time())
        async with self._connection() as db:
            await db.execute(
                "INSERT INTO chat_history (user_id, agent, session_id, role, content, l2_json, created_at, app_name) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, agent, session_id, role, content, l2_json, now, app_name),
            )
            await db.commit()

    async def get_session_history(
        self,
        session_id: str,
        *,
        user_id: str | None = None,
        agent: str | None = None,
        limit: int = 100,
        app_name: str | None = None,
    ) -> list[ChatMessage]:
        validate_history_app(app_name)
        validate_history_limit(limit)
        await self._ensure_db()
        async with self._connection() as db:
            db.row_factory = sqlite3.Row
            cursor = await db.execute(
                "SELECT id, user_id, agent, session_id, role, content, l2_json, "
                "created_at FROM chat_history "
                "WHERE session_id=? "
                "AND (? IS NULL OR user_id=?) "
                "AND (? IS NULL OR agent=?) "
                "AND (? IS NULL OR app_name=?) "
                "ORDER BY created_at ASC, id ASC LIMIT ?",
                (session_id, user_id, user_id, agent, agent, app_name, app_name, limit),
            )
            rows = await cursor.fetchall()
        return [_row_to_message(r) for r in rows]

    async def get_recent_session_history(
        self,
        session_id: str,
        *,
        user_id: str | None = None,
        agent: str | None = None,
        limit: int = 100,
        app_name: str | None = None,
    ) -> list[ChatMessage]:
        validate_history_app(app_name)
        validate_history_limit(limit)
        await self._ensure_db()
        async with self._connection() as db:
            db.row_factory = sqlite3.Row
            cursor = await db.execute(
                "SELECT id, user_id, agent, session_id, role, content, l2_json, "
                "created_at FROM chat_history "
                "WHERE session_id=? "
                "AND (? IS NULL OR user_id=?) "
                "AND (? IS NULL OR agent=?) "
                "AND (? IS NULL OR app_name=?) "
                "ORDER BY created_at DESC, id DESC LIMIT ?",
                (session_id, user_id, user_id, agent, agent, app_name, app_name, limit),
            )
            try:
                rows = await cursor.fetchall()
            finally:
                await cursor.close()
        return [_row_to_message(row) for row in reversed(rows)]

    async def get_agent_history(
        self,
        user_id: str,
        agent: str,
        *,
        limit: int = 50,
        app_name: str | None = None,
    ) -> list[ChatMessage]:
        validate_history_app(app_name)
        validate_history_limit(limit)
        await self._ensure_db()
        async with self._connection() as db:
            db.row_factory = sqlite3.Row
            cursor = await db.execute(
                "SELECT id, user_id, agent, session_id, role, content, l2_json, created_at "
                "FROM chat_history WHERE user_id=? AND agent=? "
                "AND (? IS NULL OR app_name=?) "
                "ORDER BY created_at DESC, id DESC LIMIT ?",
                (user_id, agent, app_name, app_name, limit),
            )
            rows = await cursor.fetchall()
        return [_row_to_message(r) for r in rows]

    async def search(
        self,
        user_id: str,
        agent: str,
        keyword: str,
        *,
        limit: int = 20,
        app_name: str | None = None,
    ) -> list[ChatMessage]:
        validate_history_app(app_name)
        validate_history_limit(limit)
        await self._ensure_db()
        # Match the in-memory backend's literal substring contract. Without
        # escaping, user-supplied '%' and '_' become SQL wildcards and can
        # turn a narrow search into a full-history query.
        escaped_keyword = (
            keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        pattern = f"%{escaped_keyword}%"
        async with self._connection() as db:
            db.row_factory = sqlite3.Row
            cursor = await db.execute(
                "SELECT id, user_id, agent, session_id, role, content, l2_json, created_at "
                "FROM chat_history WHERE user_id=? AND agent=? "
                "AND content LIKE ? ESCAPE '\\' "
                "AND (? IS NULL OR app_name=?) "
                "ORDER BY created_at DESC, id DESC LIMIT ?",
                (user_id, agent, pattern, app_name, app_name, limit),
            )
            rows = await cursor.fetchall()
        return [_row_to_message(r) for r in rows]

    async def delete_agent_history(
        self,
        user_id: str,
        agent: str,
        *,
        app_name: str | None = None,
    ) -> int:
        validate_history_app(app_name)
        await self._ensure_db()
        async with self._connection() as db:
            cursor = await db.execute(
                "DELETE FROM chat_history WHERE user_id=? AND agent=? "
                "AND (? IS NULL OR app_name=?)",
                (user_id, agent, app_name, app_name),
            )
            await db.commit()
            return cursor.rowcount

    async def delete_session_history(
        self,
        session_id: str,
        *,
        user_id: str | None = None,
        agent: str | None = None,
        app_name: str | None = None,
    ) -> int:
        validate_history_app(app_name)
        await self._ensure_db()
        async with self._connection() as db:
            cursor = await db.execute(
                "DELETE FROM chat_history "
                "WHERE session_id=? "
                "AND (? IS NULL OR user_id=?) "
                "AND (? IS NULL OR agent=?) "
                "AND (? IS NULL OR app_name=?)",
                (session_id, user_id, user_id, agent, agent, app_name, app_name),
            )
            await db.commit()
            return cursor.rowcount

    async def count(
        self,
        user_id: str,
        agent: Optional[str] = None,
        *,
        app_name: str | None = None,
    ) -> int:
        validate_history_app(app_name)
        await self._ensure_db()
        if agent:
            sql = "SELECT COUNT(*) FROM chat_history WHERE user_id=? AND agent=? AND (? IS NULL OR app_name=?)"
            params = (user_id, agent, app_name, app_name)
        else:
            sql = "SELECT COUNT(*) FROM chat_history WHERE user_id=? AND (? IS NULL OR app_name=?)"
            params = (user_id, app_name, app_name)

        async with self._connection() as db:
            cursor = await db.execute(sql, params)
            row = await cursor.fetchone()
            return row[0] if row else 0


def _row_to_message(row) -> ChatMessage:
    return ChatMessage(
        id=row["id"],
        user_id=row["user_id"],
        agent=row["agent"],
        session_id=row["session_id"],
        role=row["role"],
        content=row["content"],
        l2_json=row["l2_json"] if "l2_json" in row.keys() else "",
        created_at=row["created_at"],
    )
