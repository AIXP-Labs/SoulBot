"""Doc 385/386 machine receipts, claim gates, and same-cache resume ordering."""

from __future__ import annotations

import copy
import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest


TOOLS = (
    Path(__file__).resolve().parents[2]
    / "examples/simple/Soul_Agent/soulrun_aiap/python_tools"
)
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import agent_update_index as update  # noqa: E402
import dispatch_audit as audit  # noqa: E402
import resume_plan as resume  # noqa: E402
from engine_contracts import verify_governance_directory  # noqa: E402
from public_output_contract import AXIOM_LINE, disclosure_for_language  # noqa: E402


SETUP = "Router.cache-setup"
SUMMARY = "Router.execution-summary"
START = "2026-01-01T00:00:00+00:00"


def write_index(cache, index):
    (cache / "_index.json").write_text(json.dumps(index), encoding="utf-8")


def read_index(cache):
    return json.loads((cache / "_index.json").read_text(encoding="utf-8"))


def snapshot(cache):
    return {
        path.name: (path.read_bytes(), path.stat().st_mtime_ns)
        for path in cache.iterdir() if path.is_file()
    }


def base_index(mode="normal", version="6.21.3"):
    return {
        "engine_version": version,
        "cache_schema_version": "1.0",
        "user_message": "fixture",
        "user_language": "en",
        "trace_id": "engine-step-test",
        "started_at": START,
        "status": "in_progress",
        "loading_mode": mode,
        "execution_mode": mode,
        "package_name": "fixture",
        "aiap_name": "fixture",
        "entry_path": "/fixture/main.aisop.json",
        "engine_file": f"{mode}_engine.aisop.json",
        "expected_engine_self_claims": [SETUP, SUMMARY],
        "nodes_in_path": [],
        "nodes_status": {},
    }


def claim_payload(node, lines=9):
    return {
        "entity_kind": "engine_self",
        "node": node,
        "executor_claimed_rendered": True,
        "claim": {
            "sections_rendered": [
                "separator", "Node State", "For Audit", "Report", "Explain",
                "Axiom Governance", "End Separator",
            ],
            "separator_len": 3,
            "plan_line_count": lines,
            "ag_line_count": 5,
            "section_blank_lines": 6,
            "boundary_emission_intent": "VISIBLE_GUARD_INTERNAL_LF2",
            "boundary_delivery_status": "UNVERIFIED",
            "user_language_used": "en",
        },
    }


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            anchor = datetime(2026, 1, 2, tzinfo=timezone.utc)
            return anchor.astimezone(tz) if tz is not None else anchor.replace(tzinfo=None)

    # Authorization tests must not depend on the WSL guest wall clock stepping backwards.
    # Clock-boundary tests below inject their own clock and retain fail-closed behavior.
    monkeypatch.setattr(update, "datetime", FixtureClock)
    monkeypatch.setattr(resume, "datetime", FixtureClock)
    engine = tmp_path / "engine"
    engine.mkdir()
    contract = engine / "render_contract.json"
    contract.write_bytes(b'{"fixture": "engine-step"}\n')
    digest = hashlib.sha256(contract.read_bytes()).hexdigest()
    (engine / "main.aisop.json").write_text(json.dumps([
        {"role": "system", "content": {"render_contract_spec": {
            "file": "render_contract.json", "sha256": digest,
        }}},
    ]), encoding="utf-8")
    monkeypatch.setattr(update, "_HERE", engine / "python_tools")
    cache = tmp_path / "cache"
    cache.mkdir()
    write_index(cache, base_index())
    return cache, contract, digest


@pytest.mark.parametrize("node", [SETUP, SUMMARY])
@pytest.mark.parametrize("mode", ["normal", "node", "lite"])
def test_begin_persists_only_fixed_receipt_and_is_byte_idempotent(workspace, node, mode):
    cache, _, digest = workspace
    original = base_index(mode)
    write_index(cache, original)
    result = update.begin_engine_step(cache, node)
    assert result["status"] == "ok", result
    receipt = result["plan_persistence"]
    assert receipt == {
        "phase": "before_work",
        "persisted_at": receipt["persisted_at"],
        "render_contract_sha256": digest,
        "provenance_owner": "agent_update_index",
    }
    assert datetime.fromisoformat(receipt["persisted_at"]).utcoffset() is not None
    assert read_index(cache) == {
        **original, "engine_self_status": {node: {"plan_persistence": receipt}},
    }
    before = snapshot(cache)
    repeated = update.begin_engine_step(cache, node)
    assert repeated["status"] == "ok" and repeated["idempotent"] is True
    assert repeated["plan_persistence"] == receipt
    assert snapshot(cache) == before
    assert "public_text" not in result and "plan" not in result


