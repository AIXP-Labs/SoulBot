"""DatabaseSessionService — SQLite-backed persistent session storage.

Requires the ``aiosqlite`` package::

    pip install aiosqlite
    # or
    pip install soulbot[sqlite]
"""

from __future__ import annotations

import asyncio
import copy
import json
import math
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Optional

from .._async_once import CrossLoopAsyncOnce
from .._json import loads_strict
from .._path_identity import resolved_path_key
from ..events.event import Event
from .base_session_service import BaseSessionService, SessionAlreadyExistsError, SessionLifecycleChangedError
from .session import Session
from .state import State
from .session_summary import SessionSummary, SessionSummaryPage, page_position, summary_page


def _persistent_state(values) -> dict[str, object]:
    """Return the durable subset of a State or state-like mapping."""
    return {
        key: value
        for key, value in values.items()
        if not (isinstance(key, str) and key.startswith(State.TEMP_PREFIX))
    }


def _decode_state(payload: str) -> dict[str, object]:
    value = loads_strict(payload)
    if not isinstance(value, dict):
        raise ValueError("Persisted session state must be a JSON object")
    return value


def _reject_nonfinite_event_numbers(value: object) -> None:
    """Reject numbers that Pydantic would otherwise serialize as JSON null."""
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Session events cannot contain non-finite numbers")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            _reject_nonfinite_event_numbers(key)
            _reject_nonfinite_event_numbers(item)
        return
    if isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            _reject_nonfinite_event_numbers(item)


async def _close_db(db) -> None:
    """Close one aiosqlite connection before propagating cancellation."""
    close_task = asyncio.create_task(db.close())
    cancellation: asyncio.CancelledError | None = None
    while not close_task.done():
        try:
            await asyncio.shield(close_task)
        except asyncio.CancelledError as exc:
            if cancellation is None:
                cancellation = exc
    close_task.result()
    if cancellation is not None:
        raise cancellation


