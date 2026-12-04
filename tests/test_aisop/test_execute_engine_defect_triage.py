from __future__ import annotations

import copy
import ast
import gzip
import hashlib
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
TOOLS = ENGINE / "python_tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import agent_update_index as update  # noqa: E402
import cache_tool_lib as cache_tools  # noqa: E402
import engine_contracts as contracts  # noqa: E402
import human_intent_gate as gate  # noqa: E402


def write_index(tmp_path: Path) -> Path:
    cache = tmp_path / "1"
    cache.mkdir()
    value = {
        "engine_version": "6.19.0",
        "user_message": "执行测试",
        "status": "in_progress",
        "pipeline_state": "RUNNING",
        "execution_complete": False,
        "started_at": "2026-08-12T00:00:00Z",
        "cache_schema_version": "1.0",
        "trace_id": "trace-defect",
        "origin_channel": "web",
        "session_id": "session-defect",
        "current_node": "EvolveStep",
        "nodes_in_path": ["EvolveStep"],
        "dispatch_plan": {
            "EvolveStep": {
                "execute_mode": "inline",
                "expected_agent_id": "inline_planned",
            }
        },
        "nodes_status": {},
    }
    (cache / "_index.json").write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return cache


def guarded_prompt(body: str) -> str:
    return f"·····\n\n{body}\n\n·····\n"


def candidate(severity: str = "medium") -> dict:
    values = {
        "scope": "target_aiap",
        "severity": severity,
        "classification_uncertain": False,
        "escalated_from": None,
        "impact_classes": ["behavior"] if severity != "low" else ["documentation"],
        "disposition": "CONTINUE_REPORT",
        "title": "确定性测试缺陷",
        "description": "固定夹具暴露了一处可复现的不一致。",
        "evidence_refs": ["fixture://defect/1"],
        "discovered_at_occurrence": "EvolveStep",
        "affected_files": ["fixture.aisop.json"],
        "reversible": True,
        "touches_sovereignty_toolset": False,
        "affects_sovereignty_markers": False,
        "proposed_fix": "等待人类授权后修复固定夹具。",
        "classification_rationale": "行为受影响但继续执行仍安全。",
    }
    if severity == "critical":
        values.update(
            scope="sovereignty_toolset",
            impact_classes=["sovereignty", "authorization"],
            disposition="WAITING_USER",
            reversible=False,
            touches_sovereignty_toolset=True,
            affects_sovereignty_markers=True,
            classification_rationale="缺陷可能绕过人类授权，必须立即冻结。",
        )
    return values


def critical_menu() -> dict:
    defect = candidate("critical")
    question = (
        "🤖 ## HSAW 严重缺陷门 - WAITING_USER\n\n"
        "当前停在 EvolveStep，目标文件尚未修改。\n\n"
        f"缺陷：{defect['title']}。证据 fixture://defect/1。\n\n"
        "继续前必须由人类决定修复、延期或取消；恢复保持同一 occurrence。"
    )
    public_body = (
        f"{question}\n\n"
        "1. 立即授权修复\n"
        "2. 延期修复并保持冻结\n"
        "3. 取消本轮并保留证据\n\n"
        "强烈建议立即修复，binding=false。\n"
        "你也可以直接输入自己的准确要求。"
    )
    return {
        "question": question,
        "public_prompt": guarded_prompt(public_body),
        "options": [
            {
                "index": 1,
                "kind": "resume",
                "label": "立即授权修复",
                "intent": "authorize_defect_fix",
                "aliases": ["修复"],
            },
            {
                "index": 2,
                "kind": "clarify",
                "label": "延期修复并保持冻结",
                "intent": "defer_defect",
                "aliases": ["延期"],
            },
            {
                "index": 3,
                "kind": "cancel",
                "label": "取消本轮并保留证据",
                "intent": "cancel_run",
                "aliases": ["取消"],
            },
        ],
        "allow_free_text": True,
        "numeric_reply_enabled": True,
        "recommendation": {
            "index": 1,
            "rationale": "主权绕过风险不能带病继续。",
            "binding": False,
        },
        "defect": defect,
    }


def critical_hard_fail(title: str = "不可安全恢复的主权缺陷") -> dict:
    value = candidate("critical")
    value.update(
        disposition="HARD_FAIL",
        title=title,
        description="固定夹具证明当前运行不存在真实、安全、可恢复的人类选项。",
        proposed_fix="终止本轮并从完整证据启动独立修复。",
        classification_rationale="伪造选择会扩大主权风险，因此必须硬终止。",
    )
    return value


