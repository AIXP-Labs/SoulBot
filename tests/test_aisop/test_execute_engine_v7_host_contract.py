"""v7 Execute Engine host contract (04 series doc 09 §1 A2).

The host (agent.py / engine_hooks) talks to the engine through four modules in the engine's
python_tools/: prepare_cache, checkpoint_recovery, public_delivery_observer, user_gate_audit.
These tests drive the v7 engine that ships in examples/simple/Soul_Agent through exactly that
contract, without a Provider: fresh turn, gate answer / cancel, heartbeat, transport recovery
(plan -> start -> re-entry -> complete) and the after-agent functional-outcome projection.
"""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from soulbot.agents.recovery import RecoveryRequest
from soulbot import engine_hooks

ROOT = Path(__file__).resolve().parents[2]
# alpha.104 (04 series doc 256 §8.3 skip policy): SOULBOT_ENGINE_TEST_DIR points the contract at a staged engine before the three-tree release
from tests.engine_root import engine_root  # noqa: E402 - docs/05SoulRun 80 C3
ENGINE = engine_root()   # SOULBOT_ENGINE_TEST_DIR, else the installed SoulRun's engine
TOOLS = ENGINE / "python_tools"

MINI_PROGRAM = [
    {"role": "system", "content": {"protocol": "AIAP V1.0.0", "axiom_0": "Human_Sovereignty_and_Wellbeing",
                                   "id": "mini.main", "name": "Mini", "version": "1.0.0", "flow_format": "mermaid",
                                   "loading_mode": "normal", "trust_level": 3}},
    {"role": "user", "content": {
        "instruction": "ASSERT RUN aisop.main", "user_input": "{user_input}",
        "aisop": {"main": "graph TD\n    Start[入口] --> Ask[确认]\n    Ask --> Save[保存]\n    Save --> endNode((End))\n    Ask -.-> Sorry[放弃]\n    Sorry --> endNode"},
        "functions": {
            "Start": {"step1": "读入", "Error": "e"},
            "Ask": {"user_gate": True, "step1": "[ASSERT] Start executed. If false → go back to Start. | 请用户确认", "Error": "e"},
            "Save": {"step1": "[ASSERT] Ask executed. If false → go back to Ask. | 保存", "Error": "e"},
            "Sorry": {"step1": "说明放弃", "Error": "e"},
        }}},
]
MINI_AIAP_MD = """---
protocol: "AIAP V1.0.0"
authority: aiap.dev
seed: aisop.dev
executor: soulbot.dev
axiom_0: Human_Sovereignty_and_Wellbeing
governance_mode: NORMAL
name: mini
version: "1.0.0"
pattern: A
flow_format: "mermaid"
summary: "mini"
tools: []
modules:
  - id: mini.main
    file: main.aisop.json
    nodes: 4
license: Apache-2.0
trust_level: 3
permissions:
  file_system:
    scope: "./data/"
    operations: ["read"]
  shell:
    allowed: false
  network:
    allowed: false
status: active
---
## Governance Declaration
x
## Feature Overview
x
## Usage
x

Align Axiom 0: Human Sovereignty and Wellbeing. Version: AIAP V1.0.0. www.aiap.dev
"""


@pytest.fixture(scope="module")
def engine():
    if not (ENGINE / "main.aisop.json").exists():
        pytest.skip(f"v7 engine absent: {ENGINE}")
    version = json.loads((ENGINE / "main.aisop.json").read_text(encoding="utf-8-sig"))[0]["content"]["version"]
    if not (str(version).startswith("7.") or version == '1.0.0'):
        pytest.skip(f"live engine is {version}, not v7")
    if str(TOOLS) not in sys.path:
        sys.path.insert(0, str(TOOLS))
    import checkpoint_recovery
    import prepare_cache
    import public_delivery_observer
    import user_gate_audit
    from lib import engine_core
    return SimpleNamespace(prepare=prepare_cache, checkpoint=checkpoint_recovery, observer=public_delivery_observer,
                           gate_audit=user_gate_audit, core=engine_core)


