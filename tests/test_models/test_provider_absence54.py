"""Provider-control absence is frozen without dropping inherited launch/auth state."""
from __future__ import annotations

import asyncio
import copy
import os
import sys
import threading
from types import ModuleType, SimpleNamespace

import pytest
from soulacp.adapters.base_client import ACPClientBase
from soulacp.adapters.codex_client import CodexACPClient
from soulacp.environment import build_subprocess_environment, update_subprocess_environment

from soulbot.agents import RunConfig
from soulbot.events import Content, Part
from soulbot.models import acp_llm as acp
from soulbot.server.agent_loader import AgentLoader
from soulbot.sessions import InMemorySessionService

MODEL = 'codex-acp/gpt-6.1-sol'
FULL = {'CODEX_SANDBOX_MODE': 'danger-full-access', 'CODEX_APPROVAL_POLICY': 'never', 'CODEX_NETWORK_ACCESS': 'true'}
SECRET = 'SYNTHETIC_PRIVATE_SENTINEL_54'
CONTROLS = (
    'NODE_OPTIONS', 'CLAUDE_CODE_EFFORT_LEVEL', 'CLAUDE_CODE_DISABLE_ADAPTIVE_THINKING',
    'MAX_THINKING_TOKENS', 'CLAUDE_MODEL_CONFIG', 'CODEX_REASONING_EFFORT', 'CODEX_SANDBOX_MODE',
    'CODEX_APPROVAL_POLICY', 'CODEX_NETWORK_ACCESS', 'OPENCODE_CONFIG_CONTENT', 'OPENCODE_USE_ACP',
)


@pytest.fixture
def neutral(monkeypatch, tmp_path):
    assert tuple(acp._AGENT_PROVIDER_ENV_KEYS) == CONTROLS
    for key in (*CONTROLS, *acp._CREDENTIAL_IDENTITY_ENV_KEYS):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('ACP_CWD', str(tmp_path))
    monkeypatch.setenv('ACP_POOL_KEEPALIVE_INTERVAL', '0')
    monkeypatch.setenv('ACP_MAX_RETRIES', '1')
    monkeypatch.setenv('ACP_ENABLE_FALLBACK', 'false')
    monkeypatch.setenv('ACP_INHERIT_PARENT_ENV', 'true')
    monkeypatch.setenv('PATH', str(tmp_path / 'synthetic-search-path'))
    monkeypatch.setenv('OPENAI_API_KEY', SECRET)
    monkeypatch.setenv('AUDIT54_OTHER_PARENT', 'synthetic-parent-value')
    for name in ('_pools', '_pool_loops', '_pool_descriptors', '_retiring_pools'):
        monkeypatch.setattr(acp.ACPLlm, name, {})
    monkeypatch.setattr(acp.ACPLlm, '_provider_session_store', None)
    yield


class SyntheticClient:
    """Actual SDK getter, synthetic transport and advertised option responses."""
    _child_env_value = ACPClientBase._child_env_value
    _configured_model_id = ACPClientBase._configured_model_id

    def __init__(self, config):
        self.config = config
        self.session_id = None
        self.is_connected = False
        self.is_pool_reusable = True
        self.submissions = []
        self.queries = []
        self.session_config_options = []

    async def _initialize(self):
        self.session_id = 'synthetic-native-session'
        self.session_config_options = [
            {'id': 'model', 'type': 'select', 'currentValue': 'gpt-6.1-sol',
             'options': [{'value': 'gpt-6.1-sol', 'name': 'synthetic'}]},
            {'id': 'mode', 'type': 'select', 'currentValue': 'agent',
             'options': [{'value': value, 'name': value} for value in ('agent', 'agent-full-access')]},
            {'id': 'reasoning_effort', 'type': 'select', 'currentValue': 'medium',
             'options': [{'value': value, 'name': value} for value in ('medium', 'high', 'xhigh')]},
        ]

    async def connect(self):
        await self._initialize()
        self.is_connected = True

    async def disconnect(self):
        self.is_connected = False

    async def ping(self):
        return self.is_connected

    async def ensure_session(self):
        assert self.session_id

    async def resume(self, session_id):
        await self._initialize()
        self.session_id = session_id
        return True

    async def set_config_option(self, key, value):
        self.submissions.append((key, value))
        next(row for row in self.session_config_options if row['id'] == key)['currentValue'] = value
        return copy.deepcopy(self.session_config_options)

    async def query(self, _prompt):
        self.queries.append(self.codex_permission_status)
        return 'Synthetic response, no model or RPC'


