"""Pins for the sovereignty doorway after the doc-334 ordering law (v6.20.22).

doc 303/304 put the gate stop at PLAN persistence. doc 334 inverted it: the
PLAN persists and the node executes to its declared gate step; the sovereignty
floor moved to the terminal cache write (USER_GATE_REQUIRED_BEFORE_TERMINAL in
agent_write_node_cache) with the user_gate_audit postmortem unchanged behind
it. RP-6 (doc 337) additionally pins that an explicit user_gate='conditional'
is never weaker than declaring nothing, while an unevaluated conditional gate
stays advisory (lawful condition-not-met runs exist). DEF-790E claim debts are
recorded by pause_crash_reentry before its boundary advancement.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ENGINE_TOOLS = (
    Path(__file__).resolve().parents[2]
    / "examples/simple/Soul_Agent/soulrun_aiap/python_tools"
)
sys.path.insert(0, str(ENGINE_TOOLS))

import agent_update_index as update_tool  # noqa: E402
import agent_write_node_cache as writer  # noqa: E402
import human_intent_gate as gate  # noqa: E402
import user_gate_audit  # noqa: E402


def _write_program(tmp: Path) -> Path:
    functions = {
        "Start": {"step1": "do the entry work"},
        "GateNode": {
            "user_gate": True,
            "step1": "prepare the decision material",
            "step2": "present the menu and stop",
        },
        "CondNode": {
            "user_gate": "conditional",
            "step1": "evaluate the trigger; on repeat divination present WAITING_USER",
        },
        "OptOutNode": {
            "user_gate": False,
            "step1": "需要用户确认后继续执行清理",
        },
    }
    target = tmp / "main.aisop.json"
    target.write_text(
        json.dumps(
            [
                {"role": "system", "content": {"protocol": "AIAP V1.0.0", "version": "1"}},
                {"role": "user", "content": {"functions": functions}},
            ]
        ),
        encoding="utf-8",
    )
    return target


def _write_index(
    tmp: Path,
    node: str,
    *,
    engine_version: str = "6.20.22",
    gates: dict | None = None,
) -> None:
    index = {
        "engine_version": engine_version,
        "user_message": "执行主权门测试",
        "user_language": "zh",
        "status": "in_progress",
        "pipeline_state": "RUNNING",
        "execution_complete": False,
        "started_at": "2026-08-27T00:00:00Z",
        "cache_schema_version": "1.0",
        "trace_id": "doorway-pin",
        "origin_channel": "web",
        "session_id": "doorway-pin",
        "entry_path": str((tmp / "main.aisop.json").resolve()),
        "current_node": node,
        "nodes_in_path": ["Start", node] if node != "Start" else ["Start"],
        "nodes_status": {},
        "dispatch_plan": {
            node: {"execute_mode": "inline", "expected_agent_id": "inline_planned"}
        },
    }
    if gates:
        index["user_gates_presented"] = gates
    (tmp / "_index.json").write_text(
        json.dumps(index, ensure_ascii=False), encoding="utf-8"
    )


def _plan(node: str, position: int, total: int) -> dict:
    return {
        "node": node,
        "position": position,
        "total": total,
        "execute_mode": "inline",
        "expected_agent_id": "inline_planned",
        "planned_action": "Execute the node to its declared gate step.",
        "User_Language": "中文",
        "Thought_Output_MUST_USE": "中文",
        "MUST_render_node_info": "YES",
        "MUST_output_next_node_plan": "YES",
        "report_MUST_align_user_summary": "YES",
        "node_workflow": [
            "① Output NEXT-NODE PLAN and persist to _index",
            "② Execute STRICTLY per NEXT-NODE PLAN",
            "③ Output node info",
        ],
        "RULE": "MUST ALL BE YES",
        "align_axiom_0": "Human Sovereignty and Wellbeing",
    }


def _payload() -> dict:
    return {
        "status": "PASS",
        "completed": True,
        "output": "result",
        "user_summary": "节点完成。",
        "tool_calls": 1,
        "steps_done": ["step1"],
        "steps_remaining": [],
    }


def _persist_plan(tmp: Path, node: str) -> None:
    result = update_tool.persist_next_node_plan(tmp, _plan(node, 2, 2))
    assert result["status"] == "ok", result


ANSWERED = {
    "answered_at": "2026-08-27T01:00:00Z",
    "user_answer": "1",
}


def test_a_gated_node_plan_persists_before_the_gate(tmp_path):
    # doc 334 inversion: planning is not a side effect; the PLAN lands first.
    _write_program(tmp_path)
    _write_index(tmp_path, "GateNode")

    result = update_tool.persist_next_node_plan(tmp_path, _plan("GateNode", 2, 2))

    assert result["status"] == "ok", result
    stored = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    assert "next_node_plan" in stored["nodes_status"]["GateNode"]


def test_a_gated_node_terminal_write_is_refused_before_the_answer(tmp_path):
    _write_program(tmp_path)
    _write_index(tmp_path, "GateNode")
    _persist_plan(tmp_path, "GateNode")

    result = writer.write_node_cache(tmp_path, "demo", "GateNode", _payload())

    assert result["status"] == "error", result
    assert any(
        "USER_GATE_REQUIRED_BEFORE_TERMINAL" in item for item in result["errors"]
    )
    assert not (tmp_path / "demo.GateNode.json").exists()


def test_an_answered_gate_lets_the_terminal_write_through(tmp_path):
    _write_program(tmp_path)
    _write_index(tmp_path, "GateNode", gates={"GateNode": dict(ANSWERED)})
    _persist_plan(tmp_path, "GateNode")

    result = writer.write_node_cache(tmp_path, "demo", "GateNode", _payload())

    assert result["status"] == "ok", result


def test_a_conditional_node_terminal_write_is_not_refused(tmp_path):
    # RP-6 L1: an unevaluated conditional gate is advisory at the audit, never
    # a terminal refusal - lawful condition-not-met runs exist (yijing shape).
    _write_program(tmp_path)
    _write_index(tmp_path, "CondNode")
    _persist_plan(tmp_path, "CondNode")

    result = writer.write_node_cache(tmp_path, "demo", "CondNode", _payload())

    assert result["status"] == "ok", result


def test_authorization_language_still_blocks_the_terminal_write(tmp_path):
    # doc 304 preserved at the new doorway: explicit false + authorization
    # prose is a gate in the machine.
    _write_program(tmp_path)
    _write_index(tmp_path, "OptOutNode")
    _persist_plan(tmp_path, "OptOutNode")

    result = writer.write_node_cache(tmp_path, "demo", "OptOutNode", _payload())

    assert result["status"] == "error", result
    assert any(
        "USER_GATE_REQUIRED_BEFORE_TERMINAL" in item for item in result["errors"]
    )


def test_an_unresolvable_entry_path_fails_open_at_the_terminal_doorway(tmp_path):
    _write_program(tmp_path)
    _write_index(tmp_path, "GateNode")
    _persist_plan(tmp_path, "GateNode")
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    index["entry_path"] = str(tmp_path / "no_such_program.aisop.json")
    (tmp_path / "_index.json").write_text(
        json.dumps(index, ensure_ascii=False), encoding="utf-8"
    )

    result = writer.write_node_cache(tmp_path, "demo", "GateNode", _payload())

    assert result["status"] == "ok", result


def test_pre_62022_engines_keep_the_old_write_behaviour(tmp_path):
    _write_program(tmp_path)
    _write_index(tmp_path, "GateNode", engine_version="6.20.21")
    _persist_plan(tmp_path, "GateNode")

    result = writer.write_node_cache(tmp_path, "demo", "GateNode", _payload())

    assert result["status"] == "ok", result


def test_conditional_declaration_is_never_weaker_than_nothing(tmp_path):
    # RP-6: the marker scan runs for 'conditional' instead of being
    # short-circuited to a bare False.
    target = _write_program(tmp_path)

    user_gate, detection, markers = user_gate_audit._extract_user_gate(
        str(target), "CondNode"
    )[:3]

    assert user_gate is True
    assert detection == "conditional"
    assert markers


def test_unpresented_conditional_gate_is_an_advisory_not_a_verdict(tmp_path):
    target = _write_program(tmp_path)
    _write_index(tmp_path, "CondNode")
    (tmp_path / "demo.CondNode.json").write_text(
        json.dumps(
            {
                "status": "PASS",
                "completed": True,
                "user_summary": "条件未触发，正常完成。",
                "tool_calls": 1,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = user_gate_audit.audit(str(tmp_path), "demo", "CondNode", str(target))

    assert result["status"] == "PASS", result
    assert result.get("conditional_gate_unevaluated") is True


def test_crash_reentry_records_claim_debts_before_advancing(tmp_path):
    # DEF-790E0BCE42FADB1F: the boundary advancement must not silently close a
    # rendered-but-unclaimed node's claim window.
    index = {
        "engine_version": "6.20.22",
        "status": "in_progress",
        "pipeline_state": "RUNNING",
        "user_message": "crash 测试",
        "user_language": "zh",
        "started_at": "2026-08-27T00:00:00Z",
        "cache_schema_version": "1.0",
        "trace_id": "debt-pin",
        "origin_channel": "web",
        "session_id": "debt-pin",
        "turn_type": "user_intent",
        "aiap_name": "demo",
        "package_name": "demo",
        "loading_mode": "normal",
        "engine_file": "normal_engine.aisop.json",
        "target": "D:/fixture/main.aisop.json",
        "entry_path": "D:/fixture/main.aisop.json",
        "nodes_in_path": ["Start", "ParseSymbol", "FetchData"],
        "current_node": "ParseSymbol",
        "last_completed_node": "Start",
        "nodes_status": {
            "Start": {"status": "PASS"},
            "ParseSymbol": {
                "status": "DEGRADED",
                "completed": True,
                "node_render_readiness": {
                    "status": "READY",
                    "node_cache_sha256": "a" * 64,
                },
            },
        },
    }
    (tmp_path / "_index.json").write_text(
        json.dumps(index, ensure_ascii=False), encoding="utf-8"
    )

    result = gate.pause_crash_reentry(tmp_path)

    assert result["status"] == "ok", result
    persisted = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    assert persisted["current_node"] == "FetchData"
    debts = persisted["claim_debts"]
    assert len(debts) == 1
    assert debts[0]["node"] == "ParseSymbol"
    assert debts[0]["readiness_sha256"] == "a" * 64
    assert debts[0]["reason"] == "crash_reentry_advancement"
    assert "settled_at" not in debts[0]


def test_open_claim_debt_matches_only_unsettled_sha_bound_entries():
    existing = {
        "claim_debts": [
            {"node": "A", "readiness_sha256": "x" * 64},
            {"node": "B", "readiness_sha256": "y" * 64, "settled_at": "t"},
        ]
    }
    ready = {"node_render_readiness": {"node_cache_sha256": "x" * 64}}
    assert update_tool._open_claim_debt(existing, "A", ready) is existing["claim_debts"][0]
    assert update_tool._open_claim_debt(existing, "B", ready) is None
    mismatch = {"node_render_readiness": {"node_cache_sha256": "z" * 64}}
    assert update_tool._open_claim_debt(existing, "A", mismatch) is None
    assert update_tool._open_claim_debt({}, "A", ready) is None
