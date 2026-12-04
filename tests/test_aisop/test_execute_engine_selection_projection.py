"""Read-only selection recovery between setup begin, claim, and the business PLAN."""

from __future__ import annotations

import copy
import json
import sys

import pytest

from tests.test_aisop.test_execute_engine_engine_step_plans import (
    SETUP,
    TOOLS,
    claim_payload,
    lite_selection_index,
    read_index,
    resume,
    selection_index,
    snapshot,
    update,
    verify_governance_directory,
    workspace as _workspace,
    write_index,
)

import human_intent_gate as gate


workspace = _workspace


def selected_index(mode="normal", *, prepared=True):
    if mode == "lite":
        return lite_selection_index()
    index = selection_index(prepared=prepared)
    index.update(loading_mode=mode, execution_mode=mode, engine_file=f"{mode}_engine.aisop.json")
    if mode == "node" and prepared:
        index["dispatch_plan"]["Start"] = {
            "execute_mode": "agent", "expected_agent_id": "auto-projection-test",
        }
    return index


def admit(workspace):
    cache, contract, _ = workspace
    evidence = verify_governance_directory(contract.parent, trace_id=read_index(cache)["trace_id"])
    result = update.persist_governance_verification(cache, evidence)
    assert result["status"] == "ok", result


def inspect_setup(cache):
    before = snapshot(cache)
    index = read_index(cache)
    original = copy.deepcopy(index)
    projection = gate.build_resume_projection(index)
    assert index == original
    assert snapshot(cache) == before
    return projection["route_selection_setup"]


def business_plan(index):
    if index["loading_mode"] == "lite":
        return index["resume_ticket"]["resume_plan_fields"]
    dispatch = index["dispatch_plan"]["Start"]
    return resume.build_index_plan(index, "Start", dispatch["execute_mode"], dispatch["expected_agent_id"])


@pytest.mark.parametrize("mode", ["normal", "node", "lite"])
def test_prepared_selection_projection_distinguishes_begin_and_claim(workspace, mode):
    cache, _, _ = workspace
    write_index(cache, selected_index(mode))
    admit(workspace)
    untouched = inspect_setup(cache)
    assert untouched["status"] == "NOT_BEGUN"
    assert untouched["plan_persistence"] is untouched["claim"] is None
    assert untouched["bootstrap_ready"] is True

    result = update.begin_engine_step(cache, SETUP)
    assert result["status"] == "ok", result
    begun = inspect_setup(cache)
    assert begun["status"] == "BEGUN"
    assert begun["plan_persistence"] == result["plan_persistence"]
    assert begun["claim"] is None
    assert update.append_render_claim(cache, claim_payload(SETUP))["status"] == "ok"
    claimed = inspect_setup(cache)
    assert claimed["status"] == "CLAIMED"
    assert claimed["claim"]["sequence"] == 1
    assert claimed["claim"]["claim_scope"] == "executor_self_report"
    assert claimed["plan_persistence"] == begun["plan_persistence"]
    assert untouched != begun != claimed
    assert read_index(cache)["route_selection_resume"]["status"] == "COMMITTED"
    assert read_index(cache)["resume_ticket"]["status"] == "READY"


@pytest.mark.parametrize("mode", ["normal", "node", "lite"])
@pytest.mark.parametrize("interrupted_after", ["begin", "claim"])
def test_interrupted_selection_resumes_without_repeating_completed_setup(workspace, mode, interrupted_after):
    cache, _, _ = workspace
    write_index(cache, selected_index(mode))
    begin = update.begin_engine_step(cache, SETUP)
    assert begin["status"] == "ok", begin
    if interrupted_after == "claim":
        admit(workspace)
        assert update.append_render_claim(cache, claim_payload(SETUP))["status"] == "ok"

    observed = inspect_setup(cache)
    assert observed["plan_persistence"] == begin["plan_persistence"]
    if interrupted_after == "begin":
        assert observed["status"] == "BEGUN"
        assert observed["governance"] is None
        assert observed["bootstrap_ready"] is False
        assert "GOVERNANCE_HASH_VERIFICATION_REQUIRED" in observed["bootstrap_error"]
        before = snapshot(cache)
        assert update.append_render_claim(cache, claim_payload(SETUP))["status"] == "error"
        assert update.persist_resume_attempt_plan(cache, business_plan(read_index(cache)))["status"] == "error"
        assert snapshot(cache) == before
        admit(workspace)
        observed = inspect_setup(cache)
        assert observed["status"] == "BEGUN" and observed["bootstrap_ready"] is True
        before = snapshot(cache)
        rejected = update.persist_resume_attempt_plan(cache, business_plan(read_index(cache)))
        assert rejected["status"] == "error" and "SETUP_CLAIM_REQUIRED" in rejected["errors"][0]
        assert snapshot(cache) == before
        assert update.append_render_claim(cache, claim_payload(SETUP))["status"] == "ok"
    else:
        assert observed["status"] == "CLAIMED" and observed["bootstrap_ready"] is True
        before = snapshot(cache)
        duplicate = update.append_render_claim(cache, claim_payload(SETUP))
        assert duplicate["status"] == "error"
        assert snapshot(cache) == before

    observed = inspect_setup(cache)
    assert observed["status"] == "CLAIMED" and observed["bootstrap_ready"] is True
    index = read_index(cache)
    setup_before = copy.deepcopy(index["engine_self_status"])
    ledger_before = copy.deepcopy(index["render_claim_events"])
    plan = business_plan(index)
    result = update.persist_resume_attempt_plan(cache, plan)
    assert result["status"] == "ok", result
    final = read_index(cache)
    assert final["engine_self_status"] == setup_before
    assert final["render_claim_events"] == ledger_before
    assert len(final["resume_plan_events"]) == 1
    assert final["active_resume_attempt"]["plan"] == plan
    assert final["route_selection_resume"]["status"] == "BOOTSTRAPPED"
    assert "route_selection_setup" not in gate.build_resume_projection(final)


