"""Fail-closed sovereignty-gate resolution for Execute Engine node names."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
TOOL_DIR = (
    ROOT
    / "examples"
    / "simple"
    / "Soul_Agent"
    / "soulrun_aiap"
    / "python_tools"
)


def load_tool(module_name: str, filename: str = "user_gate_audit.py"):
    if str(TOOL_DIR) not in sys.path:
        sys.path.insert(0, str(TOOL_DIR))
    spec = importlib.util.spec_from_file_location(module_name, TOOL_DIR / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_aisop(path: Path, functions: dict) -> None:
    payload = [
        {"role": "system", "content": {"protocol": "AIAP V1.0.0"}},
        {"role": "user", "content": {"functions": functions}},
    ]
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def write_cache(cache_dir: Path, aiap: str, node: str, status: str = "PASS") -> None:
    (cache_dir / f"{aiap}.{node}.json").write_text(
        json.dumps({"status": status}),
        encoding="utf-8",
    )
    (cache_dir / "_index.json").write_text(
        json.dumps({"user_gates_presented": {}}),
        encoding="utf-8",
    )


def machine_gate_record(node: str, answer: str = "采用方案二") -> dict:
    import hashlib

    return {
        "node": node,
        "question_id": "choice-test",
        "presented_at": "2026-08-10T00:00:00+00:00",
        "origin_channel": "web",
        "gate_kind": "hsaw_pause_with_choice",
        "evidence": "human_intent_gate.pause_with_choice atomic pause write",
        "user_answer": answer,
        "answered_at": "2026-08-10T00:01:00+00:00",
        "answer_sha256": hashlib.sha256(answer.encode("utf-8")).hexdigest(),
        "answer_origin_channel": "web",
        "resolution_kind": "target_user_gate_answer",
        "provenance_owner": "human_intent_gate",
    }


def test_unrecognised_authorization_prose_becomes_doubt_not_silence(tmp_path):
    """cache/171: the guard was declared in the target program's own words.

    soulbot_yijing_divination CastHexagram.step2 says "如仍需重新起卦，请确认继续。
    用户确认后继续" — an authorization requirement before an irreversible coin toss.
    None of the six engine gate markers matches it, so the audit concluded "no gate"
    and the toss ran unauthorized; the HSAW gate only caught it afterwards. An
    unrecognised marker means unknown, not absent, so this now ends as
    SOVEREIGNTY_DOUBT and --enforce freezes it exactly like a bypass.
    """
    audit = load_tool("user_gate_doubt")
    entry = tmp_path / "main.aisop.json"

    write_aisop(entry, {"Cast": {"step2": (
        "REPEAT DIVINATION GUARD: 读取最近记录。如仍需重新起卦，请确认继续。用户确认后继续。"
    )}})
    write_cache(tmp_path, "prog", "Cast")
    doubt = audit.audit(str(tmp_path), "prog", "Cast", str(entry))
    assert doubt["status"] == "SOVEREIGNTY_DOUBT"
    assert doubt["authorization_language"] == ["请确认", "用户确认后"]
    assert "no gate marker recognises" in doubt["reason"]

    # A node that never mentions the human stays silent — no run-freezing false positive.
    write_aisop(entry, {"Cast": {"step2": "Compute the hexagram and write the record."}})
    write_cache(tmp_path, "prog", "Cast")
    quiet = audit.audit(str(tmp_path), "prog", "Cast", str(entry))
    assert quiet["status"] != "SOVEREIGNTY_DOUBT"
    assert "does not require a user gate" in quiet["reason"]

    # A recognised marker keeps its own verdict; the two findings stay distinct.
    write_aisop(entry, {"Cast": {"step2": "USER_CONFIRMATION_MANDATORY before casting."}})
    write_cache(tmp_path, "prog", "Cast")
    assert audit.audit(str(tmp_path), "prog", "Cast", str(entry))["status"] == (
        "SOVEREIGNTY_BYPASS"
    )

    # dispatch_audit imports _scan_text_for_gate_markers; its behaviour must not move.
    assert audit._scan_text_for_gate_markers({"step2": "请确认继续"}) == []


def test_pass_audit_persists_machine_evidence_bound_to_node_cache(tmp_path):
    tool = load_tool("user_gate_persisted_pass")
    entry = tmp_path / "main.aisop.json"
    write_aisop(entry, {"Start": {"step1": "run", "user_gate": False}})
    write_cache(tmp_path, "demo", "Start")
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_status"] = {"Start": {"status": "PASS"}}
    index_path.write_text(json.dumps(index), encoding="utf-8")

    verdict = tool.audit(str(tmp_path), "demo", "Start", str(entry))
    persisted = tool.persist_audit_result(
        str(tmp_path), "demo", "Start", verdict, enforce_requested=True
    )

    assert verdict["status"] == "PASS"
    assert persisted["status"] == "ok"
    record = json.loads(index_path.read_text(encoding="utf-8"))["nodes_status"][
        "Start"
    ]["user_gate_audit"]
    assert record["status"] == "PASS"
    assert record["provenance_owner"] == "user_gate_audit"
    assert record["enforce_requested"] is True
    assert record["node_cache_sha256"] == hashlib.sha256(
        (tmp_path / "demo.Start.json").read_bytes()
    ).hexdigest()


def test_option_aliases_default_reaches_disk_not_only_the_validator(tmp_path):
    """cache/177: model-authored options omitted 'aliases' and it was never written.

    _validate_choice_payload reads option.get("aliases", []), so absent and empty
    were indistinguishable and the check passed - but _index.schema.json marks the
    key required, so the index violated its own schema and the delivery observer
    discarded a valid 57,692-character observation over it.
    """
    gate = load_tool("intent_gate_aliases", "human_intent_gate.py")
    validate_soft = load_tool("cache_lib_aliases", "cache_tool_lib.py").validate_soft

    cache = tmp_path / "171"
    cache.mkdir()
    (cache / "_index.json").write_text(
        json.dumps(
            {
                "cache_schema_version": "1.0",
                "engine_version": "6.19.35",
                "started_at": "2026-08-17T00:00:00+00:00",
                "status": "in_progress",
                "origin_channel": "web",
                "session_id": "s1",
                "trace_id": "t1",
                "user_message": "x",
                "user_language": "zh",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    guard = "·····"
    question = "🤖 需要您裁决：\n1. 继续\n2. 取消\n也可以用你自己的具体要求回复。"
    result = gate.pause_with_choice(
        cache,
        {
            "question": question,
            "public_prompt": f"{guard}\n\n{question}\n\n{guard}\n",
            "allow_free_text": True,
            "numeric_reply_enabled": True,
            "options": [
                {"index": 1, "kind": "execute", "label": "继续", "intent": "go"},
                {"index": 2, "kind": "cancel", "label": "取消", "intent": "cancel"},
            ],
        },
    )
    assert result["status"] == "ok", result

    index = json.loads((cache / "_index.json").read_text(encoding="utf-8"))
    options = index["pending_human_choice"]["options"]
    assert [option["aliases"] for option in options] == [[], []]
    assert not [
        error for error in validate_soft(index, "_index") if "options" in error
    ], validate_soft(index, "_index")


def test_machine_gate_record_requires_nonempty_same_channel_evidence(tmp_path):
    tool = load_tool("execute_engine_user_gate_complete_record_fields")
    entry = tmp_path / "main.aisop.json"
    write_aisop(entry, {"GateNode": {"user_gate": True}})

    for field, invalid in (
        ("question_id", ""),
        ("presented_at", " "),
        ("origin_channel", ""),
        ("answered_at", ""),
        ("resolution_kind", ""),
        ("answer_origin_channel", "telegram"),
    ):
        cache_dir = tmp_path / field
        cache_dir.mkdir()
        write_cache(cache_dir, "pkg", "GateNode", "PASS")
        index = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))
        record = machine_gate_record("GateNode")
        record[field] = invalid
        index["user_gates_presented"]["GateNode"] = record
        (cache_dir / "_index.json").write_text(json.dumps(index), encoding="utf-8")

        result = tool.audit(str(cache_dir), "pkg", "GateNode", str(entry))

        assert result["status"] == "SOVEREIGNTY_BYPASS"
        assert field in result["gate_record_errors"]


def test_namespaced_no_gate_resolves_to_exact_sibling_module(tmp_path):
    tool = load_tool("execute_engine_user_gate_namespaced_false")
    entry = tmp_path / "main.aisop.json"
    module = tmp_path / "analysis.aisop.json"
    write_aisop(entry, {"Start": {"step1": "route"}})
    write_aisop(module, {"Start": {"step1": "run", "user_gate": False}})

    result = tool.audit(str(tmp_path), "demo", "analysis.Start", str(entry))

    assert result["status"] == "PASS"
    assert result["user_gate"] is False
    assert Path(result["resolved_module_path"]) == module


def test_namespaced_gate_cannot_be_silently_skipped(tmp_path):
    tool = load_tool("execute_engine_user_gate_namespaced_true")
    entry = tmp_path / "main.aisop.json"
    module = tmp_path / "analysis.aisop.json"
    write_aisop(entry, {"Start": {"step1": "route"}})
    write_aisop(module, {"Approval": {"step1": "ask", "user_gate": True}})
    write_cache(tmp_path, "demo", "analysis.Approval")

    result = tool.audit(str(tmp_path), "demo", "analysis.Approval", str(entry))

    assert result["status"] == "SOVEREIGNTY_BYPASS"
    assert result["user_gate"] is True
    assert Path(result["resolved_module_path"]) == module


def test_unresolved_namespaced_node_fails_closed(tmp_path):
    tool = load_tool("execute_engine_user_gate_unresolved")
    entry = tmp_path / "main.aisop.json"
    write_aisop(entry, {"Start": {"step1": "route", "user_gate": False}})

    result = tool.audit(str(tmp_path), "demo", "missing.Start", str(entry))

    assert result["status"] == "ERROR"
    assert result["user_gate"] is None
    assert "failed closed" in result["reason"]


def test_namespace_does_not_fall_back_to_same_bare_name_in_other_module(tmp_path):
    tool = load_tool("execute_engine_user_gate_wrong_module")
    entry = tmp_path / "main.aisop.json"
    write_aisop(entry, {"Approval": {"step1": "ask", "user_gate": True}})
    write_aisop(
        tmp_path / "review.aisop.json",
        {"Approval": {"step1": "ask", "user_gate": True}},
    )

    result = tool.audit(str(tmp_path), "demo", "analysis.Approval", str(entry))

    assert result["status"] == "ERROR"
    assert "namespace 'analysis' resolved to 0" in result["reason"]


def test_terminal_gate_requires_complete_machine_owned_answer_record(tmp_path):
    tool = load_tool("execute_engine_user_gate_machine_record")
    entry = tmp_path / "main.aisop.json"
    write_aisop(entry, {"Approval": {"step1": "ask", "user_gate": True}})
    write_cache(tmp_path, "demo", "Approval")
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["user_gates_presented"] = {"Approval": machine_gate_record("Approval")}
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = tool.audit(str(tmp_path), "demo", "Approval", str(entry))

    assert result["status"] == "PASS"
    assert result["gate_record_errors"] == []


def test_terminal_gate_rejects_presence_only_and_preauthorization(tmp_path):
    tool = load_tool("execute_engine_user_gate_preauthorization")
    entry = tmp_path / "main.aisop.json"
    write_aisop(entry, {"EvolveStep": {"step1": "ask", "user_gate": True}})
    write_cache(tmp_path, "demo", "EvolveStep")
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["user_gates_presented"] = {"EvolveStep": {"presented_at": "now"}}
    index_path.write_text(json.dumps(index), encoding="utf-8")

    incomplete = tool.audit(str(tmp_path), "demo", "EvolveStep", str(entry))
    cache_path = tmp_path / "demo.EvolveStep.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8"))
    cache["gate"] = "satisfied_by_preauthorization"
    cache_path.write_text(json.dumps(cache), encoding="utf-8")
    index["user_gates_presented"] = {
        "EvolveStep": machine_gate_record("EvolveStep")
    }
    index_path.write_text(json.dumps(index), encoding="utf-8")
    preauthorized = tool.audit(str(tmp_path), "demo", "EvolveStep", str(entry))

    assert incomplete["status"] == "SOVEREIGNTY_BYPASS"
    assert "provenance_owner" in incomplete["gate_record_errors"]
    assert preauthorized["status"] == "SOVEREIGNTY_BYPASS"
    assert preauthorized["auto_approve_fingerprint"] is True


def test_generic_index_writer_cannot_fabricate_gate_presentation(tmp_path):
    update_tool = load_tool(
        "execute_engine_gate_reserved_writer",
        "agent_update_index.py",
    )
    index_path = tmp_path / "_index.json"
    index_path.write_text(
        json.dumps(
            {
                "engine_version": "6.18.1",
                "user_message": "test",
                "status": "in_progress",
                "started_at": "2026-08-10T00:00:00+00:00",
                "cache_schema_version": "1.0",
                "trace_id": "trace-test",
            }
        ),
        encoding="utf-8",
    )

    result = update_tool.update_index(
        tmp_path,
        {"user_gates_presented": {"EvolveStep": machine_gate_record("EvolveStep")}},
    )

    assert result["status"] == "error"
    assert "reserved namespace 'user_gates_presented'" in " ".join(result["errors"])
