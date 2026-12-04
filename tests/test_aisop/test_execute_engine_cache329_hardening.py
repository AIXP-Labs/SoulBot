"""Failure summary, independent resume authority, and pre-seal sources (doc 390)."""
from __future__ import annotations

import json

import pytest

from tests.test_aisop.test_execute_engine_engine_step_plans import (
    SETUP, SUMMARY, base_index, claim_payload, persist_selection_governance,
    read_index, selection_index, snapshot, write_index,
)
from tests.test_aisop import test_execute_engine_engine_step_plans as step_fixtures
from tests.test_aisop.test_execute_engine_claim_semantics import complete_execution_metrics, matched_terminal_index

import agent_update_index as update
import agent_write_node_cache as writer
import human_intent_gate as gate
import public_delivery_observer as observer
import resume_plan as resume
import source_evidence_audit as sources
from public_output_contract import AXIOM_LINE, disclosure_for_language
from engine_contracts import verify_governance_directory


VERSION = "6.21.4"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    return step_fixtures.workspace.__wrapped__(tmp_path, monkeypatch)


def failed_source():
    return {"status": "FAIL", "severity": "WARN",
            "audit_stage": "post-execution-source-evidence",
            "missing_source_nodes": ["MacroContext"], "required_nodes": ["MacroContext"],
            "audited_at": "2026-01-02T00:00:00+00:00"}


def resumed_index():
    index = selection_index(prepared=True)
    index["engine_version"] = VERSION
    index.pop("route_selection_resume")
    index["resume_ticket"].pop("route_selection")
    plan = resume.build_index_plan(index, "Start", "inline", "inline_planned")
    resume.append_resume_plan_event(index, plan, persisted_at="2026-01-02T00:00:00+00:00")
    return index


@pytest.mark.parametrize("action", ["write_node_cache", "write_sub_node", "prepare_node_render",
                                    "append_render_claim", "persist_next_node_plan"])
def test_ready_ticket_cannot_bypass_missing_attempt(action):
    index = selection_index(prepared=True)
    index["engine_version"] = VERSION
    assert "RESUME_ATTEMPT_PLAN_REQUIRED" in gate.execution_block_reason(index, action)
    index["engine_version"] = "6.21.3"
    assert gate.execution_block_reason(index, action) is None


@pytest.mark.parametrize("mutation", ["trace", "owner", "source", "mirror", "plan", "ready"])
def test_resume_authority_cannot_be_forged_or_just_self_reported(mutation):
    index = resumed_index()
    assert resume.resume_execution_error(index) is None
    if mutation == "trace":
        index["resume_ticket"]["trace_id"] = "another-run"
    elif mutation == "owner":
        index["resume_ticket"]["provenance_owner"] = "executor"
    elif mutation == "source":
        index["active_resume_attempt"]["source_kind"] = "invented"
    elif mutation == "mirror":
        index["resume_plan_events"] = []
    elif mutation == "plan":
        index["active_resume_attempt"]["plan"]["node"] = "Other"
    else:
        index["resume_ticket"]["status"] = "READY"
    assert resume.resume_execution_error(index)


def test_retired_authority_is_observable_but_cannot_execute():
    index = resumed_index()
    gate.retire_resume_state_in_index(index, "COMPLETED")
    assert resume.resume_execution_error(index, observation=True) is None
    assert resume.resume_execution_error(index)


@pytest.mark.parametrize("kind", ["checkpoint_recovery", "transport_recovery"])
def test_existing_recovery_paths_remain_executable_and_retirable(kind):
    index = selection_index(prepared=True)
    index["engine_version"] = VERSION
    index.pop("route_selection_resume")
    ticket = index.pop("resume_ticket")
    ticket.pop("route_selection")
    if kind == "checkpoint_recovery":
        ticket["provenance_owner"] = "resume_plan"
        index["checkpoint_resume_ticket"] = ticket
    else:
        index["recovery_observation"] = {
            "resumed_from_crash": True, "provenance_owner": "checkpoint_recovery",
            "failure_point_id": "fixture", "resume_entry_node": "Start",
        }
    assert resume.has_resume_evidence(index)
    assert resume.resume_execution_error(index)
    plan = resume.build_index_plan(index, "Start", "inline", "inline_planned")
    resume.append_resume_plan_event(index, plan, persisted_at="2026-01-02T00:00:00+00:00")
    assert index["active_resume_attempt"]["source_kind"] == kind
    assert resume.resume_execution_error(index) is None
    gate.retire_resume_state_in_index(index, "COMPLETED")
    assert resume.resume_execution_error(index, observation=True) is None
    assert resume.resume_execution_error(index)