@pytest.fixture
def agent_dir(tmp_path: Path) -> Path:
    """<agent>/aiap/mini + <agent>/soulrun_aiap (governance files + schemas only; code stays in the live dir)."""
    mini = tmp_path / "aiap" / "mini"
    mini.mkdir(parents=True)
    (mini / "main.aisop.json").write_text(json.dumps(MINI_PROGRAM, ensure_ascii=False), encoding="utf-8")
    (mini / "AIAP.md").write_text(MINI_AIAP_MD, encoding="utf-8")
    eng = tmp_path / "soulrun_aiap"
    (eng / "schemas").mkdir(parents=True)
    for name in ("main.aisop.json", "AIAP.md"):
        (eng / name).write_bytes((ENGINE / name).read_bytes())
    for name in ("commit.v1.json", "index.v1.json"):
        (eng / "schemas" / name).write_bytes((ENGINE / "schemas" / name).read_bytes())
    return tmp_path


def _payload(node, status="PASS", done=(), remaining=(), **extra):
    p = {"schema_version": 1, "node": node, "status": status, "output": "ok", "user_summary": "完成。", "user_messages": [],
         "steps": {"done": list(done), "remaining": list(remaining), "not_applicable": []},
         "evidence": {"tool_calls": [], "artifacts": [], "sources": []}, "anomalies": [], "degraded_reason": None}
    if not node.startswith(("Router.", "Engine.")):   # engine alpha.93 (04 series doc 218): a business node commit declares its User Message
        p["user_message"] = {"has": False, "items": [], "not_applicable": [], "none_reason": "host contract test: no user-facing text"}
    p.update(extra)
    return p


def _drive_to_gate(core, cache_dir: Path):
    core.serve(cache_dir)
    core.commit(cache_dir, "Router.match", json.dumps(_payload("Router.match", done=("step1", "step2", "step3"), route={"package": "mini", "rationale": "x"})))
    core.serve(cache_dir)
    core.commit(cache_dir, "Router.cache-setup", json.dumps(_payload("Router.cache-setup", done=("step1", "step2"), outer_nodes_in_path=["Start", "Ask", "Save"])))
    core.serve(cache_dir)
    core.commit(cache_dir, "Start", json.dumps(_payload("Start", done=("step1",))))
    core.serve(cache_dir)
    gate = {"question": "继续保存吗？", "options": [{"kind": "execute", "label": "保存", "intent": "save"}, {"kind": "cancel", "label": "取消", "intent": "cancel"}],
            "closing": "沉默不构成授权。", "recommendation": "save",
            "advice": "建议保存测试记录，是否执行由你决定。", "explanation": "选择保存或取消，不自动决定。"}
    return core.commit(cache_dir, "Ask", json.dumps(_payload("Ask", status="PARTIAL", remaining=("step1",), gate=gate), ensure_ascii=False))


def test_fresh_turn_contract_and_functional_outcome_projection(engine, agent_dir):
    eng = agent_dir / "soulrun_aiap"
    ctx = engine.prepare.prepare_execution_context("请做 mini", engine_aiap_dir=eng, session_id="s1", origin_channel="web", requested_model="m")
    assert set(ctx) >= {"turn_id", "cache_dir", "cache_name", "trace_id", "session_id", "entry_mode", "user_language", "requested_model"}
    assert ctx["entry_mode"] == "fresh" and ctx["cache_name"] == "1" and ctx["session_id"] == "s1"
    cache_dir = Path(ctx["cache_dir"])
    outcome = engine_hooks._engine_functional_outcome(cache_dir)
    assert outcome["functional_status"] == "UNVERIFIED" and outcome["cache_name"] == "1"
    assert (outcome["engine_version"].startswith("7.") or outcome['engine_version'] == '1.0.0') and outcome["provenance_owner"] == "execute_engine_after_agent_callback"
    assert engine.checkpoint.find_cache_dir(eng, "s1") == cache_dir
    assert engine.checkpoint.find_cache_dir(eng, "other") is None


