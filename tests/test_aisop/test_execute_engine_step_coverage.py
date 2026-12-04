"""Deterministic step coverage and multilingual delegation regressions."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
TOOLS = ENGINE / "python_tools"
STOCK_ENTRY = (
    ROOT
    / "examples/simple/Soul_Agent/aiap/soulbot_stock_analyzer_aiap/main.aisop.json"
)
CREATOR_ENTRY = (
    ROOT
    / "examples/simple/Soul_Agent/aiap/"
    "soulbot_aiap_creator_evolution_aiap/main.aisop.json"
)
sys.path.insert(0, str(TOOLS))


def load_tool(module_name: str, filename: str):
    spec = importlib.util.spec_from_file_location(module_name, TOOLS / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_aisop(path: Path, functions: dict) -> None:
    payload = [
        {"role": "system", "content": {"protocol": "AIAP V1.0.0", "version": "1"}},
        {"role": "user", "content": {"functions": functions}},
    ]
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def write_index(cache_dir: Path, target: Path, nodes: list[str]) -> None:
    dispatch_plan = {
        node: {"execute_mode": "inline", "expected_agent_id": "inline_planned"}
        for node in nodes
    }
    index = {
        "target": str(target),
        "trace_id": "coverage-test",
        "nodes_in_path": nodes,
        "nodes_status": {},
        "dispatch_plan": dispatch_plan,
        "status": "in_progress",
    }
    (cache_dir / "_index.json").write_text(json.dumps(index), encoding="utf-8")


def node_payload(**updates) -> dict:
    payload = {
        "status": "PASS",
        "completed": True,
        "output": "result",
        "user_summary": "The node completed its declared work.",
        "tool_calls": 1,
        "steps_done": ["step1", "step2"],
        "steps_remaining": [],
    }
    payload.update(updates)
    return payload


def enable_v6_14_18_plan(cache_dir: Path, node: str) -> dict:
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["engine_version"] = "6.14.19"
    index.setdefault("nodes_status", {})[node] = {
        "next_node_plan": {
            "node": node,
            "execute_mode": "inline",
            "expected_agent_id": "inline_planned",
            "planned_action": "Execute the selected node",
            "MUST_render_node_info": "YES",
            "MUST_output_next_node_plan": "YES",
            "report_MUST_align_user_summary": "YES",
            "node_workflow": [
                "① Output NEXT-NODE PLAN and persist to _index",
                "② Execute STRICTLY per NEXT-NODE PLAN",
                "③ Output node info",
            ],
            "RULE": "MUST ALL BE YES",
        },
        "next_node_plan_persistence": {
            "phase": "before_execution",
            "persisted_at": "2026-07-29T00:00:00+00:00",
            "provenance_owner": "agent_update_index",
            "dispatch_bound": True,
        },
    }
    index_path.write_text(json.dumps(index), encoding="utf-8")
    return index


def test_complete_declared_steps_preserve_pass(tmp_path):
    writer = load_tool("coverage_writer_pass", "agent_write_node_cache.py")
    target = tmp_path / "main.aisop.json"
    write_aisop(target, {"Start": {"step1": "one", "step2": "two"}})
    write_index(tmp_path, target, ["Start"])

    result = writer.write_node_cache(tmp_path, "demo", "Start", node_payload())
    cache = json.loads((tmp_path / "demo.Start.json").read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert result["step_coverage"]["status"] == "PASS"
    assert cache["status"] == "PASS"
    assert cache["cache_kind"] == "node"
    assert cache["aiap_name"] == "demo"
    assert cache["node_name"] == "Start"
    assert cache["step_coverage_audit"]["declared_steps"] == ["step1", "step2"]


def test_v6_14_2_writer_rejects_execution_without_plan_barrier(tmp_path):
    writer = load_tool("coverage_writer_plan_barrier", "agent_write_node_cache.py")
    target = tmp_path / "main.aisop.json"
    write_aisop(target, {"Start": {"step1": "one", "step2": "two"}})
    write_index(tmp_path, target, ["Start"])
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["engine_version"] = "6.14.2"
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = writer.write_node_cache(tmp_path, "demo", "Start", node_payload())

    assert result["status"] == "error"
    assert "PLAN_NOT_PERSISTED_BEFORE_EXECUTION" in " ".join(result["errors"])
    assert not (tmp_path / "demo.Start.json").exists()


def test_missing_declared_step_cannot_remain_pass(tmp_path):
    writer = load_tool("coverage_writer_missing", "agent_write_node_cache.py")
    target = tmp_path / "main.aisop.json"
    write_aisop(target, {"Start": {"step1": "one", "step2": "two"}})
    write_index(tmp_path, target, ["Start"])

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "Start",
        node_payload(steps_done=["step1"]),
    )
    cache = json.loads((tmp_path / "demo.Start.json").read_text(encoding="utf-8"))
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert "status: PASS -> DEGRADED" in " ".join(result["coercions"])
    assert cache["status"] == "DEGRADED"
    assert cache["steps_remaining"] == ["step2"]
    assert cache["degraded_reason"] == "STEP_COVERAGE_INCOMPLETE"
    assert index["nodes_status"]["Start"]["status"] == "DEGRADED"


def test_node_cache_writer_rejects_path_traversal_names(tmp_path):
    writer = load_tool("coverage_writer_path", "agent_write_node_cache.py")
    target = tmp_path / "main.aisop.json"
    write_aisop(target, {"Start": {"step1": "one"}})
    write_index(tmp_path, target, ["Start"])

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "..\\escaped",
        node_payload(steps_done=["step1"]),
    )

    assert result["status"] == "error"
    assert "invalid namespaced node_name" in " ".join(result["errors"])
    assert not (tmp_path.parent / "escaped.json").exists()


def test_conditional_step_requires_an_explicit_reason(tmp_path):
    writer = load_tool("coverage_writer_na", "agent_write_node_cache.py")
    target = tmp_path / "main.aisop.json"
    write_aisop(target, {"Start": {"step1": "always", "step2": "conditional"}})
    write_index(tmp_path, target, ["Start"])

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "Start",
        node_payload(
            steps_done=["step1"],
            steps_not_applicable={"step2": "route=basic does not select this branch"},
        ),
    )

    assert result["status"] == "ok"
    assert result["step_coverage"]["status"] == "PASS"


def test_explicit_chinese_user_output_cannot_pass_with_empty_messages(tmp_path):
    writer = load_tool("coverage_writer_message_zh", "agent_write_node_cache.py")
    target = tmp_path / "main.aisop.json"
    write_aisop(
        target,
        {
            "DelegateAnalysis": {
                "step1": "生成完整分析报告。",
                "step2": "向用户展示完整分析报告。",
            }
        },
    )
    write_index(tmp_path, target, ["DelegateAnalysis"])

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "DelegateAnalysis",
        node_payload(user_messages=[]),
    )

    assert result["status"] == "error"
    assert result["user_message_capture"]["executed_outward_steps"] == ["step2"]
    assert "USER_MESSAGE_CAPTURE_MISSING" in " ".join(result["errors"])
    assert not (tmp_path / "demo.DelegateAnalysis.json").exists()


def test_complete_user_message_satisfies_explicit_output_capture(tmp_path):
    writer = load_tool("coverage_writer_message_complete", "agent_write_node_cache.py")
    target = tmp_path / "main.aisop.json"
    write_aisop(
        target,
        {
            "Start": {
                "step1": "Build the complete report.",
                "step2": "Present the complete report to the user.",
            }
        },
    )
    write_index(tmp_path, target, ["Start"])

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "Start",
        node_payload(user_messages=[{"content": "Complete report body."}]),
    )
    cache = json.loads((tmp_path / "demo.Start.json").read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert result["user_message_capture"]["status"] == "PASS"
    assert result["user_message_capture"]["executed_outward_steps"] == ["step2"]
    assert cache["user_messages"] == [{"content": "Complete report body."}]


def test_unselected_conditional_user_output_does_not_reject_pass(tmp_path):
    writer = load_tool("coverage_writer_conditional_message", "agent_write_node_cache.py")
    target = tmp_path / "main.aisop.json"
    write_aisop(
        target,
        {
            "ParseSymbol": {
                "step1": "Extract the ticker symbol.",
                "step2": (
                    "验证代码有效性。无效 → 提示用户并列出相似代码建议。"
                ),
            }
        },
    )
    write_index(tmp_path, target, ["ParseSymbol"])

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "ParseSymbol",
        node_payload(user_messages=[]),
    )

    assert result["status"] == "ok"
    capture = result["user_message_capture"]
    assert capture["status"] == "PASS"
    assert capture["explicit_outward_steps"] == []
    assert capture["conditional_outward_steps"] == ["step2"]
    assert capture["executed_outward_steps"] == []


def test_exit_code_guarded_user_output_is_conditional():
    coverage = load_tool("coverage_exit_code_guard", "step_coverage.py")
    clause = (
        "On exit 1 status=NO_TARGET_IN_MESSAGE -> HALT and present the available "
        "programs as a numbered list to the user."
    )

    assert coverage._outward_directive_kind(clause) == "conditional"


def test_stock_parse_symbol_valid_branch_accepts_empty_user_messages(tmp_path):
    writer = load_tool("coverage_writer_stock_parse_symbol", "agent_write_node_cache.py")
    write_index(tmp_path, STOCK_ENTRY, ["ParseSymbol"])

    result = writer.write_node_cache(
        tmp_path,
        "soulbot_stock_analyzer",
        "ParseSymbol",
        node_payload(
            steps_done=["step1", "step2", "step3"],
            user_messages=[],
        ),
    )

    assert result["status"] == "ok"
    capture = result["user_message_capture"]
    assert capture["status"] == "PASS"
    assert capture["conditional_outward_steps"] == ["step2"]


def test_unconditional_output_still_wins_over_conditional_clause(tmp_path):
    writer = load_tool("coverage_writer_mixed_message", "agent_write_node_cache.py")
    target = tmp_path / "main.aisop.json"
    write_aisop(
        target,
        {
            "DelegateAnalysis": {
                "step1": "Generate the report.",
                "step2": (
                    "不完整 → 提示用户数据不足。向用户展示完整分析报告。"
                ),
            }
        },
    )
    write_index(tmp_path, target, ["DelegateAnalysis"])

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "DelegateAnalysis",
        node_payload(user_messages=[]),
    )

    assert result["status"] == "error"
    capture = result["user_message_capture"]
    assert capture["explicit_outward_steps"] == ["step2"]
    assert capture["conditional_outward_steps"] == []
    assert "USER_MESSAGE_CAPTURE_MISSING" in " ".join(result["errors"])


def test_writer_lands_optional_audits_per_node_and_advances_completion(tmp_path):
    writer = load_tool("coverage_writer_audit_landing", "agent_write_node_cache.py")
    target = tmp_path / "main.aisop.json"
    write_aisop(target, {"Delegate": {"step1": "delegate"}})
    module = tmp_path / "analysis.aisop.json"
    write_aisop(module, {"Start": {"step1": "run"}})
    occurrence = "analysis.Start__at__Delegate"
    write_index(tmp_path, target, ["Delegate", occurrence])
    redline = {"node": "Delegate", "entries": [{"rule_index": 1}]}
    delegation = {
        "node": "Delegate",
        "delegations": [
            {
                "resolved_module_path": str(module),
                "nodes_walked": [occurrence],
                "reached_terminal": True,
                "subflow_tool_calls": 1,
            }
        ],
    }

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "Delegate",
        node_payload(
            steps_done=["step1"],
            redline_map_audit=redline,
            sub_delegation_trace=delegation,
        ),
    )
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert index["nodes_status"]["Delegate"]["redline_map_audit"] == redline
    assert index["nodes_status"]["Delegate"]["sub_delegation_trace"] == delegation
    assert index["last_completed_node"] == "Delegate"


def test_writer_normalizes_live_flat_delegation_trace(tmp_path):
    writer = load_tool("coverage_writer_flat_delegation", "agent_write_node_cache.py")
    target = tmp_path / "main.aisop.json"
    module = tmp_path / "analysis.aisop.json"
    write_aisop(target, {"Delegate": {"step1": "delegate"}})
    write_aisop(module, {"Start": {"step1": "run"}})
    write_index(tmp_path, target, ["Delegate", "analysis.Start"])
    flat = {
        "resolved_module_path": str(module),
        "nodes_walked": ["analysis.Start"],
        "reached_terminal": True,
        "subflow_tool_calls": 2,
    }

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "Delegate",
        node_payload(steps_done=["step1"], sub_delegation_trace=flat),
    )
    cache = json.loads((tmp_path / "demo.Delegate.json").read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert "canonicalized_single_delegation" in " ".join(result["fields_filled"])
    assert cache["sub_delegation_trace"] == {
        "node": "Delegate",
        "delegations": [flat],
    }


def test_v6_14_18_terminal_delegating_parent_requires_trace_in_cache_payload(
    tmp_path,
):
    writer = load_tool("coverage_writer_required_delegation", "agent_write_node_cache.py")
    target = tmp_path / "main.aisop.json"
    module = tmp_path / "analysis.aisop.json"
    write_aisop(target, {"Delegate": {"step1": "delegate"}})
    write_aisop(module, {"Start": {"step1": "run"}})
    write_index(tmp_path, target, ["Delegate", "analysis.Start"])
    index = enable_v6_14_18_plan(tmp_path, "Delegate")
    index["dispatch_plan"]["Delegate"]["delegates"] = [
        {
            "resolved_module_path": str(module),
            "entry_node": "Start",
        }
    ]
    (tmp_path / "_index.json").write_text(json.dumps(index), encoding="utf-8")

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "Delegate",
        node_payload(steps_done=["step1"]),
    )

    assert result["status"] == "error"
    assert "SUB_DELEGATION_TRACE_REQUIRED" in " ".join(result["errors"])
    assert not (tmp_path / "demo.Delegate.json").exists()


def test_v6_14_18_writer_rejects_model_authored_timeout_compliance(tmp_path):
    writer = load_tool("coverage_writer_timing_truth", "agent_write_node_cache.py")
    target = tmp_path / "main.aisop.json"
    write_aisop(target, {"Start": {"step1": "run"}})
    write_index(tmp_path, target, ["Start"])
    enable_v6_14_18_plan(tmp_path, "Start")

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "Start",
        node_payload(
            steps_done=["step1"],
            output="The execution completed well within the 60s expectation.",
            user_summary="委托在 60 秒预期内完成。",
        ),
    )

    assert result["status"] == "error"
    assert "UNTRUSTED_TIMING_CLAIM" in " ".join(result["errors"])
    assert not (tmp_path / "demo.Start.json").exists()


def test_v6_14_18_writer_allows_honest_not_evaluated_timing_boundary(tmp_path):
    writer = load_tool("coverage_writer_timing_boundary", "agent_write_node_cache.py")
    target = tmp_path / "main.aisop.json"
    write_aisop(target, {"Start": {"step1": "run"}})
    write_index(tmp_path, target, ["Start"])
    enable_v6_14_18_plan(tmp_path, "Start")

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "Start",
        node_payload(
            steps_done=["step1"],
            output="Timeout compliance is NOT_EVALUATED and no conclusion is claimed.",
            user_summary="超时合规状态为 NOT_EVALUATED，不作通过或失败结论。",
        ),
    )

    assert result["status"] == "ok"


def test_late_parent_rewrite_cannot_regress_completion_marker(tmp_path):
    writer = load_tool("coverage_writer_monotonic_completion", "agent_write_node_cache.py")
    target = tmp_path / "main.aisop.json"
    module = tmp_path / "analysis.aisop.json"
    write_aisop(target, {"Delegate": {"step1": "delegate"}, "Save": {"step1": "save"}})
    write_aisop(module, {"Start": {"step1": "run"}})
    write_index(tmp_path, target, ["Delegate", "analysis.Start", "Save"])
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["last_completed_node"] = "Save"
    index["nodes_status"] = {
        "analysis.Start": {"status": "PASS"},
        "Save": {"status": "PASS"},
    }
    index_path.write_text(json.dumps(index), encoding="utf-8")
    trace = {
        "resolved_module_path": str(module),
        "nodes_walked": ["analysis.Start"],
        "reached_terminal": True,
        "subflow_tool_calls": 1,
    }

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "Delegate",
        node_payload(steps_done=["step1"], sub_delegation_trace=trace),
    )
    index = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert index["last_completed_node"] == "Save"
    assert "not regressed" in " ".join(result["warnings"])


def test_writer_omits_empty_optional_audits(tmp_path):
    writer = load_tool("coverage_writer_empty_audits", "agent_write_node_cache.py")
    target = tmp_path / "main.aisop.json"
    write_aisop(target, {"Start": {"step1": "run"}})
    write_index(tmp_path, target, ["Start"])

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "Start",
        node_payload(
            steps_done=["step1"],
            redline_map_audit={},
            sub_delegation_trace={},
        ),
    )
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    node_cache = json.loads(Path(result["file"]).read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    status = index["nodes_status"]["Start"]
    assert "redline_map_audit" not in status
    assert "sub_delegation_trace" not in status
    assert "sub_delegation_trace" not in node_cache


def test_writer_rejects_caller_supplied_agent_id_mismatch(tmp_path):
    writer = load_tool("coverage_writer_agent_id", "agent_write_node_cache.py")
    target = tmp_path / "main.aisop.json"
    write_aisop(target, {"Analyze": {"step1": "run"}})
    write_index(tmp_path, target, ["Analyze"])
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["dispatch_plan"]["Analyze"] = {
        "execute_mode": "agent",
        "expected_agent_id": "auto-a1b2c3d4",
    }
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "Analyze",
        node_payload(steps_done=["step1"], agent_id="auto-deadbeef"),
    )

    assert result["status"] == "error"
    assert "AGENT_ID_MISMATCH" in " ".join(result["errors"])
    assert not (tmp_path / "demo.Analyze.json").exists()


def test_unselected_outward_step_does_not_require_a_message(tmp_path):
    writer = load_tool("coverage_writer_message_na", "agent_write_node_cache.py")
    target = tmp_path / "main.aisop.json"
    write_aisop(
        target,
        {
            "Start": {
                "step1": "Run the selected path.",
                "step2": "通知用户备用分支结果。",
            }
        },
    )
    write_index(tmp_path, target, ["Start"])

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "Start",
        node_payload(
            steps_done=["step1"],
            steps_not_applicable={"step2": "fallback branch was not selected"},
            user_messages=[],
        ),
    )

    assert result["status"] == "ok"
    assert result["user_message_capture"]["explicit_outward_steps"] == ["step2"]
    assert result["user_message_capture"]["executed_outward_steps"] == []


def test_namespaced_node_resolves_to_sibling_module(tmp_path):
    coverage = load_tool("coverage_namespaced", "step_coverage.py")
    target = tmp_path / "main.aisop.json"
    write_aisop(target, {"Delegate": {"step1": "delegate"}})
    write_aisop(
        tmp_path / "analysis.aisop.json",
        {"FetchData": {"step1": "fetch", "step2": "validate"}},
    )
    write_index(tmp_path, target, ["Analysis.FetchData"])

    audit = coverage.audit_step_coverage(
        tmp_path,
        "Analysis.FetchData",
        node_payload(),
    )

    assert audit["status"] == "PASS"
    assert audit["function"] == "FetchData"
    assert audit["module_path"].endswith("analysis.aisop.json")


def test_cache29_forensics_detect_both_known_false_passes():
    coverage = load_tool("coverage_cache29", "step_coverage.py")
    cache_dir = ENGINE / ".execution_cache/29"
    if not cache_dir.is_dir():
        return

    fetch = json.loads(
        (cache_dir / "soulbot_stock_analyzer.Analysis.FetchData.json").read_text(
            encoding="utf-8"
        )
    )
    delegate = json.loads(
        (cache_dir / "soulbot_stock_analyzer.DelegateAnalysis.json").read_text(
            encoding="utf-8"
        )
    )

    fetch_audit = coverage.audit_step_coverage(
        cache_dir, "Analysis.FetchData", fetch
    )
    delegate_audit = coverage.audit_step_coverage(
        cache_dir, "DelegateAnalysis", delegate
    )

    assert fetch_audit["status"] == "FAIL"
    assert fetch_audit["missing_steps"] == ["step3"]
    assert delegate_audit["status"] == "FAIL"
    assert delegate_audit["missing_steps"] == ["step2"]


def test_chinese_delegation_requires_expanded_selected_descendants(tmp_path):
    lexemes = load_tool("delegation_lexemes_zh", "delegation_lexemes.py")
    planner = load_tool("dispatch_plan_zh", "generate_dispatch_plan.py")
    target_dir = tmp_path / "package"
    cache_dir = tmp_path / "cache"
    target_dir.mkdir()
    cache_dir.mkdir()
    target = target_dir / "main.aisop.json"
    write_aisop(
        target,
        {"DelegateAnalysis": {"step1": "委托 analysis.aisop.json 执行分析。"}},
    )
    write_aisop(target_dir / "analysis.aisop.json", {"Start": {"step1": "run"}})
    write_index(cache_dir, target, ["DelegateAnalysis"])

    assert lexemes._step_delegates("委托 analysis.aisop.json 执行分析。") == [
        "委托 analysis.aisop.json"
    ]
    rejected = planner.generate_dispatch_plan(
        target,
        cache_dir,
        ["DelegateAnalysis"],
    )

    assert rejected["status"] == "error"
    assert "DELEGATED_PATH_NOT_EXPANDED" in " ".join(rejected["errors"])
    result = planner.generate_dispatch_plan(
        target,
        cache_dir,
        ["DelegateAnalysis", "analysis.Start"],
    )

    assert result["status"] == "ok"
    delegate = result["delegates"]["DelegateAnalysis"][0]
    assert delegate["resolved_module_path"].endswith("analysis.aisop.json")
    assert delegate["entry_node"] == "Start"


def test_segmented_delegate_lexeme_is_not_duplicated_by_bare_match():
    lexemes = load_tool("delegation_lexemes_segmented", "delegation_lexemes.py")

    result = lexemes._step_delegates(
        "Delegate to review.aisop.json::Finalize (entry_node=Finalize)."
    )

    assert result == ["Delegate to review.aisop.json::Finalize"]


def test_repeated_module_delegation_requires_parent_qualified_occurrences(tmp_path):
    planner = load_tool("dispatch_plan_repeated_namespace", "generate_dispatch_plan.py")
    target_dir = tmp_path / "package"
    cache_dir = tmp_path / "cache"
    target_dir.mkdir()
    cache_dir.mkdir()
    target = target_dir / "main.aisop.json"
    write_aisop(
        target,
        {
            "Research1": {"step1": "Delegate to research.aisop.json."},
            "Research2": {"step1": "Delegate to research.aisop.json."},
        },
    )
    write_aisop(
        target_dir / "research.aisop.json",
        {"Start": {"step1": "start"}, "Report": {"step1": "report"}},
    )
    write_index(cache_dir, target, ["Research1", "research.Start", "Research2"])

    rejected = planner.generate_dispatch_plan(
        target,
        cache_dir,
        ["Research1", "research.Start", "Research2"],
    )

    assert rejected["status"] == "error"
    assert "DELEGATED_OCCURRENCE_ID_AMBIGUOUS" in " ".join(rejected["errors"])

    nodes = [
        "Research1",
        "research.Start__at__Research1",
        "research.Report__at__Research1",
        "Research2",
        "research.Start__at__Research2",
        "research.Report__at__Research2",
    ]
    result = planner.generate_dispatch_plan(target, cache_dir, nodes)

    assert result["status"] == "ok"
    assert result["agent_count"] == 2
    assert result["nested_descendant_count"] == 4
    for node in nodes[1:3] + nodes[4:]:
        assert result["plan"][node] == "inline"


def test_bare_delegate_uses_unique_mermaid_root_when_start_is_absent(tmp_path):
    compiler = load_tool("path_compiler_unique_root", "path_compiler.py")
    module = tmp_path / "nihil_density.aisop.json"
    payload = [
        {"role": "system", "content": {"protocol": "AIAP V1.0.0"}},
        {
            "role": "user",
            "content": {
                "aisop": {"main": "graph TD\nNihilStart --> Scan\nScan --> endNode"},
                "functions": {
                    "NihilStart": {"step1": "start"},
                    "Scan": {"step1": "scan"},
                },
            },
        },
    ]
    module.write_text(json.dumps(payload), encoding="utf-8")

    resolved = compiler.resolve_module_entry(module)

    assert resolved == {
        "entry_node": "NihilStart",
        "source": "unique_mermaid_root",
    }


def test_path_compiler_supports_production_json_flow_aisp_creator():
    compiler = load_tool("path_compiler_jsonflow_creator", "path_compiler.py")
    module = (
        ROOT
        / "examples/simple/Soul_Agent/aisp/aisp_creator_evolution_aisp/aisp.aisop.json"
    )

    resolved = compiler.resolve_resume_entry(module)
    compiled = compiler.compile_module_occurrences(
        module,
        resolved["entry_node"],
        "creator",
        "Creator",
        False,
        discover_only=True,
    )

    assert resolved == {
        "entry_node": "classify_intent",
        "source": "unique_jsonflow_root",
        "position": 1,
        "total": 12,
    }
    assert "creator.classify_intent" in compiled["occurrences"]
    assert "creator.plan_research" in compiled["occurrences"]
    assert "creator.research_end" in compiled["occurrences"]
    assert "creator.skill_error" not in compiled["occurrences"]
    assert compiled["decision_points"]


def test_json_flow_compiles_delegate_join_and_excludes_error_route(tmp_path):
    compiler = load_tool("path_compiler_jsonflow_features", "path_compiler.py")
    module = tmp_path / "jsonflow.aisop.json"
    payload = [
        {"role": "system", "content": {"protocol": "AISP V1.0.0"}},
        {
            "role": "user",
            "content": {
                "aisop": {
                    "main": {
                        "begin": {
                            "delegate_to": "subflow",
                            "next": ["left", "right"],
                            "error": "failure",
                        },
                        "left": {"next": ["join"]},
                        "right": {"next": ["join"]},
                        "join": {"wait_for": ["left", "right"], "next": ["end"]},
                        "end": {},
                        "failure": {},
                    },
                    "subflow": {
                        "sub_start": {"next": ["sub_end"]},
                        "sub_end": {},
                    },
                },
                "functions": {
                    name: {"step1": name}
                    for name in (
                        "begin",
                        "left",
                        "right",
                        "join",
                        "end",
                        "failure",
                        "sub_start",
                        "sub_end",
                    )
                },
            },
        },
    ]
    module.write_text(json.dumps(payload), encoding="utf-8")

    resolved = compiler.resolve_module_entry(module)
    compiled = compiler.compile_module_occurrences(
        module,
        resolved["entry_node"],
        "flow",
        "Parent",
        False,
    )

    assert resolved == {"entry_node": "begin", "source": "unique_jsonflow_root"}
    assert compiled["decision_points"] == []
    assert compiled["occurrences"] == [
        "flow.begin",
        "flow.sub_start",
        "flow.sub_end",
        "flow.left",
        "flow.right",
        "flow.join",
        "flow.end",
    ]


def test_bare_delegate_rejects_ambiguous_mermaid_roots(tmp_path):
    compiler = load_tool("path_compiler_ambiguous_root", "path_compiler.py")
    module = tmp_path / "ambiguous.aisop.json"
    payload = [
        {"role": "system", "content": {"protocol": "AIAP V1.0.0"}},
        {
            "role": "user",
            "content": {
                "aisop": {"main": "graph TD\nAlpha --> endNode\nBeta --> endNode"},
                "functions": {
                    "Alpha": {"step1": "alpha"},
                    "Beta": {"step1": "beta"},
                },
            },
        },
    ]
    module.write_text(json.dumps(payload), encoding="utf-8")

    try:
        compiler.resolve_module_entry(module)
    except compiler.PathCompilationError as exc:
        assert exc.code == "DELEGATED_ENTRY_AMBIGUOUS"
    else:
        raise AssertionError("ambiguous roots must fail closed")


def test_path_compiler_walks_unlabelled_fanout_without_false_choice(tmp_path):
    compiler = load_tool("path_compiler_unlabelled_fanout", "path_compiler.py")
    module = tmp_path / "parallel.aisop.json"
    payload = [
        {"role": "system", "content": {"protocol": "AIAP V1.0.0"}},
        {
            "role": "user",
            "content": {
                "aisop": {
                    "main": (
                        "graph TD\nStart --> First\nStart --> Second\n"
                        "First --> Finish\nSecond --> Finish"
                    )
                },
                "functions": {
                    "Start": {"step1": "start"},
                    "First": {"step1": "first"},
                    "Second": {"step1": "second"},
                    "Finish": {"step1": "finish"},
                },
            },
        },
    ]
    module.write_text(json.dumps(payload), encoding="utf-8")

    result = compiler.compile_module_occurrences(
        module,
        "Start",
        "parallel",
        "Parent",
        False,
    )

    assert result["decision_points"] == []
    assert result["occurrences"] == [
        "parallel.Start",
        "parallel.First",
        "parallel.Second",
        "parallel.Finish",
    ]


def test_path_compiler_accepts_returned_namespaced_target_as_selection(tmp_path):
    compiler = load_tool("path_compiler_namespaced_selection", "path_compiler.py")
    module = tmp_path / "research.aisop.json"
    payload = [
        {"role": "system", "content": {"protocol": "AIAP V1.0.0"}},
        {
            "role": "user",
            "content": {
                "aisop": {
                    "main": "graph TD\nStart -->|go| Alpha\nStart -->|stop| Beta"
                },
                "functions": {
                    "Start": {"step1": "start"},
                    "Alpha": {"step1": "alpha"},
                    "Beta": {"step1": "beta"},
                },
            },
        },
    ]
    module.write_text(json.dumps(payload), encoding="utf-8")

    result = compiler.compile_module_occurrences(
        module,
        "Start",
        "research",
        "Research1",
        True,
        route_selections={
            "research.Start__at__Research1": "research.Alpha__at__Research1"
        },
    )

    assert result["decision_points"] == []
    assert result["occurrences"] == [
        "research.Start__at__Research1",
        "research.Alpha__at__Research1",
    ]


def test_real_creator_compiles_compact_outer_path_without_model_enumeration(tmp_path):
    planner = load_tool("dispatch_plan_real_creator_compile", "generate_dispatch_plan.py")
    outer_nodes = [
        "Start",
        "NLU",
        "PipelineEntry",
        "PipelineStart",
        "DependencyCheck",
        "Research1",
        "ProtocolAlign",
        "EvolveStep",
        "Generate1",
        "Research2",
        "ModifyStep",
        "Generate2",
        "QualityGate",
        "Research3",
        "NihilDensityStep",
        "ValidateStep",
        "SimulateStep",
        "PostSimulateGate",
        "ObservabilityStep",
        "ReviewPresent",
        "ReviewFinalize",
    ]
    selections = {
        "research.ModeGate__at__Research1": "structure",
        "research.StructureGate__at__Research1": "Evolution",
        "research.ReadTemplate__at__Research1": "Professional",
        "generate.RouteGate__at__Generate1": "New Plan",
        "generate.PostGenCheck__at__Generate1": "No",
        "research.ModeGate__at__Research2": "quality",
        "generate.RouteGate__at__Generate2": "Modified File",
        "generate.PostGenCheck__at__Generate2": "No",
        "research.ModeGate__at__Research3": "compliance",
        "nihil_density.NihilGate": "PassThrough",
        "simulate.ModeGate": "full",
        "simulate.TraceBatch3": "full",
        "simulate.YellowGate": "No",
        "review.Review__at__ReviewPresent": "__stop__",
        "review.AutoFixGate__at__ReviewFinalize": "__stop__",
    }
    (tmp_path / "_index.json").write_text(
        json.dumps(
            {
                "status": "in_progress",
                "pipeline_state": "RUNNING",
                "target": str(CREATOR_ENTRY),
                "trace_id": "creator-compile-test",
                "intent": "aiap_evolve",
                "route": "matched",
                "aiap_name": "soulbot_creator_evolution",
                "user_message": "Evolve the explicitly selected Execute Engine target.",
                "nodes_status": {},
            }
        ),
        encoding="utf-8",
    )

    discovery = planner.compile_dispatch_path(
        CREATOR_ENTRY, tmp_path, outer_nodes, {}
    )
    index_after_discovery = json.loads(
        (tmp_path / "_index.json").read_text(encoding="utf-8")
    )
    compiled = planner.compile_dispatch_path(
        CREATOR_ENTRY, tmp_path, outer_nodes, selections
    )

    assert discovery["status"] == "selection_required"
    assert len(discovery["decision_points"]) == 26
    assert "dispatch_plan" not in index_after_discovery
    assert "path_compilation" not in index_after_discovery
    assert compiled["status"] == "ok"
    assert len(compiled["outer_nodes_in_path"]) == 21
    assert len(compiled["nodes_in_path"]) == 112
    assert len(compiled["call_frames"]) == 10
    assert "nihil_density.NihilStart" in compiled["nodes_in_path"]
    assert "nihil_density.Start" not in compiled["nodes_in_path"]
    assert "research.Start__at__Research1" in compiled["nodes_in_path"]
    assert "research.Start__at__Research3" in compiled["nodes_in_path"]

    spec_path = tmp_path / "path_spec.json"
    spec_path.write_text(
        json.dumps({"outer_nodes_in_path": outer_nodes, "route_selections": {}}),
        encoding="utf-8",
    )
    discovery_process = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            str(TOOLS / "generate_dispatch_plan.py"),
            "--entry_path",
            str(CREATOR_ENTRY),
            "--cache_dir",
            str(tmp_path),
            "--path-spec-file",
            str(spec_path),
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    cli_discovery = json.loads(discovery_process.stdout)
    assert discovery_process.returncode == 4
    assert cli_discovery["status"] == "selection_required"
    assert "dispatch_plan" not in json.loads(
        (tmp_path / "_index.json").read_text(encoding="utf-8")
    )

    spec_path.write_text(
        json.dumps(
            {
                "outer_nodes_in_path": outer_nodes,
                "route_selections": selections,
            }
        ),
        encoding="utf-8",
    )
    process = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            str(TOOLS / "generate_dispatch_plan.py"),
            "--entry_path",
            str(CREATOR_ENTRY),
            "--cache_dir",
            str(tmp_path),
            "--path-spec-file",
            str(spec_path),
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    result = json.loads(process.stdout)
    persisted = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    assert process.returncode == 0, process.stderr
    assert result["status"] == "ok"
    assert result["nested_descendant_count"] == 91
    assert result["dispatch_accounting"]["outer_node_count"] == 21
    assert result["dispatch_accounting"]["path_node_count"] == 112
    assert persisted["nodes_in_path"] == compiled["nodes_in_path"]
    assert persisted["path_compilation"]["source"] == "path_spec_file"
    assert len(persisted["path_compilation"]["call_frames"]) == 10


def test_namespaced_execute_mode_matches_generator_and_independent_audit(tmp_path):
    planner = load_tool("dispatch_plan_namespace", "generate_dispatch_plan.py")
    audit_tool = load_tool("dispatch_audit_namespace", "dispatch_audit.py")
    target_dir = tmp_path / "package"
    cache_dir = tmp_path / "cache"
    target_dir.mkdir()
    cache_dir.mkdir()
    target = target_dir / "main.aisop.json"
    write_aisop(target, {"Delegate": {"step1": "delegate"}})
    write_aisop(
        target_dir / "analysis.aisop.json",
        {"FetchData": {"execute_mode": "inline", "step1": "fetch"}},
    )
    write_index(cache_dir, target, ["Analysis.FetchData"])

    result = planner.generate_dispatch_plan(
        target,
        cache_dir,
        ["Analysis.FetchData"],
    )
    counts, violations = audit_tool.pre_execution_audit(
        str(cache_dir),
        str(target),
    )

    assert result["plan"] == {"Analysis.FetchData": "inline"}
    assert counts["generation_violations"] == 0
    assert violations == []


def test_delegated_descendant_reuses_parent_executor_without_agent_spawn(tmp_path):
    planner = load_tool("dispatch_plan_nested_scope", "generate_dispatch_plan.py")
    audit_tool = load_tool("dispatch_audit_nested_scope", "dispatch_audit.py")
    target_dir = tmp_path / "package"
    cache_dir = tmp_path / "cache"
    target_dir.mkdir()
    cache_dir.mkdir()
    target = target_dir / "main.aisop.json"
    write_aisop(
        target,
        {
            "Start": {"execute_mode": "inline", "step1": "start"},
            "DelegateAnalysis": {
                "step1": "Delegate to analysis.aisop.json."
            },
        },
    )
    write_aisop(
        target_dir / "analysis.aisop.json",
        {"Start": {"step1": "analyze"}},
    )
    nodes = ["Start", "DelegateAnalysis", "Analysis.Start"]
    write_index(cache_dir, target, nodes)

    result = planner.generate_dispatch_plan(target, cache_dir, nodes)
    index = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))
    counts, violations = audit_tool.pre_execution_audit(
        str(cache_dir),
        str(target),
    )

    assert result["status"] == "ok"
    assert result["plan"] == {
        "Start": "inline",
        "DelegateAnalysis": "agent",
        "Analysis.Start": "inline",
    }
    assert result["agent_count"] == 1
    assert result["nested_descendant_count"] == 1
    assert result["dispatch_accounting"] == {
        "static_function_inventory": 3,
        "path_node_count": 3,
        "outer_node_count": 2,
        "nested_descendant_count": 1,
        "agent_spawn_count": 1,
        "inline_count": 2,
        "nested_execution_policy": "same_executor_no_recursive_spawn",
        "agent_spawn_budget": {
            "warning_threshold": 24,
            "hard_limit": 32,
            "status": "OK",
        },
    }
    assert index["dispatch_plan"]["Analysis.Start"] == {
        "execute_mode": "inline",
        "execution_scope": "nested_same_executor",
        "nested_agent_spawn_allowed": False,
        "expected_agent_id": "inline_planned",
    }
    assert counts["generation_violations"] == 0
    assert violations == []


def test_dynamic_reentry_allocates_fresh_outer_and_call_frame_occurrences(tmp_path):
    planner = load_tool("dispatch_plan_dynamic_reentry", "generate_dispatch_plan.py")
    audit_tool = load_tool("dispatch_audit_dynamic_reentry", "dispatch_audit.py")
    coverage = load_tool("step_coverage_dynamic_reentry", "step_coverage.py")
    agent_ids = load_tool("agent_ids_dynamic_reentry", "agent_id_generator.py")
    index_updates = load_tool("index_updates_dynamic_reentry", "agent_update_index.py")
    target = tmp_path / "main.aisop.json"
    write_aisop(
        target,
        {
            "ModifyStep": {"execute_mode": "agent", "step1": "modify"},
            "Generate2": {"execute_mode": "agent", "step1": "delegate"},
            "QualityGate": {"execute_mode": "agent", "step1": "check"},
        },
    )
    write_aisop(tmp_path / "generate.aisop.json", {"Start": {"step1": "generate"}})
    nodes = ["ModifyStep", "Generate2", "generate.Start", "QualityGate"]
    write_index(tmp_path, target, nodes)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(
        engine_version="6.15.0",
        user_message="run loop regression",
        started_at="2026-07-31T00:00:00+00:00",
        cache_schema_version="6.15.0",
        pipeline_state="RUNNING",
        current_node="QualityGate",
        path_compilation={
            "source": "path_spec_file",
            "outer_node_count": 3,
            "path_node_count": 4,
            "call_frames": [],
            "decision_points_resolved": 0,
        },
        dispatch_accounting={
            "static_function_inventory": 4,
            "path_node_count": 4,
            "outer_node_count": 3,
            "nested_descendant_count": 1,
            "agent_spawn_count": 3,
            "inline_count": 1,
            "nested_execution_policy": "same_executor_no_recursive_spawn",
            "agent_spawn_budget": {
                "warning_threshold": 24,
                "hard_limit": 32,
                "status": "OK",
            },
        },
    )
    index["dispatch_plan"] = {
        "ModifyStep": {"execute_mode": "agent", "expected_agent_id": "auto-old1"},
        "Generate2": {"execute_mode": "agent", "expected_agent_id": "auto-old2"},
        "generate.Start": {
            "execute_mode": "inline",
            "execution_scope": "nested_same_executor",
            "nested_agent_spawn_allowed": False,
            "expected_agent_id": "inline_planned",
        },
        "QualityGate": {"execute_mode": "agent", "expected_agent_id": "auto-old3"},
    }
    index["nodes_status"] = {node: {"status": "PASS"} for node in nodes}
    index_path.write_text(json.dumps(index), encoding="utf-8")

    first = planner.append_reentry_occurrence(
        target, tmp_path, "ModifyStep", "QualityGate", "graph_loop"
    )
    after_first = json.loads(index_path.read_text(encoding="utf-8"))

    assert first["status"] == "ok"
    assert first["occurrences"] == ["ModifyStep__visit__2"]
    assert after_first["dispatch_plan"]["ModifyStep__visit__2"] == {
        "execute_mode": "agent"
    }
    assert after_first["node_occurrences"]["ModifyStep__visit__2"]["logical_node"] == "ModifyStep"

    generated = agent_ids.generate_agent_id(
        tmp_path,
        "ModifyStep__visit__2",
        "auto",
    )
    persisted_plan = index_updates.persist_next_node_plan(
        tmp_path,
        {
            "node": "ModifyStep__visit__2",
            "execute_mode": "agent",
            "expected_agent_id": generated["expected_agent_id"],
            "planned_action": "Execute the second graph-loop occurrence",
            "MUST_render_node_info": "YES",
            "MUST_output_next_node_plan": "YES",
            "report_MUST_align_user_summary": "YES",
            "node_workflow": [
                "① Output NEXT-NODE PLAN and persist to _index",
                "② Execute STRICTLY per NEXT-NODE PLAN",
                "③ Output node info",
            ],
            "RULE": "MUST ALL BE YES",
        },
    )
    after_first = json.loads(index_path.read_text(encoding="utf-8"))

    assert generated["status"] == "ok"
    assert persisted_plan["status"] == "ok", persisted_plan
    assert after_first["current_node"] == "ModifyStep__visit__2"
    assert after_first["nodes_status"]["ModifyStep__visit__2"]["next_node_plan"][
        "expected_agent_id"
    ] == generated["expected_agent_id"]

    after_first["nodes_status"]["ModifyStep__visit__2"]["status"] = "PASS"
    index_path.write_text(json.dumps(after_first), encoding="utf-8")
    second = planner.append_reentry_occurrence(
        target, tmp_path, "Generate2", "ModifyStep__visit__2", "graph_loop"
    )
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert second["status"] == "ok"
    assert second["occurrences"] == [
        "Generate2__visit__2",
        "generate.Start__visit__2",
    ]
    assert stored["dispatch_plan"]["Generate2__visit__2"] == {
        "execute_mode": "agent"
    }
    assert stored["dispatch_plan"]["generate.Start__visit__2"]["expected_agent_id"] == "inline_planned"
    assert stored["dispatch_accounting"]["path_node_count"] == 7
    assert stored["dispatch_accounting"]["outer_node_count"] == 5
    assert stored["dispatch_accounting"]["nested_descendant_count"] == 2
    counts, violations = audit_tool.pre_execution_audit(str(tmp_path), str(target))
    assert counts["generation_violations"] == 0
    assert violations == []
    assert coverage.resolve_node_definition(
        stored, "Generate2__visit__2"
    )[1] == "Generate2"
    assert coverage.resolve_node_definition(
        stored, "generate.Start__visit__2"
    )[1] == "Start"


def test_normal_inline_policy_is_generated_directly_and_audits_cleanly(tmp_path):
    planner = load_tool("dispatch_plan_normal_inline", "generate_dispatch_plan.py")
    audit_tool = load_tool("dispatch_audit_normal_inline", "dispatch_audit.py")
    target = tmp_path / "main.aisop.json"
    nodes = ["Start", "Analyze"]
    write_aisop(
        target,
        {
            "Start": {"execute_mode": "agent", "step1": "start"},
            "Analyze": {"step1": "analyze"},
        },
    )
    write_index(tmp_path, target, nodes)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["loading_mode"] = "normal"
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = planner.generate_dispatch_plan(
        target,
        tmp_path,
        nodes,
        execution_policy="normal_inline",
    )
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    counts, violations = audit_tool.pre_execution_audit(str(tmp_path), str(target))

    assert result["status"] == "ok"
    assert result["execution_policy"] == "normal_inline"
    assert result["plan"] == {"Start": "inline", "Analyze": "inline"}
    assert result["agent_count"] == 0
    assert result["inline_count"] == 2
    assert persisted["dispatch_policy"] == "normal_inline"
    assert persisted["dispatch_plan"]["Start"] == {
        "execute_mode": "inline",
        "execution_scope": "outer",
        "expected_agent_id": "inline_planned",
    }
    assert persisted["dispatch_plan"]["Analyze"] == {
        "execute_mode": "inline",
        "execution_scope": "outer",
        "expected_agent_id": "inline_planned",
    }
    assert counts["generation_violations"] == 0
    assert violations == []


def test_outer_agent_spawn_budget_blocks_more_than_32_agents(tmp_path):
    planner = load_tool("dispatch_plan_spawn_budget", "generate_dispatch_plan.py")
    target = tmp_path / "main.aisop.json"
    nodes = [f"Node{number}" for number in range(33)]
    write_aisop(
        target,
        {node: {"step1": "run"} for node in nodes},
    )
    write_index(tmp_path, target, nodes)

    result = planner.generate_dispatch_plan(target, tmp_path, nodes)
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert result["agent_count"] == 33
    assert result["nested_descendant_count"] == 0
    assert result["dispatch_accounting"]["agent_spawn_budget"]["status"] == "BLOCK"
    assert index["dispatch_accounting"]["agent_spawn_budget"]["status"] == "BLOCK"
    assert any(
        warning.startswith("DISPATCH_AGENT_BUDGET_EXCEEDED:")
        for warning in result["warnings"]
    )


def test_a_quoted_directive_literal_is_reference_text_not_an_instruction():
    # ENGINE-OUTWARD-LITERAL-001 (DEF-FBB420, cache/252): ValidateStep.step11's
    # parsing note - the exact literal below - was matched as a live outward
    # directive, so the cache writer refused the PASS write and the node went
    # DEGRADED. Paired quotes mark reference text; masking must silence them.
    coverage = load_tool("outward_literal_step_coverage", "step_coverage.py")

    quoted = "'inform(User)' is a directive, not a node -- skip"
    assert coverage._outward_directive_kind(quoted) == "none"
    assert coverage._outward_directive_kind("「通知用户」不是节点，跳过") == "none"


def test_live_directives_survive_the_quote_masking():
    coverage = load_tool("outward_literal_step_coverage2", "step_coverage.py")

    assert coverage._outward_directive_kind("Inform the user of the result.") == (
        "unconditional"
    )
    # A quoted MESSAGE is masked, but the live verb+user around it still counts.
    assert coverage._outward_directive_kind('output "done" to the user') == (
        "unconditional"
    )
    assert coverage._outward_directive_kind("通知用户结果已生成") == "unconditional"


def test_apostrophes_never_open_a_masking_span():
    # "don't ... user's" must not pair into one quoted span that swallows the
    # live directive sitting between the two apostrophes.
    coverage = load_tool("outward_literal_step_coverage3", "step_coverage.py")

    text = "don't skip this: report the user's totals"
    assert coverage._outward_directive_kind(text) == "unconditional"