@pytest.mark.parametrize("node", [SETUP, SUMMARY])
def test_begin_dry_run_and_concurrent_retries(workspace, node):
    cache, _, _ = workspace
    before = snapshot(cache)
    dry = update.begin_engine_step(cache, node, dry_run=True)
    assert dry["status"] == "ok" and dry["plan_persistence"]
    assert snapshot(cache) == before
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: update.begin_engine_step(cache, node), range(2)))
    assert all(result["status"] == "ok" for result in results), results
    assert sorted(result["idempotent"] for result in results) == [False, True]
    assert results[0]["plan_persistence"] == results[1]["plan_persistence"]


@pytest.mark.parametrize("field", ["source_evidence_audit", "terminal_summary_truth", "ledger", "mirror"])
def test_summary_begin_refuses_backfill_but_reuses_existing_receipt(workspace, field):
    cache, _, _ = workspace
    initial = update.begin_engine_step(cache, SUMMARY)
    assert initial["status"] == "ok", initial
    with_receipt = read_index(cache)
    if field == "ledger":
        with_receipt["render_claim_events"] = {"engine_self": [{"node": SUMMARY}]}
    elif field == "mirror":
        with_receipt["engine_self_status"][SUMMARY]["node_info_hard_format_claim"] = {}
    else:
        with_receipt[field] = {}
    write_index(cache, with_receipt)
    before = snapshot(cache)
    repeated = update.begin_engine_step(cache, SUMMARY)
    assert repeated["idempotent"] is True
    assert snapshot(cache) == before
    del with_receipt["engine_self_status"][SUMMARY]["plan_persistence"]
    write_index(cache, with_receipt)
    before = snapshot(cache)
    rejected = update.begin_engine_step(cache, SUMMARY)
    assert rejected["status"] == "error"
    assert "ENGINE_STEP_PLAN_LATE_PERSISTENCE_REFUSED" in rejected["errors"][0]
    assert snapshot(cache) == before


@pytest.mark.parametrize("node", [SETUP, SUMMARY])
@pytest.mark.parametrize("field,value", [
    ("phase", "after_work"),
    ("provenance_owner", "executor"),
    ("render_contract_sha256", "b" * 64),
    ("persisted_at", "not-a-time"),
    ("persisted_at", "2099-01-01T00:00:00+00:00"),
    ("persisted_at", "2020-01-01T00:00:00+00:00"),
    ("persisted_at", "2026-01-02T00:00:00"),
])
def test_untrusted_begin_is_never_refreshed_or_accepted_by_claim(workspace, node, field, value):
    cache, _, _ = workspace
    assert update.begin_engine_step(cache, node)["status"] == "ok"
    index = read_index(cache)
    index["engine_self_status"][node]["plan_persistence"][field] = value
    write_index(cache, index)
    before = snapshot(cache)
    for result in (update.begin_engine_step(cache, node), update.append_render_claim(cache, claim_payload(node))):
        assert result["status"] == "error", result
        assert any("ENGINE_STEP_PLAN_UNTRUSTED" in error for error in result["errors"])
    assert snapshot(cache) == before


@pytest.mark.parametrize("node", [SETUP, SUMMARY])
@pytest.mark.parametrize("receipt_offset,claim_offset,valid", [
    pytest.param(-1, None, True, id="existing-receipt"),
    pytest.param(0, None, True, id="receipt-at-now"),
    pytest.param(-1, 0, True, id="claim-at-now"),
    pytest.param(-1, -1, True, id="claim-at-receipt"),
    pytest.param(1, None, False, id="future-receipt"),
    pytest.param(-1, 1, False, id="future-claim"),
    pytest.param(-1, -2, False, id="claim-before-receipt"),
    pytest.param(-3, None, False, id="receipt-before-start"),
])
def test_engine_step_time_validation_anchors_one_wall_clock_sample(
    monkeypatch, node, receipt_offset, claim_offset, valid,
):
    anchor = datetime(2026, 1, 2, tzinfo=timezone.utc)
    calls = []

    class RewindingClock(datetime):
        @classmethod
        def now(cls, tz=None):
            value = anchor - timedelta(microseconds=len(calls))
            calls.append(value)
            return value

    index = base_index()
    index["started_at"] = (anchor - timedelta(seconds=2)).isoformat()
    index["engine_self_status"] = {node: {"plan_persistence": {
        "phase": "before_work",
        "persisted_at": (anchor + timedelta(seconds=receipt_offset)).isoformat(),
        "render_contract_sha256": "a" * 64,
        "provenance_owner": "agent_update_index",
    }}}
    claimed_at = None if claim_offset is None else (anchor + timedelta(seconds=claim_offset)).isoformat()
    before = copy.deepcopy(index)
    monkeypatch.setattr(resume, "datetime", RewindingClock)
    error = resume.engine_step_plan_error(index, node, "a" * 64, claimed_at=claimed_at)
    assert (error is None) is valid, error
    if not valid:
        assert "invalid before_work timestamp" in error
    assert calls == [anchor]
    assert index == before