def test_gate_answer_cancel_and_heartbeat(engine, agent_dir):
    eng = agent_dir / "soulrun_aiap"
    ctx = engine.prepare.prepare_execution_context("请做 mini", engine_aiap_dir=eng, session_id="s1", origin_channel="web")
    cache_dir = Path(ctx["cache_dir"])
    paused = _drive_to_gate(engine.core, cache_dir)
    assert paused["status"] == "WAITING_USER"
    assert engine_hooks._engine_functional_outcome(cache_dir)["functional_status"] == "WAITING_USER"
    # the next user turn is the answer: same cache, entry_mode resume
    answered = engine.prepare.prepare_execution_context("1", engine_aiap_dir=eng, session_id="s1", origin_channel="web")
    assert answered["cache_dir"] == str(cache_dir) and answered["entry_mode"] == "resume" and answered["gate_answer"]["status"] == "ANSWERED"
    reply = engine.core.serve(cache_dir)
    assert reply["resume"]["kind"] == "same_occurrence" and reply["input_authority"]["gate_answer"]["chosen_intent"] == "save"
    # a heartbeat never starts an engine run and never touches the waiting run
    hb = engine.prepare.prepare_execution_context("", engine_aiap_dir=eng, session_id="s1", origin_channel="heartbeat")
    assert hb["entry_mode"] == "heartbeat" and not (Path(hb["cache_dir"]) / "_index.json").exists()
    # cancel at a gate routes through the error edge (Ask -.-> Sorry) instead of ending the run
    ctx2 = engine.prepare.prepare_execution_context("再来一次", engine_aiap_dir=eng, session_id="s2", origin_channel="web")
    cache2 = Path(ctx2["cache_dir"])
    _drive_to_gate(engine.core, cache2)
    cancelled = engine.prepare.prepare_execution_context("取消", engine_aiap_dir=eng, session_id="s2", origin_channel="web")
    assert cancelled["gate_answer"]["status"] == "ROUTED" and cancelled["entry_mode"] == "resume"
    assert engine.core.serve(cache2)["node"]["name"] == "Sorry"


def test_transport_recovery_round_trip(engine, agent_dir):
    eng = agent_dir / "soulrun_aiap"
    ctx = engine.prepare.prepare_execution_context("请做 mini", engine_aiap_dir=eng, session_id="s1", origin_channel="web")
    cache_dir = Path(ctx["cache_dir"])
    engine.core.serve(cache_dir)   # the model was served Router.match and got interrupted
    callback = engine_hooks.build_engine_recovery_callback(eng)
    plan = callback(RecoveryRequest(phase="plan", session_id="s1", invocation_id="inv", error_code="ACP_PROMPT_INTERRUPTED"))
    assert plan.action == "resume" and plan.attempt == 1 and plan.delay_seconds == 10.0 and plan.recovery_token
    start = callback(RecoveryRequest(phase="start", session_id="s1", invocation_id="inv", error_code="ACP_PROMPT_INTERRUPTED",
                                     recovery_token=plan.recovery_token))
    assert start.action == "resume" and start.prompt.startswith("[EXECUTE ENGINE RECOVERY]") and f"cache_dir: {cache_dir}" in start.prompt
    # agent.py hands the recovery prompt to prepare_execution_context as the latest user text: same run, not a new one
    reentry = engine.prepare.prepare_execution_context(start.prompt, engine_aiap_dir=eng, session_id="s1", origin_channel="web")
    assert reentry["cache_dir"] == str(cache_dir) and reentry["entry_mode"] == "recovery" and reentry.get("recovery_reentry") is True
    assert not (eng / ".execution_cache" / "2").exists()
    reply = engine.core.serve(cache_dir)
    assert reply["node"]["name"] == "Router.match" and reply["resume"]["kind"] == "re_serve"
    index = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))
    assert index["run_state"] == "RUNNING" and index["nodes"]["Router.match"]["transport_wait_ms"] is not None
    done = callback(RecoveryRequest(phase="complete", session_id="s1", invocation_id="inv", error_code="ACP_PROMPT_INTERRUPTED",
                                    recovery_token=plan.recovery_token))
    assert done.action == "completed"
    state = json.loads((cache_dir / "_recovery.json").read_text(encoding="utf-8"))
    assert state["attempts"][0]["outcome"] == "completed" and state["active_token"] is None


def test_after_agent_callback_tolerates_a_turn_without_final_response(engine, agent_dir):
    eng = agent_dir / "soulrun_aiap"
    engine.prepare.prepare_execution_context("请做 mini", engine_aiap_dir=eng, session_id="s1", origin_channel="web")
    callback = engine_hooks.build_engine_after_agent_callback(eng, "Soul_Agent")
    ctx = SimpleNamespace(session=SimpleNamespace(id="s1", events=[]), invocation_id="inv", state={})
    callback(ctx)   # deferred observation: logs, never raises, never marks the run
    assert engine_hooks.ENGINE_FUNCTIONAL_OUTCOME_STATE_KEY not in ctx.state
    assert engine.gate_audit.audit is not None and engine.observer.observe_persisted_response is not None