@pytest.mark.parametrize("field,value", [
    ("phase", "after_work"), ("provenance_owner", "executor"),
    ("persisted_at", "2025-01-01T00:00:00+00:00"),
    ("persisted_at", "9999-01-01T00:00:00+00:00"),
    ("render_contract_sha256", "not-a-digest"),
])
def test_untrusted_begin_is_invalid_not_a_fresh_setup(workspace, field, value):
    cache, _, _ = workspace
    write_index(cache, selected_index())
    assert update.begin_engine_step(cache, SETUP)["status"] == "ok"
    index = read_index(cache)
    index["engine_self_status"][SETUP]["plan_persistence"][field] = value
    write_index(cache, index)
    observed = inspect_setup(cache)
    assert observed["status"] == "INVALID"
    assert observed["plan_persistence"] is observed["claim"] is None
    assert "ENGINE_STEP_PLAN_UNTRUSTED" in observed["errors"][0]


@pytest.mark.parametrize("mutation", [
    "mirror-only", "duplicate", "owner", "contract", "timestamp", "phase", "scope", "sequence",
])
def test_untrusted_claim_cannot_skip_or_replay_setup(workspace, mutation):
    cache, _, _ = workspace
    write_index(cache, selected_index())
    assert update.begin_engine_step(cache, SETUP)["status"] == "ok"
    admit(workspace)
    assert update.append_render_claim(cache, claim_payload(SETUP))["status"] == "ok"
    index = read_index(cache)
    events = index["render_claim_events"]["engine_self"]
    if mutation == "mirror-only":
        index.pop("render_claim_events")
    elif mutation == "duplicate":
        events.append(copy.deepcopy(events[0]))
    else:
        field, value = {
            "owner": ("provenance_owner", "executor"),
            "contract": ("render_contract_sha256", "b" * 64),
            "timestamp": ("claimed_at", index["started_at"]),
            "phase": ("phase", "before_work"),
            "scope": ("claim_scope", "independently_verified"),
            "sequence": ("sequence", True),
        }[mutation]
        events[0][field] = value
    write_index(cache, index)
    observed = inspect_setup(cache)
    assert observed["status"] == "INVALID" and observed["claim"] is None
    assert "SETUP_CLAIM_REQUIRED" in observed["errors"][0]
    before = snapshot(cache)
    assert update.persist_resume_attempt_plan(cache, business_plan(index))["status"] == "error"
    assert snapshot(cache) == before


@pytest.mark.parametrize("field,value", [
    ("trace_id", "other-trace"), ("entry_node", "Other"),
    ("provenance_owner", "executor"), ("status", "CANCELLED"),
    ("route_selection", False), ("ticket_id", ""),
])
def test_foreign_or_untrusted_ticket_cannot_project_setup_evidence(workspace, field, value):
    cache, _, _ = workspace
    write_index(cache, selected_index())
    assert update.begin_engine_step(cache, SETUP)["status"] == "ok"
    admit(workspace)
    assert update.append_render_claim(cache, claim_payload(SETUP))["status"] == "ok"
    index = read_index(cache)
    index["resume_ticket"][field] = value
    write_index(cache, index)
    observed = inspect_setup(cache)
    assert observed["status"] == "INVALID" and observed["bootstrap_ready"] is False
    assert observed["plan_persistence"] is observed["claim"] is observed["governance"] is None
    assert observed["errors"] == ["ROUTER_SELECTION_SETUP_AUTHORITY_INVALID"]


