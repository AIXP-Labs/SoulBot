import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from soulbot import engine_hooks as hooks


def bridge(monkeypatch):
    calls = []
    core = SimpleNamespace(
        observe_dispatch_start=lambda *a, **kw: (calls.append(('start', a, kw)) or dict(status='START_BOUND', ticket='d001-12345678')),
        record_dispatch_return=lambda *a, **kw: (calls.append(('return', a, kw)) or dict(status='RETURN_OBSERVED')))
    monkeypatch.setattr(hooks, 'engine_dir_for', lambda _: Path('engine'))
    monkeypatch.setattr(hooks, '_latest_cache_for_session', lambda *a: (Path('cache/1'), dict(dispatch=dict(execution_semantics=2))))
    monkeypatch.setattr(hooks.importlib, 'import_module', lambda _: core)
    return hooks.AgentToolReturnBridge('test', 'chat', 'provider'), calls


def test_real_start_terminal_pair_not_throttled(monkeypatch):
    obj, calls = bridge(monkeypatch)
    obj.note(dict(sessionUpdate='tool_call', toolCallId='tool-1', status='in_progress',
                 rawInput=dict(prompt='complete bootstrap', subagent_type='general-purpose', run_in_background=False)))
    obj.note(dict(sessionUpdate='tool_call_update', toolCallId='tool-1', status='completed'))
    assert [r[0] for r in calls] == ['start', 'return']
    assert calls[0][1][1] == hashlib.sha256(b'complete bootstrap').hexdigest()
    assert calls[1][2]['session_id'] == 'provider' and calls[1][2]['tool_call_id'] == 'tool-1'


def test_native_agent_input_without_optional_subagent_type(monkeypatch):
    obj, calls = bridge(monkeypatch)
    obj.note(dict(sessionUpdate='tool_call', toolCallId='tool-1', status='in_progress',
        rawInput=dict(description='segment', prompt='complete bootstrap', run_in_background=False)))
    obj.note(dict(sessionUpdate='tool_call_update', toolCallId='tool-1', status='completed'))
    assert [r[0] for r in calls] == ['start', 'return']


@pytest.mark.parametrize('value', [True, 'false', None])
def test_background_or_unknown_sync_is_not_exit(monkeypatch, value):
    obj, calls = bridge(monkeypatch)
    obj.note(dict(sessionUpdate='tool_call', toolCallId='tool-1', status='completed',
                  rawInput=dict(prompt='bootstrap', subagent_type='general-purpose', run_in_background=value)))
    assert calls == []


def test_unknown_tool_result_and_ack_never_return(monkeypatch):
    obj, calls = bridge(monkeypatch)
    obj.note(dict(sessionUpdate='tool_call_update', toolCallId='stranger', status='completed'))
    obj.note(dict(sessionUpdate='tool_call', toolCallId='tool-1', status='pending',
                  rawInput=dict(prompt='bootstrap', subagent_type='general-purpose')))
    obj.note(dict(sessionUpdate='tool_call_update', toolCallId='tool-1', status='in_progress'))
    assert [r[0] for r in calls] == ['start']


def test_cache_pinned_before_new_run(monkeypatch):
    obj, calls = bridge(monkeypatch)
    obj.note(dict(sessionUpdate='tool_call', toolCallId='tool-1',
                  rawInput=dict(prompt='bootstrap', subagent_type='general-purpose')))
    monkeypatch.setattr(hooks, '_latest_cache_for_session', lambda *a: (Path('cache/2'), {}))
    obj.note(dict(sessionUpdate='tool_call_update', toolCallId='tool-1', status='failed'))
    assert calls[-1][1][0] == Path('cache/1')


def test_legacy_engine_missing_ingress_is_noop(monkeypatch):
    obj, calls = bridge(monkeypatch)
    monkeypatch.setattr(hooks.importlib, 'import_module', lambda _: SimpleNamespace())
    obj.note(dict(sessionUpdate='tool_call', toolCallId='tool-1',
                  rawInput=dict(prompt='bootstrap', subagent_type='general-purpose')))
    assert not calls


@pytest.mark.asyncio
async def test_stream_preserves_every_text_and_observes_unthrottled_events(monkeypatch):
    from soulbot.models.acp_llm import _query_stream_with_activity

    seen = []
    class Observer:
        def __init__(self, *args):
            seen.append(args)

        def note(self, update):
            seen.append(update)

    class Client:
        def set_update_callback(self, callback):
            self.callback = callback

        async def query_stream(self, prompt):
            for update in (
                dict(sessionUpdate='agent_thought_chunk', content=dict(type='text', text='thought\n')),
                dict(sessionUpdate='tool_call', toolCallId='t', status='in_progress'),
                dict(sessionUpdate='tool_call_update', toolCallId='t', status='completed'),
                dict(sessionUpdate='agent_message_chunk', content=dict(type='text', text='message\r\n')),
            ):
                self.callback(update)
                yield 'not forwarded twice'

    monkeypatch.setattr(hooks, 'AgentToolReturnBridge', Observer)
    items = [row async for row in _query_stream_with_activity(Client(), 'prompt',
        engine_agent_name='agent', engine_session_id='chat', provider_session_id='provider')]
    assert seen[0] == ('agent', 'chat', 'provider')
    assert len(seen[1:]) == 4
    assert [(kind, value) for kind, value in items if kind != 'activity'] == [
        ('thought_text', 'thought\n'), ('message_text', 'message\r\n')]


@pytest.mark.asyncio
async def test_fresh_provider_session_uses_acquired_sid_not_requested_none(monkeypatch):
    from contextlib import asynccontextmanager
    from soulbot.models import acp_llm as module
    from tests.test_models.conftest import FakeACPConfig, make_request

    seen = []
    class Observer:
        def __init__(self, *args):
            seen.append(args)

        def note(self, update):
            pass

    class Client:
        def set_update_callback(self, callback):
            self.callback = callback

        async def query_stream(self, prompt):
            self.callback(dict(sessionUpdate='agent_message_chunk',content=dict(type='text',text='ok')))
            yield 'ok'

    class Pool:
        _config = FakeACPConfig()

        def acquire(self, session_id=None):
            assert session_id is None
            @asynccontextmanager
            async def acquired():
                yield Client(), 'actual-new-sid'
            return acquired()

    async def ignore_system_prompt(*args, **kwargs):
        pass

    monkeypatch.setattr(hooks, 'AgentToolReturnBridge', Observer)
    monkeypatch.setattr(module.ACPLlm, '_get_pool', classmethod(lambda cls, **kw:Pool()))
    monkeypatch.setattr(module.ACPLlm, '_get_claude_pool', classmethod(lambda cls, **kw:Pool()))
    monkeypatch.setattr(module.ACPLlm, '_get_config', lambda self, **kw:FakeACPConfig())
    monkeypatch.setattr(module.ACPLlm, '_provider_session_store', None)
    monkeypatch.setattr(module, '_ensure_claude_system_prompt', ignore_system_prompt)
    request = make_request()
    request.metadata.update(agent_name='agent',session_id='chat')
    result = [row async for row in module.ACPLlm(model='claude-acp/sonnet-4.5').generate_content_async(request,stream=True)]
    assert result and seen == [('agent','chat','actual-new-sid')]