def read_index(cache: Path) -> dict:
    return json.loads((cache / "_index.json").read_text(encoding="utf-8"))


def test_medium_discovery_uses_dedicated_append_chain(tmp_path: Path) -> None:
    cache = write_index(tmp_path)

    result = update.persist_defect_event(cache, candidate())
    stored = read_index(cache)

    assert result["status"] == "ok"
    assert result["created"] is True
    assert stored["status"] == "in_progress"
    assert stored["defect_register"][0]["event_type"] == "DISCOVERED"
    assert stored["defect_register"][0]["severity"] == "medium"
    assert stored["defect_register"][0]["fix_assertion"] == "SUGGEST_FIX"
    assert stored["defect_register"][0]["authorization_ref"] is None
    assert contracts.defect_register_errors(stored) == []
    assert "sovereignty_log" not in stored
    assert cache_tools.validate_soft(stored, "_index") == []


def test_same_discovery_is_idempotent(tmp_path: Path) -> None:
    cache = write_index(tmp_path)
    first = update.persist_defect_event(cache, candidate())
    second = update.persist_defect_event(cache, candidate())

    assert first["event"]["defect_id"] == second["event"]["defect_id"]
    assert second["created"] is False
    assert len(read_index(cache)["defect_register"]) == 1


def test_low_is_restricted_to_zero_behavior_impacts() -> None:
    value = candidate("low")
    value["impact_classes"] = ["behavior"]

    errors = contracts.defect_candidate_errors(value)

    assert any("low defects are limited" in error for error in errors)


def test_sovereignty_impact_cannot_be_downgraded_to_medium() -> None:
    value = candidate()
    value["impact_classes"] = ["authorization"]

    errors = contracts.defect_candidate_errors(value)

    assert any("must be critical" in error for error in errors)


def test_new_light_alias_is_rejected() -> None:
    value = candidate("low")
    value["severity"] = "light"

    errors = contracts.defect_candidate_errors(value)

    assert any("legacy read-only" in error for error in errors)


def test_uncertain_tier_must_escalate() -> None:
    value = candidate()
    value["classification_uncertain"] = True
    value["escalated_from"] = "medium"

    errors = contracts.defect_candidate_errors(value)

    assert any("must escalate" in error for error in errors)


def test_generic_merge_cannot_write_reserved_ledgers(tmp_path: Path) -> None:
    cache = write_index(tmp_path)

    for field in ("defect_register", "sovereignty_log"):
        result = update.update_index(cache, {field: []})
        assert result["status"] == "error"
        assert any("reserved namespace" in error for error in result["errors"])


def test_non_atomic_writer_rejects_critical(tmp_path: Path) -> None:
    cache = write_index(tmp_path)

    result = update.persist_defect_event(cache, candidate("critical"))

    assert result["status"] == "error"
    assert "atomic pause" in result["errors"][0]
    assert "defect_register" not in read_index(cache)


def test_non_atomic_writer_also_rejects_critical_hard_fail(tmp_path: Path) -> None:
    cache = write_index(tmp_path)

    result = update.persist_defect_event(cache, critical_hard_fail())

    assert result["status"] == "error"
    assert "atomic pause" in result["errors"][0]
    assert "defect_register" not in read_index(cache)


def test_critical_discovery_and_hsaw_freeze_are_one_write(tmp_path: Path) -> None:
    cache = write_index(tmp_path)

    result = gate.pause_with_choice(cache, critical_menu())
    stored = read_index(cache)

    assert result["status"] == "ok"
    assert result["state"] == "WAITING_USER"
    assert result["defect_created"] is True
    assert stored["status"] == "waiting_user"
    assert stored["pipeline_state"] == "WAITING_USER"
    assert stored["human_doubt_gate"]["execution_frozen"] is True
    assert stored["human_doubt_gate"]["defect_id"] == result["defect_id"]
    assert stored["pending_human_choice"]["defect_id"] == result["defect_id"]
    assert stored["defect_register"][0]["status"] == "WAITING_HUMAN"
    assert stored["sovereignty_log"][0]["event_type"] == "BUG_DISCOVERED"
    assert contracts.defect_register_errors(stored) == []
    assert contracts.sovereignty_log_errors(stored) == []
    assert cache_tools.validate_soft(stored, "_index") == []


