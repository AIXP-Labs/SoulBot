"""BaseChatHistoryService — abstract interface for persistent chat history."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar, Optional

from pydantic import BaseModel

MAX_HISTORY_QUERY_LIMIT = 1000


class HistoryRecentSessionUnsupportedError(RuntimeError):
    """The backend cannot select a bounded, scoped Session tail."""

    code = 'HISTORY_RECENT_SESSION_UNSUPPORTED'

    def __init__(self):
        super().__init__('History backend does not provide recent Session queries')


def validate_history_app(app_name: str | None) -> None:
    if app_name is not None and not isinstance(app_name, str):
        raise TypeError('History App must be a string or None for the bare API')


def validate_history_limit(limit: int) -> int:
    """Validate a history query limit at the storage boundary."""
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not 1 <= limit <= MAX_HISTORY_QUERY_LIMIT
    ):
        raise ValueError(
            f"limit must be an integer between 1 and {MAX_HISTORY_QUERY_LIMIT}"
        )
    return limit


class ChatMessage(BaseModel):
    """A single chat message record."""

    id: int = 0
    user_id: str = "default"
    agent: str = ""
    session_id: str = ""
    role: str = ""  # "user" | "assistant"
    content: str = ""
    l2_json: str = ""  # L2 audit JSON (assistant only)
    created_at: int = 0  # unix timestamp (seconds)


class BaseChatHistoryService(ABC):
    """Abstract base for persistent chat history storage.

    Records every message (user + assistant) to a durable store,
    queryable by agent, session, keyword, or time range.
    """

    supports_app_scope: ClassVar[bool] = False

    def for_app(self, app_name: str):
        """An explicit App view; legacy/custom backends must opt in honestly."""
        from .app_scope import AppHistoryView, HistoryAppScopeUnsupportedError

        if not self.supports_app_scope:
            raise HistoryAppScopeUnsupportedError()
        return AppHistoryView(self, app_name)

    async def validate_app_scope(self) -> None:
        """Validate backend readiness before a destructive framework callback."""

    @abstractmethod
    async def add_message(
        self,
        user_id: str,
        agent: str,
        session_id: str,
        role: str,
        content: str,
        l2_json: str = "",
    ) -> None:
        """Record a single chat message."""
        ...

    @abstractmethod
    async def get_session_history(
        self,
        session_id: str,
        *,
        user_id: str | None = None,
        agent: str | None = None,
        limit: int = 100,
    ) -> list[ChatMessage]:
        """Return messages for a specific session (chronological order)."""
        ...

    async def get_recent_session_history(
        self,
        session_id: str,
        *,
        user_id: str | None = None,
        agent: str | None = None,
        limit: int = 100,
        app_name: str | None = None,
    ) -> list[ChatMessage]:
        """Select the latest ``limit`` matching records, then return oldest first.

        The ordering key is ``(created_at, id)``. This optional capability never
        falls back to a head query, unbounded read, or cross-Session query.
        Existing custom backends remain instantiable without implementing it.
        """
        validate_history_app(app_name)
        validate_history_limit(limit)
        raise HistoryRecentSessionUnsupportedError()

    @abstractmethod
    async def get_agent_history(
        self,
        user_id: str,
        agent: str,
        *,
        limit: int = 50,
    ) -> list[ChatMessage]:
        """Return recent messages for a user+agent pair (newest first)."""
        ...

    @abstractmethod
    async def search(
        self,
        user_id: str,
        agent: str,
        keyword: str,
        *,
        limit: int = 20,
    ) -> list[ChatMessage]:
        """Search messages by keyword (newest first)."""
        ...

    @abstractmethod
    async def delete_agent_history(
        self,
        user_id: str,
        agent: str,
    ) -> int:
        """Delete all messages for a user+agent pair. Returns count deleted."""
        ...

    @abstractmethod
    async def delete_session_history(
        self,
        session_id: str,
        *,
        user_id: str | None = None,
        agent: str | None = None,
    ) -> int:
        """Delete all messages for a session. Returns count deleted."""
        ...

    @abstractmethod
    async def count(
        self,
        user_id: str,
        agent: Optional[str] = None,
    ) -> int:
        """Count messages for a user, optionally filtered by agent."""
        ...
