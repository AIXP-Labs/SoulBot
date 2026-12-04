"""Document 392: durable answer evidence, exact Reports, and narrow resume entry."""
from __future__ import annotations

import copy
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.test_aisop.test_execute_engine_human_output_v5 import block
from tests.test_aisop.test_execute_engine_report_fidelity import _block, _ready_cache

import agent_update_index as update
import human_intent_gate as gate
import public_delivery_observer as observer
from cache_tool_lib import clean_staging
from json_schema_validator import validate_data

VERSION = "6.21.6"


def final_fixture(tmp_path):
    index = {"engine_version": VERSION, "user_language": "zh", "status": "in_progress",
             "cache_schema_version": "1.0", "trace_id": "durable-final", "user_message": "hello",
             "started_at": "2026-09-03T00:00:00+00:00"}
    (tmp_path / "_index.json").write_text(json.dumps(index), encoding="utf-8")
    candidate = tmp_path / "_tmp_final.txt"
    candidate.write_bytes(block().encode())
    return candidate


def test_final_evidence_survives_cleanup_without_generating_or_repairing(tmp_path):
    candidate = final_fixture(tmp_path)
    original = candidate.read_bytes()
    result = update.prepare_final_user_answer(tmp_path, candidate)
    assert result["status"] == "ok", result
    assert result["candidate_text"].encode() == original
    index = json.loads((tmp_path / "_index.json").read_bytes())
    assert validate_data(index, "_index") == []
    assert index["final_user_answer_validation"]["candidate_path"] == "_final_user_answer.txt"
    retained = tmp_path / "_final_user_answer.txt"
    assert retained.read_bytes() == original
    assert clean_staging(tmp_path)["removed_files"] == 1
    assert not candidate.exists() and retained.read_bytes() == original
    assert update._final_user_answer_validation_errors(tmp_path, index) == []
    assert observer._observe_final_user_answer_delivery(index, original.decode())["status"] == "PASS"
    changed = original.decode().replace("结果第一行", "被改写的第一行")
    assert observer._observe_final_user_answer_delivery(index, changed)["code"] == "FINAL_USER_ANSWER_DIGEST_MISMATCH"
    assert retained.read_bytes() == original


def test_dry_run_and_schema_failure_leave_no_retained_answer(tmp_path, monkeypatch):
    candidate = final_fixture(tmp_path)
    before = (tmp_path / "_index.json").read_bytes()
    assert update.prepare_final_user_answer(tmp_path, candidate, dry_run=True)["status"] == "ok"
    assert not (tmp_path / "_final_user_answer.txt").exists()
    assert (tmp_path / "_index.json").read_bytes() == before
    monkeypatch.setattr(update, "_blocked_by_validation", lambda *args: True)
    update.prepare_final_user_answer(tmp_path, candidate)
    assert not (tmp_path / "_final_user_answer.txt").exists()
    assert (tmp_path / "_index.json").read_bytes() == before


def test_final_write_once_concurrent_idempotence_and_conflict(tmp_path):
    candidate = final_fixture(tmp_path)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: update.prepare_final_user_answer(tmp_path, candidate), range(2)))
    assert all(r["status"] == "ok" for r in results), results
    retained = (tmp_path / "_final_user_answer.txt").read_bytes()
    before = (tmp_path / "_index.json").read_bytes()
    candidate.write_bytes(block("不同结果。").encode())
    result = update.prepare_final_user_answer(tmp_path, candidate)
    assert result["errors"] == ["FINAL_USER_ANSWER_VALIDATION_WRITE_ONCE"]
    assert (tmp_path / "_index.json").read_bytes() == before
    assert (tmp_path / "_final_user_answer.txt").read_bytes() == retained