@pytest.mark.parametrize("field,value", [
    ("provenance_owner", "executor"), ("resume_entry_node", "Other"),
    ("resumed_from_crash", False), ("resume_plan_event_id", "other-event"), ("status", "READY"),
])
def test_transport_recovery_requires_consumed_owner_bound_receipt(field, value):
    index = selection_index(prepared=True)
    index.update(engine_version=VERSION, recovery_observation={
        "resumed_from_crash": True, "provenance_owner": "checkpoint_recovery",
        "resume_entry_node": "Start", "recovery_point_id": "point",
    })
    index.pop("resume_ticket")
    index.pop("route_selection_resume")
    plan = resume.build_index_plan(index, "Start", "inline", "inline_planned")
    resume.append_resume_plan_event(index, plan, persisted_at="2026-01-02T00:00:00+00:00")
    assert resume.resume_execution_error(index) is None
    index["recovery_observation"][field] = value
    assert resume.resume_execution_error(index)


def test_failed_terminalization_retires_ticket_and_attempt_together():
    index = resumed_index()
    update._terminalize_dispatch_failure(index, "SOURCE_EVIDENCE_AUDIT_FAILED")
    assert index["resume_ticket"]["status"] == "RETIRED"
    assert index["active_resume_attempt"]["status"] == "RETIRED"
    assert index["resume_plan_events"][-1] == index["active_resume_attempt"]
    assert index["resume_ticket"]["retired_reason"] == "run_terminal:FAILED"
    assert index["resume_prohibited"] is True


def test_resolved_menu_alone_cannot_make_missing_attempt_inapplicable():
    index = base_index(version=VERSION)
    index.update(human_doubt_gate={"state": "RESOLVED"},
                 pending_human_choice={"status": "RESOLVED", "question_id": "q"})
    assert resume.has_resume_evidence(index)
    assert resume.resume_execution_error(index) == "RESUME_ATTEMPT_AUTHORITY_MISSING"


def test_waiting_and_failure_interfaces_remain_available():
    index = resumed_index()
    index["human_doubt_gate"] = {"state": "WAITING_USER", "execution_frozen": True}
    assert "HSAW_EXECUTION_FROZEN" in gate.execution_block_reason(index, "write_node_cache")
    index["human_doubt_gate"] = {"state": "RESOLVED"}
    index["resume_ticket"]["status"] = "READY"
    for action in ("persist_resume_attempt_plan", "inspect_route_selection_setup"):
        assert gate.execution_block_reason(index, action) is None


def test_selection_setup_only_exception_requires_real_receipts(workspace):
    cache, contract, _ = workspace
    index = selection_index(prepared=True)
    index["engine_version"] = VERSION
    write_index(cache, index)
    assert update.begin_engine_step(cache, SETUP)["status"] == "ok"
    assert update.append_render_claim(cache, claim_payload(SETUP))["status"] == "error"
    persist_selection_governance(cache, contract.parent)
    result = update.append_render_claim(cache, claim_payload(SETUP))
    assert result["status"] == "ok", result
    current = read_index(cache)
    plan = resume.build_index_plan(current, "Start", "inline", "inline_planned")
    assert update.persist_resume_attempt_plan(cache, plan)["status"] == "ok"
    assert resume.resume_execution_error(read_index(cache)) is None


def test_observer_missing_attempt_is_fail_not_not_applicable(workspace):
    cache, _, _ = workspace
    index = base_index("lite", VERSION)
    index.update(status="failed", pipeline_state="ABANDONED", resume_ticket={
        "ticket_id": "answer", "entry_node": "Start", "status": "RETIRED",
        "previous_status": "READY", "provenance_owner": "human_intent_gate",
        "trace_id": index["trace_id"],
    })
    write_index(cache, index)
    observation = observer.observe_persisted_response(cache, "Observed unchanged final text.")
    discipline = observation["resume_entry_discipline"]
    assert discipline["status"] == "FAIL"
    assert discipline["code"] == "RESUME_ATTEMPT_AUTHORITY_MISSING"


def test_intermediate_transition_not_duplicate_does_not_waive_missing_resume():
    index = base_index(version=VERSION)
    index["user_gates_presented"] = {"SaveHistory": {
        "question_id": "question", "answered_at": "2026-01-02T00:00:00+00:00",
        "resolution_kind": "selected_option", "provenance_owner": "human_intent_gate",
    }}
    assert observer._state_transition_allowances(index) == {"SaveHistory": 1}
    index["engine_version"] = "6.21.3"
    assert observer._state_transition_allowances(index) == {}


@pytest.mark.parametrize("status", ["PASS", "DEGRADED", "WAITING_USER"])
def test_source_requirement_shared_with_preseal_guard(tmp_path, status):
    entry = tmp_path / "main.aisop.json"
    entry.write_text(json.dumps({"functions": {"MacroContext": {"step1": "source_urls"}}}))
    index = {"engine_version": VERSION, "entry_path": str(entry)}
    payload = {"status": status, "output": "Source name only"}
    assert bool(sources.source_write_error(index, "MacroContext", payload)) is (status == "PASS")
    payload["output"] = "https://example.org/source"
    assert sources.source_write_error(index, "MacroContext", payload) is None
    assert sources.source_write_error(index, "NoSourceObligation", {"status": "PASS"}) is None


