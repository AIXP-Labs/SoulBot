"""Backend-only preparation: no model, browser, Runner publication or DOM claim."""
import copy
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime, timezone

import pytest

from soulbot.host_publication import PublicationBuffer, capture, current
from soulbot.engine_hooks import AgentToolReturnBridge
from soulbot.events import Event, Content, Part
from soulbot.host_publication import publication_event, presentation_events


def core_fixture():
    calls = []
    refs = ['\u27e6engine:1/node.01.Child.v1.txt\u27e7', '\u27e6engine:1/node.02.Root.v1.txt\u27e7']
    def project(cache, ticket, **kwargs):
        calls.append((cache, ticket, kwargs))
        return dict(status='READY', trace_id='trace', returned_at=datetime.now(timezone.utc).isoformat(),
            return_evidence=dict(path='_dispatch_return.t.json', sha256='0' * 64),
            blocks=[dict(ref=ref, text='canonical block', sha256='1' * 64) for ref in refs if ref not in kwargs['seen_refs']])
    core = SimpleNamespace(RunStore=lambda cache: SimpleNamespace(read_index=lambda: dict(session_id='session', trace_id='trace')),
        dispatch_public_blocks=SimpleNamespace(project=project))
    return core, refs, calls


def enqueue(buffer, core, status='RETURN_OBSERVED', ticket='ticket'):
    buffer.note_return(core, Path('fixture-cache'), ticket, 'provider', dict(status=status))


def test_scope_cleanup_and_bridge_capture(monkeypatch):
    monkeypatch.setattr('soulbot.engine_hooks.engine_dir_for', lambda name: None)
    assert current('Agent', 'session') is None
    with capture('Agent', 'session', 'inv') as buffer:
        assert current('Agent', 'other') is None and current('other', 'session') is None
        bridge = AgentToolReturnBridge('Agent', 'session', 'provider')
        assert bridge.publication is buffer
    assert current('Agent', 'session') is None
    assert buffer.closed


@pytest.mark.parametrize('status', ['RETURN_UNVERIFIED', 'START_BOUND', 'RUNNING', 'UNKNOWN', None])
def test_nonterminal_or_unverified_event_never_queues(status):
    buffer = PublicationBuffer('Agent', 'session', 'inv')
    core, _, calls = core_fixture()
    enqueue(buffer, core, status)
    assert buffer.prepare() == [] and calls == []


def test_current_session_and_exact_return_only():
    core, _, _ = core_fixture()
    buffer = PublicationBuffer('Agent', 'other-session', 'inv')
    enqueue(buffer, core)
    assert buffer.prepare() == []


def test_duplicate_callback_and_prepare_do_not_ack_or_change_original_acp():
    core, refs, calls = core_fixture()
    buffer = PublicationBuffer('Agent', 'session', 'inv')
    enqueue(buffer, core)
    enqueue(buffer, core, 'RETURN_ALREADY_OBSERVED')
    acp = dict(parts=[dict(text='original thought', thought=True), dict(text='original message ' + refs[0])])
    before = copy.deepcopy(acp)
    message = ''.join(p['text'] for p in acp['parts'] if not p.get('thought'))
    first = buffer.prepare(message)
    assert len(first) == 1 and [r['ref'] for r in first[0]['blocks']] == refs[1:]
    assert first[0]['source']['kind'] == 'engine_canonical_supplement' and not first[0]['dom_verified']
    assert buffer.prepare(message) == first and len(buffer.pending) == 1
    assert not buffer.acknowledged and acp == before
    buffer.acknowledge(first[0])
    assert buffer.prepare() == [] and refs[1] in buffer.seen_refs
    enqueue(buffer, core, 'RETURN_ALREADY_OBSERVED')
    assert buffer.prepare() == []
    assert calls[0][2]['provider_session_id'] == 'provider'


def test_failed_projection_is_not_marked_delivered():
    core, _, _ = core_fixture()
    core.dispatch_public_blocks.project = lambda *a, **kw: dict(status='UNAVAILABLE', reason='PUBLICATION_BLOCK_CHANGED')
    buffer = PublicationBuffer('Agent', 'session', 'inv')
    enqueue(buffer, core)
    candidate = buffer.prepare()[0]
    assert candidate['status'] == 'UNAVAILABLE' and candidate['blocks'] == []
    with pytest.raises(ValueError, match='ACK_UNBOUND'):
        buffer.acknowledge(candidate)
    assert buffer.pending and not buffer.seen_refs


def test_later_model_duplicate_is_not_filtered():
    core, refs, _ = core_fixture()
    buffer = PublicationBuffer('Agent', 'session', 'inv')
    enqueue(buffer, core)
    candidate = buffer.prepare()[0]
    buffer.acknowledge(candidate)
    later_original_message = refs[0] + '\n\n' + refs[1]
    assert later_original_message == refs[0] + '\n\n' + refs[1]
    assert buffer.prepare(later_original_message) == []


def test_bridge_only_forwards_actual_verified_return_to_buffer(monkeypatch):
    monkeypatch.setattr('soulbot.engine_hooks.engine_dir_for', lambda name: None)
    core, _, _ = core_fixture()
    with capture('Agent', 'session', 'inv') as buffer:
        bridge = AgentToolReturnBridge('Agent', 'session', 'provider')
        bridge._publication_return(core, Path('fixture-cache'), 'ticket', dict(status='RETURN_UNVERIFIED'))
        assert not buffer.pending
        bridge._publication_return(core, Path('fixture-cache'), 'ticket', dict(status='RETURN_OBSERVED'))
        assert len(buffer.pending) == 1