# --- D1 (04 series doc 38 §3.1): host cancel reconciliation against the real engine -----------------------------------


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _drive_running(core, cache_dir: Path):
    """RUNNING inside the business graph: Router nodes and Start committed, Ask is the active node."""
    core.serve(cache_dir)
    core.commit(cache_dir, "Router.match", json.dumps(_payload("Router.match", done=("step1", "step2", "step3"), route={"package": "mini", "rationale": "x"})))
    core.serve(cache_dir)
    core.commit(cache_dir, "Router.cache-setup", json.dumps(_payload("Router.cache-setup", done=("step1", "step2"), outer_nodes_in_path=["Start", "Ask", "Save"])))
    core.serve(cache_dir)
    core.commit(cache_dir, "Start", json.dumps(_payload("Start", done=("step1",))))
    return core.serve(cache_dir)


def _index(cache_dir: Path) -> dict:
    return json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))


def test_stop_keeps_a_running_engine_run_resumable(engine, agent_dir):
    """alpha.104 (04 series doc 255 final_plan / doc 256 H1; replaces D1 C-1 / C-2 / C-3): a human Stop marks the session's running
    engine run stopped and keeps it resumable - run_state stays RUNNING and committed nodes are untouched, the CLIs refuse with
    RUN_STOPPED_BY_HUMAN, a repeated Stop of the same host run writes nothing, a Stop from another host run restops the same record,
    and the next human message lands on the SAME cache (a bare number opens the stop question)."""
    pytest.importorskip("lib.stop_flow")   # an alpha.103 engine has no stop support; see the skip policy in doc 256 §8.3
    eng = agent_dir / "soulrun_aiap"
    ctx = engine.prepare.prepare_execution_context("请做 mini", engine_aiap_dir=eng, session_id="s1", origin_channel="web")
    cache_dir = Path(ctx["cache_dir"])
    assert _drive_running(engine.core, cache_dir)["node"]["name"] == "Ask"
    before = _index(cache_dir)
    assert before["run_state"] == "RUNNING"
    index_sha = _sha(cache_dir / "_index.json")

    callback = engine_hooks.build_engine_cancel_callback(eng)
    assert callback.stop_capable is True and callable(callback.on_stop_request)
    outcome = callback(session_id="s1", run_id="run-1", error_code="RUN_CANCELLED")
    assert outcome["action"] == "STOPPED" and outcome["rotate_provider_session"] is True and outcome["stop_id"] == "s-1"
    assert outcome["cache_dir"] == str(cache_dir) and outcome["run_state"] == "RUNNING" and outcome["phase"] == "reconcile"

    assert _sha(cache_dir / "_index.json") == index_sha   # the mark never touches the index
    index = _index(cache_dir)
    assert index["run_state"] == "RUNNING" and index["run_termination"]["kind"] is None
    assert index["completed"] == before["completed"] and index["nodes"]["Start"] == before["nodes"]["Start"]
    lifecycle = json.loads((cache_dir / "_host_lifecycle.json").read_text(encoding="utf-8"))
    stop = lifecycle["stop"]
    assert stop["state"] == "OPEN" and stop["host_run_ids"] == ["run-1"] and stop["run_state_at_stop"] == "RUNNING"
    assert stop["node"] == "Ask" and stop["error_code"] == "RUN_CANCELLED" and stop["phase"] == "reconcile"
    assert "reconciled_by" not in lifecycle and lifecycle["trace_id"] == index["trace_id"] and lifecycle["session_id"] == "s1"

    # a late commit through the CLI is refused (a direct engine.core.commit is not fenced - Q6 deferred)
    late = subprocess.run([sys.executable, "-B", str(TOOLS / "node_commit.py"), "--cache-dir", str(cache_dir), "--node", "Ask", "--payload-stdin"],
                          input=json.dumps(_payload("Ask", done=("step1",)), ensure_ascii=False), capture_output=True, text=True, encoding="utf-8")
    assert late.returncode == 2 and json.loads(late.stdout)["errors"][0]["code"] == "RUN_STOPPED_BY_HUMAN", late.stderr
    assert _index(cache_dir)["run_state"] == "RUNNING" and _sha(cache_dir / "_index.json") == index_sha

    # a second Stop of the same host run writes nothing
    lifecycle_sha = _sha(cache_dir / "_host_lifecycle.json")
    again = callback(session_id="s1", run_id="run-1", error_code="RUN_CANCELLED")
    assert again["action"] == "ALREADY_STOPPED" and again["stop_id"] == "s-1" and again["rotate_provider_session"] is True
    assert _sha(cache_dir / "_index.json") == index_sha and _sha(cache_dir / "_host_lifecycle.json") == lifecycle_sha

    # the pre-cancel mark of a later host run (run_manager.cancel_run, doc 256 H2) restops the same record
    restop = callback.on_stop_request(session_id="s1", run_id="run-9", error_code="RUN_CANCELLED")
    assert restop["action"] == "RESTOPPED" and restop["phase"] == "request" and restop["stop_id"] == "s-1"
    stop = json.loads((cache_dir / "_host_lifecycle.json").read_text(encoding="utf-8"))["stop"]
    assert stop["host_run_ids"] == ["run-1", "run-9"] and stop["restops"] == 1 and stop["state"] == "OPEN"

    # the next human message lands on the SAME cache: "1" answers nothing here (no recorded gate answer at Ask) - T4, the stop question
    nxt = engine.prepare.prepare_execution_context("1", engine_aiap_dir=eng, session_id="s1", origin_channel="web", host_turn_id="inv-2")
    assert nxt["cache_dir"] == str(cache_dir) and nxt["entry_mode"] == "stopped_question" and nxt["stop_question"] is True
    original_menu = (cache_dir / '_public/menu.stop-1.txt').read_bytes()
    menu_sha = hashlib.sha256(original_menu).hexdigest()
    assert nxt["question_id"] == "stop-1" and nxt["public_block_ref"] == f"⟦engine:{cache_dir.name}/menu.stop-1.{menu_sha}.txt⟧"
    assert (cache_dir / '_public' / f'menu.stop-1.{menu_sha}.txt').read_bytes() == original_menu
    assert not (eng / ".execution_cache" / "2").exists() and _index(cache_dir)["run_state"] == "RUNNING"


