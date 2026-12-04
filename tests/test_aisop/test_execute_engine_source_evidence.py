"""Execute Engine source-evidence audit regressions."""

from __future__ import annotations

import importlib.util
import hashlib
import json
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
TOOLS = (
    ROOT
    / "examples/simple/Soul_Agent/soulrun_aiap/python_tools"
)
sys.path.insert(0, str(TOOLS))


def load_tool():
    spec = importlib.util.spec_from_file_location(
        "source_evidence_audit_test",
        TOOLS / "source_evidence_audit.py",
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_fixture(tmp_path: Path, output: str) -> tuple[Path, Path]:
    package = tmp_path / "package"
    cache = tmp_path / "cache"
    package.mkdir()
    cache.mkdir()
    entry = package / "main.aisop.json"
    entry.write_text(
        json.dumps(
            [
                {"role": "system", "content": {}},
                {
                    "role": "user",
                    "content": {
                        "functions": {
                            "GenerateReport": {
                                "step1": "build report",
                                "step4": "Schema: {sources: [string]}",
                            }
                        }
                    },
                },
            ]
        ),
        encoding="utf-8",
    )
    (cache / "_index.json").write_text(
        json.dumps(
            {
                "engine_version": "6.14.14",
                "user_message": "analyze demo",
                "started_at": "2026-07-28T00:00:00+00:00",
                "cache_schema_version": "1.0",
                "trace_id": "source-evidence-test",
                "nodes_in_path": ["GenerateReport"],
                "status": "in_progress",
            }
        ),
        encoding="utf-8",
    )
    (cache / "demo.GenerateReport.json").write_text(
        json.dumps(
            {
                "cache_kind": "node",
                "node_name": "GenerateReport",
                "status": "PASS",
                "output": output,
            }
        ),
        encoding="utf-8",
    )
    return entry, cache


def write_manifest_fixture(tmp_path: Path, output: str) -> tuple[Path, Path, Path]:
    package = tmp_path / "package"
    cache = tmp_path / "cache"
    subflow = cache / "_DelegateAnalysis"
    package.mkdir()
    subflow.mkdir(parents=True)
    entry = package / "main.aisop.json"
    entry.write_text(
        json.dumps(
            [
                {"role": "system", "content": {}},
                {
                    "role": "user",
                    "content": {
                        "functions": {
                            "DelegateAnalysis": {"step1": "Run analysis subflow"}
                        }
                    },
                },
            ]
        ),
        encoding="utf-8",
    )
    (package / "analysis.aisop.json").write_text(
        json.dumps(
            [
                {"role": "system", "content": {}},
                {
                    "role": "user",
                    "content": {
                        "functions": {
                            "GenerateReport": {
                                "step1": "Build report",
                                "step2": "所有数据必须标注来源 URL",
                            }
                        }
                    },
                },
            ]
        ),
        encoding="utf-8",
    )
    child = {
        "cache_kind": "sub_node",
        "occurrence_id": "analysis.GenerateReport",
        "parent_occurrence": "DelegateAnalysis",
        "status": "PASS",
        "completed": True,
        "order": 0,
        "tool_calls": 1,
        "output": output,
    }
    child_path = subflow / "analysis.GenerateReport.json"
    child_path.write_text(json.dumps(child), encoding="utf-8")
    manifest = {
        "schema_version": "subflow_manifest_v1",
        "parent_occurrence": "DelegateAnalysis",
        "status": "PASS",
        "completed": True,
        "entries": [
            {
                "occurrence_id": "analysis.GenerateReport",
                "path": "_DelegateAnalysis/analysis.GenerateReport.json",
                "sha256": hashlib.sha256(child_path.read_bytes()).hexdigest(),
                "order": 0,
                "depth": 1,
                "status": "PASS",
                "completed": True,
                "tool_calls": 1,
            }
        ],
        "internal_step_count": 1,
        "total_tool_calls": 1,
        "max_depth": 1,
        "sub_subagent_spawns": 0,
        "provenance_owner": "agent_write_node_cache",
    }
    manifest_path = subflow / "_manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    ref = {
        "schema_version": "subflow_manifest_v1",
        "path": "_DelegateAnalysis/_manifest.json",
        "sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        "total_sub_nodes": 1,
        "max_depth": 1,
        "status": "PASS",
    }
    root = {
        "cache_kind": "node",
        "node_name": "DelegateAnalysis",
        "status": "PASS",
        "completed": True,
        "subflow_manifest_ref": ref,
    }
    (cache / "stock.DelegateAnalysis.json").write_text(
        json.dumps(root), encoding="utf-8"
    )
    (cache / "_index.json").write_text(
        json.dumps(
            {
                "nodes_in_path": ["DelegateAnalysis"],
                "nodes_status": {
                    "DelegateAnalysis": {
                        "status": "PASS",
                        "completed": True,
                        "subflow_manifest_ref": ref,
                    }
                },
                "status": "in_progress",
            }
        ),
        encoding="utf-8",
    )
    return entry, cache, manifest_path