@pytest.mark.parametrize("mode", ["normal", "node", "lite"])
@pytest.mark.parametrize("field,value", [
    ("trace_id", "other-trace"), ("provenance_owner", "executor"), ("status", "FAIL"),
])
def test_claim_does_not_hide_lost_or_foreign_admission(workspace, mode, field, value):
    cache, _, _ = workspace
    write_index(cache, selected_index(mode))
    assert update.begin_engine_step(cache, SETUP)["status"] == "ok"
    admit(workspace)
    assert update.append_render_claim(cache, claim_payload(SETUP))["status"] == "ok"
    index = read_index(cache)
    index["pipeline_metadata"]["governance_hash_verification"][field] = value
    write_index(cache, index)
    observed = inspect_setup(cache)
    assert observed["status"] == "INVALID" and observed["bootstrap_ready"] is False
    assert observed["claim"] is not None
    assert observed["governance"] is None and observed["governance_error"]
    before = snapshot(cache)
    assert update.persist_resume_attempt_plan(cache, business_plan(index))["status"] == "error"
    assert snapshot(cache) == before


@pytest.mark.parametrize("field", [
    "execution_strategy", "outer_workflow_catalog", "selected_outer_occurrences",
    "current_outer_occurrence", "dispatch_plan",
])
def test_begin_and_governance_do_not_fabricate_outer_preparation(workspace, field):
    cache, _, _ = workspace
    write_index(cache, selected_index())
    assert update.begin_engine_step(cache, SETUP)["status"] == "ok"
    admit(workspace)
    index = read_index(cache)
    index.pop(field)
    write_index(cache, index)
    observed = inspect_setup(cache)
    assert observed["status"] == "BEGUN" and observed["claim"] is None
    assert observed["governance"]["status"] == "NOT_APPLICABLE"
    assert observed["bootstrap_ready"] is False and observed["bootstrap_error"]


def test_inspect_cli_exposes_only_compact_bound_setup_evidence(workspace, monkeypatch, capsys):
    cache, _, _ = workspace
    write_index(cache, selected_index())
    assert update.begin_engine_step(cache, SETUP)["status"] == "ok"
    admit(workspace)
    assert update.append_render_claim(cache, claim_payload(SETUP))["status"] == "ok"
    index = read_index(cache)
    secret = "unrelated-private-evidence"
    index["engine_self_status"][SETUP]["plan_persistence"]["private"] = secret
    index["render_claim_events"]["engine_self"][0]["claim"]["private"] = secret
    index["pipeline_metadata"]["governance_hash_verification"]["private"] = secret
    index["user_message"] = secret
    write_index(cache, index)
    before = snapshot(cache)
    monkeypatch.setattr(sys, "argv", ["human_intent_gate.py", "--cache-dir", str(cache), "--inspect"])
    assert gate.main() == 0
    projection = json.loads(capsys.readouterr().out)["resume_projection"]
    setup = projection["route_selection_setup"]
    assert setup["status"] == "CLAIMED" and setup["errors"] == []
    assert setup["trace_id"] == index["trace_id"] == setup["governance"]["trace_id"]
    assert setup["ticket_id"] == index["resume_ticket"]["ticket_id"]
    assert setup["entry_node"] == projection["current_node"] == "Start"
    assert secret not in json.dumps(projection)
    assert not {"engine_self_status", "render_claim_events", "pipeline_metadata", "user_message"} & projection.keys()
    assert "route_selection_setup" not in read_index(cache)
    assert snapshot(cache) == before


@pytest.mark.parametrize("case", ["old", "pause", "business"])
def test_legacy_pause_and_business_resume_do_not_gain_selection_setup(workspace, case):
    index = selected_index()
    if case == "old":
        index["engine_version"] = "6.21.2"
    elif case == "pause":
        index.pop("route_selection_resume")
        index.pop("resume_ticket")
    else:
        index["route_selection_resume"]["status"] = "BOOTSTRAPPED"
        index["resume_ticket"].pop("route_selection")
    assert "route_selection_setup" not in gate.build_resume_projection(index)


def test_resume_contract_keeps_projection_only_and_defines_interruption_states():
    main = json.loads((TOOLS.parent / "main.aisop.json").read_text(encoding="utf-8"))
    resume_exec = main[1]["content"]["functions"]["resumeExec"]
    assert "Reuse the entry precheck resume_projection" in resume_exec["step1"]
    assert "WAITING_USER_MENU_ONLY" in resume_exec["step1"]
    assert "No full-index" in resume_exec["step1"]
    rule = resume_exec["step2"]
    for phrase in (
        "same-trace/ticket/entry-bound resume_projection.route_selection_setup",
        "INVALID HALTS", "NOT_BEGUN follows PLAN/begin", "BEGUN reuses its plan_persistence",
        "without repeating PLAN/begin", "CLAIMED with bootstrap_ready=true skips setup PLAN/work/info/claim",
        "Refresh --inspect after writers", "Once ready and not already CLAIMED",
    ):
        assert phrase in rule
