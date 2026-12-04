from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
TOOL_DIR = ENGINE / "python_tools"
sys.path.insert(0, str(TOOL_DIR))

from assurance_evidence import (  # noqa: E402
    load_assurance_evidence,
    pack_expanded_manifest,
    resolve_assurance_section,
)


def test_current_bundle_verifies_and_resolves_selectively():
    contract = json.loads((ENGINE / "runtime_contract.json").read_text(encoding="utf-8"))
    engine_version = contract["engine_version"]
    loaded = load_assurance_evidence(ENGINE)

    assert loaded.manifest["engine_version"] == engine_version
    assert loaded.evidence["engine_version"] == engine_version
    assert "observability" in resolve_assurance_section(loaded, "modules.main")
    assert isinstance(resolve_assurance_section(loaded, "history_archives"), list)


def test_reference_cannot_escape_the_declared_bundle(tmp_path):
    engine = _copy_assurance_files(tmp_path)
    manifest_path = engine / "assurance_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["modules"]["main"]["$ref"] = "other.json.gz#/modules/main"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    loaded = load_assurance_evidence(engine)
    with pytest.raises(ValueError, match="untrusted bundle"):
        resolve_assurance_section(loaded, "modules.main")


def test_pack_round_trip_keeps_full_evidence_and_compact_index(tmp_path):
    source = load_assurance_evidence(ENGINE)
    previous_bundle = source.manifest["evidence_bundle"]["path"]
    engine = tmp_path / "engine"
    engine.mkdir()
    (engine / previous_bundle).parent.mkdir(parents=True)
    (engine / "assurance_manifest.json").write_bytes(source.manifest_path.read_bytes())
    (engine / previous_bundle).write_bytes(source.bundle_path.read_bytes())
    expanded_path = tmp_path / "expanded.json"
    expanded_path.write_text(
        json.dumps(
            {
                "manifest_id": source.manifest["manifest_id"],
                "authority": source.manifest["authority"],
                "shared": source.evidence["shared"],
                "modules": source.evidence["modules"],
                "field_sources": source.evidence["field_sources"],
                "history_archives": source.evidence["history_archives"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    loaded = pack_expanded_manifest(
        engine,
        expanded_path,
        engine_version="6.14.16",
        manifest_version="1.4.0",
    )

    assert loaded.manifest_path.stat().st_size < 5_000
    manifest_bytes = loaded.manifest_path.read_bytes()
    assert manifest_bytes == (
        json.dumps(loaded.manifest, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")
    assert b"\r" not in manifest_bytes
    assert previous_bundle in {
        item["path"]
        for item in resolve_assurance_section(loaded, "history_archives")
        if isinstance(item, dict) and item.get("availability") == "available"
    }
    assert resolve_assurance_section(loaded, "modules.agent") == source.evidence["modules"]["agent"]


def _copy_assurance_files(tmp_path: Path) -> Path:
    engine = tmp_path / "engine"
    bundle_relative = load_assurance_evidence(ENGINE).manifest["evidence_bundle"]["path"]
    for relative in ("assurance_manifest.json", bundle_relative):
        source = ENGINE / relative
        target = engine / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
    return engine