class CapturedPool:
    def __init__(self, config, factory):
        self._config, self.factory = config, factory

    def start_keepalive(self):
        pass

    def get_stats(self):
        return {'active': 0, 'created_total': 0, 'policy': {}}


def snapshot():
    return acp.ACPSettingsSnapshot.capture(provider='codex', model=MODEL, extra_env=acp.ACPLlm._build_extra_env())


def client_for(monkeypatch, value, *, provider='codex', custom=False):
    monkeypatch.setattr(acp, 'ACPConnectionPool', CapturedPool)
    monkeypatch.setattr(acp, 'resolve_client_class', lambda _provider: SyntheticClient)
    pool = acp.ACPLlm._get_pool_for(provider, MODEL, settings_snapshot=value,
        **({'client_factory': SyntheticClient} if custom else {}))
    return pool.factory(pool._config), pool


def spawn_environment(client):
    # This is the installed SDK's actual environment construction/merge contract.
    env = build_subprocess_environment(client.config.inherit_parent_env)
    update_subprocess_environment(env, client.config.extra_env)
    return env


@pytest.mark.parametrize('name', CONTROLS)
@pytest.mark.parametrize('state', ['absent', 'empty', 'value'])
def test_each_declared_control_keeps_value_and_presence(neutral, monkeypatch, name, state):
    if state != 'absent':
        monkeypatch.setenv(name, '' if state == 'empty' else 'synthetic-captured-value')
    captured = snapshot()
    monkeypatch.setenv(name, 'synthetic-other-Agent-value')
    client, pool = client_for(monkeypatch, captured)
    expected = {'absent': 'SDK-default', 'empty': '', 'value': 'synthetic-captured-value'}[state]
    assert client._child_env_value(name, 'SDK-default') == expected
    env = spawn_environment(client)
    assert (name in env) is (state != 'absent')
    if state != 'absent':
        assert env[name] == ('' if state == 'empty' else 'synthetic-captured-value')
    assert pool._config.inherit_parent_env is captured.inherit_parent_env is True
    assert env['PATH'] == os.environ['PATH']
    assert env['OPENAI_API_KEY'] == SECRET
    assert env['AUDIT54_OTHER_PARENT'] == 'synthetic-parent-value'
    assert SECRET not in repr(captured) + repr(client.config) + repr(client.config.extra_env)
    assert SECRET not in repr(acp.ACPLlm.get_pool_diagnostics())


def test_empty_and_absent_have_different_snapshot_identities(neutral, monkeypatch):
    absent = snapshot()
    monkeypatch.setenv('CODEX_REASONING_EFFORT', '')
    empty = snapshot()
    assert absent.config_ref != empty.config_ref
    assert 'extra_env_items' not in empty.model_dump()


@pytest.mark.parametrize('value', ['', 'high'])
def test_direct_capture_also_freezes_documented_controls(neutral, monkeypatch, value):
    monkeypatch.setenv('CODEX_REASONING_EFFORT', value)
    captured = acp.ACPSettingsSnapshot.capture(provider='codex', model=MODEL)
    monkeypatch.setenv('CODEX_REASONING_EFFORT', 'xhigh')
    client, _ = client_for(monkeypatch, captured)
    assert client._child_env_value('CODEX_REASONING_EFFORT', 'medium') == value


