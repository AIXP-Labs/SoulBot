"""Official History App identity; no providers, models or external I/O."""
from __future__ import annotations
from contextlib import closing

import logging
import asyncio
import sqlite3
import threading
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from soulbot.agents import BaseAgent
from soulbot.events import Content, Event, Part
from soulbot.history import InMemoryChatHistoryService, SqliteChatHistoryService, import_history_to_session
from soulbot.runners import Runner
from soulbot.runs import SQLiteRunStore, SessionRunManager
from soulbot.server.app_state import ServerRuntime
from soulbot.server.routes.sessions import create_session_router
from soulbot.sessions import DatabaseSessionService, InMemorySessionService


class NeverAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        raise AssertionError('This fixture must not execute an agent')
        yield  # pragma: no cover - preserves the async-generator protocol


@pytest.mark.parametrize('same_agent', [False, True])
async def test_http_delete_does_not_remove_other_app_history(tmp_path, monkeypatch, same_agent):
    from soulbot.models.acp_llm import ACPLlm
    monkeypatch.setattr(ACPLlm, '_provider_session_store', None)
    calls = []

    class Receiver(BaseAgent):
        async def _run_async_impl(self, ctx):
            calls.append(ctx.session.app_name)
            yield Event(author=self.name, invocation_id=ctx.invocation_id,
                content=Content(role='model', parts=[Part(text='completion-' + ctx.session.app_name)]))

    svc = DatabaseSessionService(str(tmp_path / 'sessions.db'))
    history = SqliteChatHistoryService(str(tmp_path / 'history.db'))
    aa = Receiver(name='AgentA', engine_backend=None)
    ab = Receiver(name='AgentA' if same_agent else 'AgentB', engine_backend=None)
    ra = Runner(agent=aa, app_name='AppA', session_service=svc, history_service=history)
    rb = Runner(agent=ab, app_name='AppB', session_service=svc, history_service=history)
    for runner in (ra, rb):
        async for _ in runner.run(user_id='u', session_id='same', message='input-' + runner.app_name):
            pass
    b = await svc.get_session('AppB', 'u', 'same')
    generation, events = b.lifecycle_id, [event.model_dump_json() for event in b.events]
    store = SQLiteRunStore(tmp_path / 'runs.db')
    manager = SessionRunManager(store, enable_heartbeat=False)
    runtime = ServerRuntime(agents_dir=None, loader=None, session_service=svc, cli_name='AppA',
        loaded_agents={'AgentA': aa}, runners={'AgentA': ra}, bus=None, cmd_executor=None,
        history_service=history, run_manager=manager, runner_factory=Runner, startup_scan_done=True)
    app = FastAPI()
    app.include_router(create_session_router(runtime=runtime, max_message_parts=20,
        max_message_bytes=10000, max_stream_queue=100, logger=logging.getLogger('test69')))
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://fixture') as client:
            response = await client.delete('/apps/AgentA/users/u/sessions/same')
        assert response.status_code == 200, response.text
        rows = await history.get_session_history('same', user_id='u')
        assert [row.content for row in rows] == ['input-AppB', 'completion-AppB']
        assert response.json()['history_deleted'] == 2
        current = await svc.get_session('AppB', 'u', 'same')
        assert current.lifecycle_id == generation
        assert [event.model_dump_json() for event in current.events] == events
        assert calls == ['AppA', 'AppB']
    finally:
        await manager.shutdown()
        await store.close()


