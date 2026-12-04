"""Pins for the v6.19.38 evidence-hardening batch (doc 254, items 1-2 and 4-7)."""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

ENGINE_TOOLS = (
    Path(__file__).resolve().parents[2]
    / "examples/simple/Soul_Agent/soulrun_aiap/python_tools"
)
sys.path.insert(0, str(ENGINE_TOOLS))

from cache_tool_lib import caused_violations_vs_disk, validate_soft  # noqa: E402
from human_intent_gate import (  # noqa: E402
    _archive_resolved_choice,
    _validate_choice_payload,
)

from tests.test_aisop.test_execute_engine_public_chunk_observer import (  # noqa: E402
    _write_l2b_index,
    engine_plan,
    engine_info,
    guarded_node_block,
    resume_fast_entry,
)

import agent_update_index as update_tool  # noqa: E402
import public_delivery_observer as observer  # noqa: E402


def _base_index(status: str = "in_progress") -> dict:
    # Minimal top-level-valid index; every fixture builds on this so the only
    # violations in play are the ones the test itself plants.
    return {
        "engine_version": "6.19.38",
        "user_message": "m",
        "status": status,
        "started_at": "2026-08-17T00:00:00+00:00",
        "cache_schema_version": "1.0",
        "trace_id": "t" * 36,
    }


def _dirty_index() -> dict:
    # The cache/155 shape: a live waiting_user gate whose three options miss the
    # required aliases key - a violation no current writer causes.
    return {
        **_base_index("waiting_user"),
        "pending_human_choice": {
            "question_id": "q155",
            "status": "WAITING_USER",
            "question": "🤖 q",
            "public_prompt": "p",
            "allow_free_text": True,
            "numeric_reply_enabled": True,
            "recommendation_is_binding": False,
            "origin_channel": "web",
            "source_turn_id": 1,
            "execution_frozen": True,
            "presented_at": "2026-08-17T00:00:00+00:00",
            "provenance_owner": "human_intent_gate",
            "options": [
                {"index": 1, "kind": "execute", "label": "a", "intent": "i"},
                {"index": 2, "kind": "execute", "label": "b", "intent": "j"},
                {"index": 3, "kind": "cancel", "label": "c", "intent": "k"},
            ],
        },
    }


# ---------- item 2: the exemption leaves a breadcrumb ----------


def test_exemption_over_inherited_violations_leaves_a_named_record(tmp_path):
    index_path = tmp_path / "_index.json"
    dirty = _dirty_index()
    index_path.write_text(json.dumps(dirty), encoding="utf-8")
    after = copy.deepcopy(dirty)
    after["state_revision"] = 1

    caused = caused_violations_vs_disk(index_path, after, writer="test_writer")

    assert caused == []
    records = after["index_schema_exemptions"]
    assert records[0]["writer"] == "test_writer"
    assert records[0]["inherited_count"] == 3
    assert records[0]["paths"] == [
        "$.pending_human_choice.options[0]",
        "$.pending_human_choice.options[1]",
        "$.pending_human_choice.options[2]",
    ]
    # The breadcrumbed document itself must still validate as exempt-only.
    index_path.write_text(json.dumps(dirty), encoding="utf-8")
    assert caused_violations_vs_disk(index_path, after) == []


def test_exemption_record_never_appears_on_a_clean_index(tmp_path):
    index_path = tmp_path / "_index.json"
    clean = _base_index()
    assert validate_soft(clean, "_index") == [], "fixture must be genuinely clean"
    index_path.write_text(json.dumps(clean), encoding="utf-8")
    after = {**clean, "state_revision": 1}

    assert caused_violations_vs_disk(index_path, after) == []
    assert "index_schema_exemptions" not in after


def test_a_violation_the_writer_causes_still_fails_without_a_breadcrumb(tmp_path):
    index_path = tmp_path / "_index.json"
    index_path.write_text(json.dumps(_dirty_index()), encoding="utf-8")
    after = copy.deepcopy(_dirty_index())
    after["delivery_observation"] = {"observer": 17}

    caused = caused_violations_vs_disk(index_path, after)

    assert caused, "a self-caused violation must still be reported"
    assert all("delivery_observation" in error for error in caused)
    assert "index_schema_exemptions" not in after