@pytest.mark.parametrize('state', ['absent', 'empty', 'high'])
def test_original_codex_command_preserves_default_vs_empty(neutral, monkeypatch, state):
    if state != 'absent':
        monkeypatch.setenv('CODEX_REASONING_EFFORT', '' if state == 'empty' else state)
    captured = snapshot()
    monkeypatch.setenv('CODEX_REASONING_EFFORT', 'xhigh')
    client, _ = client_for(monkeypatch, captured)
    monkeypatch.setattr('soulacp.adapters.codex_client.find_codex_binary', lambda: 'SYNTHETIC_NOT_EXECUTED')
    command = CodexACPClient._get_acp_command(client)
    efforts = [part for part in command if part.startswith('model_reasoning_effort=')]
    expected = {'absent': ['model_reasoning_effort="medium"'], 'empty': [], 'high': ['model_reasoning_effort="high"']}[state]
    assert efforts == expected


def test_explicit_factory_type_remains_a_supported_override(neutral, monkeypatch):
    captured = snapshot()
    monkeypatch.setenv('CODEX_SANDBOX_MODE', 'danger-full-access')
    client, _ = client_for(monkeypatch, captured, custom=True)
    assert type(client) is SyntheticClient
    assert client._child_env_value('CODEX_SANDBOX_MODE', 'unset') == 'unset'


@pytest.mark.parametrize('initial', ['absent', 'empty', 'full', 'restricted'])
async def test_real_loader_pool_overlap_does_not_borrow_permissions(neutral, monkeypatch, tmp_path, initial):
    agents = tmp_path / 'agents'
    agents.mkdir()
    control = ModuleType('provider_absence54_control')
    control.entered, control.release = threading.Event(), threading.Event()
    monkeypatch.setitem(sys.modules, 'provider_absence54_control', control)
    entry = "from soulbot.agents import LlmAgent\nroot_agent=LlmAgent(name='Shared',model='codex-acp/gpt-6.1-sol',engine_backend=None,instruction='Synthetic policy.',include_contents='none')\n"
    for name in ('AgentA', 'AgentB'):
        folder = agents / name / 'Shared'
        folder.mkdir(parents=True)
        code = entry if name == 'AgentA' else (
            'from provider_absence54_control import entered,release\nentered.set()\n'
            "if not release.wait(10): raise RuntimeError('Synthetic deadline')\n" + entry)
        (folder / 'agent.py').write_text(code, encoding='utf-8')
    own = {} if initial == 'absent' else ({key: '' for key in FULL} if initial == 'empty'
        else FULL if initial == 'full' else {'CODEX_SANDBOX_MODE': 'read-only'})
    other = {'CODEX_SANDBOX_MODE': 'read-only'} if initial == 'full' else FULL
    for name, values in (('AgentA', own), ('AgentB', other)):
        (agents / name / 'Shared/.env').write_text(''.join(f'{key}={value}\n' for key, value in values.items()), encoding='utf-8')
    clients = []

    class Observed(SyntheticClient):
        def __init__(self, config):
            super().__init__(config)
            clients.append(self)

    monkeypatch.setattr(acp, 'resolve_client_class', lambda provider: Observed)
    loader = AgentLoader(agents / 'AgentA')
    other_loader = AgentLoader(agents / 'AgentB')
    agent = loader.load_agent('Shared')
    service = InMemorySessionService()
    session = await service.create_session('AppA', 'user', session_id='same', agent_name='Shared')
    request = await agent._build_request(SimpleNamespace(session=session, run_config=RunConfig()))
    request.contents = [Content(role='user', parts=[Part(text='Synthetic input')])]
    adapter = acp.ACPLlm(model=MODEL)
    thread_errors = []

    def load_other():
        try:
            other_loader.load_agent('Shared')
        except BaseException as exc:
            thread_errors.append(type(exc).__name__)

    thread = threading.Thread(target=load_other, name='owned-absence54-loader')
    thread.start()
    try:
        assert await asyncio.to_thread(control.entered.wait, 5)
        responses = [row async for row in adapter.generate_content_async(request)]
        assert request.metadata['app_name'] == 'AppA'
        if initial == 'restricted':
            assert responses[-1].error_code == 'CODEX_PERMISSION_SETTINGS_UNSUPPORTED'
            assert not any(client.queries for client in clients)
        else:
            assert not any(row.error_code for row in responses)
            assert len(clients[0].queries) == 1
            expected_state = 'confirmed' if initial == 'full' else 'provider_default'
            assert clients[0].queries[0]['state'] == expected_state
            if initial != 'full':
                assert not clients[0].submissions
    finally:
        control.release.set()
        await asyncio.to_thread(thread.join, 5)
        await acp.ACPLlm.close_current_loop_pools()
        assert not thread.is_alive() and not thread_errors
        assert not acp.ACPLlm._pools and not acp.ACPLlm._retiring_pools
        assert all(not client.is_connected for client in clients)


