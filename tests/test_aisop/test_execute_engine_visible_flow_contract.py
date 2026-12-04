"""Doc 383/385/386 generation contracts, independent of release pins/mirrors."""

from __future__ import annotations

import json
from pathlib import Path

import pytest


ENGINE = Path(__file__).resolve().parents[2] / (
    "examples/simple/Soul_Agent/soulrun_aiap"
)


@pytest.fixture(scope="module")
def contracts() -> dict:
    return {
        name: json.loads((ENGINE / filename).read_text(encoding="utf-8"))
        for name, filename in (
            ("main", "main.aisop.json"),
            ("render", "render_contract.json"),
            ("runtime", "runtime_contract.json"),
        )
    }


def ordered(text: str, *parts: str) -> None:
    cursor = 0
    for part in parts:
        cursor = text.index(part, cursor) + len(part)


def functions(contracts: dict) -> dict:
    return contracts["main"][1]["content"]["functions"]


def test_summary_plan_has_fixed_content_and_nine_canonical_lines(contracts: dict) -> None:
    engine = contracts["render"]["engine_self"]
    summary = engine["blocks"]["Router.execution-summary"]
    plan = engine["router_next_node_plan"]

    assert engine["behavior_since_engine_version"] == "6.21.3"
    assert summary["plan_line_count"] == plan["line_count"] == len(plan["lines"]) == 9
    assert plan["lines"][2].startswith("planned_action=")
    assert "fixed_planned_action" in plan["lines"][2]
    assert plan["lines"][3].startswith("User_Language=")
    assert plan["lines"][4].startswith("Thought_Output_MUST_USE=")
    assert "fixed_node_workflow" in plan["lines"][6]
    assert plan["lines"][-1] == "Align Axiom 0: Human Sovereignty and Wellbeing"
    assert summary["fixed_planned_action"] == (
        "Audit completed execution and sources, persist final state and accounting, "
        "verify the summary and final answer, then finalize claims and retire tickets."
    )
    workflow = summary["fixed_node_workflow"]
    ordered(workflow, "source/dispatch audit", "state/accounting", "summary/final-answer validation",
            "summary claim", "consistency audit", "ticket retirement", "final answer")
    assert workflow != engine["blocks"]["Router.match"]["fixed_node_workflow"]
    assert "PASS" not in summary["fixed_planned_action"]
    assert "\n" not in summary["fixed_planned_action"] + workflow


def test_begin_work_contract_matches_carson_receipt(contracts: dict) -> None:
    begin = contracts["render"]["engine_self"]["begin_work"]
    schema = json.loads((ENGINE / "python_tools/schemas/_index.schema.json").read_text("utf-8"))
    record = schema["properties"]["engine_self_status"]["additionalProperties"]["properties"][
        "plan_persistence"
    ]

    assert begin["nodes"] == ["Router.cache-setup", "Router.execution-summary"]
    assert "--begin-engine-step --node={block_name}" in begin["command"]
    assert begin["phase"] == record["properties"]["phase"]["const"] == "before_work"
    assert set(begin["fields"]) == set(record["required"])
    assert "timestamp never refreshes" in begin["rule"]
    assert "no public text or business dispatch node" in begin["rule"]


def test_router_first_pause_is_nonterminal_seven_part_info(contracts: dict) -> None:
    engine = contracts["render"]["engine_self"]
    waiting = engine["router_waiting_user"]

    assert waiting["block_name"] == "Router.match"
    assert waiting["status"] == "WAITING_USER"
    assert waiting["first_pause_order"] == [
        "machine_pause", "seven_part_mid_state_info", "▣ GATE CONTEXT", "persisted_public_prompt", "STOP",
    ]
    assert waiting["require_terminal_readiness"] is False
    assert waiting["require_render_claim"] is False
    assert len(engine["sections_in_order"]) == 7
    assert "Node Message" not in engine["sections_in_order"]
    assert "persisted_question_id" in waiting["for_audit"]
    assert "verified_count_or_N/A" in waiting["for_audit"]
    assert waiting["next"] == "Wait for the human answer"
    assert "MUST NOT be repeated" in waiting["rule"]
    assert "only the exact existing menu" in waiting["repeat_wait"]


