from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
ENGINE_TOOLS = ROOT / "examples/simple/Soul_Agent/soulrun_aiap/python_tools"
sys.path.insert(0, str(ENGINE_TOOLS))

from engine_contracts import verify_governance_directory  # noqa: E402
from execute_engine_report import SOURCE_EXCLUDES, build_report, check_report  # noqa: E402


ENGINE_DIR = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
TEMPLATE_DIR = ROOT / "src/soulbot/templates/basic/soulrun_aiap"
ENGINE_FILES = (
    "main.aisop.json",
    "normal_engine.aisop.json",
    "node_engine.aisop.json",
    "agent_engine.aisop.json",
)


def _governed_program_dirs() -> list[Path]:
    roots = (
        ROOT / "examples/simple/Soul_Agent/aiap",
        ROOT / "examples/simple/aiap_store",
    )
    programs = {
        child
        for root in roots
        for child in root.iterdir()
        if child.is_dir()
        and any(child.glob("*.aisop.json"))
        and (child / "AIAP.md").is_file()
        and (child / "agent_card.json").is_file()
        and (child / "quality_baseline.json").is_file()
    }
    programs.update(
        {
            ENGINE_DIR,
            TEMPLATE_DIR,
        }
    )
    return sorted(programs, key=lambda path: str(path).casefold())


def test_all_bundled_governance_hashes_match_program_bytes():
    failures = []
    programs = _governed_program_dirs()

    for program in programs:
        result = verify_governance_directory(program, trace_id="ci-governance-audit")
        if result["status"] != "PASS":
            failures.append(
                {
                    "program": str(program.relative_to(ROOT)),
                    "computed_hash": result["computed_hash"],
                    "checks": result["checks"],
                }
            )

    assert len(programs) >= 10
    assert failures == []


def test_execute_engine_active_json_is_canonical_human_readable():
    paths = [
        path
        for path in ENGINE_DIR.rglob("*.json")
        if not SOURCE_EXCLUDES.intersection(path.relative_to(ENGINE_DIR).parts)
    ]

    assert len(paths) >= len(ENGINE_FILES)
    for path in paths:
        relative = path.relative_to(ENGINE_DIR)
        runtime_bytes = path.read_bytes()
        assert not runtime_bytes.startswith(b"\xef\xbb\xbf")
        assert b"\r" not in runtime_bytes
        runtime_text = runtime_bytes.decode("utf-8")
        expected_bytes = (
            json.dumps(
                json.loads(runtime_text),
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        ).encode("utf-8")

        assert runtime_bytes == expected_bytes
        assert len(runtime_text.splitlines()) > 1
        assert (TEMPLATE_DIR / relative).read_bytes() == runtime_bytes


def test_execute_engine_source_budget_excludes_all_json_formatting_whitespace():
    report = build_report(ENGINE_DIR, template_dir=TEMPLATE_DIR)
    expected_overhead = 0
    for path in ENGINE_DIR.rglob("*.json"):
        if SOURCE_EXCLUDES.intersection(path.relative_to(ENGINE_DIR).parts):
            continue
        raw = path.read_bytes()
        compact = json.dumps(
            json.loads(raw),
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        expected_overhead += len(raw) - len(compact)

    assert report.physical_source_bytes is not None
    assert report.physical_source_bytes - report.source_bytes == expected_overhead
    assert report.formatting_overhead_bytes == expected_overhead
    assert report.formatting_overhead_ratio == pytest.approx(
        expected_overhead / report.physical_source_bytes
    )
    assert check_report(report) == []


def test_engine_raw_counted_sources_are_lf_only():
    # cache/163 paid 3,505 B of carriage returns; a write_text default on
    # Windows re-poisoned ten tools with 22,049 CRLF lines before this pin.
    engine = Path(__file__).resolve().parents[2] / (
        "examples/simple/Soul_Agent/soulrun_aiap"
    )
    excluded = {".execution_cache", ".evolution_snapshot", ".version_history",
                "__pycache__", "history"}
    offenders = []
    for path in engine.rglob("*"):
        if not path.is_file() or path.suffix == ".json":
            continue
        if excluded.intersection(path.relative_to(engine).parts):
            continue
        if b"\r\n" in path.read_bytes():
            offenders.append(str(path.relative_to(engine)))
    assert offenders == []