def test_declared_source_contract_rejects_source_less_pass(tmp_path):
    tool = load_tool()
    entry, cache = write_fixture(tmp_path, "Complete report without provenance")

    result = tool.audit_source_evidence(cache, entry)

    assert result["status"] == "FAIL"
    assert result["severity"] == "WARN"
    assert result["missing_source_nodes"] == ["GenerateReport"]
    assert result["proves_source_correctness"] is False


def test_declared_source_contract_accepts_and_persists_urls(tmp_path):
    tool = load_tool()
    entry, cache = write_fixture(
        tmp_path,
        "Sources: https://example.com/quote and https://example.org/filing",
    )

    result = tool.audit_source_evidence(cache, entry)
    persisted = tool.persist_source_evidence(cache, result)
    index = json.loads((cache / "_index.json").read_text(encoding="utf-8"))

    assert result["status"] == "PASS"
    assert result["source_urls_by_node"]["GenerateReport"] == [
        "https://example.com/quote",
        "https://example.org/filing",
    ]
    assert persisted["audited_at"]
    assert index["source_evidence_audit"]["status"] == "PASS"


def test_no_declared_source_contract_is_explicitly_not_applicable(tmp_path):
    tool = load_tool()
    entry, cache = write_fixture(tmp_path, "No source requirement")
    payload = json.loads(entry.read_text(encoding="utf-8"))
    payload[1]["content"]["functions"]["GenerateReport"] = {
        "step1": "Build local report"
    }
    entry.write_text(json.dumps(payload), encoding="utf-8")

    result = tool.audit_source_evidence(cache, entry)

    assert result["status"] == "NOT_APPLICABLE"
    assert result["required_nodes"] == []
    assert result["scanned_nodes"] == ["GenerateReport"]


def test_actual_url_evidence_is_never_invisible_to_the_audit(tmp_path):
    tool = load_tool()
    entry, cache = write_fixture(tmp_path, "Source: https://example.com/quote")
    payload = json.loads(entry.read_text(encoding="utf-8"))
    payload[1]["content"]["functions"]["GenerateReport"] = {
        "step1": "Build local report"
    }
    entry.write_text(json.dumps(payload), encoding="utf-8")

    result = tool.audit_source_evidence(cache, entry)

    assert result["status"] == "PASS"
    assert result["required_nodes"] == ["GenerateReport"]
    assert result["source_urls_by_node"]["GenerateReport"] == [
        "https://example.com/quote"
    ]


def test_manifest_backed_internal_source_requirement_rejects_missing_url(tmp_path):
    tool = load_tool()
    entry, cache, _ = write_manifest_fixture(tmp_path, "Report without provenance")

    result = tool.audit_source_evidence(cache, entry)

    node = "DelegateAnalysis::analysis.GenerateReport"
    assert result["status"] == "FAIL"
    assert result["required_nodes"] == [node]
    assert result["missing_source_nodes"] == [node]
    assert result["outer_nodes_scanned"] == 1
    assert result["internal_nodes_scanned"] == 1
    assert result["manifest_count"] == 1


def test_manifest_backed_internal_source_requirement_accepts_url(tmp_path):
    tool = load_tool()
    entry, cache, _ = write_manifest_fixture(
        tmp_path, "Source: https://example.com/filing"
    )

    result = tool.audit_source_evidence(cache, entry)

    node = "DelegateAnalysis::analysis.GenerateReport"
    assert result["status"] == "PASS"
    assert result["source_urls_by_node"][node] == ["https://example.com/filing"]


def test_manifest_hash_mismatch_is_not_silently_skipped(tmp_path):
    tool = load_tool()
    entry, cache, manifest_path = write_manifest_fixture(
        tmp_path, "Source: https://example.com/filing"
    )
    manifest_path.write_text("{}", encoding="utf-8")

    with pytest.raises(ValueError, match="sha256 mismatch"):
        tool.audit_source_evidence(cache, entry)


def test_real_stock_generate_report_contract_is_detected_by_namespaced_node(tmp_path):
    tool = load_tool()
    entry = (
        ROOT
        / "examples/simple/Soul_Agent/aiap/soulbot_stock_analyzer_aiap/main.aisop.json"
    )
    (tmp_path / "_index.json").write_text(
        json.dumps(
            {
                "nodes_in_path": ["Analysis.GenerateReport"],
                "status": "in_progress",
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "stock.Analysis.GenerateReport.json").write_text(
        json.dumps(
            {
                "cache_kind": "node",
                "node_name": "Analysis.GenerateReport",
                "status": "PASS",
                "output": "report without source URLs",
            }
        ),
        encoding="utf-8",
    )

    result = tool.audit_source_evidence(tmp_path, entry)

    assert result["required_nodes"] == ["Analysis.GenerateReport"]
    assert result["missing_source_nodes"] == ["Analysis.GenerateReport"]
    assert result["status"] == "FAIL"