@pytest.mark.parametrize('kind', ['sqlite', 'memory'])
async def test_all_official_operations_bind_the_app(tmp_path, kind):
    history = SqliteChatHistoryService(str(tmp_path / 'history.db')) if kind == 'sqlite' else InMemoryChatHistoryService()
    a, b = history.for_app('A'), history.for_app('B')
    for view, label in [(a, 'A'), (b, 'B')]:
        await view.add_message('u', 'Agent', 'same', 'user', 'keyword-' + label)
        await view.add_message('other', 'Agent', 'same', 'user', 'other-user-' + label)
        await view.add_message('u', 'Other', 'other', 'assistant', 'other-agent-' + label)
    assert [row.content for row in await a.get_session_history('same', user_id='u')] == ['keyword-A']
    assert [row.content for row in await b.get_agent_history('u', 'Agent')] == ['keyword-B']
    assert [row.content for row in await a.search('u', 'Agent', 'keyword')] == ['keyword-A']
    assert await a.count('u') == await b.count('u') == 2
    assert await a.delete_agent_history('u', 'Agent') == 1
    assert await a.delete_session_history('same') == 1
    assert await a.count('u') == 1 and await b.count('u') == 2
    assert await history.count('u') == 3  # deliberately bare caller-owned API


@pytest.mark.parametrize('kind', ['sqlite', 'memory'])
async def test_legacy_rows_are_not_guessed_or_deleted_by_scoped_view(tmp_path, kind):
    history = SqliteChatHistoryService(str(tmp_path / 'history.db')) if kind == 'sqlite' else InMemoryChatHistoryService()
    await history.add_message('u', 'Agent', 'same', 'user', 'unattributed old row')
    view = history.for_app('A')
    assert await view.get_session_history('same') == []
    assert await view.search('u', 'Agent', 'old') == []
    assert await view.count('u') == 0
    assert await view.delete_session_history('same') == 0
    assert await history.count('u') == 1


@pytest.mark.parametrize('kind', ['sqlite', 'memory'])
async def test_tool_and_import_read_only_the_context_app(tmp_path, kind):
    from soulbot.tools.history_tool import create_history_tool

    history = SqliteChatHistoryService(str(tmp_path / 'history.db')) if kind == 'sqlite' else InMemoryChatHistoryService()
    await history.add_message('u', 'Agent', 'old', 'user', 'legacy-not-guessed')
    for app in ('A', 'B'):
        await history.for_app(app).add_message('u', 'Agent', 'old', 'user', 'keyword-' + app)
    service = InMemorySessionService()
    session = await service.create_session('B', 'u', agent_name='Agent', session_id='new')
    tool = create_history_tool(history, default_agent='Agent')
    text = await tool(keyword='keyword', tool_context=SimpleNamespace(session=session))
    assert 'keyword-B' in text and 'keyword-A' not in text and 'legacy' not in text
    text = await tool(tool_context=SimpleNamespace(session=session))
    assert 'keyword-B' in text and 'keyword-A' not in text and 'legacy' not in text
    assert await import_history_to_session(history, service, session, 'u', 'Agent') == 1
    assert [event.content.parts[0].text for event in session.events] == ['keyword-B']


async def test_legacy_null_is_not_automatically_imported():
    history, service = InMemoryChatHistoryService(), InMemorySessionService()
    await history.add_message('u', 'Agent', 'old', 'assistant', 'unattributed')
    session = await service.create_session('A', 'u', agent_name='Agent', session_id='new')
    assert await import_history_to_session(history, service, session, 'u', 'Agent') == 0
    assert session.events == []
    assert await history.count('u') == 1


async def test_rebinding_is_idempotent_but_other_app_does_not_downgrade():
    from soulbot.history import HistoryAppScopeMismatchError, history_for_app

    view = InMemoryChatHistoryService().for_app('A')
    assert view.for_app('A') is view and history_for_app(view, 'A') is view
    with pytest.raises(HistoryAppScopeMismatchError):
        view.for_app('B')
    with pytest.raises(HistoryAppScopeMismatchError):
        Runner(agent=NeverAgent(name='Agent', engine_backend=None), app_name='B',
            session_service=InMemorySessionService(), history_service=view)
    with pytest.raises(AttributeError):
        view.app_name = 'B'


@pytest.mark.parametrize('invalid', [None, True, 17, []])
async def test_view_requires_explicit_string_app(invalid):
    with pytest.raises(TypeError):
        InMemoryChatHistoryService().for_app(invalid)


