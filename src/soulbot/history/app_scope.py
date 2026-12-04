"""Explicit App views, separate from legacy caller-owned bare History APIs."""
from __future__ import annotations

import inspect

from .base_history_service import BaseChatHistoryService, HistoryRecentSessionUnsupportedError


class HistoryAppScopeError(RuntimeError):
    code = 'HISTORY_APP_SCOPE_UNAVAILABLE'


class HistoryAppScopeUnsupportedError(HistoryAppScopeError):
    code = 'HISTORY_APP_SCOPE_UNSUPPORTED'

    def __init__(self):
        super().__init__('History backend does not provide an App-scoped contract')


class HistoryAppScopeMismatchError(HistoryAppScopeError):
    code = 'HISTORY_APP_SCOPE_MISMATCH'

    def __init__(self):
        super().__init__('History view does not match the requested App')


class HistoryAppSchemaError(HistoryAppScopeError):
    code = 'HISTORY_APP_SCHEMA_UNSUPPORTED'

    def __init__(self):
        super().__init__('History App column has an unsupported schema')


def history_for_app(history, app_name: str):
    """Require capability; do not guess App from Agent, user, SID or old rows."""
    if not isinstance(app_name, str):
        raise TypeError('History App must be a string')
    factory = getattr(history, 'for_app', None)
    if not callable(factory) or inspect.iscoroutinefunction(factory):
        raise HistoryAppScopeUnsupportedError()
    view = factory(app_name)
    if inspect.isawaitable(view):
        if inspect.iscoroutine(view):
            view.close()
        raise HistoryAppScopeUnsupportedError()
    if getattr(view, 'app_name', None) != app_name:
        raise HistoryAppScopeMismatchError()
    if not all(callable(getattr(view, name, None)) for name in (
        'add_message', 'get_session_history', 'get_agent_history', 'search',
        'delete_agent_history', 'delete_session_history', 'count', 'validate_app_scope',
    )):
        raise HistoryAppScopeUnsupportedError()
    return view


class AppHistoryView(BaseChatHistoryService):
    """Keep the old method shape while forwarding an explicit immutable App."""

    supports_app_scope = True

    def __init__(self, backend, app_name: str):
        if not isinstance(app_name, str):
            raise TypeError('History App must be a string')
        self._backend = backend
        self._app_name = app_name

    @property
    def app_name(self):
        return self._app_name

    def for_app(self, app_name: str):
        if app_name != self.app_name:
            raise HistoryAppScopeMismatchError()
        return self

    async def validate_app_scope(self):
        await self._backend.validate_app_scope()

    async def add_message(self, user_id, agent, session_id, role, content, l2_json=''):
        return await self._backend.add_message(user_id, agent, session_id, role, content,
            l2_json, app_name=self.app_name)

    async def get_session_history(self, session_id, *, user_id=None, agent=None, limit=100):
        return await self._backend.get_session_history(session_id, user_id=user_id,
            agent=agent, limit=limit, app_name=self.app_name)

    async def get_recent_session_history(self, session_id, *, user_id=None, agent=None, limit=100):
        query = getattr(self._backend, 'get_recent_session_history', None)
        if not callable(query):
            raise HistoryRecentSessionUnsupportedError()
        return await query(session_id, user_id=user_id, agent=agent,
            limit=limit, app_name=self.app_name)

    async def get_agent_history(self, user_id, agent, *, limit=50):
        return await self._backend.get_agent_history(user_id, agent, limit=limit, app_name=self.app_name)

    async def search(self, user_id, agent, keyword, *, limit=20):
        return await self._backend.search(user_id, agent, keyword, limit=limit, app_name=self.app_name)

    async def delete_agent_history(self, user_id, agent):
        return await self._backend.delete_agent_history(user_id, agent, app_name=self.app_name)

    async def delete_session_history(self, session_id, *, user_id=None, agent=None):
        return await self._backend.delete_session_history(session_id,
            user_id=user_id, agent=agent, app_name=self.app_name)

    async def count(self, user_id, agent=None):
        return await self._backend.count(user_id, agent, app_name=self.app_name)
