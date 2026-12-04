"""InMemorySessionService — non-persistent session storage for development."""

from __future__ import annotations

import uuid

from ..events.event import Event
from .base_session_service import BaseSessionService, SessionAlreadyExistsError, SessionLifecycleChangedError
from .session import Session
from .state import State
from .session_summary import SessionSummary, SessionSummaryPage, page_position, summary_page


class InMemorySessionService(BaseSessionService):
    """Stores sessions in a plain dict.  Data is lost on process restart."""

    def __init__(self) -> None:
        super().__init__()
        # {app_name: {user_id: {session_id: Session}}}
        self._store: dict[str, dict[str, dict[str, Session]]] = {}

    # -- helpers ------------------------------------------------------------

    def _ensure_path(self, app_name: str, user_id: str) -> dict[str, Session]:
        return self._store.setdefault(app_name, {}).setdefault(user_id, {})

    # -- CRUD ---------------------------------------------------------------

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
        sid = session_id or str(uuid.uuid4())
        async with (self.session_membership_lock(app_name, sid),
                    self.session_history_lock(app_name, user_id, sid)):
            bucket = self._ensure_path(app_name, user_id)
            if sid in bucket:
                raise SessionAlreadyExistsError(
                    f"Session '{sid}' already exists for this app and user"
                )
            session = Session(
                id=sid,
                lifecycle_id=str(uuid.uuid4()),
                app_name=app_name,
                user_id=user_id,
                agent_name=agent_name,
                last_agent=agent_name,
                title=title or "",
                state=State(state),
            )
            bucket[sid] = session
            return session

    async def update_session_title(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
        title: str,
    ) -> None:
        """Update the title of an existing session."""
        session = await self.get_session(app_name, user_id, session_id)
        if session:
            session.title = title

    async def update_last_agent(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
        agent_name: str,
    ) -> None:
        """Update the last_agent field on a session."""
        session = await self.get_session(app_name, user_id, session_id)
        if session:
            session.last_agent = agent_name

    async def get_session(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
        agent_name: str | None = None,
    ) -> Session | None:
        # When agent_name is provided, require it to match so
        # cross-agent session leak (same cli_name partition) is blocked.
        session = (
            self._store
            .get(app_name, {})
            .get(user_id, {})
            .get(session_id)
        )
        if session is None:
            return None
        if agent_name and session.agent_name and session.agent_name != agent_name:
            return None
        return session

    async def get_session_users(self, app_name: str, session_id: str) -> set[str]:
        return {user for user, bucket in self._store.get(app_name, {}).items() if session_id in bucket}

    async def list_sessions(
        self,
        app_name: str,
        user_id: str,
        agent_name: str,
    ) -> list[Session]:
        bucket = self._store.get(app_name, {}).get(user_id, {})
        result = [s for s in bucket.values() if s.agent_name == agent_name]
        return sorted(
            result,
            key=lambda s: (s.last_update_time, s.created_at, s.id),
            reverse=True,
        )

    async def list_all_sessions(
        self,
        app_name: str,
        user_id: str,
    ) -> list[Session]:
        bucket = self._store.get(app_name, {}).get(user_id, {})
        return sorted(
            bucket.values(),
            key=lambda s: (s.last_update_time, s.created_at, s.id),
            reverse=True,
        )

    async def list_session_summaries(
        self, app_name: str, user_id: str, agent_name: str, *,
        limit: int | None = None, cursor: str | None = None,
    ) -> SessionSummaryPage:
        before = page_position(app_name, user_id, agent_name, limit=limit, cursor=cursor)
        bucket = self._store.get(app_name, {}).get(user_id, {})
        items = [SessionSummary.from_session(session) for session in bucket.values()
                 if session.agent_name == agent_name]
        items.sort(key=lambda summary: summary.order_key, reverse=True)
        if before is not None:
            items = [item for item in items if item.order_key < before]
        if limit is not None:
            items = items[:limit + 1]
        return summary_page(items, app_name, user_id, agent_name, limit=limit)

    async def delete_session(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
    ) -> None:
        async with (self.session_membership_lock(app_name, session_id),
                    self.session_history_lock(app_name, user_id, session_id)):
            bucket = self._store.get(app_name, {}).get(user_id, {})
            bucket.pop(session_id, None)

    async def append_event(self, session: Session, event: Event) -> Event:
        if not event.partial or event.reasoning is not None:
            self._require_current_session(session)
        return await super().append_event(session, event)

    def _require_current_session(self, session: Session) -> Session:
        current = self._store.get(session.app_name, {}).get(session.user_id, {}).get(session.id)
        if current is None:
            raise KeyError(f"Session not found: {session.id}")
        if current.lifecycle_id != session.lifecycle_id:
            raise SessionLifecycleChangedError()
        return current

    async def update_last_agent_for_session(self, session: Session, agent_name: str) -> None:
        self._require_current_session(session).last_agent = agent_name
