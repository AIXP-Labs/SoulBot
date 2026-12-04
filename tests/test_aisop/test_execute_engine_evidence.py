"""Sanitized regression evidence for Execute Engine render-delivery audits."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest


FIXTURE_DIR = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "execute_engine"
    / "render_delivery"
)
CASE_FILES = (
    "cache13_positive.json",
    "cache15_false_positive.json",
    "cache5_partial_stream.json",
    "cache8_skipped_missing.json",
)
PRIVATE_PATTERN = re.compile(
    r"(?:[A-Za-z]:\\|C:/Users/|pypi-[A-Za-z0-9_-]+|"
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b)",
    re.IGNORECASE,
)


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


def test_v6_6_0_baseline_is_immutable_and_self_consistent():
    baseline = load_fixture("baseline_v6_6_0.json")

    assert baseline["engine_version"] == "6.6.0"
    assert baseline["total_bytes"] == 400_778
    assert sum(item["bytes"] for item in baseline["files"].values()) == 400_778
    assert all(
        re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
        for item in baseline["files"].values()
    )


def test_phase1_3_checkpoint_is_self_consistent():
    checkpoint = load_fixture("phase1_3_v6_7_0.json")

    assert checkpoint["engine_version_target"] == "6.7.0"
    assert checkpoint["total_bytes"] == 397_765
    assert sum(item["bytes"] for item in checkpoint["files"].values()) == 397_765
    assert all(
        re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
        for item in checkpoint["files"].values()
    )


def test_evidence_contains_both_old_audit_error_directions():
    positive = load_fixture("cache13_positive.json")
    false_positive = load_fixture("cache15_false_positive.json")

    assert positive["executor_claims"]["old_audit_severity"] == "WARN"
    assert positive["expected"]["delivery_status"] == "PASS"
    assert false_positive["executor_claims"]["old_audit_severity"] == "OK"
    assert false_positive["expected"]["delivery_status"] == "FAIL"


@pytest.mark.parametrize("fixture_name", CASE_FILES)
def test_evidence_is_minimal_and_sanitized(fixture_name: str):
    fixture_path = FIXTURE_DIR / fixture_name
    raw = fixture_path.read_text(encoding="utf-8")
    fixture = json.loads(raw)

    assert fixture["schema_version"] == 1
    assert fixture["business_nodes"]
    assert set(fixture["business_nodes"]).isdisjoint(fixture["skipped_nodes"])
    assert fixture["l2a_capture"]["terminal"] in {
        "complete",
        "cancelled",
        "transport_failure",
    }
    assert not PRIVATE_PATTERN.search(raw)
    for forbidden_key in (
        "session_id",
        "user_prompt",
        "user_message",
        "tool_arguments",
        "thinking",
        "token",
    ):
        assert f'"{forbidden_key}"' not in raw.lower()


def test_l2b_absence_is_not_encoded_as_l2a_failure():
    partial = load_fixture("cache5_partial_stream.json")

    assert partial["l2b_final_present"] is False
    assert partial["l2a_capture"]["terminal"] == "transport_failure"
    assert partial["expected"]["delivery_status"] == "PARTIAL"


def test_skipped_node_is_separate_from_executed_delivery_obligation():
    fixture = load_fixture("cache8_skipped_missing.json")

    assert fixture["skipped_nodes"] == ["AnalyzeChange"]
    assert fixture["expected"]["skipped_nodes_are_exempt"] is True
    assert len(fixture["business_nodes"]) == 6