# ---------- item 1: pre-resume blocks are examined, absence stays excusable ----------


def _resume_index(cache_dir: Path) -> None:
    _write_l2b_index(cache_dir)
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_in_path"] = ["Start", "NLU", "ParseSymbol"]
    index["nodes_status"] = {node: {"status": "PASS"} for node in index["nodes_in_path"]}
    index["execution_metrics"] = {
        "resumed_from_crash": True,
        "resume_entry_node": "ParseSymbol",
        "nodes_completed_before_crash": ["Start", "NLU"],
    }
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")


def test_pre_resume_blocks_present_in_text_are_verified_not_skipped(tmp_path):
    _resume_index(tmp_path)
    public_text = (
        resume_fast_entry()
        + engine_plan("resumeExec.attempt")
        + guarded_node_block("Start", position=1, total=3)
        + guarded_node_block("NLU", position=2, total=3)
        + engine_info("Router.execution-summary", mode="normal")
        + guarded_node_block("ParseSymbol", position=3, total=3)
    )

    result = observer.observe_persisted_response(tmp_path, public_text)

    assert result["expected_node_blocks"] == 3
    assert result["observed_nodes"] == ["Start", "NLU", "ParseSymbol"]
    assert result["pre_resume_unobserved_nodes"] == []
    assert result["historical_delivery_status"] == "PASS"
    assert result["status"] == "PASS"


def test_malformed_pre_resume_block_is_a_real_failure(tmp_path):
    _resume_index(tmp_path)
    start_block = guarded_node_block("Start", position=1, total=3)
    broken_start = start_block.replace("**For Audit**:", "**For Audlt**:", 1)
    assert broken_start != start_block
    public_text = (
        resume_fast_entry()
        + engine_plan("resumeExec.attempt")
        + broken_start
        + guarded_node_block("NLU", position=2, total=3)
        + engine_info("Router.execution-summary", mode="normal")
        + guarded_node_block("ParseSymbol", position=3, total=3)
    )

    result = observer.observe_persisted_response(tmp_path, public_text)

    assert "Start" in result["partial_nodes"]
    assert result["historical_delivery_status"] == "FAIL"
    assert result["status"] == "FAIL"


# ---------- item 4: render-contract identity and drift ----------


def _seed_claim_index(cache_dir: Path, entry_sha: str | None) -> Path:
    index_path = cache_dir / "_index.json"
    index = {
        "engine_version": "6.19.38",
        "status": "in_progress",
        "user_language": "zh",
        "nodes_in_path": ["Start"],
        "nodes_status": {"Start": {"status": "PASS"}},
        "render_claim_events": {"business": [], "engine_self": []},
    }
    if entry_sha is not None:
        index["render_contract_identity"] = {
            "sha256": entry_sha,
            "captured_at": "2026-08-17T00:00:00+00:00",
            "source": "run_entry",
        }
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    return index_path


def test_claim_digest_matching_run_entry_records_no_drift(tmp_path):
    live_sha = update_tool._verified_render_contract_sha256()
    index_path = _seed_claim_index(tmp_path, live_sha)
    index = json.loads(index_path.read_text(encoding="utf-8"))

    matches = update_tool._record_contract_drift(index, live_sha, "business", "Start")

    assert matches is True
    assert "render_contract_drift" not in index


def test_mid_run_contract_swap_is_recorded_and_stamped(tmp_path):
    entry_sha = "0" * 64
    index_path = _seed_claim_index(tmp_path, entry_sha)
    index = json.loads(index_path.read_text(encoding="utf-8"))
    live_sha = update_tool._verified_render_contract_sha256()

    matches = update_tool._record_contract_drift(index, live_sha, "business", "Start")

    assert matches is False
    drift = index["render_contract_drift"]
    assert drift[0]["from_sha256"] == entry_sha
    assert drift[0]["to_sha256"] == live_sha
    assert drift[0]["first_divergent_claim"] == {"entity_kind": "business", "node": "Start"}
    # A second divergent claim with the same digest must not duplicate the row.
    update_tool._record_contract_drift(index, live_sha, "business", "NLU")
    assert len(drift) == 1
    probe = {**_base_index(), "render_contract_drift": drift}
    assert validate_soft(probe, "_index") == []