@pytest.mark.parametrize('kind', ['sqlite', 'memory'])
async def test_empty_app_is_distinct_from_unattributed_and_invalid_kw_rejects(tmp_path, kind):
    history = SqliteChatHistoryService(str(tmp_path / 'history.db')) if kind == 'sqlite' else InMemoryChatHistoryService()
    await history.add_message('u', 'Agent', 's', 'user', 'unattributed')
    await history.for_app('').add_message('u', 'Agent', 's', 'user', 'empty-app')
    assert [row.content for row in await history.for_app('').get_session_history('s')] == ['empty-app']
    for operation in (
        lambda: history.add_message('u', 'Agent', 's', 'user', 'bad', app_name=True),
        lambda: history.count('u', app_name=17),
        lambda: history.delete_session_history('s', app_name=False),
    ):
        with pytest.raises(TypeError):
            await operation()
    assert await history.count('u') == 2


def _old_database(path, app_column=''):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('CREATE TABLE chat_history (id INTEGER PRIMARY KEY AUTOINCREMENT, '
            "user_id TEXT NOT NULL DEFAULT 'default',agent TEXT NOT NULL,session_id TEXT NOT NULL,"
            "role TEXT NOT NULL,content TEXT NOT NULL,l2_json TEXT NOT NULL DEFAULT '',created_at INTEGER NOT NULL"
            + app_column + ')')
        db.execute("INSERT INTO chat_history(user_id,agent,session_id,role,content,l2_json,created_at) "
            "VALUES('u','Agent','s','assistant','synthetic old body','old audit',17)")


async def test_sqlite_additive_migration_preserves_old_columns_rows_and_is_idempotent(tmp_path):
    path = tmp_path / 'old.db'
    _old_database(path)
    with closing(sqlite3.connect(path)) as db, db:
        before_info = db.execute('PRAGMA table_info(chat_history)').fetchall()
        before_rows = db.execute('SELECT id,user_id,agent,session_id,role,content,l2_json,created_at FROM chat_history').fetchall()
    a, b = SqliteChatHistoryService(str(path)), SqliteChatHistoryService(str(path))
    await asyncio.gather(a.for_app('A').validate_app_scope(), b.for_app('B').validate_app_scope())
    await a.for_app('A').add_message('u', 'Agent', 's', 'user', 'new A')
    assert await b.for_app('B').count('u') == 0
    assert await a.for_app('A').delete_session_history('s') == 1
    with closing(sqlite3.connect(path)) as db, db:
        after_info = db.execute('PRAGMA table_info(chat_history)').fetchall()
        assert after_info[:-1] == before_info
        assert after_info[-1][1:] == ('app_name', 'TEXT', 0, 'NULL', 0)
        assert db.execute('SELECT id,user_id,agent,session_id,role,content,l2_json,created_at FROM chat_history').fetchall() == before_rows
        assert db.execute('SELECT app_name FROM chat_history').fetchall() == [(None,)]
        assert len([row for row in after_info if row[1] == 'app_name']) == 1


async def test_history_constructor_and_view_are_lazy(tmp_path):
    path = tmp_path / 'not-created.db'
    view = SqliteChatHistoryService(str(path)).for_app('A')
    assert not path.exists()
    await view.validate_app_scope()
    assert path.exists()


async def test_wrong_existing_app_schema_fails_before_touching_history_rows(tmp_path):
    from soulbot.history.app_scope import HistoryAppSchemaError

    path = tmp_path / 'wrong.db'
    _old_database(path, ', app_name INTEGER')
    with closing(sqlite3.connect(path)) as db, db:
        before = db.execute('SELECT * FROM chat_history').fetchall()
    with pytest.raises(HistoryAppSchemaError):
        await SqliteChatHistoryService(str(path)).for_app('A').validate_app_scope()
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute('SELECT * FROM chat_history').fetchall() == before