class DatabaseSessionService(BaseSessionService):
    """Persists sessions in a SQLite database via aiosqlite."""

    def __init__(self, db_path: str = "sessions.db") -> None:
        if os.fspath(db_path) == ":memory:":
            raise ValueError("SQLite :memory: is not supported; use InMemorySessionService")
        super().__init__()
        self.db_path = db_path
        self._initialized = False
        self._init_once = CrossLoopAsyncOnce()

    def _session_run_lock_namespace(self) -> object:
        if self.db_path == ":memory:":
            return super()._session_run_lock_namespace()
        return ("sqlite", resolved_path_key(self.db_path))

    def _history_commit_identity(self) -> tuple[object, Path | None]:
        if self.db_path == ":memory:":
            return super()._history_commit_identity()
        path = Path(self.db_path).resolve()
        # Identity folds ordinary/extended Windows aliases. Keep the resolved
        # I/O spelling for long database paths and existing stripe inodes.
        return ("sqlite-session-history", resolved_path_key(path)), path.with_name(path.name + '.history-commit')

    async def _prepare_history_commit(self) -> None:
        # Schema initialization uses an execution lock. Always finish it before
        # commit admission, including another service's first CRUD/history call.
        if not self._initialized:
            db = await self._get_db()
            await _close_db(db)

    @staticmethod
    def _remaining_stop_read(deadline: float) -> float:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise TimeoutError("Stop metadata deadline expired")
        return remaining

    async def _get_db(self, *, _deadline: float | None = None):
        try:
            import aiosqlite
        except ImportError as exc:
            raise ImportError(
                "aiosqlite is required for DatabaseSessionService. "
                "Install with: pip install aiosqlite  (or pip install soulbot[sqlite])"
            ) from exc
        timeout = 30 if _deadline is None else self._remaining_stop_read(_deadline)
        connection = aiosqlite.connect(self.db_path, timeout=timeout)
        if _deadline is None:
            db = await connection
        else:
            # Do not abandon a connection still opening in aiosqlite's worker.
            opening = asyncio.ensure_future(connection)
            try:
                db = await asyncio.shield(opening)
            except BaseException:
                while not opening.done():
                    try:
                        await asyncio.shield(opening)
                    except asyncio.CancelledError:
                        continue
                    except Exception:
                        break
                try:
                    opened = opening.result()
                except BaseException:
                    pass
                else:
                    await _close_db(opened)
                raise
        db.row_factory = aiosqlite.Row
        try:
            busy_ms = 30000 if _deadline is None else int(self._remaining_stop_read(_deadline) * 1000)
            await db.execute(f"PRAGMA busy_timeout={busy_ms}")
            await db.execute("PRAGMA foreign_keys=ON")
            if not self._initialized:
                # Web and connector entrances construct separate service
                # instances. Coordinate schema migration by database identity,
                # not merely by this object's one-time initializer.
                async with self.session_run_lock(
                    "__soulbot_internal__",
                    "__schema__",
                    "__initialize__",
                ):
                    if not self._initialized:
                        await self._init_once.run(lambda: self._create_tables(db))
                        self._initialized = True
        except BaseException:
            await _close_db(db)
            raise
        return db

    async def _create_tables(self, db) -> None:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("PRAGMA synchronous=NORMAL")
        await db.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT NOT NULL,
                app_name TEXT NOT NULL,
                user_id TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT '{}',
                last_update_time REAL NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL DEFAULT 0,
                last_agent TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (app_name, user_id, id)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id TEXT PRIMARY KEY,
                session_app TEXT NOT NULL,
                session_user TEXT NOT NULL,
                session_id TEXT NOT NULL,
                data TEXT NOT NULL,
                created_at REAL NOT NULL,
                FOREIGN KEY (session_app, session_user, session_id)
                    REFERENCES sessions(app_name, user_id, id)
                    ON DELETE CASCADE
            )
        """)
        await db.execute("""
            CREATE INDEX IF NOT EXISTS idx_events_session
            ON events(session_app, session_user, session_id, created_at)
        """)
        # Migrate old databases by inspecting schema first. This avoids using
        # broad exception handling as normal control flow and is safe under the
        # initialization lock above.
        cursor = await db.execute("PRAGMA table_info(sessions)")
        existing_columns = {row[1] for row in await cursor.fetchall()}
        for col, typedef in [
            ("title", "TEXT NOT NULL DEFAULT ''"),
            ("created_at", "REAL NOT NULL DEFAULT 0"),
            ("last_agent", "TEXT NOT NULL DEFAULT ''"),
            ("agent_name", "TEXT NOT NULL DEFAULT ''"),
            ("lifecycle_id", "TEXT NOT NULL DEFAULT ''"),
        ]:
            if col not in existing_columns:
                try:
                    await db.execute(
                        f"ALTER TABLE sessions ADD COLUMN {col} {typedef}"
                    )
                except sqlite3.OperationalError as exc:
                    # A different process can complete the same migration
                    # after our schema snapshot. Ignore only that exact race.
                    if "duplicate column name" not in str(exc).casefold():
                        raise

        # Index for agent-partitioned queries
        await db.execute("""
            CREATE INDEX IF NOT EXISTS idx_sessions_agent
            ON sessions(app_name, user_id, agent_name, last_update_time DESC)
        """)

        # Migrate old data: copy agent name from app_name to last_agent
        # (only needed once — when last_agent is empty but app_name holds agent names)
        await self._migrate_app_name_to_last_agent(db)

        # Migrate: backfill agent_name from last_agent
        await self._migrate_last_agent_to_agent_name(db)

        await db.commit()

    async def _migrate_app_name_to_last_agent(self, db) -> None:
        """One-time migration: populate last_agent from old app_name values.

        Old DBs stored agent names (e.g. ``"hello_agent"``) in ``app_name``.
        ``app_name`` now stores ``cli_name`` instead.
        This copies the old agent name into ``last_agent`` for sessions
        that haven't been migrated yet.
        """
        cursor = await db.execute(
            "SELECT COUNT(*) FROM sessions WHERE last_agent = '' AND app_name != ''"
        )
        row = await cursor.fetchone()
        if row and row[0] > 0:
            # Check if any app_name looks like an old agent name (not a cli_name)
            # cli_names end with _cli; agent names typically don't
            cursor2 = await db.execute(
                "SELECT DISTINCT app_name FROM sessions "
                "WHERE last_agent = '' AND app_name NOT LIKE '%\\_cli' ESCAPE '\\'"
            )
            old_names = [r[0] for r in await cursor2.fetchall()]
            if old_names:
                await db.execute(
                    "UPDATE sessions SET last_agent = app_name "
                    "WHERE last_agent = '' AND app_name NOT LIKE '%\\_cli' ESCAPE '\\'"
                )

    async def _migrate_last_agent_to_agent_name(self, db) -> None:
        """One-time migration: backfill agent_name from last_agent."""
        cursor = await db.execute(
            "SELECT COUNT(*) FROM sessions WHERE agent_name = '' AND last_agent != ''"
        )
        row = await cursor.fetchone()
        if row and row[0] > 0:
            await db.execute(
                "UPDATE sessions SET agent_name = last_agent WHERE agent_name = ''"
            )

    # -- CRUD ---------------------------------------------------------------

    async def create_session(
        self,
        app_name: str,
        user_id: str,
        *,
        agent_name: str,
        session_id: Optional[str] = None,
        state: Optional[dict[str, object]] = None,
        title: Optional[str] = None,
    ) -> Session:
        sid = session_id or str(uuid.uuid4())
        await self._prepare_history_commit()
        async with (self.session_membership_lock(app_name, sid),
                    self.session_history_lock(app_name, user_id, sid)):
            db = await self._get_db()
            try:
                lifecycle_id = str(uuid.uuid4())
                now = time.time()
                initial_state = state or {}
                state_json = json.dumps(
                    _persistent_state(initial_state),
                    ensure_ascii=False,
                    allow_nan=False,
                )
                session_title = title or ""
                try:
                    await db.execute(
                        "INSERT INTO sessions "
                        "(id, app_name, user_id, agent_name, state, last_update_time, "
                        "title, created_at, last_agent, lifecycle_id) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            sid,
                            app_name,
                            user_id,
                            agent_name,
                            state_json,
                            now,
                            session_title,
                            now,
                            agent_name,
                            lifecycle_id,
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise SessionAlreadyExistsError(
                        f"Session '{sid}' already exists for this app and user"
                    ) from exc
                await db.commit()
                return Session(
                    id=sid,
                    lifecycle_id=lifecycle_id,
                    app_name=app_name,
                    user_id=user_id,
                    agent_name=agent_name,
                    last_agent=agent_name,
                    title=session_title,
                    created_at=now,
                    state=State(initial_state),
                    last_update_time=now,
                )
            finally:
                await _close_db(db)

    async def get_session(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
        agent_name: str | None = None,
    ) -> Optional[Session]:
        return await self._read_session(app_name, user_id, session_id, agent_name, include_events=True)

    async def get_session_metadata(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
        agent_name: str | None = None,
    ) -> Optional[Session]:
        return await self._read_session(app_name, user_id, session_id, agent_name, include_events=False)

    async def _get_session_metadata_for_stop(
        self, app_name: str, user_id: str, session_id: str, *, deadline: float,
    ) -> Optional[Session]:
        """Private Stop read; ordinary/custom public metadata contracts stay unchanged."""
        reader = self.get_session_metadata
        if getattr(reader, "__func__", None) is not DatabaseSessionService.get_session_metadata:
            # An adapter/subclass may deliberately replace the public backend.
            # Its compatibility path remains bounded by the caller's deadline.
            return await reader(app_name, user_id, session_id)
        return await self._read_session(
            app_name, user_id, session_id, None, include_events=False, _deadline=deadline,
        )

    async def _read_session(
        self, app_name: str, user_id: str, session_id: str,
        agent_name: str | None, *, include_events: bool, _deadline: float | None = None,
    ) -> Optional[Session]:
        # Optional agent_name filter prevents cross-agent
        # session leak when multiple agents share the same cli_name partition.
        db = await self._get_db() if _deadline is None else await self._get_db(_deadline=_deadline)
        try:
            if _deadline is not None:
                # Opening/initialization consumed the same deadline, not a fresh
                # five seconds for SELECT. Close still drains any queued SQL.
                busy_ms = int(self._remaining_stop_read(_deadline) * 1000)
                await db.execute(f"PRAGMA busy_timeout={busy_ms}")
            if include_events:
                # Metadata and events form one aggregate. A short read
                # transaction keeps both SELECTs on the same committed view,
                # without taking a Session/Runner execution lock.
                begin_cursor = await db.execute("BEGIN")
                await begin_cursor.close()
            if _deadline is not None:
                self._remaining_stop_read(_deadline)
            if agent_name:
                cursor = await db.execute(
                    "SELECT * FROM sessions WHERE app_name=? AND user_id=? AND id=? AND agent_name=?",
                    (app_name, user_id, session_id, agent_name),
                )
            else:
                cursor = await db.execute(
                    "SELECT * FROM sessions WHERE app_name=? AND user_id=? AND id=?",
                    (app_name, user_id, session_id),
                )
            try:
                row = await cursor.fetchone()
            finally:
                await cursor.close()
            if _deadline is not None:
                self._remaining_stop_read(_deadline)
            if row is None:
                return None
            if not include_events:
                return self._session_from_row(row)

            # Load events
            ev_cursor = await db.execute(
                "SELECT data FROM events "
                "WHERE session_app=? AND session_user=? AND session_id=? "
                "ORDER BY created_at, rowid",
                (app_name, user_id, session_id),
            )
            try:
                event_rows = await ev_cursor.fetchall()
            finally:
                await ev_cursor.close()
            # No write occurred. Release the snapshot before DTO decoding;
            # cancellation/errors still close the connection in the finally.
            await db.rollback()

            state_dict = _decode_state(row["state"])
            events = [
                Event.model_validate(loads_strict(event_row["data"]))
                for event_row in event_rows
            ]

            return Session(
                id=row["id"],
                lifecycle_id=row["lifecycle_id"],
                app_name=row["app_name"],
                user_id=row["user_id"],
                agent_name=row["agent_name"] if "agent_name" in row.keys() else "",
                last_agent=row["last_agent"],
                title=row["title"],
                created_at=row["created_at"],
                state=State(state_dict),
                events=events,
                last_update_time=row["last_update_time"],
            )
        finally:
            await _close_db(db)

    def _session_from_row(self, r) -> Session:
        """Build a Session (without events) from a DB row."""
        return Session(
            id=r["id"],
            lifecycle_id=r["lifecycle_id"],
            app_name=r["app_name"],
            user_id=r["user_id"],
            agent_name=r["agent_name"] if "agent_name" in r.keys() else "",
            last_agent=r["last_agent"],
            title=r["title"],
            created_at=r["created_at"],
            state=State(_decode_state(r["state"])),
            last_update_time=r["last_update_time"],
        )

    async def get_session_users(self, app_name: str, session_id: str) -> set[str]:
        db = await self._get_db()
        try:
            async with db.execute("SELECT user_id FROM sessions WHERE app_name=? AND id=?", (app_name, session_id)) as cursor:
                return {str(row[0]) for row in await cursor.fetchall()}
        finally:
            await _close_db(db)

    async def list_sessions(
        self,
        app_name: str,
        user_id: str,
        agent_name: str,
    ) -> list[Session]:
        db = await self._get_db()
        try:
            cursor = await db.execute(
                "SELECT id, app_name, user_id, agent_name, last_agent, state, "
                "last_update_time, title, created_at, lifecycle_id "
                "FROM sessions WHERE app_name=? AND user_id=? AND agent_name=? "
                "ORDER BY last_update_time DESC, created_at DESC, id DESC",
                (app_name, user_id, agent_name),
            )
            rows = await cursor.fetchall()
            return [self._session_from_row(r) for r in rows]
        finally:
            await _close_db(db)

    async def list_session_summaries(
        self, app_name: str, user_id: str, agent_name: str, *,
        limit: int | None = None, cursor: str | None = None,
    ) -> SessionSummaryPage:
        before = page_position(app_name, user_id, agent_name, limit=limit, cursor=cursor)
        sql = (
            'SELECT id, app_name, user_id, agent_name, last_agent, title, created_at, last_update_time '
            'FROM sessions WHERE app_name=? AND user_id=? AND agent_name=? '
        )
        params: list = [app_name, user_id, agent_name]
        if before is not None:
            sql += 'AND (last_update_time, created_at, id) < (?, ?, ?) '
            params.extend(before)
        sql += 'ORDER BY last_update_time DESC, created_at DESC, id DESC'
        if limit is not None:
            sql += ' LIMIT ?'
            params.append(limit + 1)
        db = await self._get_db()
        try:
            async with db.execute(sql, params) as result:
                items = [SessionSummary(**dict(row)) for row in await result.fetchall()]
            return summary_page(items, app_name, user_id, agent_name, limit=limit)
        finally:
            await _close_db(db)

    async def list_all_sessions(
        self,
        app_name: str,
        user_id: str,
    ) -> list[Session]:
        db = await self._get_db()
        try:
            cursor = await db.execute(
                "SELECT id, app_name, user_id, agent_name, last_agent, state, "
                "last_update_time, title, created_at, lifecycle_id "
                "FROM sessions WHERE app_name=? AND user_id=? "
                "ORDER BY last_update_time DESC, created_at DESC, id DESC",
                (app_name, user_id),
            )
            rows = await cursor.fetchall()
            return [self._session_from_row(r) for r in rows]
        finally:
            await _close_db(db)

    async def delete_session(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
    ) -> None:
        await self._prepare_history_commit()
        async with (self.session_membership_lock(app_name, session_id),
                    self.session_history_lock(app_name, user_id, session_id)):
            db = await self._get_db()
            try:
                await db.execute(
                    "DELETE FROM events WHERE session_app=? AND session_user=? AND session_id=?",
                    (app_name, user_id, session_id),
                )
                await db.execute(
                    "DELETE FROM sessions WHERE app_name=? AND user_id=? AND id=?",
                    (app_name, user_id, session_id),
                )
                await db.commit()
            finally:
                await _close_db(db)

    async def update_session_title(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
        title: str,
    ) -> None:
        """Update the title of an existing session."""
        db = await self._get_db()
        try:
            await db.execute(
                "UPDATE sessions SET title=? WHERE app_name=? AND user_id=? AND id=?",
                (title, app_name, user_id, session_id),
            )
            await db.commit()
        finally:
            await _close_db(db)

    async def update_last_agent(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
        agent_name: str,
    ) -> None:
        """Update the last_agent of an existing session."""
        db = await self._get_db()
        try:
            await db.execute(
                "UPDATE sessions SET last_agent=? WHERE app_name=? AND user_id=? AND id=?",
                (agent_name, app_name, user_id, session_id),
            )
            await db.commit()
        finally:
            await _close_db(db)

    async def update_last_agent_for_session(self, session: Session, agent_name: str) -> None:
        """Update Runner metadata only while the captured generation still owns it."""
        db = await self._get_db()
        try:
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                "SELECT lifecycle_id FROM sessions WHERE app_name=? AND user_id=? AND id=?",
                (session.app_name, session.user_id, session.id),
            )
            row = await cursor.fetchone()
            if row is None:
                raise KeyError(f"Session not found: {session.id}")
            if row["lifecycle_id"] != session.lifecycle_id:
                raise SessionLifecycleChangedError()
            await db.execute(
                "UPDATE sessions SET last_agent=? WHERE app_name=? AND user_id=? AND id=?",
                (agent_name, session.app_name, session.user_id, session.id),
            )
            await db.commit()
        finally:
            await _close_db(db)

    async def append_event(self, session: Session, event: Event) -> Event:
        if event.partial and event.reasoning is None:
            return event

        previous_state = session.state._checkpoint()
        previous_event_count = len(session.events)
        previous_update_time = session.last_update_time
        previous_action_delta = copy.deepcopy(event.actions.state_delta)

        # Apply in-memory side effects via parent
        event = await super().append_event(session, event)
        db = None
        committed = False
        try:
            db = await self._get_db()
            # Serialize read/merge/write across every service instance using
            # this SQLite file. Writing the caller's whole stale State object
            # here would silently lose deltas committed by another entrance.
            await db.execute("BEGIN IMMEDIATE")
            state_cursor = await db.execute(
                "SELECT state, lifecycle_id FROM sessions "
                "WHERE app_name=? AND user_id=? AND id=?",
                (session.app_name, session.user_id, session.id),
            )
            state_row = await state_cursor.fetchone()
            if state_row is None:
                raise KeyError(f"Session not found: {session.id}")
            if state_row["lifecycle_id"] != session.lifecycle_id:
                raise SessionLifecycleChangedError()
            durable_state = _decode_state(state_row["state"])
            for key, value in event.actions.state_delta.items():
                if value is None:
                    durable_state.pop(key, None)
                else:
                    durable_state[key] = value

            state_json = json.dumps(
                durable_state,
                ensure_ascii=False,
                allow_nan=False,
            )
            _reject_nonfinite_event_numbers(event.model_dump(mode="python"))
            event_json = event.model_dump_json()

            # Persist event
            await db.execute(
                "INSERT INTO events (id, session_app, session_user, session_id, data, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    event.id,
                    session.app_name,
                    session.user_id,
                    session.id,
                    event_json,
                    event.timestamp,
                ),
            )
            # Update session state + timestamp
            now = time.time()
            await db.execute(
                "UPDATE sessions SET state=?, last_update_time=? "
                "WHERE app_name=? AND user_id=? AND id=?",
                (
                    state_json,
                    now,
                    session.app_name,
                    session.user_id,
                    session.id,
                ),
            )
            commit_task = asyncio.create_task(db.commit())
            try:
                await asyncio.shield(commit_task)
            except asyncio.CancelledError:
                # aiosqlite executes work on a background thread.  Do not
                # close the connection or roll back live state while the
                # commit outcome is still unknown.  Repeated cancellation
                # requests are deferred until the commit reaches a result.
                while not commit_task.done():
                    try:
                        await asyncio.shield(commit_task)
                    except asyncio.CancelledError:
                        continue
                commit_task.result()
                committed = True
                session.last_update_time = now
                self._replace_durable_live_state(session.state, durable_state)
                raise
            else:
                committed = True
                session.last_update_time = now
                self._replace_durable_live_state(session.state, durable_state)
        except BaseException:
            if not committed:
                del session.events[previous_event_count:]
                session.state._restore_checkpoint(previous_state)
                session.last_update_time = previous_update_time
                event.actions.state_delta = previous_action_delta
            raise
        finally:
            if db is not None:
                await _close_db(db)

        return event

    @staticmethod
    def _replace_durable_live_state(
        state: State,
        durable_state: dict[str, object],
    ) -> None:
        """Refresh durable keys while preserving process-local temp state."""
        temp_state = {
            key: value
            for key, value in state.items()
            if isinstance(key, str) and key.startswith(State.TEMP_PREFIX)
        }
        state._replace_committed_values({**durable_state, **temp_state})
