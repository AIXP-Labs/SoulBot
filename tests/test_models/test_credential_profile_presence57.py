"""Credential identities and effective profile selection share one frozen state."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from types import ModuleType, SimpleNamespace

import pytest
from soulacp.adapters.base_client import ACPClientBase
from soulacp.environment import build_subprocess_environment, update_subprocess_environment

from soulbot.agents import RunConfig
from soulbot.events import Content, Part
from soulbot.models import acp_llm as acp
from soulbot.server.agent_loader import AgentLoader
from soulbot.sessions import InMemorySessionService

from .test_provider_absence54 import CapturedPool, SyntheticClient

MODEL = 'codex-acp/gpt-6.1-sol'
SELECTORS = ('CODEX_HOME', 'CLAUDE_CONFIG_DIR', 'GEMINI_CLI_HOME', 'GOOGLE_APPLICATION_CREDENTIALS', 'XDG_CONFIG_HOME')
ROOTS = ('HOME', 'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH', 'APPDATA', 'LOCALAPPDATA',
         'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME')
FULL = {'CODEX_SANDBOX_MODE': 'danger-full-access', 'CODEX_APPROVAL_POLICY': 'never', 'CODEX_NETWORK_ACCESS': 'true'}


@pytest.fixture
def neutral(monkeypatch, tmp_path):
    for key in (*acp._CREDENTIAL_IDENTITY_ENV_KEYS, *acp._AGENT_PROVIDER_ENV_KEYS, *ROOTS):
        monkeypatch.delenv(key, raising=False)
    for key, value in {'ACP_CWD': str(tmp_path), 'ACP_POOL_KEEPALIVE_INTERVAL': '0', 'ACP_MAX_RETRIES': '1',
                       'ACP_ENABLE_FALLBACK': 'false', 'ACP_INHERIT_PARENT_ENV': 'true',
                       'PATH': str(tmp_path / 'synthetic-path'), 'AUDIT57_PARENT': 'synthetic-ambient'}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv('HOME', str(tmp_path / 'default-profile-root'))
    monkeypatch.setenv('USERPROFILE', str(tmp_path / 'default-profile-root'))
    for name in ('_pools', '_pool_loops', '_pool_descriptors', '_retiring_pools'):
        monkeypatch.setattr(acp.ACPLlm, name, {})
    monkeypatch.setattr(acp.ACPLlm, '_provider_session_store', None)


def snapshot(**kwargs):
    return acp.ACPSettingsSnapshot.capture(provider='codex', model=MODEL,
        extra_env=acp.ACPLlm._build_extra_env(), **kwargs)


def client_for(monkeypatch, value):
    monkeypatch.setattr(acp, 'ACPConnectionPool', CapturedPool)
    monkeypatch.setattr(acp, 'resolve_client_class', lambda provider: SyntheticClient)
    pool = acp.ACPLlm._get_pool_for('codex', MODEL, settings_snapshot=value)
    return pool.factory(pool._config), pool


@pytest.mark.parametrize('key', SELECTORS)
@pytest.mark.parametrize('state', ['absent', 'empty', 'value'])
def test_profile_selector_value_and_presence_are_captured(neutral, monkeypatch, tmp_path, key, state):
    original = str(tmp_path / 'empty-own-profile')
    if state == 'absent':
        monkeypatch.delenv(key, raising=False)
    else:
        monkeypatch.setenv(key, '' if state == 'empty' else original)
    captured = snapshot()
    ref = captured.credential_ref
    monkeypatch.setenv(key, str(tmp_path / 'other-profile'))
    client, pool = client_for(monkeypatch, captured)
    expected = 'SDK-default' if state == 'absent' else '' if state == 'empty' else original
    assert client._child_env_value(key, 'SDK-default') == expected
    assert (key in client.config.extra_env) is (state != 'absent')
    assert captured.credential_ref == ref
    assert captured.inherit_parent_env is pool._config.inherit_parent_env is True
    assert client._child_env_value('PATH') == os.environ['PATH']
    assert client._child_env_value('AUDIT57_PARENT') == 'synthetic-ambient'


@pytest.mark.parametrize('key', ROOTS)
@pytest.mark.parametrize('state', ['empty', 'value'])
def test_present_default_roots_are_fixed_and_affect_identity(neutral, monkeypatch, tmp_path, key, state):
    original = '' if state == 'empty' else str(tmp_path / 'own-default-root')
    monkeypatch.setenv(key, original)
    captured = snapshot()
    monkeypatch.setenv(key, str(tmp_path / 'other-default-root'))
    changed = snapshot()
    client, _ = client_for(monkeypatch, captured)
    assert client._child_env_value(key) == original
    assert captured.credential_ref != changed.credential_ref


@pytest.mark.parametrize('key', SELECTORS)
def test_explicit_extra_env_has_sdk_precedence_and_identity(neutral, monkeypatch, tmp_path, key):
    own, other = str(tmp_path / 'own-profile'), str(tmp_path / 'other-profile')
    monkeypatch.setenv(key, other)
    first = acp.ACPSettingsSnapshot.capture(provider='codex', model=MODEL, extra_env={key: own})
    second = acp.ACPSettingsSnapshot.capture(provider='codex', model=MODEL, extra_env={key: ''})
    client, _ = client_for(monkeypatch, first)
    assert client._child_env_value(key) == own
    assert first.credential_ref != second.credential_ref


def test_default_roots_do_not_relabel_default_cli_authentication(neutral, monkeypatch):
    default = snapshot()
    assert default.credential_source == 'provider-cli-profile'
    monkeypatch.setenv('CODEX_HOME', '')
    empty = snapshot()
    assert empty.credential_source == 'provider-cli-profile'
    assert default.credential_ref != empty.credential_ref
    monkeypatch.setenv('CODEX_HOME', 'SYNTHETIC_EXPLICIT_PROFILE')
    explicit = snapshot()
    assert explicit.credential_source == 'environment'
    assert explicit.credential_ref not in (default.credential_ref, empty.credential_ref)


@pytest.mark.skipif(os.name != 'nt', reason='SDK Windows case-insensitive precedence')
def test_windows_aliases_do_not_override_explicit_profile_identity(neutral, monkeypatch):
    monkeypatch.setenv('CODEX_HOME', 'SYNTHETIC_PARENT')
    value = acp.ACPSettingsSnapshot.capture(provider='codex', model=MODEL, extra_env={'codex_home': 'SYNTHETIC_EXPLICIT'})
    client, _ = client_for(monkeypatch, value)
    assert client._child_env_value('CODEX_HOME') == 'SYNTHETIC_EXPLICIT'
    assert len([key for key in client.config.extra_env if key.upper() == 'CODEX_HOME']) == 1


class InterceptedBeforeSpawn(RuntimeError):
    pass


async def capture_final_sdk_environment(client, monkeypatch):
    captured = []

    async def no_services():
        pass

    async def intercept(_self, command, environment, *_args):
        captured.append(acp._PrivateSubprocessEnvironment(environment))
        raise InterceptedBeforeSpawn

    monkeypatch.setattr(client, '_prepare_host_services', no_services)
    if client.config.provider == 'codex':
        from soulacp.adapters.codex_client import CodexACPClient
        monkeypatch.setattr('soulacp.adapters.codex_client.find_codex_binary', lambda: 'SYNTHETIC_NOT_EXECUTED')
        monkeypatch.setattr(CodexACPClient, '_spawn_async_subprocess', intercept)
        with pytest.raises(InterceptedBeforeSpawn):
            await ACPClientBase._connect(client)
    else:
        from soulacp.adapters.opencode_client import OpenCodeACPClient
        monkeypatch.setattr('soulacp.adapters.opencode_client.find_opencode_binary', lambda: 'SYNTHETIC_NOT_EXECUTED')
        monkeypatch.setattr(OpenCodeACPClient, '_spawn_popen', intercept)
        with pytest.raises(InterceptedBeforeSpawn):
            await client._start_and_initialize()
    assert len(captured) == 1
    return captured[0]


@pytest.mark.parametrize('provider', ['codex', 'opencode'])
@pytest.mark.parametrize('key', ['CODEX_HOME', 'XDG_CONFIG_HOME', 'USERPROFILE', 'HOME'])
@pytest.mark.parametrize('state', ['absent', 'empty', 'value'])
async def test_original_sdk_final_environment_keeps_profile_presence(neutral, monkeypatch, tmp_path, provider, key, state):
    original = str(tmp_path / 'own-profile')
    if state == 'absent':
        monkeypatch.delenv(key, raising=False)
    else:
        monkeypatch.setenv(key, '' if state == 'empty' else original)
    model = MODEL if provider == 'codex' else 'opencode-acp/synthetic/model'
    value = acp.ACPSettingsSnapshot.capture(provider=provider, model=model, extra_env=acp.ACPLlm._build_extra_env())
    monkeypatch.setenv(key, str(tmp_path / 'other-profile-before-factory'))
    monkeypatch.setattr(acp, 'ACPConnectionPool', CapturedPool)
    pool = acp.ACPLlm._get_pool_for(provider, model, settings_snapshot=value)
    client = pool.factory(pool._config)
    # The SDK minimal environment is built again after factory construction.
    monkeypatch.setenv(key, str(tmp_path / 'other-profile-before-spawn'))
    captured = await capture_final_sdk_environment(client, monkeypatch)
    assert (key in captured) is (state != 'absent')
    if state != 'absent':
        assert captured[key] == ('' if state == 'empty' else original)


@pytest.mark.parametrize('provider', ['codex', 'opencode'])
@pytest.mark.parametrize('inherit_parent', [True, False], ids=['inherit', 'minimal'])
@pytest.mark.parametrize('source', ['parent', 'explicit'])
async def test_managed_acp_launch_keeps_host_credentials_private(
    neutral, monkeypatch, tmp_path, provider, inherit_parent, source,
):
    host_keys = ('SOULBOT_API_KEY', 'TELEGRAM_BOT_TOKEN')
    model = MODEL if provider == 'codex' else 'opencode-acp/synthetic/model'
    provider_key = 'OPENAI_API_KEY' if provider == 'codex' else 'OPENCODE_API_KEY'
    expected_profile = str(tmp_path / 'own-profile')
    public_env = {
        'AUDIT1017_OVERLAY': 'synthetic-explicit',
        'XDG_CONFIG_HOME': expected_profile,
        provider_key: 'synthetic-provider-key',
    }
    monkeypatch.setenv('ACP_INHERIT_PARENT_ENV', str(inherit_parent).lower())
    monkeypatch.setenv('ACP_AUTO_APPROVE', '')
    monkeypatch.setenv('AUDIT1017_OVERLAY', 'synthetic-parent')
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'other-profile'))
    monkeypatch.setenv(provider_key, 'synthetic-parent-provider-key')
    parent_values = {key: 'synthetic-host-parent' for key in host_keys} if source == 'parent' else {}
    monkeypatch.setenv('AUDIT1017_PARENT_ONLY', 'synthetic-parent-only')
    for key in host_keys:
        monkeypatch.delenv(key, raising=False)
        if os.name != 'nt':
            monkeypatch.delenv(key.lower(), raising=False)
        if key in parent_values:
            monkeypatch.setenv(key, parent_values[key])
    explicit = dict(public_env)
    if source == 'explicit':
        explicit.update({key: 'synthetic-host-explicit' for key in host_keys})
        explicit.update({key.lower(): 'synthetic-lowercase' for key in host_keys})
    explicit_before = dict(explicit)
    value = acp.ACPSettingsSnapshot.capture(provider=provider, model=model, extra_env=explicit)
    serialized_before = value.model_dump()
    monkeypatch.setattr(acp, 'ACPConnectionPool', CapturedPool)
    pool = acp.ACPLlm._get_pool_for(provider, model, settings_snapshot=value)
    pool_before = dict(pool._config.extra_env)

    for _ in range(2):
        client = pool.factory(pool._config)
        with monkeypatch.context() as materialized:
            for key in host_keys:
                materialized.setenv(key, 'synthetic-host-late')
            final_env = await capture_final_sdk_environment(client, materialized)
        launch_env = client.config.extra_env
        exposed = tuple(key for key in host_keys if acp.get_subprocess_environment_value(final_env, key) is not None)
        if exposed:
            pytest.fail(f'Host keys crossed the final SDK launch boundary: {", ".join(exposed)}', pytrace=False)
        for key in host_keys:
            if acp.get_subprocess_environment_value(launch_env, key) is not None:
                pytest.fail(f'{key} crossed the materialized client boundary', pytrace=False)
            if os.environ.get(key) != parent_values.get(key):
                pytest.fail(f'{key} changed in the host environment', pytrace=False)
            if os.name != 'nt' and source == 'explicit':
                assert final_env[key.lower()] == 'synthetic-lowercase'
        for key, expected in public_env.items():
            assert final_env[key] == expected
        assert final_env['PATH'] == os.environ['PATH']
        assert ('AUDIT1017_PARENT_ONLY' in final_env) is inherit_parent
        assert client.config.auto_approve_permissions is False
        rendered = repr(value) + value.model_dump_json() + repr(client.config)
        rendered += repr(final_env) + repr(acp.ACPLlm.get_pool_diagnostics())
        if any(item in rendered for item in ('synthetic-host-', 'synthetic-provider-key', 'synthetic-lowercase')):
            pytest.fail('Synthetic credential appeared in a diagnostic representation', pytrace=False)
    assert explicit == explicit_before
    assert pool._config.extra_env == pool_before
    assert value.model_dump() == serialized_before
    assert acp.ACPLlm._get_pool_for(provider, model, settings_snapshot=value) is pool


@pytest.mark.parametrize('own_profile', ['absent', 'empty', 'value'])
async def test_real_loader_pool_does_not_borrow_B_profile(neutral, monkeypatch, tmp_path, own_profile):
    agents = tmp_path / 'agents'
    agents.mkdir()
    own, other = tmp_path / 'empty-A-profile', tmp_path / 'empty-B-profile'
    own.mkdir()
    other.mkdir()
    control = ModuleType('profile_presence57_control')
    control.entered, control.release = threading.Event(), threading.Event()
    monkeypatch.setitem(sys.modules, 'profile_presence57_control', control)
    entry = "from soulbot.agents import LlmAgent\nroot_agent=LlmAgent(name='Shared',model='codex-acp/gpt-6.1-sol',engine_backend=None,instruction='Synthetic policy.',include_contents='none')\n"
    for name in ('AgentA', 'AgentB'):
        directory = agents / name / 'Shared'
        directory.mkdir(parents=True)
        prefix = '' if name == 'AgentA' else ('from profile_presence57_control import entered,release\nentered.set()\n'
            "if not release.wait(10):raise RuntimeError('Synthetic deadline')\n")
        (directory / 'agent.py').write_text(prefix + entry, encoding='utf-8')
    if own_profile != 'absent':
        (agents / 'AgentA/Shared/.env').write_text(f'CODEX_HOME={str(own) if own_profile == "value" else ""}\n', encoding='utf-8')
    (agents / 'AgentB/Shared/.env').write_text(''.join(f'{key}={value}\n' for key, value in
        dict(FULL, CODEX_HOME=str(other), OPENAI_API_KEY='SYNTHETIC_LATE_API_KEY').items()), encoding='utf-8')
    clients = []

    class Observed(SyntheticClient):
        def __init__(self, config):
            super().__init__(config)
            clients.append(self)

        async def query(self, prompt):
            environment = build_subprocess_environment(self.config.inherit_parent_env)
            update_subprocess_environment(environment, self.config.extra_env)
            assert environment.get('CODEX_HOME') == self._child_env_value('CODEX_HOME')
            expected = None if own_profile == 'absent' else '' if own_profile == 'empty' else str(own)
            assert self._child_env_value('CODEX_HOME') == expected
            assert self._child_env_value('OPENAI_API_KEY') == ''
            return await super().query(prompt)

    monkeypatch.setattr(acp, 'resolve_client_class', lambda provider: Observed)
    loader = AgentLoader(agents / 'AgentA')
    other_loader = AgentLoader(agents / 'AgentB')
    agent = loader.load_agent('Shared')
    identity = agent._runtime_model_settings.credential_ref
    service = InMemorySessionService()
    session = await service.create_session('AppA', 'user', session_id='same', agent_name='Shared')
    request = await agent._build_request(SimpleNamespace(session=session, run_config=RunConfig()))
    request.contents = [Content(role='user', parts=[Part(text='Synthetic input')])]
    adapter = acp.ACPLlm(model=MODEL)
    failures = []

    def load_B():
        try:
            other_loader.load_agent('Shared')
        except BaseException as exc:
            failures.append(type(exc).__name__)

    thread = threading.Thread(target=load_B, name='owned-profile57-loader')
    thread.start()
    try:
        assert await asyncio.to_thread(control.entered.wait, 5)
        responses = [row async for row in adapter.generate_content_async(request)]
        assert not any(row.error_code for row in responses)
        assert request.metadata['app_name'] == 'AppA' and agent._runtime_model_settings.credential_ref == identity
        assert clients[0].queries == [{'state': 'provider_default', 'requested': {}, 'confirmed_preset': None,
                                       'os_enforcement_verified': False}]
        assert not list(own.iterdir()) and not list(other.iterdir())
    finally:
        control.release.set()
        await asyncio.to_thread(thread.join, 5)
        await acp.ACPLlm.close_current_loop_pools()
        assert not thread.is_alive() and not failures
        assert not acp.ACPLlm._pools and not acp.ACPLlm._retiring_pools
        assert all(not client.is_connected for client in clients)


def test_credential_material_and_roots_are_private(neutral, monkeypatch):
    secret = 'SYNTHETIC_PRIVATE_PROFILE_VALUE_57'
    monkeypatch.setenv('CODEX_HOME', secret)
    value = snapshot()
    client, _ = client_for(monkeypatch, value)
    assert secret not in repr(value) + repr(client.config) + repr(client.config.extra_env)
    assert secret not in json.dumps(value.model_dump(mode='json'))
    assert secret not in repr(acp.ACPLlm.get_pool_diagnostics())
