"""alpha.104 (04 series doc 255 final_plan / doc 256 H1-H3): the host half of "Stop is stop execution, resumable", against the real engine.

- engine_hooks.build_engine_cancel_callback marks the session's LATEST engine run stopped instead of terminating it (a Stop pressed
  before the bootstrap lands on the previous turn's cache; a terminal latest cache is left alone and an older run is never touched);
  the legacy D1 callback is kept for an engine without lib.stop_flow.
- agent.py (a SoulRun entry, docs/05SoulRun 80 C2) passes human_turn / host_turn_id / origin_type to soulrun(...); the stop blocks and
  the text-only assertion are SoulRun's and tested there.
- the after-agent callback stamps the stop question's delivery (menu verbatim or its reference line).
The engine-backed cases skip without lib.stop_flow (an alpha.103 engine); run with SOULBOT_ENGINE_TEST_DIR pointing at the stage
(doc 256 §8.3 skip policy). The file is named test_v7_* because tests/conftest.py ignores every test_aisop/test_execute_engine_*.py
except the host contract while the live engine is v7.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from soulbot import engine_hooks
from tests import thin_entry
from tests.test_aisop.test_execute_engine_v7_host_contract import (  # noqa: F401 - fixture re-export
    _drive_running, _drive_to_gate, _index, _payload, _sha, agent_dir as agent_dir, engine as engine)

ROOT = Path(__file__).resolve().parents[2]
NEW_TASK_REPLY = "帮我做一个新的分析报告，换个题目"


@pytest.fixture(scope="module")
def stop_engine(engine):
    """the alpha.104 engine modules; the engine fixture put the engine's python_tools on sys.path first"""
    pytest.importorskip("lib.stop_flow")
    from lib import stop_flow, stop_state
    return SimpleNamespace(prepare=engine.prepare, core=engine.core, checkpoint=engine.checkpoint, stop_flow=stop_flow, stop_state=stop_state)


def _prepare(stop_engine, eng: Path, message: str, session: str, **kw) -> dict:
    return stop_engine.prepare.prepare_execution_context(message, engine_aiap_dir=eng, session_id=session, origin_channel="web", user_id="u1", **kw)


def _lifecycle(cache_dir: Path) -> dict:
    return json.loads((cache_dir / "_host_lifecycle.json").read_text(encoding="utf-8"))


def _anomalies(cache_dir: Path, code: str) -> list[dict]:
    return [a for a in _index(cache_dir)["anomalies_summary"] if a["code"] == code]


# --- H1: the cancel callback -----------------------------------------------------------------------------------------------------


def test_incident_replay_through_the_cancel_callback(stop_engine, agent_dir):
    """The incident of 2026-09-25 (cache 38 -> 39) on the host path: gate answered "1", Stop, "1" again continues the SAME run."""
    eng = agent_dir / "soulrun_aiap"
    cache_dir = Path(_prepare(stop_engine, eng, "请做 mini", "s1")["cache_dir"])
    assert _drive_to_gate(stop_engine.core, cache_dir)["status"] == "WAITING_USER"
    answered = _prepare(stop_engine, eng, "1", "s1", host_turn_id="inv-1")
    assert answered["gate_answer"]["status"] == "ANSWERED" and _index(cache_dir)["run_state"] == "RUNNING"
    index_sha = _sha(cache_dir / "_index.json")
    outcome = engine_hooks.build_engine_cancel_callback(eng)(session_id="s1", run_id="run-1", error_code="RUN_CANCELLED")
    assert outcome["action"] == "STOPPED" and outcome["run_state"] == "RUNNING" and outcome["stop_id"] == "s-1" and outcome["rotate_provider_session"] is True
    assert _sha(cache_dir / "_index.json") == index_sha
    again = _prepare(stop_engine, eng, "1", "s1", host_turn_id="inv-2")
    assert again["cache_dir"] == str(cache_dir) and again["entry_mode"] == "stopped_continue" and again["stop_continue"] is True
    assert again["continued_by"] == "rule:repeat_recorded_answer" and again["recorded_choice_label"] == "保存" and again["human_note"] == "1"
    assert again["interrupted_reentry"] is True and again["recovery_reentry"] is True and again["stop_id"] == "s-1"
    served = stop_engine.core.serve(cache_dir)
    assert served["resume"]["kind"] == "same_occurrence" and served["input_authority"]["gate_answer"]["chosen_intent"] == "save"
    lifecycle = _lifecycle(cache_dir)
    assert lifecycle["stop"] is None and lifecycle["stops"][-1]["resolution"]["kind"] == "continue"
    assert lifecycle["stops"][-1]["resolution"]["by"] == "human" and lifecycle["stops"][-1]["resolution"]["rule"] == "rule:repeat_recorded_answer"
    assert len(_anomalies(cache_dir, "HUMAN_STOP_WAIT")) == 1 and _anomalies(cache_dir, "TRANSPORT_WAIT") == []
    assert not (eng / ".execution_cache" / "2").exists()


