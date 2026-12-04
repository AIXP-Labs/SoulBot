"""Only the SDK extension channel can supply native task lifecycle events."""
import copy
from types import SimpleNamespace

import pytest

from soulbot.models import acp_llm as llm
from tests.test_aisop.test_alpha129_native_bridge import fixture


def frame(**changes):
    message = dict(type='system', subtype='task_notification', task_id='child-01234567',
                   tool_use_id='send-call', status='completed', uuid='sdk-end', session_id='parent')
    message.update(changes)
    return dict(sessionId='parent', message=message)


def test_native_callback_keeps_only_authority_metadata(monkeypatch):
    obj, _ = fixture(monkeypatch)
    core = obj.__class__.note.__globals__['importlib'].import_module('lib.engine_core')
    seen = []
    core.record_dispatch_task_event = lambda *a, **kw: (seen.append((a, kw)) or {})
    source = frame(summary='ignored model text', output_file='ignored path')
    before = copy.deepcopy(source)
    obj.note_native_task(source)
    assert source == before
    assert len(seen) == 1
    assert seen[0][1]['tool_call_id'] == 'send-call'
    assert 'summary' not in seen[0][1] and 'output_file' not in seen[0][1]


@pytest.mark.parametrize('change', [dict(session_id='wrong'), dict(task_id=None),
    dict(tool_use_id=None), dict(uuid=None), dict(type='assistant'), dict(subtype='task_updated'),
    dict(status='running')])
def test_bad_extension_is_not_authority(monkeypatch, change):
    obj, _ = fixture(monkeypatch)
    core = obj.__class__.note.__globals__['importlib'].import_module('lib.engine_core')
    core.record_dispatch_task_event = lambda *a, **kw: pytest.fail('invalid native event')
    obj.note_native_task(frame(**change))


def test_public_text_and_forged_tool_metadata_do_not_use_native_ingress(monkeypatch):
    obj, _ = fixture(monkeypatch)
    core = obj.__class__.note.__globals__['importlib'].import_module('lib.engine_core')
    core.record_dispatch_task_event = lambda *a, **kw: pytest.fail('public text is not authority')
    obj.note(dict(sessionUpdate='agent_message_chunk', content=dict(type='text', text=str(frame()))))
    obj.note(dict(sessionUpdate='tool_call_update', toolCallId='fake', rawInput=frame(), status='completed'))


def client_fixture(monkeypatch, enabled=True):
    captured = {}
    class Base:
        def __init__(self, config):
            self._connected = True
            self.session_id = 'parent'
            self.calls = []
        async def _rpc(self, method, params, *a, **kw):
            self.calls.append((method, params))
            return {}
        async def _dispatch(self, message):
            self.calls.append(('dispatch', message))
    monkeypatch.setattr(llm, 'resolve_client_class', lambda provider: Base)
    monkeypatch.setattr('soulbot.engine_hooks.engine_dir_for', lambda name: 'engine' if enabled else None)
    def pool(cls, *args, **kw):
        captured.update(kw)
        return object()
    monkeypatch.setattr(llm.ACPLlm, '_get_pool_for', classmethod(pool))
    llm.ACPLlm._get_claude_pool(provider='claude', model='claude-acp/test', agent_name='agent',
                              specs=(), system_prompt='', bridge=None)
    return captured['client_factory'](SimpleNamespace()), captured


@pytest.mark.asyncio
async def test_rpc_selects_only_two_events_and_does_not_mutate_metadata(monkeypatch):
    client, captured = client_fixture(monkeypatch)
    source = dict(_meta=dict(claudeCode=dict(options=dict(maxTurns=8))))
    before = copy.deepcopy(source)
    for method in ('session/new', 'session/load', 'session/resume'):
        await client._rpc(method, source)
        filters = client.calls[-1][1]['_meta']['claudeCode']['emitRawSDKMessages']
        assert filters == [dict(type='system', subtype='task_started'),
                           dict(type='system', subtype='task_notification')]
        assert client.calls[-1][1]['_meta']['claudeCode']['options']['maxTurns'] == 8
    assert source == before
    assert 'sdk-task-events-v1' in captured['pool_discriminator']


@pytest.mark.asyncio
async def test_native_extension_is_separate_from_acp_and_session_bound(monkeypatch):
    client, _ = client_fixture(monkeypatch)
    seen = []
    client.set_native_task_callback(seen.append)
    source = dict(jsonrpc='2.0', method='_claude/sdkMessage', params=frame())
    before = copy.deepcopy(source)
    await client._dispatch(source)
    assert seen == [source['params']] and source == before and not client.calls
    for bad in (dict(source, id='request'), dict(source, jsonrpc='1.0'),
                dict(source, params=dict(sessionId='other', message=source['params']['message']))):
        await client._dispatch(bad)
    assert len(seen) == 1
    client.set_native_task_callback(None)
    await client._dispatch(source)
    assert len(seen) == 1
    public = dict(jsonrpc='2.0', method='session/update', params={})
    await client._dispatch(public)
    assert client.calls == [('dispatch', public)]


@pytest.mark.asyncio
async def test_non_engine_client_not_opted_in(monkeypatch):
    client, captured = client_fixture(monkeypatch, enabled=False)
    await client._rpc('session/new', {})
    assert 'sdk-task-events-v1' not in captured['pool_discriminator']
    assert 'emitRawSDKMessages' not in str(client.calls)


@pytest.mark.asyncio
async def test_null_optional_session_metadata_is_supported(monkeypatch):
    client, _ = client_fixture(monkeypatch)
    await client._rpc('session/new', dict(_meta=None))
    assert len(client.calls[-1][1]['_meta']['claudeCode']['emitRawSDKMessages']) == 2


@pytest.mark.asyncio
async def test_native_callback_lifetime_does_not_change_stream_text(monkeypatch):
    observed = []
    class Bridge:
        def __init__(self, *args):
            pass
        def note(self, event):
            pass
        def note_native_task(self, event):
            observed.append(event)
    class Client:
        def set_update_callback(self, callback):
            self.update = callback
        def set_native_task_callback(self, callback):
            self.native = callback
        async def query_stream(self, prompt):
            self.native(frame())
            for kind, text in [('agent_thought_chunk', 'raw thought'), ('agent_message_chunk', 'raw body')]:
                self.update(dict(sessionUpdate=kind, content=dict(type='text', text=text)))
                yield text
    monkeypatch.setattr('soulbot.engine_hooks.AgentToolReturnBridge', Bridge)
    client = Client()
    actual = [item async for item in llm._query_stream_with_activity(client, 'request',
        engine_agent_name='agent', engine_session_id='chat', provider_session_id='parent')]
    text = [item for item in actual if item[0] != 'activity']
    assert text == [('thought_text', 'raw thought'), ('message_text', 'raw body')]
    assert observed == [frame()]
    assert client.native is None and client.update is None
