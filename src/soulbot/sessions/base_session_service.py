"""BaseSessionService — abstract interface for session persistence."""

from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from contextlib import asynccontextmanager
from dataclasses import dataclass
import threading
from typing import AsyncIterator, ClassVar
from collections.abc import Awaitable, Callable
from pathlib import Path

from ..events.event import Event
from .session import Session
from .state import State
from .session_summary import SessionSummary, SessionSummaryPage, page_position, summary_page


class SessionAlreadyExistsError(ValueError):
    """Raised when a session identity is already present in a backend."""


class SessionLifecycleChangedError(RuntimeError):
    """A retained Session no longer owns the current row at its public ID."""

    code = "SESSION_LIFECYCLE_CHANGED"

    def __init__(self) -> None:
        super().__init__("Session lifecycle changed before persistence")


@dataclass
class _SessionRunLockEntry:
    """Reference-counted cross-loop lock for one session identity."""

    lock: threading.Lock
    users: int = 0


class BaseSessionService(ABC):
    """Abstract base for session storage backends."""

    _session_run_locks: ClassVar[
        dict[tuple[object, str, str, str], _SessionRunLockEntry]
    ] = {}
    _session_run_locks_guard: ClassVar[threading.RLock] = threading.RLock()

    def __init__(self) -> None:
        self._session_run_namespace: object = (type(self), id(self))

    def _session_run_lock_namespace(self) -> object:
        """Return the backend identity used to coordinate session turns."""
        return getattr(self, "_session_run_namespace", (type(self), id(self)))

    def _history_commit_identity(self) -> tuple[object, Path | None]:
        return ("session-history", self._session_run_lock_namespace()), None

    async def _prepare_history_commit(self) -> None:
        """Official DB backends initialize before taking the short commit fence."""

    @asynccontextmanager
    async def session_membership_lock(
        self, app_name: str, session_id: str,
    ) -> AsyncIterator[None]:
        """Serialize same-SID membership changes and legacy owner decisions.

        Public History admission and built-in CRUD take this before History.
        Host native actions take Engine -> membership -> History; never first
        acquire membership while holding History admission. Same-task reentry
        retains the membership already reserved by public History admission.
        SQLite services sharing a file coordinate
        across processes; other backends retain their backend namespace's
        process-local contract and may override this non-abstract extension.
        """
        from .history_commit import history_commit_lock

        await self._prepare_history_commit()
        namespace, path = self._history_commit_identity()
        if path is not None:
            path = path.with_name(path.name + '.membership')
        async with history_commit_lock(("session-membership", namespace), path,
                                       app_name, "all-users", session_id):
            yield

    @asynccontextmanager
    async def session_history_lock(
        self, app_name: str, user_id: str, session_id: str,
    ) -> AsyncIterator[None]:
        """Admit CRUD/history commits, never a model turn or a Manager action.

        Reserve same-SID membership before exposing History so same-task CRUD
        reentry cannot wait behind an independent membership owner waiting for
        this History fence. Host callers that need Engine admission take that
        first. Both admissions cover only this short critical section.

        Custom backends retain process-local instance coordination unless they
        override the backend identity or membership extension. Same-task CRUD
        reentry is supported; inherited child-task context grants no ownership.
        """
        from .history_commit import history_commit_lock

        await self._prepare_history_commit()
        namespace, path = self._history_commit_identity()
        async with self.session_membership_lock(app_name, session_id):
            async with history_commit_lock(namespace, path, app_name, user_id, session_id):
                yield

    async def commit_history_for_session(
        self, session: Session, write: Callable[[], Awaitable[object]],
    ) -> object:
        """Validate the retained lifetime and drain one History commit under it.

        No callback/Runner replay occurs. Callers using the bare History API
        still own their own admission and must not treat it as Session-aware.
        """
        from .history_commit import drain_history_commit

        async with self.session_history_lock(session.app_name, session.user_id, session.id):
            current = await self.get_session_metadata(session.app_name, session.user_id, session.id)
            if current is None or current.lifecycle_id != session.lifecycle_id:
                raise SessionLifecycleChangedError()
            return await drain_history_commit(write)

    @asynccontextmanager
    async def session_run_lock(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
    ) -> AsyncIterator[None]:
        """Serialize turns that mutate the same persisted session identity.

        Session implementations load state into a mutable object and write it
        back after events are appended. Running two turns concurrently would
        otherwise permit lost state updates and nondeterministic event order.
        Locks are removed when the final holder/waiter exits, so arbitrary
        session IDs do not create an unbounded registry.
        """
        # Third-party backends that predate BaseSessionService.__init__ remain
        # supported, but only coordinate within their own instance.
        namespace = self._session_run_lock_namespace()
        key = (namespace, app_name, user_id, session_id)
        with BaseSessionService._session_run_locks_guard:
            entry = BaseSessionService._session_run_locks.get(key)
            if entry is None:
                entry = _SessionRunLockEntry(lock=threading.Lock())
                BaseSessionService._session_run_locks[key] = entry
            entry.users += 1

        acquired = False
        try:
            # A non-blocking acquire plus an async sleep is cancellation-safe:
            # no worker can acquire the lock after its waiting coroutine has
            # already been cancelled and leave the session permanently locked.
            while not acquired:
                acquired = entry.lock.acquire(blocking=False)
                if not acquired:
                    await asyncio.sleep(0.01)
            yield
        finally:
            if acquired:
                entry.lock.release()
            with BaseSessionService._session_run_locks_guard:
                entry.users -= 1
                if (
                    entry.users == 0
                    and BaseSessionService._session_run_locks.get(key) is entry
                ):
                    BaseSessionService._session_run_locks.pop(key, None)

    @abstractmethod
    async def create_session(
        self,
        app_name: str,
        user_id: str,
        *,
        agent_name: str,
        session_id: str | None = None,
        state: dict[str, object] | None = None,
        title: str | None = None,
    ) -> Session:
        ...

    @abstractmethod
    async def get_session(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
        agent_name: str | None = None,
    ) -> Session | None:
        ...

    async def get_session_metadata(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
        agent_name: str | None = None,
    ) -> Session | None:
        """Read identity/state without events; older backends retain a safe fallback."""
        kwargs = {"agent_name": agent_name} if agent_name is not None else {}
        session = await self.get_session(app_name, user_id, session_id, **kwargs)
        return session.model_copy(update={"events": []}) if session is not None else None

    async def get_session_users(self, app_name: str, session_id: str) -> set[str] | None:
        """Users of a public SID; None means a legacy owner cannot be proved."""
        return None

    @abstractmethod
    async def list_sessions(
        self,
        app_name: str,
        user_id: str,
        agent_name: str,
    ) -> list[Session]:
        ...

    async def list_all_sessions(
        self,
        app_name: str,
        user_id: str,
    ) -> list[Session]:
        """List sessions across all agents."""
        return []

    async def list_session_summaries(
        self, app_name: str, user_id: str, agent_name: str, *,
        limit: int | None = None, cursor: str | None = None,
    ) -> SessionSummaryPage:
        """Metadata-only list contract; old custom backends retain a fallback.

        Built-in backends override this to avoid loading persistent state.
        The older list_sessions method continues to return stateful Sessions.
        """
        before = page_position(app_name, user_id, agent_name, limit=limit, cursor=cursor)
        sessions = await self.list_sessions(app_name, user_id, agent_name)
        items = sorted((SessionSummary.from_session(session) for session in sessions),
                       key=lambda summary: summary.order_key, reverse=True)
        if before is not None:
            items = [item for item in items if item.order_key < before]
        if limit is not None:
            items = items[:limit + 1]
        return summary_page(items, app_name, user_id, agent_name, limit=limit)

    @abstractmethod
    async def delete_session(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
    ) -> None:
        ...

    async def update_last_agent(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
        agent_name: str,
    ) -> None:
        """Update the last_agent field on a session."""

    async def update_last_agent_for_session(self, session: Session, agent_name: str) -> None:
        """Session-aware update; legacy custom backends retain their old API.

        Official backends override this with an atomic generation check.
        """
        await self.update_last_agent(session.app_name, session.user_id, session.id, agent_name)

    async def append_event(self, session: Session, event: Event) -> Event:
        """Append an event to *session* and apply its side effects.

        This base implementation handles:
        1. Skipping partial content/activity events while retaining reasoning.
        2. Stripping ``temp:`` keys from the persisted state_delta.
        3. Applying the state_delta to ``session.state``.
        4. Appending the event to ``session.events``.

        Subclasses that override this should call ``super().append_event()``
        or replicate the same logic.
        """
        if event.partial and event.reasoning is None:
            return event

        # State writes made directly by custom agents/callbacks are tracked in
        # ``State._delta``. Fold them into the next committed event so every
        # backend observes the same event-sourced persistence contract.
        pending_delta = session.state.commit_delta()
        if pending_delta:
            merged_delta = pending_delta
            merged_delta.update(event.actions.state_delta)
            event.actions.state_delta = merged_delta

        # Apply state_delta
        if event.actions.state_delta:
            # Strip temp: keys for persistence (but still apply to live state)
            persisted_delta: dict[str, object] = {}
            for key, value in event.actions.state_delta.items():
                session.state.apply_delta({key: value})
                if not key.startswith(State.TEMP_PREFIX):
                    persisted_delta[key] = value
            # Overwrite the delta so only persistable keys remain
            event.actions.state_delta = persisted_delta

        session.events.append(event)
        session.last_update_time = time.time()
        return event