def test_stop_before_the_bootstrap_lands_on_the_waiting_cache(stop_engine, agent_dir):
    """The human typed a reply and pressed Stop before prepare ran: the mark lands on the previous turn's WAITING_USER cache."""
    eng = agent_dir / "soulrun_aiap"
    cache_dir = Path(_prepare(stop_engine, eng, "请做 mini", "s2")["cache_dir"])
    qid = _drive_to_gate(stop_engine.core, cache_dir)["gate"]["question_id"]
    outcome = engine_hooks.build_engine_cancel_callback(eng).on_stop_request(session_id="s2", run_id="run-2", error_code="RUN_CANCELLED")
    assert outcome["action"] == "STOPPED" and outcome["run_state"] == "WAITING_USER" and outcome["cache_dir"] == str(cache_dir) and outcome["phase"] == "request"
    stop = _lifecycle(cache_dir)["stop"]
    assert stop["run_state_at_stop"] == "WAITING_USER" and stop["gate_question_id"] == qid and stop["phase"] == "request" and stop["node"] == "Ask"
    index = _index(cache_dir)
    assert index["run_state"] == "WAITING_USER" and index["gate"]["state"] == "WAITING_USER" and [t["state"] for t in index["tickets"]] == ["READY"]


def test_stop_leaves_an_older_run_alone_when_the_latest_is_terminal(stop_engine, agent_dir):
    """The callback looks at the session's LATEST cache only: a terminal latest run is skipped and an older RUNNING cache of the same
    session is never marked (engine_hooks._latest_cache_for_session, doc 256 H1)."""
    eng = agent_dir / "soulrun_aiap"
    older = Path(_prepare(stop_engine, eng, "请做 mini", "s3")["cache_dir"])
    assert _drive_running(stop_engine.core, older)["node"]["name"] == "Ask"
    latest = Path(_prepare(stop_engine, eng, "hello", "s3-other")["cache_dir"])
    stop_engine.core.serve(latest)
    stop_engine.core.commit(latest, "Router.match", json.dumps(_payload("Router.match", output="no_match", done=("step1", "step2", "step3"),
                                                                        route={"package": "no_match", "rationale": "chat"})))
    stop_engine.core.serve(latest)
    fin = stop_engine.core.commit(latest, "DirectReply", json.dumps(_payload("DirectReply", output="direct_reply", user_summary="你好！", done=("step1", "step2"),
                                                                             semantics={"answer_details": {"coverage": []}}), ensure_ascii=False))
    assert fin["status"] == "COMMITTED" and fin["run_state"] == "COMPLETED", fin
    for name in ("_index.json", "_host_lifecycle.json"):   # the completed run now belongs to session s3 (plain JSON, as the host reads it)
        path = latest / name
        data = json.loads(path.read_text(encoding="utf-8"))
        data["session_id"] = "s3"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    older_index, older_life = _sha(older / "_index.json"), _sha(older / "_host_lifecycle.json")
    outcome = engine_hooks.build_engine_cancel_callback(eng)(session_id="s3", run_id="run-3", error_code="RUN_CANCELLED")
    assert outcome["action"] == "skipped" and outcome["reason"] == "run already terminal" and outcome["run_state"] == "COMPLETED"
    assert outcome["cache_dir"] == str(latest) and outcome["stop_id"] is None and outcome["rotate_provider_session"] is False
    assert _sha(older / "_index.json") == older_index and _sha(older / "_host_lifecycle.json") == older_life and _index(older)["run_state"] == "RUNNING"
    assert "stop" not in _lifecycle(older) and "stop" not in _lifecycle(latest)


