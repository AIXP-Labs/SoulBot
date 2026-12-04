"""Claim-consistency semantics for the bundled Execute Engine tools."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
ENGINE_DIR = ROOT / "examples" / "simple" / "Soul_Agent" / "soulrun_aiap"
TOOL_DIR = ENGINE_DIR / "python_tools"


def load_tool(module_name: str, filename: str):
    if str(TOOL_DIR) not in sys.path:
        sys.path.insert(0, str(TOOL_DIR))
    spec = importlib.util.spec_from_file_location(module_name, TOOL_DIR / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def canonical_plan(node: str) -> dict:
    return {
        "node": node,
        "execute_mode": "inline",
        "expected_agent_id": "inline_planned",
        "planned_action": "Execute the node",
        "MUST_render_node_info": "YES",
        "MUST_output_next_node_plan": "YES",
        "report_MUST_align_user_summary": "YES",
        "node_workflow": [
            "① Output NEXT-NODE PLAN and persist to _index",
            "② Execute STRICTLY per NEXT-NODE PLAN",
            "③ Output node info",
        ],
        "RULE": "MUST ALL BE YES",
    }


def canonical_plan_v61916(node: str) -> dict:
    return {
        **canonical_plan(node),
        "position": 1,
        "total": 1,
        "User_Language": "中文",
        "Thought_Output_MUST_USE": "中文",
        "align_axiom_0": "Human Sovereignty and Wellbeing",
    }


def canonical_claim(separator_len: int = 10, plan_line_count: int | str = 6) -> dict:
    sections = [
        "separator",
        "Node State",
        "For Audit",
    ]
    if separator_len == 10:
        sections.append("Node Message")
    sections.extend(
        ["Report", "Explain", "Axiom Governance", "End Separator"]
    )
    return {
        "rendered": True,
        "sections_rendered": sections,
        "separator_len": separator_len,
        "plan_line_count": plan_line_count,
        "ag_line_count": 5,
        "section_blank_lines": 7 if separator_len == 10 else 6,
        "boundary_emission_intent": "VISIBLE_GUARD_INTERNAL_LF2",
        "boundary_delivery_status": "UNVERIFIED",
        "user_language_used": "zh",
    }


def complete_execution_metrics(*, functional_status: str = "PASS") -> dict:
    return {
        "nodes_executed": 1,
        "nodes_passed": 1 if functional_status == "PASS" else 0,
        "nodes_degraded": 0,
        "nodes_skipped": 0,
        "logical_node_tool_calls": 1,
        "physical_provider_tool_calls": None,
        "dispatch_accounting": {
            "static_function_inventory": 1,
            "path_node_count": 1,
            "outer_node_count": 1,
            "nested_descendant_count": 0,
            "agent_spawn_count": 0,
            "inline_count": 1,
            "nested_execution_policy": "same_executor_no_recursive_spawn",
            "agent_spawn_budget": {
                "warning_threshold": 24,
                "hard_limit": 32,
                "status": "OK",
            },
        },
        "per_node_summary": [
            {
                "node": "Start",
                "status": "PASS" if functional_status == "PASS" else "PARTIAL",
                "logical_tool_calls": 1,
                "material_action": "Executed the Start node",
                "material_result": "Recorded the terminal fixture result",
                "artifacts": [],
                "modifications": [],
                "anomalies": [],
            }
        ],
        "execution_depth_metric": {
            "max_depth": 1,
            "outer_nodes": 1,
            "nested_descendants": 0,
        },
        "cache_schema_version": "1.0",
        "functional_execution_status": functional_status,
    }


def governance_evidence(*, status: str = "PASS") -> dict:
    return {
        "status": status,
        "algorithm": "canonical_v1.0",
        "hash_algorithm_version": "1.0",
        "program_dir": "fixture",
        "trace_id": "test-trace",
        "computed_hash": "a" * 64,
        "files_hashed": ["main.aisop.json"],
        "checks": [
            {"file": name, "status": "PASS"}
            for name in ("AIAP.md", "agent_card.json", "quality_baseline.json")
        ],
        "drift": status != "PASS",
        "provenance_owner": "governance_verify",
        "verified_at": "2026-07-31T00:00:00+00:00",
    }


def write_consistent_index(cache_dir: Path) -> None:
    engine_self = {}
    for name in (
        "Router.match",
        "Router.cache-setup",
        "programExec.dispatch-plan",
        "Router.execution-summary",
    ):
        plan_lines = "N/A" if name == "Router.execution-summary" else 6
        engine_self[name] = {
            "node_info_hard_format_claim": canonical_claim(3, plan_lines),
        }
    index = {
        "engine_version": "6.14.0",
        "nodes_status": {
            "Start": {
                "status": "PASS",
                "next_node_plan": canonical_plan("Start"),
                "node_info_hard_format_claim": canonical_claim(),
            }
        },
        "engine_self_status": engine_self,
    }
    (cache_dir / "_index.json").write_text(
        json.dumps(index, ensure_ascii=False),
        encoding="utf-8",
    )


def write_outer_jit_consistent_index(cache_dir: Path) -> None:
    write_consistent_index(cache_dir)
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["engine_version"] = "6.18.2"
    index["execution_strategy"] = "outer_jit_subflow_v1"
    index["engine_self_status"].pop("programExec.dispatch-plan")
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")


def write_runtime_index(
    cache_dir: Path,
    *,
    later_started: bool = False,
    direct_reply: bool = False,
) -> None:
    nodes_status = {
        "Start": {
            "status": "PASS",
            "next_node_plan": canonical_plan("Start"),
        }
    }
    if later_started:
        nodes_status["NLU"] = {
            "status": "PASS",
            "next_node_plan": canonical_plan("NLU"),
        }
    index = {
        "engine_version": "6.14.0",
        "user_message": "sanitized",
        "status": "in_progress",
        "started_at": "2026-07-24T00:00:00+00:00",
        "cache_schema_version": "1.0",
        "trace_id": "test-trace",
        "nodes_in_path": ["Start", "NLU"] if later_started else ["Start"],
        "dispatch_plan": {
            node: {
                "execute_mode": "inline",
                "expected_agent_id": "inline_planned",
            }
            for node in (["Start", "NLU"] if later_started else ["Start"])
        },
        "user_language": "zh",
        "current_node": "NLU" if later_started else "Start",
        "last_completed_node": "NLU" if later_started else None,
        "nodes_status": nodes_status,
        "delivery_observation": {
            "status": "UNVERIFIED",
            "observer": None,
            "observation_level": None,
            "expected_node_blocks": None,
            "observed_node_blocks": None,
        },
    }
    if direct_reply:
        index.update({"route": "no_match", "execution_mode": "direct_reply"})
    (cache_dir / "_index.json").write_text(
        json.dumps(index, ensure_ascii=False),
        encoding="utf-8",
    )


def matched_terminal_index(*, loading_mode: str = "normal") -> dict:
    metrics = complete_execution_metrics()
    return {
        "loading_mode": loading_mode,
        "execution_mode": loading_mode,
        "package_name": "fixture_aiap",
        "entry_path": "D:/fixture/main.aisop.json",
        "engine_file": f"D:/engine/{loading_mode}_engine.aisop.json",
        "selected_outer_occurrences": ["Start"],
        "nodes_in_path": ["Start"],
        "nodes_status": {"Start": {"status": "PASS"}},
        "nodes_complete": 1,
        "circuit_breaker_state": "closed",
        "last_completed_node": "Start",
        "dispatch_accounting": metrics["dispatch_accounting"],
        "intent": "fixture intent",
        "functional_execution_status": "PASS",
        "result_summary": "fixture result",
        "execution_metrics": metrics,
    }


def write_v6_14_10_render_evidence(
    cache_dir: Path,
    *,
    message_capture_status: str = "PASS",
) -> Path:
    write_runtime_index(cache_dir)
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["engine_version"] = "6.14.10"
    index["aiap_name"] = "fixture_aiap"
    index["package_name"] = "fixture_aiap"
    index["nodes_status"]["Start"]["next_node_plan_persistence"] = {
        "phase": "before_execution",
        "persisted_at": "2026-07-27T00:00:00+00:00",
        "provenance_owner": "agent_update_index",
        "dispatch_bound": True,
    }
    index_path.write_text(json.dumps(index), encoding="utf-8")
    node_cache_path = cache_dir / "fixture_aiap.Start.json"
    node_cache_path.write_text(
        json.dumps(
            {
                "status": "PASS",
                "completed": True,
                "step_coverage_audit": {"status": "PASS"},
                "user_message_capture_audit": {
                    "status": message_capture_status,
                },
            }
        ),
        encoding="utf-8",
    )
    return node_cache_path


def write_nested_runtime_index(cache_dir: Path) -> None:
    write_runtime_index(cache_dir)
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_in_path"] = ["Delegate", "analysis.Start"]
    index["current_node"] = "analysis.Start"
    index["last_completed_node"] = "analysis.Start"
    index["nodes_status"] = {
        "Delegate": {
            "status": "PASS",
            "next_node_plan": canonical_plan("Delegate"),
        },
        "analysis.Start": {
            "status": "PASS",
            "next_node_plan": canonical_plan("analysis.Start"),
        },
    }
    index_path.write_text(json.dumps(index), encoding="utf-8")


def claim_payload(node: str = "Start", *, entity_kind: str = "business") -> dict:
    claim = canonical_claim(3 if entity_kind == "engine_self" else 10)
    claim.pop("rendered")
    return {
        "entity_kind": entity_kind,
        "node": node,
        "executor_claimed_rendered": True,
        "claim": claim,
    }


def test_consistent_claims_never_claim_delivery(tmp_path):
    dispatch_audit = load_tool("execute_engine_dispatch_audit", "dispatch_audit.py")
    write_consistent_index(tmp_path)

    counts, violations = dispatch_audit.verify_render_claim_consistency(
        str(tmp_path),
        str(tmp_path / "unused.aisop.json"),
    )

    assert violations == []
    assert counts["status"] == "CONSISTENT"
    assert counts["verification_scope"] == "cache_self_report_only"
    assert counts["proves_provider_output"] is False
    assert counts["proves_soulbot_received"] is False
    assert counts["proves_soulbot_persisted"] is False


def test_outer_jit_claim_accounting_expects_three_engine_blocks(tmp_path):
    dispatch_audit = load_tool(
        "execute_engine_dispatch_audit_outer_jit", "dispatch_audit.py"
    )
    write_outer_jit_consistent_index(tmp_path)

    counts, violations = dispatch_audit.verify_render_claim_consistency(
        str(tmp_path),
        str(tmp_path / "unused.aisop.json"),
    )

    assert violations == []
    assert counts["status"] == "CONSISTENT"
    assert counts["engine_self_blocks_expected"] == 3
    assert (
        counts["engine_self_claims_from_ledger"]
        + counts["engine_self_claims_from_legacy_mirror"]
        == 3
    )


def test_outer_jit_claim_accounting_rejects_obsolete_dispatch_plan_claim(
    tmp_path,
):
    dispatch_audit = load_tool(
        "execute_engine_dispatch_audit_outer_jit_obsolete", "dispatch_audit.py"
    )
    write_outer_jit_consistent_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["engine_self_status"]["programExec.dispatch-plan"] = {
        "node_info_hard_format_claim": canonical_claim(3, 6)
    }
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")

    counts, violations = dispatch_audit.verify_render_claim_consistency(
        str(tmp_path),
        str(tmp_path / "unused.aisop.json"),
    )

    assert counts["status"] == "INCONSISTENT"
    assert any(
        item.get("node") == "programExec.dispatch-plan" for item in violations
    )


def test_pre_6_13_cache_keeps_legacy_boundary_intent_compatibility(tmp_path):
    dispatch_audit = load_tool("execute_engine_dispatch_audit_pre_613", "dispatch_audit.py")
    write_consistent_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["engine_version"] = "6.12.1"
    business_claim = index["nodes_status"]["Start"]["node_info_hard_format_claim"]
    business_claim["sections_rendered"].remove("Node Message")
    business_claim["section_blank_lines"] = 6
    for status in index["nodes_status"].values():
        status["node_info_hard_format_claim"]["boundary_emission_intent"] = (
            "EXACT_LF2_PREFIX_SUFFIX"
        )
    for status in index["engine_self_status"].values():
        status["node_info_hard_format_claim"]["boundary_emission_intent"] = (
            "EXACT_LF2_PREFIX_SUFFIX"
        )
    index_path.write_text(json.dumps(index), encoding="utf-8")

    counts, violations = dispatch_audit.verify_render_claim_consistency(
        str(tmp_path), "unused"
    )

    assert violations == []
    assert counts["status"] == "CONSISTENT"


def test_legacy_function_is_only_a_compatibility_wrapper(tmp_path):
    dispatch_audit = load_tool("execute_engine_dispatch_audit_legacy", "dispatch_audit.py")
    write_consistent_index(tmp_path)

    new_result = dispatch_audit.verify_render_claim_consistency(
        str(tmp_path),
        "unused",
    )
    legacy_result = dispatch_audit.verify_render_coverage(str(tmp_path), "unused")

    assert legacy_result == new_result
    assert legacy_result[0]["audit_kind"] == "render_claim_consistency"


def test_normal_dispatch_plan_preserves_no_plan_claim(tmp_path):
    dispatch_audit = load_tool("execute_engine_dispatch_audit_normal", "dispatch_audit.py")
    write_consistent_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["loading_mode"] = "normal"
    dispatch_claim = index["engine_self_status"]["programExec.dispatch-plan"][
        "node_info_hard_format_claim"
    ]
    dispatch_claim["plan_line_count"] = "N/A"
    index_path.write_text(json.dumps(index), encoding="utf-8")

    counts, violations = dispatch_audit.verify_render_claim_consistency(
        str(tmp_path),
        "unused",
    )

    assert violations == []
    assert counts["status"] == "CONSISTENT"

    dispatch_claim["plan_line_count"] = 6
    index_path.write_text(json.dumps(index), encoding="utf-8")
    counts, violations = dispatch_audit.verify_render_claim_consistency(
        str(tmp_path),
        "unused",
    )

    assert counts["status"] == "INCONSISTENT"
    assert any(item["violation_type"] == "PLAN_LINE_COUNT_VIOLATION" for item in violations)


def test_no_plan_engine_blocks_keep_boundary_delivery_unverified(tmp_path):
    dispatch_audit = load_tool("execute_engine_dispatch_audit_no_plan", "dispatch_audit.py")
    write_consistent_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    summary_claim = index["engine_self_status"]["Router.execution-summary"][
        "node_info_hard_format_claim"
    ]
    summary_claim["plan_line_count"] = "N/A"
    index_path.write_text(json.dumps(index), encoding="utf-8")

    counts, violations = dispatch_audit.verify_render_claim_consistency(
        str(tmp_path),
        "unused",
    )

    assert counts["status"] == "CONSISTENT"
    assert counts["boundary_delivery_status"] == "UNVERIFIED"
    assert not violations


def test_legacy_cli_identifies_itself_as_an_alias(tmp_path):
    write_consistent_index(tmp_path)
    entry = tmp_path / "entry.aisop.json"
    entry.write_text("[]", encoding="utf-8")

    completed = subprocess.run(
        [
            sys.executable,
            str(TOOL_DIR / "dispatch_audit.py"),
            f"--cache_dir={tmp_path}",
            "--render-coverage-check",
            f"--entry_path={entry}",
            "--json",
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    result = json.loads(completed.stdout)

    assert completed.returncode == 0
    assert result["legacy_alias_used"] is True
    assert result["status"] == "CONSISTENT"
    assert result["proves_soulbot_received"] is False


def test_prepare_cache_initializes_unverified_delivery(tmp_path):
    prepare_cache = load_tool("execute_engine_prepare_cache", "prepare_cache.py")
    (tmp_path / "main.aisop.json").write_text(
        json.dumps([{"content": {"version": "6.7.0"}}]),
        encoding="utf-8",
    )

    context = prepare_cache.prepare_execution_context(
        "sanitized request",
        engine_aiap_dir=tmp_path,
        session_id="test-session",
    )
    assert context is not None
    index = json.loads(
        (Path(context["cache_dir"]) / "_index.json").read_text(encoding="utf-8")
    )

    assert index["delivery_observation"] == {
        "status": "UNVERIFIED",
        "observer": None,
        "observation_level": None,
        "expected_node_blocks": None,
        "observed_node_blocks": None,
    }
    started_at = datetime.fromisoformat(index["started_at"])
    assert started_at.tzinfo is not None
    assert started_at.utcoffset() == timezone.utc.utcoffset(started_at)

    ledger_path = Path(context["cache_dir"]).parent / "conversation_context.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    turn_timestamp = datetime.fromisoformat(ledger["turns"][-1]["timestamp"])
    assert turn_timestamp == started_at


def test_new_node_cache_defaults_do_not_create_render_claim(tmp_path):
    cache_tool_lib = load_tool("execute_engine_cache_tool_lib", "cache_tool_lib.py")

    filled, fills = cache_tool_lib.fill_defaults_node_cache(
        {},
        tmp_path,
        "Start",
    )

    assert "node_summary_rendered" not in filled
    assert "node_summary_rendered=false" not in fills


def test_new_node_cache_normalizes_null_collection_fields(tmp_path):
    cache_tool_lib = load_tool(
        "execute_engine_cache_tool_lib_null_collections", "cache_tool_lib.py"
    )

    filled, fills = cache_tool_lib.fill_defaults_node_cache(
        {
            "user_messages": None,
            "modifications": None,
            "steps_done": None,
            "steps_remaining": None,
            "artifacts": None,
            "anomalies": None,
        },
        tmp_path,
        "Start",
    )

    for field in (
        "user_messages",
        "modifications",
        "steps_done",
        "steps_remaining",
        "artifacts",
        "anomalies",
    ):
        assert filled[field] == []
        assert f"{field}=normalized(null)" in fills
    assert filled["anomalies_provenance"] == "tool_default"

    explicit, _ = cache_tool_lib.fill_defaults_node_cache(
        {"anomalies": ["DATA_GAP"]}, tmp_path, "Start"
    )
    assert explicit["anomalies"] == ["DATA_GAP"]
    assert explicit["anomalies_provenance"] == "executor"


def test_append_claim_assigns_sequence_time_and_provenance(tmp_path):
    update_tool = load_tool("execute_engine_update_index_append", "agent_update_index.py")
    write_runtime_index(tmp_path)

    result = update_tool.append_render_claim(tmp_path, claim_payload())
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    event = index["render_claim_events"]["business"][0]

    assert result["status"] == "ok"
    assert event["sequence"] == 1
    assert event["phase"] == "after_public_node_info"
    assert event["provenance_owner"] == "agent_update_index"
    assert event["contract_verified"] is True
    assert event["user_language_verified"] is True
    assert len(event["render_contract_sha256"]) == 64
    assert event["claimed_at"].endswith("+00:00")
    assert index["nodes_status"]["Start"]["node_summary_rendered"] is True
    assert (
        index["nodes_status"]["Start"]["node_info_hard_format_claim"]["claim_scope"]
        == "executor_self_report"
    )
    assert index["delivery_observation"]["status"] == "UNVERIFIED"


def test_v6_14_10_prepare_node_render_binds_terminal_cache_digest(tmp_path):
    update_tool = load_tool("execute_engine_render_ready", "agent_update_index.py")
    node_cache_path = write_v6_14_10_render_evidence(tmp_path)

    prepared = update_tool.prepare_node_render(tmp_path, "Start")
    claimed = update_tool.append_render_claim(tmp_path, claim_payload())
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    readiness = index["nodes_status"]["Start"]["node_render_readiness"]

    assert prepared["status"] == "ok"
    assert readiness["status"] == "READY"
    assert readiness["provenance_owner"] == "agent_update_index"
    assert readiness["node_cache_sha256"] == hashlib.sha256(
        node_cache_path.read_bytes()
    ).hexdigest()
    timing = readiness["timing_observation"]
    assert timing["status"] == "OBSERVED"
    assert timing["scope"] == "plan_persisted_to_render_ready"
    assert timing["started_at"] == "2026-07-27T00:00:00+00:00"
    assert timing["ended_at"] == readiness["prepared_at"]
    assert isinstance(timing["elapsed_ms"], int)
    assert timing["elapsed_ms"] >= 0
    assert timing["provenance_owner"] == "agent_update_index"
    assert timing["timeout_budget_seconds"] is None
    assert timing["timeout_status"] == "NOT_EVALUATED"
    assert timing["timeout_evaluation_reason"] == "NODE_DEFINITION_UNAVAILABLE"
    assert timing["timeout_anomaly"] is None
    assert claimed["status"] == "ok"


@pytest.mark.parametrize(
    ("mode", "elapsed_ms", "expected_budget", "expected_status", "expected_anomaly"),
    [
        ("etf", 682_441, 900, "PASS", None),
        ("full", 1_032_942, 1200, "PASS", None),
        ("full", 1_200_001, 1200, "FAIL", "TIMEOUT_BUDGET_EXCEEDED"),
    ],
)
def test_declared_timeout_observation_uses_aisop_and_predecessor_cache(
    tmp_path,
    mode,
    elapsed_ms,
    expected_budget,
    expected_status,
    expected_anomaly,
):
    update_tool = load_tool("execute_engine_declared_timing", "agent_update_index.py")
    entry = tmp_path / "main.aisop.json"
    entry.write_text(
        json.dumps(
            [
                {"role": "system", "content": {"version": "fixture"}},
                {
                    "role": "user",
                    "content": {
                        "functions": {
                            "ParseSymbol": {"step1": "resolve mode"},
                            "DelegateAnalysis": {
                                "timing_observation_authority": {
                                    "schema_version": "1.0",
                                    "scope": "plan_persisted_to_render_ready",
                                    "mode_source_node": "ParseSymbol",
                                    "mode_output_key": "analysis_type",
                                    "mode_budgets_seconds": {
                                        "full": 1200,
                                        "etf": 900,
                                        "default": 600,
                                    },
                                },
                                "step1": "delegate",
                            },
                        }
                    },
                },
            ]
        ),
        encoding="utf-8",
    )
    index = {
        "entry_path": str(entry),
        "aiap_name": "fixture_aiap",
        "nodes_in_path": ["ParseSymbol", "DelegateAnalysis"],
    }
    mode_output = (
        json.dumps({"symbol": "TEST", "analysis_type": mode, "timeframe": "1M"})
        if mode == "full"
        else f"symbol=TEST | analysis_type={mode} | timeframe=1M"
    )
    (tmp_path / "fixture_aiap.ParseSymbol.json").write_text(
        json.dumps({"output": mode_output}),
        encoding="utf-8",
    )

    observed = update_tool._declared_timeout_observation(
        tmp_path,
        index,
        "DelegateAnalysis",
        elapsed_ms,
    )

    assert observed["timeout_mode"] == mode
    assert observed["timeout_budget_seconds"] == expected_budget
    assert observed["timeout_status"] == expected_status
    assert observed["timeout_evaluation_reason"] == "DECLARED_BUDGET_EVALUATED"
    assert observed["timeout_anomaly"] == expected_anomaly
    assert observed["timeout_budget_source"].endswith(
        "main.aisop.json::functions.DelegateAnalysis.timing_observation_authority"
    )


def test_declared_timeout_observation_refuses_ambiguous_mode_evidence(tmp_path):
    update_tool = load_tool("execute_engine_ambiguous_timing", "agent_update_index.py")
    entry = tmp_path / "main.aisop.json"
    entry.write_text(
        json.dumps(
            [
                {"role": "system", "content": {}},
                {
                    "role": "user",
                    "content": {
                        "functions": {
                            "ParseSymbol": {"step1": "resolve"},
                            "DelegateAnalysis": {
                                "timing_observation_authority": {
                                    "schema_version": "1.0",
                                    "scope": "plan_persisted_to_render_ready",
                                    "mode_source_node": "ParseSymbol",
                                    "mode_output_key": "analysis_type",
                                    "mode_budgets_seconds": {"full": 1200},
                                }
                            },
                        }
                    },
                },
            ]
        ),
        encoding="utf-8",
    )
    index = {
        "entry_path": str(entry),
        "aiap_name": "fixture_aiap",
        "nodes_in_path": ["ParseSymbol", "DelegateAnalysis"],
    }
    (tmp_path / "fixture_aiap.ParseSymbol.json").write_text(
        json.dumps({"output": "analysis_type=full | analysis_type=etf"}),
        encoding="utf-8",
    )

    observed = update_tool._declared_timeout_observation(
        tmp_path, index, "DelegateAnalysis", 1
    )

    assert observed["timeout_status"] == "NOT_EVALUATED"
    assert observed["timeout_budget_seconds"] is None
    assert observed["timeout_evaluation_reason"] == "MODE_EVIDENCE_UNAVAILABLE"


def test_declared_timeout_observation_accepts_annotated_pipe_mode(tmp_path):
    update_tool = load_tool("execute_engine_annotated_timing", "agent_update_index.py")
    entry = tmp_path / "main.aisop.json"
    entry.write_text(
        json.dumps(
            [
                {"role": "system", "content": {}},
                {
                    "role": "user",
                    "content": {
                        "functions": {
                            "ParseSymbol": {"step1": "resolve"},
                            "DelegateAnalysis": {
                                "timing_observation_authority": {
                                    "schema_version": "1.0",
                                    "scope": "plan_persisted_to_render_ready",
                                    "mode_source_node": "ParseSymbol",
                                    "mode_output_key": "analysis_type",
                                    "mode_budgets_seconds": {"etf": 900},
                                }
                            },
                        }
                    },
                },
            ]
        ),
        encoding="utf-8",
    )
    index = {
        "entry_path": str(entry),
        "aiap_name": "fixture_aiap",
        "nodes_in_path": ["ParseSymbol", "DelegateAnalysis"],
    }
    (tmp_path / "fixture_aiap.ParseSymbol.json").write_text(
        json.dumps({"output": "symbol=QQQ | analysis_type=etf (rule h, from NLU) | timeframe=1M"}),
        encoding="utf-8",
    )

    observed = update_tool._declared_timeout_observation(
        tmp_path, index, "DelegateAnalysis", 755_035
    )

    assert observed["timeout_mode"] == "etf"
    assert observed["timeout_budget_seconds"] == 900
    assert observed["timeout_status"] == "PASS"
    assert observed["timeout_evaluation_reason"] == "DECLARED_BUDGET_EVALUATED"


def test_prepare_node_render_rejects_untrusted_plan_timestamp(tmp_path):
    update_tool = load_tool("execute_engine_render_bad_time", "agent_update_index.py")
    write_v6_14_10_render_evidence(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_status"]["Start"]["next_node_plan_persistence"]["persisted_at"] = (
        "not-a-timestamp"
    )
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = update_tool.prepare_node_render(tmp_path, "Start")

    assert result["status"] == "error"
    assert "NODE_RENDER_PLAN_TIMESTAMP_INVALID" in " ".join(result["errors"])


def test_prepare_node_render_rejects_future_plan_timestamp(tmp_path):
    update_tool = load_tool("execute_engine_render_future_time", "agent_update_index.py")
    write_v6_14_10_render_evidence(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_status"]["Start"]["next_node_plan_persistence"]["persisted_at"] = (
        "2999-01-01T00:00:00+00:00"
    )
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = update_tool.prepare_node_render(tmp_path, "Start")

    assert result["status"] == "error"
    assert "persisted_at is in the future" in " ".join(result["errors"])


def test_prepare_node_render_cli_returns_complete_top_level_result(tmp_path):
    write_v6_14_10_render_evidence(tmp_path)

    completed = subprocess.run(
        [
            sys.executable,
            str(TOOL_DIR / "agent_update_index.py"),
            f"--cache_dir={tmp_path}",
            "--prepare-node-render",
            "--node=Start",
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    result = json.loads(completed.stdout)

    assert completed.returncode == 0
    assert result["status"] == "ok"
    assert result["node"] == "Start"
    assert result["readiness"]["status"] == "READY"


def test_v6_14_10_claim_refuses_missing_render_readiness(tmp_path):
    update_tool = load_tool("execute_engine_render_not_ready", "agent_update_index.py")
    write_v6_14_10_render_evidence(tmp_path)

    result = update_tool.append_render_claim(tmp_path, claim_payload())

    assert result["status"] == "error"
    assert "requires --prepare-node-render" in " ".join(result["errors"])


def test_prepare_node_render_rejects_failed_message_capture(tmp_path):
    update_tool = load_tool("execute_engine_render_capture_gate", "agent_update_index.py")
    write_v6_14_10_render_evidence(tmp_path, message_capture_status="FAIL")

    result = update_tool.prepare_node_render(tmp_path, "Start")

    assert result["status"] == "error"
    assert "NODE_RENDER_USER_MESSAGE_CAPTURE_NOT_PASS" in result["errors"]


def test_v6_20_36_prepare_render_requires_cache_bound_user_gate_audit(tmp_path):
    update_tool = load_tool("execute_engine_render_user_gate_audit", "agent_update_index.py")
    node_cache_path = write_v6_14_10_render_evidence(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["engine_version"] = "6.20.36"
    index["nodes_status"]["Start"]["next_node_plan"].update(
        position=1,
        total=1,
        User_Language="中文",
        Thought_Output_MUST_USE="中文",
        align_axiom_0="Human Sovereignty and Wellbeing",
    )
    index_path.write_text(json.dumps(index), encoding="utf-8")

    missing = update_tool.prepare_node_render(tmp_path, "Start")
    assert missing["status"] == "error"
    assert "NODE_RENDER_USER_GATE_AUDIT_NOT_PASS" in missing["errors"]

    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_status"]["Start"]["user_gate_audit"] = {
        "status": "PASS",
        "audited_at": "2026-09-01T00:00:00+00:00",
        "provenance_owner": "user_gate_audit",
        "node_cache_sha256": hashlib.sha256(node_cache_path.read_bytes()).hexdigest(),
        "user_gate": False,
        "enforce_requested": True,
    }
    index_path.write_text(json.dumps(index), encoding="utf-8")

    prepared = update_tool.prepare_node_render(tmp_path, "Start")
    assert prepared["status"] == "ok", prepared


def _write_v6_14_18_delegating_render_evidence(
    cache_dir: Path,
    *,
    include_trace: bool,
) -> None:
    write_nested_runtime_index(cache_dir)
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["engine_version"] = "6.14.19"
    index["aiap_name"] = "fixture_aiap"
    index["package_name"] = "fixture_aiap"
    index["dispatch_plan"] = {
        "Delegate": {
            "execute_mode": "inline",
            "expected_agent_id": "inline_planned",
            "delegates": [
                {
                    "resolved_module_path": "analysis.aisop.json",
                    "entry_node": "Start",
                }
            ],
        },
        "analysis.Start": {
            "execute_mode": "inline",
            "expected_agent_id": "inline_planned",
            "execution_scope": "nested_same_executor",
        },
    }
    index["nodes_status"]["Delegate"]["next_node_plan_persistence"] = {
        "phase": "before_execution",
        "persisted_at": "2026-07-29T00:00:00+00:00",
        "provenance_owner": "agent_update_index",
        "dispatch_bound": True,
    }
    trace = {
        "node": "Delegate",
        "delegations": [
            {
                "resolved_module_path": "analysis.aisop.json",
                "nodes_walked": ["analysis.Start"],
                "reached_terminal": True,
                "subflow_tool_calls": 1,
            }
        ],
    }
    if include_trace:
        index["nodes_status"]["Delegate"]["sub_delegation_trace"] = trace
    index_path.write_text(json.dumps(index), encoding="utf-8")

    parent_cache = {
        "status": "PASS",
        "completed": True,
        "step_coverage_audit": {"status": "PASS"},
        "user_message_capture_audit": {"status": "PASS"},
    }
    if include_trace:
        parent_cache["sub_delegation_trace"] = trace
    (cache_dir / "fixture_aiap.Delegate.json").write_text(
        json.dumps(parent_cache),
        encoding="utf-8",
    )
    (cache_dir / "fixture_aiap.analysis.Start.json").write_text(
        json.dumps(
            {
                "status": "PASS",
                "completed": True,
                "step_coverage_audit": {"status": "PASS"},
                "user_message_capture_audit": {"status": "PASS"},
            }
        ),
        encoding="utf-8",
    )


def test_v6_14_18_prepare_render_refuses_parent_without_canonical_trace(tmp_path):
    update_tool = load_tool("execute_engine_render_parent_trace", "agent_update_index.py")
    _write_v6_14_18_delegating_render_evidence(tmp_path, include_trace=False)

    result = update_tool.prepare_node_render(tmp_path, "Delegate")

    assert result["status"] == "error"
    assert "NODE_RENDER_DELEGATION_TRACE_NOT_READY" in " ".join(result["errors"])


def test_v6_14_18_prepare_render_accepts_verified_parent_and_descendant(tmp_path):
    update_tool = load_tool("execute_engine_render_parent_ready", "agent_update_index.py")
    _write_v6_14_18_delegating_render_evidence(tmp_path, include_trace=True)

    result = update_tool.prepare_node_render(tmp_path, "Delegate")

    assert result["status"] == "ok"
    assert result["readiness"]["status"] == "READY"


def test_v6_14_10_claim_refuses_cache_changed_after_prepare(tmp_path):
    update_tool = load_tool("execute_engine_render_stale", "agent_update_index.py")
    node_cache_path = write_v6_14_10_render_evidence(tmp_path)
    assert update_tool.prepare_node_render(tmp_path, "Start")["status"] == "ok"
    node_cache = json.loads(node_cache_path.read_text(encoding="utf-8"))
    node_cache["output"] = "changed after readiness"
    node_cache_path.write_text(json.dumps(node_cache), encoding="utf-8")

    result = update_tool.append_render_claim(tmp_path, claim_payload())

    assert result["status"] == "error"
    assert "cache changed after render preparation" in " ".join(result["errors"])


def test_stale_readiness_can_refresh_only_before_claim(tmp_path):
    update_tool = load_tool("execute_engine_render_refresh", "agent_update_index.py")
    node_cache_path = write_v6_14_10_render_evidence(tmp_path)
    first = update_tool.prepare_node_render(tmp_path, "Start")
    old_digest = first["readiness"]["node_cache_sha256"]
    node_cache = json.loads(node_cache_path.read_text(encoding="utf-8"))
    node_cache["output"] = "reconciled before public render"
    node_cache_path.write_text(json.dumps(node_cache), encoding="utf-8")

    refused = update_tool.prepare_node_render(tmp_path, "Start")
    refreshed = update_tool.prepare_node_render(
        tmp_path,
        "Start",
        refresh_stale=True,
    )
    claimed = update_tool.append_render_claim(tmp_path, claim_payload())
    after_claim = update_tool.prepare_node_render(
        tmp_path,
        "Start",
        refresh_stale=True,
    )
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    history = index["nodes_status"]["Start"]["node_render_readiness_history"]

    assert refused["status"] == "error"
    assert "NODE_RENDER_READINESS_STALE" in " ".join(refused["errors"])
    assert refreshed["status"] == "ok"
    assert refreshed["refreshed"] is True
    assert refreshed["readiness"]["node_cache_sha256"] != old_digest
    assert history[0]["readiness"]["node_cache_sha256"] == old_digest
    assert history[0]["provenance_owner"] == "agent_update_index"
    assert claimed["status"] == "ok"
    assert after_claim["status"] == "error"
    assert "NODE_RENDER_ALREADY_CLAIMED" in " ".join(after_claim["errors"])


def test_stale_readiness_refresh_refuses_after_later_node_started(tmp_path):
    update_tool = load_tool("execute_engine_render_refresh_late", "agent_update_index.py")
    node_cache_path = write_v6_14_10_render_evidence(tmp_path)
    assert update_tool.prepare_node_render(tmp_path, "Start")["status"] == "ok"
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_in_path"].append("NLU")
    index["nodes_status"]["NLU"] = {
        "status": "PASS",
        "next_node_plan": canonical_plan("NLU"),
        "next_node_plan_persistence": {
            "phase": "before_execution",
            "persisted_at": "2026-07-27T00:02:00+00:00",
            "provenance_owner": "agent_update_index",
            "dispatch_bound": True,
        },
    }
    index_path.write_text(json.dumps(index), encoding="utf-8")
    node_cache = json.loads(node_cache_path.read_text(encoding="utf-8"))
    node_cache["output"] = "late mutation"
    node_cache_path.write_text(json.dumps(node_cache), encoding="utf-8")

    result = update_tool.prepare_node_render(
        tmp_path,
        "Start",
        refresh_stale=True,
    )

    assert result["status"] == "error"
    assert "NODE_RENDER_REFRESH_LATER_NODE_STARTED" in " ".join(result["errors"])


def test_append_claim_rejects_caller_owned_sequence_and_timestamp(tmp_path):
    update_tool = load_tool("execute_engine_update_index_spoof", "agent_update_index.py")
    write_runtime_index(tmp_path)
    payload = claim_payload()
    payload.update({"sequence": 999, "claimed_at": "2099-01-01T00:00:00Z"})

    result = update_tool.append_render_claim(tmp_path, payload)

    assert result["status"] == "error"
    assert "tool-owned claim fields" in " ".join(result["errors"])
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    assert "render_claim_events" not in index


def test_append_claim_rejects_observer_fields_in_payload(tmp_path):
    update_tool = load_tool("execute_engine_update_index_observer", "agent_update_index.py")
    write_runtime_index(tmp_path)
    payload = claim_payload()
    payload["delivery_observation"] = {"status": "PASS"}

    result = update_tool.append_render_claim(tmp_path, payload)

    assert result["status"] == "error"
    assert "unknown claim payload fields" in " ".join(result["errors"])
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    assert index["delivery_observation"]["status"] == "UNVERIFIED"


def test_append_claim_rejects_deprecated_boundary_booleans(tmp_path):
    update_tool = load_tool("execute_engine_update_index_legacy_boundary", "agent_update_index.py")
    write_runtime_index(tmp_path)
    payload = claim_payload()
    payload["claim"]["leading_blank_before_separator"] = True

    result = update_tool.append_render_claim(tmp_path, payload)

    assert result["status"] == "error"
    assert "unknown claim fields" in " ".join(result["errors"])


def test_append_claim_cannot_overclaim_boundary_delivery(tmp_path):
    update_tool = load_tool("execute_engine_update_index_delivery_overclaim", "agent_update_index.py")
    write_runtime_index(tmp_path)
    payload = claim_payload()
    payload["claim"]["boundary_delivery_status"] = "PASS"

    result = update_tool.append_render_claim(tmp_path, payload)

    assert result["status"] == "error"
    assert "boundary_delivery_status must be 'UNVERIFIED'" in " ".join(
        result["errors"]
    )


def test_append_claim_requires_persisted_canonical_plan(tmp_path):
    update_tool = load_tool("execute_engine_update_index_plan_gate", "agent_update_index.py")
    write_runtime_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_status"]["Start"].pop("next_node_plan")
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = update_tool.append_render_claim(tmp_path, claim_payload())

    assert result["status"] == "error"
    assert "cannot append a render claim" in " ".join(result["errors"])
    index = json.loads(index_path.read_text(encoding="utf-8"))
    assert "render_claim_events" not in index


def test_append_claim_rejects_quoted_numeric_metrics(tmp_path):
    update_tool = load_tool("execute_engine_update_index_claim_types", "agent_update_index.py")
    write_runtime_index(tmp_path)
    payload = claim_payload()
    payload["claim"]["separator_len"] = "10"
    payload["claim"]["plan_line_count"] = "6"

    result = update_tool.append_render_claim(tmp_path, payload)

    assert result["status"] == "error"
    errors = " ".join(result["errors"])
    assert "separator_len must be a JSON integer" in errors
    assert "plan_line_count must be a JSON integer" in errors


def test_append_claim_rejects_late_backfill(tmp_path):
    update_tool = load_tool("execute_engine_update_index_backfill", "agent_update_index.py")
    write_runtime_index(tmp_path, later_started=True)

    result = update_tool.append_render_claim(tmp_path, claim_payload("Start"))

    assert result["status"] == "error"
    assert "backfill refused" in " ".join(result["errors"])


def test_delegating_parent_claim_is_allowed_after_verified_descendants(tmp_path):
    update_tool = load_tool("execute_engine_update_index_nested", "agent_update_index.py")
    write_nested_runtime_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_status"]["Delegate"]["sub_delegation_trace"] = {
        "node": "Delegate",
        "delegations": [
            {
                "lexeme": "委托 analysis.aisop.json",
                "resolved_module_path": "analysis.aisop.json",
                "entry_node": "NLU",
                "nodes_walked": ["analysis.Start"],
                "reached_terminal": True,
                "subflow_tool_calls": 1,
                "mechanism_evidence": [],
                "gate_or_redline_in_subflow": False,
            }
        ],
    }
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = update_tool.append_render_claim(tmp_path, claim_payload("Delegate"))

    assert result["status"] == "ok"
    assert "nested delegation return" in " ".join(result["warnings"])


def test_legacy_flat_parent_trace_is_allowed_after_verified_descendants(tmp_path):
    update_tool = load_tool("execute_engine_update_index_nested_flat", "agent_update_index.py")
    write_nested_runtime_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_status"]["Delegate"]["sub_delegation_trace"] = {
        "resolved_module_path": "analysis.aisop.json",
        "nodes_walked": ["analysis.Start"],
        "reached_terminal": True,
        "subflow_tool_calls": 1,
    }
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = update_tool.append_render_claim(tmp_path, claim_payload("Delegate"))

    assert result["status"] == "ok"
    assert "nested delegation return" in " ".join(result["warnings"])


def test_parent_trace_cannot_relabel_unrelated_later_node_as_descendant(tmp_path):
    update_tool = load_tool("execute_engine_update_index_nested_scope", "agent_update_index.py")
    write_nested_runtime_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_status"]["Delegate"]["sub_delegation_trace"] = {
        "resolved_module_path": "analysis.aisop.json",
        "nodes_walked": ["analysis.Start", "SaveHistory"],
        "reached_terminal": True,
        "subflow_tool_calls": 1,
    }
    index["nodes_in_path"].append("SaveHistory")
    index["nodes_status"]["SaveHistory"] = {
        "status": "PASS",
        "next_node_plan": canonical_plan("SaveHistory"),
    }
    index["current_node"] = "SaveHistory"
    index["last_completed_node"] = "SaveHistory"
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = update_tool.append_render_claim(tmp_path, claim_payload("Delegate"))

    assert result["status"] == "error"
    assert "backfill refused" in " ".join(result["errors"])


def test_parallel_wave_completion_does_not_look_like_late_backfill(tmp_path):
    update_tool = load_tool("execute_engine_update_index_parallel", "agent_update_index.py")
    write_runtime_index(tmp_path, later_started=True)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["parallel_waves"] = [{"wave_index": 0, "nodes": ["Start", "NLU"]}]
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = update_tool.append_render_claim(tmp_path, claim_payload("Start"))

    assert result["status"] == "ok"


def test_generic_merge_rejects_reserved_writers_but_keeps_extensibility(tmp_path):
    update_tool = load_tool("execute_engine_update_index_reserved", "agent_update_index.py")
    write_runtime_index(tmp_path)

    reserved = update_tool.update_index(
        tmp_path,
        {"delivery_observation": {"status": "PASS"}},
    )
    reserved_dispatch = update_tool.update_index(
        tmp_path,
        {"dispatch_audit": {"severity": "OK"}},
    )
    reserved_engine_self = update_tool.update_index(
        tmp_path,
        {"engine_self_status": {"Router.match": "PASS"}},
    )
    reserved_terminal_truth = update_tool.update_index(
        tmp_path,
        {"terminal_summary_truth": {"timeout_status": "PASS"}},
    )
    reserved_functional_alias = update_tool.update_index(
        tmp_path,
        {"functional_status": "PASS"},
    )
    nested_claim = update_tool.update_index(
        tmp_path,
        {"nodes_status": {"Start": {"node_summary_rendered": True}}},
    )
    nested_readiness = update_tool.update_index(
        tmp_path,
        {"nodes_status": {"Start": {"node_render_readiness": {"status": "READY"}}}},
    )
    ordinary = update_tool.update_index(
        tmp_path,
        {"future_extension": {"enabled": True}},
    )

    assert reserved["status"] == "error"
    assert reserved_dispatch["status"] == "error"
    assert reserved_engine_self["status"] == "error"
    assert reserved_terminal_truth["status"] == "error"
    assert reserved_functional_alias["status"] == "error"
    assert nested_claim["status"] == "error"
    assert nested_readiness["status"] == "error"
    assert ordinary["status"] == "ok"
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    assert index["future_extension"] == {"enabled": True}
    assert index["delivery_observation"]["status"] == "UNVERIFIED"
    assert "engine_self_status" not in index
    assert "functional_status" not in index


def test_append_only_engine_claim_survives_legacy_mirror_divergence(tmp_path):
    dispatch_audit = load_tool(
        "execute_engine_dispatch_audit_authoritative_events",
        "dispatch_audit.py",
    )
    write_consistent_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    events = []
    for sequence, node in enumerate(
        (
            "Router.match",
            "Router.cache-setup",
            "programExec.dispatch-plan",
            "Router.execution-summary",
        ),
        start=1,
    ):
        claim = index["engine_self_status"][node][
            "node_info_hard_format_claim"
        ]
        claimed_at = f"2026-07-27T00:00:0{sequence}+00:00"
        event = {
            "node": node,
            "sequence": sequence,
            "phase": "after_public_node_info",
            "executor_claimed_rendered": True,
            "claim_scope": "executor_self_report",
            "claimed_at": claimed_at,
            "provenance_owner": "agent_update_index",
            "claim": dict(claim),
        }
        events.append(event)
        claim.update(
            {
                "claim_sequence": sequence,
                "claimed_at": claimed_at,
                "provenance_owner": "agent_update_index",
            }
        )
    index["render_claim_events"] = {"business": [], "engine_self": events}
    index["engine_self_status"]["Router.match"] = "PASS"
    index_path.write_text(json.dumps(index), encoding="utf-8")

    counts, violations = dispatch_audit.verify_render_claim_consistency(
        str(tmp_path),
        "unused",
    )

    assert counts["status"] == "CONSISTENT"
    assert counts["severity"] == "WARN"
    assert counts["engine_self_block_missing"] == 0
    assert counts["engine_self_claims_from_ledger"] == 4
    assert counts["engine_self_mirror_divergences"] == 1
    assert counts["claim_violations"] == 0
    assert [item["violation_type"] for item in violations] == [
        "ENGINE_SELF_MIRROR_DIVERGENCE"
    ]


def test_generic_merge_rejects_matched_completion_and_caller_timestamp(tmp_path):
    update_tool = load_tool("execute_engine_update_index_completion_owner", "agent_update_index.py")
    write_runtime_index(tmp_path)

    result = update_tool.update_index(
        tmp_path,
        {
            "status": "completed",
            "execution_mode": "normal",
            "execution_complete": True,
            "completed_at": "2099-01-01T00:00:00Z",
        },
    )

    assert result["status"] == "error"
    assert "status=completed is tool-owned" in " ".join(result["errors"])
    assert "completed_at is tool-owned" in " ".join(result["errors"])
    persisted = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    assert persisted["status"] == "in_progress"
    assert "completed_at" not in persisted


def test_no_match_direct_reply_uses_tool_owned_completion_timestamp(tmp_path):
    update_tool = load_tool("execute_engine_update_index_direct_reply_time", "agent_update_index.py")
    write_runtime_index(tmp_path)
    direct_reply_staging = tmp_path / "_tmp_direct_reply.json"
    direct_reply_staging.write_text("{}", encoding="utf-8")
    other_staging = tmp_path / "_tmp_route.json"
    other_staging.write_text("{}", encoding="utf-8")
    retained = tmp_path / "result.json"
    retained.write_text("{}", encoding="utf-8")

    result = update_tool.update_index(
        tmp_path,
        {
            "status": "completed",
            "route": "no_match",
            "execution_mode": "direct_reply",
            "ai_response": "🤖 精确直答。",
            "completed_at": "2099-01-01T00:00:00Z",
        },
    )
    persisted = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert persisted["execution_complete"] is True
    assert persisted["completed_at"] != "2099-01-01T00:00:00Z"
    assert persisted["completed_at"].endswith("+00:00")
    assert result["staging_cleanup"]["removed_files"] == 2
    assert result["staging_cleanup"]["removed_bytes"] == 4
    assert not direct_reply_staging.exists()
    assert not other_staging.exists()
    assert retained.exists()


def test_v621_direct_reply_rejects_legacy_envelope_and_preserves_v2_bytes(tmp_path):
    update_tool = load_tool("execute_engine_v621_direct_reply_envelope", "agent_update_index.py")
    write_runtime_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["engine_version"] = "6.21.0"
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")

    legacy = update_tool.update_index(
        tmp_path,
        {
            "status": "completed",
            "route": "no_match",
            "execution_mode": "direct_reply",
            "ai_response": "🤖 旧直答。",
        },
    )
    assert legacy["status"] == "error"
    assert any("DIRECT_REPLY_HUMAN_OUTPUT_PREFIX_INVALID" in item for item in legacy["errors"])

    exact = (
        "·····\n\n🤖\n没有匹配的程序。\n\n"
        "AI生成内容\nAlign Axiom 0: Human Sovereignty and Wellbeing\n\n·····\n"
    )
    accepted = update_tool.update_index(
        tmp_path,
        {
            "status": "completed",
            "route": "no_match",
            "execution_mode": "direct_reply",
            "ai_response": exact,
        },
    )
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    assert accepted["status"] == "ok"
    assert persisted["ai_response"] == exact


def test_executor_cannot_fabricate_physical_provider_tool_count(tmp_path):
    update_tool = load_tool("execute_engine_update_index_metrics", "agent_update_index.py")
    write_runtime_index(tmp_path)

    fabricated_metrics = complete_execution_metrics()
    fabricated_metrics["physical_provider_tool_calls"] = 9
    fabricated = update_tool.update_index(
        tmp_path,
        {"execution_metrics": fabricated_metrics},
    )
    honest_metrics = complete_execution_metrics()
    honest_unknown = update_tool.update_index(
        tmp_path,
        {"execution_metrics": honest_metrics},
    )

    assert fabricated["status"] == "error"
    assert "dedicated independent telemetry writer" in " ".join(
        fabricated["errors"]
    )
    assert honest_unknown["status"] == "ok"
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    assert index["execution_metrics"] == honest_metrics


def test_execution_metrics_require_complete_consistent_terminal_evidence(tmp_path):
    update_tool = load_tool(
        "execute_engine_update_index_metrics_shape",
        "agent_update_index.py",
    )
    write_runtime_index(tmp_path)

    incomplete = update_tool.update_index(
        tmp_path,
        {
            "execution_metrics": {
                "logical_node_tool_calls": 1,
                "physical_provider_tool_calls": None,
            }
        },
    )
    inconsistent_metrics = complete_execution_metrics()
    inconsistent_metrics["logical_node_tool_calls"] = 2
    inconsistent = update_tool.update_index(
        tmp_path,
        {"execution_metrics": inconsistent_metrics},
    )

    assert incomplete["status"] == "error"
    assert "missing required fields" in " ".join(incomplete["errors"])
    assert inconsistent["status"] == "error"
    assert "must equal the per-node sum" in " ".join(inconsistent["errors"])


def test_dedicated_plan_writer_rejects_incomplete_and_generic_writes(tmp_path):
    update_tool = load_tool("execute_engine_update_index_plan", "agent_update_index.py")
    write_runtime_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_status"]["Start"] = {}
    index["last_completed_node"] = None
    index_path.write_text(json.dumps(index), encoding="utf-8")

    incomplete = update_tool.persist_next_node_plan(
        tmp_path,
        {
            "node": "Start",
            "execute_mode": "inline",
            "expected_agent_id": "inline_planned",
            "planned_action": "Receive the request",
        },
    )
    generic = update_tool.update_index(
        tmp_path,
        {"nodes_status": {"Start": {"next_node_plan": canonical_plan("Start")}}},
    )
    complete = update_tool.persist_next_node_plan(
        tmp_path,
        canonical_plan("Start"),
    )

    assert incomplete["status"] == "error"
    assert "missing canonical keys" in " ".join(incomplete["errors"])
    assert generic["status"] == "error"
    assert "dedicated tool writer" in " ".join(generic["errors"])
    assert complete["status"] == "ok"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    assert index["nodes_status"]["Start"]["next_node_plan"] == canonical_plan("Start")
    assert index["nodes_status"]["Start"]["next_node_plan_persistence"] == {
        "phase": "before_execution",
        "persisted_at": complete["persisted_at"],
        "provenance_owner": "agent_update_index",
        "dispatch_bound": True,
    }


def test_dedicated_plan_writer_rejects_noncanonical_plan_fields(tmp_path):
    update_tool = load_tool("execute_engine_update_index_plan_unknown", "agent_update_index.py")
    write_runtime_index(tmp_path)
    plan = canonical_plan("Start")
    plan["executor_observed"] = True

    result = update_tool.persist_next_node_plan(tmp_path, plan)

    assert result["status"] == "error"
    assert "non-canonical keys" in " ".join(result["errors"])


def test_dedicated_plan_writer_refuses_late_backfill(tmp_path):
    update_tool = load_tool("execute_engine_plan_late", "agent_update_index.py")
    write_runtime_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_status"]["Start"].pop("next_node_plan")
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = update_tool.persist_next_node_plan(tmp_path, canonical_plan("Start"))

    assert result["status"] == "error"
    assert "PLAN_LATE_PERSISTENCE_REFUSED" in " ".join(result["errors"])


def test_run_finalization_guard_checks_contract_fields_and_provenance():
    update_tool = load_tool(
        "execute_engine_run_finalization_unit",
        "agent_update_index.py",
    )
    required = (
        "nodes_complete",
        "circuit_breaker_state",
        "last_completed_node",
        "dispatch_accounting",
        "intent",
        "functional_execution_status",
        "result_summary",
    )
    for mode in ("normal", "node"):
        valid = matched_terminal_index(loading_mode=mode)
        assert update_tool._run_finalization_state_errors(valid) == []
        for key in required:
            candidate = dict(valid)
            candidate.pop(key)
            errors = update_tool._run_finalization_state_errors(candidate)
            assert any(f"missing {key}" in error for error in errors)

    invalid = matched_terminal_index()
    invalid["engine_file"] = "D:/engine/node_engine.aisop.json"
    assert any(
        "invalid engine_file" in error
        for error in update_tool._run_finalization_state_errors(invalid)
    )
    for key in ("engine_file", "entry_path", "package_name"):
        invalid = matched_terminal_index()
        invalid.pop(key)
        errors = update_tool._run_finalization_state_errors(invalid)
        assert any(f"invalid {key}" in error for error in errors)
    invalid = matched_terminal_index()
    invalid["nodes_complete"] = 2
    invalid["last_completed_node"] = "NLU"
    invalid["circuit_breaker_state"] = "unknown"
    invalid["execution_metrics"] = complete_execution_metrics(
        functional_status="PARTIAL"
    )
    errors = update_tool._run_finalization_state_errors(invalid)
    for key in (
        "nodes_complete",
        "last_completed_node",
        "circuit_breaker_state",
        "functional_execution_status",
    ):
        assert any(f"invalid {key}" in error for error in errors)

    direct = {"route": "no_match", "execution_mode": "direct_reply"}
    assert update_tool._run_finalization_state_errors(direct) == []
    lite = matched_terminal_index(loading_mode="lite")
    lite.pop("circuit_breaker_state")
    assert update_tool._run_finalization_state_errors(lite) == []


@pytest.mark.parametrize(
    "mutate",
    (
        lambda index: index.pop("loading_mode"),
        lambda index: index.update(loading_mode="Normal"),
        lambda index: index.update(loading_mode="unknown"),
        lambda index: index.pop("execution_mode"),
        lambda index: index.update(execution_mode="direct_reply"),
    ),
)
def test_matched_run_mode_corruption_cannot_bypass_run_finalization(mutate):
    update_tool = load_tool(
        "execute_engine_run_mode_fail_closed",
        "agent_update_index.py",
    )
    candidate = matched_terminal_index()
    mutate(candidate)
    errors = update_tool._run_finalization_state_errors(candidate)
    assert errors == [
        "RUN_FINALIZATION_STATE_INCOMPLETE: RUN_MODE_CLASSIFICATION_INVALID"
    ]


def test_matched_null_circuit_breaker_state_is_rejected():
    update_tool = load_tool(
        "execute_engine_null_circuit_breaker_rejected",
        "agent_update_index.py",
    )
    candidate = matched_terminal_index()
    candidate["circuit_breaker_state"] = None
    assert any(
        "invalid circuit_breaker_state" in error
        for error in update_tool._run_finalization_state_errors(candidate)
    )


def test_terminal_accounting_and_summary_share_run_finalization_guard(tmp_path):
    update_tool = load_tool(
        "execute_engine_run_finalization_integration",
        "agent_update_index.py",
    )
    write_runtime_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    terminal = matched_terminal_index()
    terminal.pop("nodes_status")
    terminal.pop("nodes_in_path")
    index.update(terminal)
    index_path.write_text(json.dumps(index), encoding="utf-8")

    assert update_tool.append_render_claim(
        tmp_path,
        claim_payload("Start"),
    )["status"] == "ok"
    for node in ("Router.match", "Router.cache-setup", "programExec.dispatch-plan"):
        payload = claim_payload(node, entity_kind="engine_self")
        if node == "programExec.dispatch-plan":
            payload["claim"]["plan_line_count"] = "N/A"
        claim_result = update_tool.append_render_claim(
            tmp_path,
            payload,
        )
        assert claim_result["status"] == "ok", claim_result

    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.pop("circuit_breaker_state")
    index_path.write_text(json.dumps(index), encoding="utf-8")
    blocked_prepare = update_tool.prepare_terminal_accounting(tmp_path)
    assert blocked_prepare["status"] == "error"
    assert any(
        "RUN_FINALIZATION_STATE_INCOMPLETE: missing circuit_breaker_state" in error
        for error in blocked_prepare["errors"]
    )

    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["circuit_breaker_state"] = "closed"
    index_path.write_text(json.dumps(index), encoding="utf-8")
    assert update_tool.prepare_terminal_accounting(tmp_path)["status"] == "ok"

    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.pop("engine_file")
    index_path.write_text(json.dumps(index), encoding="utf-8")
    summary = claim_payload("Router.execution-summary", entity_kind="engine_self")
    summary["claim"]["plan_line_count"] = "N/A"
    blocked_summary = update_tool.append_render_claim(tmp_path, summary)
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    assert blocked_summary["status"] == "error"
    assert any(
        "RUN_FINALIZATION_STATE_INCOMPLETE: invalid engine_file" in error
        for error in blocked_summary["errors"]
    )
    assert "Router.execution-summary" not in [
        event["node"]
        for event in persisted["render_claim_events"]["engine_self"]
    ]
    assert persisted.get("execution_complete") is not True


def test_waiting_user_blocks_before_run_finalization_guard(tmp_path):
    update_tool = load_tool(
        "execute_engine_run_finalization_hsaw",
        "agent_update_index.py",
    )
    write_runtime_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(matched_terminal_index())
    index.update(
        {
            "loading_mode": "normal",
            "package_name": "fixture_aiap",
            "entry_path": "D:/fixture/main.aisop.json",
            "pipeline_state": "WAITING_USER",
            "human_doubt_gate": {
                "state": "WAITING_USER",
                "execution_frozen": True,
            },
        }
    )
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = update_tool.prepare_terminal_accounting(tmp_path)

    assert result["status"] == "error"
    assert not any(
        "RUN_FINALIZATION_STATE_INCOMPLETE" in error for error in result["errors"]
    )


def test_engine_self_claims_have_a_separate_ordered_sequence(tmp_path):
    update_tool = load_tool("execute_engine_update_index_engine", "agent_update_index.py")
    write_runtime_index(tmp_path, direct_reply=True)

    assert update_tool.append_render_claim(
        tmp_path,
        claim_payload("Start"),
    )["status"] == "ok"

    out_of_order = update_tool.append_render_claim(
        tmp_path,
        claim_payload("Router.execution-summary", entity_kind="engine_self"),
    )
    assert out_of_order["status"] == "error"

    for node in (
        "Router.match",
        "Router.cache-setup",
        "programExec.dispatch-plan",
    ):
        result = update_tool.append_render_claim(
            tmp_path,
            claim_payload(node, entity_kind="engine_self"),
        )
        assert result["status"] == "ok"

    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    index["execution_metrics"] = complete_execution_metrics()
    (tmp_path / "_index.json").write_text(json.dumps(index), encoding="utf-8")
    prepared = update_tool.prepare_terminal_accounting(tmp_path)
    assert prepared["status"] == "ok"
    assert prepared["accounting"]["status"] == "READY_FOR_SUMMARY"
    assert prepared["accounting"]["claims_recorded_now"] == 4
    assert prepared["accounting"]["expected_total_after_summary"] == 5
    assert prepared["terminal_summary_truth"] == {
        "snapshot_phase": "pre_Router.execution-summary",
        "logical_node_tool_calls": 1,
        "logical_node_tool_calls_bound": "EXACT",
        "logical_node_tool_calls_bound_reason": None,
        "physical_provider_tool_calls": None,
        "tool_count_scope": "logical_node_tool_calls",
        "timeout_status": "NOT_EVALUATED",
        "timeout_status_counts": {
            "PASS": 0,
            "FAIL": 0,
            "NOT_EVALUATED": 1,
        },
        "l0_boundary_delivery_status": "UNVERIFIED",
        "post_persistence_l2b_status_at_render": "PENDING",
        "node_cache_integrity": {
            "status": "NOT_EVALUATED",
            "checked_nodes": 0,
            "mismatch_nodes": [],
            "provenance_owner": "agent_update_index",
        },
        "provenance_owner": "agent_update_index",
    }
    staging_file = tmp_path / "_tmp_summary_claim.json"
    staging_file.write_text("{}", encoding="utf-8")
    staging_text = tmp_path / "_tmp_plan_Start.txt"
    staging_text.write_text("temporary plan", encoding="utf-8")
    retained_file = tmp_path / "result.json"
    retained_file.write_text("{}", encoding="utf-8")
    summary_payload = claim_payload(
        "Router.execution-summary",
        entity_kind="engine_self",
    )
    summary_payload["claim"]["plan_line_count"] = "N/A"
    final = update_tool.append_render_claim(tmp_path, summary_payload)
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    assert final["status"] == "ok"
    assert final["completion_finalized"] is True
    assert [event["sequence"] for event in index["render_claim_events"]["engine_self"]] == [
        1,
        2,
        3,
        4,
    ]
    assert [
        event["node"] for event in index["render_claim_events"]["business"]
    ] == ["Start"]
    assert index["render_claim_accounting"]["status"] == "CONSISTENT"
    assert index["render_claim_accounting"]["expected_total_after_summary"] == 5
    assert index["status"] == "completed"
    assert index["execution_complete"] is True
    assert index["last_completed_node"] == "Start"
    assert index["functional_execution_status"] == "PASS"
    assert index["completed_at"].endswith("+00:00")
    assert final["staging_cleanup"]["removed_files"] == 2
    assert not staging_file.exists()
    assert not staging_text.exists()
    assert retained_file.exists()


def test_summary_claim_refuses_any_unfinished_selected_node(tmp_path):
    update_tool = load_tool(
        "execute_engine_summary_unfinished_gate",
        "agent_update_index.py",
    )
    write_runtime_index(tmp_path, direct_reply=True)
    assert update_tool.append_render_claim(
        tmp_path,
        claim_payload("Start"),
    )["status"] == "ok"
    index_path = tmp_path / "_index.json"
    for node in (
        "Router.match",
        "Router.cache-setup",
        "programExec.dispatch-plan",
    ):
        payload = claim_payload(node, entity_kind="engine_self")
        assert update_tool.append_render_claim(tmp_path, payload)["status"] == "ok"

    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["execution_metrics"] = complete_execution_metrics()
    index_path.write_text(json.dumps(index), encoding="utf-8")
    assert update_tool.prepare_terminal_accounting(tmp_path)["status"] == "ok"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_in_path"].append("NLU")
    index["nodes_status"]["NLU"] = {"status": "RUNNING"}
    index["dispatch_plan"]["NLU"] = {
        "execute_mode": "inline",
        "expected_agent_id": "inline_planned",
    }
    index_path.write_text(json.dumps(index), encoding="utf-8")
    summary = claim_payload("Router.execution-summary", entity_kind="engine_self")
    summary["claim"]["plan_line_count"] = "N/A"

    result = update_tool.append_render_claim(tmp_path, summary)
    persisted = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "error"
    assert "unfinished nodes: NLU" in " ".join(result["errors"])
    assert persisted.get("execution_complete") is not True
    assert "Router.execution-summary" not in [
        event["node"]
        for event in persisted["render_claim_events"]["engine_self"]
    ]


def test_summary_claim_terminalizes_critical_dispatch_as_failed(tmp_path):
    update_tool = load_tool(
        "execute_engine_update_index_dispatch_failure",
        "agent_update_index.py",
    )
    write_runtime_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(
        {
            "loading_mode": "normal",
            "execution_mode": "normal",
            "package_name": "fixture_aiap",
            "entry_path": "D:/fixture/main.aisop.json",
            "engine_file": "D:/engine/normal_engine.aisop.json",
            "dispatch_audit": {
                "audit_version": "6.14.13",
                "audit_stage": "post-execution",
                "total_nodes": 1,
                "integrity_violations": 1,
                "legit_fallbacks": 0,
                "illegitimate_fallbacks": 0,
                "severity": "CRITICAL",
                "audited_at": "2026-07-28T00:00:00+00:00",
            },
        }
    )
    index_path.write_text(json.dumps(index), encoding="utf-8")
    staging_json = tmp_path / "_tmp_failed_summary.json"
    staging_text = tmp_path / "_tmp_failed_plan.txt"
    retained = tmp_path / "dispatch_audit.json"
    staging_json.write_text("{}", encoding="utf-8")
    staging_text.write_text("temporary", encoding="utf-8")
    retained.write_text("{}", encoding="utf-8")

    assert update_tool.append_render_claim(
        tmp_path,
        claim_payload("Start"),
    )["status"] == "ok"
    for node in (
        "Router.match",
        "Router.cache-setup",
        "programExec.dispatch-plan",
    ):
        payload = claim_payload(node, entity_kind="engine_self")
        if node == "programExec.dispatch-plan":
            payload["claim"]["plan_line_count"] = "N/A"
        assert update_tool.append_render_claim(
            tmp_path,
            payload,
        )["status"] == "ok"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    terminal = matched_terminal_index()
    index.update(
        {
            key: value
            for key, value in terminal.items()
            if key not in {"nodes_status", "nodes_in_path", "selected_outer_occurrences"}
        }
    )
    index_path.write_text(json.dumps(index), encoding="utf-8")
    assert update_tool.prepare_terminal_accounting(tmp_path)["status"] == "ok"
    summary_payload = claim_payload(
        "Router.execution-summary",
        entity_kind="engine_self",
    )
    summary_payload["claim"]["plan_line_count"] = "N/A"

    result = update_tool.append_render_claim(tmp_path, summary_payload)
    persisted = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert result["completion_finalized"] is False
    assert result["terminal_finalized"] is True
    assert result["terminal_failure_code"] == "DISPATCH_AUDIT_CRITICAL"
    assert persisted["status"] == "failed"
    assert persisted["pipeline_state"] == "FAILED"
    assert persisted["execution_complete"] is False
    assert persisted["functional_execution_status"] == "PASS"
    assert persisted["failure_code"] == "DISPATCH_AUDIT_CRITICAL"
    assert persisted["render_claim_accounting"]["status"] == "CONSISTENT"
    assert result["staging_cleanup"]["removed_files"] == 2
    assert not staging_json.exists()
    assert not staging_text.exists()
    assert retained.exists()


def test_governance_verification_requires_dedicated_writer(tmp_path):
    update_tool = load_tool(
        "execute_engine_update_index_governance_writer",
        "agent_update_index.py",
    )
    write_runtime_index(tmp_path)
    evidence = governance_evidence()

    generic = update_tool.update_index(
        tmp_path,
        {"pipeline_metadata": {"governance_hash_verification": evidence}},
    )
    dedicated = update_tool.persist_governance_verification(tmp_path, evidence)
    persisted = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    assert generic["status"] == "error"
    assert "reserved lifecycle" in " ".join(generic["errors"])
    assert dedicated["status"] == "ok"
    assert persisted["pipeline_metadata"]["governance_hash_verification"] == evidence


def test_summary_claim_terminalizes_missing_governance_proof(tmp_path):
    update_tool = load_tool(
        "execute_engine_update_index_governance_failure",
        "agent_update_index.py",
    )
    write_runtime_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(
        {
            "loading_mode": "normal",
            "execution_mode": "normal",
            "package_name": "fixture_aiap",
            "entry_path": "D:/fixture/main.aisop.json",
            "engine_file": "D:/engine/normal_engine.aisop.json",
            "dispatch_audit": {
                "audit_version": "6.14.21",
                "audit_stage": "post-execution",
                "total_nodes": 1,
                "integrity_violations": 0,
                "legit_fallbacks": 0,
                "illegitimate_fallbacks": 0,
                "severity": "OK",
                "audited_at": "2026-07-31T00:00:00+00:00",
            },
        }
    )
    index_path.write_text(json.dumps(index), encoding="utf-8")
    assert update_tool.append_render_claim(
        tmp_path,
        claim_payload("Start"),
    )["status"] == "ok"
    for node in (
        "Router.match",
        "Router.cache-setup",
        "programExec.dispatch-plan",
    ):
        payload = claim_payload(node, entity_kind="engine_self")
        if node == "programExec.dispatch-plan":
            payload["claim"]["plan_line_count"] = "N/A"
        assert update_tool.append_render_claim(tmp_path, payload)["status"] == "ok"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    terminal = matched_terminal_index()
    index.update(
        {
            key: value
            for key, value in terminal.items()
            if key not in {"nodes_status", "nodes_in_path", "selected_outer_occurrences"}
        }
    )
    index_path.write_text(json.dumps(index), encoding="utf-8")
    assert update_tool.prepare_terminal_accounting(tmp_path)["status"] == "ok"
    summary_payload = claim_payload(
        "Router.execution-summary",
        entity_kind="engine_self",
    )
    summary_payload["claim"]["plan_line_count"] = "N/A"

    result = update_tool.append_render_claim(tmp_path, summary_payload)
    persisted = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert result["terminal_failure_code"] == "GOVERNANCE_HASH_VERIFICATION_REQUIRED"
    assert persisted["status"] == "failed"
    assert persisted["functional_execution_status"] == "PASS"
    assert persisted["failure_code"] == "GOVERNANCE_HASH_VERIFICATION_REQUIRED"


def test_terminal_summary_truth_never_upgrades_unknown_timeout_or_tool_counts():
    update_tool = load_tool(
        "execute_engine_terminal_summary_truth",
        "agent_update_index.py",
    )
    index = {
        "nodes_in_path": ["Start", "NLU"],
        "nodes_status": {
            "Start": {
                "status": "PASS",
                "node_render_readiness": {
                    "timing_observation": {"timeout_status": "PASS"}
                },
            },
            "NLU": {"status": "PASS"},
        },
        "execution_metrics": {
            "logical_node_tool_calls": 4,
            "physical_provider_tool_calls": None,
        },
    }

    truth = update_tool._build_terminal_summary_truth(index)

    assert truth["logical_node_tool_calls"] == 4
    assert truth["physical_provider_tool_calls"] is None
    assert truth["timeout_status"] == "NOT_EVALUATED"
    assert truth["timeout_status_counts"] == {
        "PASS": 1,
        "FAIL": 0,
        "NOT_EVALUATED": 1,
    }
    assert truth["l0_boundary_delivery_status"] == "UNVERIFIED"
    assert truth["post_persistence_l2b_status_at_render"] == "PENDING"


def test_lite_engine_self_sequence_omits_dispatch_plan(tmp_path):
    update_tool = load_tool("execute_engine_update_index_lite", "agent_update_index.py")
    dispatch_audit = load_tool("execute_engine_dispatch_audit_lite", "dispatch_audit.py")
    write_runtime_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(
        {
            "loading_mode": "lite",
            "execution_mode": "lite",
            "package_name": "fixture_aiap",
            "entry_path": "D:/fixture/main.aisop.json",
            "status": "completed",
            "l10_audit": {"Real Done Flow": {}},
            "nodes_status": {},
        }
    )
    index_path.write_text(json.dumps(index), encoding="utf-8")

    for node in ("Router.match", "Router.cache-setup"):
        assert update_tool.append_render_claim(
            tmp_path,
            claim_payload(node, entity_kind="engine_self"),
        )["status"] == "ok"
    assert update_tool.prepare_terminal_accounting(tmp_path)["status"] == "ok"
    summary_payload = claim_payload(
        "Router.execution-summary",
        entity_kind="engine_self",
    )
    summary_payload["claim"]["plan_line_count"] = "N/A"
    assert update_tool.append_render_claim(tmp_path, summary_payload)["status"] == "ok"

    counts, violations = dispatch_audit.verify_render_claim_consistency(
        str(tmp_path),
        "unused",
    )
    index = json.loads(index_path.read_text(encoding="utf-8"))

    assert violations == []
    assert counts["status"] == "CONSISTENT"
    assert counts["engine_self_blocks_expected"] == 3
    assert [event["node"] for event in index["render_claim_events"]["engine_self"]] == [
        "Router.match",
        "Router.cache-setup",
        "Router.execution-summary",
    ]


def test_duplicate_concurrent_claim_has_one_winner(tmp_path):
    update_tool = load_tool("execute_engine_update_index_concurrent", "agent_update_index.py")
    write_runtime_index(tmp_path)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(
            executor.map(
                lambda _: update_tool.append_render_claim(tmp_path, claim_payload()),
                range(2),
            )
        )

    assert sorted(result["status"] for result in results) == ["error", "ok"]
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    assert len(index["render_claim_events"]["business"]) == 1


def test_audit_tool_persists_reserved_result_without_upgrading_delivery(tmp_path):
    dispatch_audit = load_tool("execute_engine_dispatch_audit_persist", "dispatch_audit.py")
    write_consistent_index(tmp_path)
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    index.update(
        {
            "engine_version": "6.14.0",
            "user_message": "sanitized",
            "status": "completed",
            "started_at": "2026-07-24T00:00:00+00:00",
            "cache_schema_version": "1.0",
            "trace_id": "test-trace",
            "delivery_observation": {
                "status": "UNVERIFIED",
                "observer": None,
                "observation_level": None,
                "expected_node_blocks": None,
                "observed_node_blocks": None,
            },
        }
    )
    (tmp_path / "_index.json").write_text(json.dumps(index), encoding="utf-8")
    counts, violations = dispatch_audit.verify_render_claim_consistency(
        str(tmp_path),
        "unused",
    )
    summary = dict(counts)
    summary["violations"] = violations

    dispatch_audit.persist_render_claim_consistency(str(tmp_path), summary)
    persisted = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    assert persisted["render_claim_consistency_audit"]["status"] == "CONSISTENT"
    assert persisted["render_claim_consistency_audit"]["proves_soulbot_received"] is False
    assert persisted["render_coverage_audit"]["deprecated"] is True
    assert persisted["render_coverage_audit"]["proves_delivery"] is False
    assert persisted["delivery_observation"]["status"] == "UNVERIFIED"


def test_dispatch_audit_persists_tool_owned_result_without_upgrading_delivery(tmp_path):
    dispatch_audit = load_tool(
        "execute_engine_dispatch_audit_reserved_persist",
        "dispatch_audit.py",
    )
    write_runtime_index(tmp_path)
    summary = {
        "audit_version": "6.14.1",
        "audit_stage": "post-execution",
        "total_nodes": 2,
        "integrity_violations": 0,
        "legit_fallbacks": 0,
        "illegitimate_fallbacks": 0,
        "fallback_rate_pct": 0.0,
        "integrity_rate_pct": 0.0,
        "illegitimate_rate_pct": 0.0,
        "severity": "OK",
    }

    authoritative = dispatch_audit.persist_dispatch_audit(str(tmp_path), summary)
    persisted = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    assert authoritative["severity"] == "OK"
    assert authoritative["audited_at"].endswith("+00:00")
    assert persisted["dispatch_audit"] == authoritative
    assert persisted["delivery_observation"]["status"] == "UNVERIFIED"


def test_generic_merge_derives_functional_status_from_metrics(tmp_path):
    update_tool = load_tool(
        "execute_engine_update_index_functional_status",
        "agent_update_index.py",
    )
    write_runtime_index(tmp_path)

    result = update_tool.update_index(
        tmp_path,
        {"execution_metrics": complete_execution_metrics(functional_status="PARTIAL")},
    )
    persisted = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert persisted["functional_execution_status"] == "PARTIAL"


def test_mark_completed_assigns_one_tool_timestamp(tmp_path):
    update_tool = load_tool("execute_engine_update_index_completed_at", "agent_update_index.py")
    write_runtime_index(tmp_path, direct_reply=True)

    first = update_tool.update_index(tmp_path, {}, mark_completed=True)
    first_index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    second = update_tool.update_index(tmp_path, {}, mark_completed=True)
    second_index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    assert first["status"] == second["status"] == "ok"
    assert first_index["status"] == "completed"
    assert first_index["current_node"] is None
    assert first_index["completed_at"].endswith("+00:00")
    assert second_index["completed_at"] == first_index["completed_at"]


def test_mark_completed_clears_superseded_terminal_failure_metadata(tmp_path):
    update_tool = load_tool(
        "execute_engine_update_index_completed_retry",
        "agent_update_index.py",
    )
    write_runtime_index(tmp_path, direct_reply=True)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(
        {
            "status": "failed",
            "pipeline_state": "FAILED",
            "failure_code": "GOVERNANCE_HASH_VERIFICATION_REQUIRED",
            "terminal_reason": "GOVERNANCE_HASH_VERIFICATION_REQUIRED",
            "failed_at": "2026-08-31T14:05:37+00:00",
        }
    )
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = update_tool.update_index(tmp_path, {}, mark_completed=True)
    persisted = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert persisted["status"] == "completed"
    assert persisted["pipeline_state"] == "COMPLETED"
    assert "failure_code" not in persisted
    assert "terminal_reason" not in persisted
    assert "failed_at" not in persisted


def test_mark_completed_refuses_normal_run_without_post_dispatch_audit(tmp_path):
    update_tool = load_tool(
        "execute_engine_update_index_completed_dispatch_gate",
        "agent_update_index.py",
    )
    write_runtime_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["loading_mode"] = "normal"
    index["execution_mode"] = "normal"
    index["package_name"] = "fixture_aiap"
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = update_tool.update_index(tmp_path, {}, mark_completed=True)
    persisted = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "error"
    assert "DISPATCH_AUDIT_REQUIRED" in " ".join(result["errors"])
    assert persisted["status"] == "in_progress"


# --------------------------------------------------------------------------
# B1 (v6.16.0): late render-claim backfill for a sibling descendant inside the
# SAME parent sub_delegation_trace. Cross-parent, no-parent-authority, and
# no-real-render-evidence backfill all stay refused.
# --------------------------------------------------------------------------
_B1_PATH = ["Delegate", "sub.A__at__Delegate", "sub.B__at__Delegate"]


def _write_b1_sibling_evidence(
    cache_dir: Path,
    *,
    parent_trace_nodes: list[str] | None = None,
    include_parent_trace: bool = True,
    reached_terminal: bool = True,
    prepare_render: bool = True,
) -> None:
    """Two nested descendants of one parent; the second already started."""
    update_tool = load_tool("b1_sibling_setup", "agent_update_index.py")
    index = {
        "engine_version": "6.14.19",
        "user_message": "sanitized",
        "status": "in_progress",
        "started_at": "2026-08-01T00:00:00+00:00",
        "cache_schema_version": "1.0",
        "trace_id": "test-trace",
        "user_language": "zh",
        "aiap_name": "fixture_aiap",
        "package_name": "fixture_aiap",
        "nodes_in_path": list(_B1_PATH),
        "current_node": "Delegate",
        "last_completed_node": "Delegate",
        "dispatch_plan": {
            "Delegate": {
                "execute_mode": "inline",
                "expected_agent_id": "inline_planned",
                "delegates": [
                    {"resolved_module_path": "sub.aisop.json", "entry_node": "Start"}
                ],
            },
            "sub.A__at__Delegate": {
                "execute_mode": "inline",
                "expected_agent_id": "inline_planned",
                "execution_scope": "nested_same_executor",
            },
            "sub.B__at__Delegate": {
                "execute_mode": "inline",
                "expected_agent_id": "inline_planned",
                "execution_scope": "nested_same_executor",
            },
        },
        "nodes_status": {},
        "delivery_observation": {
            "status": "UNVERIFIED",
            "observer": None,
            "observation_level": None,
            "expected_node_blocks": None,
            "observed_node_blocks": None,
        },
    }
    walked = _B1_PATH[1:] if parent_trace_nodes is None else parent_trace_nodes
    trace = {
        "node": "Delegate",
        "delegations": [
            {
                "resolved_module_path": "sub.aisop.json",
                "nodes_walked": walked,
                "reached_terminal": reached_terminal,
                "subflow_tool_calls": 2,
            }
        ],
    }
    for node in _B1_PATH:
        entry = {
            "status": "PASS",
            "next_node_plan": canonical_plan(node),
            "next_node_plan_persistence": {
                "phase": "before_execution",
                "persisted_at": "2026-08-01T00:00:00+00:00",
                "provenance_owner": "agent_update_index",
                "dispatch_bound": True,
            },
        }
        if node == "Delegate" and include_parent_trace:
            entry["sub_delegation_trace"] = trace
        index["nodes_status"][node] = entry
    (cache_dir / "_index.json").write_text(json.dumps(index), encoding="utf-8")

    for node in _B1_PATH:
        cache = {
            "status": "PASS",
            "completed": True,
            "step_coverage_audit": {"status": "PASS"},
            "user_message_capture_audit": {"status": "PASS"},
        }
        if node == "Delegate" and include_parent_trace:
            cache["sub_delegation_trace"] = trace
        (cache_dir / f"fixture_aiap.{node}.json").write_text(
            json.dumps(cache), encoding="utf-8"
        )
    if prepare_render:
        assert (
            update_tool.prepare_node_render(cache_dir, "sub.A__at__Delegate")["status"]
            == "ok"
        )


def test_b1_accepts_backfill_for_a_sibling_inside_the_same_parent_trace(tmp_path):
    update_tool = load_tool("b1_sibling_positive", "agent_update_index.py")
    _write_b1_sibling_evidence(tmp_path)

    result = update_tool.append_render_claim(
        tmp_path, claim_payload("sub.A__at__Delegate")
    )
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert any(
        "same parent sub_delegation_trace" in item for item in result["warnings"]
    )
    assert index["render_claim_events"]["business"][0]["node"] == "sub.A__at__Delegate"


def test_b1_refuses_backfill_when_the_later_node_is_not_in_the_parent_trace(tmp_path):
    update_tool = load_tool("b1_sibling_cross_parent", "agent_update_index.py")
    # sub.B is a descendant of a DIFFERENT parent, so it is not a lawful sibling
    _write_b1_sibling_evidence(tmp_path, parent_trace_nodes=["sub.A__at__Delegate"])

    result = update_tool.append_render_claim(
        tmp_path, claim_payload("sub.A__at__Delegate")
    )
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    assert result["status"] == "error"
    assert "late render-claim backfill refused" in " ".join(result["errors"])
    assert index.get("render_claim_events", {}).get("business", []) == []


def test_b1_refuses_backfill_without_parent_authority(tmp_path):
    update_tool = load_tool("b1_sibling_no_parent", "agent_update_index.py")
    _write_b1_sibling_evidence(tmp_path, include_parent_trace=False)

    result = update_tool.append_render_claim(
        tmp_path, claim_payload("sub.A__at__Delegate")
    )

    assert result["status"] == "error"
    assert "late render-claim backfill refused" in " ".join(result["errors"])


def test_b1_refuses_backfill_when_the_parent_trace_is_not_terminal(tmp_path):
    update_tool = load_tool("b1_sibling_not_terminal", "agent_update_index.py")
    _write_b1_sibling_evidence(tmp_path, reached_terminal=False)

    result = update_tool.append_render_claim(
        tmp_path, claim_payload("sub.A__at__Delegate")
    )

    assert result["status"] == "error"
    assert "late render-claim backfill refused" in " ".join(result["errors"])


def test_b1_refuses_backfill_without_real_public_render_evidence(tmp_path):
    update_tool = load_tool("b1_sibling_no_render_evidence", "agent_update_index.py")
    _write_b1_sibling_evidence(tmp_path, prepare_render=False)

    result = update_tool.append_render_claim(
        tmp_path, claim_payload("sub.A__at__Delegate")
    )

    assert result["status"] == "error"
    assert "--prepare-node-render" in " ".join(result["errors"])


def test_b1_sibling_resolver_returns_nothing_for_an_unvouched_node(tmp_path):
    update_tool = load_tool("b1_sibling_resolver", "agent_update_index.py")
    _write_b1_sibling_evidence(tmp_path)
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    siblings = update_tool._sibling_descendants_within_parent(
        index, "sub.A__at__Delegate"
    )
    unvouched = update_tool._sibling_descendants_within_parent(index, "Delegate")

    assert siblings == {"sub.A__at__Delegate", "sub.B__at__Delegate"}
    assert unvouched == set()


# ---------- doc 256 layer D: score-integrity pair (v6.5.0 rank 7+8) ----------


def _terminal_ready_cache(tmp_path, update_tool, *, start_status: str = "PASS"):
    write_runtime_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    terminal = matched_terminal_index()
    terminal.pop("nodes_status")
    index.update(terminal)
    index["nodes_status"]["Start"]["status"] = start_status
    index_path.write_text(json.dumps(index), encoding="utf-8")
    assert update_tool.append_render_claim(tmp_path, claim_payload("Start"))["status"] == "ok"
    for node in ("Router.match", "Router.cache-setup", "programExec.dispatch-plan"):
        payload = claim_payload(node, entity_kind="engine_self")
        if node == "programExec.dispatch-plan":
            payload["claim"]["plan_line_count"] = "N/A"
        assert update_tool.append_render_claim(tmp_path, payload)["status"] == "ok"
    return index_path


def test_terminal_accounting_rejects_a_claimed_cache_changed_after_audit(
    tmp_path, monkeypatch
):
    update_tool = load_tool(
        "execute_engine_terminal_cache_integrity", "agent_update_index.py"
    )
    index_path = _terminal_ready_cache(tmp_path, update_tool)
    node_path = tmp_path / "fixture_aiap.Start.json"
    node_path.write_text(
        '{"status":"PASS","completed":true,"tool_calls":1}', encoding="utf-8"
    )
    digest = hashlib.sha256(node_path.read_bytes()).hexdigest()
    index = json.loads(index_path.read_text(encoding="utf-8"))
    integrity_index = json.loads(json.dumps(index))
    integrity_index["engine_version"] = "6.20.40"
    integrity_index["aiap_name"] = "fixture_aiap"
    integrity_index["nodes_status"]["Start"].update(
        {
            "tool_calls": 1,
            "node_render_readiness": {"node_cache_sha256": digest},
            "user_gate_audit": {"node_cache_sha256": digest},
        }
    )
    assert update_tool._terminal_node_cache_integrity(tmp_path, integrity_index)[
        "status"
    ] == "PASS"
    node_path.write_text(
        '{"status":"DEGRADED","completed":true,"tool_calls":1}', encoding="utf-8"
    )
    integrity = update_tool._terminal_node_cache_integrity(tmp_path, integrity_index)
    assert integrity["status"] == "FAIL" and integrity["mismatch_nodes"] == ["Start"]
    node_path.unlink()
    monkeypatch.setattr(update_tool, "_terminal_node_cache_integrity", lambda *_: integrity)
    result = update_tool.prepare_terminal_accounting(tmp_path)
    persisted = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "error"
    assert "TERMINAL_NODE_CACHE_INTEGRITY_FAIL" in result["errors"][0]
    assert persisted["terminal_summary_truth"]["node_cache_integrity"] == {
        "status": "FAIL",
        "checked_nodes": 1,
        "mismatch_nodes": ["Start"],
        "provenance_owner": "agent_update_index",
    }


def test_terminal_accounting_derives_degraded_nodes_from_nodes_status(tmp_path):
    update_tool = load_tool(
        "execute_engine_degraded_aggregate", "agent_update_index.py"
    )
    index_path = _terminal_ready_cache(tmp_path, update_tool, start_status="DEGRADED")
    result = update_tool.prepare_terminal_accounting(tmp_path)
    assert result["status"] == "ok", result
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    assert persisted["degraded_nodes_during_pipeline"] == ["Start"]


def test_terminal_accounting_omits_degraded_key_on_clean_runs(tmp_path):
    update_tool = load_tool(
        "execute_engine_degraded_aggregate_clean", "agent_update_index.py"
    )
    index_path = _terminal_ready_cache(tmp_path, update_tool, start_status="PASS")
    result = update_tool.prepare_terminal_accounting(tmp_path)
    assert result["status"] == "ok", result
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    assert "degraded_nodes_during_pipeline" not in persisted


def test_v6211_first_business_plan_fails_closed_without_engine_claims(tmp_path):
    update_tool = load_tool(
        "execute_engine_pre_business_claim_gate",
        "agent_update_index.py",
    )
    write_runtime_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["engine_version"] = "6.21.1"
    index["nodes_status"]["Start"].pop("next_node_plan")
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = update_tool.persist_next_node_plan(
        tmp_path,
        canonical_plan_v61916("Start"),
    )
    persisted = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "error"
    assert result["terminal_finalized"] is True
    assert result["terminal_failure_code"] == "PRE_BUSINESS_ENGINE_CLAIMS_INCOMPLETE"
    assert persisted["status"] == "failed"
    assert persisted["pipeline_state"] == "FAILED"
    assert persisted["failure_code"] == "PRE_BUSINESS_ENGINE_CLAIMS_INCOMPLETE"


def test_v6211_terminal_accounting_fails_closed_when_claims_are_missing(tmp_path):
    update_tool = load_tool(
        "execute_engine_terminal_claim_gate",
        "agent_update_index.py",
    )
    write_runtime_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(matched_terminal_index())
    index["engine_version"] = "6.21.1"
    index["nodes_status"]["Start"]["tool_calls"] = 1
    index["source_evidence_audit"] = {"status": "NOT_APPLICABLE"}
    index_path.write_text(json.dumps(index), encoding="utf-8")
    (tmp_path / "fixture_aiap.Start.json").write_text(
        json.dumps({"tool_calls": 1}),
        encoding="utf-8",
    )

    result = update_tool.prepare_terminal_accounting(tmp_path)
    persisted = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "error"
    assert result["terminal_finalized"] is True
    assert result["terminal_failure_code"] == "TERMINAL_RENDER_CLAIM_INCOMPLETE"
    assert persisted["status"] == "failed"
    assert persisted["execution_complete"] is False
    assert persisted["failure_code"] == "TERMINAL_RENDER_CLAIM_INCOMPLETE"


def test_v6211_final_answer_validation_is_write_once_and_hash_bound(tmp_path):
    update_tool = load_tool(
        "execute_engine_final_answer_gate",
        "agent_update_index.py",
    )
    write_runtime_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["engine_version"] = "6.21.1"
    index_path.write_text(json.dumps(index), encoding="utf-8")
    candidate = tmp_path / "_tmp_final_answer.txt"
    text = (
        "·····\n\n[AI生成内容]🤖 最终结果。    ·····  "
        "Align Axiom 0: Human Sovereignty and Wellbeing\n\n·····\n"
    )
    candidate.write_text(text, encoding="utf-8", newline="")

    prepared = update_tool.prepare_final_user_answer(tmp_path, candidate)
    assert prepared["status"] == "ok", prepared
    assert prepared["validation"]["sha256"] == hashlib.sha256(
        text.encode("utf-8")
    ).hexdigest()
    assert update_tool.prepare_final_user_answer(tmp_path, candidate)["status"] == "ok"

    candidate.write_text(text.replace("最终结果", "篡改结果"), encoding="utf-8", newline="")
    assert update_tool._final_user_answer_validation_errors(tmp_path, json.loads(
        index_path.read_text(encoding="utf-8")
    )) == ["FINAL_USER_ANSWER_VALIDATION_CANDIDATE_CHANGED"]


def test_quality_baseline_carries_the_verbatim_v650_thresholds():
    quality = json.loads(
        (ENGINE_DIR / "quality_baseline.json").read_text(encoding="utf-8")
    )
    rules = quality["score_integrity_rules"]
    cap = rules["degraded_cap"]
    assert cap["weighted_delta_max"] == 0.1
    assert cap["reconcile_delta_max"] == 0.05
    assert cap["forced_retest_threshold"] == 0.2
    assert rules["score_confidence"]["degraded_override"] == "low"
    assert rules["score_confidence"]["default"] == "high"
