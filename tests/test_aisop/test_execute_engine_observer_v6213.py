"""Versioned Router pause, selection resume, summary and Report observation."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from tests.test_aisop.test_execute_engine_public_chunk_observer import (
    engine_info,
    engine_plan,
    guarded_node_block,
)
import public_delivery_observer as observer
from public_output_contract import disclosure_for_language


VERSION = "6.21.3"
GUARD = observer.BOUNDARY_GUARD
SUMMARY = "Router.execution-summary"
SETUP = "Router.cache-setup"
MATCH = "Router.match"
REPORT_SUMMARY = "The first check has finished successfully. The second check found no issues."


def entry(mode: str = "RESUME") -> str:
    return f"{GUARD}\n\n\u2699 {mode} ENTRY\n\n{GUARD}"


def plan(node: str) -> str:
    return engine_plan(node).replace(
        "thought_must_use_user_language=yes\n",
        "User_Language=English\nThought_Output_MUST_USE=English\n",
    )


def info(node: str, state: str = "PASS", mode: str = "normal") -> str:
    return engine_info(node, mode=mode).replace("**Node State**: PASS", f"**Node State**: {state}")


def business(node="Start", *, state="PASS", summary=None, position=1, total=1):
    text = guarded_node_block(node, position=position, total=total).replace(
        "thought_must_use_user_language=yes\n",
        "User_Language=English\nThought_Output_MUST_USE=English\n",
    ).replace(f"node=[{position}/{total}] {node}", f"node={node}").replace(
        "**Node State**: PASS", f"**Node State**: {state}"
    )
    if summary is not None:
        start = text.index("**Report:**") + len("**Report:**")
        end = text.index("**Explain:**", start)
        text = text[:start] + "\n\n" + summary + "\n\n" + text[end:]
    return text


def menu() -> str:
    disclosure, _ = disclosure_for_language("en")
    return (f"{GUARD}\n\n[{disclosure}]\U0001f916 Choose the program.\n"
            "1. Run the selected program\n2. Cancel\n"
            f"\u2693 {observer._PLAN_AXIOM_LINE}\n\n{GUARD}\n")


def gate_context(header: str = "GATE CONTEXT") -> str:
    return f"{GUARD}\n\n{header}\nSelection is unresolved.\n\n{GUARD}"


def base_index() -> dict:
    return {
        "engine_version": VERSION, "user_language": "en", "user_message": "Run the test.",
        "turn_type": "user_intent", "trace_id": "observer-v6213-test", "origin_channel": "web",
        "started_at": "2026-09-02T00:00:00+00:00", "cache_schema_version": "1.0",
        "status": "completed", "pipeline_state": "COMPLETED", "execution_complete": True,
        "loading_mode": "normal", "execution_strategy": "outer_jit_subflow_v1",
        "package_name": "fixture", "nodes_in_path": ["Start"],
        "nodes_status": {"Start": {"status": "PASS"}},
        "render_claim_events": {"business": [], "engine_self": []},
        "delivery_observation": {"status": "UNVERIFIED", "observer": None,
                                 "observation_level": None, "expected_node_blocks": None,
                                 "observed_node_blocks": None},
    }


def pending_index() -> dict:
    index = base_index()
    index.pop("loading_mode")
    index.pop("execution_strategy")
    index.pop("package_name")
    index.update(status="waiting_user", pipeline_state="WAITING_USER", execution_complete=False,
                 nodes_in_path=[], nodes_status={}, current_node="RouterSelection")
    index["pending_human_choice"] = {
        "question_id": "selection-one", "status": "WAITING_USER", "pause_scope": "router_selection",
        "public_prompt": menu(), "execution_frozen": True, "delivery_status": "PENDING",
        "origin_channel": "web", "provenance_owner": "human_intent_gate",
    }
    index["human_doubt_gate"] = {
        "state": "WAITING_USER", "question_id": "selection-one", "execution_frozen": True,
        "provenance_owner": "human_intent_gate",
    }
    return index


def pause_text() -> str:
    return entry("FAST") + plan(MATCH) + info(MATCH, "WAITING_USER") + gate_context() + menu()


def resumed_index(*, selection=True, before=None, retired=False) -> dict:
    index = base_index()
    index["expected_engine_self_claims"] = [SETUP, SUMMARY] if selection else [MATCH, SETUP, SUMMARY]
    ticket_id = "selection-ticket" if selection else "business-ticket"
    event = {
        "event_id": "attempt-one", "source_id": ticket_id, "source_kind": "human_answer",
        "node": "Start", "completed_nodes_before_resume": [],
        "engine_claims_before_resume": before if before is not None else ([SETUP] if selection else [MATCH, SETUP]),
        "status": "PERSISTED", "provenance_owner": "resume_plan",
        "plan": {"node": "Start", "position": 1, "total": 1, "execute_mode": "inline",
                 "expected_agent_id": "inline_planned", "User_Language": "English",
                 "Thought_Output_MUST_USE": "English"},
    }
    ticket = {
        "ticket_id": ticket_id, "status": "CONSUMED", "kind": "human_answer", "entry_node": "Start",
        "trace_id": index["trace_id"], "question_id": "selection-one" if selection else "business-one",
        "route_selection": selection, "resume_plan_event_id": event["event_id"],
        "provenance_owner": "human_intent_gate",
    }
    if retired:
        event.update(status="RETIRED", previous_status="PERSISTED", retired_reason="run_terminal:COMPLETED")
        ticket.update(status="RETIRED", previous_status="CONSUMED", retired_reason="run_terminal:COMPLETED")
    index.update(active_resume_attempt=copy.deepcopy(event), resume_plan_events=[event], resume_ticket=ticket)
    index["route_selection_resume"] = {
        "status": "BOOTSTRAPPED", "entry_node": "Start", "first_occurrence": "Start",
        "provenance_owner": "human_intent_gate",
    }
    return index


def resumed_text(*, setup=True, summary=True) -> str:
    return (entry() + (plan(SETUP) + info(SETUP) if setup else "") + business()
            + (plan(SUMMARY) + info(SUMMARY) if summary else ""))


def persisted(tmp_path: Path, index: dict, text: str) -> dict:
    (tmp_path / "_index.json").write_text(json.dumps(index), encoding="utf-8")
    return observer.observe_persisted_response(tmp_path, text)


@pytest.mark.parametrize("mode,expected", [("normal", 3), ("node", 4), ("lite", 3)])
def test_summary_plan_versioned_default_and_counts(mode, expected):
    blocks = observer.ENGINE_SELF_BLOCKS_BY_MODE[mode]
    planned = observer._engine_plan_blocks(mode, VERSION)
    text = "".join((plan(node) if node in planned else "") + info(node, mode=mode) for node in blocks)
    result = observer.observe_public_chunks([], [text], terminal="complete", engine_mode=mode, engine_version=VERSION)
    assert result["status"] == "PASS", result
    assert result["expected_engine_blocks"] == len(blocks)
    assert result["expected_engine_plan_blocks"] == result["observed_engine_plan_blocks"] == expected
    legacy = observer._engine_plan_blocks(mode, "6.21.2")
    assert SUMMARY not in legacy


@pytest.mark.parametrize("mutation,field", [
    ("missing", "missing_engine_plans"), ("late", "late_engine_plans"), ("duplicate", "duplicate_engine_plans"),
])
def test_summary_plan_missing_late_duplicate_fail(mutation, field):
    text = {"missing": info(SUMMARY), "late": info(SUMMARY) + plan(SUMMARY),
            "duplicate": plan(SUMMARY) * 2 + info(SUMMARY)}[mutation]
    result = observer.observe_public_chunks([], [text], terminal="complete", engine_mode="normal",
                                           engine_version=VERSION, engine_expected_blocks=[SUMMARY])
    assert result["status"] == "FAIL"
    assert result[field] == [SUMMARY]


def test_summary_plan_cannot_precede_business_delivery():
    text = plan(SUMMARY) + business() + info(SUMMARY)
    result = observer.observe_public_chunks(["Start"], [text], terminal="complete", engine_mode="normal",
                                           engine_version=VERSION, engine_expected_blocks=[SUMMARY])
    assert result["engine_format_violations"][SUMMARY] == ["SUMMARY_PLAN_BEFORE_BUSINESS_INFO"]


def test_v62115_summary_preflight_binds_outer_and_internal_status_counts(tmp_path):
    index = base_index()
    index["engine_version"] = "6.21.15"
    index["terminal_summary_truth"] = {
        "outer_node_status_counts": {
            "status": "PASS", "total": 7, "PASS": 7, "DEGRADED": 0,
            "PARTIAL": 0, "FAIL": 0, "ABORTED": 0,
            "provenance_owner": "agent_update_index",
        },
        "internal_node_status_counts": {
            "status": "PASS", "total": 8, "PASS": 7, "DEGRADED": 1,
            "PARTIAL": 0, "FAIL": 0, "ABORTED": 0,
            "manifest_parents": 1, "invalid_parents": [],
            "provenance_owner": "agent_update_index",
        },
    }
    (tmp_path / "_index.json").write_text(json.dumps(index), encoding="utf-8")
    audit = (
        "nodes_executed=7 passed=7 degraded=0 other=0 tc=16 | "
        "agent_spawns=1 internal_steps=8 internal_passed=7 "
        "internal_degraded=1 internal_other=0 | dispatch_audit severity=OK"
    )
    text = info(SUMMARY).replace("**For Audit**: fixture", f"**For Audit**: {audit}")

    result = observer.validate_engine_block_text(
        text, SUMMARY, mode="normal", cache_dir=tmp_path
    )

    assert result["status"] == "PASS", result
    wrong = observer.validate_engine_block_text(
        text.replace("internal_degraded=1", "internal_degraded=0"),
        SUMMARY,
        mode="normal",
        cache_dir=tmp_path,
    )
    assert wrong["status"] == "FAIL"
    assert "SUMMARY_INTERNAL_STATUS_PROJECTION_MISMATCH" in wrong["errors"]


def test_first_router_pause_is_seven_part_no_claim_and_no_business_denominator(tmp_path):
    index = pending_index()
    original = copy.deepcopy(index)
    direct = observer._observe_router_selection_pause(index, pause_text())
    assert direct["status"] == "PASS", direct
    assert index == original
    result = persisted(tmp_path, index, pause_text())
    assert result["status"] == "PASS", result
    assert result["capture_terminal"] == "paused"
    assert result["expected_node_blocks"] == 0
    assert result["expected_engine_blocks"] == result["observed_engine_blocks"] == 1
    assert result["expected_engine_plan_blocks"] == 1
    assert result["render_claim_delivery_mismatches"] == []
    assert json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))["render_claim_events"] == original["render_claim_events"]


def test_v62115_router_pause_uses_the_decorated_authoritative_context_header():
    index = pending_index()
    index["engine_version"] = "6.21.15"
    text = (
        entry("FAST")
        + plan(MATCH)
        + info(MATCH, "WAITING_USER")
        + gate_context("▣ GATE CONTEXT").replace(
            "Selection is unresolved.",
            "Narrative may mention GATE CONTEXT without becoming a second title.",
        )
        + menu()
    )

    result = observer._observe_router_selection_pause(index, text)

    assert result["status"] == "PASS", result


@pytest.mark.parametrize("count", [0, 2])
def test_v62115_router_pause_rejects_missing_or_duplicate_authoritative_context(count):
    index = pending_index()
    index["engine_version"] = "6.21.15"
    context = gate_context("▣ GATE CONTEXT") * count
    text = entry("FAST") + plan(MATCH) + info(MATCH, "WAITING_USER") + context + menu()

    result = observer._observe_router_selection_pause(index, text)

    assert result["status"] == "FAIL"
    assert "ROUTER_GATE_CONTEXT_COUNT_NOT_ONE" in result["engine_observation"][
        "engine_format_violations"
    ][MATCH]


@pytest.mark.parametrize("mutation", ["missing", "pass", "node_message", "no_context", "reversed", "duplicate", "tail", "extra_setup"])
def test_router_pause_rejects_invalid_mid_state_sequence(mutation):
    index = pending_index()
    text = pause_text()
    middle = info(MATCH, "WAITING_USER")
    if mutation == "missing":
        text = text.replace(middle, "")
    elif mutation == "pass":
        text = text.replace(middle, info(MATCH))
    elif mutation == "node_message":
        text = text.replace("**Report:**", "**Node Message:**\n\nN/A\n\n**Report:**", 1)
    elif mutation == "no_context":
        text = text.replace(gate_context(), "")
    elif mutation == "reversed":
        text = text.replace(middle + gate_context(), gate_context() + middle)
    elif mutation == "duplicate":
        text = text.replace(middle, middle * 2)
    elif mutation == "tail":
        text += "not allowed"
    else:
        text = text.replace(gate_context(), plan(SETUP) + info(SETUP) + gate_context())
    assert observer._observe_router_selection_pause(index, text)["status"] == "FAIL"


@pytest.mark.parametrize("field", ["frozen", "owner", "question", "claim"])
def test_router_pause_requires_authority_and_forbids_terminal_claim(field):
    index = pending_index()
    if field == "frozen":
        index["pending_human_choice"]["execution_frozen"] = False
    elif field == "owner":
        index["human_doubt_gate"]["provenance_owner"] = "executor"
    elif field == "question":
        index["human_doubt_gate"]["question_id"] = "wrong"
    else:
        index["render_claim_events"]["engine_self"].append({"node": MATCH})
    assert observer._observe_router_selection_pause(index, pause_text())["status"] == "FAIL"


def test_invalid_reply_representation_requires_no_new_info_and_preserves_menu(tmp_path):
    index = pending_index()
    first = persisted(tmp_path, index, pause_text())
    assert first["status"] == "PASS"
    result = observer.observe_persisted_response(tmp_path, menu())
    assert result["status"] == "PASS", result
    assert result["router_execution"]["representation"] is True
    assert result["expected_engine_blocks"] == result["observed_engine_blocks"] == 0
    assert result["expected_node_blocks"] == 0


def test_first_menu_alone_is_not_a_representation():
    result = observer._observe_router_selection_pause(pending_index(), menu())
    assert result["status"] == "FAIL"
    assert result["code"] == "ROUTER_PAUSE_REPRESENTATION_UNVERIFIED"
    assert result["representation"] is False


@pytest.mark.parametrize("delivery_status", ["NOT_OBSERVED", "PENDING"])
def test_representation_reuses_bound_previous_observation(tmp_path, delivery_status):
    persisted(tmp_path, pending_index(), pause_text())
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    index["pending_human_choice"]["delivery_status"] = delivery_status
    result = persisted(tmp_path, index, menu())
    assert result["status"] == "PASS", result
    assert result["router_execution"]["representation"] is True
    assert result["expected_engine_blocks"] == result["observed_engine_blocks"] == 0
    repeated = observer.observe_persisted_response(tmp_path, menu())
    assert repeated["status"] == "PASS"


@pytest.mark.parametrize("mutation", ["observer", "question", "hash", "delivery_owner", "no_middle"])
def test_representation_rejects_untrusted_or_unbound_history(tmp_path, mutation):
    persisted(tmp_path, pending_index(), pause_text())
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    index["pending_human_choice"]["delivery_status"] = "NOT_OBSERVED"
    prior = index["delivery_observation"]
    prior.pop("pause_receipts", None)  # Exercise the strict legacy evidence path.
    if mutation == "observer":
        prior["observer"] = "executor"
    elif mutation == "question":
        prior["router_execution"]["question_id"] = "another-question"
    elif mutation == "hash":
        prior["human_choice_delivery"]["public_prompt_sha256"] = "0" * 64
    elif mutation == "delivery_owner":
        prior["human_choice_delivery"]["provenance_owner"] = "executor"
    else:
        prior["router_execution"]["mid_state_observed"] = False
    result = observer._observe_router_selection_pause(index, menu())
    assert result["status"] == "FAIL"
    assert result["code"] == "ROUTER_PAUSE_REPRESENTATION_UNVERIFIED"


def test_representation_uses_exact_choice_receipt_despite_unrelated_router_failure(tmp_path):
    initial = pending_index()
    initial["engine_version"] = "6.21.11"
    persisted(tmp_path, initial, pause_text())
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    index["pending_human_choice"]["delivery_status"] = "PENDING"
    index["delivery_observation"]["router_execution"]["status"] = "FAIL"
    result = persisted(tmp_path, index, menu())
    assert result["router_execution"]["status"] == "PASS", result
    assert result["router_execution"]["representation"] is True


def test_generic_router_material_doubt_uses_the_same_mid_state_protocol(tmp_path):
    index = pending_index()
    index["current_node"] = "Router.match"
    index["pending_human_choice"]["pause_scope"] = "runtime"
    result = persisted(tmp_path, index, pause_text())
    assert result["status"] == "PASS", result
    assert result["observed_engine_block_names"] == [MATCH]
    assert result["expected_node_blocks"] == 0
    missing = persisted(tmp_path, index, entry("FAST") + plan(MATCH) + gate_context() + menu())
    assert missing["status"] == "FAIL"


@pytest.mark.parametrize("branch", ["no_match", "cancel"])
def test_router_mid_state_does_not_relax_no_match_or_cancel(branch):
    index = pending_index()
    index["pending_human_choice"]["status"] = "CANCELLED"
    if branch == "no_match":
        index.update(status="completed", execution_mode="direct_reply", route="no_match", ai_response=menu())
    else:
        index.update(status="abandoned", pipeline_state="ABANDONED", terminal_reason="human_cancelled_from_hsaw_choice")
        index["human_doubt_gate"].update(state="CANCELLED", reason_code="HUMAN_CANCEL_OPTION_SELECTED",
                                        resolution={"selected": {"kind": "cancel"}})
    result = observer._observe_router_execution(index, pause_text())
    assert result["status"] == "FAIL"
    assert "ROUTER_OUTPUT_PRESENT" in result["code"]


def test_historical_selection_still_accepts_no_mid_state():
    index = pending_index()
    index["engine_version"] = "6.21.2"
    assert observer._observe_router_execution(index, menu())["status"] == "PASS"
    assert observer._observe_router_execution(index, pause_text())["status"] == "FAIL"


def test_ready_selection_ticket_scopes_setup_but_does_not_authorize_business_plan(tmp_path):
    index = resumed_index()
    index.pop("active_resume_attempt")
    index["resume_plan_events"] = []
    index["resume_ticket"]["status"] = "READY"
    index["resume_ticket"].pop("resume_plan_event_id")
    index["route_selection_resume"]["status"] = "COMMITTED"
    result = persisted(tmp_path, index, resumed_text())
    assert result["recovery_scope_source"] == "selection_ticket"
    assert result["observed_engine_block_names"] == [SETUP, SUMMARY]
    assert result["pre_resume_unobserved_engine_blocks"] == []
    assert result["resume_entry_discipline"]["status"] == "FAIL"
    assert result["status"] == "FAIL"


@pytest.mark.parametrize("retired", [False, True])
@pytest.mark.parametrize("mode", ["normal", "node", "lite"])
def test_selection_resume_does_not_subtract_same_invocation_setup(tmp_path, retired, mode):
    index = resumed_index(retired=retired)
    index["loading_mode"] = mode
    result = persisted(tmp_path, index, resumed_text())
    assert result["status"] == "PASS", result
    assert result["expected_engine_blocks"] == result["expected_engine_plan_blocks"] == 2
    assert result["observed_engine_block_names"] == [SETUP, SUMMARY]
    assert SETUP not in result["pre_resume_unobserved_engine_blocks"]


def test_missing_setup_fails_even_when_before_resume_snapshot_contains_claim(tmp_path):
    result = persisted(tmp_path, resumed_index(), resumed_text(setup=False))
    assert result["status"] == "FAIL"
    assert SETUP in result["missing_engine_blocks"]


def test_setup_from_previous_invocation_cannot_satisfy_current_selection(tmp_path):
    text = entry("FAST") + plan(SETUP) + info(SETUP) + resumed_text(setup=False)
    result = persisted(tmp_path, resumed_index(), text)
    assert SETUP in result["missing_engine_blocks"]


def test_whole_run_router_pause_history_does_not_pollute_selection_scope(tmp_path):
    result = persisted(tmp_path, resumed_index(), pause_text() + resumed_text())
    assert result["status"] == "PASS", result
    assert result["unexpected_engine_blocks"] == []


def test_later_business_resume_does_not_repeat_setup(tmp_path):
    index = resumed_index(selection=False)
    result = persisted(tmp_path, index, resumed_text(setup=False))
    assert result["status"] == "PASS", result
    assert result["expected_engine_blocks"] == result["expected_engine_plan_blocks"] == 1
    assert SETUP in result["pre_resume_unobserved_engine_blocks"]
    repeated = persisted(tmp_path, index, resumed_text())
    assert repeated["status"] == "FAIL"
    assert SETUP in repeated["unexpected_engine_blocks"]


@pytest.mark.parametrize("field", ["source_id", "trace_id", "entry_node", "provenance_owner", "route_selection"])
def test_selection_ticket_must_match_trusted_attempt(field):
    index = resumed_index()
    if field == "source_id":
        index["resume_ticket"]["ticket_id"] = "other"
    else:
        index["resume_ticket"][field] = False if field == "route_selection" else "other"
    attempt = observer._trusted_resume_plan(index)
    assert attempt is not None
    assert observer._selection_resume_ticket(index, attempt) is None


@pytest.mark.parametrize("mode", ["normal", "node", "lite"])
def test_pause_finally_removes_summary_after_resume_projection(tmp_path, mode):
    index = resumed_index(selection=False)
    index.update(loading_mode=mode, status="waiting_user", pipeline_state="WAITING_USER",
                 execution_complete=False, current_node="Start")
    index["nodes_status"]["Start"]["status"] = "WAITING_USER"
    result = persisted(tmp_path, index, entry() + business(state="WAITING_USER"))
    assert result["expected_engine_blocks"] == result["expected_engine_plan_blocks"] == 0
    assert result["missing_engine_blocks"] == []
    assert result["resume_entry_discipline"]["status"] == "PASS"


@pytest.mark.parametrize("substitute", [SETUP, SUMMARY, "WrongBusiness", "unguarded"])
def test_engine_plan_or_wrong_plan_cannot_replace_ticket_business_plan(substitute):
    index = resumed_index()
    body = plan(substitute) if substitute in {SETUP, SUMMARY} else business("WrongBusiness")
    if substitute == "unguarded":
        body = business().replace(f"{GUARD}\n\n", "", 1)
    result = observer._observe_resume_entry_discipline(
        entry() + body, required=True, strict_v2=True, engine_version=VERSION,
        resume_attempt=observer._trusted_resume_plan(index),
    )
    assert result["status"] == "FAIL"


def test_setup_info_must_precede_bound_business_plan():
    index = resumed_index()
    result = observer._observe_resume_entry_discipline(
        entry() + business() + plan(SETUP) + info(SETUP), required=True, strict_v2=True,
        engine_version=VERSION, resume_attempt=observer._trusted_resume_plan(index), require_setup=True,
    )
    assert result["code"] == "RESUME_SETUP_BEFORE_BUSINESS_PLAN_REQUIRED"


def report_index(tmp_path, summary):
    index = base_index()
    index.pop("loading_mode")
    index.pop("execution_strategy")
    raw = json.dumps({"user_summary": summary, "status": "PASS", "completed": True}).encode()
    (tmp_path / "fixture.Start.json").write_bytes(raw)
    index["nodes_status"]["Start"]["node_render_readiness"] = {
        "status": "READY", "provenance_owner": "agent_update_index",
        "node_cache_sha256": hashlib.sha256(raw).hexdigest(),
    }
    index["render_claim_events"]["business"] = [{
        "node": "Start", "sequence": 1,
        "claim": {"report_verbatim_user_summary": True, "sections_rendered": []},
    }]
    return index


def test_report_mismatch_survives_hsaw_pass_override(tmp_path):
    index = report_index(tmp_path, REPORT_SUMMARY)
    index.update(status="waiting_user", pipeline_state="WAITING_USER", execution_complete=False, current_node="Gate")
    index["nodes_in_path"].append("Gate")
    index["nodes_status"]["Gate"] = {"status": "WAITING_USER"}
    index["pending_human_choice"] = {**pending_index()["pending_human_choice"], "pause_scope": "runtime"}
    text = business(summary="Both checks passed.", total=2) + business("Gate", state="WAITING_USER", position=2, total=2) + menu()
    result = persisted(tmp_path, index, text)
    assert result["router_execution"]["status"] == "PASS"
    assert result["report_fidelity"]["status"] == "MISMATCH"
    assert result["status"] == "FAIL"
    assert result["render_claim_delivery_mismatches"][0]["node"] == "Start"


def test_report_aggregation_keeps_raw_offsets_and_metadata_only(tmp_path):
    summary = REPORT_SUMMARY
    index = report_index(tmp_path, summary)
    text = entry("FAST") + business(summary=summary)
    result = persisted(tmp_path, index, text)
    fidelity = result["report_fidelity"]
    assert fidelity["status"] == "PASS"
    assert fidelity["compared_count"] == fidelity["evaluated_count"] == 1
    item = fidelity["observations"][0]
    assert text[item["summary_start"]:item["summary_end"]] == summary
    assert hashlib.sha256(text.encode()).hexdigest() == result["observed_text_sha256"]
    assert summary not in json.dumps(fidelity)


def test_report_unverified_does_not_become_semantic_failure_or_comparison_pass(tmp_path):
    index = report_index(tmp_path, REPORT_SUMMARY)
    (tmp_path / "fixture.Start.json").write_text('{"user_summary":"changed"}', encoding="utf-8")
    result = persisted(tmp_path, index, business(summary="Both checks passed."))
    assert result["status"] == "PASS", result
    assert result["report_fidelity"]["status"] == "UNVERIFIED"
    assert result["report_fidelity"]["compared_count"] == 0
    assert result["report_fidelity"]["observations"][0]["cache_integrity_status"] == "MISMATCH"
    assert result["render_claim_delivery_mismatches"] == []


@pytest.mark.parametrize("kind", ["waiting", "unguarded", "broken", "engine"])
def test_report_only_observes_terminal_canonical_business_blocks(tmp_path, kind):
    index = report_index(tmp_path, "A check completed. A second check completed.")
    text = {"waiting": business(state="WAITING_USER"), "unguarded": business().replace(GUARD, ""),
            "broken": business().replace("**Explain:**", "Explain:"), "engine": info(SUMMARY)}[kind]
    result = observer._observe_report_fidelity(tmp_path, index, text)
    assert result["status"] == "NOT_APPLICABLE"
    assert result["evaluated_count"] == 0


def test_report_is_not_retroactively_required_for_old_versions(tmp_path):
    index = report_index(tmp_path, "A check completed. A second check completed.")
    index["engine_version"] = "6.21.2"
    result = persisted(tmp_path, index, business(summary="Rephrased."))
    assert "report_fidelity" not in result