def test_stop_keeps_a_waiting_gate_and_its_ticket(engine, agent_dir):
    """alpha.104 (doc 256 H1; replaces D1 C-4): a Stop on a run waiting at a delivered human gate keeps the gate WAITING_USER and its
    READY ticket; the stop record carries the gate identity and its delivery (recorded at the mark); the human's next "1" is the
    gate answer as today (S3: the menu was on screen before Stop) and closes the stop as gate_answer."""
    pytest.importorskip("lib.stop_flow")
    eng = agent_dir / "soulrun_aiap"
    ctx = engine.prepare.prepare_execution_context("请做 mini", engine_aiap_dir=eng, session_id="s4", origin_channel="web")
    cache_dir = Path(ctx["cache_dir"])
    paused = _drive_to_gate(engine.core, cache_dir)
    assert paused["status"] == "WAITING_USER"
    question_id = paused["gate"]["question_id"]
    assert engine.core.mark_delivered(cache_dir, question_id)["status"] == "DELIVERED"   # the menu was shown to the human before Stop

    outcome = engine_hooks.build_engine_cancel_callback(eng)(session_id="s4", run_id="run-4", error_code="RUN_CANCELLED")
    assert outcome["action"] == "STOPPED" and outcome["run_state"] == "WAITING_USER"
    index = _index(cache_dir)
    assert index["run_state"] == "WAITING_USER" and index["gate"]["state"] == "WAITING_USER" and index["gate"]["answered_at"] is None
    assert [t["state"] for t in index["tickets"]] == ["READY"] and index["run_termination"]["kind"] is None
    stop = json.loads((cache_dir / "_host_lifecycle.json").read_text(encoding="utf-8"))["stop"]
    assert stop["gate_question_id"] == question_id and stop["run_state_at_stop"] == "WAITING_USER"
    assert stop["gate_delivered_at_stop"] is not None and stop["gate_delivered_at_stop"] == index["gate"]["delivered_at"]

    answered = engine.prepare.prepare_execution_context("1", engine_aiap_dir=eng, session_id="s4", origin_channel="web", host_turn_id="inv-2")
    assert answered["gate_answer"]["status"] == "ANSWERED" and answered["entry_mode"] == "resume" and answered["cache_dir"] == str(cache_dir)
    lifecycle = json.loads((cache_dir / "_host_lifecycle.json").read_text(encoding="utf-8"))
    assert lifecycle["stop"] is None and lifecycle["stops"][-1]["resolution"]["kind"] == "gate_answer"
    assert engine.core.serve(cache_dir)["input_authority"]["gate_answer"]["chosen_intent"] == "save"