@pytest.mark.parametrize('state', ['absent', 'empty', 'high'])
async def test_resume_uses_the_same_frozen_effort(neutral, monkeypatch, state):
    if state != 'absent':
        monkeypatch.setenv('CODEX_REASONING_EFFORT', '' if state == 'empty' else state)
    captured = snapshot()
    client, _ = client_for(monkeypatch, captured)
    await client._initialize()
    before = list(client.submissions)
    monkeypatch.setenv('CODEX_REASONING_EFFORT', 'xhigh')
    assert await client.resume('synthetic-restored')
    if state == 'high':
        assert client.submissions == before + [('reasoning_effort', 'high')]
    else:
        assert client.submissions == before == []


class InterceptedBeforeSpawn(RuntimeError):
    """This sentinel is raised before any OS process or RPC can exist."""


@pytest.mark.parametrize('provider', ['codex', 'opencode', 'cursor-cli'])
@pytest.mark.parametrize('state', ['absent', 'empty', 'value'])
async def test_actual_sdk_spawn_construction_uses_frozen_controls(neutral, monkeypatch, provider, state):
    controlled = 'OPENCODE_CONFIG_CONTENT' if provider == 'opencode' else 'NODE_OPTIONS'
    captured_value = '{"captured_synthetic":true}' if provider == 'opencode' else '--max-old-space-size=512'
    if state != 'absent':
        monkeypatch.setenv(controlled, '' if state == 'empty' else captured_value)
    model = {'codex': MODEL, 'opencode': 'opencode-acp/synthetic/model', 'cursor-cli': 'cursor-cli/test'}[provider]
    value = acp.ACPSettingsSnapshot.capture(provider=provider, model=model, extra_env=acp.ACPLlm._build_extra_env())
    monkeypatch.setenv(controlled, '{"borrowed_synthetic":true}' if provider == 'opencode' else '--borrowed-synthetic-option')
    monkeypatch.setattr(acp, 'ACPConnectionPool', CapturedPool)
    pool = acp.ACPLlm._get_pool_for(provider, model, settings_snapshot=value)
    client = pool.factory(pool._config)
    assert pool._config.inherit_parent_env is True
    assert client.config.inherit_parent_env is False
    original_path = os.environ['PATH']
    monkeypatch.setenv('PATH', original_path + '-changed-after-client-construction')
    native = []

    async def no_host_services():
        pass

    async def intercept(*args, **kwargs):
        environment = kwargs['env'] if 'env' in kwargs else args[1]
        native.append(acp._PrivateSubprocessEnvironment(environment))
        raise InterceptedBeforeSpawn

    if provider == 'cursor-cli':
        monkeypatch.setattr(asyncio, 'create_subprocess_exec', intercept)
        with pytest.raises(InterceptedBeforeSpawn):
            await client._spawn(['SYNTHETIC_NOT_EXECUTED'])
    else:
        monkeypatch.setattr(client, '_prepare_host_services', no_host_services)
        if provider == 'codex':
            monkeypatch.setattr('soulacp.adapters.codex_client.find_codex_binary', lambda: 'SYNTHETIC_NOT_EXECUTED')
            monkeypatch.setattr(client, '_spawn_async_subprocess', intercept)
            with pytest.raises(InterceptedBeforeSpawn):
                await ACPClientBase._connect(client)
            assert client.process is None
        else:
            monkeypatch.setattr('soulacp.adapters.opencode_client.find_opencode_binary', lambda: 'SYNTHETIC_NOT_EXECUTED')
            monkeypatch.setattr(client, '_spawn_popen', intercept)
            with pytest.raises(InterceptedBeforeSpawn):
                await client._start_and_initialize()
            assert client._popen is None
    assert len(native) == 1
    env = native[0]
    assert env['PATH'] == original_path
    assert env['OPENAI_API_KEY'] == SECRET and env['AUDIT54_OTHER_PARENT'] == 'synthetic-parent-value'
    assert SECRET not in repr(env) + repr(client.config)
    if provider == 'opencode':
        import json
        parsed = json.loads(env[controlled])
        assert parsed['model'] == 'synthetic/model'  # Preserve the real adapter's model enrichment.
        assert 'borrowed_synthetic' not in parsed
        assert parsed.get('captured_synthetic') is (True if state == 'value' else None)
    else:
        assert (controlled in env) is (state != 'absent')
        if state != 'absent':
            assert env[controlled] == (captured_value if state == 'value' else '')


