from __future__ import annotations

import gzip
import hashlib
import json
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
TEMPLATE = ROOT / "src/soulbot/templates/basic/soulrun_aiap"
REPORT_PATH = RUNTIME / "python_tools/execute_engine_report.py"
sys.path.insert(0, str(REPORT_PATH.parent))

from execute_engine_report import (  # noqa: E402
    DEFAULT_FIXED_RAW_REFERENCE_TOKENS,
    DEFAULT_MAX_FIXED_TOKENS,
    DEFAULT_MAX_NODE_KNOWN_LOAD_TOKENS,
    DEFAULT_MAX_NODE_SEMANTIC_TOKENS,
    DEFAULT_NODE_RAW_REFERENCE_TOKENS,
    DEFAULT_RELEASE_TARGET_PROMPT_SOURCE_BYTES,
    DEFAULT_RELEASE_TARGET_SOURCE_BYTES,
    DEFAULT_RELEASE_TARGET_TOOLING_SOURCE_BYTES,
    SOURCE_EXCLUDES,
    build_report,
    check_report,
    estimate_tokens,
    release_findings,
    warn_report,
)


def test_conservative_estimator_counts_ascii_and_non_ascii():
    assert estimate_tokens("abcdef") == 2
    assert estimate_tokens("abc人") == 2


def test_current_engine_meets_integrity_parity_and_budget_gates():
    report = build_report(RUNTIME, template_dir=TEMPLATE)

    assert report.runtime_template_mismatches == ()
    assert report.runtime_template_files == report.source_files
    assert check_report(report) == []


def test_json_formatting_does_not_consume_semantic_source_budget(tmp_path):
    runtime = _copy_runtime(tmp_path)
    metadata = runtime / "readable_metadata.json"
    payload = {"title": "human readable", "items": list(range(20))}
    metadata.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    compact_report = build_report(runtime)

    metadata.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    readable_report = build_report(runtime)

    assert readable_report.source_bytes == compact_report.source_bytes
    assert readable_report.physical_source_bytes > compact_report.physical_source_bytes
    assert readable_report.formatting_overhead_bytes > compact_report.formatting_overhead_bytes


def test_contract_bundle_budget_is_independent_of_json_indentation(tmp_path):
    runtime = _copy_runtime(tmp_path)
    contract = runtime / "runtime_contract.json"
    payload = json.loads(contract.read_text(encoding="utf-8"))
    contract.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    compact_report = build_report(runtime)

    contract.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    readable_report = build_report(runtime)

    for name in ("normal_same_context_engine", "node_orchestrator_engine"):
        compact_bundle = compact_report.bundles[name]
        readable_bundle = readable_report.bundles[name]
        assert readable_bundle.bytes == compact_bundle.bytes
        assert readable_bundle.tokens == compact_bundle.tokens
        assert readable_bundle.files == compact_bundle.files
        assert readable_bundle.raw_bytes > compact_bundle.raw_bytes
        assert readable_bundle.raw_tokens >= compact_bundle.raw_tokens
        assert readable_bundle.provider_injected_tokens is None


def test_active_json_is_parsed_strictly_for_semantic_budget(tmp_path):
    runtime = _copy_runtime(tmp_path)
    (runtime / "invalid.json").write_text('{"duplicate":1,"duplicate":2}', encoding="utf-8")

    try:
        build_report(runtime)
    except ValueError as exc:
        assert "duplicate" in str(exc).lower()
    else:
        raise AssertionError("duplicate-key JSON must fail closed")


def test_large_json_formatting_overhead_is_advisory(tmp_path):
    runtime = _copy_runtime(tmp_path)
    (runtime / "whitespace.json").write_text(
        "{\n" + (" " * 200_000) + '"value":true\n}',
        encoding="utf-8",
    )

    report = build_report(runtime)

    assert check_report(report) == []
    assert any("JSON formatting overhead" in item for item in warn_report(report))


