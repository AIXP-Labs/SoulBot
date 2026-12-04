from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
TOOLS = ENGINE / "python_tools"


def load_tool(module_name: str, filename: str):
    if str(TOOLS) not in sys.path:
        sys.path.insert(0, str(TOOLS))
    spec = importlib.util.spec_from_file_location(module_name, TOOLS / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


writer = load_tool("cache295_writer", "agent_write_node_cache.py")
updates = load_tool("cache295_updates", "agent_update_index.py")
gate = load_tool("cache295_gate", "human_intent_gate.py")
observer = load_tool("cache295_observer", "public_delivery_observer.py")


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def test_terminal_stage_cannot_predate_machine_plan(tmp_path: Path) -> None:
    write_json(
        tmp_path / "_index.json",
        {
            "engine_version": "6.20.35",
            "nodes_status": {
                "SaveRecord": {
                    "next_node_plan": {"node": "SaveRecord"},
                    "next_node_plan_persistence": {
                        "phase": "before_execution",
                        "persisted_at": "2026-09-01T12:00:00+00:00",
                        "provenance_owner": "agent_update_index",
                        "dispatch_bound": True,
                    },
                }
            },
        },
    )
    payload = {
        "status": "PASS",
        "stage_timings": [
            {
                "node": "SaveRecord",
                "started_at": "2026-09-01T11:59:59+00:00",
            }
        ],
    }

    errors = writer._plan_execution_order_errors(tmp_path, "SaveRecord", payload)

    assert len(errors) == 1
    assert errors[0].startswith("PLAN_PERSISTED_AFTER_EXECUTION:")


def test_terminal_stage_at_or_after_plan_is_allowed(tmp_path: Path) -> None:
    write_json(
        tmp_path / "_index.json",
        {
            "engine_version": "6.20.35",
            "nodes_status": {
                "Start": {
                    "next_node_plan": {"node": "Start"},
                    "next_node_plan_persistence": {
                        "phase": "before_execution",
                        "persisted_at": "2026-09-01T12:00:00+00:00",
                        "provenance_owner": "agent_update_index",
                        "dispatch_bound": True,
                    },
                }
            },
        },
    )
    payload = {
        "status": "PASS",
        "stage_timings": [
            {"node": "Start", "started_at": "2026-09-01T12:00:00+00:00"}
        ],
    }

    assert writer._plan_execution_order_errors(tmp_path, "Start", payload) == []


def test_resolved_no_write_choice_rejects_mutating_plan() -> None:
    index = {
        "engine_version": "6.20.35",
        "human_doubt_gate": {
            "resolution": {"selected": {"intent": "show_previous_result"}}
        },
    }
    plan = {
        "planned_action": "Persist the divination record and episodic memory entry."
    }

    errors = updates._resolved_branch_plan_errors(index, "SaveRecord", plan)

    assert errors == [
        "PLAN_RESOLVED_BRANCH_CONTRADICTION: 'SaveRecord' planned_action declares "
        "mutation after resolved human intent 'show_previous_result'; describe the "
        "read-only/no-write branch instead"
    ]
    plan["planned_action"] = "Inspect the previous result without writing any record."
    assert updates._resolved_branch_plan_errors(index, "SaveRecord", plan) == []


def terminal_index() -> dict:
    dispatch_accounting = {
        "static_function_inventory": 1,
        "path_node_count": 1,
        "outer_node_count": 1,
        "nested_descendant_count": 0,
        "agent_spawn_count": 0,
        "inline_count": 1,
        "nested_execution_policy": "same_executor_no_recursive_spawn",
        "agent_spawn_budget": {"status": "OK"},
    }
    return {
        "engine_version": "6.20.35",
        "loading_mode": "normal",
        "execution_mode": "normal",
        "engine_file": "normal_engine.aisop.json",
        "entry_path": "C:/fixture/main.aisop.json",
        "package_name": "fixture",
        "aiap_name": "fixture",
        "nodes_in_path": ["Start"],
        "selected_outer_occurrences": ["Start"],
        "nodes_status": {"Start": {"status": "PASS", "tool_calls": 1}},
        "nodes_complete": 1,
        "last_completed_node": "Start",
        "circuit_breaker_state": "closed",
        "dispatch_accounting": dispatch_accounting,
        "intent": "test",
        "functional_execution_status": "PASS",
        "result_summary": "done",
        "source_evidence_audit": {"status": "NOT_APPLICABLE"},
        "execution_metrics": {
            "nodes_executed": 1,
            "nodes_passed": 1,
            "nodes_degraded": 0,
            "nodes_skipped": 0,
            "logical_node_tool_calls": 1,
            "physical_provider_tool_calls": None,
            "dispatch_accounting": dispatch_accounting,
            "per_node_summary": [
                {
                    "node": "Start",
                    "status": "PASS",
                    "logical_tool_calls": 1,
                    "material_action": "start",
                    "material_result": "done",
                    "artifacts": [],
                    "modifications": [],
                    "anomalies": [],
                }
            ],
            "execution_depth_metric": {"status": "PASS"},
            "cache_schema_version": "1",
            "functional_execution_status": "PASS",
        },
    }


def test_terminal_tool_count_matches_node_cache_and_projection(tmp_path: Path) -> None:
    index = terminal_index()
    write_json(tmp_path / "fixture.Start.json", {"status": "PASS", "tool_calls": 1})

    errors = updates._execution_metrics_errors(
        index["execution_metrics"], cache_dir=tmp_path, index=index
    )
    assert not any("TERMINAL_TOOL_COUNT" in item for item in errors)

    index["execution_metrics"]["per_node_summary"][0]["logical_tool_calls"] = 2
    errors = updates._execution_metrics_errors(
        index["execution_metrics"], cache_dir=tmp_path, index=index
    )
    assert any("TERMINAL_TOOL_COUNT_NODE_CACHE_MISMATCH" in item for item in errors)


def test_source_evidence_audit_is_required_at_terminal_boundary() -> None:
    index = terminal_index()
    assert updates._run_finalization_state_errors(index) == []

    index.pop("source_evidence_audit")
    assert "RUN_FINALIZATION_STATE_INCOMPLETE: missing source_evidence_audit" in (
        updates._run_finalization_state_errors(index)
    )
    index["source_evidence_audit"] = {"status": "FAIL"}
    assert "RUN_FINALIZATION_STATE_INCOMPLETE: invalid source_evidence_audit status='FAIL'" in (
        updates._run_finalization_state_errors(index)
    )


def test_second_hsaw_pause_updates_active_attempt_and_matching_event() -> None:
    index = {
        "active_resume_attempt": {
            "event_id": "resume_plan_1",
            "status": "PERSISTED",
        },
        "resume_plan_events": [
            {"event_id": "resume_plan_1", "status": "PERSISTED"},
            {"event_id": "resume_plan_other", "status": "PERSISTED"},
        ],
    }

    gate._suspend_running_resume_ticket(index, paused_at="2026-09-01T12:00:00+00:00")

    assert index["active_resume_attempt"]["status"] == "PAUSED_AGAIN"
    assert index["resume_plan_events"][0]["status"] == "PAUSED_AGAIN"
    assert index["resume_plan_events"][0]["previous_status"] == "PERSISTED"
    assert index["resume_plan_events"][1]["status"] == "PERSISTED"


def test_robot_block_requires_guard_and_emoji_on_separate_lines() -> None:
    assert observer._robot_boundary_violations("·····\n\n🤖 正确\n\n·····\n") == []
    assert observer._robot_boundary_violations("·····🤖 错误\n\n·····\n") == [
        "GUARD_EMOJI_BOUNDARY_MISSING_NEWLINE"
    ]
    assert observer._robot_boundary_violations("·····\n🤖 错误\n\n·····\n") == [
        "GUARD_EMOJI_BOUNDARY_MISSING_NEWLINE"
    ]