def test_legacy_d1_callback_for_an_engine_without_stop_flow(engine, agent_dir, monkeypatch):
    """An alpha.103 engine has no lib.stop_flow: the D1 callback of doc 38 §3.1 is used verbatim (terminate, reconciled_*), and the run
    manager finds no pre-cancel mark (on_stop_request is None). Not guarded: it runs against either engine."""
    monkeypatch.setitem(sys.modules, "lib.stop_flow", None)   # importlib refuses a None entry with ModuleNotFoundError, like a missing module
    eng = agent_dir / "soulrun_aiap"
    ctx = engine.prepare.prepare_execution_context("请做 mini", engine_aiap_dir=eng, session_id="s9", origin_channel="web")
    cache_dir = Path(ctx["cache_dir"])
    _drive_running(engine.core, cache_dir)
    callback = engine_hooks.build_engine_cancel_callback(eng)
    assert callback.stop_capable is False and callback.on_stop_request is None
    outcome = callback(session_id="s9", run_id="run-9", error_code="RUN_CANCELLED")
    assert outcome["action"] == "TERMINATED" and outcome["run_state"] == "ABANDONED" and outcome["cache_dir"] == str(cache_dir)
    assert "rotate_provider_session" not in outcome
    index = _index(cache_dir)
    assert index["run_state"] == "ABANDONED" and index["run_termination"]["by"] == "host" and index["run_termination"]["reason"] == "RUN_CANCELLED"
    lifecycle = _lifecycle(cache_dir)
    assert lifecycle["reconciled_by"] == "host" and lifecycle["reconciled_run_id"] == "run-9" and lifecycle["reconciled_at"] and "stop" not in lifecycle
    assert callback(session_id="s9", run_id="run-9", error_code="RUN_CANCELLED")["action"] == "skipped"


# --- H3: agent.py --------------------------------------------------------------------------------------------------------------------
# docs/05SoulRun 80 C2: the agent template is a SoulRun entry, the same file as the example agent's. The blocks the older
# template rendered itself (the four stop blocks, the extended H3 blocks and the text-only assertion) are SoulRun's now, tested in SoulRun case by case against the
# samples recorded from that template (SoulRun tests/test_text.py, tests/soulbot_samples.json). What the entry still decides
# itself is tested here, with its soulrun call recorded (tests/thin_entry.py).


def test_agent_passes_the_turn_facts_to_soulrun():
    agent = thin_entry.load("stop_agent_template")
    calls = thin_entry.recording(agent)
    prompt = agent._router_instruction(thin_entry.context("inv-7", human_turn=True))
    assert calls[-1]["human_turn"] is True and calls[-1]["host_turn_id"] == "inv-7" and calls[-1]["origin_type"] is None
    assert calls[-1]["session_id"] == "sess-1" and calls[-1]["user_id"] == "u1" and calls[-1]["user_message"] == "继续"
    assert calls[-1]["soulrun_cache_dir"] == Path("D:/x/agent/.soulrun_cache") and calls[-1]["agent_dir"] == agent._AGENT_DIR
    doc=json.loads(prompt)
    assert doc[1]['content']['x_soulbot']['soulrun']=={'opening':thin_entry.SYSTEM_PROMPT,'blocks':list(thin_entry.BLOCKS)}
    agent._router_instruction(thin_entry.context("inv-8", {"type": "scheduled", "channel": "web", "user_id": "u1"}))   # schedule_service fires
    assert calls[-1]["human_turn"] is False and calls[-1]["host_turn_id"] == "inv-8" and calls[-1]["origin_type"] == "scheduled"
    agent._router_instruction(thin_entry.context("inv-9", {"type": "message", "channel": "web", "user_id": "u1"}))   # message_service deliveries
    assert calls[-1]["human_turn"] is False and calls[-1]["origin_type"] == "message"
    agent._router_instruction(thin_entry.context("inv-10", {"channel": "telegram", "origin_channel": "telegram", "user_id": "u1"}, human_turn=True))
    assert calls[-1]["human_turn"] is True and calls[-1]["origin_type"] is None and calls[-1]["channel"] == "telegram"


def test_a_question_soulrun_asks_before_any_run_keeps_the_text_only_instruction():
    agent = thin_entry.load("stop_agent_template_doubt")
    thin_entry.recording(agent, system_prompt=None)
    prompt = agent._router_instruction(thin_entry.context())
    doc=json.loads(prompt)
    assert doc[0]['content']['params']['host_mode']=='text_only'
    assert 'without running Engine or business tools' in prompt
    assert doc[1]['content']['x_soulbot']['soulrun']=={'opening':'','blocks':list(thin_entry.BLOCKS)}


# --- H1: the after-agent callback stamps the stop menu's delivery ---------------------------------------------------------------------