def test_accounting_reports_every_contract_digest_seen():
    index = {
        "nodes_in_path": ["Start"],
        "nodes_status": {"Start": {"status": "PASS"}},
        "render_claim_events": {
            "business": [
                {"node": "Start", "render_contract_sha256": "a" * 64},
            ],
            "engine_self": [
                {"node": "Router.execution-summary", "render_contract_sha256": "b" * 64},
            ],
        },
    }
    accounting = update_tool._build_render_claim_accounting(index, summary_pending=False)
    assert accounting["render_contract_digests_seen"] == ["a" * 64, "b" * 64]
    assert accounting["render_contract_stable"] is False

    index["render_claim_events"]["engine_self"][0]["render_contract_sha256"] = "a" * 64
    accounting = update_tool._build_render_claim_accounting(index, summary_pending=False)
    assert accounting["render_contract_digests_seen"] == ["a" * 64]
    assert accounting["render_contract_stable"] is True


# ---------- item 5: a gate prompt may not refute its own restraint claim ----------


def _choice_payload(body: str) -> dict:
    from human_intent_gate import _PUBLIC_PREFIX, _PUBLIC_SUFFIX

    question = "🤖 " + body
    return {
        "question": question,
        "public_prompt": _PUBLIC_PREFIX + question + _PUBLIC_SUFFIX,
        "options": [
            {"index": 1, "kind": "execute", "label": "a", "intent": "i", "aliases": ["1"]},
            {"index": 2, "kind": "cancel", "label": "b", "intent": "j", "aliases": ["2"]},
        ],
    }


def test_prompt_claiming_restraint_while_quoting_package_detail_is_rejected():
    errors = _validate_choice_payload(
        _choice_payload(
            "在读取任何目标包内容之前停机。候选：AIAP 易经占卜助手 v1.21.1"
            "（8 个功能节点，风险等级低）。请您裁定。"
        )
    )
    assert any("PROMPT_RESTRAINT_CONTRADICTION" in error for error in errors)


def test_prompt_claiming_restraint_without_package_detail_is_not_rejected():
    errors = _validate_choice_payload(
        _choice_payload("在读取任何目标包内容之前停机。请您裁定使用哪一个执行体，或取消。")
    )
    assert not any("PROMPT_RESTRAINT_CONTRADICTION" in error for error in errors)


def test_a_registry_version_is_not_evidence_that_the_package_was_read():
    """doc 296: cache/218 lost its sovereignty gate to this false positive.

    Every entry in aiap_list.json publishes its version in the registry name field,
    outside any package directory, so a prompt may quote one while truthfully saying it
    froze before reading package content. The validator read the pair as a contradiction,
    rejected the gate three times, and the contract allows one correction - so no machine
    gate was ever written, the run failed ROUTER_BYPASS_DETECTED, and the bare "1" the
    human sent next had no registered menu to answer.
    """
    errors = _validate_choice_payload(
        _choice_payload(
            "执行在读取任何目标包之前原地冻结。候选 1：易经占卜助手 v1.21.1"
            "（AIAP，normal 模式）。候选 2：Yijing Divination（AISP）。请您裁定。"
        )
    )

    assert not any("PROMPT_RESTRAINT_CONTRADICTION" in error for error in errors)


