"""A node-commit boundary settles a received Explain, never ACP text or other fences."""
import json
from types import SimpleNamespace

import pytest

from soulbot import engine_hooks
from soulbot.runners.runner import _capture_streamed_reports, _new_turn_tally, _tally_event


def text(value, *, thought=False, partial=True):
    return SimpleNamespace(timestamp=1, partial=partial, activity=None,
                           content=SimpleNamespace(parts=[SimpleNamespace(text=value, thought=thought)]))


def tool(update_type='tool_call'):
    return SimpleNamespace(timestamp=2, activity=SimpleNamespace(kind='tool', update_type=update_type, label='node_commit'))


@pytest.fixture
def capture(monkeypatch):
    saved = []
    def write(agent, session, kind, node, body):
        saved.append((kind, node, body))
        return 'captured'
    monkeypatch.setattr(engine_hooks, 'write_host_text', write)
    tally = _new_turn_tally(1)
    def push(event):
        _tally_event(tally, event)
        _capture_streamed_reports('agent', 'session', tally)
    return tally, saved, push


def test_unclosed_explain_is_captured_before_commit_and_not_overwritten(capture):
    tally, saved, push = capture
    raw = ':::report Engine.execute-report\nReport\n:::explain Engine.execute-report\nExplanation.'
    push(text(raw))
    assert saved == [('report', 'Engine.execute-report', 'Report\n')]
    push(tool())
    assert saved[-1] == ('explain', 'Engine.execute-report', 'Explanation.\n')
    assert tally['visible'] == raw
    assert tally['host_text_recoveries'][0]['basis'] == 'observed_node_commit_boundary'
    push(tool())
    push(text('⟦engine:61/node.09.Engine.execute-report.v1.txt⟧\n\n:::answer Engine.final-answer\nAnswer\n:::'))
    assert [s for s in saved if s[0] == 'explain'] == [('explain', 'Engine.execute-report', 'Explanation.\n')]


def test_partial_chunks_and_thought_do_not_close_explain(capture):
    tally, saved, push = capture
    push(text(':::explain N\nFirst'))
    push(text(' not a closure', thought=True))
    push(tool('tool_call_update'))
    assert not saved
    push(text(' second'))
    assert not saved
    push(tool())
    assert saved == [('explain', 'N', 'First second\n')]
    assert 'not a closure' not in tally['visible']


@pytest.mark.parametrize('kind', ['report', 'answer', 'message', 'gate'])
def test_other_open_fences_are_not_implicitly_accepted(capture, kind):
    _, saved, push = capture
    push(text(f':::{kind} N\nIncomplete'))
    push(tool())
    assert saved == []


def test_closed_explain_and_replayed_final_event_are_unchanged(capture):
    tally, saved, push = capture
    raw = ':::explain N\nA\n\nB\n:::\n'
    push(text(raw))
    push(tool())
    push(text(raw, partial=False))
    assert saved == [('explain', 'N', 'A\n\nB\n')]
    assert not tally.get('host_text_recoveries')
    assert tally['visible'] == raw


def test_later_explain_for_another_node_remains_distinct(capture):
    _, saved, push = capture
    push(text(':::explain A\nOne'))
    push(tool())
    push(text('\n:::explain B\nTwo'))
    push(tool())
    assert saved == [('explain', 'A', 'One\n'), ('explain', 'B', 'Two\n')]


def test_direct_function_call_also_marks_boundary(capture):
    _, saved, push = capture
    push(text(':::explain N\nDone'))
    event = SimpleNamespace(timestamp=2, partial=True, activity=None, content=SimpleNamespace(parts=[
        SimpleNamespace(text=None, thought=False, function_call={'name': 'node_commit'})]))
    push(event)
    assert saved == [('explain', 'N', 'Done\n')]


def test_business_tool_during_explain_does_not_truncate_it(capture):
    _, saved, push = capture
    push(text(':::explain N\nBefore calculation.'))
    event = tool()
    event.activity.label = 'execute'
    push(event)
    assert not saved
    push(text('\nAfter calculation.'))
    push(tool())
    assert saved == [('explain','N','Before calculation.\nAfter calculation.\n')]


def test_real_host_file_and_lifecycle_recovery_keep_received_bytes(tmp_path, monkeypatch):
    from soulbot.runners.runner import _flush_turn_tally
    engine = tmp_path / 'soulrun_aiap'
    cache = engine / '.execution_cache' / '9'
    cache.mkdir(parents=True)
    (cache / '_index.json').write_text(json.dumps(dict(session_id='session', run_state='RUNNING',
        updated_at='2026-09-14T10:00:00.000Z')), encoding='utf-8')
    monkeypatch.setitem(engine_hooks._ENGINE_DIRS, 'boundary_agent', engine)
    timeline = []
    monkeypatch.setattr(engine_hooks, 'record_turn_timeline', lambda a,s,t: timeline.append(dict(t)))
    tally = _new_turn_tally(1)
    raw = ':::explain A\nAlready received.\n\nKeep paragraphs.'
    _tally_event(tally, text(raw))
    _capture_streamed_reports('boundary_agent','session',tally)
    path = engine/'.execution_cache/9/_host_explain.A.txt'
    assert not path.exists()
    _tally_event(tally, tool())
    _capture_streamed_reports('boundary_agent','session',tally)
    assert path.read_text(encoding='utf-8') == 'Already received.\n\nKeep paragraphs.\n'
    assert tally['visible'] == raw
    _flush_turn_tally('boundary_agent','session',tally)
    assert timeline[0]['host_text_recoveries'][0]['node'] == 'A'
    assert 'text_boundaries' not in timeline[0] and 'visible' not in timeline[0]
