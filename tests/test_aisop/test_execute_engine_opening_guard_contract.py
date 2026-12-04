from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.live_public_artifacts import artifact_instruction
from tests.test_aisop.test_execute_engine_human_output_v5 import (
    _observe_first_public_bytes,
    block,
    human_output_envelope_errors,
)

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "examples/simple/Soul_Agent/soulrun_aiap/render_contract.json"


def test_live_v5_uses_actual_generation_rule_and_never_changes_artifact():
    rule = json.loads(CONTRACT.read_bytes())["public_emission_protocol"]["robot_block"]
    expected = block()
    instruction = artifact_instruction(CONTRACT, "human_output_v5", expected)
    assert rule in instruction
    assert "first output line is exactly five U+00B7" in rule
    assert "required public content, not a prompt delimiter" in rule
    assert instruction.endswith(expected)
    assert "anchor footer occupies its own line" not in instruction


def test_adjacent_guard_rule_has_one_current_authority():
    emission = json.loads(CONTRACT.read_bytes())["public_emission_protocol"]
    assert "adjacent_block_boundary is the sole" in emission["adjacent_event_rule"]
    assert "··········" not in emission["adjacent_event_rule"]
    assert "LF2" in emission["adjacent_block_boundary"]
    assert "Never concatenate" in emission["adjacent_block_boundary"]


@pytest.mark.parametrize("language", ["zh", "en"])
@pytest.mark.parametrize("drop", [5, 6, 7])
def test_missing_first_guard_is_rejected_without_repair(language, drop):
    expected = block("结果。" if language == "zh" else "Result.", language)
    raw = expected[drop:]
    before = raw.encode()
    assert "HUMAN_OUTPUT_PREFIX_INVALID" in human_output_envelope_errors(raw, language, "human_output_v5")
    assert _observe_first_public_bytes(raw, strict_v2=True, human_output_version="human_output_v5")["status"] == "FAIL"
    assert raw.encode() == before
    assert human_output_envelope_errors(expected, language, "human_output_v5") == []


def test_legacy_instruction_does_not_acquire_v5_footer(tmp_path):
    artifact = "legacy-controlled-artifact\n"
    instruction = artifact_instruction(tmp_path / "not-read.json", "human_output_v4", artifact)
    assert instruction.endswith(artifact)
    assert "warning/disclosure" not in instruction
    with pytest.raises(ValueError):
        artifact_instruction(CONTRACT, "unknown", artifact)
