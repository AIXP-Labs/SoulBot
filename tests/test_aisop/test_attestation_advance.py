"""Regression tests for flat Execute Engine attestation synchronization."""

from __future__ import annotations

import importlib.util
import hashlib
import json
from pathlib import Path

from tests.public_programs import public_program_path


ROOT = Path(__file__).resolve().parents[2]
TOOL_PATHS = (
    public_program_path("examples/simple/Soul_Agent/aiap/soulbot_aiap_creator_evolution_aiap")
    / "tool_dirs/attestation_advance.py",
    public_program_path("examples/simple/Soul_Agent/aiap/soulbot_aisp_creator_evolution_aiap")
    / "tool_dirs/attestation_advance.py",
    public_program_path("examples/simple/Soul_Agent/aiap/soulbot_ainp_creator_evolution_aiap")
    / "tool_dirs/attestation_advance.py",
    ROOT
    / "examples/simple/aiap_store/soulbot_aiap_creator_evolution_aiap"
    / "tool_dirs/attestation_advance.py",
    ROOT
    / "examples/simple/aiap_store/soulbot_aisp_creator_evolution_aiap"
    / "tool_dirs/attestation_advance.py",
    ROOT
    / "examples/simple/aiap_store/soulbot_ainp_creator_evolution_aiap"
    / "tool_dirs/attestation_advance.py",
)


def _load_tool():
    spec = importlib.util.spec_from_file_location("attestation_advance_test", TOOL_PATHS[0])
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_creator_attestation_tools_are_identical():
    expected = TOOL_PATHS[0].read_bytes()
    assert all(path.read_bytes() == expected for path in TOOL_PATHS[1:])


def test_flat_advance_synchronizes_and_verifies_all_current_fields(tmp_path):
    tool = _load_tool()
    baseline_path = tmp_path / "quality_baseline.json"
    baseline_path.write_text(
        json.dumps(
            {
                "version": "6.7.0",
                "governance_hash": "new-hash",
                "status": "implemented_regression_verified_not_rescored",
                "attestation_chain": {
                    "version": "6.6.0",
                    "governance_hash": "old-hash",
                    "weighted": 4.9,
                    "grade": "S",
                    "pipeline_run_id": "run-67",
                    "attestation_chain_length": 61,
                    "integrity_hash": "historic-integrity",
                    "finalized_at": "2026-07-22T00:00:00+00:00",
                },
                "attestation_chain_length": 61,
                "final_adjusted_reconciliation": {
                    "version": "6.6.0",
                    "governance_hash_current": "old-hash",
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    report = {}
    assert tool.advance(str(baseline_path), report) == 0
    updated = json.loads(baseline_path.read_text(encoding="utf-8"))
    chain = updated["attestation_chain"]
    reconciliation = updated["final_adjusted_reconciliation"]

    assert chain["version"] == "6.7.0"
    assert chain["governance_hash"] == "new-hash"
    assert chain["attestation_chain_length"] == 62
    assert updated["attestation_chain_length"] == 62
    assert reconciliation == {
        "version": "6.7.0",
        "governance_hash_current": "new-hash",
    }
    material = "6.7.0|new-hash|4.9|S|run-67|2026-07-22T00:00:00+00:00"
    integrity = hashlib.sha256(material.encode()).hexdigest()
    assert chain["integrity_hash"] == integrity
    assert chain["chain_integrity_hash"] == hashlib.sha256(
        f"{integrity}|historic-integrity".encode()
    ).hexdigest()
    assert report["flat_integrity_refreshed"] is True
    assert tool.verify(str(baseline_path), {}, readback=False) == 0

    reconciliation["governance_hash_current"] = "stale-hash"
    baseline_path.write_text(json.dumps(updated, indent=2), encoding="utf-8")
    stale_report = {}
    assert tool.verify(str(baseline_path), stale_report, readback=False) == 1
    assert "final reconciliation hash" in " ".join(stale_report["verify_failures"])


def test_flat_hash_refresh_does_not_invent_a_same_version_chain_hop(tmp_path):
    tool = _load_tool()
    baseline_path = tmp_path / "quality_baseline.json"
    baseline_path.write_text(
        json.dumps(
            {
                "version": "6.7.0",
                "governance_hash": "replacement-hash",
                "attestation_chain": {
                    "version": "6.7.0",
                    "governance_hash": "draft-hash",
                    "attestation_chain_length": 62,
                    "previous_chain": {
                        "version": "6.6.0",
                        "governance_hash": "prior-release-hash",
                    },
                },
                "attestation_chain_length": 62,
                "final_adjusted_reconciliation": {
                    "version": "6.7.0",
                    "governance_hash_current": "draft-hash",
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    report = {}
    assert tool.advance(str(baseline_path), report) == 0
    updated = json.loads(baseline_path.read_text(encoding="utf-8"))

    assert report["flat_hash_refreshed"] is True
    assert "flat_advanced" not in report
    assert updated["attestation_chain"]["attestation_chain_length"] == 62
    assert updated["attestation_chain_length"] == 62
    assert updated["attestation_chain"]["previous_chain"]["version"] == "6.6.0"
    assert updated["attestation_chain"]["governance_hash"] == "replacement-hash"
    assert (
        updated["final_adjusted_reconciliation"]["governance_hash_current"]
        == "replacement-hash"
    )
