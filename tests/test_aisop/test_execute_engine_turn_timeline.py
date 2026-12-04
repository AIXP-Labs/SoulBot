"""04 series doc 59: A4 content-free tool labels on activity events; C per-turn timelines in the engine cache lifecycle."""
from __future__ import annotations

import importlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from soulbot.engine_hooks import _ENGINE_DIRS, record_turn_timeline
from soulbot.models.acp_llm import _sanitize_acp_activity
from soulbot.runners.runner import _new_turn_tally, _tally_event

LIVE_TOOLS = Path(__file__).resolve().parents[2] / "examples" / "simple" / "Soul_Agent" / "soulrun_aiap" / "python_tools"


def test_tool_activity_carries_a_content_free_label():
    a = _sanitize_acp_activity({"sessionUpdate": "tool_call", "kind": "execute",
                                "title": "python D:/x/soulrun_aiap/python_tools/node_commit.py --cache-dir D:/x/.execution_cache/24 --node Start --payload-stdin <<'EOF' {secret}"})
    assert a is not None and a.kind == "tool" and a.label == "node_commit"
    b = _sanitize_acp_activity({"sessionUpdate": "tool_call_update", "title": "python tool_dirs\\cast_hexagram.py --seed x", "kind": "execute"})
    assert b is not None and b.label == "cast_hexagram"
    c = _sanitize_acp_activity({"sessionUpdate": "tool_call", "title": "cat secret.txt", "kind": "read"})
    assert c is not None and c.label == "read" and "secret" not in json.dumps(c.model_dump())
    d = _sanitize_acp_activity({"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "…"}})
    assert d is not None and d.kind == "reasoning" and d.label is None
    e = _sanitize_acp_activity({"sessionUpdate": "tool_call", "kind": "Bad Kind!"})
    assert e is not None and e.label is None


def _ev(ts, *, parts=(), activity=None, partial=True):
    return SimpleNamespace(timestamp=ts, partial=partial, activity=activity,
                           content=SimpleNamespace(parts=[SimpleNamespace(text=t, thought=th) for t, th in parts]))


def test_turn_tally_merges_consecutive_chunks_into_phases_and_counts_tool_calls():
    tally = _new_turn_tally(3)
    _tally_event(tally, _ev(10.0, parts=[("思", True)]))
    _tally_event(tally, _ev(11.0, parts=[("考", True)]))
    _tally_event(tally, _ev(12.0, activity=SimpleNamespace(kind="tool", update_type="tool_call", label="next_node")))
    _tally_event(tally, _ev(13.0, activity=SimpleNamespace(kind="tool", update_type="tool_call_update", label="next_node")))
    ref = "⟦engine:1/plan.txt⟧"
    _tally_event(tally, _ev(14.0, parts=[(ref, False)]))
    _tally_event(tally, _ev(15.0, parts=[("思考", True), (ref, False)], partial=False))   # the final event replays: not counted twice
    assert [(p["kind"], p["chars"], p["label"]) for p in tally["phases"]] == [("thought", 2, None), ("tool", 0, "next_node"), ("text", len(ref), None)]
    assert tally["phases"][0]["start"] == 10.0 and tally["phases"][0]["end"] == 11.0 and tally["phases"][1]["end"] == 13.0
    assert tally["thought_chars"] == 2 and tally["text_chars"] == len(ref) and tally["tool_calls"] == 1
    _tally_event(None, _ev(1.0))   # no tally for the session: ignored
    _tally_event(tally, SimpleNamespace())   # a shapeless event never raises


def test_record_turn_timeline_appends_to_the_session_cache_lifecycle(tmp_path: Path):
    if str(LIVE_TOOLS) not in sys.path:
        sys.path.insert(0, str(LIVE_TOOLS))
    importlib.import_module("prepare_cache")
    engine = tmp_path / "soulrun_aiap"
    (engine / "python_tools").mkdir(parents=True)
    _ENGINE_DIRS["tl_agent"] = engine
    now = time.time()
    def iso(t):
        return datetime.fromtimestamp(t, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    for name, session, updated in (("7", "sess-1", now - 5), ("8", "sess-2", now - 3), ("6", "sess-old", now - 7200)):
        cache = engine / ".execution_cache" / name
        cache.mkdir(parents=True)
        (cache / "_index.json").write_text(json.dumps({"session_id": session, "run_state": "COMPLETED", "updated_at": iso(updated)}), encoding="utf-8")
    tally = {"turn": 2, "started_at": now - 40, "ended_at": now, "phases": [{"kind": "tool", "start": now - 30, "end": now - 29, "chars": 0, "label": "next_node"}],
             "thought_chars": 12, "text_chars": 40, "tool_calls": 1}
    assert record_turn_timeline("tl_agent", "sess-1", tally) == engine / ".execution_cache" / "7"
    lifecycle = json.loads((engine / ".execution_cache" / "7" / "_host_lifecycle.json").read_text(encoding="utf-8"))
    assert lifecycle["turns"] == [tally]
    # the same turn again (a recovery re-run) replaces its record; a later turn is appended
    record_turn_timeline("tl_agent", "sess-1", dict(tally, tool_calls=2))
    record_turn_timeline("tl_agent", "sess-1", dict(tally, turn=3))
    lifecycle = json.loads((engine / ".execution_cache" / "7" / "_host_lifecycle.json").read_text(encoding="utf-8"))
    assert [t["turn"] for t in lifecycle["turns"]] == [2, 3] and lifecycle["turns"][0]["tool_calls"] == 2
    # a cache that stopped changing long before the turn is left alone; unknown agents and sessions too
    assert record_turn_timeline("tl_agent", "sess-old", tally) is None
    assert not (engine / ".execution_cache" / "6" / "_host_lifecycle.json").exists()
    assert record_turn_timeline("nobody", "sess-1", tally) is None
    assert record_turn_timeline("tl_agent", "sess-none", tally) is None