def test_critical_without_safe_choice_atomically_hard_fails(tmp_path: Path) -> None:
    cache = write_index(tmp_path)

    result = gate.hard_fail_defect(cache, critical_hard_fail())
    stored = read_index(cache)

    assert result["status"] == "ok"
    assert result["state"] == "FAILED"
    assert result["defect_created"] is True
    assert stored["status"] == "failed"
    assert stored["pipeline_state"] == "FAILED"
    assert stored["execution_complete"] is False
    assert stored["failure_code"] == "CRITICAL_DEFECT_HARD_FAIL"
    assert stored["resume_prohibited"] is True
    assert stored["current_node"] == "EvolveStep"
    assert stored["run_termination"]["defect_id"] == result["defect_id"]
    assert stored["run_termination"]["last_current_node"] == "EvolveStep"
    assert stored["defect_register"][0]["disposition"] == "HARD_FAIL"
    assert stored["defect_register"][0]["status"] == "DETECTED"
    assert stored["sovereignty_log"][0]["event_type"] == "BUG_DISCOVERED"
    assert "pending_human_choice" not in stored
    assert "human_doubt_gate" not in stored
    assert contracts.defect_register_errors(stored) == []
    assert contracts.sovereignty_log_errors(stored) == []
    assert cache_tools.validate_soft(stored, "_index") == []


def test_invalid_hard_fail_candidate_changes_no_cache_bytes(tmp_path: Path) -> None:
    cache = write_index(tmp_path)
    index_path = cache / "_index.json"
    before = index_path.read_bytes()

    result = gate.hard_fail_defect(cache, candidate("critical"))

    assert result["status"] == "error"
    assert any("disposition=HARD_FAIL" in item for item in result["errors"])
    assert index_path.read_bytes() == before


def test_atomic_critical_hard_fail_is_idempotent(tmp_path: Path) -> None:
    cache = write_index(tmp_path)
    value = critical_hard_fail()

    first = gate.hard_fail_defect(cache, value)
    second = gate.hard_fail_defect(cache, value)

    assert first["defect_id"] == second["defect_id"]
    assert second["idempotent"] is True
    assert len(read_index(cache)["defect_register"]) == 1


def test_terminal_run_rejects_different_critical_hard_fail(tmp_path: Path) -> None:
    cache = write_index(tmp_path)
    gate.hard_fail_defect(cache, critical_hard_fail())

    result = gate.hard_fail_defect(cache, critical_hard_fail("另一处严重缺陷"))

    assert result["status"] == "error"
    assert any("terminal Engine run" in item for item in result["errors"])
    assert len(read_index(cache)["defect_register"]) == 1


def test_hard_fail_retires_live_resume_authority(tmp_path: Path) -> None:
    cache = write_index(tmp_path)
    menu = critical_menu()
    gate.pause_with_choice(cache, menu)
    stored = read_index(cache)
    gate.observe_pending_choice_delivery(stored, menu["public_prompt"])
    (cache / "_index.json").write_text(json.dumps(stored, ensure_ascii=False), encoding="utf-8")
    gate.resume_waiting_execution(cache, "1", origin_channel="web")

    result = gate.hard_fail_defect(cache, critical_hard_fail())
    final = read_index(cache)

    assert result["status"] == "ok"
    assert final["resume_ticket"]["status"] == "RETIRED"
    assert final["resume_ticket"]["resume_plan_required"] is False
    assert final["resume_ticket"]["retired_reason"] == "run_terminal:FAILED"
    assert result["retired"][0]["ticket_id"] == final["resume_ticket"]["ticket_id"]


def test_invalid_critical_payload_creates_neither_ledger_nor_gate(tmp_path: Path) -> None:
    cache = write_index(tmp_path)
    value = critical_menu()
    value["defect"]["severity"] = "medium"

    result = gate.pause_with_choice(cache, value)
    stored = read_index(cache)

    assert result["status"] == "error"
    assert stored["status"] == "in_progress"
    assert "defect_register" not in stored
    assert "pending_human_choice" not in stored