def test_internal_claude_bridge_factory_uses_the_same_materialization(neutral, monkeypatch):
    value = acp.ACPSettingsSnapshot.capture(provider='claude', model='claude-acp/opus',
                                           extra_env=acp.ACPLlm._build_extra_env())
    monkeypatch.setenv('CLAUDE_CODE_EFFORT_LEVEL', 'synthetic-other-Agent-effort')
    monkeypatch.setattr(acp, 'ACPConnectionPool', CapturedPool)
    monkeypatch.setattr(acp, 'resolve_client_class', lambda provider: SyntheticClient)
    registrations = []

    class Bridge:
        def register_client(self, specs, client):
            registrations.append((specs, client))
            return 'synthetic-token'

        def server_definition(self, token):
            assert token == 'synthetic-token'
            return {'name': 'synthetic', 'type': 'http', 'url': 'http://127.0.0.1:1/mcp'}

        def unregister_client(self, token):
            raise AssertionError('Unexpected failed synthetic construction')

    pool = acp.ACPLlm._get_claude_pool(provider='claude', model='claude-acp/opus',
        agent_name='NoRegisteredEngine54', specs=(), system_prompt='Synthetic policy', bridge=Bridge(), settings_snapshot=value)
    client = pool.factory(pool._config)
    assert registrations == [((), client)] and client._soulbot_mcp_token == 'synthetic-token'
    assert client._child_env_value('CLAUDE_CODE_EFFORT_LEVEL', 'unset') == 'unset'
    assert 'CLAUDE_CODE_EFFORT_LEVEL' not in spawn_environment(client)
    assert spawn_environment(client)['OPENAI_API_KEY'] == SECRET
    assert len(client.config.mcp_servers) == 1 and pool._config.mcp_servers == []


def test_minimal_inheritance_and_explicit_credentials_remain_supported(neutral, monkeypatch):
    monkeypatch.setenv('ACP_INHERIT_PARENT_ENV', 'false')
    value = snapshot()
    monkeypatch.setenv('CODEX_SANDBOX_MODE', 'danger-full-access')
    client, pool = client_for(monkeypatch, value)
    assert pool._config.inherit_parent_env is value.inherit_parent_env is False
    env = spawn_environment(client)
    assert env['PATH'] == os.environ['PATH'] and env['OPENAI_API_KEY'] == SECRET
    assert 'AUDIT54_OTHER_PARENT' not in env and 'CODEX_SANDBOX_MODE' not in env
