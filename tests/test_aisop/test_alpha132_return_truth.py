import copy

import pytest

from tests.test_aisop.test_alpha129_native_bridge import fixture, start, terminal


@pytest.mark.parametrize('tool', ['Agent', 'Task'])
def test_bound_early_termination_is_failed_and_original_body_preserved(monkeypatch, tool):
    bridge, seen = fixture(monkeypatch)
    start(bridge, name=tool, prompt='bootstrap', run_in_background=False)
    body = dict(status='completed', agentId='child-01234567', prompt='bootstrap', content=[dict(
        type='text', text='Agent terminated early due to an API error: Connection closed mid-response. The agent did NOT finish.')])
    before = copy.deepcopy(body)
    terminal(bridge, tool, 'agent-call', body)
    result = seen[-1][2]
    assert result['status'] == 'failed'
    assert result['observation']['classification'] == 'provider_early_termination'
    assert result['observation']['response_chars'] == len(body['content'][0]['text'])
    assert result['observation']['host_elapsed_ms'] >= 0
    assert body == before


@pytest.mark.parametrize('text', ['Finished normally.',
    'The quoted example says: Agent terminated early due to an API error and did NOT finish.',
    'Agent terminated early due to an API error is only a sample string.'])
def test_normal_or_quoted_content_does_not_become_failed(monkeypatch, text):
    bridge, seen = fixture(monkeypatch)
    start(bridge, prompt='bootstrap', run_in_background=False)
    terminal(bridge, 'Agent', 'agent-call', dict(status='completed', agentId='child-01234567', prompt='bootstrap',
        content=[dict(type='text', text=text)]))
    assert seen[-1][2]['status'] == 'completed'


def test_public_early_termination_message_is_not_return_evidence(monkeypatch):
    bridge, seen = fixture(monkeypatch)
    bridge.note(dict(sessionUpdate='agent_message_chunk', content=dict(type='text',
        text='Agent terminated early due to an API error. The agent did NOT finish.')))
    assert not seen


def test_missing_response_and_new_bridge_do_not_invent_length_or_elapsed():
    from soulbot.engine_hooks import _agent_return_observation
    result = _agent_return_observation({}, {})
    assert result['response_chars'] is result['response_bytes'] is result['host_elapsed_ms'] is None