def test_begin_retry_is_byte_idempotent_with_intra_validation_clock_rollback(workspace, monkeypatch):
    cache, _, _ = workspace
    begin = update.begin_engine_step(cache, SETUP)
    assert begin["status"] == "ok", begin
    anchor = datetime.fromisoformat(begin["plan_persistence"]["persisted_at"]) + timedelta(seconds=1)
    calls = []

    class RewindingClock(datetime):
        @classmethod
        def now(cls, tz=None):
            value = anchor - timedelta(microseconds=len(calls))
            calls.append(value)
            return value

    monkeypatch.setattr(resume, "datetime", RewindingClock)
    before = snapshot(cache)
    repeated = update.begin_engine_step(cache, SETUP)
    assert repeated["status"] == "ok" and repeated["idempotent"] is True, repeated
    assert repeated["plan_persistence"] == begin["plan_persistence"]
    assert calls == [anchor]
    assert snapshot(cache) == before


def test_contract_bytes_are_verified_before_begin_or_retry(workspace):
    cache, contract, _ = workspace
    contract.write_bytes(b'{"fixture":"tampered"}')
    before = snapshot(cache)
    result = update.begin_engine_step(cache, SETUP)
    assert result["status"] == "error"
    assert "render contract verification failed" in result["errors"][0]
    assert snapshot(cache) == before


@pytest.mark.parametrize("version,summary_lines", [("6.21.2", "N/A"), ("6.21.3", 9)])
def test_fresh_setup_and_summary_complete_through_real_claim_writers(workspace, version, summary_lines):
    cache, contract, _ = workspace
    index = base_index("lite", version)
    index["expected_engine_self_claims"] = ["Router.match", SETUP, SUMMARY]
    write_index(cache, index)
    assert update.append_render_claim(cache, claim_payload("Router.match"))["status"] == "ok"
    if version == "6.21.3":
        assert update.begin_engine_step(cache, SETUP)["status"] == "ok"
    evidence = verify_governance_directory(contract.parent, trace_id=index["trace_id"])
    assert update.persist_governance_verification(cache, evidence)["status"] == "ok"
    setup_claim = update.append_render_claim(cache, claim_payload(SETUP))
    assert setup_claim["status"] == "ok", setup_claim
    if version == "6.21.3":
        begin = update.begin_engine_step(cache, SUMMARY)
        assert begin["status"] == "ok", begin
    index = read_index(cache)
    index.update(status="completed", l10_audit={"Real Done Flow": {}})
    write_index(cache, index)
    accounting = update.prepare_terminal_accounting(cache)
    assert accounting["status"] == "ok", accounting
    guard = "\u00b7" * 5
    answer = (
        f"{guard}\n\n[{disclosure_for_language('en')[0]}]\U0001f916 Result.\n"
        f"\u2693 {AXIOM_LINE}\n\n{guard}\n"
    )
    candidate = cache / "_tmp_final_answer.txt"
    candidate.write_bytes(answer.encode("utf-8"))
    validated = update.prepare_final_user_answer(cache, candidate)
    assert validated["status"] == "ok", validated
    final = update.append_render_claim(cache, claim_payload(SUMMARY, summary_lines))
    assert final["status"] == "ok" and final["completion_finalized"] is True, final
    index = read_index(cache)
    assert index["render_claim_events"]["engine_self"][-1]["claim"]["plan_line_count"] == summary_lines
    if version == "6.21.3":
        assert index["engine_self_status"][SUMMARY]["plan_persistence"] == begin["plan_persistence"]
    else:
        assert "plan_persistence" not in index["engine_self_status"][SUMMARY]
    assert index["terminal_summary_truth"]["provenance_owner"] == "agent_update_index"
    before = snapshot(cache)
    if version == "6.21.3":
        assert update.begin_engine_step(cache, SUMMARY)["idempotent"] is True
    assert update.append_render_claim(cache, claim_payload(SUMMARY, summary_lines))["status"] == "error"
    assert snapshot(cache) == before


