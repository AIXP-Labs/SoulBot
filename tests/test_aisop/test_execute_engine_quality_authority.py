"""Regression cover for the v6.16.0 quality-authority reconciliation and field-level compaction.

The turn-117 human ruling forbade whole-key pointerisation of the four quality keys and required
one single authoritative current score across every active declaration. Before the fix the engine
shipped two contradictory current scores (4.581 in ``quality_baseline.weighted_score`` /
``dim_scores.weighted`` versus the inherited 4.949 in ``three_dim_test``, ``AIAP.md`` and
``agent_card.json``), which is exactly the MF30 Score Consistency violation. These tests pin both
halves: the single-value invariant, and the structural contract that the authorized field-level
compression must never weaken.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
ARCHIVE_RELATIVE = "history/quality-fields-full-v6.17.0.json.gz"

AUTHORITATIVE_SCORE = 4.6303
INHERITED_SCORE = 4.949

#: Fields that may still carry the inherited 4.949 because they are explicitly historical.
HISTORICAL_SCORE_FIELDS = frozenset(
    {
        "previous_version_score",
        "historical_baseline_score",
        "inherited_whole_program_score",
        "whole_program_weighted_preserved",
        "inherited_historical_score",
    }
)


@pytest.fixture(scope="module")
def quality() -> dict:
    return json.loads((ENGINE / "quality_baseline.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def card() -> dict:
    return json.loads((ENGINE / "agent_card.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def aiap_md_weighted_score() -> str:
    text = (ENGINE / "AIAP.md").read_text(encoding="utf-8")
    found = re.findall(r'^\s*weighted_score:\s*"([0-9.]+)"\s*$', text, flags=re.MULTILINE)
    assert len(found) == 1, f"AIAP.md must declare exactly one quality.weighted_score, found {found}"
    return found[0]


# ------------------------------------------------------------------ single authoritative score


def test_every_current_score_declaration_is_the_same_value(quality, card, aiap_md_weighted_score):
    """The seven active declarations the ruling enumerated must agree exactly."""
    declared = {
        "quality_baseline.weighted_score": float(quality["weighted_score"]),
        "quality_baseline.dim_scores.weighted": float(quality["dim_scores"]["weighted"]),
        "quality_baseline.three_dim_test.weighted_score": float(
            quality["three_dim_test"]["weighted_score"]
        ),
        "quality_baseline.three_dim_test.weighted": float(quality["three_dim_test"]["weighted"]),
        "AIAP.md quality.weighted_score": float(aiap_md_weighted_score),
        "agent_card.quality_summary.three_dim_test_weighted": float(
            card["quality_summary"]["three_dim_test_weighted"]
        ),
        "agent_card.quality_summary.final_adjusted_score": float(
            card["quality_summary"]["final_adjusted_score"]
        ),
    }
    assert set(declared.values()) == {AUTHORITATIVE_SCORE}, declared


def test_mf30_score_consistency(quality, aiap_md_weighted_score):
    """MF30: AIAP.md.quality.weighted_score == quality_baseline.three_dim_test.weighted_score."""
    assert float(aiap_md_weighted_score) == float(quality["three_dim_test"]["weighted_score"])


def test_inherited_score_survives_only_in_explicitly_historical_fields(quality, card):
    """4.949 may be preserved, but never as a current-authority declaration."""
    offenders: list[str] = []

    def walk(node, path: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                walk(value, f"{path}.{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{path}[{index}]")
        elif isinstance(node, (int, float)) and not isinstance(node, bool):
            if float(node) == INHERITED_SCORE and path.rsplit(".", 1)[-1] not in HISTORICAL_SCORE_FIELDS:
                offenders.append(path)

    walk(quality["three_dim_test"], "three_dim_test")
    walk(quality["dim_scores"], "dim_scores")
    walk(card["quality_summary"], "agent_card.quality_summary")
    assert offenders == [], offenders
    # and the historical value must still be reachable, not silently erased
    assert float(quality["three_dim_test"]["previous_version_score"]) == INHERITED_SCORE
    assert float(card["quality_summary"]["inherited_historical_score"]) == INHERITED_SCORE


def test_score_basis_is_declared_not_silently_promoted(quality):
    three_dim = quality["three_dim_test"]
    assert three_dim["scoring_agent_independence"] == "NOT_SATISFIED"
    assert three_dim["score_scope"] == "whole_program"
    assert "basis_comparability" in three_dim and three_dim["basis_comparability"].strip()


# ------------------------------------------------------------------ structural contract


def test_quality_debt_is_a_readable_structured_array(quality):
    debt = quality["quality_debt"]
    assert isinstance(debt, list) and len(debt) >= 6
    debt_ids = [item["id"] for item in debt]
    assert len(debt_ids) == len(set(debt_ids))
    assert "QD-ENTRY-MAIN-ONLY-LIVE-1" in debt_ids
    assert all(
        item["status"] not in {"CLOSED", "RESOLVED", "RESOLVED_IN_6.16.0"}
        for item in debt
    )
    for item in debt:
        assert isinstance(item, dict)
        for field in ("id", "severity", "status", "title", "owner", "recorded_in", "detail"):
            assert isinstance(item.get(field), str) and item[field].strip(), (item.get("id"), field)
        if item["id"] == "QD-ENTRY-MAIN-ONLY-LIVE-1":
            assert item["evidence_ref"] == "doc347#web-live-cache-270"
        else:
            assert item["evidence_ref"].startswith("QFA#quality_debt/")


def test_resolved_quality_debts_keep_machine_readable_status_history(quality):
    debt = {item["id"]: item for item in quality["quality_debt"]}
    assert debt["QD-ADV-2"]["status"] == "RESOLVED_EXTERNAL"
    assert debt["QD-ADV-2"]["resolved_in_external_version"] == "2.51.1"
    assert debt["QD-RESUME-1"]["status"] == "RESOLVED_IN_VERSION"
    assert debt["QD-RESUME-1"]["resolved_in_version"] == "6.19.42"
    for debt_id in ("QD-TEST-1", "QD-VH-1", "C11-NEW", "GAP-PA-AGENT-CARD-REQUIRED-FIELDS"):
        assert debt[debt_id]["status"] not in {"RESOLVED_EXTERNAL", "RESOLVED_IN_VERSION"}
        assert debt[debt_id]["last_verified_version"] == "6.20.24"


def test_dim_scores_keeps_every_numeric_sub_score_inline(quality):
    dim = quality["dim_scores"]
    assert isinstance(dim, dict)
    for prefix, count in (("C", 7), ("I", 13), ("D", 10)):
        block = dim[prefix]
        assert isinstance(block, dict) and len(block) == count
        assert list(block) == [f"{prefix}{i}" for i in range(1, count + 1)]
        for code, entry in block.items():
            assert isinstance(entry["score"], (int, float)), code
            assert 0 < float(entry["score"]) <= 5, code
            assert isinstance(entry["evidence"], str) and entry["evidence"].strip(), code


def test_mf_checks_ledger_keeps_all_records_and_statistics(quality):
    ledger = quality["mf_checks_ledger"]
    assert isinstance(ledger, dict)
    records = ledger["records"]
    assert isinstance(records, list) and len(records) == 18
    for record in records:
        for field in ("module", "function", "node", "declared_steps", "assert_gate_present"):
            assert field in record, (record.get("node"), field)
        if not record["assert_gate_present"]:
            # an exemption must carry a stable machine-readable reason code
            assert re.fullmatch(r"[A-Z0-9_]+", record["exemption_code"]), record["node"]
            assert isinstance(record["exemption_criterion"], str)
    for field in (
        "check",
        "measured_at",
        "target_functions",
        "assert_gated_at_step1",
        "coverage",
        "exempted_functions",
    ):
        assert field in ledger, field


def test_three_dim_test_is_the_authoritative_active_object(quality):
    three_dim = quality["three_dim_test"]
    assert isinstance(three_dim, dict)
    for field in ("weighted_score", "weighted", "grade", "score_scope", "weighted_method"):
        assert field in three_dim, field
    for dimension in ("cognitive", "intrinsic", "detail"):
        assert isinstance(three_dim[dimension]["avg"], (int, float)), dimension
    # the stale v5.43.0 / v5.45.0 narration must no longer sit in the active object
    blob = json.dumps(three_dim, ensure_ascii=False)
    assert "v5.43.0" not in blob and "v5.45.0" not in blob


def test_no_quality_key_was_replaced_by_a_pointer_object(quality):
    """The ruling forbids whole-key pointerisation of the four quality keys."""
    assert isinstance(quality["quality_debt"], list)
    for key in ("dim_scores", "mf_checks_ledger", "three_dim_test"):
        value = quality[key]
        assert isinstance(value, dict)
        assert set(value) - {"evidence_ref"}, key
        assert "archive_ref" not in value, key


def test_creator_research_reads_scores_without_decompression(quality):
    """Creator Research1 experience retrieval must resolve scores straight from the active JSON."""
    assert float(quality["three_dim_test"]["weighted_score"]) == AUTHORITATIVE_SCORE
    assert float(quality["dim_scores"]["C_avg"]) > 0
    assert float(quality["dim_scores"]["I_avg"]) > 0
    assert float(quality["dim_scores"]["D_avg"]) > 0
    scores = [
        entry["score"]
        for prefix in ("C", "I", "D")
        for entry in quality["dim_scores"][prefix].values()
    ]
    assert len(scores) == 30 and all(isinstance(s, (int, float)) for s in scores)


# ------------------------------------------------------------------ archive integrity


def test_compressed_prose_is_archived_deterministically_and_restorable(quality):
    descriptor = quality["quality_fields_archive"]
    archive = ENGINE / descriptor["archive_ref"]
    assert archive.is_file()

    raw = archive.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == descriptor["compressed_sha256"]
    assert len(raw) == descriptor["compressed_bytes"]
    assert raw[4:8] == b"\x00\x00\x00\x00", "gzip mtime must be zeroed for determinism"
    assert raw[9] == 255, "gzip OS byte must be fixed at 255 for determinism"

    payload = gzip.decompress(raw)
    assert hashlib.sha256(payload).hexdigest() == descriptor["uncompressed_sha256"]
    assert len(payload) == descriptor["uncompressed_bytes"]

    restored = json.loads(payload.decode("utf-8"))
    originals = restored["originals"]
    assert len(originals) == descriptor["keys_archived_count"]
    # every compressed active key must be restorable in full from the archive
    for key in ("three_dim_test", "dim_scores", "mf_checks_ledger", "quality_debt"):
        assert key in originals, key
    active_ids = {item["id"] for item in quality["quality_debt"]}
    resolved_descriptor = quality["resolved_debt_archive"]
    resolved_payload = json.loads(
        gzip.decompress((ENGINE / resolved_descriptor["path"]).read_bytes()).decode("utf-8")
    )
    resolved_ids = {item["id"] for item in resolved_payload["resolved_quality_debt"]}
    archived_ids = {item["id"] for item in originals["quality_debt"]}
    assert active_ids.isdisjoint(resolved_ids)
    archived_active_ids = {
        item["id"]
        for item in quality["quality_debt"]
        if item["evidence_ref"].startswith("QFA#quality_debt/")
    }
    assert archived_active_ids | resolved_ids == archived_ids
    assert active_ids - archived_active_ids == {"QD-ENTRY-MAIN-ONLY-LIVE-1"}
    assert all(len(item["detail"]) >= 40 for item in originals["quality_debt"])


def test_v6_19_active_projection_archive_is_deterministic_and_restorable(quality):
    descriptor = quality["active_projection_archive"]
    archive = ENGINE / descriptor["archive_ref"]
    compressed = archive.read_bytes()
    plain = gzip.decompress(compressed)

    assert hashlib.sha256(compressed).hexdigest() == descriptor["compressed_sha256"]
    assert hashlib.sha256(plain).hexdigest() == descriptor["uncompressed_sha256"]
    assert compressed[4:8] == b"\x00\x00\x00\x00" and compressed[9] == 255
    payload = json.loads(plain.decode("utf-8"))
    assert set(descriptor["keys_archived"]) == set(payload["originals"])
    assert payload["originals"]["version_history"][0]["version"] == "6.14.22"
    assert payload["originals"]["mf_checks_ledger"]["records"]
    assert payload["originals"]["dim_scores"]["C"]["C1"]["evidence"]


def test_every_evidence_ref_resolves_into_the_archive(quality):
    payload = gzip.decompress((ENGINE / ARCHIVE_RELATIVE).read_bytes())
    originals = json.loads(payload.decode("utf-8"))["originals"]

    def resolve(ref: str):
        assert ref.startswith("QFA#"), ref
        node = originals
        for part in ref[len("QFA#") :].split("/"):
            node = node[int(part)] if isinstance(node, list) else node[part]
        return node

    refs = re.findall(r'"evidence_ref":\s*"(QFA#[^"]+)"', json.dumps(quality, ensure_ascii=False))
    assert refs, "field-level compaction must declare evidence_ref pointers"
    for ref in refs:
        assert resolve(ref) is not None, ref


def test_evolution_history_window_is_held_at_its_measured_ceiling(quality):
    """Ruling item 5: ten active records, no growth beyond the measured 18,595 B."""
    history = quality["evolution_history"]
    assert isinstance(history, list) and len(history) == 10
    measured = len(json.dumps(history, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    assert measured <= 18_595, measured
    for record in history:
        assert isinstance(record.get("changes"), str) and record["changes"].strip()
        assert isinstance(record.get("accepted_items"), list) and record["accepted_items"]
        assert isinstance(record.get("verification"), dict) and record["verification"]