async def test_custom_legacy_runner_is_compatible_but_app_tool_refuses():
    from soulbot.history import HistoryAppScopeUnsupportedError
    from soulbot.tools.history_tool import create_history_tool

    class Legacy:
        def __init__(self):
            self.roles = []
            self.queries = 0
        async def add_message(self, user, agent, sid, role, content, l2_json=''):
            self.roles.append(role)
        async def get_agent_history(self, *args, **kwargs):
            self.queries += 1
            return []

    class Receiver(BaseAgent):
        async def _run_async_impl(self, ctx):
            yield Event(author=self.name, invocation_id=ctx.invocation_id,
                content=Content(role='model', parts=[Part(text='ordinary legacy completion')]))

    history, service = Legacy(), InMemorySessionService()
    runner = Runner(agent=Receiver(name='Agent', engine_backend=None), app_name='A',
        session_service=service, history_service=history)
    assert runner._history_app_scoped is False
    async for _ in runner.run(user_id='u', session_id='s', message='input'):
        pass
    assert history.roles == ['user', 'assistant']
    tool = create_history_tool(history, default_agent='Agent')
    with pytest.raises(HistoryAppScopeUnsupportedError):
        await tool(tool_context=SimpleNamespace(session=await service.get_session('A', 'u', 's')))
    assert history.queries == 0


@pytest.mark.parametrize('history_kind', ['legacy', 'none'])
async def test_delete_capability_is_validated_before_mutation_and_none_is_supported(tmp_path, monkeypatch, history_kind):
    from soulbot.models.acp_llm import ACPLlm
    calls = []

    class Legacy:
        async def delete_session_history(self, *args, **kwargs):
            calls.append('history')
            return 1
    async def never_retire(**kwargs):
        calls.append('provider')

    monkeypatch.setattr(ACPLlm, 'retire_session_bindings', never_retire)
    service = InMemorySessionService()
    original = await service.create_session('A', 'u', agent_name='Agent', session_id='s')
    agent = NeverAgent(name='Agent', engine_backend=None)
    runner = Runner(agent=agent, app_name='A', session_service=service)
    store = SQLiteRunStore(tmp_path / 'run.db')
    manager = SessionRunManager(store, enable_heartbeat=False)
    runtime = ServerRuntime(agents_dir=None, loader=None, session_service=service, cli_name='A',
        loaded_agents={'Agent': agent}, runners={'Agent': runner}, bus=None, cmd_executor=None,
        history_service=Legacy() if history_kind == 'legacy' else None,
        run_manager=manager, runner_factory=Runner, startup_scan_done=True)
    app = FastAPI()
    app.include_router(create_session_router(runtime=runtime, max_message_parts=20,
        max_message_bytes=10000, max_stream_queue=100, logger=logging.getLogger('test69')))
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://fixture') as client:
            response = await client.delete('/apps/Agent/users/u/sessions/s')
        if history_kind == 'legacy':
            assert response.status_code == 503
            assert response.json()['detail']['code'] == 'HISTORY_APP_SCOPE_UNSUPPORTED'
            assert (await service.get_session('A', 'u', 's')).lifecycle_id == original.lifecycle_id
            assert calls == []
        else:
            assert response.status_code == 200
            assert await service.get_session('A', 'u', 's') is None
            assert calls == ['provider']
    finally:
        await manager.shutdown()
        await store.close()