def test_late_callback_after_turn_closes_does_not_catch_up_old_blocks():
    core, _, _ = core_fixture()
    with capture('Agent', 'session', 'inv') as buffer:
        pass
    enqueue(buffer, core)
    assert not buffer.pending and buffer.prepare() == []


@pytest.mark.parametrize('at', [None, '', '2000-01-01T00:00:00Z', '2026-10-15T00:00:00'])
def test_old_or_unbound_return_time_not_published_into_new_invocation(at):
    core, _, _ = core_fixture()
    original = core.dispatch_public_blocks.project
    def view(*args, **kwargs):
        result = original(*args, **kwargs)
        result['returned_at'] = at
        return result
    core.dispatch_public_blocks.project = view
    buffer = PublicationBuffer('Agent', 'session', 'inv')
    enqueue(buffer, core)
    assert buffer.prepare()[0]['status'] == 'UNAVAILABLE'
    assert not buffer.acknowledged


def anchored_events():
    buffer = PublicationBuffer('Agent', 'session', 'inv')
    prefix = Event(author='Agent', invocation_id='inv', partial=True,
        content=Content(parts=[Part(text='thought ', thought=True), Part(text='PLAN\U0001f916\n')]))
    buffer.observe(prefix)
    core, _, _ = core_fixture()
    enqueue(buffer, core)
    supplement = publication_event(buffer, buffer.prepare()[0])
    final = Event(author='Agent', invocation_id='inv', content=Content(parts=[
        Part(text='thought ', thought=True), Part(text='PLAN\U0001f916\nAFTER\n')]))
    return buffer, prefix, supplement, final


def text(events):
    return ''.join(p.text or '' for e in events for p in getattr(e.content, 'parts', ()) or ())


def test_publication_is_not_final_model_input_or_original_accounting():
    from soulbot.agents.llm_agent import LlmAgent
    from types import SimpleNamespace
    _, _, supplement, final = anchored_events()
    assert not supplement.is_final_response() and final.is_final_response()
    assert not LlmAgent._event_is_model_visible(SimpleNamespace(branch=None), supplement)
    assert LlmAgent._event_is_model_visible(SimpleNamespace(branch=None), final)


def test_publication_uses_exact_refs_not_ambiguous_inline_plan_identity():
    buffer = PublicationBuffer('Agent', 'session', 'inv')
    core, _, _ = core_fixture()
    enqueue(buffer, core)
    candidate = buffer.prepare()[0]
    event = publication_event(buffer, candidate)
    refs = [row['ref'] for row in candidate['blocks']]
    assert event.content.parts[0].text == '\n\n' + '\n\n'.join(refs) + '\n\n'
    assert event.host_publication['presentation_format'] == 'engine_refs.v1'
    assert event.host_publication['refs'] == refs
    assert 'canonical block' not in event.content.parts[0].text


def test_history_interleave_is_verified_and_leaves_raw_acp_unchanged():
    _, prefix, supplement, final = anchored_events()
    raw = [supplement, final]
    before = [e.model_dump_json() for e in raw]
    view = presentation_events(raw)
    assert text(view) == text([prefix, supplement]) + 'AFTER\n'
    assert [e.model_dump_json() for e in raw] == before
    assert text([e for e in view if not e.host_publication]) == text([final])
    spans = presentation_events(raw, spans=True)
    assert spans[0]['parts'][1]['end_utf16'] == len('PLAN\U0001f916\n'.encode('utf-16-le')) // 2
    assert [row['event_id'] for row in spans] == [final.id, supplement.id, final.id]


@pytest.mark.parametrize('field,value', [('after_source_chars', 999), ('after_source_chars', -1),
    ('source_prefix_sha256', '0' * 64), ('response_sequence', 8), ('invocation_id', 'other')])
def test_bad_display_anchor_never_loses_either_source(field, value):
    _, _, supplement, final = anchored_events()
    supplement.host_publication[field] = value
    assert presentation_events([supplement, final]) == [supplement, final]


def test_error_and_nontext_parts_retained_once_in_display_view():
    from soulbot.events import FunctionCall
    _, _, supplement, final = anchored_events()
    final.content.parts.append(Part(function_call=FunctionCall(name='retained', args={})))
    final.error_message = 'original-error'
    view = presentation_events([supplement, final])
    assert sum(e.error_message == 'original-error' for e in view) == 1
    assert sum(p.function_call is not None for e in view for p in getattr(e.content, 'parts', ()) or ()) == 1


def test_readonly_callback_views_can_be_projected_without_mutation():
    from soulbot.agents.readonly_context import _freeze
    _, prefix, supplement, final = anchored_events()
    source = [_freeze(e) for e in [supplement, final]]
    assert text(presentation_events(source)) == text([prefix, supplement]) + 'AFTER\n'


def test_history_api_keeps_raw_events_and_adds_only_small_source_spans():
    import json
    from soulbot.server.routes.sessions import _session_detail
    _, _, supplement, final = anchored_events()
    session = SimpleNamespace(id='session', app_name='app', user_id='u', agent_name='Agent', last_agent='Agent',
        title='fixture', created_at=1, last_update_time=2, state={}, events=[supplement, final])
    before = [json.loads(e.model_dump_json()) for e in session.events]
    detail = _session_detail(session)
    assert detail['events'] == before and 'presentation_events' not in detail
    assert [row['event_id'] for row in detail['presentation_order']] == [final.id, supplement.id, final.id]
    assert 'canonical block' not in json.dumps(detail['presentation_order'])
    session.events = [final]
    assert 'presentation_order' not in _session_detail(session)