@pytest.mark.parametrize("fault", ["changed", "missing", "link"])
def test_retained_evidence_fault_is_not_silently_repaired(tmp_path, monkeypatch, fault):
    candidate = final_fixture(tmp_path)
    assert update.prepare_final_user_answer(tmp_path, candidate)["status"] == "ok"
    retained = tmp_path / "_final_user_answer.txt"
    if fault == "changed":
        retained.write_bytes(b"tampered")
    elif fault == "missing":
        retained.unlink()
    else:
        original = update._is_link_like
        monkeypatch.setattr(update, "_is_link_like", lambda p: p == retained or original(p))
    index = json.loads((tmp_path / "_index.json").read_bytes())
    assert update._final_user_answer_validation_errors(tmp_path, index)
    assert update.prepare_final_user_answer(tmp_path, candidate)["status"] == "error"


def test_candidate_path_and_hsaw_guards_precede_retention(tmp_path, monkeypatch):
    candidate = final_fixture(tmp_path)
    original = update._is_link_like
    monkeypatch.setattr(update, "_is_link_like", lambda p: p == candidate or original(p))
    assert update.prepare_final_user_answer(tmp_path, candidate)["status"] == "error"
    monkeypatch.setattr(update, "_is_link_like", original)
    path = tmp_path / "_index.json"
    index = json.loads(path.read_bytes())
    index["human_doubt_gate"] = {"state": "WAITING_USER", "execution_frozen": True}
    path.write_text(json.dumps(index), encoding="utf-8")
    assert update.prepare_final_user_answer(tmp_path, candidate)["status"] == "error"
    assert not (tmp_path / "_final_user_answer.txt").exists()


@pytest.mark.parametrize("gap", ["", " ", "  ", "\t"])
def test_same_line_guard_collision_is_detected_without_changing_bytes(gap):
    text = "·····" + gap + block()
    before = text.encode()
    errors = observer._robot_boundary_violations(text, user_language="zh", human_output_version="human_output_v5", engine_version=VERSION)
    assert "ADJACENT_GUARDS_SAME_LINE" in errors
    assert "HUMAN_OUTPUT_OPENING_GUARD_NOT_STANDALONE" in errors
    assert text.encode() == before
    assert observer._robot_boundary_violations(text, user_language="zh", human_output_version="human_output_v5", engine_version="6.21.5") == []


@pytest.mark.parametrize("text", ["·····\n\n·····", "文中省略··········不作为控制边界。", "```text\n··········\n```"])
def test_cross_line_guards_and_prose_examples_are_not_collisions(text):
    assert observer._guard_line_violations(text) == []


def test_message_edges_are_not_joined_for_guard_diagnostics():
    messages = ["·····", block()]
    assert all(not observer._robot_boundary_violations(m, user_language="zh", human_output_version="human_output_v5", engine_version=VERSION) for m in messages)


@pytest.mark.parametrize("summary,language", [
    ("SaveHistory 未写入。artifact_mutation=null; output={}，保留 SHA-256。", "zh"),
    ("入力を検証しました。結果は三件です。", "ja"),
    ("The node has validated every input. The result is ready.", "zh"),
])
def test_exact_report_is_evidence_even_with_unknown_or_different_language(tmp_path, summary, language):
    index, path = _ready_cache(tmp_path, summary, language)
    index["engine_version"] = VERSION
    before = path.read_bytes()
    result = observer._report_fidelity(tmp_path, index, "Review", _block(summary))
    assert result["status"] == "PASS" and result["comparison_performed"] is True
    assert path.read_bytes() == before
    absent = observer._report_fidelity(tmp_path, index, "Review", _block("其他内容。"))
    assert absent["status"] != "PASS"


@pytest.mark.parametrize("frozen,pending", [(True, True), (True, False), (False, True)])
def test_waiting_projection_never_uses_entry_hint_or_ready_ticket_as_authorization(frozen, pending):
    index = {"engine_version": VERSION, "entry_mode": "resume", "trace_id": "t", "current_node": "Start",
             "resume_ticket": {"status": "READY", "entry_node": "Start", "trace_id": "t"},
             "human_doubt_gate": {"state": "WAITING_USER" if frozen else "RESOLVED", "execution_frozen": frozen}}
    if pending:
        index["pending_human_choice"] = {"status": "WAITING_USER", "public_prompt": block()}
    before = copy.deepcopy(index)
    result = gate.build_resume_projection(index)
    assert result["entry_disposition"] == "WAITING_USER_MENU_ONLY"
    if pending:
        assert result["pending_public_prompt"] == block()
    assert index == before


