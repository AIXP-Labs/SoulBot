"""Public App namespaces remain distinct in the stateful provider conversation."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from soulacp import ACPConfig, ProviderSessionStore

from soulbot.agents import LlmAgent, RunConfig
from soulbot.events import Content, Part
from soulbot.host_prompt import load_host_prompt, render_host_prompt
from soulbot.models import acp_llm as acp
from soulbot.models.aisp_prompt import AispPromptError, prepare_payload
from soulbot.models.llm_request import LlmRequest
from soulbot.sessions import InMemorySessionService


MODEL = 'codex-acp/gpt-6.1-sol'


class SyntheticClient:
    """No RPC/CLI: session state is synthetic; pool routing is the installed SDK."""
    clients = []
    calls = []

    def __init__(self, config):
        self.config = config
        self.session_id = None
        self.is_connected = False
        self.is_pool_reusable = True
        self.history = []
        self.clients.append(self)

    async def connect(self):
        self.is_connected = True

    async def disconnect(self):
        self.is_connected = False

    async def ping(self):
        return self.is_connected

    async def ensure_session(self):
        self.session_id = f'synthetic-native-{len(self.clients)}'

    async def resume(self, session_id):
        self.session_id = session_id
        return True

    async def query(self, prompt):
        self.calls.append({'session_id': self.session_id, 'previous': list(self.history), 'prompt': prompt})
        self.history.append(prompt)
        return 'synthetic response'


@pytest.fixture
async def runtime(monkeypatch, tmp_path):
    config = ACPConfig(provider='codex', model=MODEL, cwd=str(tmp_path), pool_size=3,
                       pool_max_connections=4, pool_keepalive_interval=0, max_retries=1,
                       inherit_parent_env=False)
    fields = {name: getattr(config, name) for name in acp.ACPSettingsSnapshot.model_fields if hasattr(config, name)}
    fields.update(mcp_servers_json=(), extra_env_items=(), config_ref='synthetic-app-scope',
                  config_source='pure-fixture', credential_source='none')
    snapshot = acp.ACPSettingsSnapshot(**fields)
    monkeypatch.setattr(acp.ACPSettingsSnapshot, 'capture', classmethod(lambda _cls, **_kwargs: snapshot))
    for name in ('_pools', '_pool_loops', '_pool_descriptors', '_retiring_pools'):
        monkeypatch.setattr(acp.ACPLlm, name, {})
    monkeypatch.setattr(SyntheticClient, 'clients', [])
    monkeypatch.setattr(SyntheticClient, 'calls', [])
    store = ProviderSessionStore()
    monkeypatch.setattr(acp.ACPLlm, '_provider_session_store', store)

    def get_pool(adapter, *, settings_snapshot=None):
        return acp.ACPLlm._get_pool_for('codex', adapter.model, client_factory=SyntheticClient,
                                       settings_snapshot=settings_snapshot)

    monkeypatch.setattr(acp.ACPLlm, '_get_pool', get_pool)
    service = InMemorySessionService()
    adapter = acp.ACPLlm(model=MODEL)

    async def request(app, *, user='u', sid='same', name='Shared'):
        session = await service.get_session(app, user, sid)
        if session is None:
            session = await service.create_session(app, user, agent_name=name, session_id=sid)
        agent = LlmAgent(name=name, model=MODEL, instruction='Synthetic neutral policy.',
                         include_contents='none', engine_backend=None)
        result = await agent._build_request(SimpleNamespace(session=session, run_config=RunConfig()))
        result.contents = [Content(role='user', parts=[Part(text=f'Synthetic input for {app}.')])]
        return result

    try:
        yield SimpleNamespace(request=request, store=store, adapter=adapter, snapshot=snapshot)
    finally:
        await acp.ACPLlm.close_current_loop_pools()
        assert not acp.ACPLlm._pools
        assert all(not client.is_connected for client in SyntheticClient.clients)


async def send(runtime, request):
    responses = [response async for response in runtime.adapter.generate_content_async(request)]
    assert responses and not any(response.error_code for response in responses)


async def test_request_builder_propagates_the_real_session_app(runtime):
    request = await runtime.request('AppA')
    assert request.metadata['app_name'] == 'AppA'
    assert request.metadata['agent_name'] == 'Shared'
    assert request.metadata['user_id'] == 'u'
    assert request.metadata['session_id'] == 'same'


async def test_two_legal_apps_do_not_restore_the_same_native_session(runtime):
    first, second = await runtime.request('AppA'), await runtime.request('AppB')
    await send(runtime, first)
    await send(runtime, second)
    a, b = SyntheticClient.calls
    assert a['session_id'] != b['session_id']
    assert a['previous'] == b['previous'] == []
    assert len(acp.ACPLlm._pools) == 1  # Shared transport capacity is permitted.


async def test_same_app_still_reuses_its_own_native_conversation(runtime):
    await send(runtime, await runtime.request('AppA'))
    await send(runtime, await runtime.request('AppA'))
    first, second = SyntheticClient.calls
    assert first['session_id'] == second['session_id']
    assert second['previous'] == [first['prompt']]


async def test_new_app_never_guesses_a_legacy_three_part_mapping(runtime):
    legacy = acp._provider_session_owner('Shared', 'u', 'same')
    await runtime.store.set_session_id(legacy, 'codex', 'ambiguous-legacy-native')
    await send(runtime, await runtime.request('AppA'))
    assert SyntheticClient.calls[0]['session_id'] != 'ambiguous-legacy-native'
    assert await runtime.store.get_session_id(legacy, 'codex') == 'ambiguous-legacy-native'


async def test_rotation_and_fresh_request_only_clear_the_requested_app(runtime):
    request_a, request_b = await runtime.request('AppA'), await runtime.request('AppB')
    await send(runtime, request_a)
    await send(runtime, request_b)
    generation_a = request_a.metadata['_session_lifecycle_id']
    generation_b = request_b.metadata['_session_lifecycle_id']
    owner_a = acp._provider_session_owner('Shared', 'u', 'same', app_name='AppA', lifecycle_id=generation_a)
    owner_b = acp._provider_session_owner('Shared', 'u', 'same', app_name='AppB', lifecycle_id=generation_b)
    old_a = await runtime.store.get_session_id(owner_a, 'codex')
    old_b = await runtime.store.get_session_id(owner_b, 'codex')
    assert old_a is not None and old_b is not None
    legacy = acp._provider_session_owner('Shared', 'u', 'same')
    await runtime.store.set_session_id(legacy, 'codex', 'legacy-is-not-ours')
    assert await acp.ACPLlm.rotate_provider_session(agent_name='Shared', user_id='u', soulbot_session_id='same',
                                                  app_name='AppA', model=MODEL, lifecycle_id=generation_a)
    assert await runtime.store.get_session_id(owner_a, 'codex') is None
    assert await runtime.store.get_session_id(owner_b, 'codex') == old_b
    assert await runtime.store.get_session_id(legacy, 'codex') == 'legacy-is-not-ours'
    await send(runtime, await runtime.request('AppA'))
    assert SyntheticClient.calls[-1]['session_id'] not in (old_a, old_b)


def test_explicit_app_uses_a_distinct_version_and_keeps_legacy_api_exact():
    import hashlib
    import json

    old = 'soulbot-session:v1:' + hashlib.sha256(json.dumps(
        ['Shared', 'u', 'same'], ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    assert acp._provider_session_owner('Shared', 'u', 'same') == old
    assert acp._provider_session_owner('Shared', 'u', None) == 'Shared:u'
    scoped = acp._provider_session_owner('Shared', 'u', 'same', app_name='AppA')
    assert scoped.startswith('soulbot-session:v2:') and scoped != old
    assert scoped != acp._provider_session_owner('Shared', 'u', 'same', app_name='AppB')


@pytest.mark.parametrize('app', [None, '', 123, False, [], {}])
def test_explicit_incomplete_app_never_falls_back_to_legacy(app):
    assert acp._provider_session_owner('Shared', 'u', 'same', app_name=app) is None


@pytest.mark.parametrize('sid', [None, ''])
def test_explicit_app_requires_the_complete_session_id(sid):
    assert acp._provider_session_owner('Shared', 'u', sid, app_name='AppA') is None


def structured_request():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    asset = load_host_prompt(root / 'src/soulbot/templates/basic/prompt.aisp.aisop.json')
    text = render_host_prompt(asset, mode='heartbeat_missing', context={'current_time': '2026-11-06T00:00:00+00:00'})
    return LlmRequest(model=MODEL, prompt_format='aisp_host', system_instruction=text,
                      metadata={'agent_name': 'Shared', 'user_id': 'u', 'session_id': 'same', 'app_name': 'AppA'})


@pytest.mark.parametrize('change', ['replace', 'delete'])
def test_prepared_aisp_rejects_app_changes_after_snapshot(change):
    request = structured_request()
    prepared = prepare_payload(request)
    if change == 'replace':
        request.metadata['app_name'] = 'AppB'
    else:
        del request.metadata['app_name']
    with pytest.raises(AispPromptError, match='prepared_source_changed'):
        prepared.assert_source_unchanged(request)


@pytest.mark.parametrize('initial_present', [False, True])
def test_prepared_app_presence_is_part_of_the_snapshot(initial_present):
    request = structured_request()
    request.metadata['app_name'] = None
    if not initial_present:
        del request.metadata['app_name']
    prepared = prepare_payload(request)
    if initial_present:
        del request.metadata['app_name']
    else:
        request.metadata['app_name'] = None
    with pytest.raises(AispPromptError, match='prepared_source_changed'):
        prepared.assert_source_unchanged(request)


@pytest.mark.parametrize('mutate', [False, True])
async def test_app_change_during_real_pool_admission_sends_no_query(runtime, monkeypatch, mutate):
    request = structured_request()
    original = SyntheticClient.ensure_session

    async def ensure_session(client):
        await original(client)
        if mutate:
            request.metadata['app_name'] = 'AppB'

    monkeypatch.setattr(SyntheticClient, 'ensure_session', ensure_session)
    responses = [row async for row in runtime.adapter.generate_content_async(request)]
    if mutate:
        assert responses[-1].error_code == 'AISP_PROMPT_INVALID'
        assert SyntheticClient.calls == []
    else:
        assert not any(row.error_code for row in responses)
        assert len(SyntheticClient.calls) == 1


@pytest.mark.parametrize('app', [None, '', 123, False, [], {}])
async def test_incomplete_explicit_app_does_not_read_or_change_legacy_mapping(runtime, app):
    legacy = acp._provider_session_owner('Shared', 'u', 'same')
    await runtime.store.set_session_id(legacy, 'codex', 'ambiguous-legacy-native')
    request = await runtime.request('AppA')
    request.metadata['app_name'] = app
    await send(runtime, request)
    assert SyntheticClient.calls[0]['session_id'] != 'ambiguous-legacy-native'
    assert await runtime.store.get_session_id(legacy, 'codex') == 'ambiguous-legacy-native'
    assert not await acp.ACPLlm.rotate_provider_session(agent_name='Shared', user_id='u',
                                                       soulbot_session_id='same', app_name=app, model=MODEL)
    assert await runtime.store.get_session_id(legacy, 'codex') == 'ambiguous-legacy-native'


def test_scoped_owner_uses_each_identity_component_without_delimiter_aliases():
    identities = [
        ('A:代理', 'Shared', 'u', 'same'),
        ('A', '代理:Shared', 'u', 'same'),
        ('A:代理', 'Other', 'u', 'same'),
        ('A:代理', 'Shared', 'other', 'same'),
        ('A:代理', 'Shared', 'u', 'other'),
    ]
    owners = {acp._provider_session_owner(agent, user, sid, app_name=app)
              for app, agent, user, sid in identities}
    assert len(owners) == len(identities) and None not in owners
    assert acp._provider_session_owner('Shared', 'u', 'same', app_name='bad\ud800') is None


def test_prepared_binding_preserves_app_and_legacy_absence():
    request = structured_request()
    prepared = prepare_payload(request)
    assert prepared.binding_request(request).metadata['app_name'] == 'AppA'
    del request.metadata['app_name']
    legacy = prepare_payload(request)
    assert 'app_name' not in legacy.binding_request(request).metadata


async def test_runner_rotation_forwards_the_explicit_app(monkeypatch):
    from soulbot.runners.runner import _rotate_provider_session

    calls = []

    async def rotate(_cls, **kwargs):
        calls.append(kwargs)
        return True

    monkeypatch.setattr(acp.ACPLlm, 'rotate_provider_session', classmethod(rotate))
    assert await _rotate_provider_session(SimpleNamespace(name='Shared', model=MODEL), user_id='u',
                                          session_id='same', app_name='AppA')
    assert calls[0]['app_name'] == 'AppA'
