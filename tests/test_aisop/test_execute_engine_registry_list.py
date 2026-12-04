from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
TOOLS = ENGINE / "python_tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))


def load_tool(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, TOOLS / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


registry = load_tool("execute_engine_registry_list", "list.py")
gate = load_tool("execute_engine_registry_gate", "human_intent_gate.py")


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def write_program(path: Path) -> None:
    write_json(
        path,
        [
            {"role": "system", "content": {"version": "1.0.0"}},
            {
                "role": "user",
                "content": {
                    "aisop": {"main": "graph TD\nStart --> endNode"},
                    "functions": {"Start": {"step1": "run"}},
                },
            },
        ],
    )


def fake_agent_tree(tmp_path: Path, *, outside_aiap: bool = False) -> Path:
    agent = tmp_path / "Soul_Agent"
    aiap = agent / "aiap"
    aisp = agent / "aisp"
    aiap.mkdir(parents=True)
    aisp.mkdir(parents=True)
    (aiap / "aiap_list.py").write_text("# test AIAP generator\n", encoding="utf-8")
    (aisp / "aisp_list.py").write_text("# test AISP generator\n", encoding="utf-8")

    aiap_entry = aiap / "demo_aiap" / "main.aisop.json"
    aiap_path = "aiap/demo_aiap/main.aisop.json"
    if outside_aiap:
        aiap_entry = tmp_path / "outside" / "demo_aiap" / "main.aisop.json"
        aiap_path = "../outside/demo_aiap/main.aisop.json"
    aisp_entry = aisp / "demo_aisp" / "aisp.aisop.json"
    write_program(aiap_entry)
    write_program(aisp_entry)
    write_json(
        aiap / "aiap_list.json",
        {
            "aiap_list_version": "1.0",
            "packages": [
                {
                    "id": "demo_aiap",
                    "name": "Demo AIAP",
                    "version": "1.2.3",
                    "summary": "Complete AIAP summary.",
                    "path": aiap_path,
                    "loading_mode": "normal",
                }
            ],
        },
    )
    write_json(
        aisp / "aisp_list.json",
        {
            "aisp_list_version": "1.0",
            "skills": [
                {
                    "id": "demo_aisp",
                    "name": "Demo AISP",
                    "summary": "Complete AISP summary.",
                    "path": "aisp/demo_aisp/aisp.aisop.json",
                    "category": "test",
                    "tags": ["demo"],
                    "when_to_use": ["test registry discovery"],
                    "risk_level": "low",
                }
            ],
        },
    )
    return agent


def test_production_registry_returns_complete_current_catalog():
    first = registry.collect_registry(ENGINE.parent)
    second = registry.collect_registry(ENGINE.parent)

    assert first["status"] == "ok"
    assert first["aiap_count"] == 5
    assert first["aisp_count"] == 2
    assert len(first["entries"]) == len(first["route_entries"]) == 7
    assert first["catalog_sha256"] == second["catalog_sha256"]
    assert set(first["sources"]) == {"AIAP", "AISP"}
    assert all(source["freshness"] == "FRESH" for source in first["sources"].values())
    assert all(source["refresh_returncode"] is None for source in first["sources"].values())

    yijing = next(
        item for item in first["entries"] if item["registry_id"] == "yijing_aisp"
    )
    assert yijing["loading_mode"] == "node"
    assert yijing["category"] == "culture"
    assert yijing["risk"] == "low"
    assert yijing["tags"]
    assert yijing["when_to_use"]


def test_stale_sources_refresh_once_and_preserve_full_fields(tmp_path):
    agent = fake_agent_tree(tmp_path)
    calls: list[tuple[str, str]] = []

    def runner(command, **_kwargs):
        script = Path(command[-2]).name
        argument = command[-1]
        calls.append((script, argument))
        return subprocess.CompletedProcess(
            command,
            1 if argument == "--check" else 0,
            stdout="",
            stderr="stale" if argument == "--check" else "",
        )

    result = registry.collect_registry(agent, runner=runner)

    assert set(calls) == {
        ("aiap_list.py", "--check"),
        ("aiap_list.py", "--json"),
        ("aisp_list.py", "--check"),
        ("aisp_list.py", "--json"),
    }
    assert all(source["freshness"] == "REFRESHED" for source in result["sources"].values())
    aiap = next(item for item in result["entries"] if item["protocol"] == "AIAP")
    aisp = next(item for item in result["entries"] if item["protocol"] == "AISP")
    assert aiap["version"] == "1.2.3"
    assert aiap["summary"] == "Complete AIAP summary."
    assert aisp["when_to_use"] == ["test registry discovery"]


def test_refresh_failure_is_machine_error_not_empty_registry(tmp_path):
    agent = fake_agent_tree(tmp_path)

    def runner(command, **_kwargs):
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="failed")

    with pytest.raises(registry.RegistryListError, match="REGISTRY_REFRESH_FAILED"):
        registry.collect_registry(agent, runner=runner)


def test_registry_entry_outside_protocol_workspace_is_rejected(tmp_path):
    agent = fake_agent_tree(tmp_path, outside_aiap=True)

    def runner(command, **_kwargs):
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    with pytest.raises(registry.RegistryListError, match="ENTRY_OUTSIDE_WORKSPACE"):
        registry.collect_registry(agent, runner=runner)


def test_catalog_persistence_binds_router_snapshot(tmp_path):
    cache = tmp_path / "cache"
    write_json(cache / "_index.json", {"user_language": "zh", "engine_version": "6.19.17"})
    result = registry.collect_registry(ENGINE.parent)
    catalog = registry.persist_registry_catalog(cache, result)
    yijing_routes = [
        item
        for item in result["route_entries"]
        if item["package_name"] in {"soulbot_yijing_divination", "yijing_aisp"}
    ]

    snapshot_result = gate.persist_router_registry_snapshot(
        cache,
        {"entries": yijing_routes, "catalog_sha256": catalog["sha256"]},
    )
    snapshot = snapshot_result["router_registry_snapshot"]

    assert snapshot["catalog_sha256"] == result["catalog_sha256"]
    assert all(item["binding_status"] == "READY" for item in snapshot["entries"])
    with pytest.raises(ValueError, match="CATALOG_MISMATCH"):
        gate.persist_router_registry_snapshot(
            cache,
            {"entries": yijing_routes, "catalog_sha256": "0" * 64},
        )


def test_registry_cli_persists_compact_catalog(tmp_path):
    cache = tmp_path / "cache"
    write_json(cache / "_index.json", {"engine_version": "6.19.17"})
    completed = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            "-B",
            str(TOOLS / "list.py"),
            "--json",
            "--cache-dir",
            str(cache),
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    payload = json.loads(completed.stdout)
    index = json.loads((cache / "_index.json").read_text(encoding="utf-8"))

    assert completed.returncode == 0
    assert payload["status"] == "ok"
    assert payload["aiap_count"] == 5
    assert payload["aisp_count"] == 2
    assert index["router_registry_catalog"] == payload["router_registry_catalog"]
    assert "entries" not in index["router_registry_catalog"]
    assert len(index["router_registry_catalog"]["route_entries"]) == 7