@pytest.mark.parametrize("branch", ["step1", "ambiguity_snapshot", "uncertain"])
def test_all_initial_router_doubt_branches_include_midstate(contracts: dict, branch: str) -> None:
    text = functions(contracts)["match"][branch]

    assert "WAITING_USER" in text
    assert "seven-part Router.match" in text
    assert "GATE CONTEXT" in text
    assert "claim" in text
    if branch == "step1":
        ordered(text, "machine pause", "seven-part Router.match", "GATE CONTEXT", "exact persisted menu")
    elif branch == "ambiguity_snapshot":
        ordered(text, "Require status=ok", "seven-part Router.match", "then required GATE CONTEXT",
                "exact persisted public_prompt", "STOP")
    else:
        ordered(text, "FIRST establish the machine pause", "seven-part Router.match", "then GATE CONTEXT",
                "exact persisted prompt", "STOP")


def test_selected_route_setup_precedes_unique_business_resume_plan(contracts: dict) -> None:
    text = functions(contracts)["resumeExec"]["step2"]

    ordered(text, "when first setup has not begun", "fixed nine-line Router.cache-setup PLAN",
            "--begin-engine-step --node=Router.cache-setup", "Only afterward physically read",
            "engineExec.step1/step2", "--outer-jit-init", "--prepare-outer-occurrence",
            "seven-part Router.cache-setup info", "append its L0 claim",
            "emit exactly one ticket-bound nine-line resume-attempt PLAN")
    assert "same cache/session/trace" in text
    assert "without requiring BOOTSTRAPPED" in text
    assert "plan_persistence is not proof that work completed" in text
    assert "never emits another cache-setup PLAN/info/claim" in text
    assert "sole Resume PLAN producer" in text
    assert "second business PLAN" in text
    assert "lite retains only its applicable admission" in text


def test_fresh_setup_also_begins_before_engine_read(contracts: dict) -> None:
    text = functions(contracts)["execute"]["step3"]

    ordered(text, "emit only the guarded fixed Router.cache-setup PLAN", "--begin-engine-step",
            "require status=ok before the Engine Read")
    assert "6.21.3" in text
    assert "never public text" in text


def test_summary_plan_precedes_source_audit_and_lite_finalization(contracts: dict) -> None:
    engine = functions(contracts)["engineExec"]

    ordered(engine["step7"], "fixed nine-line Router.execution-summary PLAN", "--begin-engine-step",
            "source_evidence_audit.py", "dispatch_audit.py")
    ordered(engine["step8"], "LITE FINALIZATION ENTRY", "Router.execution-summary PLAN",
            "--begin-engine-step", "before any step8 work", "Persist every", "--prepare-terminal-accounting")
    assert "MUST NOT emit a second PLAN" in engine["step8"]
    assert "plan_line_count=9 for Engine >=6.21.3, legacy=N/A" in engine["step8"]
    assert "legacy versions retain prior rules" in engine["step7"]
    assert "FAILED-summary accounting" in engine["step7"]
    assert "not COMPLETED" in engine["step7"]


def test_lite_selection_admits_before_setup_claim_without_outer_jit(contracts: dict) -> None:
    main = functions(contracts)
    render = contracts["render"]
    resume = contracts["runtime"]["orchestrator"]["human_answer_resume"]
    admission = main["engineExec"]["step1"]

    assert "applicable step2 integrity/governance admission before step3" in admission
    assert "before setup info/claim and reuse it later" in admission
    assert "Lite still skips step4-step7 and has no outer-JIT requirement" in admission
    assert "retained lite skips to step3" not in admission
    assert "Normal/node ROUTE_SELECTION_CONTINUATION requires prepared outer-JIT" in resume["entry_validation"]
    assert "same-trace/entry human_intent_gate READY ticket" in resume["entry_validation"]
    assert "matching inline resume_plan_fields in both ticket and route" in resume["entry_validation"]
    assert "trace-bound governance PASS/NOT_APPLICABLE before setup claim" in resume["entry_validation"]
    assert "no outer-JIT/catalog/dispatch is required or fabricated" in resume["entry_validation"]
    assert "First normal/node ROUTE_SELECTION_CONTINUATION" in resume["resume_attempt_plan"]
    assert "same-trace inline ticket/plan without creating outer-JIT/catalog/dispatch" in resume["resume_attempt_plan"]
    assert "same-trace inline ticket/plan and governance PASS/NOT_APPLICABLE" in main["resumeExec"]["step2"]
    assert "normal/node outer-JIT" in render["engine_self"]["plan_rule"]
    assert "same-trace inline ticket/plan and governance PASS/NOT_APPLICABLE" in render["resume_plan_persistence"]["rule"]