def test_registry_summary_metadata_is_not_evidence_the_package_was_read():
    """doc 301: the Pattern letter had the same fault as the version number.

    All five registry entries publish "Pattern A \u5355\u6587\u4ef6" in their public summary
    field, outside any package directory. A gate prompt quoting the registry verbatim -
    which is what a routing gate is supposed to do - sat one honest sentence away from
    the same PROMPT_RESTRAINT_CONTRADICTION that cost cache/218 its sovereignty gate.
    """
    errors = _validate_choice_payload(
        _choice_payload(
            "\u6267\u884c\u5728\u8bfb\u53d6\u4efb\u4f55\u76ee\u6807\u5305\u4e4b\u524d\u539f\u5730\u51bb\u7ed3\u3002"
            "\u5019\u9009\uff1a\u6613\u7ecf\u5360\u535c\u52a9\u624b v1.21.1\uff08Pattern A \u5355\u6587\u4ef6\uff0c"
            "11 \u529f\u80fd\u8282\u70b9\uff09\u3002\u8bf7\u60a8\u88c1\u5b9a\u3002"
        )
    )

    assert not any("PROMPT_RESTRAINT_CONTRADICTION" in error for error in errors)


def test_detail_that_only_reading_the_package_yields_is_still_rejected():
    # The two patterns that survive are the ones no registry summary publishes, so
    # quoting them while claiming restraint remains a real contradiction.
    for detail in ("8 个功能节点", "风险等级低"):
        errors = _validate_choice_payload(
            _choice_payload(f"在读取任何目标包内容之前停机。候选：某包（{detail}）。请您裁定。")
        )
        assert any("PROMPT_RESTRAINT_CONTRADICTION" in error for error in errors), detail


def _restraint_tripping_menu() -> dict:
    # A prompt that trips the restraint check with exactly one error code: an honest
    # freeze sentence beside a measure-word node count (package-only detail).
    from human_intent_gate import _PUBLIC_PREFIX, _PUBLIC_SUFFIX

    question = (
        "\U0001f916 \u5728\u8bfb\u53d6\u4efb\u4f55\u76ee\u6807\u5305\u4e4b\u524d\u505c\u673a\u3002"
        "\u5019\u9009\uff1a\u67d0\u5305\uff088 \u4e2a\u529f\u80fd\u8282\u70b9\uff09\u3002\u8bf7\u60a8\u88c1\u5b9a\u3002"
    )
    body = question + "\n\n1. a\n2. b\n\n\u4f60\u4e5f\u53ef\u4ee5\u76f4\u63a5\u8f93\u5165\u81ea\u5df1\u7684\u5177\u4f53\u8981\u6c42\u3002"
    return {
        "question": question,
        "public_prompt": _PUBLIC_PREFIX + body + _PUBLIC_SUFFIX,
        "allow_free_text": True,
        "numeric_reply_enabled": True,
        "options": [
            {"index": 1, "kind": "execute", "label": "a", "intent": "i", "aliases": ["1"]},
            {"index": 2, "kind": "cancel", "label": "b", "intent": "j", "aliases": ["2"]},
        ],
    }


