"""Competing legacy migrations must converge without retrying business writes."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, closing
import sqlite3
import threading

import pytest

from soulbot.history import SqliteChatHistoryService
from soulbot.history import sqlite_history_service as module


def seed(path, *, l2=False):
    with closing(sqlite3.connect(path)) as db:
        db.execute('PRAGMA journal_mode=WAL').close()
        db.execute('CREATE TABLE chat_history (id INTEGER PRIMARY KEY AUTOINCREMENT, '
                   "user_id TEXT NOT NULL DEFAULT 'default',agent TEXT NOT NULL,"
                   'session_id TEXT NOT NULL,role TEXT NOT NULL,content TEXT NOT NULL,'
                   'created_at INTEGER NOT NULL' + (",l2_json TEXT NOT NULL DEFAULT ''" if l2 else '') + ')')
        db.execute("INSERT INTO chat_history(user_id,agent,session_id,role,content,created_at) "
                   "VALUES('u','Agent','same','user','synthetic preserved seed',17)")
        db.commit()
    return original_rows(path)


def original_rows(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute('SELECT id,user_id,agent,session_id,role,content,created_at FROM chat_history').fetchall()


def columns(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute('PRAGMA table_info(chat_history)').fetchall()


@pytest.mark.parametrize('old_l2', [False, True])
async def test_legacy_sequential_initialization_preserves_seed_and_null_owner(tmp_path, old_l2):
    path = tmp_path / 'sequential.db'
    before = seed(path, l2=old_l2)
    for app in ('A', 'B'):
        view = SqliteChatHistoryService(str(path)).for_app(app)
        await view.validate_app_scope()
        assert await view.count('u') == 0
    assert original_rows(path) == before
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('SELECT l2_json,app_name FROM chat_history').fetchall() == [('', None)]


@pytest.mark.parametrize('old_l2', [False, True])
async def test_actual_two_loop_migrations_converge_without_losing_old_rows(tmp_path, old_l2):
    path = tmp_path / 'race.db'
    before = seed(path, l2=old_l2)
    target_sql = module._MIGRATE_APP if old_l2 else module._MIGRATE_L2
    gate = threading.Barrier(2)
    log = []
    guard = threading.Lock()

    class CompetingHistory(SqliteChatHistoryService):
        @asynccontextmanager
        async def _connection(self):
            async with super()._connection() as db:
                execute = db.execute

                async def observed(sql, *args, **kwargs):
                    if sql == target_sql:
                        with guard:
                            log.append('REAL_ALTER_ATTEMPT')
                        # Both actual schema snapshots precede either ALTER.
                        await asyncio.to_thread(gate.wait, 10)
                    try:
                        return await execute(sql, *args, **kwargs)
                    except sqlite3.OperationalError as exc:
                        if sql == target_sql:
                            with guard:
                                log.append((exc.sqlite_errorcode, str(exc)))
                        raise

                db.execute = observed
                yield db

    async def initialize(app):
        view = CompetingHistory(str(path)).for_app(app)
        await view.validate_app_scope()
        return await view.count('u')

    results = await asyncio.gather(*(asyncio.to_thread(lambda name=app: asyncio.run(initialize(name)))
                                    for app in ('A', 'B')))
    assert results == [0, 0]
    assert log.count('REAL_ALTER_ATTEMPT') == 2
    errors = [entry for entry in log if isinstance(entry, tuple)]
    assert errors == [(sqlite3.SQLITE_ERROR, 'duplicate column name: ' + ('app_name' if old_l2 else 'l2_json'))]
    assert original_rows(path) == before
    assert [row[1] for row in columns(path)].count('l2_json') == 1
    assert [row[1] for row in columns(path)].count('app_name') == 1
    a, b = SqliteChatHistoryService(str(path)).for_app('A'), SqliteChatHistoryService(str(path)).for_app('B')
    await a.add_message('u', 'Agent', 'same', 'assistant', 'new A', 'new audit')
    assert await a.count('u') == 1 and await b.count('u') == 0
    assert await a.delete_session_history('same', user_id='u') == 1
    assert original_rows(path) == before


@pytest.mark.parametrize('sql', ['THIS IS NOT SQL', 'ALTER TABLE chat_history ADD COLUMN agent TEXT'])
async def test_non_target_or_non_duplicate_l2_error_is_not_swallowed(tmp_path, monkeypatch, sql):
    path = tmp_path / 'error.db'
    before = seed(path)
    service = SqliteChatHistoryService(str(path))
    with monkeypatch.context() as patch:
        patch.setattr(module, '_MIGRATE_L2', sql)
        with pytest.raises(sqlite3.OperationalError):
            await service.for_app('A').validate_app_scope()
    assert not service._initialized
    assert 'app_name' not in [row[1] for row in columns(path)]
    assert original_rows(path) == before
    await service.for_app('A').validate_app_scope()
    assert service._initialized and await service.for_app('A').count('u') == 0


@pytest.mark.parametrize('declaration', ["INTEGER NOT NULL DEFAULT ''", "TEXT DEFAULT ''", "TEXT NOT NULL DEFAULT 'wrong'"])
async def test_competing_incompatible_l2_column_does_not_become_initialized(tmp_path, declaration):
    path = tmp_path / 'incompatible.db'
    before = seed(path)

    class ChangedSchemaHistory(SqliteChatHistoryService):
        @asynccontextmanager
        async def _connection(self):
            async with super()._connection() as db:
                execute = db.execute

                async def competing(sql, *args, **kwargs):
                    if sql == module._MIGRATE_L2:
                        cursor = await execute('ALTER TABLE chat_history ADD COLUMN l2_json ' + declaration)
                        await cursor.close()
                    return await execute(sql, *args, **kwargs)

                db.execute = competing
                yield db

    service = ChangedSchemaHistory(str(path))
    with pytest.raises(sqlite3.OperationalError, match='duplicate column name: l2_json'):
        await service.for_app('A').validate_app_scope()
    assert not service._initialized
    assert 'app_name' not in [row[1] for row in columns(path)]
    assert original_rows(path) == before


async def test_unidentified_duplicate_text_does_not_hide_a_different_failure(tmp_path):
    path = tmp_path / 'unidentified.db'
    before = seed(path)
    failure = sqlite3.OperationalError('duplicate column name: l2_json')

    class UnidentifiedErrorHistory(SqliteChatHistoryService):
        @asynccontextmanager
        async def _connection(self):
            async with super()._connection() as db:
                execute = db.execute

                async def failed(sql, *args, **kwargs):
                    if sql == module._MIGRATE_L2:
                        raise failure
                    return await execute(sql, *args, **kwargs)

                db.execute = failed
                yield db

    service = UnidentifiedErrorHistory(str(path))
    with pytest.raises(sqlite3.OperationalError) as caught:
        await service.for_app('A').validate_app_scope()
    assert caught.value is failure and not service._initialized
    assert original_rows(path) == before
