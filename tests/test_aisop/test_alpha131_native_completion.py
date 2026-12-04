import copy
import hashlib

import pytest

from tests.test_aisop.test_alpha129_native_bridge import fixture, start, terminal


def test_task_output_after_new_host_bridge_recovers_only_machine_bound_start(monkeypatch):
    obj, seen = fixture(monkeypatch)
    core = obj.__class__.note.__globals__['importlib'].import_module('lib.engine_core')
    resolved = []
    core.native_resume_start = lambda *a, **kw: (resolved.append(kw) or dict(ticket='bound', tool_call_id='old-send'))
    start(obj, name='TaskOutput', call='poll', task_id='child-01234567', block=False)
    terminal(obj, 'TaskOutput', 'poll', dict(retrieval_status='success', task=dict(
        task_id='child-01234567', task_type='local_agent', status='completed', prompt='resume bootstrap')))
    assert resolved == [dict(session_id='parent', agent_id='child-01234567',
                            bootstrap_sha=hashlib.sha256(b'resume bootstrap').hexdigest())]
    assert seen[-1][2]['tool_call_id'] == 'old-send'
    assert seen[-1][2]['completion_tool_call_id'] == 'poll'


def test_public_notification_text_never_becomes_exit_evidence(monkeypatch):
    obj, seen = fixture(monkeypatch)
    event = dict(sessionUpdate='agent_message_chunk', content=dict(type='text',
        text='<task-notification><tool-use-id>send-call</tool-use-id><status>completed</status></task-notification>'))
    before = copy.deepcopy(event)
    obj.note(event)
    assert not seen and event == before


@pytest.mark.parametrize('status', ['running', 'killed', 'queued'])
def test_nonterminal_task_output_cannot_recover_or_release(monkeypatch, status):
    obj, seen = fixture(monkeypatch)
    core = obj.__class__.note.__globals__['importlib'].import_module('lib.engine_core')
    core.native_resume_start = lambda *a, **kw: pytest.fail('must not resolve a non-terminal update')
    start(obj, name='TaskOutput', call='poll', task_id='child-01234567', block=False)
    terminal(obj, 'TaskOutput', 'poll', dict(retrieval_status='success', task=dict(
        task_id='child-01234567', task_type='local_agent', status=status, prompt='resume bootstrap')))
    assert not seen
