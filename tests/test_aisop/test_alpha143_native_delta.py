"""Delta compatibility without weakening native start/return authority."""
import copy
import hashlib
import json
from pathlib import Path

import pytest

from tests.test_aisop.test_alpha129_native_bridge import fixture, terminal, update


REPLAY = json.loads((Path(__file__).parents[1] / 'fixtures/acp143/renderer-replay.json').read_bytes())


@pytest.mark.parametrize('case', REPLAY['cases'], ids=lambda c: c['name'])
@pytest.mark.parametrize('version', ['old_reports', 'new_reports'])
def test_official_renderer_sequences(monkeypatch, case, version):
    obj, seen = fixture(monkeypatch)
    reports = copy.deepcopy(case[version])
    before = copy.deepcopy(reports)
    for report in reports:
        obj.note(report)
    assert reports == before
    assert [r[0] for r in seen] == ([] if case['tool'] == 'TaskOutput' else ['start'])
    if case['tool'] == 'TaskOutput':
        assert obj.polls[next(iter(obj.polls))]['task_id'] == case['complete']['task_id']


@pytest.mark.parametrize('name', ['Agent', 'Task'])
def test_partial_agent_without_content_is_not_a_synchronous_start(monkeypatch, name):
    obj, seen = fixture(monkeypatch)
    obj.note(update(name, 'partial', rawInput=dict(prompt='bootstrap')))
    obj.note(update(name, 'partial', rawInput=dict(prompt='bootstrap', run_in_background=True), content=[]))
    assert not seen


@pytest.mark.parametrize('raw', [None, {}, {'to': 'child-01234567'}, {'message': 'bootstrap'},
    {'to': '', 'message': 'bootstrap'}, {'to': None, 'message': 'bootstrap'},
    {'to': 'child-01234567', 'message': ''}, {'to': 'child-01234567', 'message': None},
    {'to': 'child-01234567', 'message': 'bootstrap', 'run_in_background': True}])
def test_incomplete_or_background_send_never_binds(monkeypatch, raw):
    obj, seen = fixture(monkeypatch)
    obj.note(update('SendMessage', 'send', rawInput=raw))
    assert not seen


def test_fields_from_different_calls_are_never_combined(monkeypatch):
    obj, seen = fixture(monkeypatch)
    obj.note(update('SendMessage', 'a', rawInput=dict(to='child-01234567')))
    obj.note(update('SendMessage', 'b', rawInput=dict(message='bootstrap')))
    assert not seen


def test_delta_send_still_requires_engine_authority(monkeypatch):
    obj, seen = fixture(monkeypatch)
    core = obj.__class__.note.__globals__['importlib'].import_module('lib.engine_core')
    accepted = hashlib.sha256(b'bootstrap').hexdigest()
    checks = []
    def verify(cache, digest, **kw):
        checks.append((digest, kw))
        if digest == accepted and kw['resume_agent_id'] == 'child-01234567' and kw['session_id'] == 'parent':
            return dict(status='START_BOUND', ticket='verified')
        return dict(status='REJECTED')
    core.observe_dispatch_start = verify
    for prompt, child in [('wrong', 'child-01234567'), ('bootstrap', 'wrong-01234567')]:
        obj.note(update('SendMessage', 'send', rawInput=dict(message=prompt, to=child)))
        assert not obj.native_calls
    obj.provider_session_id = 'wrong-parent'
    obj.note(update('SendMessage', 'send', rawInput=dict(message='bootstrap', to='child-01234567')))
    assert not obj.native_calls
    obj.provider_session_id = 'parent'
    good = update('SendMessage', 'send', rawInput=dict(message='bootstrap', to='child-01234567'))
    obj.note(good)
    obj.note(good)
    assert obj.native_calls['send']['ticket'] == 'verified'
    assert len(checks) == 4
    assert not seen


def test_delta_child_tool_cannot_create_executor(monkeypatch):
    obj, seen = fixture(monkeypatch)
    event = update('SendMessage', 'nested', rawInput=dict(to='child-01234567', message='bootstrap'))
    event['_meta']['claudeCode']['parentToolUseId'] = 'parent-call'
    obj.note(event)
    assert not seen


def test_partial_poll_is_replaced_by_latest_input_not_latched(monkeypatch):
    obj, seen = fixture(monkeypatch)
    obj.note(update('SendMessage', 'send', rawInput=dict(to='child-01234567', message='bootstrap')))
    terminal(obj, 'SendMessage', 'send', dict(success=True, resumedAgentId='child-01234567'))
    assert [r[0] for r in seen] == ['start']
    obj.note(update('TaskOutput', 'poll', rawInput=dict(task_id='child-0')))
    obj.note(update('TaskOutput', 'poll', rawInput=dict(task_id='child-01234567', block=True)))
    terminal(obj, 'TaskOutput', 'poll', dict(retrieval_status='success', task=dict(
        task_id='child-01234567', task_type='local_agent', status='completed', prompt='bootstrap')))
    assert [r[0] for r in seen] == ['start', 'return']
    assert seen[-1][2]['tool_call_id'] == 'send'
    assert seen[-1][2]['completion_tool_call_id'] == 'poll'


@pytest.mark.parametrize('change', [dict(task_id='wrong-01234567'), dict(prompt='old'),
    dict(task_type='local_bash'), dict(status='running'), dict(status='killed')])
def test_delta_poll_bad_result_never_finishes_child(monkeypatch, change):
    obj, seen = fixture(monkeypatch)
    obj.note(update('SendMessage', 'send', rawInput=dict(to='child-01234567', message='bootstrap')))
    obj.note(update('TaskOutput', 'poll', rawInput=dict(task_id='child-01234567')))
    task = dict(task_id='child-01234567', task_type='local_agent', status='completed', prompt='bootstrap')
    task.update(change)
    terminal(obj, 'TaskOutput', 'poll', dict(retrieval_status='success', task=task))
    assert [r[0] for r in seen] == ['start']


def test_unknown_tools_titles_and_public_text_cannot_bind(monkeypatch):
    obj, seen = fixture(monkeypatch)
    for name in ['Read', 'Bash', 'SomeAgent']:
        obj.note(update(name, name, title='SendMessage', rawInput=dict(to='child-01234567', message='bootstrap')))
    obj.note(dict(sessionUpdate='agent_message_chunk', content=dict(type='text', text='SendMessage returned successfully')))
    assert not seen