def test_cancel_reconciliation_never_rewrites_a_completed_run(engine, agent_dir):
    """C-5: a run that reached COMPLETED before the cancel arrived stays COMPLETED (no non-terminal cache to reconcile;
    the engine's own terminate_run also refuses)."""
    eng = agent_dir / "soulrun_aiap"
    ctx = engine.prepare.prepare_execution_context("请做 mini", engine_aiap_dir=eng, session_id="s5", origin_channel="web")
    cache_dir = Path(ctx["cache_dir"])
    paused = _drive_to_gate(engine.core, cache_dir)
    assert engine.core.answer_gate(cache_dir, paused["gate"]["question_id"], "1")["status"] == "ANSWERED"
    engine.core.serve(cache_dir)
    assert engine.core.commit(cache_dir, "Ask", json.dumps(_payload("Ask", done=("step1",))))["status"] == "COMMITTED"
    engine.core.serve(cache_dir)
    assert engine.core.commit(cache_dir, "Save", json.dumps(_payload("Save", done=("step1",))))["status"] == "COMMITTED"
    engine.core.serve(cache_dir)
    # This synthetic completion fixture satisfies the current report/final length contract, not product quality.
    fixture_text = (
        "This is a synthetic terminal-answer fixture for the completed-run cancellation regression. "
        "Start, Ask and Save were executed in the temporary package, and the human answer was an explicit test input. "
        "The test retrieves no external facts, performs no product acceptance and authorizes no production writes. "
        "Its committed node records, declared branch and referenced execution report supply the assertions about completion. "
        "The report preserves those original sources without establishing real-world truth. "
        "An incoming host cancellation after completion must not reopen this run, remove its evidence or change its index. "
        "The fixture satisfies the normal terminal validator rather than weakening ownership, source, reference or length checks. "
        "It supplies enough explicit synthesis text to test the independent cancellation property under the current contract."
    )
    # alpha.83 (04 series doc 174): the accounting names every main node the run committed - taken from the skeleton the engine serves
    served = engine.core.serve(cache_dir)
    accounting = {"intent": "mini", "result_summary": "done", "functional_status": "PASS", "nodes_skipped": [],
                  "per_node": [dict(item, material_action="done", result="ok") for item in served["payload_skeleton"]["semantics"]["per_node"]]}
    # alpha.85 (04 series doc 182): the nodes are Engine.execute-report / Engine.final-answer (engine constants, so this test also runs
    # against the earlier names) and the answer references the execution report as the engine's skeleton pre-fills it
    report_node, answer_node = engine.core.NODE_REPORT, engine.core.NODE_FINAL
    rep = engine.core.commit(cache_dir, report_node, json.dumps(_payload(report_node, done=("step1", "step2"), user_summary=fixture_text, semantics=accounting), ensure_ascii=False))
    assert rep["status"] == "COMMITTED" and rep["run_state"] == "RUNNING", rep
    served = engine.core.serve(cache_dir)
    answer = {"final_answer": fixture_text}
    if served["payload_skeleton"]["semantics"].get("report_parts"):   # alpha.85 pre-fills the execution report; alpha.84 served no item here
        answer["report_parts"] = served["payload_skeleton"]["semantics"]["report_parts"]
    fin = engine.core.commit(cache_dir, answer_node, json.dumps(_payload(answer_node, done=("step1", "step2"), semantics=answer), ensure_ascii=False))
    assert fin["status"] == "COMMITTED" and fin["run_state"] == "COMPLETED", fin
    index_sha = _sha(cache_dir / "_index.json")

    outcome = engine_hooks.build_engine_cancel_callback(eng)(session_id="s5", run_id="run-5", error_code="RUN_CANCELLED")
    if engine_hooks.build_engine_cancel_callback(eng).stop_capable:   # alpha.104 engine (doc 256 H1): the latest cache is found, then left alone
        assert outcome["action"] == "skipped" and outcome["run_state"] == "COMPLETED" and outcome["reason"] == "run already terminal"
    else:                                                              # alpha.103 (legacy D1) engine
        assert outcome["action"] == "skipped" and outcome["cache_dir"] is None
    assert _index(cache_dir)["run_state"] == "COMPLETED" and _sha(cache_dir / "_index.json") == index_sha
    assert engine.core.terminate_run(cache_dir, kind="human_termination", by="host", reason="RUN_CANCELLED") == {"status": "ALREADY_TERMINAL", "run_state": "COMPLETED"}


