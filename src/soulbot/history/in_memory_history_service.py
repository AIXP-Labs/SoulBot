"""InMemoryChatHistoryService — non-persistent history for testing."""

from __future__ import annotations

import time
import threading
from heapq import nlargest
from typing import Optional

from .base_history_service import (
    BaseChatHistoryService,
    ChatMessage,
    validate_history_limit,
    validate_history_app,
)


class InMemoryChatHistoryService(BaseChatHistoryService):
    """Stores chat history in memory. Data is lost on restart.

    Primarily used in unit tests to avoid SQLite I/O. A short instance-local
    thread lock also supports callers in different event-loop threads. It
    protects records and their App metadata together, never an awaited turn.
    """

    supports_app_scope = True

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._messages: list[ChatMessage] = []
        self._next_id: int = 1
        self._message_apps: dict[int, str | None] = {}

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
        with self._lock:
            msg = ChatMessage(
                id=self._next_id,
                user_id=user_id,
                agent=agent,
                session_id=session_id,
                role=role,
                content=content,
                l2_json=l2_json,
                created_at=int(time.time()),
            )
            self._messages.append(msg)
            self._message_apps[msg.id] = app_name
            self._next_id += 1

    def _snapshot(self):
        # Official operations never mutate a stored ChatMessage after creation;
        # returned DTOs are copies. Snapshot membership + App atomically, then
        # filter/sort/copy outside the lock to keep the critical section short.
        with self._lock:
            return tuple((message, self._message_apps.get(message.id)) for message in self._messages)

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
        msgs = [
            m
            for m, owner_app in self._snapshot()
            if m.session_id == session_id
            and (app_name is None or owner_app == app_name)
            and (user_id is None or m.user_id == user_id)
            and (agent is None or m.agent == agent)
        ]
        msgs.sort(key=lambda m: (m.created_at, m.id))
        return [message.model_copy(deep=True) for message in msgs[:limit]]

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
        # Keep the release72 membership/App snapshot coherent. Tail selection
        # retains at most limit records and does not sort every matching row.
        newest = nlargest(limit, (
            message for message, owner_app in self._snapshot()
            if message.session_id == session_id
            and (app_name is None or owner_app == app_name)
            and (user_id is None or message.user_id == user_id)
            and (agent is None or message.agent == agent)
        ), key=lambda message: (message.created_at, message.id))
        return [message.model_copy(deep=True) for message in reversed(newest)]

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
        msgs = [
            m for m, owner_app in self._snapshot()
            if m.user_id == user_id and m.agent == agent
            and (app_name is None or owner_app == app_name)
        ]
        msgs.sort(key=lambda m: (m.created_at, m.id), reverse=True)
        return [message.model_copy(deep=True) for message in msgs[:limit]]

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
        kw = keyword.lower()
        msgs = [
            m for m, owner_app in self._snapshot()
            if m.user_id == user_id and m.agent == agent and kw in m.content.lower()
            and (app_name is None or owner_app == app_name)
        ]
        msgs.sort(key=lambda m: (m.created_at, m.id), reverse=True)
        return [message.model_copy(deep=True) for message in msgs[:limit]]

    async def delete_agent_history(
        self,
        user_id: str,
        agent: str,
        *,
        app_name: str | None = None,
    ) -> int:
        validate_history_app(app_name)
        with self._lock:
            before = len(self._messages)
            self._messages = [
                m for m in self._messages
                if not (m.user_id == user_id and m.agent == agent
                        and (app_name is None or self._message_apps.get(m.id) == app_name))
            ]
            self._prune_apps()
            return before - len(self._messages)

    async def delete_session_history(
        self,
        session_id: str,
        *,
        user_id: str | None = None,
        agent: str | None = None,
        app_name: str | None = None,
    ) -> int:
        validate_history_app(app_name)
        with self._lock:
            before = len(self._messages)
            self._messages = [
                m for m in self._messages
                if not (
                    m.session_id == session_id
                    and (app_name is None or self._message_apps.get(m.id) == app_name)
                    and (user_id is None or m.user_id == user_id)
                    and (agent is None or m.agent == agent)
                )
            ]
            self._prune_apps()
            return before - len(self._messages)

    async def count(
        self,
        user_id: str,
        agent: Optional[str] = None,
        *,
        app_name: str | None = None,
    ) -> int:
        validate_history_app(app_name)
        if agent:
            return sum(
                1 for m, owner_app in self._snapshot()
                if m.user_id == user_id and m.agent == agent
                and (app_name is None or owner_app == app_name)
            )
        return sum(1 for m, owner_app in self._snapshot() if m.user_id == user_id
                   and (app_name is None or owner_app == app_name))

    def _prune_apps(self):
        with self._lock:
            self._message_apps = {m.id: self._message_apps.get(m.id) for m in self._messages}
