"""Doc401: local boundary examples and authority-bound evidence consumers."""
import copy
import hashlib
import json
from pathlib import Path

import pytest

from tests.test_aisop.test_execute_engine_cache342_hardening import direct_index, boundaries
from tests.test_aisop.test_execute_engine_hsaw_doubt_gate import _waiting_menu_cache
from tests.test_aisop.test_execute_engine_human_output_v5 import block
import human_intent_gate as gate
import agent_update_index as update
import public_delivery_observer as observer
from json_schema_validator import validate_data

ENGINE = Path(__file__).resolve().parents[2] / "examples/simple/Soul_Agent/soulrun_aiap"
VERSION = "6.21.9"


def test_duplicate_generated_menu_indexes_cannot_gain_machine_authority():
    from tests.test_aisop.test_execute_engine_hsaw_doubt_gate import menu

    payload = menu()
    assert gate._validate_choice_payload(payload) == []
    payload["options"].append(copy.deepcopy(payload["options"][0]))
    before = copy.deepcopy(payload)
    assert "option indexes must be local, contiguous, and start at 1" in gate._validate_choice_payload(payload)
    assert payload == before


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize("key", ["business_next_node_plan", "business_node_info", "engine_self"])
def test_all_local_compositions_obey_global_event_rule(key):
    contract = json.loads((ENGINE / "render_contract.json").read_bytes())
    composition = contract[key]["envelope"]["adjacent_composition"]
    assert composition == "·····\n\n·····"
    assert observer._guard_line_violations(composition) == []
    assert observer._guard_line_violations(composition.replace("\n", ""))
    for position in range(len(composition)):
        assert observer._guard_line_violations(composition[:position] + composition[position:]) == []


@pytest.fixture
def mode_probe(tmp_path, monkeypatch):
    authority = {"schema_version": "1.0", "scope": "plan_persisted_to_render_ready",
                 "mode_source_node": "ParseSymbol", "mode_output_key": "analysis_type",
                 "mode_budgets_seconds": {"etf": 900, "full": 1200, "trend": 900}}
    monkeypatch.setattr(update, "resolve_node_definition", lambda *_: (tmp_path / "main.aisop.json", "DelegateAnalysis",
                        {"timing_observation_authority": authority}))

    def run(fields, tamper=None, elapsed=900_001):
        path = tmp_path / "demo.ParseSymbol.json"
        cache = {"trace_id": "fixture", "completed": True, "status": "PASS", **fields}
        digest = write(path, cache)
        index = {"engine_version": VERSION, "trace_id": "fixture", "aiap_name": "demo",
                 "nodes_in_path": ["ParseSymbol", "DelegateAnalysis"],
                 "nodes_status": {"ParseSymbol": {"node_render_readiness": {"node_cache_sha256": digest}}}}
        if tamper:
            tamper(cache, index)
            write(path, cache)
        before = path.read_bytes(), copy.deepcopy(index)
        result = update._declared_timeout_observation(tmp_path, index, "DelegateAnalysis", elapsed)
        assert (path.read_bytes(), index) == before
        return result
    return run


@pytest.mark.parametrize("mode,budget", [("etf", 900), ("full", 1200), ("trend", 900)])
@pytest.mark.parametrize("where", ["top", "map", "json", "legacy", "both"])
def test_bound_modes_cover_all_existing_locations(mode_probe, mode, budget, where):
    fields = {"output": "NLU passed analysis_type='etf' -> etf (ETF analysis)."}
    if where in ("top", "both"):
        fields["analysis_type"] = mode
    if where in ("map", "both"):
        fields["output"] = {"analysis_type": mode}
    if where == "json":
        fields["output"] = json.dumps({"analysis_type": mode})
    if where == "legacy":
        fields["output"] = f"analysis_type='{mode}'; timeframe=1M"
    result = mode_probe(fields)
    assert result["timeout_mode"] == mode
    assert result["timeout_budget_seconds"] == budget
    assert result["timeout_status"] == ("FAIL" if budget == 900 else "PASS")


@pytest.mark.parametrize("fields", [
    {}, {"analysis_type": None}, {"analysis_type": True}, {"analysis_type": "etf/full"},
    {"analysis_type": "etf", "output": {"analysis_type": "full"}},
    {"analysis_type": "etf", "output": {"analysis_type": None}},
    {"analysis_type": "full", "output": 'analysis_type=etf'},
    {"analysis_type": "etf", "output": '{"analysis_type":"full"}'},
])
def test_invalid_or_conflicting_modes_never_choose_budget(mode_probe, fields):
    assert mode_probe(fields)["timeout_status"] == "NOT_EVALUATED"