def test_a_declared_dispute_waives_only_the_declared_code_and_stamps_the_gate(tmp_path):
    """doc 302: the single-correction rule stops turning a false positive fatal.

    cache/218: three same-code rejections, one permitted correction, no machine gate,
    run dead. Now the executor resends once with validation_dispute:{code}; the tool
    waives only that code's errors, writes the gate, and stamps the waived objection
    verbatim on the persisted record - the human sees the machine's objection, and the
    validator's finding becomes evidence on the gate instead of a veto over its
    existence.
    """
    import json as _json

    import human_intent_gate as gate

    cache = tmp_path / "1"
    cache.mkdir()
    (cache / "_index.json").write_text(
        _json.dumps({
            "engine_version": "6.20.10", "user_message": "\u6d4b\u8bd5",
            "status": "in_progress", "pipeline_state": "RUNNING",
            "execution_complete": False, "started_at": "2026-08-24T00:00:00Z",
            "cache_schema_version": "1.0", "trace_id": "trace-dispute",
            "origin_channel": "web", "session_id": "session-dispute",
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    menu = _restraint_tripping_menu()
    menu["validation_dispute"] = {"code": "PROMPT_RESTRAINT_CONTRADICTION"}

    result = gate.pause_with_choice(cache, menu)

    assert result["status"] == "ok", result["errors"]
    stored = _json.loads((cache / "_index.json").read_text(encoding="utf-8"))
    record = stored["pending_human_choice"]["validation_dispute"]
    assert record["code"] == "PROMPT_RESTRAINT_CONTRADICTION"
    assert len(record["waived_errors"]) == 1
    assert record["waived_errors"][0].startswith("PROMPT_RESTRAINT_CONTRADICTION")
    assert record["provenance_owner"] == "human_intent_gate"


def test_a_dispute_for_one_code_does_not_waive_a_different_error(tmp_path):
    import json as _json

    import human_intent_gate as gate

    cache = tmp_path / "1"
    cache.mkdir()
    (cache / "_index.json").write_text(
        _json.dumps({
            "engine_version": "6.20.10", "user_message": "\u6d4b\u8bd5",
            "status": "in_progress", "pipeline_state": "RUNNING",
            "execution_complete": False, "started_at": "2026-08-24T00:00:00Z",
            "cache_schema_version": "1.0", "trace_id": "trace-dispute-2",
            "origin_channel": "web", "session_id": "session-dispute-2",
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    menu = _restraint_tripping_menu()
    menu["validation_dispute"] = {"code": "SOME_OTHER_CODE"}

    result = gate.pause_with_choice(cache, menu)

    assert result["status"] == "error"
    assert any("PROMPT_RESTRAINT_CONTRADICTION" in item for item in result["errors"])
    stored = _json.loads((cache / "_index.json").read_text(encoding="utf-8"))
    assert "pending_human_choice" not in stored


def test_an_undisputed_gate_record_carries_no_dispute_key(tmp_path):
    import json as _json

    import human_intent_gate as gate
    from human_intent_gate import _PUBLIC_PREFIX, _PUBLIC_SUFFIX

    cache = tmp_path / "1"
    cache.mkdir()
    (cache / "_index.json").write_text(
        _json.dumps({
            "engine_version": "6.20.10", "user_message": "\u6d4b\u8bd5",
            "status": "in_progress", "pipeline_state": "RUNNING",
            "execution_complete": False, "started_at": "2026-08-24T00:00:00Z",
            "cache_schema_version": "1.0", "trace_id": "trace-clean",
            "origin_channel": "web", "session_id": "session-clean",
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    question = "\U0001f916 \u8bf7\u9009\u62e9\u6267\u884c\u65b9\u5f0f\u3002"
    body = question + "\n\n1. a\n2. b\n\n\u4f60\u4e5f\u53ef\u4ee5\u76f4\u63a5\u8f93\u5165\u81ea\u5df1\u7684\u5177\u4f53\u8981\u6c42\u3002"
    menu = {
        "question": question,
        "public_prompt": _PUBLIC_PREFIX + body + _PUBLIC_SUFFIX,
        "allow_free_text": True,
        "numeric_reply_enabled": True,
        "options": [
            {"index": 1, "kind": "execute", "label": "a", "intent": "i", "aliases": ["1"]},
            {"index": 2, "kind": "cancel", "label": "b", "intent": "j", "aliases": ["2"]},
        ],
    }

    result = gate.pause_with_choice(cache, menu)

    assert result["status"] == "ok", result["errors"]
    stored = _json.loads((cache / "_index.json").read_text(encoding="utf-8"))
    assert "validation_dispute" not in stored["pending_human_choice"]


# ---------- item 6: the first gate keeps its authority proof ----------


def test_archived_gate_carries_answer_proof_before_slot_overwrite():
    index = {
        "human_doubt_gate": {
            "state": "RESOLVED",
            "resolution": {
                "kind": "machine_backed_choice",
                "question_id": "q1",
                "answer_sha256": "a" * 64,
                "answer_origin_channel": "web",
            },
        },
    }
    error = _archive_resolved_choice(
        index,
        {"question_id": "q1", "status": "RESOLVED", "options": []},
        archived_at="2026-08-17T00:00:00+00:00",
    )
    assert error is None
    archived = index["human_choice_history"][0]
    assert archived["answer_sha256"] == "a" * 64
    assert archived["answer_origin_channel"] == "web"
    assert archived["resolution_kind"] == "machine_backed_choice"


def test_archive_does_not_borrow_another_gates_resolution():
    index = {
        "human_doubt_gate": {
            "resolution": {
                "kind": "machine_backed_choice",
                "question_id": "OTHER",
                "answer_sha256": "b" * 64,
                "answer_origin_channel": "web",
            },
        },
    }
    _archive_resolved_choice(
        index,
        {"question_id": "q1", "status": "RESOLVED", "options": []},
        archived_at="2026-08-17T00:00:00+00:00",
    )
    archived = index["human_choice_history"][0]
    assert "answer_sha256" not in archived
    assert "resolution_kind" not in archived


# ---------- item 7: published assertions carry their real scope ----------


def test_tool_call_bound_is_lower_bound_on_an_interrupted_run():
    truth = update_tool._build_terminal_summary_truth(
        {
            "execution_metrics": {"logical_node_tool_calls": 12},
            "nodes_in_path": [],
            "nodes_status": {},
            "user_gates_presented": {"CastHexagram": {"question_id": "q"}},
        }
    )
    assert truth["logical_node_tool_calls_bound"] == "LOWER_BOUND"
    assert "CastHexagram" in truth["logical_node_tool_calls_bound_reason"]


def test_tool_call_bound_is_exact_on_a_clean_run():
    truth = update_tool._build_terminal_summary_truth(
        {
            "execution_metrics": {"logical_node_tool_calls": 7},
            "nodes_in_path": [],
            "nodes_status": {},
        }
    )
    assert truth["logical_node_tool_calls_bound"] == "EXACT"
    assert truth["logical_node_tool_calls_bound_reason"] is None


def test_tool_call_bound_is_exact_after_all_resume_events_are_retired():
    retired = {
        "node": "Start",
        "status": "RETIRED",
        "previous_status": "PERSISTED",
        "retired_reason": "run_terminal:COMPLETED",
    }
    truth = update_tool._build_terminal_summary_truth(
        {
            "execution_metrics": {"logical_node_tool_calls": 15},
            "nodes_in_path": ["Start"],
            "nodes_status": {"Start": {"status": "PASS", "completed": True}},
            "active_resume_attempt": dict(retired),
            "resume_plan_events": [dict(retired)],
        }
    )

    assert truth["logical_node_tool_calls_bound"] == "EXACT"
    assert truth["logical_node_tool_calls_bound_reason"] is None


def test_tool_call_bound_ignores_resolved_gate_and_pre_node_router_resume():
    truth = update_tool._build_terminal_summary_truth(
        {
            "execution_metrics": {"logical_node_tool_calls": 18},
            "nodes_in_path": ["Start", "CastHexagram"],
            "nodes_status": {
                "Start": {"status": "PASS", "completed": True},
                "CastHexagram": {"status": "PASS", "completed": True},
            },
            "resume_plan_events": [
                {
                    "node": "Start",
                    "status": "PERSISTED",
                    "original_logical_plan_preserved": False,
                },
                {
                    "node": "CastHexagram",
                    "status": "PERSISTED",
                    "original_logical_plan_preserved": True,
                },
            ],
            "active_resume_attempt": {
                "node": "CastHexagram",
                "status": "PERSISTED",
                "original_logical_plan_preserved": True,
            },
            "user_gates_presented": {
                "CastHexagram": {
                    "question_id": "q1",
                    "answered_at": "2026-08-31T13:43:22+00:00",
                    "resolution_kind": "machine_backed_choice",
                }
            },
        }
    )

    assert truth["logical_node_tool_calls_bound"] == "EXACT"
    assert truth["logical_node_tool_calls_bound_reason"] is None


def test_tool_call_bound_remains_lower_bound_for_an_unretired_resume_event():
    truth = update_tool._build_terminal_summary_truth(
        {
            "execution_metrics": {"logical_node_tool_calls": 3},
            "nodes_in_path": ["Start"],
            "nodes_status": {"Start": {"status": "WAITING_USER", "completed": False}},
            "active_resume_attempt": {"node": "Start", "status": "PAUSED_AGAIN"},
            "resume_plan_events": [{"node": "Start", "status": "PERSISTED"}],
        }
    )

    assert truth["logical_node_tool_calls_bound"] == "LOWER_BOUND"
    assert "Start" in truth["logical_node_tool_calls_bound_reason"]


# ---------- doc 256 layer C: the simulated_execution vacuous-cache detector ----------


from tests.test_aisop.test_execute_engine_cache_cleanup import (  # noqa: E402
    node_payload,
    persist_plan,
    write_index,
)

import agent_write_node_cache as writer  # noqa: E402


def _prepared_cache(tmp_path, steps=("step1", "step2", "step3")):
    functions = {"Start": {f"step{i}": f"do {i}" for i in range(1, len(steps) + 1)}}
    (tmp_path / "main.aisop.json").write_text(
        json.dumps([
            {"role": "system", "content": {"protocol": "AIAP V1.0.0", "version": "1"}},
            {"role": "user", "content": {"functions": functions}},
        ]),
        encoding="utf-8",
    )
    write_index(tmp_path, target=str(tmp_path / "main.aisop.json"), aiap_name="demo")
    persist_plan(tmp_path)
    return tmp_path


def test_vacuous_cache_is_degraded_as_simulated_execution(tmp_path):
    _prepared_cache(tmp_path)
    payload = node_payload()
    payload["tool_calls"] = 0
    payload["steps_done"] = ["step1", "step2", "step3"]

    result = writer.write_node_cache(tmp_path, "demo", "Start", payload)

    assert result["status"] == "ok"
    persisted = json.loads(
        (tmp_path / "demo.Start.json").read_text(encoding="utf-8")
    )
    assert persisted["status"] == "DEGRADED"
    assert persisted["degraded_reason"] == "simulated_execution"
    assert any("SIMULATED_EXECUTION" in w for w in result["warnings"])


def test_real_tool_evidence_keeps_pass_untouched(tmp_path):
    _prepared_cache(tmp_path)
    payload = node_payload()
    payload["tool_calls"] = 2
    payload["steps_done"] = ["step1", "step2", "step3"]

    result = writer.write_node_cache(tmp_path, "demo", "Start", payload)

    assert result["status"] == "ok"
    persisted = json.loads((tmp_path / "demo.Start.json").read_text(encoding="utf-8"))
    assert persisted["status"] == "PASS"
    assert "degraded_reason" not in persisted
    assert not any("SIMULATED_EXECUTION" in w for w in result["warnings"])


def test_single_step_zero_tool_cache_is_not_flagged(tmp_path):
    # One recorded step with zero calls is a trivial node, not recitation - the
    # v6.5.0 rule fired only at step_count >= 2 and the restoration keeps that.
    _prepared_cache(tmp_path, steps=("step1",))
    payload = node_payload()
    payload["tool_calls"] = 0
    payload["steps_done"] = ["step1"]

    result = writer.write_node_cache(tmp_path, "demo", "Start", payload)

    assert result["status"] == "ok"
    persisted = json.loads((tmp_path / "demo.Start.json").read_text(encoding="utf-8"))
    assert persisted["status"] == "PASS"


def test_already_degraded_cache_keeps_its_own_reason(tmp_path):
    _prepared_cache(tmp_path, steps=("step1", "step2"))
    payload = node_payload()
    payload["status"] = "DEGRADED"
    payload["degraded_reason"] = "content_quality"
    payload["tool_calls"] = 0
    payload["steps_done"] = ["step1", "step2"]

    result = writer.write_node_cache(tmp_path, "demo", "Start", payload)

    assert result["status"] == "ok"
    persisted = json.loads((tmp_path / "demo.Start.json").read_text(encoding="utf-8"))
    assert persisted["status"] == "DEGRADED"
    assert persisted["degraded_reason"] == "content_quality"


def test_render_contract_defines_the_simulated_flag():
    contract = json.loads(
        (ENGINE_TOOLS.parent / "render_contract.json").read_text(encoding="utf-8")
    )
    assert "{simulated_flag}" in contract["business_node_info"]["for_audit"]
    rules = contract["business_node_info"]["for_audit_rules"]
    assert any("simulated_flag" in rule and "simulated_execution" in rule for rule in rules), (
        "the simulated_flag placeholder must not be an orphan again"
    )


# ---------- doc 256 layer D producer half: score_confidence forced low ----------


def test_degraded_cache_is_forced_to_low_score_confidence(tmp_path):
    _prepared_cache(tmp_path, steps=("step1", "step2"))
    payload = node_payload()
    payload["status"] = "DEGRADED"
    payload["degraded_reason"] = "content_quality"
    payload["score_confidence"] = "high"
    payload["tool_calls"] = 3
    payload["steps_done"] = ["step1", "step2"]

    result = writer.write_node_cache(tmp_path, "demo", "Start", payload)

    assert result["status"] == "ok"
    persisted = json.loads((tmp_path / "demo.Start.json").read_text(encoding="utf-8"))
    assert persisted["score_confidence"] == "low"


def test_pass_cache_gets_no_score_confidence_injected(tmp_path):
    _prepared_cache(tmp_path, steps=("step1",))
    payload = node_payload()

    result = writer.write_node_cache(tmp_path, "demo", "Start", payload)

    assert result["status"] == "ok"
    persisted = json.loads((tmp_path / "demo.Start.json").read_text(encoding="utf-8"))
    assert "score_confidence" not in persisted


def test_simulated_execution_downgrade_composes_with_low_confidence(tmp_path):
    # The layer-C detector and the layer-D producer are one causal chain: a
    # vacuous cache is degraded first, then carries the low-confidence signal
    # that lets a scoring pipeline cap its delta.
    _prepared_cache(tmp_path)
    payload = node_payload()
    payload["tool_calls"] = 0
    payload["steps_done"] = ["step1", "step2", "step3"]

    result = writer.write_node_cache(tmp_path, "demo", "Start", payload)

    assert result["status"] == "ok"
    persisted = json.loads((tmp_path / "demo.Start.json").read_text(encoding="utf-8"))
    assert persisted["status"] == "DEGRADED"
    assert persisted["degraded_reason"] == "simulated_execution"
    assert persisted["score_confidence"] == "low"


# ---------- doc 258 ruling A: predicate narrowed to hollow payloads ----------


def test_substantive_tool_free_reasoning_node_keeps_pass_with_suspect_warning(tmp_path):
    # cache/180's InterpretHexagram shape: tc=0, 5 steps, thousands of chars of
    # genuine interpretation. Ruling A: substance decides - no downgrade, a
    # SUSPECT warning instead.
    _prepared_cache(tmp_path)
    payload = node_payload()
    payload["tool_calls"] = 0
    payload["steps_done"] = ["step1", "step2", "step3"]
    payload["user_messages"] = ["解卦：" + "干支五行生克详解，" * 30]

    result = writer.write_node_cache(tmp_path, "demo", "Start", payload)

    assert result["status"] == "ok"
    persisted = json.loads((tmp_path / "demo.Start.json").read_text(encoding="utf-8"))
    assert persisted["status"] == "PASS"
    assert "degraded_reason" not in persisted
    assert "score_confidence" not in persisted
    assert any("SIMULATED_EXECUTION_SUSPECT" in w for w in result["warnings"])
    assert not any(
        "SIMULATED_EXECUTION:" in w for w in result["warnings"]
    ), "the downgrade warning must not fire alongside the suspect warning"


def test_hollow_payload_below_threshold_still_degrades(tmp_path):
    # The cache/177 bite is preserved: full steps, zero calls, ~22 chars of stub
    # payload is still recitation and still degrades.
    _prepared_cache(tmp_path)
    payload = node_payload()
    payload["tool_calls"] = 0
    payload["steps_done"] = ["step1", "step2", "step3"]

    result = writer.write_node_cache(tmp_path, "demo", "Start", payload)

    assert result["status"] == "ok"
    persisted = json.loads((tmp_path / "demo.Start.json").read_text(encoding="utf-8"))
    assert persisted["status"] == "DEGRADED"
    assert persisted["degraded_reason"] == "simulated_execution"
    assert persisted["score_confidence"] == "low"
