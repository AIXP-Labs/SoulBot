"""Regression coverage for cache/359-361 Web findings."""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
TOOLS = ENGINE / "python_tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import agent_update_index as updater  # noqa: E402
import public_delivery_observer as observer  # noqa: E402


SUMMARY = "本节点严格执行声明步骤，并保留全部机器证据。"


def _business_block(*, node: str = "Start", report: str = SUMMARY) -> str:
    return (
        f"·····\n\n━━━━━━━━━━ [1/1] {node} ━━━━━━━━━━\n\n"
        f"**Node State:** [1/1] {node} PASS\n\n"
        "**For Audit:** tc=2 | internal_steps=0\n\n"
        "**Node Message:**\n\nN/A\n\n"
        f"**Report:**\n\n{report}\n\n"
        "**Explain:**\n\n本节点已经完成。\n\n"
        "**Axiom Governance:**\n"
        "- Next: end\n"
        "- Assert: evidence bound\n"
        "- Output: exact candidate\n"
        "- Governance: human sovereignty\n"
        "- Align Axiom 0: Human Sovereignty and Wellbeing\n\n"
        f"━━━━━━━━━━ end [1/1] {node} ━━━━━━━━━━\n\n·····\n"
    )


def _ready_cache(tmp_path: Path) -> None:
    raw = json.dumps(
        {"status": "PASS", "completed": True, "user_summary": SUMMARY},
        ensure_ascii=False,
    ).encode()
    (tmp_path / "fixture.Start.json").write_bytes(raw)
    index = {
        "engine_version": "6.21.13",
        "aiap_name": "fixture",
        "package_name": "fixture",
        "user_language": "zh",
        "nodes_in_path": ["Start"],
        "nodes_status": {
            "Start": {
                "status": "PASS",
                "node_render_readiness": {
                    "status": "READY",
                    "provenance_owner": "agent_update_index",
                    "node_cache_sha256": hashlib.sha256(raw).hexdigest(),
                },
            }
        },
    }
    (tmp_path / "_index.json").write_text(
        json.dumps(index, ensure_ascii=False), encoding="utf-8"
    )


def test_business_preflight_accepts_exact_ready_candidate(tmp_path: Path) -> None:
    _ready_cache(tmp_path)
    result = observer.validate_business_block_text(
        _business_block(), "Start", cache_dir=tmp_path
    )
    assert result["status"] == "PASS", result
    assert result["report_fidelity"]["code"] == "REPORT_SUMMARY_VERBATIM_INCLUDED"
    assert result["mutates_public_text"] is False