def test_cancel_reconciliation_refuses_an_identity_mismatch(engine, agent_dir, caplog):
    """C-7: the two identity carriers must agree with the cancelled session; a forged trace_id or an unknown session leaves
    the cache untouched and is logged."""
    eng = agent_dir / "soulrun_aiap"
    ctx = engine.prepare.prepare_execution_context("请做 mini", engine_aiap_dir=eng, session_id="s7", origin_channel="web")
    cache_dir = Path(ctx["cache_dir"])
    _drive_running(engine.core, cache_dir)
    lifecycle_path = cache_dir / "_host_lifecycle.json"
    lifecycle = json.loads(lifecycle_path.read_text(encoding="utf-8"))
    lifecycle["trace_id"] = "t-forged"
    lifecycle_path.write_text(json.dumps(lifecycle), encoding="utf-8")
    index_sha, lifecycle_sha = _sha(cache_dir / "_index.json"), _sha(lifecycle_path)

    callback = engine_hooks.build_engine_cancel_callback(eng)
    with caplog.at_level(logging.WARNING, logger="soulbot.engine_hooks"):
        outcome = callback(session_id="s7", run_id="run-7", error_code="RUN_CANCELLED")
    assert outcome["action"] == "identity_mismatch" and outcome["cache_dir"] == str(cache_dir)
    assert outcome["reason"]["lifecycle_trace"] == "t-forged" and outcome["reason"]["index_trace"] != "t-forged"
    assert any("identity mismatch" in record.getMessage() for record in caplog.records)
    assert _index(cache_dir)["run_state"] == "RUNNING"
    assert _sha(cache_dir / "_index.json") == index_sha and _sha(lifecycle_path) == lifecycle_sha

    unknown = callback(session_id="nobody", run_id="run-x", error_code="RUN_CANCELLED")
    assert unknown["action"] == "skipped" and unknown["cache_dir"] is None
    assert callback(session_id=None, run_id="run-y", error_code="RUN_CANCELLED")["reason"] == "no session id"


