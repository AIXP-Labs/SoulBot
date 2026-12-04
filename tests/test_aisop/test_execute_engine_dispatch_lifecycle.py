"""Execute Engine dispatch identity and cache lifecycle regressions."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
TOOLS = ENGINE / "python_tools"
sys.path.insert(0, str(TOOLS))

from json_schema_validator import SchemaValidator  # noqa: E402


def load_tool(module_name: str, filename: str):
    spec = importlib.util.spec_from_file_location(module_name, TOOLS / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_engine_version(root: Path, version: str = "6.14.3") -> None:
    (root / "main.aisop.json").write_text(
        json.dumps([{"content": {"version": version}}]),
        encoding="utf-8",
    )


def write_dispatch_index(cache_dir: Path) -> dict:
    nodes = ["Start", "analysis.FetchData"]
    index = {
        "engine_version": "6.14.3",
        "aiap_name": "demo",
        "package_name": "demo",
        "status": "completed",
        "nodes_in_path": nodes,
        "dispatch_plan": {
            "Start": {
                "execute_mode": "agent",
                "expected_agent_id": "auto-1234abcd",
            },
            "analysis.FetchData": {
                "execute_mode": "inline",
                "expected_agent_id": "inline_planned",
            },
        },
    }
    (cache_dir / "_index.json").write_text(json.dumps(index), encoding="utf-8")
    return index


def write_node_cache(
    cache_dir: Path,
    node: str,
    agent_id: str,
    *,
    include_identity: bool = True,
) -> None:
    payload = {
        "status": "PASS",
        "agent_id": agent_id,
        "dispatch_plan_expected": "inline" if agent_id == "inline_planned" else "agent",
    }
    if include_identity:
        payload.update(
            {"cache_kind": "node", "aiap_name": "demo", "node_name": node}
        )
    (cache_dir / f"demo.{node}.json").write_text(
        json.dumps(payload),
        encoding="utf-8",
    )


def test_dispatch_audit_preserves_namespace_and_excludes_business_json(tmp_path):
    audit = load_tool("dispatch_identity_artifacts", "dispatch_audit.py")
    write_dispatch_index(tmp_path)
    write_node_cache(tmp_path, "Start", "auto-1234abcd")
    write_node_cache(tmp_path, "analysis.FetchData", "inline_planned")
    for name in ("analysis_report.json", "macro_context.json", "market_data.json"):
        (tmp_path / name).write_text("{}", encoding="utf-8")

    counts, violations = audit.scan(str(tmp_path))

    assert violations == []
    assert counts["total_nodes"] == 2
    assert counts["audited_nodes"] == 2
    assert counts["non_node_json_artifacts"] == 3
    assert counts["non_node_json_artifact_names"] == [
        "analysis_report.json",
        "macro_context.json",
        "market_data.json",
    ]


def test_dispatch_audit_reports_underscored_business_json_but_not_transport(tmp_path):
    audit = load_tool("dispatch_identity_underscored_artifact", "dispatch_audit.py")
    write_dispatch_index(tmp_path)
    write_node_cache(tmp_path, "Start", "auto-1234abcd")
    write_node_cache(tmp_path, "analysis.FetchData", "inline_planned")
    (tmp_path / "_market_data_INTC.json").write_text("{}", encoding="utf-8")
    (tmp_path / "_signal_matrix.json").write_text("{}", encoding="utf-8")
    (tmp_path / "_tmp_index_update.json").write_text("{}", encoding="utf-8")

    counts, violations = audit.scan(str(tmp_path))

    assert violations == []
    assert counts["non_node_json_artifacts"] == 2
    assert counts["non_node_json_artifact_names"] == [
        "_market_data_INTC.json",
        "_signal_matrix.json",
    ]


def test_dispatch_audit_checks_exact_namespaced_agent_id(tmp_path):
    audit = load_tool("dispatch_identity_agent", "dispatch_audit.py")
    write_dispatch_index(tmp_path)
    write_node_cache(tmp_path, "Start", "auto-1234abcd")
    write_node_cache(tmp_path, "analysis.FetchData", "auto-deadbeef")

    counts, violations = audit.scan(str(tmp_path))

    assert counts["total_nodes"] == 2
    assert counts["integrity_violations"] == 1
    assert violations[0]["node"] == "analysis.FetchData"
    assert violations[0]["violation_type"] == "integrity_violation"


def test_v6_14_3_dispatch_audit_requires_tool_owned_identity(tmp_path):
    audit = load_tool("dispatch_identity_required", "dispatch_audit.py")
    write_dispatch_index(tmp_path)
    write_node_cache(tmp_path, "Start", "auto-1234abcd", include_identity=False)
    write_node_cache(tmp_path, "analysis.FetchData", "inline_planned")

    counts, violations = audit.scan(str(tmp_path))

    assert counts["identity_violations"] == 3
    assert {item["violation_type"] for item in violations} == {
        "node_identity_mismatch"
    }


def test_dispatch_audit_reports_missing_selected_cache(tmp_path):
    audit = load_tool("dispatch_identity_missing", "dispatch_audit.py")
    write_dispatch_index(tmp_path)
    write_node_cache(tmp_path, "Start", "auto-1234abcd")

    counts, violations = audit.scan(str(tmp_path))

    assert counts["total_nodes"] == 2
    assert counts["audited_nodes"] == 1
    assert counts["missing_node_caches"] == 1
    assert violations[0]["node"] == "analysis.FetchData"
    assert violations[0]["violation_type"] == "missing_node_cache"


def write_branch_skip_fixture(cache_dir: Path, *, selected_route: str = "divine") -> None:
    entry = cache_dir / "main.aisop.json"
    entry.write_text(
        json.dumps(
            [
                {"role": "system", "content": {"name": "fixture"}},
                {
                    "role": "user",
                    "content": {
                        "aisop": {
                            "main": (
                                "graph TD\n"
                                "Start[Start] --> NLU{Intent}\n"
                                "NLU -->|divine| Cast[Cast]\n"
                                "NLU -->|change| AnalyzeChange[Change]\n"
                                "Cast --> endNode((End))\n"
                                "AnalyzeChange --> endNode\n"
                            )
                        },
                        "functions": {
                            "Start": {"step1": "start"},
                            "NLU": {"step1": "route"},
                            "Cast": {"step1": "cast"},
                            "AnalyzeChange": {"step1": "change"},
                        },
                    },
                },
            ]
        ),
        encoding="utf-8",
    )
    nodes = ["Start", "NLU", "Cast", "AnalyzeChange"]
    index = {
        "engine_version": "6.14.13",
        "aiap_name": "demo",
        "package_name": "demo",
        "entry_path": str(entry),
        "nodes_in_path": nodes,
        "dispatch_plan": {
            node: {
                "execute_mode": "inline",
                "expected_agent_id": "inline_planned",
            }
            for node in nodes
        },
        "nodes_status": {
            "Start": {"status": "PASS"},
            "NLU": {"status": "PASS"},
            "Cast": {"status": "PASS"},
            "AnalyzeChange": "SKIPPED",
        },
        "skipped_nodes": {
            "AnalyzeChange": {
                "reason": "unselected decision branch",
                "evidence": "demo.NLU.json route",
            }
        },
    }
    (cache_dir / "_index.json").write_text(json.dumps(index), encoding="utf-8")
    write_node_cache(cache_dir, "Start", "inline_planned")
    write_node_cache(cache_dir, "NLU", "inline_planned")
    write_node_cache(cache_dir, "Cast", "inline_planned")
    nlu_path = cache_dir / "demo.NLU.json"
    nlu = json.loads(nlu_path.read_text(encoding="utf-8"))
    nlu["route"] = selected_route
    nlu_path.write_text(json.dumps(nlu), encoding="utf-8")


def test_dispatch_audit_excludes_independently_verified_skipped_branch(tmp_path):
    audit = load_tool("dispatch_valid_skipped_branch", "dispatch_audit.py")
    write_branch_skip_fixture(tmp_path)

    counts, violations = audit.scan(str(tmp_path))

    assert violations == []
    assert counts["planned_nodes"] == 4
    assert counts["skipped_nodes"] == 1
    assert counts["skipped_node_names"] == ["AnalyzeChange"]
    assert counts["expected_nodes"] == 3
    assert counts["audited_nodes"] == 3
    assert counts["missing_node_caches"] == 0


def test_dispatch_audit_rejects_forged_skipped_branch(tmp_path):
    audit = load_tool("dispatch_invalid_skipped_branch", "dispatch_audit.py")
    write_branch_skip_fixture(tmp_path, selected_route="change")

    counts, violations = audit.scan(str(tmp_path))

    assert counts["skipped_nodes"] == 0
    assert counts["expected_nodes"] == 4
    assert counts["missing_node_cache_names"] == ["AnalyzeChange"]
    assert {item["violation_type"] for item in violations} == {
        "invalid_skipped_node_evidence",
        "missing_node_cache",
    }


def test_heartbeat_finalizer_completes_and_next_run_gets_fresh_turn(tmp_path):
    prepare = load_tool("prepare_heartbeat_lifecycle", "prepare_cache.py")
    write_engine_version(tmp_path)

    first = prepare.prepare_execution_context(
        "heartbeat wakeup",
        engine_aiap_dir=tmp_path,
        session_id="heartbeat_Soul_Agent",
        origin_channel="heartbeat",
    )
    assert first is not None
    result = prepare.finalize_execution_context(first["cache_dir"])
    index = json.loads(
        (Path(first["cache_dir"]) / "_index.json").read_text(encoding="utf-8")
    )
    context = json.loads(
        (tmp_path / ".execution_cache/conversation_context.json").read_text(
            encoding="utf-8"
        )
    )

    assert result["status"] == "completed"
    assert index["status"] == "completed"
    assert index["pipeline_state"] == "COMPLETED"
    assert index["turn_type"] == "heartbeat"
    assert index["origin_channel"] == "heartbeat"
    assert context["turns"][0]["status"] == "completed"
    assert context["turns"][0]["turn_type"] == "heartbeat"

    second = prepare.prepare_execution_context(
        "heartbeat wakeup",
        engine_aiap_dir=tmp_path,
        session_id="heartbeat_Soul_Agent",
        origin_channel="heartbeat",
    )
    assert second is not None
    assert second["turn_id"] == first["turn_id"] + 1
    assert second["cache_dir"] != first["cache_dir"]


def test_prepare_context_returns_detected_user_language_to_prompt_builder(tmp_path):
    prepare = load_tool("prepare_user_language_context", "prepare_cache.py")
    write_engine_version(tmp_path)

    context = prepare.prepare_execution_context(
        "请使用中文解释思考过程",
        engine_aiap_dir=tmp_path,
        session_id="language-test-session",
        requested_model="claude-acp/claude-opus-5",
    )

    assert context is not None
    assert context["user_language"] == "zh"
    assert context["requested_model"] == "claude-acp/claude-opus-5"
    index = json.loads(
        (Path(context["cache_dir"]) / "_index.json").read_text(encoding="utf-8")
    )
    assert index["requested_model"] == "claude-acp/claude-opus-5"
    assert index["model_identity_scope"] == "soulbot_request_configuration"


def test_prepare_context_writes_same_session_projection_without_cross_session_data(
    tmp_path,
):
    prepare = load_tool("prepare_context_projection", "prepare_cache.py")
    write_engine_version(tmp_path)

    first = prepare.prepare_execution_context(
        "Alice private request",
        engine_aiap_dir=tmp_path,
        session_id="session-alice",
    )
    second = prepare.prepare_execution_context(
        "Bob private request",
        engine_aiap_dir=tmp_path,
        session_id="session-bob",
    )

    assert first is not None and second is not None
    projection_path = Path(second["conversation_context_path"])
    projection = json.loads(projection_path.read_text(encoding="utf-8"))
    index = json.loads(
        (Path(second["cache_dir"]) / "_index.json").read_text(encoding="utf-8")
    )
    assert projection_path == Path(second["cache_dir"]) / "conversation_context.json"
    assert projection["projection_scope"] == "same_session"
    assert projection["source_total_turns"] == 2
    assert [turn["user_message"] for turn in projection["turns"]] == [
        "Bob private request"
    ]
    assert "Alice private request" not in projection_path.read_text(encoding="utf-8")
    assert index["conversation_context_path"] == str(projection_path.resolve())
    assert index["conversation_context_scope"] == "same_session"


def test_context_projection_is_bounded_and_marks_response_truncation():
    prepare = load_tool("prepare_context_projection_budget", "prepare_cache.py")
    turns = [
        {
            "turn_id": number,
            "session_id": "same-session",
            "user_message": f"request-{number}",
            "ai_response": "x" * 20_000,
        }
        for number in range(1, 15)
    ]

    projection = prepare._build_session_context_projection(
        {"turns": turns},
        session_id="same-session",
        current_turn_id=14,
    )

    assert projection["source_matching_turns"] == 14
    assert projection["selected_turns"] == 12
    assert projection["turns"][0]["turn_id"] == 3
    assert projection["turns"][-1]["ai_response_truncated"] is True
    assert projection["turns"][-1]["ai_response_original_chars"] == 20_000


def test_same_session_in_progress_reuse_refreshes_projection_through_index_writer(
    tmp_path,
):
    prepare = load_tool("prepare_context_projection_reuse", "prepare_cache.py")
    write_engine_version(tmp_path)
    first = prepare.prepare_execution_context(
        "continue this run",
        engine_aiap_dir=tmp_path,
        session_id="same-session",
    )
    second = prepare.prepare_execution_context(
        "continue this run",
        engine_aiap_dir=tmp_path,
        session_id="same-session",
    )

    assert first is not None and second is not None
    assert second["cache_dir"] == first["cache_dir"]
    index = json.loads(
        (Path(second["cache_dir"]) / "_index.json").read_text(encoding="utf-8")
    )
    assert index["conversation_context_scope"] == "same_session"
    assert index["conversation_context_path"] == second["conversation_context_path"]


def test_read_user_input_keeps_hostile_text_out_of_argv_and_source(tmp_path):
    reader = load_tool("read_user_input_safety", "read_user_input.py")
    hostile = "分析 '; __import__('os').system('whoami') # 股票"
    (tmp_path / "_index.json").write_text(
        json.dumps(
            {
                "user_message": hostile,
                "initial_user_message": hostile,
                "user_language": "zh",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = reader.read_user_input(tmp_path)

    assert result["status"] == "ok"
    assert result["user_message"] == hostile
    assert result["source"] == "_index.json"
    assert result["transport"] == "structured_stdout_json"


def test_heartbeat_finalizer_is_idempotent(tmp_path):
    prepare = load_tool("prepare_heartbeat_idempotent", "prepare_cache.py")
    write_engine_version(tmp_path)
    context = prepare.prepare_execution_context(
        "heartbeat wakeup",
        engine_aiap_dir=tmp_path,
        session_id="heartbeat_Soul_Agent",
        origin_channel="heartbeat",
    )
    assert context is not None

    first = prepare.finalize_execution_context(
        context["cache_dir"],
        completed_at="2026-07-27T10:00:00+00:00",
    )
    persisted_once = (
        Path(context["cache_dir"]) / "_index.json"
    ).read_bytes()
    second = prepare.finalize_execution_context(
        context["cache_dir"],
        completed_at="2026-07-27T11:00:00+00:00",
    )
    persisted_twice = (
        Path(context["cache_dir"]) / "_index.json"
    ).read_bytes()

    assert first["status"] == "completed"
    assert second["status"] == "completed"
    assert second["index_updated"] is False
    assert persisted_twice == persisted_once


def test_context_dependent_nonterminal_input_waits_and_is_not_falsely_completed(
    tmp_path,
):
    prepare = load_tool("prepare_nonterminal_lifecycle", "prepare_cache.py")
    write_engine_version(tmp_path)
    context = prepare.prepare_execution_context(
        "continue",
        engine_aiap_dir=tmp_path,
        session_id="normal-session",
    )
    assert context is not None

    result = prepare.finalize_execution_context(context["cache_dir"])
    index = json.loads(
        (Path(context["cache_dir"]) / "_index.json").read_text(encoding="utf-8")
    )

    assert result["status"] == "deferred"
    assert result["reason"] == "nonterminal_engine_state"
    assert index["status"] == "waiting_user"
    assert index["pipeline_state"] == "WAITING_USER"
    assert index["human_doubt_gate"]["state"] == "WAITING_USER"
    assert index["human_doubt_gate"]["execution_frozen"] is True


def test_completed_delivery_entry_failure_projects_functional_fail(tmp_path):
    prepare = load_tool("prepare_entry_failure_projection", "prepare_cache.py")
    write_engine_version(tmp_path)
    context = prepare.prepare_execution_context(
        "你能做什么？",
        engine_aiap_dir=tmp_path,
        session_id="entry-failure-session",
    )
    assert context is not None
    index_path = Path(context["cache_dir"]) / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(
        status="completed",
        pipeline_state="COMPLETED",
        execution_complete=True,
        route="no_match",
        loading_mode=None,
        execution_mode="direct_reply",
        functional_execution_status="PASS",
        delivery_observation={
            "status": "FAIL",
            "invocation_entry_failures": 1,
            "invocation_first_public_bytes": [
                {
                    "status": "FAIL",
                    "code": "INVOCATION_PUBLIC_PREFIX_BEFORE_ENTRY",
                }
            ],
        },
    )
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = prepare.finalize_execution_context(context["cache_dir"])
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "completed"
    assert stored["status"] == "completed"
    assert stored["execution_complete"] is True
    assert stored["functional_execution_status"] == "FAIL"
    assert stored["failure_code"] == "INVOCATION_PUBLIC_PREFIX_BEFORE_ENTRY"
    assert stored["delivery_failure_code"] == "INVOCATION_PUBLIC_PREFIX_BEFORE_ENTRY"
    assert stored["failure_codes"] == ["INVOCATION_PUBLIC_PREFIX_BEFORE_ENTRY"]
    schema = json.loads(
        (TOOLS / "schemas/_index.schema.json").read_text(encoding="utf-8")
    )
    schema_probe = dict(stored)
    schema_probe.pop("delivery_observation")
    assert SchemaValidator(schema).validate(schema_probe) == []


def test_entry_advisory_or_degraded_does_not_override_functional_pass():
    prepare = load_tool("prepare_entry_nonfail_projection", "prepare_cache.py")
    for status in ("ADVISORY", "PARTIAL"):
        index = {
            "functional_execution_status": "PASS",
            "delivery_observation": {
                "status": "PASS" if status == "ADVISORY" else "PARTIAL",
                "invocation_entry_failures": 0,
                "invocation_first_public_bytes": [
                    {
                        "status": status,
                        "code": (
                            "INVOCATION_FRESH_BOOTSTRAP_PREFIX_ADVISORY"
                            if status == "ADVISORY"
                            else "INVOCATION_RESUME_PREFIX_DEGRADED"
                        ),
                    }
                ],
            },
        }

        codes = prepare._delivery_failure_codes(index["delivery_observation"])
        changed = prepare._apply_delivery_functional_failure(index, codes)

        assert codes == []
        assert changed is False
        assert index["functional_execution_status"] == "PASS"
        assert "delivery_failure_code" not in index


def test_invocation_items_override_a_stale_failure_counter():
    prepare = load_tool("prepare_entry_stale_count_projection", "prepare_cache.py")
    delivery = {
        "invocation_entry_failures": 1,
        "invocation_first_public_bytes": [
            {
                "status": "ADVISORY",
                "code": "INVOCATION_FRESH_BOOTSTRAP_PREFIX_ADVISORY",
            }
        ],
    }

    assert prepare._delivery_failure_codes(delivery) == []


def test_terminal_projection_preserves_all_independent_delivery_failures(tmp_path):
    prepare = load_tool("prepare_multi_delivery_failures", "prepare_cache.py")
    index = {
        "functional_execution_status": "PASS",
        "delivery_observation": {
            "invocation_entry_failures": 1,
            "substep_receipt_status": "STALE_HASH",
            "partial_engine_blocks": ["Router.execution-summary"],
            "duplicate_engine_blocks": ["Router.execution-summary"],
            "render_claim_delivery_mismatches": [{"node": "Router.execution-summary"}],
        },
    }

    codes = prepare._delivery_failure_codes(index["delivery_observation"])
    changed = prepare._apply_delivery_functional_failure(index, codes)

    assert changed is True
    assert index["failure_code"] == "INVOCATION_PUBLIC_PREFIX_BEFORE_ENTRY"
    assert index["failure_codes"] == [
        "INVOCATION_PUBLIC_PREFIX_BEFORE_ENTRY",
        "SUBSTEP_RECEIPT_STALE_HASH",
        "ENGINE_SELF_BLOCK_PARTIAL",
        "ENGINE_SELF_BLOCK_DUPLICATE",
        "RENDER_CLAIM_DELIVERY_MISMATCH",
    ]


def test_router_bypass_persisted_response_fails_lifecycle_without_text_rewrite(tmp_path):
    prepare = load_tool("prepare_router_bypass_lifecycle", "prepare_cache.py")
    write_engine_version(tmp_path)
    context = prepare.prepare_execution_context(
        "你是什么模型？",
        engine_aiap_dir=tmp_path,
        session_id="router-bypass-session",
        requested_model="claude-acp/claude-opus-5",
    )
    assert context is not None
    index_path = Path(context["cache_dir"]) / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["delivery_observation"] = {
        "status": "FAIL",
        "router_execution": {
            "status": "FAIL",
            "code": "ROUTER_BYPASS_DETECTED",
            "router_evidence_present": False,
            "cache_status": "in_progress",
            "mutates_public_text": False,
        },
    }
    index["resume_ticket"] = {
        "ticket_id": "resume_router_bypass",
        "kind": "human_answer",
        "status": "READY",
        "entry_node": "Router.match",
    }
    index["checkpoint_resume_ticket"] = {
        "ticket_id": "checkpoint_router_bypass",
        "kind": "checkpoint_recovery",
        "status": "PERSISTED",
        "entry_node": "Router.match",
    }
    index["active_resume_attempt"] = {
        "event_id": "resume_attempt_router_bypass",
        "status": "PERSISTED",
        "node": "Router.match",
    }
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = prepare.finalize_execution_context(
        context["cache_dir"],
        completed_at="2026-07-28T00:00:00+00:00",
    )
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    ledger = json.loads(
        (tmp_path / ".execution_cache/conversation_context.json").read_text(
            encoding="utf-8"
        )
    )

    assert result["status"] == "failed"
    assert result["reason"] == "ROUTER_BYPASS_DETECTED"
    assert persisted["status"] == "failed"
    assert persisted["pipeline_state"] == "ABANDONED"
    assert persisted["execution_complete"] is False
    assert persisted["failure_code"] == "ROUTER_BYPASS_DETECTED"
    assert persisted["host_lifecycle"]["completion_authority"] == (
        "host_router_liveness_guard"
    )
    assert persisted["resume_prohibited"] is True
    assert persisted["resume_ticket"]["status"] == "RETIRED"
    assert persisted["checkpoint_resume_ticket"]["status"] == "RETIRED"
    assert persisted["active_resume_attempt"]["status"] == "RETIRED"
    assert {item["ticket_id"] for item in result["retired_resume_tickets"]} == {
        "resume_router_bypass",
        "checkpoint_router_bypass",
    }
    assert ledger["turns"][0]["status"] == "failed"
    assert ledger["turns"][0]["terminal_reason"] == "ROUTER_BYPASS_DETECTED"


def test_preexisting_cancelled_run_retires_resume_authority(tmp_path):
    prepare = load_tool("prepare_cancelled_lifecycle", "prepare_cache.py")
    write_engine_version(tmp_path)
    context = prepare.prepare_execution_context(
        "run",
        engine_aiap_dir=tmp_path,
        session_id="cancelled-terminal-session",
    )
    assert context is not None
    index_path = Path(context["cache_dir"]) / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(
        status="cancelled",
        pipeline_state="CANCELLED",
        execution_complete=False,
        terminal_reason="human_cancelled_from_hsaw_choice",
        resume_ticket={
            "ticket_id": "resume_cancelled_terminal",
            "kind": "human_answer",
            "status": "READY",
            "entry_node": "Start",
        },
        active_resume_attempt={
            "event_id": "attempt_cancelled_terminal",
            "status": "PERSISTED",
            "node": "Start",
        },
    )
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = prepare.finalize_execution_context(context["cache_dir"])
    persisted = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "cancelled"
    assert persisted["resume_prohibited"] is True
    assert persisted["resume_ticket"]["status"] == "RETIRED"
    assert persisted["active_resume_attempt"]["status"] == "RETIRED"


def test_claim_complete_normal_run_is_reconciled_and_summary_preserved(tmp_path):
    prepare = load_tool("prepare_claim_complete_lifecycle", "prepare_cache.py")
    write_engine_version(tmp_path)
    context = prepare.prepare_execution_context(
        "run",
        engine_aiap_dir=tmp_path,
        session_id="normal-session",
    )
    assert context is not None
    index_path = Path(context["cache_dir"]) / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(
        {
            "route": "matched",
            "package_name": "demo_aiap",
            "loading_mode": "normal",
            "execution_mode": "normal",
            "dispatch_audit": {
                "audit_stage": "post-execution",
                "severity": "OK",
            },
        }
    )
    index["pipeline_state"] = {"status": "path_complete_pending_summary"}
    index["render_claim_accounting"] = {
        "status": "CONSISTENT",
        "summary_claim_pending": False,
        "claims_recorded_now": 4,
        "expected_total_after_summary": 4,
    }
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = prepare.finalize_execution_context(context["cache_dir"])
    persisted = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "completed"
    assert persisted["pipeline_state"] == "COMPLETED"
    assert persisted["pipeline_summary"] == {
        "status": "path_complete_pending_summary"
    }


def test_host_finalizer_refuses_completed_state_with_critical_dispatch_audit(tmp_path):
    prepare = load_tool("prepare_dispatch_critical_lifecycle", "prepare_cache.py")
    write_engine_version(tmp_path, "6.14.13")
    context = prepare.prepare_execution_context(
        "run",
        engine_aiap_dir=tmp_path,
        session_id="dispatch-critical-session",
    )
    assert context is not None
    index_path = Path(context["cache_dir"]) / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(
        {
            "status": "completed",
            "execution_complete": True,
            "completed_at": "2026-07-28T00:00:00+00:00",
            "loading_mode": "normal",
            "execution_mode": "normal",
            "package_name": "demo",
            "aiap_name": "demo",
            "intent": "analyze",
            "nodes_complete": 3,
            "functional_execution_status": "PASS",
            "result_summary": "模型原样写入的结果摘要",
            "dispatch_audit": {
                "audit_stage": "post-execution",
                "severity": "CRITICAL",
            },
        }
    )
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")

    result = prepare.finalize_execution_context(
        context["cache_dir"],
        completed_at="2026-07-28T01:00:00+00:00",
    )
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    ledger = json.loads(
        (tmp_path / ".execution_cache/conversation_context.json").read_text(
            encoding="utf-8"
        )
    )
    turn = ledger["turns"][0]

    assert result["status"] == "failed"
    assert result["reason"] == "DISPATCH_AUDIT_CRITICAL"
    assert persisted["status"] == "failed"
    assert persisted["pipeline_state"] == "FAILED"
    assert persisted["execution_complete"] is False
    assert "completed_at" not in persisted
    assert persisted["functional_execution_status"] == "PASS"
    assert persisted["host_lifecycle"]["completion_authority"] == (
        "host_dispatch_audit_guard"
    )
    assert turn["status"] == "failed"
    assert turn["matched_package"] == "demo"
    assert turn["nodes_complete"] == 3
    assert turn["result_summary"] == "模型原样写入的结果摘要"


def test_cleanup_reconciles_completed_before_abandonment(tmp_path):
    prepare = load_tool("prepare_cleanup_completed", "prepare_cache.py")
    write_engine_version(tmp_path)
    context = prepare.prepare_execution_context(
        "old run",
        engine_aiap_dir=tmp_path,
        session_id="old-session",
    )
    assert context is not None
    index_path = Path(context["cache_dir"]) / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["status"] = "completed"
    index["completed_at"] = datetime.now().astimezone().isoformat()
    index_path.write_text(json.dumps(index), encoding="utf-8")
    context_path = tmp_path / ".execution_cache/conversation_context.json"
    ledger = json.loads(context_path.read_text(encoding="utf-8"))
    ledger["turns"][0]["timestamp"] = (
        datetime.now() - timedelta(hours=7)
    ).isoformat(timespec="seconds")
    context_path.write_text(json.dumps(ledger), encoding="utf-8")

    result = prepare.cleanup_cache(engine_aiap_dir=tmp_path, cache_num=100)
    ledger = json.loads(context_path.read_text(encoding="utf-8"))

    assert result["reconciled_turns"] == 1
    assert result["abandoned_turns"] == 0
    assert ledger["turns"][0]["status"] == "completed"


def test_cleanup_mirrors_abandonment_to_index_and_context(tmp_path):
    prepare = load_tool("prepare_cleanup_abandoned", "prepare_cache.py")
    write_engine_version(tmp_path)
    context = prepare.prepare_execution_context(
        "cancelled run",
        engine_aiap_dir=tmp_path,
        session_id="cancelled-session",
    )
    assert context is not None
    context_path = tmp_path / ".execution_cache/conversation_context.json"
    ledger = json.loads(context_path.read_text(encoding="utf-8"))
    ledger["turns"][0]["timestamp"] = (
        datetime.now() - timedelta(hours=7)
    ).isoformat(timespec="seconds")
    context_path.write_text(json.dumps(ledger), encoding="utf-8")

    result = prepare.cleanup_cache(engine_aiap_dir=tmp_path, cache_num=100)
    ledger = json.loads(context_path.read_text(encoding="utf-8"))
    index = json.loads(
        (Path(context["cache_dir"]) / "_index.json").read_text(encoding="utf-8")
    )

    assert result["abandoned_turns"] == 1
    assert ledger["turns"][0]["status"] == "abandoned"
    assert index["status"] == "abandoned"
    assert index["pipeline_state"] == "ABANDONED"
    assert index["terminal_reason"] == "stale_in_progress_timeout"


def test_cleanup_accepts_timezone_aware_turn_timestamp(tmp_path):
    prepare = load_tool("prepare_cleanup_timezone", "prepare_cache.py")
    write_engine_version(tmp_path)
    context = prepare.prepare_execution_context(
        "cancelled run",
        engine_aiap_dir=tmp_path,
        session_id="timezone-session",
    )
    assert context is not None
    context_path = tmp_path / ".execution_cache/conversation_context.json"
    ledger = json.loads(context_path.read_text(encoding="utf-8"))
    ledger["turns"][0]["timestamp"] = (
        datetime.now().astimezone() - timedelta(hours=7)
    ).isoformat(timespec="seconds")
    context_path.write_text(json.dumps(ledger), encoding="utf-8")

    result = prepare.cleanup_cache(engine_aiap_dir=tmp_path, cache_num=100)

    assert result["abandoned_turns"] == 1


def test_turn_reconciliation_does_not_prefix_match_another_turn(tmp_path):
    prepare = load_tool("prepare_exact_turn_match", "prepare_cache.py")
    cache_root = tmp_path / ".execution_cache"
    cache_root.mkdir()
    (cache_root / "10").mkdir()
    (cache_root / "10/_index.json").write_text(
        json.dumps({"status": "completed"}),
        encoding="utf-8",
    )
    ledger = {"turns": [{"turn_id": 1, "status": "in_progress"}]}

    reconciled = prepare._finalize_pending_turns(cache_root, ledger)

    assert reconciled == 0
    assert ledger["turns"][0]["status"] == "in_progress"


def _resume_projection_index(node: str = "EvolveStep", with_plan: bool = False) -> dict:
    index = {
        "engine_version": "6.20.15",
        "trace_id": "resume-projection",
        "user_language": "zh",
        "nodes_in_path": ["Start", node],
        "nodes_status": {"Start": {"status": "PASS", "completed": True}},
        "dispatch_plan": {
            node: {"execute_mode": "agent", "expected_agent_id": "auto-cafe0001"}
        },
        "resume_ticket": {
            "ticket_id": "resume_pin_e7",
            "status": "READY",
            "entry_node": node,
            "trace_id": "resume-projection",
        },
    }
    if with_plan:
        index["nodes_status"][node] = {
            "next_node_plan": {"node": node, "marker": "first-turn-plan"},
            "next_node_plan_persistence": {
                "phase": "before_execution",
                "persisted_at": "2026-08-25T00:00:00+00:00",
                "provenance_owner": "agent_update_index",
                "dispatch_bound": True,
            },
        }
    return index


def test_resume_plan_projects_into_nodes_status_when_absent():
    # DEF-09ED0E26 (doc 313): the resume PLAN lived only in resume_plan_events,
    # so a node whose first turn skipped stage 3 could never persist its
    # terminal cache after resume. The event append now projects the
    # dispatch-validated PLAN into nodes_status - one fact source.
    resume = load_tool("resume_projection_e7", "resume_plan.py")
    index = _resume_projection_index()
    plan = resume.build_index_plan(index, "EvolveStep", "agent", "auto-cafe0001")

    event = resume.append_resume_plan_event(index, plan)

    entry = index["nodes_status"]["EvolveStep"]
    assert entry["next_node_plan"] == plan
    persistence = entry["next_node_plan_persistence"]
    assert persistence["phase"] == "before_execution"
    assert persistence["provenance_owner"] == "agent_update_index"
    assert persistence["dispatch_bound"] is True
    assert persistence["persisted_at"] == event["persisted_at"]
    assert index["active_resume_attempt"]["event_id"] == event["event_id"]


def test_resume_plan_never_touches_an_existing_logical_plan():
    resume = load_tool("resume_projection_e7b", "resume_plan.py")
    index = _resume_projection_index(with_plan=True)
    before = json.dumps(index["nodes_status"]["EvolveStep"], sort_keys=True)
    plan = resume.build_index_plan(index, "EvolveStep", "agent", "auto-cafe0001")

    resume.append_resume_plan_event(index, plan)

    after = json.dumps(index["nodes_status"]["EvolveStep"], sort_keys=True)
    assert before == after, "write-once: the first-turn PLAN must stay byte-identical"


def _superseded_sub_tree(tmp_path: Path, doc_kind: str) -> Path:
    # doc 321 law 1: fully producer-driven. The ORIGINAL dispatch record is
    # minted by the real generator, and the superseded archival is produced by
    # the real --resume path - the fixture hand-writes neither.
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    entry = pkg / "main.aisop.json"
    entry.write_text(json.dumps([{"role": "system", "content": {}}]), encoding="utf-8")
    context_file = tmp_path / "conversation_context.json"
    context_file.write_text("{}", encoding="utf-8")
    (tmp_path / "_index.json").write_text(
        json.dumps(
            {
                "engine_version": "6.20.18",
                "cache_schema_version": "1.0",
                "status": "in_progress",
                "trace_id": "e5-pin",
                "session_id": "e5-pin",
                "origin_channel": "web",
                "user_language": "zh",
                "user_message": "e5",
                "entry_path": str(entry),
                "workspace_dir": str(pkg),
                "conversation_context_path": str(context_file),
                "aiap_name": "demo",
                "nodes_in_path": ["ReviewPresent"],
                "current_node": "ReviewPresent",
                "nodes_status": {},
                "dispatch_plan": {
                    "ReviewPresent": {"execute_mode": "agent"}
                },
                "resume_ticket": {
                    "ticket_id": "resume_e5pin",
                    "status": "READY",
                    "kind": "human_answer",
                    "entry_node": "ReviewPresent",
                    "trace_id": "e5-pin",
                    "user_answer": "1",
                },
            }
        ),
        encoding="utf-8",
    )
    agent_ids = load_tool("agent_id_generator_e5", "agent_id_generator.py")
    first = agent_ids.generate_agent_id(
        tmp_path, "ReviewPresent", "auto", parent_trace_id="e5-pin"
    )
    assert first["status"] == "ok", first
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    original_id = index["dispatch_plan"]["ReviewPresent"]["expected_agent_id"]

    if doc_kind == "stale":
        manifest_executor = "auto-c71c6596"
        doc_executor = original_id
    else:
        minted = agent_ids.generate_agent_id(
            tmp_path, "ReviewPresent", "auto", parent_trace_id="e5-pin", resume=True
        )
        assert minted["status"] == "ok", minted
        index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
        manifest_executor = index["dispatch_plan"]["ReviewPresent"]["expected_agent_id"]
        assert manifest_executor != original_id
        records = index.get("dispatch_records", {}).get("ReviewPresent", {})
        assert records.get("resume_regenerated") is True
        assert original_id in records.get("superseded_agent_ids", [])
        doc_executor = original_id if doc_kind == "superseded" else "auto-99999999"

    sub_dir = tmp_path / "_ReviewPresent"
    sub_dir.mkdir(parents=True)
    doc = {
        "occurrence_id": "review.Start",
        "status": "PASS",
        "completed": True,
        "tool_calls": 1,
        "executor_id": doc_executor,
    }
    (sub_dir / "review.Start.json").write_text(json.dumps(doc), encoding="utf-8")
    manifest = {
        "schema_version": "subflow_manifest_v1",
        "parent_occurrence": "ReviewPresent",
        "executor_id": manifest_executor,
        "status": "PASS",
        "completed": True,
        "entries": [
            {
                "occurrence_id": "review.Start",
                "order": 0,
                "status": "PASS",
                "completed": True,
                "tool_calls": 1,
                "path": "_ReviewPresent/review.Start.json",
            }
        ],
    }
    (sub_dir / "_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (tmp_path / "demo.ReviewPresent.json").write_text(
        json.dumps(
            {
                "node_name": "ReviewPresent",
                "status": "PASS",
                "completed": True,
                "subflow_manifest_ref": {"path": "_ReviewPresent/_manifest.json"},
            }
        ),
        encoding="utf-8",
    )
    return tmp_path


def test_audit_accepts_a_resume_superseded_sub_executor(tmp_path):
    # doc 313 E5 (cache/252): the pre-resume sub documents keep the archived id;
    # the manifest seals with the regenerated one. superseded_agent_ids is the
    # machine-backed history that reconciles them - and ONLY that list.
    dispatch_audit = load_tool("dispatch_audit_e5", "dispatch_audit.py")
    _superseded_sub_tree(tmp_path, "superseded")

    counts, findings = dispatch_audit._sub_node_findings(str(tmp_path))

    assert counts["sub_executor_id_violations"] == 0
    assert not [f for f in findings if f["violation_type"] == "sub_executor_id_mismatch"]


def test_audit_still_flags_a_foreign_sub_executor(tmp_path):
    dispatch_audit = load_tool("dispatch_audit_e5b", "dispatch_audit.py")
    _superseded_sub_tree(tmp_path, "foreign")

    counts, findings = dispatch_audit._sub_node_findings(str(tmp_path))

    assert counts["sub_executor_id_violations"] == 1


def test_audit_without_regeneration_still_flags_the_old_id(tmp_path):
    dispatch_audit = load_tool("dispatch_audit_e5c", "dispatch_audit.py")
    _superseded_sub_tree(tmp_path, "stale")

    counts, findings = dispatch_audit._sub_node_findings(str(tmp_path))

    assert counts["sub_executor_id_violations"] == 1


def _complete_run_index(index: dict) -> dict:
    dispatch_accounting = {"planned": 2, "executed": 2}
    index.update(
        {
            "route": "matched",
            "aiap_name": "demo",
            "package_name": "demo_aiap",
            "entry_path": "D:/demo/main.aisop.json",
            "loading_mode": "normal",
            "execution_mode": "normal",
            "engine_file": "D:/engine/normal_engine.aisop.json",
            "nodes_in_path": ["Start", "NLU"],
            "nodes_status": {
                "Start": {"status": "PASS", "completed": True},
                "NLU": {"status": "PASS", "completed": True},
            },
            "nodes_complete": 2,
            "last_completed_node": "NLU",
            "circuit_breaker_state": "closed",
            "dispatch_accounting": dispatch_accounting,
            "execution_metrics": {
                "dispatch_accounting": dispatch_accounting,
                "functional_execution_status": "DEGRADED",
            },
            "intent": "divination",
            "functional_execution_status": "DEGRADED",
            "result_summary": "business complete; terminal render missing",
            "dispatch_audit": {"audit_stage": "post-execution", "severity": "WARN"},
            "delivery_observation": {
                "status": "FAIL",
                "router_execution": {
                    "status": "FAIL",
                    "code": "NONTERMINAL_END_TURN",
                    "router_evidence_present": True,
                    "cache_status": "in_progress",
                    "mutates_public_text": False,
                },
            },
        }
    )
    return index


def test_router_liveness_completes_a_machine_complete_run_with_the_violation(tmp_path):
    # E6 (doc 313, cache/252): every selected node terminal + finalization state
    # complete + only the terminal render missing -> the ledger says completed
    # while NONTERMINAL_END_TURN stays recorded. The violation is not erased.
    prepare = load_tool("prepare_e6_complete", "prepare_cache.py")
    write_engine_version(tmp_path)
    context = prepare.prepare_execution_context(
        "run", engine_aiap_dir=tmp_path, session_id="e6-session"
    )
    assert context is not None
    index_path = Path(context["cache_dir"]) / "_index.json"
    index = _complete_run_index(json.loads(index_path.read_text(encoding="utf-8")))
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = prepare.finalize_execution_context(
        context["cache_dir"], completed_at="2026-08-25T00:00:00+00:00"
    )
    persisted = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "completed"
    assert result["reason"] == "NONTERMINAL_END_TURN"
    assert persisted["status"] == "completed"
    assert persisted["pipeline_state"] == "COMPLETED"
    assert persisted["execution_complete"] is True
    assert persisted["failure_code"] == "NONTERMINAL_END_TURN"
    assert persisted["terminal_reason"] == "NONTERMINAL_END_TURN"
    assert persisted["functional_execution_status"] == "DEGRADED"
    lifecycle = persisted["host_lifecycle"]
    assert lifecycle["completion_authority"] == (
        "host_router_liveness_guard_completed_with_violation"
    )
    assert lifecycle["violation_recorded"] is True


def test_router_liveness_still_abandons_an_incomplete_run(tmp_path):
    prepare = load_tool("prepare_e6_incomplete", "prepare_cache.py")
    write_engine_version(tmp_path)
    context = prepare.prepare_execution_context(
        "run", engine_aiap_dir=tmp_path, session_id="e6-incomplete"
    )
    assert context is not None
    index_path = Path(context["cache_dir"]) / "_index.json"
    index = _complete_run_index(json.loads(index_path.read_text(encoding="utf-8")))
    index["nodes_status"]["NLU"] = {"status": "RUNNING", "completed": False}
    index["nodes_complete"] = 1
    index["last_completed_node"] = "Start"
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = prepare.finalize_execution_context(
        context["cache_dir"], completed_at="2026-08-25T00:00:00+00:00"
    )
    persisted = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "failed"
    assert persisted["status"] == "failed"
    assert persisted["pipeline_state"] == "ABANDONED"
    assert persisted["host_lifecycle"]["completion_authority"] == (
        "host_router_liveness_guard"
    )


def test_generic_update_refuses_to_flatten_a_tool_owned_object(tmp_path):
    # SIM-5 (doc 319, cache/257): {"nodes_status": {"X": "PASS"}} flattened an
    # eight-key tool-owned object into a string and returned ok with zero
    # warnings - and no sanctioned path could rebuild it. The parents are now
    # guarded, not just their sub-keys.
    update_tool = load_tool("update_index_sim5", "agent_update_index.py")
    (tmp_path / "_index.json").write_text(
        json.dumps(
            {
                "engine_version": "6.20.18",
                "user_message": "sim5",
                "status": "in_progress",
                "cache_schema_version": "1.0",
                "nodes_status": {
                    "SimulateStep": {"status": "PASS", "completed": True, "tool_calls": 3}
                },
            }
        ),
        encoding="utf-8",
    )

    refused = update_tool.update_index(
        tmp_path, {"nodes_status": {"SimulateStep": "PASS"}}
    )

    assert refused["status"] == "error"
    assert any("TOOL_OWNED_OBJECT_SCALAR_REPLACEMENT" in e for e in refused["errors"])
    stored = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    assert stored["nodes_status"]["SimulateStep"]["tool_calls"] == 3


def test_generic_update_still_merges_object_values_into_nodes_status(tmp_path):
    update_tool = load_tool("update_index_sim5b", "agent_update_index.py")
    (tmp_path / "_index.json").write_text(
        json.dumps(
            {
                "engine_version": "6.20.18",
                "user_message": "sim5",
                "status": "in_progress",
                "cache_schema_version": "1.0",
                "nodes_status": {"SimulateStep": {"status": "PASS"}},
            }
        ),
        encoding="utf-8",
    )

    ok = update_tool.update_index(
        tmp_path, {"nodes_status": {"SimulateStep": {"completed": True}}}
    )

    assert ok["status"] == "ok", ok["errors"]


def _runtime_frozen_index(tmp_path: Path, pipeline_state: str) -> Path:
    # cache/257 shape: a runtime-scope defect-triage freeze - the stopped
    # node's cache is legitimately PASS, so no node cache carries WAITING_USER.
    (tmp_path / "demo.SimulateStep.json").write_text(
        json.dumps(
            {
                "node_name": "SimulateStep",
                "status": "PASS",
                "completed": True,
                "tool_calls": 3,
            }
        ),
        encoding="utf-8",
    )
    index_path = tmp_path / "_index.json"
    index_path.write_text(
        json.dumps(
            {
                "engine_version": "6.20.18",
                "status": "waiting_user",
                "pipeline_state": pipeline_state,
                "started_at": "2026-08-25T22:12:55+00:00",
                "user_message": "sync-pin",
                "cache_schema_version": "1.0",
                "human_doubt_gate": {
                    "state": "WAITING_USER",
                    "execution_frozen": True,
                    "reason_code": "CRITICAL_DEFECT_DISCOVERED",
                },
            }
        ),
        encoding="utf-8",
    )
    return index_path


def test_sync_never_resumes_past_a_frozen_runtime_gate(tmp_path):
    # doc 320: the hook judged "stopped at a gate" by node caches alone, was
    # blind to runtime-scope freezes, and rewrote a live WAITING_USER to
    # RUNNING - locking every human answer out of the resume door.
    uga = load_tool("uga_sync_frozen", "user_gate_audit.py")
    index_path = _runtime_frozen_index(tmp_path, "WAITING_USER")

    result = uga.sync_pipeline_state(str(tmp_path))

    assert result["backfilled"] is False
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    assert persisted["pipeline_state"] == "WAITING_USER"


def test_sync_backfills_waiting_for_a_frozen_runtime_gate(tmp_path):
    uga = load_tool("uga_sync_backfill", "user_gate_audit.py")
    index_path = _runtime_frozen_index(tmp_path, "RUNNING")

    result = uga.sync_pipeline_state(str(tmp_path))

    assert result["backfilled"] is True
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    assert persisted["pipeline_state"] == "WAITING_USER"
    record = persisted["pipeline_state_backfill"][-1]
    assert record["direction"] == "gate_stop"
    # doc 320 law 3: an omitted --at must not reuse the turn's started_at.
    assert record["at"] != "2026-08-25T22:12:55+00:00"


def test_critical_defect_registers_while_the_gate_is_frozen(tmp_path):
    # doc 320 section 7: registration is evidence, not adjudication - the
    # ledger stays writable exactly when the stop obligation is already met.
    update_tool = load_tool("update_index_creg", "agent_update_index.py")
    (tmp_path / "_index.json").write_text(
        json.dumps(
            {
                "engine_version": "6.20.18",
                "user_message": "creg",
                "status": "waiting_user",
                "cache_schema_version": "1.0",
                "trace_id": "creg-pin",
                "human_doubt_gate": {
                    "state": "WAITING_USER",
                    "execution_frozen": True,
                },
            }
        ),
        encoding="utf-8",
    )
    payload = {
        "scope": "execute_engine",
        "severity": "critical",
        "title": "frozen-lane registration pin",
        "description": "critical evidence recorded while the gate is frozen",
        "impact_classes": ["audit_integrity"],
        "classification_uncertain": False,
        "disposition": "WAITING_USER",
        "reversible": True,
        "touches_sovereignty_toolset": False,
        "affects_sovereignty_markers": False,
        "proposed_fix": "n/a - registration pin",
        "classification_rationale": "pin",
        "evidence_refs": ["trace://creg-pin"],
        "discovered_at_occurrence": "SimulateStep",
        "affected_files": ["_index.json"],
    }

    result = update_tool.persist_defect_event(tmp_path, payload)

    stored = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    register = stored.get("defect_register") or []
    assert result["status"] == "ok", result["errors"]
    assert any(d.get("severity") == "critical" for d in register)


def test_critical_defect_still_requires_the_pause_when_unfrozen(tmp_path):
    update_tool = load_tool("update_index_creg2", "agent_update_index.py")
    (tmp_path / "_index.json").write_text(
        json.dumps(
            {
                "engine_version": "6.20.18",
                "user_message": "creg",
                "status": "in_progress",
                "cache_schema_version": "1.0",
                "trace_id": "creg-pin",
            }
        ),
        encoding="utf-8",
    )

    result = update_tool.persist_defect_event(
        tmp_path, {"severity": "critical", "title": "x", "scope": "execute_engine"}
    )

    assert result["status"] == "error"
    assert any("atomic pause" in e for e in result["errors"])