@pytest.mark.parametrize("tamper", [
    lambda c, i: c.update(analysis_type="full"),
    lambda c, i: i.update(trace_id="other"),
    lambda c, i: c.update(completed=False),
    lambda c, i: i.update(nodes_status={}),
])
def test_stale_or_wrong_run_mode_evidence_is_not_authority(mode_probe, tamper):
    assert mode_probe({"analysis_type": "etf"}, tamper)["timeout_status"] == "NOT_EVALUATED"


def receipt_fixture(tmp_path, tamper=None):
    child = dict(schema_version="sub_node_cache_v2", cache_schema_version="1.0", cache_kind="sub_node",
                 aiap_name="demo", occurrence_id="analysis.Save", parent_occurrence="Delegate", parent_chain=["Delegate"],
                 order=0, provenance_owner="agent_write_node_cache", executor_id="inline_planned", trace_id="fixture",
                 execute_mode="inline", status="PASS", completed=True, output="Saved.", user_summary="Saved.",
                 user_messages=[], artifacts=["receipt.json"], modifications=[{"path": "receipt.json", "operation": "created"}],
                 tool_calls=1, steps_done=["step1"], steps_remaining=[], anomalies=[])
    manifest = dict(schema_version="subflow_manifest_v1", parent_occurrence="Delegate", trace_id="fixture",
                    executor_id="inline_planned", entries=[], internal_step_count=1, total_tool_calls=1,
                    max_depth=1, sub_subagent_spawns=0, status="PASS", completed=True, provenance_owner="agent_write_node_cache")
    if tamper:
        tamper(child, manifest)
    child_path = "_Delegate/analysis.Save.json"
    digest = write(tmp_path / child_path, child)
    manifest["entries"] = [dict(path=child_path, sha256=digest, depth=1,
                                **{k: child[k] for k in ("occurrence_id", "order", "status", "completed", "tool_calls")})]
    ref = {"path": "_Delegate/_manifest.json", "sha256": write(tmp_path / "_Delegate/_manifest.json", manifest)}
    cache = dict(artifacts=[], modifications=[], subflow_manifest_ref=ref)
    parent_sha = write(tmp_path / "demo.Delegate.json", cache)
    summary = {"node": "Delegate", "receipt_refs": {}}
    for field in ("artifacts", "modifications"):
        summary[field] = child[field]
        summary["receipt_refs"][field] = [dict(path=child_path, sha256=digest, index=0)]
    index = dict(engine_version=VERSION, aiap_name="demo", trace_id="fixture",
                 render_claim_events={"business": [{"node": "Delegate"}]},
                 nodes_status={"Delegate": {"status": "PASS", "subflow_manifest_ref": ref,
                                           "node_render_readiness": {"node_cache_sha256": parent_sha}}},
                 execution_metrics={"per_node_summary": [summary]})
    return index, summary


def lineage(tmp_path, index):
    before = {p: p.read_bytes() for p in tmp_path.rglob("*.json")}
    truth = update._build_terminal_summary_truth(index, tmp_path)
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*.json")}
    base = direct_index(tmp_path)
    base["terminal_summary_truth"] = truth
    assert validate_data(base, "_index") == []
    return [x["status"] for x in truth["node_cache_integrity"]["artifact_lineage"]]


def test_explicit_child_references_verify_without_parent_rewrite(tmp_path):
    index, _ = receipt_fixture(tmp_path)
    assert lineage(tmp_path, index) == ["VERIFIED_REFERENCE"] * 2


@pytest.mark.parametrize("mutate", [
    lambda r: r.update(path="../outside.json"), lambda r: r.update(sha256="0" * 64),
    lambda r: r.update(index=-1), lambda r: r.update(index=True), lambda r: r.update(index=9),
    lambda r: r.update(source="invented"),
])
def test_receipt_path_hash_and_index_are_checked(tmp_path, mutate):
    index, summary = receipt_fixture(tmp_path)
    mutate(summary["receipt_refs"]["artifacts"][0])
    assert "VERIFIED_REFERENCE" not in lineage(tmp_path, index)


@pytest.mark.parametrize("tamper", [lambda c, m: c.update(trace_id="other"),
    lambda c, m: c.update(parent_occurrence="Other"), lambda c, m: m.update(trace_id="other"),
    lambda c, m: c.update(completed=False)])