def test_begin_and_claim_are_local_to_the_requested_cache(workspace):
    cache, _, _ = workspace
    other = cache.parent / "other-cache"
    other.mkdir()
    other_index = base_index()
    other_index["trace_id"] = "other-trace"
    write_index(other, other_index)
    other_before = snapshot(other)
    assert update.begin_engine_step(cache, SETUP)["status"] == "ok"
    assert snapshot(other) == other_before
    rejected = update.append_render_claim(other, claim_payload(SETUP))
    assert rejected["status"] == "error"
    assert any("ENGINE_STEP_PLAN_REQUIRED" in error for error in rejected["errors"])
    assert snapshot(other) == other_before
    assert update.append_render_claim(cache, claim_payload(SETUP))["status"] == "ok"


@pytest.mark.parametrize("mode", ["normal", "node", "lite"])
def test_fresh_setup_begins_before_engine_and_execution_metadata_exist(workspace, mode):
    cache, _, _ = workspace
    index = base_index(mode)
    index.pop("execution_mode")
    index.pop("engine_file")
    write_index(cache, index)
    result = update.begin_engine_step(cache, SETUP)
    assert result["status"] == "ok", result
    final = read_index(cache)
    assert "execution_mode" not in final and "engine_file" not in final
    assert "pipeline_metadata" not in final
    assert {key: value for key, value in final.items() if key != "engine_self_status"} == index


@pytest.mark.parametrize("node", [SETUP, SUMMARY])
def test_new_claim_requires_begin_even_when_count_is_correct(workspace, node):
    cache, _, _ = workspace
    before = snapshot(cache)
    result = update.append_render_claim(cache, claim_payload(node))
    assert result["status"] == "error"
    assert any("ENGINE_STEP_PLAN_REQUIRED" in error for error in result["errors"])
    assert snapshot(cache) == before


@pytest.mark.parametrize("status", ["waiting_user", "abandoned", "failed"])
@pytest.mark.parametrize("node", [SETUP, SUMMARY])
def test_inactive_runs_cannot_begin(workspace, status, node):
    cache, _, _ = workspace
    index = base_index()
    index["status"] = status
    write_index(cache, index)
    before = snapshot(cache)
    assert update.begin_engine_step(cache, node)["status"] == "error"
    assert snapshot(cache) == before


def test_no_match_and_frozen_gate_cannot_begin(workspace):
    cache, _, _ = workspace
    for index in (
        {**base_index(), "human_doubt_gate": {"state": "WAITING_USER", "execution_frozen": True}},
        {**base_index(), "loading_mode": None, "execution_mode": "direct_reply", "route": "no_match"},
    ):
        write_index(cache, index)
        before = snapshot(cache)
        for node in (SETUP, SUMMARY):
            assert update.begin_engine_step(cache, node)["status"] == "error"
        assert snapshot(cache) == before


def test_setup_never_replays_business_and_summary_waits_for_completion(workspace):
    cache, _, _ = workspace
    for status in ("RUNNING", "PASS"):
        index = base_index()
        index.update(nodes_in_path=["Start"], nodes_status={"Start": {"status": status}})
        write_index(cache, index)
        (cache / "fixture.Start.json").write_bytes(b'{"output":"unchanged business"}')
        before = snapshot(cache)
        assert update.begin_engine_step(cache, SETUP)["status"] == "error"
        assert snapshot(cache) == before
        result = update.begin_engine_step(cache, SUMMARY)
        assert result["status"] == ("error" if status == "RUNNING" else "ok"), result
        assert (cache / "fixture.Start.json").read_bytes() == b'{"output":"unchanged business"}'


def selection_index(prepared=False):
    index = base_index()
    index.update(
        current_node="Start", nodes_in_path=["Start", "Next"],
        route_selection_resume={
            "status": "COMMITTED", "entry_node": "Start",
            "provenance_owner": "human_intent_gate",
        },
        resume_ticket={
            "ticket_id": "choice-1", "status": "READY", "route_selection": True,
            "entry_node": "Start", "trace_id": index["trace_id"],
            "provenance_owner": "human_intent_gate",
        },
    )
    if prepared:
        index.update(
            execution_strategy="outer_jit_subflow_v1",
            outer_workflow_catalog={
                "nodes": [{"occurrence_id": "Start"}, {"occurrence_id": "Next"}],
                "provenance_owner": "generate_dispatch_plan",
            },
            selected_outer_occurrences=["Start"], current_outer_occurrence="Start",
            dispatch_plan={"Start": {"execute_mode": "inline", "expected_agent_id": "inline_planned"}},
        )
    return index