def test_report_exposes_json_only_overhead_and_raw_bundle_advisories():
    report = build_report(RUNTIME, template_dir=TEMPLATE)

    assert report.active_json_physical_bytes > 0
    assert report.active_non_json_physical_bytes > 0
    assert report.json_formatting_overhead_ratio > report.formatting_overhead_ratio
    assert report.largest_json_overhead_file == "python_tools/schemas/_index.schema.json"
    assert report.largest_json_overhead_bytes > 0
    node = report.bundles["node_orchestrator_engine"]
    fixed = report.bundles["fixed_router_contract"]
    # The fixed bundle remains below its hard gate; the exact remaining margin
    # is reported as an operational warning instead of being a second gate.
    assert fixed.tokens < DEFAULT_MAX_FIXED_TOKENS
    assert DEFAULT_MAX_NODE_KNOWN_LOAD_TOKENS - node.known_loaded_engine_content_tokens >= 2_000
    assert node.tokens < node.known_loaded_engine_content_tokens < node.raw_tokens
    assert node.raw_tokens > DEFAULT_NODE_RAW_REFERENCE_TOKENS
    assert node.known_loaded_engine_content_tokens == 61084
    assert any(
        "fixed_router_contract raw-file estimate" in item
        and "provider_injected_tokens=UNVERIFIED" in item
        for item in warn_report(report)
    )
    assert any(
        "node_orchestrator_engine raw-file estimate" in item
        and "provider_injected_tokens=UNVERIFIED" in item
        for item in warn_report(report)
    )


def test_node_budget_channels_are_independent_and_provider_stays_unknown():
    report = build_report(RUNTIME)
    assert DEFAULT_MAX_NODE_SEMANTIC_TOKENS == 60_000
    # v6.20.0 human ruling: the advisory physical baseline moved independently.
    # v6.20.21 (doc 329 ruling): 49,300 -> 50,000 for the GATE CONTEXT total law.
    assert DEFAULT_NODE_RAW_REFERENCE_TOKENS == 50_000
    # Doc433 human ruling rebases known-load; minimum 2000-token headroom stays required.
    assert DEFAULT_MAX_NODE_KNOWN_LOAD_TOKENS == 64_000
    assert any(
        "node_orchestrator_engine tokens" in item
        for item in check_report(
            report,
            max_node_tokens=report.bundles["node_orchestrator_engine"].tokens - 1,
            max_node_known_load_tokens=99_999,
        )
    )
    assert any(
        "raw-file estimate" in item
        for item in warn_report(
            report,
            max_node_tokens=99_999,
            node_raw_reference_tokens=48_000,
        )
    )
    assert report.bundles["node_orchestrator_engine"].provider_injected_tokens is None


def test_known_load_is_a_hard_gate_independent_of_semantic_tokens():
    report = build_report(RUNTIME)
    node = report.bundles["node_orchestrator_engine"]
    bundles = dict(report.bundles)
    bundles["node_orchestrator_engine"] = replace(
        node,
        known_loaded_engine_content_tokens=DEFAULT_MAX_NODE_KNOWN_LOAD_TOKENS + 1,
    )
    findings = check_report(
        replace(report, bundles=bundles),
        max_node_tokens=99_999,
    )
    assert findings == [
        "node_orchestrator_engine known-loaded tokens "
        f"{DEFAULT_MAX_NODE_KNOWN_LOAD_TOKENS + 1} exceed "
        f"{DEFAULT_MAX_NODE_KNOWN_LOAD_TOKENS}"
    ]


def test_fixed_raw_reference_does_not_move_with_semantic_gate():
    report = build_report(RUNTIME)
    assert DEFAULT_FIXED_RAW_REFERENCE_TOKENS == 27_000
    assert DEFAULT_MAX_FIXED_TOKENS == 33_000
    warnings = warn_report(report, max_fixed_tokens=99_999)
    assert any(
        "fixed_router_contract raw-file estimate" in item and "27000 reference" in item
        for item in warnings
    )