def test_critical_menu_requires_formal_question_and_disposition(tmp_path: Path) -> None:
    cache = write_index(tmp_path)
    value = critical_menu()
    value["question"] = "请决定。"
    value["public_prompt"] = value["public_prompt"].replace(
        critical_menu()["question"], value["question"], 1
    )
    value["options"][0]["intent"] = "continue"
    value["options"][1]["intent"] = "inspect"

    result = gate.pause_with_choice(cache, value)

    assert result["status"] == "error"
    assert any("formal HSAW" in error for error in result["errors"])
    assert any("explicit defect disposition" in error for error in result["errors"])


def test_atomic_critical_pause_is_idempotent(tmp_path: Path) -> None:
    cache = write_index(tmp_path)
    value = critical_menu()

    first = gate.pause_with_choice(cache, value)
    second = gate.pause_with_choice(cache, value)

    assert first["defect_id"] == second["defect_id"]
    assert second["idempotent"] is True
    assert len(read_index(cache)["defect_register"]) == 1


def test_idempotent_prompt_cannot_substitute_another_defect(tmp_path: Path) -> None:
    cache = write_index(tmp_path)
    original = critical_menu()
    replacement = copy.deepcopy(original)
    replacement["defect"]["description"] = "另一处缺陷不能借同一提示替换原登记。"

    gate.pause_with_choice(cache, original)
    result = gate.pause_with_choice(cache, replacement)

    assert result["status"] == "error"
    assert any("different Critical defect" in item for item in result["errors"])
    assert len(read_index(cache)["defect_register"]) == 1


def test_real_human_answer_atomically_authorizes_critical_defect(tmp_path: Path) -> None:
    cache = write_index(tmp_path)
    paused = gate.pause_with_choice(cache, critical_menu())
    stored = read_index(cache)
    gate.observe_pending_choice_delivery(stored, critical_menu()["public_prompt"])
    (cache / "_index.json").write_text(json.dumps(stored, ensure_ascii=False), encoding="utf-8")

    result = gate.resume_waiting_execution(cache, "1", origin_channel="web")
    final = read_index(cache)

    assert result["status"] == "ok"
    assert result["defect_status"] == "AUTHORIZED"
    assert result["resume_mode"] is True
    assert final["defect_register"][-1]["status"] == "AUTHORIZED"
    assert final["defect_register"][-1]["authorization_ref"]["question_id"] == paused["question_id"]
    assert contracts.defect_register_errors(final) == []
    assert contracts.sovereignty_log_errors(final) == []


def test_authorization_is_derived_from_resolved_machine_choice(tmp_path: Path) -> None:
    cache = write_index(tmp_path)
    paused = gate.pause_with_choice(cache, critical_menu())
    gate._mark_prior_choice(
        cache,
        status="RESOLVED",
        resolved_by_turn_id=2,
        selected=critical_menu()["options"][0],
    )

    result = update.persist_defect_event(
        cache,
        {
            "defect_id": paused["defect_id"],
            "status": "AUTHORIZED",
            "evidence_refs": ["choice://resolved/2"],
        },
        status_change=True,
    )
    stored = read_index(cache)

    assert result["status"] == "ok"
    event = stored["defect_register"][-1]
    assert event["status"] == "AUTHORIZED"
    assert event["authorization_ref"]["question_id"] == paused["question_id"]
    assert event["authorization_ref"]["selected_intent"] == "authorize_defect_fix"
    assert contracts.defect_register_errors(stored) == []
    assert contracts.sovereignty_log_errors(stored) == []


def test_authorization_without_resolved_choice_is_rejected(tmp_path: Path) -> None:
    cache = write_index(tmp_path)
    paused = gate.pause_with_choice(cache, critical_menu())

    result = update.persist_defect_event(
        cache,
        {
            "defect_id": paused["defect_id"],
            "status": "AUTHORIZED",
            "evidence_refs": [],
        },
        status_change=True,
    )

    assert result["status"] == "error"
    assert any("resolved human choice" in error for error in result["errors"])
    assert len(read_index(cache)["defect_register"]) == 1


