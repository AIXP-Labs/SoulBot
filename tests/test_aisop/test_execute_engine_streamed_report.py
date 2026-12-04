"""04 series doc 62 A5: streamed Report fences are handed to the engine cache; bus copies drop them."""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

from soulbot.engine_hooks import _ENGINE_DIRS, host_report_name, write_host_report
from soulbot.runners.runner import _capture_streamed_reports, _new_turn_tally, _strip_report_fences, _tally_event


def _ev(ts, text, partial=True):
    return SimpleNamespace(timestamp=ts, partial=partial, activity=None, content=SimpleNamespace(parts=[SimpleNamespace(text=text, thought=False)]))


def _engine(tmp_path: Path, session: str) -> Path:
    engine = tmp_path / "soulrun_aiap"
    cache = engine / ".execution_cache" / "9"
    cache.mkdir(parents=True)
    (cache / "_index.json").write_text(json.dumps({"session_id": session, "run_state": "RUNNING", "updated_at": "2026-09-11T10:00:00.000Z"}), encoding="utf-8")
    return engine


def test_file_name_rule_matches_the_engine():
    assert host_report_name("Router.match") == "_host_report.Router.match.txt"
    assert host_report_name("Plan/helper.H2") == "_host_report.helper.H2.txt"
    assert host_report_name("a b/c:d") == "_host_report.c_d.txt"


def test_a_complete_fence_is_written_once_beside_the_session_cache(tmp_path: Path):
    engine = _engine(tmp_path, "sess-a")
    _ENGINE_DIRS["sr_agent"] = engine
    tally = _new_turn_tally(1)
    chunks = ["已读取入口。\n:::report Start\n", "输入校验全项通过。\n\n**逐项**\n- (A) 通过", "\n:::\n继续。"]
    for i, c in enumerate(chunks):
        _tally_event(tally, _ev(10.0 + i, c))
        _capture_streamed_reports("sr_agent", "sess-a", tally)
    path = engine / ".execution_cache" / "9" / "_host_report.Start.txt"
    assert path.read_text(encoding="utf-8") == "输入校验全项通过。\n\n**逐项**\n- (A) 通过\n"
    assert tally["reports_written"] == ["report:Start#7"]   # alpha.44: the key names the fence kind
    before = path.stat().st_mtime_ns
    time.sleep(0.01)
    _capture_streamed_reports("sr_agent", "sess-a", tally)   # already handed over: not rewritten
    assert path.stat().st_mtime_ns == before
    # a second fence in the same turn (the final answer) lands as its own file
    _tally_event(tally, _ev(20.0, "\n:::report Router.summary\n最终答案正文。\n:::\n"))
    _capture_streamed_reports("sr_agent", "sess-a", tally)
    assert (engine / ".execution_cache" / "9" / "_host_report.Router.summary.txt").read_text(encoding="utf-8") == "最终答案正文。\n"
    # unknown agent / no session cache: nothing written, nothing raised
    _capture_streamed_reports("nobody", "sess-a", tally)
    assert write_host_report("sr_agent", "sess-none", "X", "text") is None
    assert write_host_report("sr_agent", "sess-a", "X", "   ") is None


def test_a_closer_glued_to_ascii_text_closes_and_the_next_report_is_captured(tmp_path: Path):
    """doc 145: v7-08 cache/1 - `:::TraceBatch1 步骤繁多` after an Explain kept that fence open and swallowed the next node's Report."""
    engine = _engine(tmp_path, "sess-c")
    _ENGINE_DIRS["sr_agent_c"] = engine
    tally = _new_turn_tally(1)
    text = (":::report Mod/sim.ModeGate\n路由完成。\n:::\n\n:::explain Mod/sim.ModeGate\n解释正文。\n:::TraceBatch1 步骤繁多。先读完余下步骤。\n\n"
            ":::report Mod/sim.TraceBatch1\n追踪完成 26/26。\n:::\n\n:::explain Mod/sim.TraceBatch1\n追踪解释。\n:::\n")
    for i in range(0, len(text), 7):   # streamed in small chunks, capture attempted after every chunk like the runner does
        _tally_event(tally, _ev(1.0 + i, text[i:i + 7]))
        _capture_streamed_reports("sr_agent_c", "sess-c", tally)
    cache = engine / ".execution_cache" / "9"
    assert (cache / "_host_explain.sim.ModeGate.txt").read_text(encoding="utf-8") == "解释正文。\n"
    assert (cache / "_host_report.sim.TraceBatch1.txt").read_text(encoding="utf-8") == "追踪完成 26/26。\n"
    assert (cache / "_host_explain.sim.TraceBatch1.txt").read_text(encoding="utf-8") == "追踪解释。\n"
    assert _strip_report_fences(text).strip() == "TraceBatch1 步骤繁多。先读完余下步骤。"


def test_a_new_opener_ends_the_fence_before_it(tmp_path: Path):
    """doc 145: the model opens `:::explain` without closing `:::report` first - both texts are still captured separately."""
    engine = _engine(tmp_path, "sess-d")
    _ENGINE_DIRS["sr_agent_d"] = engine
    tally = _new_turn_tally(1)
    _tally_event(tally, _ev(1.0, ":::report A\n正文一\n:::explain A\n解释一\n:::\n"))
    _capture_streamed_reports("sr_agent_d", "sess-d", tally)
    cache = engine / ".execution_cache" / "9"
    assert (cache / "_host_report.A.txt").read_text(encoding="utf-8") == "正文一\n"
    assert (cache / "_host_explain.A.txt").read_text(encoding="utf-8") == "解释一\n"


def test_an_unclosed_fence_waits_and_bus_copies_drop_fences(tmp_path: Path):
    engine = _engine(tmp_path, "sess-b")
    _ENGINE_DIRS["sr_agent_b"] = engine
    tally = _new_turn_tally(2)
    _tally_event(tally, _ev(1.0, ":::report NLU\n还在写"))
    _capture_streamed_reports("sr_agent_b", "sess-b", tally)
    assert not (engine / ".execution_cache" / "9" / "_host_report.NLU.txt").exists()
    text = "前言。\n:::report NLU\n报告正文。\n:::\n\n⟦engine:9/node.04.NLU.v1.txt⟧\n"
    assert _strip_report_fences(text) == "前言。\n\n\n⟦engine:9/node.04.NLU.v1.txt⟧\n"
    assert _strip_report_fences("plain") == "plain"
    # cache/28: the opener glued to the previous reference line is a fence too
    glued_open = _new_turn_tally(3)
    _tally_event(glued_open, _ev(3.0, "⟦engine:9/node.01.X.v1.txt⟧:::report Router.cache-setup\n目标程序已加载。\n:::\n"))
    _capture_streamed_reports("sr_agent_b", "sess-b", glued_open)
    assert (engine / ".execution_cache" / "9" / "_host_report.Router.cache-setup.txt").read_text(encoding="utf-8") == "目标程序已加载。\n"
    # production cache/28: the closer glued to the next text still closes the fence
    _tally_event(tally, _ev(2.0, "报告正文。\n:::⟦engine:9/node.04.NLU.v1.txt⟧\n"))
    _capture_streamed_reports("sr_agent_b", "sess-b", tally)
    assert (engine / ".execution_cache" / "9" / "_host_report.NLU.txt").read_text(encoding="utf-8") == "还在写报告正文。\n"   # chunks join as streamed
    assert _strip_report_fences(":::report X\n正文\n:::⟦engine:9/node.01.X.v1.txt⟧\n") == "⟦engine:9/node.01.X.v1.txt⟧\n"