def test_attach_engine_hooks_installs_the_cancel_policy(tmp_path, monkeypatch):
    """04 series doc 262 B (the alpha.105 incident, doc 261): this test used to attach the hooks to the LIVE agent directory and left the
    production engine in the process registry for every later test. It now attaches them to a temp agent dir carrying a copy of the
    engine's python_tools, registers through a monkeypatch (restored at teardown; the conftest fixture restores the registry anyway),
    and never names the live agent."""
    from soulbot.agents import BaseAgent

    class _Stub(BaseAgent):
        async def _run_async_impl(self, ctx):  # pragma: no cover - never run
            if False:
                yield None

    agent = _Stub(name="Soul_Agent")
    assert agent.cancel_callback is None
    agent_dir = tmp_path / "Soul_Agent"
    eng = agent_dir / "soulrun_aiap"
    shutil.copytree(TOOLS, eng / "python_tools", ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.setattr(sys, "path", list(sys.path))          # attach_engine_hooks prepends the temp python_tools; undone at teardown
    monkeypatch.setattr(engine_hooks, "_ENGINE_DIRS", {})      # the registration lands in a dict of this test's own
    assert engine_hooks.engine_dir_of(agent_dir) == eng.resolve() and engine_hooks.engine_dir_of(tmp_path / "no_engine") is None
    engine_hooks.attach_engine_hooks(agent, agent_dir)
    assert engine_hooks._ENGINE_DIRS == {"Soul_Agent": eng.resolve()} and engine_hooks.engine_dir_for("Soul_Agent") == eng.resolve()
    assert callable(agent.cancel_callback) and agent.recovery_callback is not None and agent.after_agent_callback is not None
    assert agent.cancel_callback(session_id="no-such-session", run_id="r", error_code="RUN_CANCELLED")["action"] == "skipped"


# --- alpha.21 (04 series doc 41 §7.1): the after-agent observer records the gate menu delivery -------------------------


def test_after_agent_callback_records_the_gate_menu_delivery(engine, agent_dir):
    """Host code unchanged: engine_hooks feeds the delivered text to the engine's observer, which stamps delivered_at
    (engine_core.mark_delivered) when the waiting gate's menu block is inside it; the answer then deducts the wait."""
    eng = agent_dir / "soulrun_aiap"
    ctx0 = engine.prepare.prepare_execution_context("请做 mini", engine_aiap_dir=eng, session_id="s1", origin_channel="web")
    cache_dir = Path(ctx0["cache_dir"])
    paused = _drive_to_gate(engine.core, cache_dir)
    qid = paused["gate"]["question_id"]
    assert paused["status"] == "WAITING_USER" and _index(cache_dir)["gate"]["delivered_at"] is None
    menu = (cache_dir / "_public" / f"menu.{qid}.txt").read_text(encoding="utf-8")
    part = SimpleNamespace(text="Start 已完成。\n\n" + menu + "\n", thought=False, function_call=None, function_response=None)
    event = SimpleNamespace(author="Soul_Agent", partial=False, internal=False, synthetic=False, invocation_id="inv",
                            timestamp=time.time() + 1, actions=None, content=SimpleNamespace(role="model", parts=[part]))
    callback = engine_hooks.build_engine_after_agent_callback(eng, "Soul_Agent")
    ctx = SimpleNamespace(session=SimpleNamespace(id="s1", events=[event]), invocation_id="inv", state={})
    callback(ctx)
    index = _index(cache_dir)
    delivered = index["gate"]["delivered_at"]
    assert delivered, "observer did not stamp delivered_at"
    record = json.loads((cache_dir / "_delivery.json").read_text(encoding="utf-8"))[-1]
    assert record["gate_delivery"] == {"question_id": qid, "observed": True, "basis": "menu_verbatim", "delivered_at": delivered}
    assert json.loads((cache_dir / f"_gate.{qid}.json").read_text(encoding="utf-8"))["delivered_at"] == delivered
    assert ctx.state[engine_hooks.ENGINE_FUNCTIONAL_OUTCOME_STATE_KEY]["functional_status"] == "WAITING_USER"
    answered = engine.prepare.prepare_execution_context("1", engine_aiap_dir=eng, session_id="s1", origin_channel="web")
    assert answered["gate_answer"]["status"] == "ANSWERED"
    rec = json.loads((cache_dir / f"_gate.{qid}.json").read_text(encoding="utf-8"))
    assert rec["human_wait_basis"] == "DELIVERED_TO_ANSWERED" and isinstance(rec["human_wait_ms"], int) and rec["human_wait_ms"] >= 0
    assert not [a for a in _index(cache_dir)["anomalies_summary"] if a["code"] == "HUMAN_WAIT_UNKNOWN"]


def test_after_agent_callback_leaves_delivered_at_empty_when_the_menu_was_not_shown(engine, agent_dir):
    eng = agent_dir / "soulrun_aiap"
    ctx0 = engine.prepare.prepare_execution_context("请做 mini", engine_aiap_dir=eng, session_id="s1", origin_channel="web")
    cache_dir = Path(ctx0["cache_dir"])
    qid = _drive_to_gate(engine.core, cache_dir)["gate"]["question_id"]
    part = SimpleNamespace(text="我先停在这里。", thought=False, function_call=None, function_response=None)
    event = SimpleNamespace(author="Soul_Agent", partial=False, internal=False, synthetic=False, invocation_id="inv",
                            timestamp=time.time() + 1, actions=None, content=SimpleNamespace(role="model", parts=[part]))
    engine_hooks.build_engine_after_agent_callback(eng, "Soul_Agent")(SimpleNamespace(session=SimpleNamespace(id="s1", events=[event]), invocation_id="inv", state={}))
    assert _index(cache_dir)["gate"]["delivered_at"] is None
    record = json.loads((cache_dir / "_delivery.json").read_text(encoding="utf-8"))[-1]
    assert record["gate_delivery"] == {"question_id": qid, "observed": False, "basis": None, "delivered_at": None}
