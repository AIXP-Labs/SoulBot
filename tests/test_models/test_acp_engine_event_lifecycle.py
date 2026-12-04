import asyncio
import ast
from pathlib import Path

import pytest

from soulbot import engine_hooks
from soulbot.models import acp_llm


class Client:
    def __init__(self, error=None):
        self.callbacks = {}
        self.error = error
        self.raw = '  raw\nACP <script> text\n'

    def set_update_callback(self, value):
        self.callbacks['update'] = value

    def set_native_task_callback(self, value):
        self.callbacks['native'] = value

    def set_codex_native_source_callback(self, value):
        self.callbacks['codex'] = value

    async def query(self, prompt):
        for key, callback in self.callbacks.items():
            if callback:
                callback({'source': key})
        if self.error:
            raise self.error
        return self.raw


@pytest.fixture
def bridges(monkeypatch):
    created = []

    class Bridge:
        def __init__(self, agent, session, provider):
            self.identity = (agent, session, provider)
            self.seen = []
            created.append(self)

        def note(self, event):
            self.seen.append(('update', event))

        def note_native_task(self, event):
            self.seen.append(('native', event))

        def note_codex_source(self, event):
            self.seen.append(('codex', event))

    monkeypatch.setattr(engine_hooks, 'AgentToolReturnBridge', Bridge)
    return created


@pytest.mark.asyncio
async def test_nonstream_installs_existing_engine_callbacks_without_rewriting_text(bridges):
    client = Client()
    binding = {'binding_id': 'current-test-binding'}
    text = await acp_llm._query_with_engine_events(client, 'prompt',
        engine_agent_name='Generic', engine_session_id='session', provider_session_id='parent',
        engine_policy_ref='policy', engine_run_binding=binding)
    assert text == client.raw
    assert len(bridges) == 1
    assert bridges[0].identity == ('Generic', 'session', 'parent')
    assert bridges[0].policy_ref == 'policy'
    assert bridges[0].codex_binding is binding
    assert {key for key, value in bridges[0].seen} == {'update', 'native', 'codex'}
    assert all(value is None for value in client.callbacks.values())


@pytest.mark.asyncio
@pytest.mark.parametrize('error', [RuntimeError('failed'), asyncio.CancelledError()])
async def test_error_and_cancellation_detach_callbacks(bridges, error):
    client = Client(error)
    with pytest.raises(type(error)):
        await acp_llm._query_with_engine_events(client, 'prompt',
            engine_agent_name='Generic', engine_session_id='session', provider_session_id='parent')
    assert all(value is None for value in client.callbacks.values())


@pytest.mark.asyncio
@pytest.mark.parametrize('missing', ['engine_agent_name', 'engine_session_id', 'provider_session_id'])
async def test_missing_scope_cannot_install_an_authorizing_callback(bridges, missing):
    client = Client()
    scope = dict(engine_agent_name='Generic', engine_session_id='session', provider_session_id='parent')
    scope[missing] = ''
    assert await acp_llm._query_with_engine_events(client, 'prompt', **scope) == client.raw
    assert not bridges
    assert all(value is None for value in client.callbacks.values())


@pytest.mark.asyncio
async def test_second_request_cannot_retain_first_request_binding(bridges):
    client = Client()
    for identity in ['one', 'two']:
        await acp_llm._query_with_engine_events(client, 'prompt',
            engine_agent_name='Generic', engine_session_id=identity, provider_session_id='parent',
            engine_run_binding={'binding_id': identity})
    assert [row.codex_binding['binding_id'] for row in bridges] == ['one', 'two']
    assert all(len(row.seen) == 3 for row in bridges)


def test_all_primary_nonstream_query_branches_use_the_event_lifecycle():
    tree = ast.parse(Path(acp_llm.__file__).read_text(encoding='utf-8'))
    method = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == 'generate_content_async')
    primary_calls = [n for n in ast.walk(method) if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute) and n.func.attr == 'query']
    assert not primary_calls, 'Primary client.query cannot bypass Engine callbacks'
    wired = [n for n in ast.walk(method) if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Name) and n.func.id == '_query_with_engine_events']
    assert len(wired) == 2
    for call in wired:
        assert {key.arg for key in call.keywords} >= {
            'engine_agent_name', 'engine_session_id', 'provider_session_id',
            'engine_policy_ref', 'engine_run_binding'}
