"""Doc399: event-scoped observations and explicit, non-authorizing evidence."""
import copy
import hashlib
import json

import pytest

from tests.test_aisop.test_execute_engine_hsaw_doubt_gate import _waiting_menu_cache
from tests.test_aisop.test_execute_engine_human_output_v5 import block
from tests.test_aisop.test_execute_engine_report_fidelity import _block, _ready_cache

import agent_update_index as update
import human_intent_gate as gate
import prepare_cache as prepare
import public_delivery_observer as observer
from json_schema_validator import validate_data

VERSION = "6.21.8"
ENTRY = "·····\n\n⚙ RESUME ENTRY\nContinue bound work.\n\n·····\n"


def boundaries(messages):
    return [{"message_chars": len(m), "visible_chars": len(m)} for m in messages]


@pytest.mark.parametrize("prefix", ["", "English preface.", "中文前言。"])
def test_prefix_never_absorbs_prior_event_footer(prefix):
    messages = [block(), prefix + ENTRY]
    text = "".join(messages)
    before = text.encode()
    result = observer._observe_invocation_first_public_bytes(text, strict_v2=True, message_boundaries=boundaries(messages))
    assert result[0]["unattributed_prefix_chars"] == len(prefix)
    assert result[0]["status"] == ("FAIL" if prefix else "PASS")
    assert text.encode() == before


@pytest.mark.parametrize("split", range(1, 10))
def test_chunks_inside_one_event_never_change_boundary_verdict(split):
    text = "··········\n"
    chunks = [text[:split], text[split:]]
    assert observer._guard_line_violations("".join(chunks)) == ["ADJACENT_GUARDS_SAME_LINE"]


def test_separate_events_keep_both_complete_envelopes():
    messages = [block(), ENTRY]
    parts = observer._message_slices("".join(messages), boundaries(messages), "message_chars")
    assert parts == messages
    assert all(observer._guard_line_violations(p) == [] for p in parts)
    with pytest.raises(ValueError, match="LENGTH_MISMATCH"):
        observer._observe_invocation_first_public_bytes("".join(messages), message_boundaries=[{"visible_chars": 0}])


def direct_index(tmp_path):
    index = {"cache_schema_version": "1.0", "engine_version": VERSION, "status": "completed",
             "pipeline_state": "COMPLETED", "user_language": "zh", "trace_id": "doc399",
             "user_message": "你好", "started_at": "2026-09-03T00:00:00Z",
             "route": "no_match", "final_response": block()}
    (tmp_path / "_index.json").write_text(json.dumps(index), encoding="utf-8")
    return index


def test_boundary_only_failure_has_diagnostic_evidence_and_consumer(tmp_path):
    direct_index(tmp_path)
    text = "·····" + block()
    result = observer.observe_persisted_response(tmp_path, text, message_boundaries=boundaries([text]))
    assert result["status"] == "FAIL"
    assert result["boundary_evidence"][0]["message_sha256"] == hashlib.sha256(text.encode()).hexdigest()
    assert result["boundary_evidence"][0]["guard_offsets"][:2] == [0, 5]
    assert "PUBLIC_BLOCK_BOUNDARY_INVALID" in prepare._delivery_failure_codes(result)
    landed = json.loads((tmp_path / "_index.json").read_bytes())
    assert landed["defect_register"]
    assert validate_data(landed, "_index") == []


def test_only_language_or_unattributed_legacy_boundary_is_not_new_functional_fail():
    assert prepare._delivery_failure_codes({"status": "FAIL", "delivery_language_anomaly": {"status": "FAIL"}}) == []
    assert prepare._delivery_failure_codes({"format_violations": {"__robot_block_boundary__": ["X"]}}) == []


