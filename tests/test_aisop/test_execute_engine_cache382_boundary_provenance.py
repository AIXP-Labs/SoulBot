import hashlib
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "examples/simple/Soul_Agent/soulrun_aiap/python_tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import public_delivery_observer as observer  # noqa: E402
from json_schema_validator import validate_data  # noqa: E402
from public_output_contract import AXIOM_LINE, disclosure_for_language  # noqa: E402


VERSION = "6.21.18"
ENGINE = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"


def _human_block() -> str:
    disclosure, _ = disclosure_for_language("zh")
    return (
        "·····\n\n🤖 结果。\n\n·····\n"
        f"⚠️ {disclosure}  ⚓ {AXIOM_LINE}\n"
    )


def _direct_index(tmp_path: Path) -> None:
    index = {
        "cache_schema_version": "1.0",
        "engine_version": VERSION,
        "status": "completed",
        "pipeline_state": "COMPLETED",
        "functional_execution_status": "PASS",
        "user_language": "zh",
        "trace_id": "cache382-boundary-provenance",
        "user_message": "你好",
        "started_at": "2026-09-04T00:00:00Z",
        "route": "no_match",
        "final_response": _human_block(),
    }
    (tmp_path / "_index.json").write_text(
        json.dumps(index, ensure_ascii=False), encoding="utf-8"
    )


def _boundary(message: str, visible: str, spans: list[dict]) -> list[dict]:
    return [{
        "message_chars": len(message),
        "visible_chars": len(visible),
        "visible_part_spans": spans,
    }]


def test_same_part_ten_dot_collision_is_attributed_without_text_mutation(tmp_path):
    _direct_index(tmp_path)
    message = "·····" + _human_block()
    before = message.encode()

    result = observer.observe_persisted_response(
        tmp_path,
        message,
        entry_observation_text=message,
        message_boundaries=_boundary(
            message,
            message,
            [{"channel": "message", "start": 0, "end": len(message)}],
        ),
    )

    evidence = result["boundary_evidence"][0]
    assert "ADJACENT_GUARDS_SAME_LINE" in evidence["codes"]
    assert evidence["observed_scope"] == "visible_parts"
    assert evidence["observed_sha256"] == hashlib.sha256(before).hexdigest()
    assert evidence["part_provenance_status"] == "VERIFIED"
    assert any(
        cause["code"] == "ADJACENT_GUARDS_SAME_LINE"
        and cause["relation"] == "SAME_PART"
        and cause["part_ordinal"] == cause["previous_part_ordinal"] == 1
        for cause in evidence["causes"]
    )
    assert message.encode() == before
    assert validate_data(json.loads((tmp_path / "_index.json").read_bytes()), "_index") == []


def test_thought_to_message_guard_concat_remains_fail_and_names_both_parts(tmp_path):
    _direct_index(tmp_path)
    thought = "可见思考。"
    message = _human_block()
    visible = thought + message
    before = visible.encode()

    result = observer.observe_persisted_response(
        tmp_path,
        message,
        entry_observation_text=visible,
        message_boundaries=_boundary(
            message,
            visible,
            [
                {"channel": "thought", "start": 0, "end": len(thought)},
                {"channel": "message", "start": len(thought), "end": len(visible)},
            ],
        ),
    )

    evidence = result["boundary_evidence"][0]
    assert "HUMAN_OUTPUT_OPENING_GUARD_NOT_STANDALONE" in evidence["codes"]
    assert evidence["message_sha256"] == hashlib.sha256(message.encode()).hexdigest()
    cause = next(
        item for item in evidence["causes"]
        if item["code"] == "HUMAN_OUTPUT_OPENING_GUARD_NOT_STANDALONE"
    )
    assert cause == {
        "code": "HUMAN_OUTPUT_OPENING_GUARD_NOT_STANDALONE",
        "guard_offset": len(thought),
        "relation": "CROSS_PART_VISIBLE_CONCAT",
        "part_ordinal": 2,
        "channel": "message",
        "previous_part_ordinal": 1,
        "previous_channel": "thought",
    }
    assert visible.encode() == before


def test_adjacent_guards_across_parts_are_visible_and_attributed(tmp_path):
    _direct_index(tmp_path)
    first = "·····"
    second = _human_block()
    message = first + second

    result = observer.observe_persisted_response(
        tmp_path,
        message,
        entry_observation_text=message,
        message_boundaries=_boundary(
            message,
            message,
            [
                {"channel": "message", "start": 0, "end": len(first)},
                {"channel": "message", "start": len(first), "end": len(message)},
            ],
        ),
    )

    causes = result["boundary_evidence"][0]["causes"]
    assert any(
        item["code"] == "ADJACENT_GUARDS_SAME_LINE"
        and item["relation"] == "CROSS_PART_VISIBLE_CONCAT"
        and item["part_ordinal"] == 2
        and item["previous_part_ordinal"] == 1
        for item in causes
    )


def test_cross_part_guard_after_lf2_is_valid_and_raw_acp_is_unchanged(tmp_path):
    _direct_index(tmp_path)
    thought = "可见思考。\n\n"
    message = _human_block()
    visible = thought + message
    before = visible.encode()

    result = observer.observe_persisted_response(
        tmp_path,
        message,
        entry_observation_text=visible,
        message_boundaries=_boundary(
            message,
            visible,
            [
                {"channel": "thought", "start": 0, "end": len(thought)},
                {"channel": "message", "start": len(thought), "end": len(visible)},
            ],
        ),
    )

    assert result["boundary_evidence"] == []
    assert "__robot_block_boundary__" not in result.get("format_violations", {})
    assert visible.encode() == before


def test_malformed_part_provenance_keeps_visible_failure_fail_closed(tmp_path):
    _direct_index(tmp_path)
    thought = "Visible thought."
    message = _human_block()
    visible = thought + message

    result = observer.observe_persisted_response(
        tmp_path,
        message,
        entry_observation_text=visible,
        message_boundaries=_boundary(
            message,
            visible,
            [{"channel": "message", "start": 1, "end": len(visible)}],
        ),
    )

    evidence = result["boundary_evidence"][0]
    assert result["status"] == "FAIL"
    assert evidence["part_provenance_status"] == "UNVERIFIED"
    assert evidence["causes"] == []


def test_shared_contract_makes_part_boundary_spacing_model_owned():
    render = json.loads((ENGINE / "render_contract.json").read_text(encoding="utf-8"))
    runtime = json.loads((ENGINE / "runtime_contract.json").read_text(encoding="utf-8"))

    adjacent = render["public_emission_protocol"]["adjacent_block_boundary"]
    assert "same thought/message Part" in adjacent
    assert "NEXT model-visible segment owns LF2 at its start" in adjacent
    assert "not per-token-chunk padding" in adjacent
    assert "Engine 6.21.18/19 keeps prior-Part LF2 ownership" in adjacent
    assert "Python only observes" in adjacent
    thought = runtime["delivery_observation"]["thought_channel"]
    persistence = runtime["delivery_observation"]["persistence"]
    assert "ordered visible Parts for entry/boundary" in thought
    assert "SAME_PART or CROSS_PART_VISIBLE_CONCAT" in persistence

    main = json.loads((ENGINE / "main.aisop.json").read_text(encoding="utf-8"))
    turn = main[1]["content"]["runtime_turn_contract"]
    assert "generate leading LF2 in that same Part" in turn
    for name in ("normal_engine.aisop.json", "node_engine.aisop.json"):
        module = json.loads((ENGINE / name).read_text(encoding="utf-8"))
        assert "PART BOUNDARY: next visible segment owns leading LF2" in module[0]["content"][
            "system_prompt"
        ]