def test_business_preflight_uses_stable_path_not_partial_jit_selection(tmp_path: Path) -> None:
    _ready_cache(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["engine_version"] = "6.21.14"
    index["execution_strategy"] = "outer_jit_subflow_v1"
    index["nodes_in_path"] = ["Start", "NLU", "Report"]
    index["selected_outer_occurrences"] = ["Start"]
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    candidate = _business_block().replace("[1/1]", "[1/3]")

    result = observer.validate_business_block_text(candidate, "Start", cache_dir=tmp_path)

    assert result["status"] == "PASS", result


def test_business_preflight_rejects_cache361_missing_open_guard(tmp_path: Path) -> None:
    _ready_cache(tmp_path)
    candidate = _business_block().removeprefix("·····\n\n")
    result = observer.validate_business_block_text(candidate, "Start", cache_dir=tmp_path)
    assert result["status"] == "FAIL"
    assert "BLOCK_OPEN_GUARD_MISSING" in result["errors"]
    assert "BUSINESS_BLOCK_FILE_MUST_CONTAIN_EXACT_GUARDED_BLOCK" in result["errors"]


def test_business_preflight_rejects_extra_preface_or_wrong_node(tmp_path: Path) -> None:
    _ready_cache(tmp_path)
    prefaced = observer.validate_business_block_text(
        "Now I will explain.\n" + _business_block(), "Start", cache_dir=tmp_path
    )
    wrong = observer.validate_business_block_text(
        _business_block(node="NLU"), "Start", cache_dir=tmp_path
    )
    assert "BUSINESS_BLOCK_FILE_MUST_CONTAIN_EXACT_GUARDED_BLOCK" in prefaced["errors"]
    assert "BUSINESS_BLOCK_NODE_MISMATCH:NLU" in wrong["errors"]


def test_business_preflight_rejects_missing_section_and_report_rewrite(tmp_path: Path) -> None:
    _ready_cache(tmp_path)
    missing = observer.validate_business_block_text(
        _business_block().replace("**Node Message:**", "**Message:**", 1),
        "Start",
        cache_dir=tmp_path,
    )
    rewritten = observer.validate_business_block_text(
        _business_block(report="本节点完成。"), "Start", cache_dir=tmp_path
    )
    assert "BUSINESS_BLOCK_SECTION_MISSING:Node Message" in missing["errors"]
    assert "REPORT_SUMMARY_RECONSTRUCTION_REQUIRED" in rewritten["errors"]


def test_human_wait_is_clipped_merged_and_removed_from_active_time() -> None:
    index = {
        "user_gates_presented": {
            "Start": {
                "node": "Start",
                "provenance_owner": "human_intent_gate",
                "presented_at": "2026-09-03T12:00:08+00:00",
                "delivered_at": "2026-09-03T12:00:10+00:00",
                "answered_at": "2026-09-03T12:00:18+00:00",
                "prior_presentations": [
                    {
                        "presented_at": "2026-09-03T11:59:55+00:00",
                        "delivered_at": "2026-09-03T11:59:57+00:00",
                        "answered_at": "2026-09-03T12:00:04+00:00",
                    },
                    {
                        "presented_at": "2026-09-03T12:00:16+00:00",
                        "delivered_at": "2026-09-03T12:00:17+00:00",
                        "answered_at": "2026-09-03T12:00:25+00:00",
                    },
                ],
            }
        }
    }
    started = datetime(2026, 9, 3, 12, 0, 0, tzinfo=timezone.utc)
    ended = datetime(2026, 9, 3, 12, 0, 20, tzinfo=timezone.utc)
    result = updater._pause_aware_elapsed(index, "Start", started, ended)
    # [0,4] plus [10,18] plus [17,20] = 14 seconds of observed human wait.
    assert result == {
        "elapsed_ms": 20_000,
        "human_wait_ms": 14_000,
        "human_wait_status": "EVALUATED",
        "active_elapsed_ms": 6_000,
        "timeout_elapsed_basis": "active_elapsed_ms_excluding_observed_human_wait",
    }


def test_untrusted_or_malformed_gate_never_reduces_active_time() -> None:
    started = datetime(2026, 9, 3, 12, 0, 0, tzinfo=timezone.utc)
    ended = datetime(2026, 9, 3, 12, 0, 5, tzinfo=timezone.utc)
    for gate in (
        {"provenance_owner": "model", "presented_at": started.isoformat(), "answered_at": ended.isoformat()},
        {"provenance_owner": "human_intent_gate", "presented_at": "bad", "answered_at": ended.isoformat()},
        {"provenance_owner": "human_intent_gate", "presented_at": started.isoformat(), "answered_at": ended.isoformat()},
    ):
        result = updater._pause_aware_elapsed(
            {"user_gates_presented": {"Start": gate}}, "Start", started, ended
        )
        assert result["human_wait_ms"] == 0
        assert result["human_wait_status"] == "NOT_EVALUATED"
        assert result["active_elapsed_ms"] == 5_000
        assert result["timeout_elapsed_basis"] == "wall_elapsed_no_verified_human_wait"


def test_engine_contracts_require_preflight_and_exact_receipt_fast_path() -> None:
    for filename in ("normal_engine.aisop.json", "node_engine.aisop.json"):
        module = json.loads((ENGINE / filename).read_text(encoding="utf-8"))
        program = module[1]["content"]["functions"]["programExec"]
        text = json.dumps(program, ensure_ascii=False)
        assert "--validate-business-block-file" in program["step4"]
        assert "receipt.public_block byte-for-byte as the next public text block" in text
        assert "never reconstruct, summarize, merge, or omit its tc/sha anchor" in text


def test_router_contract_preflights_all_three_engine_blocks() -> None:
    main = (ENGINE / "main.aisop.json").read_text(encoding="utf-8")
    for node in ("Router.match", "Router.cache-setup", "Router.execution-summary"):
        assert f"preflight {node}" in main


def test_summary_uses_actual_internal_steps_not_legacy_nested_metric() -> None:
    render = json.loads((ENGINE / "render_contract.json").read_text(encoding="utf-8"))
    line = render["engine_self"]["blocks"]["Router.execution-summary"][
        "for_audit_node_normal"
    ]
    assert "internal_steps={internal_inline_steps}" in line
    assert "nested={nested_descendant_count}" not in line


def test_waiting_user_menu_only_forbids_message_preface_but_preserves_thought() -> None:
    runtime = (ENGINE / "runtime_contract.json").read_text(encoding="utf-8")
    assert "next and only message-channel body" in runtime
    assert "ACP thought remains raw and unmodified" in runtime