def test_resolved_projection_requires_authority_validation_not_automatic_approval():
    index = {"engine_version": VERSION, "human_doubt_gate": {"state": "RESOLVED"}}
    assert gate.build_resume_projection(index)["entry_disposition"] == "VALIDATE_RESUME_AUTHORITY"
    assert gate.build_resume_projection(index)["resume_ticket"] is None


def test_retained_answer_conflict_cannot_be_overwritten_before_index_commit(tmp_path):
    candidate = final_fixture(tmp_path)
    retained = tmp_path / "_final_user_answer.txt"
    retained.write_bytes(b"existing evidence")
    before = (tmp_path / "_index.json").read_bytes()
    result = update.prepare_final_user_answer(tmp_path, candidate)
    assert result["status"] == "error"
    assert retained.read_bytes() == b"existing evidence"
    assert (tmp_path / "_index.json").read_bytes() == before
    assert not list(tmp_path.glob("_tmp_final_bind_*"))


def test_bound_hash_remains_raw_bytes_not_semantic_json(tmp_path):
    candidate = final_fixture(tmp_path)
    raw = candidate.read_bytes()
    result = update.prepare_final_user_answer(tmp_path, candidate)
    assert result["validation"]["sha256"] == hashlib.sha256(raw).hexdigest()


def test_waiting_menu_observer_rejects_extra_entry_only_in_new_version():
    index = {"engine_version": VERSION, "status": "waiting_user", "pipeline_state": "WAITING_USER",
             "pending_human_choice": {"status": "WAITING_USER", "public_prompt": block(),
                 "question_id": "gate-1", "pause_scope": "router_selection", "execution_frozen": True,
                 "provenance_owner": "human_intent_gate", "delivery_status": "OBSERVED"},
             "human_doubt_gate": {"question_id": "gate-1", "state": "WAITING_USER",
                 "execution_frozen": True, "provenance_owner": "human_intent_gate"}}
    text = "·····\n\n⚙ RESUME ENTRY\nBound evidence.\n\n·····\n\n" + block()
    assert observer._observe_router_selection_pause(index, block())["status"] == "PASS"
    result = observer._observe_router_selection_pause(index, text)
    assert result["code"] == "WAITING_USER_REPRESENTATION_ENTRY_FORBIDDEN"
    index["engine_version"] = "6.21.5"
    assert observer._observe_router_selection_pause(index, text)["status"] == "PASS"


def test_entry_and_finalization_contracts_keep_the_narrow_evidence_path():
    from pathlib import Path
    root = Path(update.__file__).resolve().parent.parent
    main = json.loads((root / "main.aisop.json").read_bytes())[1]["content"]
    runtime = json.loads((root / "runtime_contract.json").read_bytes())
    render = json.loads((root / "render_contract.json").read_bytes())
    assert "WAITING_USER_MENU_ONLY" in main["functions"]["entry"]["step1"]
    assert "WAITING_USER_MENU_ONLY" in main["functions"]["resumeExec"]["step1"]
    assert "_final_user_answer.txt" in main["functions"]["engineExec"]["step8"]
    assert "candidate_text" in runtime["final_user_answer"]["physical_boundary"]
    assert "not authorization" in runtime["orchestrator"]["human_answer_resume"]["entry_precheck"]
    assert "genuine material doubt still freezes" in runtime["orchestrator"]["human_sovereignty_doubt_gate"]["side_effect_scope"]
    assert "LF2" in render["public_emission_protocol"]["adjacent_block_boundary"]