def _final_event(text: str, invocation_id: str = "inv") -> SimpleNamespace:
    part = SimpleNamespace(text=text, thought=False, function_call=None, function_response=None)
    return SimpleNamespace(author="Soul_Agent", partial=False, internal=False, synthetic=False, invocation_id=invocation_id,
                           timestamp=time.time() + 1, actions=None, content=SimpleNamespace(role="model", parts=[part]))


def _gated_run(stop_engine, eng: Path, session: str) -> tuple[Path, dict]:
    """mark -> judge -> the executor asks (three options): menu.stop-1.txt is on file, not yet delivered"""
    cache_dir = Path(_prepare(stop_engine, eng, "请做 mini", session)["cache_dir"])
    _drive_running(stop_engine.core, cache_dir)
    assert engine_hooks.build_engine_cancel_callback(eng)(session_id=session, run_id=f"run-{session}", error_code="RUN_CANCELLED")["action"] == "STOPPED"
    judge = _prepare(stop_engine, eng, NEW_TASK_REPLY, session, host_turn_id="inv-2")
    assert judge["entry_mode"] == "stopped_judge", judge
    gate = stop_engine.stop_flow.decide_stop(cache_dir, judge["stop_id"], judge["judge_id"], "ask", recommendation="new_task",
                                             explanation="像是一个新任务", advice="建议作为新任务开始", reason="内容与上一场无关")
    assert gate["status"] == "GATE" and gate["question_id"] == "stop-1", gate
    return cache_dir, gate


@pytest.mark.parametrize("basis", ["menu_verbatim", "menu_ref", "none"])
def test_after_agent_callback_stamps_the_stop_menu_delivery(stop_engine, agent_dir, basis):
    eng = agent_dir / "soulrun_aiap"
    cache_dir, gate = _gated_run(stop_engine, eng, "s1")
    menu = (cache_dir / "_public" / "menu.stop-1.txt").read_text(encoding="utf-8")
    text = {"menu_verbatim": "好的。\n\n" + menu + "\n", "menu_ref": "好的。\n" + gate["public_block_ref"] + "\n", "none": "我先停在这里。"}[basis]
    before = stop_engine.stop_state.stop_status(cache_dir)
    assert before["open"] and before["state"] == "GATED" and before["gate"]["delivered_at"] is None and before["gate_delivered"] is False
    callback = engine_hooks.build_engine_after_agent_callback(eng, "Soul_Agent")
    callback(SimpleNamespace(session=SimpleNamespace(id="s1", events=[_final_event(text)]), invocation_id="inv", state={}))
    status = stop_engine.stop_state.stop_status(cache_dir)
    assert status["open"] is True and status["state"] == "GATED" and status["stop_id"] == "s-1"
    if basis == "none":
        assert status["gate"]["delivered_at"] is None and status["gate_delivered"] is False
    else:
        assert status["gate"]["delivered_at"] and status["gate_delivered"] is True
        assert _lifecycle(cache_dir)["stop"]["state"] == "GATED" and _lifecycle(cache_dir)["stop"]["gate"]["delivered_at"] == status["gate"]["delivered_at"]
        assert stop_engine.stop_flow.mark_stop_menu_delivered(cache_dir, "s-1")["status"] == "ALREADY_DELIVERED"
    assert _index(cache_dir)["run_state"] == "RUNNING"


@pytest.mark.parametrize('version', ['current', 'old', 'legacy'])
def test_only_current_menu_version_can_stamp_delivery(stop_engine, agent_dir, version):
    eng = agent_dir / 'soulrun_aiap'
    cache, gate = _gated_run(stop_engine, eng, 'menu-version')
    store = stop_engine.core.RunStore(cache)
    name = 'menu.stop-1.txt'
    original = gate['public_block_ref']
    assert original != f'⟦engine:{cache.name}/{name}⟧'
    store.write_public(name, store.read_bytes(store.public_dir/name).decode()+'\nUpdated hint\n')
    current = stop_engine.core._ref(store, name)
    text = dict(current=current, old=original, legacy=f'⟦engine:{cache.name}/{name}⟧')[version]
    callback = engine_hooks.build_engine_after_agent_callback(eng, 'Soul_Agent')
    callback(SimpleNamespace(session=SimpleNamespace(id='menu-version', events=[_final_event(text)]), invocation_id='inv', state={}))
    delivered = stop_engine.stop_state.stop_status(cache)['gate']['delivered_at']
    assert bool(delivered) is (version == 'current')