def persist_selection_governance(cache, program_dir, *, governed=False):
    trace_id = read_index(cache)["trace_id"]
    evidence = verify_governance_directory(program_dir, trace_id=trace_id)
    if governed:
        digest = evidence["computed_hash"]
        (program_dir / "AIAP.md").write_text(f'governance_hash: "{digest}"\n', encoding="utf-8")
        for name in ("agent_card.json", "quality_baseline.json"):
            (program_dir / name).write_text(json.dumps({"governance_hash": digest}), encoding="utf-8")
        evidence = verify_governance_directory(program_dir, trace_id=trace_id)
    assert evidence["status"] == ("PASS" if governed else "NOT_APPLICABLE")
    assert update.persist_governance_verification(cache, evidence)["status"] == "ok"


def lite_selection_index():
    index = selection_index()
    index["loading_mode"] = "lite"
    for key in ("execution_mode", "engine_file", "nodes_in_path"):
        index.pop(key, None)
    fields = resume.build_resume_plan(
        "Start", "inline", "inline_planned", engine_version="6.21.3", total=2,
    )
    index["resume_ticket"]["resume_plan_fields"] = copy.deepcopy(fields)
    index["route_selection_resume"]["resume_plan_fields"] = copy.deepcopy(fields)
    return index


def test_lite_selection_reaches_business_resume_without_outer_jit(workspace):
    cache, contract, _ = workspace
    index = lite_selection_index()
    write_index(cache, index)
    assert update.begin_engine_step(cache, SETUP)["status"] == "ok"
    before = snapshot(cache)
    assert update.append_render_claim(cache, claim_payload(SETUP))["status"] == "error"
    assert snapshot(cache) == before
    evidence = verify_governance_directory(contract.parent, trace_id=index["trace_id"])
    assert update.persist_governance_verification(cache, evidence)["status"] == "ok"
    index = read_index(cache)
    assert resume._route_selection_bootstrap_error(
        index, "Start", index["resume_ticket"], require_setup_claim=False
    ) is None
    plan = index["resume_ticket"]["resume_plan_fields"]
    before = snapshot(cache)
    rejected = update.persist_resume_attempt_plan(cache, plan)
    assert rejected["status"] == "error" and "SETUP_CLAIM_REQUIRED" in rejected["errors"][0]
    assert snapshot(cache) == before
    claimed = update.append_render_claim(cache, claim_payload(SETUP))
    assert claimed["status"] == "ok", claimed
    assert update.persist_resume_attempt_plan(cache, plan)["status"] == "ok"
    final = read_index(cache)
    assert final["route_selection_resume"]["status"] == "BOOTSTRAPPED"
    assert final["resume_ticket"]["status"] == "CONSUMED"
    assert final["active_resume_attempt"]["plan"] == plan
    assert final["nodes_status"] == {}
    assert "execution_strategy" not in final["route_selection_resume"]
    for key in ("execution_strategy", "outer_workflow_catalog", "dispatch_plan", "nodes_in_path"):
        assert key not in final


@pytest.mark.parametrize("broken", ["governance", "trace", "fields", "agent"])
def test_lite_bootstrap_retains_admission_and_bound_inline_authority(workspace, broken):
    _, contract, _ = workspace
    index = lite_selection_index()
    evidence = verify_governance_directory(contract.parent, trace_id=index["trace_id"])
    index["pipeline_metadata"] = {"governance_hash_verification": evidence}
    if broken == "governance":
        index.pop("pipeline_metadata")
    elif broken == "trace":
        evidence["trace_id"] = "another-cache"
    elif broken == "fields":
        index["resume_ticket"]["resume_plan_fields"]["total"] = 3
    else:
        for owner in ("resume_ticket", "route_selection_resume"):
            index[owner]["resume_plan_fields"]["execute_mode"] = "agent"
    assert resume._route_selection_bootstrap_error(
        index, "Start", index["resume_ticket"], require_setup_claim=False
    ) is not None


