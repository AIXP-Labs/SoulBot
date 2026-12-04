"""ENGDEF-POSTNODE-HSAW-TERMINAL-RESUME-BOUNDARY regressions (Engine v6.16.0).

Four required classes:
  1. positive          - a non-terminal boundary still pauses and resumes normally
  2. terminal-rejection - a terminal occurrence can never become the resume boundary
  3. branch-ambiguity  - a non-unique successor is a deterministic FATAL, not a guess
  4. loop-occurrence   - the bound successor is the ``__visit__N`` id, not the base id

Plus the B3 WARN band and the B4 per-logical-node visit cap.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
TOOLS = ENGINE / "python_tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))


def load_tool(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, TOOLS / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


gate = load_tool("resume_boundary_gate", "human_intent_gate.py")
prepare = load_tool("resume_boundary_prepare_cache", "prepare_cache.py")
resume_plans = load_tool("resume_boundary_resume_plan", "resume_plan.py")
dispatch_plans = load_tool("resume_boundary_dispatch_plan", "generate_dispatch_plan.py")
engine_report = load_tool("resume_boundary_report", "execute_engine_report.py")


PATH = ["Start", "NLU", "PipelineStart", "Research1", "Generate1"]


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def guarded_prompt(body: str) -> str:
    return f"·····\n\n{body}\n\n·····\n"


def choice_payload() -> dict:
    prompt = guarded_prompt(
        "🤖 如何继续当前节点？\n"
        "1. 保持原计划\n"
        "2. 采用根因修复\n"
        "3. 取消任务\n"
        "也可以输入准确的具体要求。"
    )
    return {
        "question": "🤖 如何继续当前节点？",
        "public_prompt": prompt,
        "options": [
            {"index": 1, "kind": "resume", "label": "保持原计划", "intent": "keep",
             "aliases": ["原计划"]},
            {"index": 2, "kind": "resume", "label": "采用根因修复", "intent": "fix",
             "aliases": ["根因修复"]},
            {"index": 3, "kind": "cancel", "label": "取消任务", "intent": "cancel",
             "aliases": ["取消"]},
        ],
        "allow_free_text": True,
        "numeric_reply_enabled": True,
        "recommendation": {"index": 2, "rationale": "保持协议与状态一致。", "binding": False},
        "reason_code": "NODE_RUNTIME_DOUBT",
        "pause_scope": "business_node",
    }


def prepared_cache(tmp_path: Path, **overrides) -> Path:
    write_json(
        tmp_path / "main.aisop.json",
        [{"role": "system", "content": {"version": "6.16.0"}}],
    )
    context = prepare.prepare_execution_context(
        "evolve the execute engine",
        engine_aiap_dir=tmp_path,
        session_id="session-boundary",
        origin_channel="web",
    )
    assert context is not None
    cache_dir = Path(context["cache_dir"])
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(
        current_node="Research1",
        last_completed_node="PipelineStart",
        package_name="fixture_aiap",
        aiap_name="fixture_aiap",
        loading_mode="node",
        engine_file="node_engine.aisop.json",
        target="D:/work/creator/main.aisop.json",
        nodes_in_path=list(PATH),
        nodes_status={
            "Start": {"status": "PASS"},
            "NLU": {"status": "PASS"},
            "PipelineStart": {"status": "PASS"},
        },
        dispatch_plan={node: {"execute_mode": "agent"} for node in PATH},
    )
    index.update(overrides)
    write_json(index_path, index)
    return cache_dir


def read_index(cache_dir: Path) -> dict:
    return json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))


# --------------------------------------------------------------- 1. positive
def test_non_terminal_boundary_pauses_on_current_node_and_records_the_gate(tmp_path):
    cache_dir = prepared_cache(tmp_path)

    result = gate.pause_with_choice(cache_dir, choice_payload())
    index = read_index(cache_dir)

    assert result["status"] == "ok"
    assert result["entry_node"] == "Research1"
    assert index["resume_checkpoint"]["entry_node"] == "Research1"
    assert index["current_node"] == "Research1"
    # no rebinding happened, so nothing was audited as a rejection
    assert "resume_boundary_audit" not in index
    # ...and the gate is now visible to user_gate_audit.py end to end
    presented = index["user_gates_presented"]["Research1"]
    assert presented["question_id"] == result["question_id"]
    assert presented["origin_channel"] == "web"
    assert presented["provenance_owner"] == "human_intent_gate"
    assert presented["user_answer"] is None
    assert presented["presented_at"] == index["resume_checkpoint"]["paused_at"]


def test_presented_gate_is_closed_by_the_answer_that_matches_its_question_id(tmp_path):
    cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    index = read_index(cache_dir)
    index["pending_human_choice"].update(delivery_status="OBSERVED", delivery_channel="web")
    write_json(cache_dir / "_index.json", index)

    result = gate.resume_waiting_execution(cache_dir, "2", origin_channel="web")
    index = read_index(cache_dir)
    presented = index["user_gates_presented"]["Research1"]

    assert result["status"] == "ok"
    assert presented["user_answer"] == "2"
    assert presented["answered_at"]
    assert presented["answer_origin_channel"] == "web"
    assert index["resume_ticket"]["entry_node"] == "Research1"
    assert index["resume_ticket"]["status"] == "READY"


# ------------------------------------------------------ 2. terminal-rejection
def test_terminal_current_node_never_becomes_the_resume_checkpoint_entry_node(tmp_path):
    cache_dir = prepared_cache(tmp_path)
    index = read_index(cache_dir)
    index["nodes_status"]["Research1"] = {"status": "PASS"}
    write_json(cache_dir / "_index.json", index)

    result = gate.pause_with_choice(cache_dir, choice_payload())
    index = read_index(cache_dir)

    assert result["status"] == "ok"
    assert result["entry_node"] == "Generate1"
    assert index["resume_checkpoint"]["entry_node"] == "Generate1"
    audit = index["resume_boundary_audit"][-1]
    assert audit["event"] == "pause_boundary_rebound"
    assert audit["declared_current_node"] == "Research1"
    assert audit["terminal_status"] == "PASS"
    assert audit["resolved_entry_node"] == "Generate1"
    assert audit["provenance_owner"] == "human_intent_gate"
    # the gate record follows the rebound node, not the retired occurrence
    assert "Generate1" in index["user_gates_presented"]
    assert "Research1" not in index["user_gates_presented"]


def test_ticket_issuance_refuses_a_terminal_checkpoint_entry_node(tmp_path):
    cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    index = read_index(cache_dir)
    index["pending_human_choice"].update(delivery_status="OBSERVED", delivery_channel="web")
    # a legacy pre-6.16.0 cache: the boundary occurrence retired while frozen
    index["nodes_status"]["Research1"] = {"status": "PASS"}
    write_json(cache_dir / "_index.json", index)

    result = gate.resume_waiting_execution(cache_dir, "2", origin_channel="web")
    index = read_index(cache_dir)

    assert result["status"] == "error"
    assert result["failure_code"] == "resume_boundary_terminal_entry_node"
    joined = " ".join(result["errors"])
    assert "resume_boundary_terminal_entry_node" in joined
    assert "generate_dispatch_plan.py --reentry-file" in joined
    assert "resume_ticket" not in index
    audit = index["resume_boundary_audit"][-1]
    assert audit["event"] == "ticket_issuance_refused"
    assert audit["declared_entry_node"] == "Research1"


def test_terminal_node_is_not_a_checkpoint_resume_boundary(tmp_path):
    cache_dir = prepared_cache(tmp_path)
    index = read_index(cache_dir)
    index["nodes_status"]["Research1"] = {"status": "PASS"}
    write_json(cache_dir / "_index.json", index)

    result = resume_plans.arm_checkpoint_resume(cache_dir)

    assert result["status"] == "error"
    assert "resume_boundary_terminal_entry_node" in " ".join(result["errors"])


# ------------------------------------------------------- 3. branch-ambiguity
def test_non_unique_successor_is_a_fatal_and_no_pause_is_established(tmp_path):
    cache_dir = prepared_cache(tmp_path)
    index = read_index(cache_dir)
    index["nodes_status"]["Research1"] = {"status": "PASS"}
    index["nodes_in_path"] = ["Start", "NLU", "PipelineStart", "Research1", "BranchA", "BranchB"]
    index["parallel_waves"] = [{"wave": 1, "nodes": ["BranchA", "BranchB"]}]
    write_json(cache_dir / "_index.json", index)

    result = gate.pause_with_choice(cache_dir, choice_payload())
    index = read_index(cache_dir)

    assert result["status"] == "error"
    assert result["failure_code"] == "resume_boundary_successor_not_unique"
    joined = " ".join(result["errors"])
    assert "BranchA" in joined and "BranchB" in joined
    assert index["status"] != "waiting_user"
    assert "resume_checkpoint" not in index
    audit = index["resume_boundary_audit"][-1]
    assert audit["event"] == "pause_boundary_refused"
    assert sorted(audit["candidates"]) == ["BranchA", "BranchB"]


def test_ambiguity_fatal_code_is_registered_in_the_main_error_taxonomy(tmp_path):
    main = json.loads((ENGINE / "main.aisop.json").read_text(encoding="utf-8"))
    taxonomy = main[0]["content"]["error_taxonomy"]

    assert "resume_boundary_successor_not_unique" in taxonomy["fatal"]
    assert "resume_boundary_successor_not_unique" not in taxonomy["transient"]
    assert "resume_boundary_successor_not_unique" not in taxonomy["recoverable_with_fallback"]


def test_successor_resolver_raises_rather_than_picking_a_branch():
    index = {
        "nodes_in_path": ["A", "B", "C"],
        "nodes_status": {"A": {"status": "PASS"}},
        "parallel_waves": [{"wave": 1, "nodes": ["B", "C"]}],
    }

    with pytest.raises(resume_plans.ResumeBoundaryError) as raised:
        resume_plans.resolve_successor_occurrence(index, after="A")

    assert raised.value.code == "resume_boundary_successor_not_unique"
    assert sorted(raised.value.candidates) == ["B", "C"]


# -------------------------------------------------------- 4. loop-occurrence
def test_loop_successor_binds_the_visit_occurrence_not_the_base_node(tmp_path):
    cache_dir = prepared_cache(tmp_path)
    index = read_index(cache_dir)
    index["nodes_in_path"] = list(PATH) + ["Research1__visit__2"]
    index["dispatch_plan"]["Research1__visit__2"] = {"execute_mode": "agent"}
    index["nodes_status"]["Research1"] = {"status": "PASS"}
    index["nodes_status"]["Generate1"] = {"status": "PASS"}
    write_json(cache_dir / "_index.json", index)

    result = gate.pause_with_choice(cache_dir, choice_payload())
    index = read_index(cache_dir)

    assert result["entry_node"] == "Research1__visit__2"
    assert index["resume_checkpoint"]["entry_node"] == "Research1__visit__2"
    assert "Research1__visit__2" in index["user_gates_presented"]
    assert index["resume_boundary_audit"][-1]["resolved_entry_node"] == "Research1__visit__2"


def test_resolver_returns_the_visit_id_for_a_replayed_logical_node():
    index = {
        "nodes_in_path": ["Loop", "Tail", "Loop__visit__2"],
        "nodes_status": {
            "Loop": {"status": "PASS"},
            "Tail": {"status": "PASS"},
        },
    }

    assert resume_plans.resolve_successor_occurrence(index, after="Loop") == "Loop__visit__2"
    assert resume_plans.resolve_successor_occurrence(index) == "Loop__visit__2"
    assert resume_plans.is_terminal_occurrence(index, "Loop") is True
    assert resume_plans.is_terminal_occurrence(index, "Loop__visit__2") is False


def test_exhausted_path_reports_no_successor_instead_of_guessing(tmp_path):
    cache_dir = prepared_cache(tmp_path)
    index = read_index(cache_dir)
    for node in PATH:
        index["nodes_status"][node] = {"status": "PASS"}
    write_json(cache_dir / "_index.json", index)

    result = gate.pause_with_choice(cache_dir, choice_payload())

    assert result["status"] == "error"
    assert result["failure_code"] == "resume_boundary_no_successor"


# ------------------------------------------------------------ B3 WARN band
def _report(**bundle_tokens):
    from execute_engine_report import BundleMetric, ExecuteEngineReport

    return ExecuteEngineReport(
        engine_dir="fixture",
        source_files=44,
        source_bytes=bundle_tokens.pop("source_bytes", 1),
        files={},
        bundles={
            name: BundleMetric(
                bytes=1,
                tokens=tokens,
                files=(),
                known_loaded_engine_content_tokens=(
                    tokens if name == "node_orchestrator_engine" else None
                ),
            )
            for name, tokens in {
                "fixed_router_contract": 1,
                "normal_same_context_engine": 1,
                "node_orchestrator_engine": 1,
                "node_subagent_engine": 1,
                **bundle_tokens,
            }.items()
        },
        runtime_template_files=None,
        runtime_template_mismatches=(),
        contract_findings=(),
        history_findings=(),
    )


def test_warn_band_is_advisory_and_never_becomes_a_finding():
    report = _report(fixed_router_contract=engine_report.DEFAULT_MAX_FIXED_TOKENS - 16)

    findings = engine_report.check_report(report)
    warnings = engine_report.warn_report(report)

    assert findings == []
    assert any("fixed_router_contract" in item for item in warnings)
    assert any("headroom 16" in item for item in warnings)


def test_warn_band_stays_silent_with_real_headroom_and_defers_to_the_fail_predicate():
    assert engine_report.warn_report(_report(fixed_router_contract=1_000)) == []

    over = _report(fixed_router_contract=engine_report.DEFAULT_MAX_FIXED_TOKENS + 1)
    assert engine_report.check_report(over) == [
        "fixed_router_contract tokens 33001 exceed 33000"
    ]
    # a bundle already over the ceiling is a FAIL, never a WARN
    assert not any("fixed_router_contract" in item for item in engine_report.warn_report(over))


def test_frozen_ceilings_are_not_moved_by_the_warn_band():
    # v6.20.0 human ruling (doc 281): one ceiling became two, because python_tools/
    # held 80.61% of the budget while carrying no per-turn read cost, so every new gate
    # competed with every new contract sentence. The combined limit is derived, never
    # written as an absolute, so the two accounts cannot drift apart silently.
    # Doc433 explicitly authorizes these limits; warning logic cannot move gates.
    assert engine_report.DEFAULT_MAX_PROMPT_SOURCE_BYTES == 295_000
    assert engine_report.DEFAULT_MAX_TOOLING_SOURCE_BYTES == 1_248_000
    assert engine_report.DEFAULT_MAX_SOURCE_BYTES == 1_543_000
    assert engine_report.DEFAULT_RELEASE_TARGET_PROMPT_SOURCE_BYTES == 294_000
    assert engine_report.DEFAULT_RELEASE_TARGET_TOOLING_SOURCE_BYTES == 1_246_000
    assert engine_report.DEFAULT_MAX_NODE_KNOWN_LOAD_TOKENS == 64_000
    assert engine_report.DEFAULT_MAX_SOURCE_BYTES == (
        engine_report.DEFAULT_MAX_PROMPT_SOURCE_BYTES
        + engine_report.DEFAULT_MAX_TOOLING_SOURCE_BYTES
    )
    assert engine_report.DEFAULT_RELEASE_TARGET_SOURCE_BYTES == (
        engine_report.DEFAULT_RELEASE_TARGET_PROMPT_SOURCE_BYTES
        + engine_report.DEFAULT_RELEASE_TARGET_TOOLING_SOURCE_BYTES
    )
    assert engine_report.DEFAULT_MAX_FIXED_TOKENS == 33_000
    assert engine_report.DEFAULT_FIXED_RAW_REFERENCE_TOKENS == 27_000
    assert engine_report.DEFAULT_MAX_NORMAL_TOKENS == 68_000
    assert engine_report.DEFAULT_MAX_NODE_TOKENS == 60_000
    assert engine_report.DEFAULT_MAX_AGENT_TOKENS == 24_000


# -------------------------------------------------------- B4 visit-cap tests
def test_reentry_visit_cap_is_eight_visits_per_logical_node():
    assert dispatch_plans.REENTRY_VISIT_CAP == 8


def _reentry_cache(tmp_path: Path, visits: int) -> tuple[Path, Path]:
    entry_path = tmp_path / "main.aisop.json"
    write_json(entry_path, [{"role": "system", "content": {"version": "6.16.0"}}])
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    occurrences = ["Loop"] + [f"Loop__visit__{n}" for n in range(2, visits + 1)]
    index = {
        "engine_version": "6.16.0",
        "user_message": "sanitized",
        "status": "in_progress",
        "pipeline_state": "RUNNING",
        "started_at": "2026-08-01T00:00:00+00:00",
        "cache_schema_version": "1.0",
        "trace_id": "test-trace",
        "target": str(entry_path),
        "current_node": occurrences[-1],
        "nodes_in_path": list(occurrences),
        "dispatch_plan": {node: {"execute_mode": "inline"} for node in occurrences},
        "nodes_status": {node: {"status": "PASS"} for node in occurrences},
        "dispatch_accounting": {
            "path_node_count": len(occurrences),
            "outer_node_count": len(occurrences),
            "nested_descendant_count": 0,
            "agent_spawn_count": 0,
            "inline_count": len(occurrences),
        },
        "path_compilation": {
            "source": "path_spec_file",
            "outer_node_count": len(occurrences),
            "path_node_count": len(occurrences),
            "call_frames": [],
            "decision_points_resolved": 0,
        },
    }
    write_json(cache_dir / "_index.json", index)
    return entry_path, cache_dir


def test_eighth_visit_is_still_allowed(tmp_path):
    entry_path, cache_dir = _reentry_cache(tmp_path, visits=7)

    result = dispatch_plans.append_reentry_occurrence(
        entry_path, cache_dir, "Loop", "Loop__visit__7", "authorized loop"
    )

    assert result["status"] == "ok"
    assert result["visit"] == 8
    assert result["occurrences"] == ["Loop__visit__8"]


def test_ninth_visit_fails_explicitly_and_never_truncates_silently(tmp_path):
    entry_path, cache_dir = _reentry_cache(tmp_path, visits=8)
    before = (cache_dir / "_index.json").read_bytes()

    result = dispatch_plans.append_reentry_occurrence(
        entry_path, cache_dir, "Loop", "Loop__visit__8", "one loop too many"
    )

    assert result["status"] == "error"
    assert result["visit"] == 9
    joined = " ".join(result["errors"])
    assert "REENTRY_VISIT_CAP_EXCEEDED" in joined
    assert "8 of 8 allowed visits" in joined
    assert (cache_dir / "_index.json").read_bytes() == before


def test_runtime_contract_publishes_the_visit_cap_and_the_boundary_rule():
    contract = json.loads((ENGINE / "runtime_contract.json").read_text(encoding="utf-8"))
    limits = contract["dispatch"]["runtime_reentry"]["limits"]
    resume = contract["orchestrator"]["human_answer_resume"]
    waiting = contract["orchestrator"]["state_machine"]["recovery_cases"]["waiting_user"]

    assert "capped at 8 visits" in limits
    assert "REENTRY_VISIT_CAP_EXCEEDED" in limits
    assert "resolves that cache" in resume["answer_transition"]
    assert "resume_boundary_terminal_entry_node" in resume["answer_transition"]
    assert "Do not reroute" in resume["non_replay"]
    assert "BUSINESS_RESUME never repeats completed setup" in resume["non_replay"]
    assert "First selected-route setup" in resume["non_replay"]
    assert "resume-attempt PLAN" in resume["non_replay"]
    assert "resume_boundary_successor_not_unique" in waiting

    for name in ("node_engine.aisop.json", "normal_engine.aisop.json"):
        program = json.loads((ENGINE / name).read_text(encoding="utf-8"))
        step = program[1]["content"]["functions"]["programExec"]["step3_6"]
        assert "Terminal occurrences reject resume" in step
        assert "never passes through Router" in step
        assert "resume_boundary_successor_not_unique" in step


def test_sc1_trust_level_agrees_across_all_six_governance_carriers():
    aiap_md = (ENGINE / "AIAP.md").read_text(encoding="utf-8")
    assert "trust_level:\n  level: 3\n" in aiap_md

    for name in (
        "main.aisop.json",
        "node_engine.aisop.json",
        "normal_engine.aisop.json",
        "agent_engine.aisop.json",
    ):
        module = json.loads((ENGINE / name).read_text(encoding="utf-8"))
        assert module[0]["content"]["trust_level"] == 3
        assert isinstance(module[0]["content"]["trust_level"], int)

    card = json.loads((ENGINE / "agent_card.json").read_text(encoding="utf-8"))
    baseline = json.loads((ENGINE / "quality_baseline.json").read_text(encoding="utf-8"))
    assert card["trust_level"] == 3 and isinstance(card["trust_level"], int)
    assert baseline["trust_level"] == 3 and isinstance(baseline["trust_level"], int)
    # a different semantic that must survive untouched
    assert card["safety_card"]["trust_level"] == "internal"


def test_resume_exec_reaffirms_fresh_entry_render_discipline():
    # doc 267 3.1 / wfd2 gap6: cache/198's resumed turn dropped every block
    # guard; the M6-style reaffirmation must live in the behavior tier.
    import json as _json
    main = _json.loads(
        (ENGINE / "main.aisop.json").read_text(encoding="utf-8")
    )
    text = _json.dumps(main, ensure_ascii=False)
    assert "Resumed nodes render with the FULL fresh-entry block discipline" in text
    assert "complete render_contract template" in text
    assert "resume excuses replay, never rendering" in text
