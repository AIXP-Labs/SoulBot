"""Regression coverage for cache/357-358 Web findings."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from tests.test_aisop.test_execute_engine_claim_semantics import (
    canonical_plan_v61916,
    load_tool,
    write_v6_14_10_render_evidence,
)
from tests.test_aisop.test_execute_engine_router_selection_resume import (
    choice_payload,
    observe_choice,
    prepared_router_cache,
)


ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
VERSION = "6.21.12"


def _selected_route(tmp_path: Path):
    gate = load_tool("cache358_gate", "human_intent_gate.py")
    cache_dir, bindings = prepared_router_cache(tmp_path, engine_version=VERSION)
    gate.pause_with_choice(cache_dir, choice_payload(bindings, engine_version=VERSION))
    observe_choice(cache_dir)
    resumed = gate.resume_waiting_execution(cache_dir, "1", origin_channel="web")
    index_path = cache_dir / "_index.json"
    return gate, cache_dir, index_path, resumed["resume_execution_capsule"]["plan"]


def test_selected_route_atomically_commits_route_and_execution_mode(tmp_path: Path) -> None:
    gate, _, index_path, _ = _selected_route(tmp_path)
    index = json.loads(index_path.read_text(encoding="utf-8"))

    assert index["route"] == index["package_name"] == "soulbot_yijing_divination"
    assert index["execution_mode"] == index["loading_mode"] == "normal"
    projection = gate.build_resume_projection(index)
    assert projection["route"] == index["route"]
    assert projection["execution_mode"] == index["execution_mode"]


@pytest.mark.parametrize(
    ("field", "bad_value", "error_name"),
    [
        ("route", None, "route_identity"),
        ("route", "different_package", "route_identity"),
        ("execution_mode", None, "execution_mode_identity"),
        ("execution_mode", "node", "execution_mode_identity"),
    ],
)
def test_selected_route_bootstrap_rejects_incomplete_or_drifted_identity(
    tmp_path: Path, field: str, bad_value: str | None, error_name: str,
) -> None:
    _, cache_dir, index_path, plan = _selected_route(tmp_path)
    planner = load_tool(f"cache358_planner_{field}_{bad_value}", "generate_dispatch_plan.py")
    resume = load_tool(f"cache358_resume_{field}_{bad_value}", "resume_plan.py")
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["pipeline_metadata"] = {
        "governance_hash_verification": {
            "status": "NOT_APPLICABLE",
            "reason": "governance_hash_not_declared",
            "algorithm": "canonical_v1.0",
            "hash_algorithm_version": "1.0",
            "trace_id": index["trace_id"],
            "provenance_owner": "governance_verify",
        }
    }
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    initialized = planner.initialize_outer_jit(
        Path(index["entry_path"]), cache_dir, ["Start", "Step2", "Step3"],
        execution_policy="normal_inline",
    )
    assert initialized["status"] == "ok", initialized
    prepared = planner.prepare_outer_occurrence(Path(index["entry_path"]), cache_dir, "Start")
    assert prepared["status"] == "ok", prepared

    index = json.loads(index_path.read_text(encoding="utf-8"))
    if bad_value is None:
        index.pop(field, None)
    else:
        index[field] = bad_value
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")

    ticket = index["resume_ticket"]
    error = resume._route_selection_bootstrap_error(
        index, plan["node"], ticket, require_setup_claim=False,
    )
    assert error is not None
    assert error_name in error


def test_render_readiness_binds_the_authoritative_report_source(tmp_path: Path) -> None:
    updater = load_tool("cache357_report_source", "agent_update_index.py")
    node_cache_path = write_v6_14_10_render_evidence(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["engine_version"] = VERSION
    index["user_language"] = "zh"
    index["nodes_status"]["Start"]["next_node_plan"] = canonical_plan_v61916("Start")
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    node_cache = json.loads(node_cache_path.read_text(encoding="utf-8"))
    summary = "本节点保留机器记录的时间资格说明。任何新增耗时只能进入 For Audit。"
    node_cache["user_summary"] = summary
    node_cache_path.write_text(
        json.dumps(node_cache, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_status"]["Start"]["user_gate_audit"] = {
        "status": "PASS",
        "audited_at": "2026-09-03T00:00:00+00:00",
        "provenance_owner": "user_gate_audit",
        "node_cache_sha256": hashlib.sha256(node_cache_path.read_bytes()).hexdigest(),
        "user_gate": False,
        "enforce_requested": True,
    }
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")

    result = updater.prepare_node_render(tmp_path, "Start")
    assert result["status"] == "ok", result
    source = result["readiness"]["report_source"]
    assert source == {
        "field": "cache.user_summary",
        "sha256": hashlib.sha256(summary.encode("utf-8")).hexdigest(),
        "utf8_bytes": len(summary.encode("utf-8")),
        "provenance_owner": "agent_update_index",
    }


def test_outer_render_contract_never_tells_report_to_summarize() -> None:
    for filename in ("normal_engine.aisop.json", "node_engine.aisop.json"):
        module = json.loads((ENGINE / filename).read_text(encoding="utf-8"))
        step = module[1]["content"]["functions"]["programExec"]["step4"]
        assert "Report/Explain summarize results" not in step
        assert "copy cache.user_summary verbatim" in step
        assert "machine timing only in For Audit" in step