def test_selection_setup_claim_precedes_bootstrapped_and_business_resume(workspace):
    cache, contract, _ = workspace
    write_index(cache, selection_index())
    begin = update.begin_engine_step(cache, SETUP)
    assert begin["status"] == "ok", begin
    before = snapshot(cache)
    rejected = update.append_render_claim(cache, claim_payload(SETUP))
    assert rejected["status"] == "error" and "BOOTSTRAP_REQUIRED" in rejected["errors"][0]
    assert snapshot(cache) == before
    index = selection_index(prepared=True)
    index["engine_self_status"] = read_index(cache)["engine_self_status"]
    write_index(cache, index)
    persist_selection_governance(cache, contract.parent)
    index = read_index(cache)
    assert resume._route_selection_bootstrap_error(
        index, "Start", index["resume_ticket"], require_setup_claim=False
    ) is None
    plan = resume.build_index_plan(index, "Start", "inline", "inline_planned")
    before = snapshot(cache)
    rejected = update.persist_resume_attempt_plan(cache, plan)
    assert rejected["status"] == "error" and "SETUP_CLAIM_REQUIRED" in rejected["errors"][0]
    assert snapshot(cache) == before
    claim = update.append_render_claim(cache, claim_payload(SETUP))
    assert claim["status"] == "ok", claim
    index = read_index(cache)
    assert index["route_selection_resume"]["status"] == "COMMITTED"
    assert index["resume_ticket"]["status"] == "READY"
    assert update.persist_resume_attempt_plan(cache, plan)["status"] == "ok"
    index = read_index(cache)
    assert index["route_selection_resume"]["status"] == "BOOTSTRAPPED"
    assert index["resume_ticket"]["status"] == "CONSUMED"
    assert index["resume_plan_events"][0]["engine_claims_before_resume"] == [SETUP]
    assert index["engine_self_status"][SETUP]["plan_persistence"] == begin["plan_persistence"]

    # A later business answer reuses setup and the completed Start occurrence.
    index["nodes_status"]["Start"]["status"] = "PASS"
    index["current_node"] = "Next"
    index["dispatch_plan"]["Next"] = {"execute_mode": "inline", "expected_agent_id": "inline_planned"}
    index["resume_ticket"] = {
        "ticket_id": "business-2", "status": "READY", "entry_node": "Next",
        "trace_id": index["trace_id"], "provenance_owner": "human_intent_gate",
    }
    original_start = copy.deepcopy(index["nodes_status"]["Start"])
    write_index(cache, index)
    next_plan = resume.build_index_plan(index, "Next", "inline", "inline_planned")
    assert update.persist_resume_attempt_plan(cache, next_plan)["status"] == "ok"
    final = read_index(cache)
    assert final["nodes_status"]["Start"] == original_start
    assert final["resume_plan_events"][-1]["completed_nodes_before_resume"] == ["Start"]
    assert len(final["render_claim_events"]["engine_self"]) == 1
    assert final["engine_self_status"][SETUP] == index["engine_self_status"][SETUP]


@pytest.mark.parametrize("mode", ["normal", "node"])
@pytest.mark.parametrize("governed", [False, True])
@pytest.mark.parametrize("missing_execution_mode", [False, True])
def test_outer_selection_governance_allows_claim_then_business_plan(
    workspace, mode, governed, missing_execution_mode,
):
    cache, contract, _ = workspace
    index = selection_index(prepared=True)
    index.update(loading_mode=mode, execution_mode=mode, engine_file=f"{mode}_engine.aisop.json")
    if missing_execution_mode:
        index.pop("execution_mode")
    write_index(cache, index)
    begin = update.begin_engine_step(cache, SETUP)
    assert begin["status"] == "ok", begin
    persist_selection_governance(cache, contract.parent, governed=governed)
    index = read_index(cache)
    before = copy.deepcopy(index)
    assert resume._route_selection_bootstrap_error(
        index, "Start", index["resume_ticket"], require_setup_claim=False,
    ) is None
    assert index == before
    claimed = update.append_render_claim(cache, claim_payload(SETUP))
    assert claimed["status"] == "ok", claimed
    index = read_index(cache)
    assert index["route_selection_resume"]["status"] == "COMMITTED"
    assert index["resume_ticket"]["status"] == "READY"
    plan = resume.build_index_plan(index, "Start", "inline", "inline_planned")
    resumed = update.persist_resume_attempt_plan(cache, plan)
    assert resumed["status"] == "ok", resumed
    final = read_index(cache)
    assert final["route_selection_resume"]["status"] == "BOOTSTRAPPED"
    assert final["resume_ticket"]["status"] == "CONSUMED"
    assert ("execution_mode" not in final) is missing_execution_mode
    assert final["engine_self_status"][SETUP]["plan_persistence"] == begin["plan_persistence"]
    before_retry = snapshot(cache)
    repeated = update.begin_engine_step(cache, SETUP)
    assert repeated["status"] == "ok" and repeated["idempotent"] is True, repeated
    assert snapshot(cache) == before_retry