def test_release_target_has_independent_boundary_semantics():
    report = build_report(RUNTIME)
    at_other_targets = replace(
        report,
        prompt_source_bytes=DEFAULT_RELEASE_TARGET_PROMPT_SOURCE_BYTES,
        tooling_source_bytes=DEFAULT_RELEASE_TARGET_TOOLING_SOURCE_BYTES,
    )
    assert release_findings(
        replace(at_other_targets, source_bytes=DEFAULT_RELEASE_TARGET_SOURCE_BYTES)
    ) == []
    assert (
        release_findings(
            replace(at_other_targets, source_bytes=DEFAULT_RELEASE_TARGET_SOURCE_BYTES - 1)
        )
        == []
    )
    assert release_findings(
        replace(at_other_targets, source_bytes=DEFAULT_RELEASE_TARGET_SOURCE_BYTES + 1)
    ) == [
        "release source bytes "
        f"{DEFAULT_RELEASE_TARGET_SOURCE_BYTES + 1} exceed {DEFAULT_RELEASE_TARGET_SOURCE_BYTES}"
    ]


def test_json_report_names_all_four_token_evidence_channels():
    result = subprocess.run(
        [sys.executable, str(REPORT_PATH), "--engine-dir", str(RUNTIME), "--json"],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    payload = json.loads(result.stdout)
    node = payload["bundles"]["node_orchestrator_engine"]
    # Doc434 records the current readings without claiming Provider tokens.
    assert node["semantic_bundle_tokens"] == 59008
    assert node["raw_file_estimate_tokens"] == 63350
    assert node["known_loaded_engine_content_tokens"] == 61084
    assert node["provider_injected_tokens"] is None


def test_report_detects_a_stale_support_contract_digest(tmp_path):
    runtime = _copy_runtime(tmp_path)
    contract = runtime / "render_contract.json"
    payload = json.loads(contract.read_text(encoding="utf-8"))
    payload["contract_version"] = "tampered"
    contract.write_text(json.dumps(payload), encoding="utf-8")

    report = build_report(runtime)

    assert any("stale digest for render_contract.json" in item for item in check_report(report))


def test_report_detects_an_unresolved_externalized_field_reference(tmp_path):
    runtime = _copy_runtime(tmp_path)
    _rewrite_assurance_evidence(
        runtime,
        lambda evidence: evidence["field_sources"]["normal"].__setitem__(
            "json_schema", "shared.missing"
        ),
    )

    report = build_report(runtime)

    assert any(
        "unresolved field source normal.json_schema" in item for item in check_report(report)
    )


def test_report_detects_a_tampered_assurance_evidence_bundle(tmp_path):
    runtime = _copy_runtime(tmp_path)
    manifest = json.loads((runtime / "assurance_manifest.json").read_text(encoding="utf-8"))
    bundle_path = runtime / manifest["evidence_bundle"]["path"]
    payload = bytearray(bundle_path.read_bytes())
    payload[-1] ^= 1
    bundle_path.write_bytes(payload)

    report = build_report(runtime)

    assert any("compressed digest mismatch" in item for item in check_report(report))


def test_report_rejects_placeholders_in_finalized_governance_carriers(tmp_path):
    runtime = _copy_runtime(tmp_path)
    quality_path = runtime / "quality_baseline.json"
    quality = json.loads(quality_path.read_text(encoding="utf-8"))
    quality["current_verification"]["full_non_live"] = "__TESTS__"
    quality_path.write_text(
        json.dumps(quality, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    agent_path = runtime / "agent_card.json"
    agent = json.loads(agent_path.read_text(encoding="utf-8"))
    agent["description"] = "__DESCRIPTION__"
    agent_path.write_text(
        json.dumps(agent, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    with (runtime / "AIAP.md").open("a", encoding="utf-8") as handle:
        handle.write("\n__BENCHMARK__\n")

    findings = check_report(build_report(runtime))

    assert any("quality_baseline.json$.current_verification.full_non_live" in item for item in findings)
    assert any("agent_card.json$.description" in item for item in findings)
    assert any("AIAP.md:" in item and "__BENCHMARK__" in item for item in findings)


def test_report_allows_placeholders_before_governance_is_finalized(tmp_path):
    runtime = _copy_runtime(tmp_path)
    quality_path = runtime / "quality_baseline.json"
    quality = json.loads(quality_path.read_text(encoding="utf-8"))
    quality["status"] = "draft"
    quality["current_verification"]["full_non_live"] = "__TESTS__"
    quality_path.write_text(
        json.dumps(quality, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    assert not any(
        "finalized governance placeholder" in item
        for item in check_report(build_report(runtime))
    )


def test_report_detects_a_tampered_canonical_history_reference(tmp_path):
    runtime = _copy_runtime(tmp_path)
    quality_path = runtime / "quality_baseline.json"
    quality = json.loads(quality_path.read_text(encoding="utf-8"))
    quality["version_history"][-1]["changes_ref"]["sha256"] = "0" * 64
    quality_path.write_text(
        json.dumps(quality, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    report = build_report(runtime)

    assert any("canonical change digest mismatch" in item for item in check_report(report))


def test_report_detects_a_stale_evolution_addendum_pointer(tmp_path):
    runtime = _copy_runtime(tmp_path)
    quality_path = runtime / "quality_baseline.json"
    quality = json.loads(quality_path.read_text(encoding="utf-8"))
    quality["evolution_history_addendum"]["archive_ref"] = (
        "history/evolution-history-addendum-v6.19.2.json.gz"
    )
    quality_path.write_text(
        json.dumps(quality, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    report = build_report(runtime)

    assert any("archive_ref must be" in item for item in check_report(report))


def test_report_detects_addendum_inventory_metadata_drift(tmp_path):
    runtime = _copy_runtime(tmp_path)
    quality_path = runtime / "quality_baseline.json"
    quality = json.loads(quality_path.read_text(encoding="utf-8"))
    quality["evolution_history_addendum"]["compressed_bytes"] += 1
    quality_path.write_text(
        json.dumps(quality, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    assert any("compressed_bytes differs" in item for item in check_report(build_report(runtime)))


def test_report_detects_addendum_payload_version_drift(tmp_path):
    runtime = _copy_runtime(tmp_path)
    _rewrite_addendum_archive(
        runtime,
        lambda payload: payload["evolution_history"][0].__setitem__("to_version", "0.0.0"),
    )

    assert any(
        "archive member 0 is not the current version" in item
        for item in check_report(build_report(runtime))
    )


def test_report_detects_addendum_archive_digest_drift(tmp_path):
    runtime = _copy_runtime(tmp_path)
    quality = json.loads((runtime / "quality_baseline.json").read_text(encoding="utf-8"))
    archive = runtime / quality["evolution_history_addendum"]["archive_ref"]
    archive.write_bytes(archive.read_bytes() + b"tampered")

    assert any("archive digest mismatch" in item for item in check_report(build_report(runtime)))


def test_report_detects_registered_but_invalid_addendum_gzip(tmp_path):
    runtime = _copy_runtime(tmp_path)
    _replace_addendum_bytes(runtime, b"not-gzip")

    assert any(
        "cannot read archive payload" in item for item in check_report(build_report(runtime))
    )


def test_report_detects_an_unregistered_history_archive(tmp_path):
    runtime = _copy_runtime(tmp_path)
    rogue = runtime / "history/unregistered-evidence.json.gz"
    rogue.write_bytes(gzip.compress(b"{}", mtime=0))

    report = build_report(runtime)

    assert any(
        "history inventory: unregistered archive history/unregistered-evidence.json.gz" in item
        for item in check_report(report)
    )


def _copy_runtime(tmp_path: Path) -> Path:
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    for source in RUNTIME.rglob("*"):
        if not source.is_file() or any(
            part in SOURCE_EXCLUDES - {"history", ".version_history", ".evolution_snapshot"}
            for part in source.relative_to(RUNTIME).parts
        ):
            continue
        target = runtime / source.relative_to(RUNTIME)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
    return runtime


def _rewrite_assurance_evidence(runtime: Path, mutate: Callable[[dict[str, object]], None]) -> None:
    manifest_path = runtime / "assurance_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    descriptor = manifest["evidence_bundle"]
    bundle_path = runtime / descriptor["path"]
    evidence = json.loads(gzip.decompress(bundle_path.read_bytes()))
    mutate(evidence)
    raw = json.dumps(evidence, ensure_ascii=False, separators=(",", ":")).encode()
    compressed = gzip.compress(raw, compresslevel=9, mtime=0)
    bundle_path.write_bytes(compressed)
    descriptor.update(
        {
            "compressed_bytes": len(compressed),
            "sha256": hashlib.sha256(compressed).hexdigest(),
            "uncompressed_bytes": len(raw),
            "uncompressed_sha256": hashlib.sha256(raw).hexdigest(),
        }
    )
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    for name in (
        "main.aisop.json",
        "normal_engine.aisop.json",
        "node_engine.aisop.json",
        "agent_engine.aisop.json",
    ):
        path = runtime / name
        engine = json.loads(path.read_text(encoding="utf-8"))
        engine[0]["content"]["assurance_manifest_spec"]["sha256"] = digest
        path.write_text(
            json.dumps(engine, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )


def _rewrite_addendum_archive(
    runtime: Path,
    mutate: Callable[[dict[str, object]], None],
) -> None:
    quality = json.loads((runtime / "quality_baseline.json").read_text(encoding="utf-8"))
    archive = runtime / quality["evolution_history_addendum"]["archive_ref"]
    payload = json.loads(gzip.decompress(archive.read_bytes()))
    mutate(payload)
    _replace_addendum_bytes(
        runtime,
        gzip.compress(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(), mtime=0
        ),
    )


def _replace_addendum_bytes(runtime: Path, raw: bytes) -> None:
    quality = json.loads((runtime / "quality_baseline.json").read_text(encoding="utf-8"))
    relative = quality["evolution_history_addendum"]["archive_ref"]
    archive = runtime / relative
    archive.write_bytes(raw)

    def update(evidence: dict[str, object]) -> None:
        item = next(entry for entry in evidence["history_archives"] if entry["path"] == relative)
        item["compressed_bytes"] = len(raw)
        item["sha256"] = hashlib.sha256(raw).hexdigest()

    _rewrite_assurance_evidence(runtime, update)


def test_ledger_integrity_flags_inplace_tamper_and_silent_eviction(tmp_path):
    # doc 256 rank 11 / doc 260 item 6: entries shared with the newest snapshot
    # baseline must be byte-identical; evicted evolution entries must survive
    # verbatim in the rolling archive.
    import gzip as _gzip
    import json as _json

    eng = tmp_path / "engine"
    snap = eng / ".evolution_snapshot" / "v6.19.90"
    snap.mkdir(parents=True)
    (eng / "history").mkdir()

    archived_entry = {"to_version": "6.19.88", "changes": "old", "date": "2026-08-01"}
    baseline = {
        "evolution_history": [
            archived_entry,
            {"to_version": "6.19.89", "changes": "kept", "date": "2026-08-02"},
        ],
        "version_history": [{"version": "6.19.89", "status": "finalized"}],
    }
    (snap / "quality_baseline.json").write_text(_json.dumps(baseline), encoding="utf-8")

    current = {
        "evolution_history": [
            {"to_version": "6.19.89", "changes": "TAMPERED", "date": "2026-08-02"},
            {"to_version": "6.19.90", "changes": "new", "date": "2026-08-03"},
        ],
        "version_history": [{"version": "6.19.89", "status": "finalized"}],
        "evolution_history_rolling_archive": {"archive_ref": "history/roll.json.gz"},
    }
    (eng / "quality_baseline.json").write_text(_json.dumps(current), encoding="utf-8")
    (eng / "history" / "roll.json.gz").write_bytes(
        _gzip.compress(_json.dumps({"evolution_history": []}).encode("utf-8"))
    )

    import execute_engine_report as engine_report

    findings = engine_report._ledger_integrity_findings(eng)

    assert any("6.19.89 differs" in item for item in findings), findings
    assert any(
        "6.19.88" in item and "evicted" in item for item in findings
    ), findings

    # clean shape: identical entries + archived eviction -> no findings
    current["evolution_history"][0] = dict(baseline["evolution_history"][1])
    (eng / "quality_baseline.json").write_text(_json.dumps(current), encoding="utf-8")
    (eng / "history" / "roll.json.gz").write_bytes(
        _gzip.compress(_json.dumps({"evolution_history": [archived_entry]}).encode("utf-8"))
    )
    assert engine_report._ledger_integrity_findings(eng) == []