async def test_two_loops_really_compete_on_old_app_column_alter(tmp_path):
    from soulbot.history.sqlite_history_service import _MIGRATE_APP

    path = tmp_path / 'competing.db'
    _old_database(path)
    # A previously used official History backend has already selected WAL.
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute('PRAGMA journal_mode=WAL').fetchone()[0] == 'wal'
    barrier, log, guard = threading.Barrier(2), [], threading.Lock()

    class CompetingHistory(SqliteChatHistoryService):
        @asynccontextmanager
        async def _connection(self):
            async with super()._connection() as db:
                execute = db.execute
                async def observed(sql, *args, **kwargs):
                    if sql == _MIGRATE_APP:
                        with guard:
                            log.append('ALTER_ATTEMPT')
                        # Both actual initializer snapshots have seen the old
                        # table before either real ALTER is allowed to execute.
                        await asyncio.to_thread(barrier.wait, 10)
                    try:
                        return await execute(sql, *args, **kwargs)
                    except sqlite3.OperationalError as exc:
                        if sql == _MIGRATE_APP and 'duplicate column name' in str(exc).casefold():
                            with guard:
                                log.append('REAL_DUPLICATE_COLUMN')
                        raise
                db.execute = observed
                yield db

    async def migrate(app):
        view = CompetingHistory(str(path)).for_app(app)
        await view.validate_app_scope()
        return await view.count('u')

    def run_loop(app):
        return asyncio.run(migrate(app))

    assert await asyncio.gather(asyncio.to_thread(run_loop, 'A'), asyncio.to_thread(run_loop, 'B')) == [0, 0]
    assert log.count('ALTER_ATTEMPT') == 2 and log.count('REAL_DUPLICATE_COLUMN') == 1
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute('SELECT content,app_name FROM chat_history').fetchall() == [('synthetic old body', None)]


async def test_unprimed_old_history_two_loops_first_use_is_safe(tmp_path):
    path = tmp_path / 'unprimed.db'
    _old_database(path)
    gate = threading.Barrier(2)

    def run_loop(app):
        async def migrate():
            await asyncio.to_thread(gate.wait, 10)
            view = SqliteChatHistoryService(str(path)).for_app(app)
            await view.validate_app_scope()
            return await view.count('u')
        return asyncio.run(migrate())

    assert await asyncio.gather(asyncio.to_thread(run_loop, 'A'), asyncio.to_thread(run_loop, 'B')) == [0, 0]
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute('SELECT content,app_name FROM chat_history').fetchall() == [('synthetic old body', None)]


async def test_non_duplicate_schema_sql_error_is_not_swallowed_and_can_retry(tmp_path, monkeypatch):
    from soulbot.history import sqlite_history_service as module

    path = tmp_path / 'storage-failure.db'
    _old_database(path)
    with monkeypatch.context() as patch:
        patch.setattr(module, '_MIGRATE_APP', 'THIS IS NOT SQL')
        with pytest.raises(sqlite3.OperationalError):
            await SqliteChatHistoryService(str(path)).for_app('A').validate_app_scope()
    with closing(sqlite3.connect(path)) as db, db:
        assert 'app_name' not in [row[1] for row in db.execute('PRAGMA table_info(chat_history)')]
        assert db.execute('SELECT content FROM chat_history').fetchall() == [('synthetic old body',)]
    await SqliteChatHistoryService(str(path)).for_app('A').validate_app_scope()


async def test_explicit_custom_view_capability_can_delegate_without_global_state():
    from soulbot.history import history_for_app

    backend = InMemoryChatHistoryService()
    class Custom:
        def for_app(self, app_name):
            return backend.for_app(app_name)
    a, b = history_for_app(Custom(), 'A'), history_for_app(Custom(), 'B')
    await a.add_message('u', 'Agent', 's', 'user', 'A only')
    assert await a.count('u') == 1 and await b.count('u') == 0


async def test_async_view_factory_is_rejected_without_starting_it():
    from soulbot.history import HistoryAppScopeUnsupportedError, history_for_app
    calls = []
    class Custom:
        async def for_app(self, app_name):
            calls.append(app_name)
    with pytest.raises(HistoryAppScopeUnsupportedError):
        history_for_app(Custom(), 'A')
    assert calls == []


async def test_sync_factory_returning_new_coroutine_is_rejected_and_closed():
    from soulbot.history import HistoryAppScopeUnsupportedError, history_for_app
    created = []
    async def invalid_view():
        raise AssertionError('An asynchronous view factory must not execute')
    class Custom:
        def for_app(self, app_name):
            operation = invalid_view()
            created.append(operation)
            return operation
    with pytest.raises(HistoryAppScopeUnsupportedError):
        history_for_app(Custom(), 'A')
    assert len(created) == 1 and created[0].cr_frame is None