@pytest.mark.parametrize("mode", ["normal", "node"])
@pytest.mark.parametrize("stage", ["setup_claim", "business_plan"])
@pytest.mark.parametrize("broken,error", [
    ("missing", "GOVERNANCE_HASH_VERIFICATION_REQUIRED"),
    ("trace_id", "GOVERNANCE_HASH_VERIFICATION_INVALID"),
    ("provenance_owner", "GOVERNANCE_HASH_VERIFICATION_INVALID"),
    ("algorithm", "GOVERNANCE_HASH_VERIFICATION_INVALID"),
    ("hash_algorithm_version", "GOVERNANCE_HASH_VERIFICATION_INVALID"),
    ("FAIL", "GOVERNANCE_HASH_DRIFT"),
    ("ERROR", "GOVERNANCE_HASH_DRIFT"),
    ("reason", "GOVERNANCE_HASH_VERIFICATION_INVALID"),
    ("drift", "GOVERNANCE_HASH_DRIFT"),
    ("checks", "GOVERNANCE_HASH_DRIFT"),
])
def test_outer_selection_prepared_gates_reject_untrusted_governance(
    workspace, mode, stage, broken, error,
):
    cache, contract, _ = workspace
    index = selection_index(prepared=True)
    index.update(loading_mode=mode, execution_mode=mode, engine_file=f"{mode}_engine.aisop.json")
    write_index(cache, index)
    persist_selection_governance(cache, contract.parent, governed=broken in {"drift", "checks"})
    if stage == "business_plan":
        assert update.begin_engine_step(cache, SETUP)["status"] == "ok"
        assert update.append_render_claim(cache, claim_payload(SETUP))["status"] == "ok"
    index = read_index(cache)
    evidence = index["pipeline_metadata"]["governance_hash_verification"]
    if broken == "missing":
        index.pop("pipeline_metadata")
    elif broken in {"FAIL", "ERROR"}:
        evidence["status"] = broken
    else:
        evidence[broken] = {"drift": True, "checks": []}.get(broken, "untrusted")
    write_index(cache, index)
    begin = update.begin_engine_step(cache, SETUP)
    assert begin["status"] == "ok", begin
    assert begin["idempotent"] is (stage == "business_plan")
    index = read_index(cache)
    before = snapshot(cache)
    unchanged = copy.deepcopy(index)
    for require_setup_claim in (False, True):
        failure = resume._route_selection_bootstrap_error(
            index, "Start", index["resume_ticket"], require_setup_claim=require_setup_claim,
        )
        assert failure and error in failure
        assert index == unchanged
    if stage == "setup_claim":
        rejected = update.append_render_claim(cache, claim_payload(SETUP))
    else:
        plan = resume.build_index_plan(index, "Start", "inline", "inline_planned")
        rejected = update.persist_resume_attempt_plan(cache, plan)
    assert rejected["status"] == "error", rejected
    assert any(error in item for item in rejected["errors"]), rejected
    assert snapshot(cache) == before
    assert index["route_selection_resume"]["status"] == "COMMITTED"
    assert index["resume_ticket"]["status"] == "READY"
    assert "resume_plan_events" not in index and "active_resume_attempt" not in index


@pytest.mark.parametrize("field", [
    "execution_strategy", "outer_workflow_catalog", "selected_outer_occurrences",
    "current_outer_occurrence", "dispatch_plan", "nodes_in_path",
])
def test_setup_claim_requires_each_underlying_bootstrap_evidence(workspace, field):
    cache, contract, _ = workspace
    index = selection_index(prepared=True)
    write_index(cache, index)
    assert update.begin_engine_step(cache, SETUP)["status"] == "ok"
    persist_selection_governance(cache, contract.parent)
    index = read_index(cache)
    index.pop(field)
    write_index(cache, index)
    before = snapshot(cache)
    result = update.append_render_claim(cache, claim_payload(SETUP))
    assert result["status"] == "error"
    assert any("BOOTSTRAP_REQUIRED" in error for error in result["errors"])
    assert snapshot(cache) == before


@pytest.mark.parametrize("field,value", [
    ("trace_id", "other-cache"), ("provenance_owner", "executor"),
    ("status", "CANCELLED"), ("entry_node", "Other"), ("route_selection", False),
])
def test_setup_begin_rejects_foreign_or_untrusted_selection(workspace, field, value):
    cache, _, _ = workspace
    index = selection_index()
    index["resume_ticket"][field] = value
    write_index(cache, index)
    before = snapshot(cache)
    assert update.begin_engine_step(cache, SETUP)["status"] == "error"
    assert snapshot(cache) == before


