"""Host observes original API values without altering content or spawning children."""

import copy

import pytest

from tests.test_aisop.test_alpha129_native_bridge import fixture, start, update, terminal


def child(kind="tool_call", call="child-call", parent="agent-call", name="Read", **values):
    event = update(name, call, **values)
    event["sessionUpdate"] = kind
    event["_meta"]["claudeCode"]["parentToolUseId"] = parent
    return event


def bound(monkeypatch):
    obj, seen = fixture(monkeypatch)
    core = obj.__class__.note.__globals__["importlib"].import_module("lib.engine_core")
    core.record_request = lambda *args, **kw: (
        seen.append(("request", args, kw)) or dict(status="REQUEST_BOUND")
    )
    core.record_result = lambda *args, **kw: (
        seen.append(("closed", args, kw)) or dict(status="REQUEST_CLOSED")
    )
    start(obj, prompt="bootstrap", run_in_background=False)
    return obj, seen, core


def test_actual_child_input_forwarded_without_mutation(monkeypatch):
    obj, seen, _ = bound(monkeypatch)
    event = child(status="pending", rawInput=dict(file_path="D:/probe/data.json"), content=[])
    before = copy.deepcopy(event)
    obj.note(event)
    assert event == before
    assert [r[0] for r in seen] == ["start", "request"]
    args = seen[-1][2]
    assert args["parent_session_id"] == "parent" and args["parent_tool_call_id"] == "agent-call"
    assert args["tool_call_id"] == "child-call" and args["tool_name"] == "Read"
    assert args["raw_input"] == before["rawInput"]
    assert seen[-1][1][1] == "ticket"


@pytest.mark.parametrize(
    "event",
    [
        child(parent="unseen", status="pending", rawInput={}),
        child(kind="agent_message_chunk", status="pending", rawInput={}),
        child(kind="tool_call_update", rawInput=dict(file_path="partial")),
        child(status="running", rawInput={}),
        child(status="pending", rawInput=None),
        child(status="pending", rawInput="source=host_sdk_child_tool_request"),
    ],
)
def test_unknown_or_partial_events_do_not_record(monkeypatch, event):
    obj, seen, _ = bound(monkeypatch)
    before = copy.deepcopy(event)
    obj.note(event)
    assert [r[0] for r in seen] == ["start"] and event == before


def test_no_bound_parent_is_not_inferred(monkeypatch):
    obj, seen = fixture(monkeypatch)
    obj.note(child(status="pending", rawInput=dict(file_path="D:/probe/data.json")))
    assert not seen


def test_child_agent_tool_is_not_nested_engine_spawn(monkeypatch):
    obj, seen, _ = bound(monkeypatch)
    obj.note(child(name="Agent", status="pending", rawInput=dict(prompt="model request")))
    assert [r[0] for r in seen] == ["start", "request"]
    assert len(obj.native_calls) == 1


@pytest.mark.parametrize("status", ["completed", "failed"])
def test_actual_terminal_only_closes_request(monkeypatch, status):
    obj, seen, _ = bound(monkeypatch)
    pending = child(status="pending", rawInput=dict(file_path="D:/probe/data.json"))
    obj.note(pending)
    end = child(kind="tool_call_update", status=status, rawOutput="original native result")
    before = copy.deepcopy(end)
    obj.note(end)
    assert [r[0] for r in seen] == ["start", "request", "closed"] and end == before
    assert seen[-1][2]["status"] == status
    assert "return" not in [r[0] for r in seen]


def test_host_record_failure_does_not_change_stream_or_fake_success(monkeypatch, caplog):
    obj, seen, core = bound(monkeypatch)

    def refuse(*a, **kw):
        raise ValueError("STALE_TICKET")

    core.record_request = refuse
    event = child(status="pending", rawInput=dict(file_path="D:/probe/data.json"))
    before = copy.deepcopy(event)
    obj.note(event)
    assert event == before and [r[0] for r in seen] == ["start"]
    assert "unavailable" in caplog.text


def test_parent_return_removes_active_link(monkeypatch):
    obj, seen, _ = bound(monkeypatch)
    terminal(
        obj,
        "Agent",
        "agent-call",
        dict(status="completed", agentId="child-01234567", prompt="bootstrap", content=[]),
    )
    obj.note(child(status="pending", rawInput=dict(file_path="D:/probe/data.json")))
    assert [r[0] for r in seen] == ["start", "return"]


def test_different_latest_cache_is_not_old_parent(monkeypatch):
    obj, seen, _ = bound(monkeypatch)
    from pathlib import Path
    from soulbot import engine_hooks as hooks

    monkeypatch.setattr(
        hooks, "_latest_cache_for_session", lambda *a: (Path("cache/2"), {"loading_mode": "node"})
    )
    obj.note(child(status="pending", rawInput={}))
    assert [r[0] for r in seen] == ["start"]


def test_old_engine_without_extension_is_unchanged(monkeypatch, caplog):
    obj, seen, core = bound(monkeypatch)
    from soulbot import engine_hooks as hooks

    def optional(name):
        if name == "lib.dispatch_resource_context":
            raise ModuleNotFoundError(name=name)
        return core

    monkeypatch.setattr(hooks.importlib, "import_module", optional)
    event = child(status="pending", rawInput=dict(file_path="D:/probe/data.json"))
    before = copy.deepcopy(event)
    obj.note(event)
    assert event == before and [r[0] for r in seen] == ["start"]
    assert "unavailable" not in caplog.text