def test_rejection_is_owned_bounded_idempotent_and_does_not_resolve(tmp_path):
    path = _waiting_menu_cache(tmp_path, delivery="OBSERVED")
    index = json.loads(path.read_bytes())
    index["engine_version"] = VERSION
    index["pending_human_choice"].update(recommendation_is_binding=False, source_turn_id=1,
                                        execution_frozen=True, provenance_owner="human_intent_gate")
    index["human_doubt_gate"].update(input_class="human_question", evaluated_at="2026-09-03T00:00:00Z")
    assert validate_data(index, "_index") == []
    path.write_text(json.dumps(index), encoding="utf-8")
    for _ in range(2):
        result = gate.resume_waiting_execution(tmp_path, "99", origin_channel="web", session_id="sess-ft")
        assert result["state"] == "WAITING_USER"
    landed = json.loads(path.read_bytes())
    assert len(landed["human_reply_rejections"]) == 1
    record = landed["human_reply_rejections"][0]
    assert record["answer_sha256"] == hashlib.sha256(b"99").hexdigest()
    assert record["question_id"] == "choice-ft-pin"
    assert record["session_id"] == "sess-ft"
    assert landed["human_doubt_gate"] == index["human_doubt_gate"]
    assert landed["pending_human_choice"] == index["pending_human_choice"]
    assert "resume_ticket" not in landed
    assert validate_data(landed, "_index") == []
    for number in range(100, 135):
        gate.resume_waiting_execution(tmp_path, str(number), origin_channel="web", session_id="sess-ft")
    landed = json.loads(path.read_bytes())
    assert len(landed["human_reply_rejections"]) == 32
    assert "human_reply_rejections" in update._RESERVED_TOP_LEVEL


@pytest.mark.parametrize("prefix", ["English preface.\n", "中文前言。\n"])
def test_router_invalid_reply_only_menu_rule_includes_no_entry_prefix(prefix):
    prompt = block()
    index = {"engine_version": VERSION, "status": "waiting_user", "pipeline_state": "WAITING_USER",
             "pending_human_choice": {"status": "WAITING_USER", "public_prompt": prompt,
                 "question_id": "q", "pause_scope": "router_selection", "execution_frozen": True,
                 "provenance_owner": "human_intent_gate", "delivery_status": "OBSERVED"},
             "human_doubt_gate": {"question_id": "q", "state": "WAITING_USER",
                 "execution_frozen": True, "provenance_owner": "human_intent_gate"}}
    before = copy.deepcopy(index)
    assert observer._observe_router_selection_pause(index, prompt)["status"] == "PASS"
    assert observer._observe_router_selection_pause(index, prefix + prompt)["code"] == "WAITING_USER_REPRESENTATION_EXTRA_OUTPUT"
    assert index == before


@pytest.mark.parametrize("source,reported,expected", [([], [], "MATCH"),
    ([], ["receipt.json"], "MISMATCH"), (["receipt.json"], [], "MISMATCH"),
    (None, [], "UNKNOWN_SOURCE"), (["receipt.json"], ["receipt.json"], "MATCH")])
def test_artifact_lineage_is_not_a_filesystem_or_semantic_verdict(tmp_path, source, reported, expected):
    payload = {"artifacts": source, "modifications": []}
    path = tmp_path / "demo.Save.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    index = {"engine_version": VERSION, "aiap_name": "demo",
             "render_claim_events": {"business": [{"node": "Save"}]},
             "nodes_status": {"Save": {"status": "PASS", "node_render_readiness": {"node_cache_sha256": sha}}},
             "execution_metrics": {"per_node_summary": [{"node": "Save", "artifacts": reported, "modifications": []}]}}
    truth = update._build_terminal_summary_truth(index, tmp_path)
    assert truth["node_cache_integrity"]["status"] == "PASS"
    assert truth["node_cache_integrity"]["artifact_lineage"][0]["status"] == expected
    assert path.read_bytes() == raw
    base = direct_index(tmp_path)
    base["terminal_summary_truth"] = truth
    assert validate_data(base, "_index") == []


def test_report_prefix_repetition_and_markdown_remain_source_bytes(tmp_path):
    summary = "请执行检查。\n\n## 结果\n\n`count=2`。来源：[证据](https://example.test/e)。"
    index, path = _ready_cache(tmp_path, summary, "zh")
    index["engine_version"] = VERSION
    original = path.read_bytes()
    assert observer._report_fidelity(tmp_path, index, "Review", _block("请执行检查。\n\n" + summary))["status"] == "PASS"
    changed = summary.replace("`count=2`", "count=2")
    assert observer._report_fidelity(tmp_path, index, "Review", _block(changed))["status"] == "MISMATCH"
    assert path.read_bytes() == original