@pytest.mark.parametrize("mutation", [
    "missing", "mirror-only", "owner", "contract", "timestamp", "duplicate",
    "phase", "scope", "unverified", "not-rendered", "language", "sequence",
])
def test_resume_requires_trusted_append_only_setup_claim(workspace, mutation):
    cache, contract, _ = workspace
    write_index(cache, selection_index(prepared=True))
    assert update.begin_engine_step(cache, SETUP)["status"] == "ok"
    persist_selection_governance(cache, contract.parent)
    result = update.append_render_claim(cache, claim_payload(SETUP))
    assert result["status"] == "ok", result
    index = read_index(cache)
    events = index["render_claim_events"]["engine_self"]
    if mutation in {"missing", "mirror-only"}:
        index.pop("render_claim_events")
        if mutation == "missing":
            index["engine_self_status"][SETUP].pop("node_info_hard_format_claim")
    elif mutation == "duplicate":
        events.append(copy.deepcopy(events[0]))
    else:
        field, value = {
            "owner": ("provenance_owner", "executor"),
            "contract": ("render_contract_sha256", "b" * 64),
            "timestamp": ("claimed_at", START),
            "phase": ("phase", "before_work"),
            "scope": ("claim_scope", "independently_verified"),
            "unverified": ("contract_verified", False),
            "not-rendered": ("executor_claimed_rendered", False),
            "language": ("user_language_verified", False),
            "sequence": ("sequence", True),
        }[mutation]
        events[0][field] = value
    before = copy.deepcopy(index)
    error = resume._route_selection_bootstrap_error(index, "Start", index["resume_ticket"])
    assert error and "SETUP_CLAIM_REQUIRED" in error
    assert index == before


@pytest.mark.parametrize("rollback", [timedelta(microseconds=1), timedelta(seconds=2)])
def test_setup_claim_remains_fail_closed_when_clock_rolls_back(workspace, monkeypatch, rollback):
    cache, contract, _ = workspace
    write_index(cache, selection_index(prepared=True))
    result = update.begin_engine_step(cache, SETUP)
    assert result["status"] == "ok", result
    persist_selection_governance(cache, contract.parent)
    begin = datetime.fromisoformat(result["plan_persistence"]["persisted_at"])

    class RolledBackClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return begin - rollback

    monkeypatch.setattr(resume, "datetime", RolledBackClock)
    before = snapshot(cache)
    result = update.append_render_claim(cache, claim_payload(SETUP))
    assert result["status"] == "error", result
    assert any("invalid before_work timestamp" in error for error in result["errors"]), result
    assert snapshot(cache) == before


@pytest.mark.parametrize("version,lines,valid", [
    ("6.21.2", "N/A", True), ("6.21.2", 9, False),
    ("6.21.3", 9, True), ("6.21.3", "N/A", False),
    ("6.22.0", 9, True),
])
def test_summary_l0_plan_count_version_boundary_matches_dispatch_audit(workspace, version, lines, valid):
    cache, _, _ = workspace
    index = base_index("lite", version)
    index["expected_engine_self_claims"] = [SUMMARY]
    payload = claim_payload(SUMMARY, lines)
    errors = update._claim_contract_errors(payload, index)
    index["engine_self_status"] = {SUMMARY: {"node_info_hard_format_claim": payload["claim"]}}
    write_index(cache, index)
    counts, _ = audit.verify_render_claim_consistency(str(cache), "unused")
    assert (not errors) is valid
    assert counts["plan_line_count_violations"] == (0 if valid else 1)


def test_old_setup_claim_and_route_resume_need_no_begin(workspace):
    cache, _, _ = workspace
    index = selection_index(prepared=True)
    index["engine_version"] = "6.21.2"
    write_index(cache, index)
    assert update.append_render_claim(cache, claim_payload(SETUP))["status"] == "ok"
    assert resume._route_selection_bootstrap_error(index, "Start", index["resume_ticket"]) is None
    before = snapshot(cache)
    assert update.begin_engine_step(cache, SUMMARY)["status"] == "error"
    assert snapshot(cache) == before


def test_begin_cli_requires_node_and_is_exclusive(workspace, monkeypatch, capsys):
    cache, _, _ = workspace
    for extra in ([], ["--node", SETUP, "--prepare-node-render"], ["--node", SETUP, "--mark-completed"]):
        monkeypatch.setattr(sys, "argv", ["agent_update_index.py", "--cache_dir", str(cache), "--begin-engine-step", *extra])
        assert update.main() == 2
        assert json.loads(capsys.readouterr().out)["status"] == "error"
    monkeypatch.setattr(sys, "argv", ["agent_update_index.py", "--cache_dir", str(cache), "--begin-engine-step", f"--node={SETUP}"])
    assert update.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["plan_persistence"] == read_index(cache)["engine_self_status"][SETUP]["plan_persistence"]


def test_generic_updates_cannot_forge_begin(workspace):
    cache, _, digest = workspace
    before = snapshot(cache)
    result = update.update_index(cache, {"engine_self_status": {SETUP: {"plan_persistence": {
        "phase": "before_work", "persisted_at": datetime.now(timezone.utc).isoformat(),
        "provenance_owner": "agent_update_index", "render_contract_sha256": digest,
    }}}})
    assert result["status"] == "error"
    assert snapshot(cache) == before
