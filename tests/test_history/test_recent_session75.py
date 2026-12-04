"""Bounded Session tail queries; only disposable local History backends."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from soulbot.history import (
    AppHistoryView,
    BaseChatHistoryService,
    InMemoryChatHistoryService,
    SqliteChatHistoryService,
)


@pytest.fixture(params=['sqlite', 'memory'])
def history(request, tmp_path):
    if request.param == 'sqlite':
        return SqliteChatHistoryService(str(tmp_path / 'history.db'))
    return InMemoryChatHistoryService()


def fixed_time(monkeypatch, history, value=123):
    module = (
        'soulbot.history.sqlite_history_service'
        if isinstance(history, SqliteChatHistoryService)
        else 'soulbot.history.in_memory_history_service'
    )
    monkeypatch.setattr(module + '.time', SimpleNamespace(
        time=lambda: value, monotonic=time.monotonic,
    ))


async def seed(view, count):
    for index in range(count):
        await view.add_message('u', 'Agent', 'sid', 'user', f'record-{index}', 'audit')


async def recent(view, **kwargs):
    query = getattr(view, 'get_recent_session_history', None)
    assert callable(query), 'History must expose the bounded recent-Session operation'
    return await query('sid', user_id='u', agent='Agent', **kwargs)


@pytest.mark.parametrize('count', [0, 19, 20, 21, 1005])
async def test_tail_threshold_and_old_ascending_contract(history, monkeypatch, count):
    fixed_time(monkeypatch, history)
    view = history.for_app('App')
    await seed(view, count)
    rows = await recent(view, limit=20)
    assert [row.content for row in rows] == [
        f'record-{index}' for index in range(max(0, count - 20), count)
    ]
    assert [(row.created_at, row.id) for row in rows] == sorted(
        (row.created_at, row.id) for row in rows
    )
    old = await view.get_session_history('sid', user_id='u', agent='Agent', limit=20)
    assert [row.content for row in old] == [f'record-{index}' for index in range(min(20, count))]
    assert await view.count('u', 'Agent') == count


async def test_app_user_agent_and_session_filters_apply_before_tail(history, monkeypatch):
    fixed_time(monkeypatch, history)
    view = history.for_app('App')
    await seed(view, 21)
    await history.for_app('Other').add_message('u', 'Agent', 'sid', 'user', 'other-app')
    await history.add_message('u', 'Agent', 'sid', 'user', 'legacy-null')
    await history.for_app('').add_message('u', 'Agent', 'sid', 'user', 'empty-app')
    for user, agent, sid in [('other', 'Agent', 'sid'), ('u', 'Other', 'sid'), ('u', 'Agent', 'other')]:
        await view.add_message(user, agent, sid, 'user', 'foreign-scope')
    assert [row.content for row in await recent(view, limit=2)] == ['record-19', 'record-20']
    bare = await recent(history, limit=2)
    assert [row.content for row in bare] == ['legacy-null', 'empty-app']
    empty = await recent(history.for_app(''), limit=20)
    assert [row.content for row in empty] == ['empty-app']


async def test_time_then_id_order_and_returned_dto_is_a_copy(history, monkeypatch):
    view = history.for_app('App')
    for index, stamp in enumerate([30, 10, 30, 20]):
        fixed_time(monkeypatch, history, stamp)
        await view.add_message('u', 'Agent', 'sid', 'user', f'record-{index}', f'l2-{index}')
    rows = await recent(view, limit=3)
    assert [row.content for row in rows] == ['record-3', 'record-0', 'record-2']
    assert [row.l2_json for row in rows] == ['l2-3', 'l2-0', 'l2-2']
    rows[0].content = 'mutated-copy'
    assert [row.content for row in await recent(view, limit=3)] == ['record-3', 'record-0', 'record-2']


@pytest.mark.parametrize('limit', [1, 1000])
async def test_supported_query_limits(history, limit):
    await seed(history.for_app('App'), 3)
    rows = await recent(history.for_app('App'), limit=limit)
    assert len(rows) == min(limit, 3)
    assert rows[-1].content == 'record-2'


@pytest.mark.parametrize('limit', [0, -1, 1001, True, 1.5, '20', None])
async def test_invalid_limits_fail_before_storage(history, monkeypatch, limit):
    def storage_must_not_run(*args, **kwargs):
        raise AssertionError('Invalid limits must fail before storage access')
    if isinstance(history, SqliteChatHistoryService):
        monkeypatch.setattr(history, '_ensure_db', storage_must_not_run)
    else:
        monkeypatch.setattr(history, '_snapshot', storage_must_not_run)
    with pytest.raises(ValueError, match='limit must be an integer'):
        await recent(history.for_app('App'), limit=limit)


class LegacyHistory(BaseChatHistoryService):
    """Existing third-party implementations remain instantiable."""
    supports_app_scope = True

    async def add_message(self, *args, **kwargs):
        raise AssertionError('No writes expected')

    async def get_session_history(self, *args, **kwargs):
        raise AssertionError('No downgrade to the old head query')

    async def get_agent_history(self, *args, **kwargs):
        raise AssertionError('No downgrade to a cross-Session query')

    async def search(self, *args, **kwargs):
        raise AssertionError('No broad search fallback')

    async def delete_agent_history(self, *args, **kwargs):
        raise AssertionError('No writes expected')

    async def delete_session_history(self, *args, **kwargs):
        raise AssertionError('No writes expected')

    async def count(self, *args, **kwargs):
        raise AssertionError('No count fallback')


async def test_old_custom_backend_has_explicit_unsupported_default():
    from soulbot.history import HistoryRecentSessionUnsupportedError

    legacy = LegacyHistory()
    for view in (legacy, legacy.for_app('App')):
        with pytest.raises(HistoryRecentSessionUnsupportedError) as error:
            await recent(view, limit=20)
        assert error.value.code == 'HISTORY_RECENT_SESSION_UNSUPPORTED'


async def test_app_view_does_not_guess_tail_support_or_rebind_app():
    from soulbot.history import HistoryRecentSessionUnsupportedError

    view = AppHistoryView(SimpleNamespace(), 'App')
    with pytest.raises(HistoryRecentSessionUnsupportedError):
        await recent(view, limit=20)
    assert view.for_app('App') is view
    with pytest.raises(RuntimeError, match='does not match'):
        view.for_app('Other')


async def test_sqlite_limits_rows_at_the_storage_query(tmp_path, monkeypatch):
    import aiosqlite

    history = SqliteChatHistoryService(str(tmp_path / 'bounded.db'))
    await history.validate_app_scope()
    await seed(history.for_app('App'), 21)
    original = aiosqlite.Connection.execute
    observed = []

    def observe(self, sql, parameters=()):
        if sql.startswith('SELECT id, user_id'):
            observed.append((sql, parameters))
        return original(self, sql, parameters)

    monkeypatch.setattr(aiosqlite.Connection, 'execute', observe)
    rows = await recent(history.for_app('App'), limit=2)
    assert [row.content for row in rows] == ['record-19', 'record-20']
    assert len(observed) == 1
    sql, parameters = observed[0]
    assert 'LIMIT ?' in sql
    assert parameters[-1] == 2
