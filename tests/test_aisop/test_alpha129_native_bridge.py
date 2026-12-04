import copy
from pathlib import Path
from types import SimpleNamespace

import pytest

from soulbot import engine_hooks as hooks


def update(name, call, **values):
    return dict(sessionUpdate='tool_call_update', toolCallId=call,
                _meta=dict(claudeCode=dict(toolName=name)), **values)


def response(name, call, body):
    result = update(name, call)
    result['_meta']['claudeCode']['toolResponse'] = body
    return result


def fixture(monkeypatch):
    seen = []
    core = SimpleNamespace(
        native_parent_policy=lambda *a: None,
        dispatch_scope=SimpleNamespace(enabled=lambda index: index.get('loading_mode') == 'node'),
        observe_dispatch_start=lambda *args, **kw: (
            seen.append(('start', args, kw)) or dict(status='START_BOUND', ticket='ticket')),
        record_dispatch_return=lambda *args, **kw: (
            seen.append(('return', args, kw)) or dict(status='RETURN_OBSERVED')))
    monkeypatch.setattr(hooks, 'engine_dir_for', lambda name: Path('engine'))
    monkeypatch.setattr(hooks, '_latest_cache_for_session', lambda *a: (Path('cache/1'), dict(loading_mode='node')))
    monkeypatch.setattr(hooks.importlib, 'import_module', lambda name: core)
    return hooks.AgentToolReturnBridge('agent', 'chat', 'parent'), seen


def start(obj, name='Agent', call='agent-call', **args):
    obj.note(update(name, call, rawInput=args, content=[]))


def terminal(obj, name, call, body, status='completed'):
    obj.note(response(name, call, body))
    obj.note(update(name, call, status=status))


def test_a129_without_legacy_semantics_binds_native_identity(monkeypatch):
    obj, seen = fixture(monkeypatch)
    start(obj, prompt='bootstrap', run_in_background=False)
    body = dict(status='completed', agentId='child-01234567', prompt='bootstrap', content=[])
    before = copy.deepcopy(body)
    terminal(obj, 'Agent', 'agent-call', body)
    assert [x[0] for x in seen] == ['start', 'return']
    assert seen[1][2]['agent_id'] == 'child-01234567'
    assert body == before


def test_send_message_ack_is_not_return(monkeypatch):
    obj, seen = fixture(monkeypatch)
    start(obj, name='SendMessage', call='send-call', to='child-01234567', message='resume bootstrap')
    terminal(obj, 'SendMessage', 'send-call', dict(success=True, resumedAgentId='child-01234567'))
    assert [x[0] for x in seen] == ['start']
    assert seen[0][2]['resume_agent_id'] == 'child-01234567'


def test_bound_task_output_is_actual_completion(monkeypatch):
    obj, seen = fixture(monkeypatch)
    start(obj, name='SendMessage', call='send-call', to='child-01234567', message='resume bootstrap')
    terminal(obj, 'SendMessage', 'send-call', dict(success=True, resumedAgentId='child-01234567'))
    start(obj, name='TaskOutput', call='poll-call', task_id='child-01234567', block=True)
    terminal(obj, 'TaskOutput', 'poll-call', dict(retrieval_status='success', task=dict(
        task_id='child-01234567', task_type='local_agent', status='completed', prompt='resume bootstrap')))
    assert [x[0] for x in seen] == ['start', 'return']
    assert seen[-1][2]['tool_call_id'] == 'send-call'
    assert seen[-1][2]['completion_tool_call_id'] == 'poll-call'


@pytest.mark.parametrize('change', [
    dict(task_id='other-01234567'), dict(task_type='local_bash'), dict(status='running'),
    dict(prompt='old bootstrap'), dict(prompt=None), dict(status='killed')])
def test_unbound_or_old_task_output_does_not_complete(monkeypatch, change):
    obj, seen = fixture(monkeypatch)
    start(obj, name='SendMessage', call='send-call', to='child-01234567', message='resume bootstrap')
    start(obj, name='TaskOutput', call='poll-call', task_id='child-01234567', block=True)
    task = dict(task_id='child-01234567', task_type='local_agent', status='completed', prompt='resume bootstrap')
    task.update(change)
    terminal(obj, 'TaskOutput', 'poll-call', dict(retrieval_status='success', task=task))
    assert [x[0] for x in seen] == ['start']


@pytest.mark.parametrize('name', ['Read', 'Bash', 'SomeAgent'])
def test_tool_name_is_authority_not_input_shape(monkeypatch, name):
    obj, seen = fixture(monkeypatch)
    start(obj, name=name, prompt='bootstrap', run_in_background=False)
    terminal(obj, name, 'agent-call', dict(status='completed', agentId='child-01234567'))
    assert not seen


def test_child_tool_events_never_spawn_a_nested_executor(monkeypatch):
    obj, seen = fixture(monkeypatch)
    event = update('Agent', 'nested', rawInput=dict(prompt='bootstrap'), content=[])
    event['_meta']['claudeCode']['parentToolUseId'] = 'agent-call'
    obj.note(event)
    assert not seen


def test_completed_event_without_structured_native_identity_does_not_return(monkeypatch):
    obj, seen = fixture(monkeypatch)
    start(obj, prompt='bootstrap', run_in_background=False)
    obj.note(update('Agent', 'agent-call', status='completed', rawOutput='agentId: fabricated'))
    assert [x[0] for x in seen] == ['start']


def test_failed_native_agent_is_a_real_failure_not_success(monkeypatch):
    obj, seen = fixture(monkeypatch)
    start(obj, prompt='bootstrap', run_in_background=False)
    terminal(obj, 'Agent', 'agent-call', dict(agentId='child-01234567'), status='failed')
    assert seen[-1][2]['status'] == 'failed'


def test_task_output_metadata_alone_is_not_completion(monkeypatch):
    obj, seen = fixture(monkeypatch)
    start(obj, name='SendMessage', call='send-call', to='child-01234567', message='resume bootstrap')
    start(obj, name='TaskOutput', call='poll-call', task_id='child-01234567', block=True)
    obj.note(response('TaskOutput', 'poll-call', dict(retrieval_status='success', task=dict(
        task_id='child-01234567', task_type='local_agent', status='completed', prompt='resume bootstrap'))))
    assert [x[0] for x in seen] == ['start']