def test_fixed_requires_authorization_and_evidence(tmp_path: Path) -> None:
    cache = write_index(tmp_path)
    paused = gate.pause_with_choice(cache, critical_menu())
    gate._mark_prior_choice(
        cache,
        status="RESOLVED",
        resolved_by_turn_id=2,
        selected=critical_menu()["options"][0],
    )
    update.persist_defect_event(
        cache,
        {
            "defect_id": paused["defect_id"],
            "status": "AUTHORIZED",
            "evidence_refs": ["choice://resolved/2"],
        },
        status_change=True,
    )

    rejected = update.persist_defect_event(
        cache,
        {"defect_id": paused["defect_id"], "status": "FIXED", "evidence_refs": []},
        status_change=True,
    )
    accepted = update.persist_defect_event(
        cache,
        {
            "defect_id": paused["defect_id"],
            "status": "FIXED",
            "evidence_refs": ["test://regression/pass"],
        },
        status_change=True,
    )

    assert rejected["status"] == "error"
    assert accepted["status"] == "ok"
    assert read_index(cache)["defect_register"][-1]["status"] == "FIXED"


def test_tampered_chain_blocks_next_append(tmp_path: Path) -> None:
    cache = write_index(tmp_path)
    update.persist_defect_event(cache, candidate())
    stored = read_index(cache)
    stored["defect_register"][0]["title"] = "被篡改"
    (cache / "_index.json").write_text(json.dumps(stored, ensure_ascii=False), encoding="utf-8")

    result = update.persist_defect_event(cache, candidate("low"))

    assert result["status"] == "error"
    assert any("entry_hash mismatch" in error for error in result["errors"])


def test_tampered_chain_blocks_terminal_completion(tmp_path: Path) -> None:
    cache = write_index(tmp_path)
    update.persist_defect_event(cache, candidate())
    stored = read_index(cache)
    stored["defect_register"][0]["description"] = "事后篡改"

    assert contracts.terminal_completion_failure(stored) == ("DEFECT_LEDGER_INTEGRITY_FAILURE")


def test_host_and_provider_scopes_are_not_in_first_release() -> None:
    for scope in ("host_transport", "provider_adapter"):
        value = candidate()
        value["scope"] = scope
        assert "defect scope is not implemented" in contracts.defect_candidate_errors(value)


def test_node_candidate_cannot_forge_tool_owned_fields() -> None:
    value = candidate()
    value["entry_hash"] = "0" * 64

    errors = contracts.defect_candidate_errors(value)

    assert any("tool-owned defect fields" in error for error in errors)


def test_long_docstrings_are_losslessly_archived() -> None:
    archive = ENGINE / "history/python-docstrings-full-v6.19.0.json.gz"
    compressed = archive.read_bytes()
    plain = gzip.decompress(compressed)
    payload = json.loads(plain.decode("utf-8"))

    canonical = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert plain == canonical
    assert compressed[0:2] == b"\x1f\x8b"
    assert compressed[4:8] == b"\x00\x00\x00\x00"
    assert compressed[9] == 255 and payload["record_count"] == 50
    for record in payload["records"]:
        assert hashlib.sha256(record["text"].encode()).hexdigest() == record["sha256"]
    for path in (ENGINE / "python_tools").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef)):
                doc = ast.get_docstring(node, clean=False)
                assert doc is None or len(doc.encode()) <= 240


def test_v6_19_7_function_docstrings_are_losslessly_projected() -> None:
    archive = ENGINE / "history/python-docstrings-full-v6.19.7.json.gz"
    compressed = archive.read_bytes()
    plain = gzip.decompress(compressed)
    payload = json.loads(plain.decode("utf-8"))

    canonical = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert plain == canonical + b"\n"
    assert compressed[0:2] == b"\x1f\x8b"
    assert compressed[4:8] == b"\x00\x00\x00\x00"
    assert compressed[9] == 255
    assert payload["engine_version"] == "6.19.7"
    assert payload["record_count"] == len(payload["records"]) == 207
    for record in payload["records"]:
        assert hashlib.sha256(record["text"].encode()).hexdigest() == record["sha256"]

    for path in (ENGINE / "python_tools").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                # Explicit new projection helpers have short orientation docs;
                # no archived v6.19.7 function docstring is restored.
                new_docs = {
                    "_resume_plan_inputs": "Pure inputs shared by inspection and the locked append writer.",
                    "project_resume_plan": "A snapshot-derived input, never authorization or a write receipt.",
                } if path.name == "resume_plan.py" else {}
                if path.name == "human_intent_gate.py":
                    new_docs = {"project_choice": "Build an unpersisted menu; original pause writers remain authoritative."}
                assert ast.get_docstring(node, clean=False) == new_docs.get(node.name)
