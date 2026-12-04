"""alpha.44 (04 series doc 84/85; user 「所有内容改为真流式」): every text the model writes for the human streams as a fence -
`:::message` (Node Message), `:::report` (Report), `:::explain` (Explain), `:::answer` (Router.report's business lead) - and the
host hands each complete fence to the engine as _host_<kind>.<node>.txt beside the session's cache; bus copies drop every fence;
the agent bootstrap advertises the fences it captures to prepare_execution_context(host_fences=...).

(The doc 62 A5 test file `test_execute_engine_streamed_report.py` matches the root conftest's v6 ignore pattern and only runs
when named explicitly; this file is collected by the root suite.)"""
from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

from soulbot.engine_hooks import _ENGINE_DIRS, HOST_FENCES, host_report_name, host_text_name, write_host_text
from soulbot.runners.runner import _FENCE_KINDS, _capture_streamed_reports, _new_turn_tally, _strip_report_fences, _tally_event
from tests.engine_root import engine_root

ROOT = Path(__file__).resolve().parents[2]


def _ev(ts, text, partial=True):
    return SimpleNamespace(timestamp=ts, partial=partial, activity=None, content=SimpleNamespace(parts=[SimpleNamespace(text=text, thought=False)]))


def _engine(tmp_path: Path, session: str) -> Path:
    engine = tmp_path / "soulrun_aiap"
    cache = engine / ".execution_cache" / "9"
    cache.mkdir(parents=True)
    (cache / "_index.json").write_text(json.dumps({"session_id": session, "run_state": "RUNNING", "updated_at": "2026-09-14T10:00:00.000Z"}), encoding="utf-8")
    return engine


def test_fence_kinds_and_file_names_match_the_engine():
    assert HOST_FENCES == _FENCE_KINDS == ("report", "message", "explain", "answer", "gate")   # alpha.45
    core = (engine_root() / "python_tools/lib/engine_core.py").read_text(encoding="utf-8")   # docs/05SoulRun 80 C3
    assert re.search(r'^HOST_FENCES = \("report", "message", "explain", "answer", "gate"\)', core, re.M)
    assert host_text_name("message", "Plan/helper.H2") == "_host_message.helper.H2.txt"
    assert host_text_name("answer", "Router.report") == "_host_answer.Router.report.txt"
    assert host_text_name("explain", "a b/c:d") == "_host_explain.c_d.txt"
    assert host_report_name("Start") == host_text_name("report", "Start") == "_host_report.Start.txt"


def test_message_explain_and_answer_fences_land_as_their_own_files(tmp_path: Path):
    engine = _engine(tmp_path, "sess-c")
    _ENGINE_DIRS["sr_agent_c"] = engine
    tally = _new_turn_tally(1)
    chunks = [":::message Start\n💡 下一步建议\n\n1. 查看基本面\n:::\n", ":::report Start\n**输入已确认。**\n", "\n| a | 1 |\n:::\n:::explain Start\n本节点确认输入。\n:::\n",
              "\n:::report Router.report\n执行报告。\n:::\n:::answer Router.report\n结论先行。\n:::\n"]
    for i, c in enumerate(chunks):
        _tally_event(tally, _ev(10.0 + i, c))
        _capture_streamed_reports("sr_agent_c", "sess-c", tally)
    cache = engine / ".execution_cache" / "9"
    assert (cache / "_host_message.Start.txt").read_text(encoding="utf-8") == "💡 下一步建议\n\n1. 查看基本面\n"
    assert (cache / "_host_report.Start.txt").read_text(encoding="utf-8") == "**输入已确认。**\n\n| a | 1 |\n"
    assert (cache / "_host_explain.Start.txt").read_text(encoding="utf-8") == "本节点确认输入。\n"
    assert (cache / "_host_report.Router.report.txt").read_text(encoding="utf-8") == "执行报告。\n"
    assert (cache / "_host_answer.Router.report.txt").read_text(encoding="utf-8") == "结论先行。\n"
    assert [k.split("#")[0] for k in tally["reports_written"]] == ["message:Start", "report:Start", "explain:Start", "report:Router.report", "answer:Router.report"]
    # an unknown kind is never written; the generic writer refuses it
    assert write_host_text("sr_agent_c", "sess-c", "thought", "Start", "x") is None
    assert not (cache / "_host_thought.Start.txt").exists()


def test_gate_fence_lands_as_its_own_file(tmp_path: Path):
    engine = _engine(tmp_path, "sess-g")
    _ENGINE_DIRS["sr_agent_g"] = engine
    tally = _new_turn_tally(1)
    _tally_event(tally, _ev(1.0, ":::gate CastHexagram\n今天已为同一问题起过卦，要重新起卦吗？\n\n· 说明: 24 小时内同题重复占卜的守卫。\n· 建议: 建议沿用今日卦象。\n· 请回复编号。\n:::\n"))
    _capture_streamed_reports("sr_agent_g", "sess-g", tally)
    text = (engine / ".execution_cache" / "9" / "_host_gate.CastHexagram.txt").read_text(encoding="utf-8")
    assert text.startswith("今天已为同一问题起过卦") and "· 说明: 24 小时内同题重复占卜的守卫。" in text and text.endswith("· 请回复编号。\n")
    assert tally["reports_written"] == ["gate:CastHexagram#0"]
    assert _strip_report_fences(":::gate X\n问题\n· 说明: a\n· 建议: b\n· c\n:::\n后文") == "\n后文"


def test_bus_copies_drop_every_fence_kind():
    text = "前言。\n:::message NLU\n消息。\n:::\n:::report NLU\n报告。\n:::\n:::explain NLU\n解释。\n:::\n\n⟦engine:9/node.04.NLU.v1.txt⟧\n"
    assert _strip_report_fences(text) == "前言。\n\n\n\n\n⟦engine:9/node.04.NLU.v1.txt⟧\n"
    assert _strip_report_fences(":::answer Router.report\n导语。\n:::⟦engine:9/final_answer.txt⟧\n") == "⟦engine:9/final_answer.txt⟧\n"
    assert _strip_report_fences("plain :: text") == "plain :: text"


def test_agent_bootstraps_advertise_the_host_fences():
    for rel in ("examples/simple/Soul_Agent/agent.py", "src/soulbot/templates/basic/agent.py"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        assert "from soulbot.engine_hooks import HOST_FENCES as _HOST_FENCES" in src, rel
        assert "host_fences=_HOST_FENCES" in src, rel
