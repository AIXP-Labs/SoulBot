"""Name mismatches fail during Host admission, without changing Agent identity."""
import asyncio
import os
import py_compile

from httpx2 import ASGITransport, AsyncClient
import pytest

from soulbot.agents import BaseAgent
from soulbot.events import Content, Event, Part
from soulbot.runs import SessionKey, SessionRunManager, SQLiteRunStore
from soulbot.server import api_server
from soulbot.server.routes import agents as routes
from soulbot.sessions import InMemorySessionService


class StubAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        yield Event(author=self.name, content=Content(role='model', parts=[Part(text='constant69')]))


def write_entry(root, name='Route69', internal='Route69', layout='directory'):
    if layout == 'single':
        path = root / (name + '.py')
    else:
        directory = root / name
        directory.mkdir(exist_ok=True)
        path = directory / ('__init__.py' if layout == 'package' else 'agent.py')
    path.write_text(
        'from soulbot.agents import BaseAgent\n'
        'from soulbot.events import Content, Event, Part\n'
        'class EchoAgent(BaseAgent):\n'
        '    async def _run_async_impl(self, ctx):\n'
        '        yield Event(author=self.name,content=Content(role="model",parts=[Part(text="constant69")]))\n'
        f'root_agent=EchoAgent(name={internal!r})\n', encoding='utf-8')
    return path


@pytest.mark.asyncio
@pytest.mark.parametrize('layout', ['directory', 'package', 'single'])
async def test_discovered_mismatch_is_reported_before_run_admission(tmp_path, layout):
    write_entry(tmp_path, internal='Private_Secret_69', layout=layout)
    app = api_server.create_app(agents_dir=tmp_path, session_service=InMemorySessionService(), dev_ui=False)
    manager = app.state.soulbot_run_manager
    try:
        await manager.start()
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://isolated') as client:
            assert (await client.get('/list-apps')).json() == []
            errors = (await client.get('/agents/load-errors')).json()['agents']
            assert errors[0]['name'] == 'Route69'
            assert errors[0]['code'] == 'AGENT_NAME_MISMATCH'
            assert errors[0]['hint']
            assert 'Private_Secret_69' not in str(errors) and str(tmp_path) not in str(errors)
            rejected = await client.post('/runs', json={'app_name': 'Route69', 'user_id': 'u',
                'session_id': 'same', 'new_message': {'parts': [{'text': 'Must not execute'}]}})
            assert rejected.status_code == 404
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize('layout', ['directory', 'package', 'single'])
async def test_matching_entry_still_executes(tmp_path, layout):
    write_entry(tmp_path, layout=layout)
    app = api_server.create_app(agents_dir=tmp_path, session_service=InMemorySessionService(), dev_ui=False)
    manager = app.state.soulbot_run_manager
    try:
        await manager.start()
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://isolated') as client:
            accepted = await client.post('/runs', json={'app_name': 'Route69', 'user_id': 'u',
                'session_id': 'same', 'new_message': {'parts': [{'text': 'Synthetic only'}]}})
            assert accepted.status_code == 202
            key = SessionKey('Route69', 'u', 'same')
            deadline = asyncio.get_running_loop().time() + 3
            while (await manager.get_run(accepted.json()['run_id'], key=key)).status.value != 'COMPLETED':
                assert asyncio.get_running_loop().time() < deadline
                await asyncio.sleep(.01)
            assert (await client.get('/agents/load-errors')).json() == {'agents': []}
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_preloaded_mismatch_is_reported_without_falling_back_to_disk(tmp_path):
    write_entry(tmp_path)
    provided = {'Route69': StubAgent(name='Wrong69')}
    app = api_server.create_app(agents_dir=tmp_path, agents=provided,
        session_service=InMemorySessionService(), dev_ui=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://isolated') as client:
            assert (await client.get('/list-apps')).json() == []
            assert (await client.get('/agents/load-errors')).json()['agents'][0]['code'] == 'AGENT_NAME_MISMATCH'
            assert provided == {}
    finally:
        await app.state.soulbot_run_manager.shutdown()


@pytest.mark.asyncio
async def test_preloaded_mismatch_without_loader_fails_explicitly(tmp_path):
    manager = SessionRunManager(SQLiteRunStore(tmp_path / 'runs.db'), enable_heartbeat=False)
    try:
        with pytest.raises(ValueError, match='AGENT_NAME_MISMATCH'):
            api_server.create_app(agents={'Route69': StubAgent(name='Wrong69')},
                session_service=InMemorySessionService(), run_manager=manager, dev_ui=False)
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_mismatched_reload_preserves_served_identity_and_runner(tmp_path):
    entry = write_entry(tmp_path)
    app = api_server.create_app(agents_dir=tmp_path, session_service=InMemorySessionService(), dev_ui=False)
    try:
        old_agent, old_runner = app.state.soulbot_agents['Route69'], app.state.soulbot_runners['Route69']
        before = entry.stat()
        # Keep the timestamp cache valid while replacing the equal-length Agent name.
        py_compile.compile(str(entry), doraise=True, invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
        write_entry(tmp_path, internal='Wrong69')
        os.utime(entry, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = entry.stat()
        assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://isolated') as client:
            response = await client.post('/agents/Route69/reload')
            assert response.status_code == 500
            assert app.state.soulbot_agents['Route69'] is old_agent
            assert app.state.soulbot_runners['Route69'] is old_runner
            assert old_agent.name == 'Route69' and entry.exists()
    finally:
        await app.state.soulbot_run_manager.shutdown()


@pytest.mark.asyncio
async def test_mismatched_scaffold_is_cleaned_without_touching_other_entries(tmp_path, monkeypatch):
    write_entry(tmp_path, name='Existing69', internal='Existing69')
    app = api_server.create_app(agents_dir=tmp_path, session_service=InMemorySessionService(), dev_ui=False)
    original = routes.scaffold_agent

    def mismatched(name, template, root):
        target = original(name, template, root)
        write_entry(root, name=name, internal='Wrong69')
        return target

    monkeypatch.setattr(routes, 'scaffold_agent', mismatched)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://isolated') as client:
            response = await client.post('/agents/create', json={'name': 'Created69', 'template': 'basic'})
            assert response.status_code == 500 and 'AGENT_NAME_MISMATCH' in response.text
            assert not (tmp_path / 'Created69').exists()
            assert (tmp_path / 'Existing69/agent.py').is_file()
            assert list(app.state.soulbot_agents) == ['Existing69']
    finally:
        await app.state.soulbot_run_manager.shutdown()


def test_validator_does_not_rename_agent_or_sdk_identity():
    from soulbot.server.agent_loader import AgentNameMismatchError, validate_agent_registration
    agent = StubAgent(name='Internal69')
    with pytest.raises(AgentNameMismatchError) as caught:
        validate_agent_registration('Route69', agent)
    assert agent.name == 'Internal69' and caught.value.code == 'AGENT_NAME_MISMATCH'
    validate_agent_registration('Internal69', agent)