def test_child_identity_never_inferred_from_prose(tmp_path, tamper):
    index, _ = receipt_fixture(tmp_path, tamper)
    assert lineage(tmp_path, index) == ["UNKNOWN_SOURCE"] * 2


def test_no_reference_means_old_same_layer_comparison(tmp_path):
    index, summary = receipt_fixture(tmp_path)
    del summary["receipt_refs"]
    assert lineage(tmp_path, index) == ["MISMATCH"] * 2


def test_untyped_child_artifacts_cannot_be_indexed_as_a_receipt(tmp_path):
    index, summary = receipt_fixture(tmp_path, lambda c, m: c.update(artifacts="r"))
    summary["artifacts"] = ["r"]
    assert "VERIFIED_REFERENCE" not in lineage(tmp_path, index)


def test_malformed_manifest_reference_is_unknown_not_exception(tmp_path):
    index, summary = receipt_fixture(tmp_path)
    cache = {"artifacts": [], "modifications": [], "subflow_manifest_ref": []}
    index["nodes_status"]["Delegate"]["subflow_manifest_ref"] = []
    assert update._receipt_lineage(tmp_path, index, "Delegate", cache, summary) == {}


@pytest.mark.parametrize("bad", [True, -1, "0", 1.5])
def test_summary_reference_schema_rejects_invalid_indexes(tmp_path, bad):
    index, summary = receipt_fixture(tmp_path)
    base = direct_index(tmp_path)
    base["execution_metrics"] = index["execution_metrics"]
    assert validate_data(base, "_index") == []
    summary["receipt_refs"]["artifacts"][0]["index"] = bad
    assert validate_data(base, "_index")


def test_receipt_drift_duplicate_and_omission_are_not_verified(tmp_path):
    index, summary = receipt_fixture(tmp_path)
    summary["receipt_refs"]["artifacts"] *= 2
    assert "VERIFIED_REFERENCE" not in lineage(tmp_path, index)
    index, summary = receipt_fixture(tmp_path)
    summary["artifacts"] = []
    assert lineage(tmp_path, index)[0] == "UNKNOWN_SOURCE"
    index, summary = receipt_fixture(tmp_path)
    child_path = tmp_path / "_Delegate/analysis.Save.json"
    child_path.write_bytes(child_path.read_bytes() + b"\n")
    assert lineage(tmp_path, index) == ["UNKNOWN_SOURCE"] * 2


def test_pause_receipt_survives_final_observation_without_granting_authority(tmp_path):
    path = _waiting_menu_cache(tmp_path, delivery="OBSERVED")
    index = json.loads(path.read_bytes())
    index["engine_version"] = VERSION
    index["host_lifecycle"] = {"event_id": "event-99"}
    index["pending_human_choice"].update(pause_scope="router_selection", provenance_owner="human_intent_gate",
        execution_frozen=True, recommendation_is_binding=False, source_turn_id=1)
    index["human_doubt_gate"].update(input_class="human_question", evaluated_at="2026-09-03T00:00:00Z")
    index["human_doubt_gate"]["question_id"] = index["pending_human_choice"]["question_id"]
    index["pending_human_choice"]["public_prompt"] = block()
    write(path, index)
    text = "Extra preface.\n" + index["pending_human_choice"]["public_prompt"]
    for _ in range(2):
        observed = observer.observe_persisted_response(tmp_path, text, message_boundaries=boundaries([text]))
    assert len(observed["pause_receipts"]) == 1
    record = observed["pause_receipts"][0]
    assert record["status"] == "FAIL"
    assert record["code"] == "WAITING_USER_REPRESENTATION_EXTRA_OUTPUT"
    landed = json.loads(path.read_bytes())
    assert "resume_ticket" not in landed
    assert landed["pipeline_state"] == "WAITING_USER"
    landed["delivery_observation"]["pause_receipts"] = [{**record, "event_id": f"prior-{n}"} for n in range(32)]
    write(path, landed)
    observed = observer.observe_persisted_response(tmp_path, text, message_boundaries=boundaries([text]))
    assert len(observed["pause_receipts"]) == 32
    assert observed["pause_receipts"][0]["event_id"] == "prior-1"
    assert observed["pause_receipts"][-1]["event_id"] == "event-99"
    final = direct_index(tmp_path)
    final.update(engine_version=VERSION, delivery_observation=observed)
    write(path, final)
    result = observer.observe_persisted_response(tmp_path, block())
    assert result["pause_receipts"] == observed["pause_receipts"]
    assert validate_data(json.loads(path.read_bytes()), "_index") == []
