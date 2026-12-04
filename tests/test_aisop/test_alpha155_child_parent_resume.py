"""Retained SDK Agent parent is not silently guessed from a single active child."""
import copy
from tests.test_aisop.test_alpha155_child_request_bridge import bound,child


def resumed(monkeypatch):
    obj,seen,core=bound(monkeypatch)
    obj.native_calls.pop('agent-call')
    obj.native_calls['send-call']=dict(cache=__import__('pathlib').Path('cache/1'),ticket='resume-ticket',
        name='SendMessage',prompt='new-bootstrap',child='same-child')
    def resolve(cache,ticket,**kw):
        assert kw['parent_session_id']=='parent'
        if kw['parent_tool_call_id']!='send-call' or kw['native_parent_tool_call_id']!='agent-call':
            raise ValueError('UNBOUND')
        return dict(status='RESUMED_PARENT_BOUND')
    core.resolve_parent=resolve
    return obj,seen,core


def test_retained_parent_pending_and_result_keep_original_sdk_values(monkeypatch):
    obj,seen,_=resumed(monkeypatch)
    event=child(status='pending',rawInput={'file_path':'D:/own.json'})
    before=copy.deepcopy(event)
    obj.note(event)
    assert event==before and seen[-1][0]=='request'
    args=seen[-1][2]
    assert args['parent_tool_call_id']=='send-call' and args['native_parent_tool_call_id']=='agent-call'
    obj.native_calls.clear()
    end=child(kind='tool_call_update',status='completed')
    original=copy.deepcopy(end)
    obj.note(end)
    assert end==original and seen[-1][0]=='closed' and not obj.native_child_calls


def test_unknown_parent_or_missing_sdk_proof_is_not_one_active_call_guess(monkeypatch):
    obj,seen,core=resumed(monkeypatch)
    obj.note(child(parent='foreign',status='pending',rawInput={}))
    assert [r[0] for r in seen]==['start']
    del core.resolve_parent
    obj.note(child(status='pending',rawInput={}))
    assert [r[0] for r in seen]==['start']


def test_conflicting_two_candidate_starts_do_not_pick_first(monkeypatch):
    obj,seen,core=resumed(monkeypatch)
    obj.native_calls['second']=dict(obj.native_calls['send-call'])
    core.resolve_parent=lambda *a,**kw:dict(status='RESUMED_PARENT_BOUND')
    obj.note(child(status='pending',rawInput={}))
    assert [r[0] for r in seen]==['start']


def test_terminal_changed_original_parent_does_not_close(monkeypatch):
    obj,seen,_=resumed(monkeypatch)
    obj.note(child(status='pending',rawInput={}))
    obj.note(child(kind='tool_call_update',parent='other',status='completed'))
    assert [r[0] for r in seen]==['start','request']