def test_wait_cancel_and_direct_reply_do_not_force_summary(contracts: dict) -> None:
    main = functions(contracts)

    for branch in (main["waitNode"], main["cancelNode"], {"no_match": main["match"]["no_match"]}):
        text = json.dumps(branch)
        assert "--begin-engine-step" not in text
        assert "Router.execution-summary PLAN" not in text
    assert "Emit no additional Router block" in main["match"]["no_match"]
    assert "sole branch reply" in main["match"]["no_match"]
    assert "No Router, target work, PLAN/node-info/claim" in main["waitNode"]["constraints"]
    assert "stdout verbatim; nothing after it" in main["waitNode"]["step1"]


def test_runtime_claims_bootstrap_and_source_audit_agree(contracts: dict) -> None:
    runtime = contracts["runtime"]
    order = runtime["router_completion"]["claim_order"]
    resume = runtime["orchestrator"]["human_answer_resume"]

    assert "selected-route continuation expects Router.cache-setup then Router.execution-summary" in order
    assert "unselected pause retains summary-only" in order
    assert "Legacy selection stays summary-only" in order
    assert "require_setup_claim=False" in resume["entry_validation"]
    assert "business resume gate defaults True" in resume["entry_validation"]
    assert "BOOTSTRAPPED is written later" in resume["entry_validation"]
    assert "without another setup PLAN/work/info/claim" in resume["execution"]
    assert "first source audit must not precede" in runtime["router_completion"]["source_evidence"]["timing"]
    assert "engine_claims_before_resume" in runtime["delivery_observation"]["resume_scope"]
    assert "Unselected pause does not require cache-setup" in runtime["delivery_observation"]["pause_scope"]


def test_legacy_summary_na_is_explicitly_version_bounded(contracts: dict) -> None:
    render = contracts["render"]
    summary = render["engine_self"]["blocks"]["Router.execution-summary"]

    assert summary["legacy_plan_line_count"] == {"before_engine_version": "6.21.3", "value": "N/A"}
    claim = render["claim_write"]["payload_schema"]["claim"]["plan_line_count"]
    assert claim["N/A_legacy_before_engine_version"] == "6.21.3"
    assert "engine_self_without_plan" not in render["claim_write"]["typed_metric_examples"]


def test_rich_report_layout_is_owned_by_producer_not_forwarding_renderer(contracts: dict) -> None:
    render = contracts["render"]
    shape = render["rich_markdown_presentation"]["report_shape"]

    for required in (
        "cache producer", "at least two substantive sentences", "complete original summary verbatim",
        "without rewriting", "complete triggering request may precede", "Empty/short summaries",
        "cross-language", "independent observer", "UNVERIFIED/NOT_APPLICABLE",
    ):
        assert required in shape
    assert "not by rewriting" in render["business_node_info"]["report_rules"][3]
    assert "not an independent fidelity verdict" in render["claim_write"]["semantics"]


def test_router_alignment_keeps_runtime_scope_gate_context(contracts: dict) -> None:
    gate = contracts["runtime"]["orchestrator"]["human_sovereignty_doubt_gate"]["question_contract"]
    for scope in ("node-lifecycle or runtime-scope", "defect triage, router selection, crash reentry"):
        assert scope in gate["gate_context"]
    assert "seven-part Router.match WAITING_USER info" in gate["gate_context"]
    assert "do not invent node execution evidence" in gate["gate_context"]


@pytest.mark.parametrize("retired", [
    "Router.execution-summary has no PLAN",
    "Router-selection continuation emits no Router PLAN",
    "no_match/pending-selection emits no Router",
    "no_match/selection adds no later Router",
    "machine-authorized resume never replays them",
    "bypass registry, cache setup",
    "Unique match emits guarded Router.match PLAN",
    "Unique match emits Router.match PLAN",
    "Neither runs Router",
    "resume without Router/replay",
])
def test_retired_blanket_router_and_summary_exceptions_are_absent(contracts: dict, retired: str) -> None:
    for name, value in contracts.items():
        assert retired not in json.dumps(value, ensure_ascii=False), name


def test_language_and_raw_acp_boundaries_remain_explicit(contracts: dict) -> None:
    system = contracts["main"][0]["content"]["system_prompt"]
    render = contracts["render"]

    assert "ACP OUTPUT IS IMMUTABLE" in system
    assert "USER-LANGUAGE MUST" in system
    assert "never suppress, translate, filter, merge, reorder, replace, summarize, truncate, or retry" in system
    assert "Python MUST NOT generate, translate, repair, reorder" in render["authority"]["public_output_rule"]
    assert render["claim_write"]["payload_schema"]["claim"]["boundary_delivery_status"]["const"] == "UNVERIFIED"
