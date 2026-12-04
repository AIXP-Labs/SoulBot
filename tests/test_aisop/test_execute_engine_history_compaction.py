"""Regression cover for the v6.16.0 MC-S4C compatible evolution-history compaction.

The human ruling (MC-S4C-2..6) rejected pointerisation: quality_baseline.json must keep ten
ACTIVE evolution_history records with their core fields, a compact but present ``verification``
object, and a non-empty searchable ``changes`` string, while the full pre-compaction records and
their detailed verification evidence live in a deterministically gzipped archive under history/.
These tests pin every consumer contract that compaction could silently break.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
TEMPLATE = ROOT / "src/soulbot/templates/basic/soulrun_aiap"
ARCHIVE_RELATIVE = "history/evolution-history-full-v6.16.0.json.gz"

REQUIRED_RECORD_FIELDS = (
    "from_version",
    "to_version",
    "date",
    "bump_type",
    "evolution_type",
    "accepted_items",
    "changes",
    "score_scope",
    "score_promotion",
    "regression_flags",
    "governance_hash",
    "verification",
)
PERMITTED_VERIFICATION_KEYS = {"status", "summary", "archive_ref", "archive_member", "sha256"}

# Correlation identifiers: versions, defect ids, cache ids, ratios, magnitudes, module files,
# SCREAMING_CASE protocol tokens and snake_case field/tool names.
IDENTIFIER_PATTERNS = (
    r"v?\d+\.\d+\.\d+",
    r"\bF\d{1,3}\b",
    r"[Cc]aches?\s?\d+(?:/\d+)?",
    r"\b\d+/\d+\b",
    r"\b\d{3,}(?:ms|s|B)?\b",
    r"\b[A-Za-z_][A-Za-z0-9_]*\.(?:py|json)\b",
    r"\b[A-Z][A-Z0-9_]{3,}\b",
    r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+){1,}\b",
)


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _deterministic_gzip(payload: bytes) -> bytes:
    """Mirror python_tools/assurance_evidence.deterministic_gzip (QD-GZIP-1)."""
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", compresslevel=9, mtime=0) as stream:
        stream.write(payload)
    return buffer.getvalue()


def _identifiers(text: str) -> set[str]:
    found: set[str] = set()
    for pattern in IDENTIFIER_PATTERNS:
        found.update(match.strip() for match in re.findall(pattern, text))
    return found


def _normalise(token: str) -> str:
    return re.sub(r"\s+", "", token).lower().lstrip("v")


def _archived_record(record: dict) -> dict:
    verification = record["verification"]
    archive_path = ENGINE / verification["archive_ref"]
    payload = json.loads(gzip.decompress(archive_path.read_bytes()).decode("utf-8"))
    member = verification["archive_member"]
    match = re.fullmatch(r"#/evolution_history/(\d+)/verification", member)
    assert match, member
    source = payload["evolution_history"][int(match.group(1))]
    assert source["to_version"] == record["to_version"]
    return source


@pytest.fixture(scope="module")
def quality() -> dict:
    return json.loads((ENGINE / "quality_baseline.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def archive_bytes() -> bytes:
    return (ENGINE / ARCHIVE_RELATIVE).read_bytes()


@pytest.fixture(scope="module")
def archive(archive_bytes: bytes) -> dict:
    return json.loads(gzip.decompress(archive_bytes).decode("utf-8"))


def test_evolution_history_archive_is_deterministic(archive_bytes: bytes, archive: dict):
    payload = _canonical(archive).encode("utf-8")

    rebuilt = _deterministic_gzip(payload)
    rebuilt_again = _deterministic_gzip(payload)

    assert rebuilt == rebuilt_again, "GzipFile(mtime=0) must be stable in one runtime"
    assert gzip.decompress(archive_bytes) == payload
    assert archive_bytes[0:2] == b"\x1f\x8b"
    assert archive_bytes[4:8] == b"\x00\x00\x00\x00", "MTIME field must be zero"
    assert archive_bytes[9] == 255, "OS byte must be the fixed 255, not the host id"

    # Negative control: gzip.compress delegates to zlib on CPython 3.11/3.12 (gh-112346) and
    # stamps the host OS byte. Where that happens the digest differs, which is exactly why
    # MC-S4C-5's "fixed OS byte" can only be satisfied by the GzipFile form.
    control = gzip.compress(payload, mtime=0)
    if control[9] != 255:
        assert hashlib.sha256(control).hexdigest() != hashlib.sha256(archive_bytes).hexdigest()

    assert (TEMPLATE / ARCHIVE_RELATIVE).read_bytes() == archive_bytes


def test_evolution_history_archive_round_trip(quality: dict, archive_bytes: bytes, archive: dict):
    decoded = json.loads(gzip.decompress(archive_bytes).decode("utf-8"))
    archived = decoded["evolution_history"]

    assert len(archived) == decoded["record_count"] == 10
    assert decoded["record_range"]["first_to_version"] == "6.14.15"
    assert decoded["record_range"]["last_to_version"] == "6.14.24"
    for index, record in enumerate(archived):
        assert record == archive["evolution_history"][index], f"entry {index} is not identical"
    assert _sha256_text(_canonical(archived)) == decoded["pre_compaction_canonical_sha256"]

    compaction = quality["evolution_history_compaction"]
    assert compaction["archive"] == ARCHIVE_RELATIVE
    assert compaction["records"] == 10
    assert (
        compaction["pre_compaction_canonical_sha256"]
        == (decoded["pre_compaction_canonical_sha256"])
    )
    assert compaction["sha256"] == hashlib.sha256(archive_bytes).hexdigest()

    # Every archived record still carries the full narration and full verification evidence.
    for record in archived:
        assert len(record["verification"]) > len(PERMITTED_VERIFICATION_KEYS)
        assert len(record["changes"]) > 400


def test_active_evolution_history_window_is_ten(quality: dict):
    assert isinstance(quality["evolution_history"], list)
    assert isinstance(quality["version_history"], list)
    assert len(quality["evolution_history"]) == 10
    assert len(quality["version_history"]) == 10
    assert [item["to_version"] for item in quality["evolution_history"]] == [
        "6.21.17",
        "6.21.18",
        "6.21.19",
        "6.21.20",
        "6.21.21",
        "6.21.22",
        "6.22.0",
        "6.23.0",
        "6.24.0",
        "6.25.0",
    ]


def test_active_record_required_fields(quality: dict):
    for index, record in enumerate(quality["evolution_history"]):
        missing = [field for field in REQUIRED_RECORD_FIELDS if field not in record]
        assert not missing, f"record {index} dropped {missing}"

        verification = record["verification"]
        assert isinstance(verification, dict)
        assert set(verification) == PERMITTED_VERIFICATION_KEYS
        assert verification["status"].strip()
        assert verification["summary"].strip(), "the condensed summary must not be empty"
        assert (ENGINE / verification["archive_ref"]).is_file()

        source = _archived_record(record)
        assert verification["sha256"] == _sha256_text(_canonical(source["verification"]))
        assert record["accepted_items"] == source["accepted_items"]
        assert isinstance(record["accepted_items"], list) and record["accepted_items"]


def test_changes_remains_searchable(quality: dict):
    for record in quality["evolution_history"]:
        active = record["changes"]
        assert isinstance(active, str)
        assert active.strip(), "an empty changes silently produces an empty experience record"

        original = _archived_record(record)["changes"]
        normalised = _normalise(active)
        dropped = sorted(
            token
            for token in {_normalise(item) for item in _identifiers(original)}
            if token not in normalised
        )
        assert not dropped, f"{record['to_version']} dropped correlation identifiers: {dropped}"

        window = active[:400]
        assert record["from_version"] in window
        assert record["to_version"] in window
        assert len(_identifiers(window)) >= 5, "the review window must stay keyword dense"


def test_cross_program_scanner_contract(quality: dict):
    """Replicate the Creator Research1 step2 scan shape against the live baseline."""
    keywords = ["resume", "governance", "archive", "compress", "budget", "token"]

    history = quality.get("evolution_history")
    assert isinstance(history, list), "a non-list silently degrades the scan to empty"

    experiences = []
    for entry in history[:50]:
        blob = json.dumps(entry, ensure_ascii=False).lower()
        matched = [keyword for keyword in keywords if keyword in blob]
        if not matched:
            continue
        experiences.append(
            {
                "to_version": entry.get("to_version"),
                "matched": matched,
                "changes": (entry.get("changes") or entry.get("summary") or "")[:400],
                "outcome_fields": {
                    field: entry.get(field)
                    for field in ("regression_flags", "score_promotion", "score_scope")
                    if field in entry
                },
            }
        )

    assert experiences, "no cross-program experience could be retrieved"
    for experience in experiences:
        assert experience["changes"], "the 400-character presentation window is empty"
        assert len(experience["changes"]) >= 200
        assert experience["outcome_fields"], "outcome signal fields were dropped"


def test_changes_ref_digests_match(quality: dict):
    """Independent replay of execute_engine_report._history_findings CB-1..CB-7."""
    evolution_history = quality.get("evolution_history")
    version_history = quality.get("version_history")
    assert isinstance(evolution_history, list) and isinstance(version_history, list)

    checked = 0
    for index, item in enumerate(version_history):
        assert isinstance(item, dict)
        assert "changes_ref" in item, f"version_history[{index}] silently skips the digest check"
        reference = item["changes_ref"]
        assert isinstance(reference, dict)
        assert reference.get("collection") == "evolution_history"
        assert reference.get("field") == "changes"
        match = reference.get("match")
        assert isinstance(match, dict) and set(match) == {"to_version"}

        matches = [
            candidate
            for candidate in evolution_history
            if isinstance(candidate, dict) and candidate.get("to_version") == match["to_version"]
        ]
        assert len(matches) == 1
        assert isinstance(matches[0].get("changes"), str)
        assert reference.get("sha256") == _sha256_text(matches[0]["changes"])
        checked += 1

    assert checked == 10


def test_agent_card_is_deterministically_human_readable():
    raw = (ENGINE / "agent_card.json").read_bytes()
    parsed = json.loads(raw.decode("utf-8"))

    readable = json.dumps(parsed, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"

    assert raw == readable, "agent_card.json is not deterministic indent=2 JSON"
    assert json.loads(readable.decode("utf-8")) == parsed
    assert list(json.loads(readable.decode("utf-8"))) == list(parsed)
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in raw
    assert raw.endswith(b"}\n") and not raw.endswith(b"}\n\n")
    assert (TEMPLATE / "agent_card.json").read_bytes() == raw