def test_sub_cache_refuses_missing_source_before_any_write(tmp_path):
    entry = tmp_path / "main.aisop.json"
    entry.write_text(json.dumps({"functions": {"MacroContext": {"step1": "source_urls"}}}))
    write_index(tmp_path, {"engine_version": VERSION, "entry_path": str(entry)})
    before = snapshot(tmp_path)
    with pytest.raises(OSError, match="SOURCE_EVIDENCE_REQUIRED_BEFORE_SEAL"):
        writer.write_sub_node_cache(tmp_path, ["Parent"], "MacroContext", {"status": "PASS"}, order=0)
    assert snapshot(tmp_path) == before


def test_failed_source_can_prepare_summary_but_never_success(workspace):
    _, contract, _ = workspace
    index = matched_terminal_index()
    index.update(engine_version=VERSION, source_evidence_audit=failed_source(),
                 dispatch_audit={"audit_stage": "post-execution", "severity": "OK"},
                 trace_id="fixture", pipeline_metadata={"governance_hash_verification":
                     verify_governance_directory(contract.parent, trace_id="fixture")})
    assert update._run_finalization_state_errors(index)
    assert not update._run_finalization_state_errors(index, for_summary=True)
    assert update._build_terminal_summary_truth(index)["completion_failure_code"] == "SOURCE_EVIDENCE_AUDIT_FAILED"
    index["source_evidence_audit"].pop("audited_at")
    assert update._run_finalization_state_errors(index, for_summary=True)


@pytest.mark.parametrize("stale", [False, True])
def test_failed_summary_finalizes_and_retires_without_turning_audit_green(workspace, stale):
    cache, contract, _ = workspace
    index = base_index("normal", VERSION)
    index["entry_path"] = str(contract.parent / "main.aisop.json")
    write_index(cache, index)
    assert update.begin_engine_step(cache, SETUP)["status"] == "ok"
    persist_selection_governance(cache, contract.parent)
    assert update.append_render_claim(cache, claim_payload(SETUP))["status"] == "ok"
    assert update.begin_engine_step(cache, SUMMARY)["status"] == "ok"
    index = read_index(cache)
    metrics = complete_execution_metrics()
    for key in ("nodes_executed", "nodes_passed", "logical_node_tool_calls"):
        metrics[key] = 0
    metrics["per_node_summary"] = []
    for key in ("path_node_count", "outer_node_count", "inline_count", "static_function_inventory"):
        metrics["dispatch_accounting"][key] = 0
    index.update(execution_metrics=metrics, dispatch_accounting=metrics["dispatch_accounting"],
                 nodes_complete=0, last_completed_node=None, circuit_breaker_state="closed",
                 intent="fixture", functional_execution_status="PASS", result_summary="source missing",
                 source_evidence_audit=failed_source(),
                 dispatch_audit={"audit_stage": "post-execution", "severity": "OK"})
    write_index(cache, index)
    prepared = update.prepare_terminal_accounting(cache)
    assert prepared["status"] == "ok", prepared
    assert prepared["terminal_summary_truth"]["completion_failure_code"] == "SOURCE_EVIDENCE_AUDIT_FAILED"
    guard = "\u00b7" * 5
    candidate = cache / "_tmp_final_answer.txt"
    candidate.write_text(
        f"{guard}\n\n[{disclosure_for_language('en')[0]}]\U0001f916 Source audit failed.\n"
        f"\u2693 {AXIOM_LINE}\n\n{guard}\n", encoding="utf-8", newline="\n")
    validated = update.prepare_final_user_answer(cache, candidate)
    assert validated["status"] == "ok", validated
    if stale:
        current = read_index(cache)
        current["source_evidence_audit"]["status"] = "PASS"
        write_index(cache, current)
        before = snapshot(cache)
    final = update.append_render_claim(cache, claim_payload(SUMMARY))
    if stale:
        assert final["status"] == "error"
        assert "TERMINAL_SUMMARY_TRUTH_STALE" in final["errors"][0]
        assert snapshot(cache) == before
        return
    assert final["status"] == "ok", final
    current = read_index(cache)
    assert final["terminal_failure_code"] == "SOURCE_EVIDENCE_AUDIT_FAILED"
    assert current["status"] == "failed" and current["pipeline_state"] == "FAILED"
    assert current["execution_complete"] is False and current["resume_prohibited"] is True
    assert current["source_evidence_audit"]["status"] == "FAIL"
    assert current["functional_execution_status"] == "PASS"
    assert current["render_claim_events"]["engine_self"][-1]["node"] == SUMMARY
