"""Host contracts replacing three retired classifier business-package tests.

The historical file was test_classifier_aisop_identity.py. These tests validate
the basic scaffold, not classifier quality, executor internals, or model output.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import textwrap

from soulbot.heartbeat_program import read_heartbeat_program
from soulbot.host_prompt import load_host_prompt
from soulbot.templates import scaffold_agent


ROOT = Path(__file__).resolve().parents[2]
BASIC = ROOT / "src/soulbot/templates/basic"
EXAMPLE = ROOT / "examples/simple/Soul_Agent"
ASSETS = ("prompt.aisp.aisop.json", "heartbeat.aisp.aisop.json")


def _assert_graph(document: list, entry: str) -> None:
    assert [row["role"] for row in document] == ["system", "user"]
    system, user = (row["content"] for row in document)
    assert system["protocol"] == "AISP V1.0.0"
    assert system["axiom_0"] == "Human_Sovereignty_and_Wellbeing"
    assert system["system_prompt"] == ""
    assert user["aisp_contract"]["invocation"]["mode"] == "internal_only"
    graph = user["aisop"]["main"]
    assert next(iter(graph)) == entry
    assert set(graph) == set(user["functions"])
    for node in graph.values():
        destinations = [*node.get("next", []), *node.get("branches", {}).values()]
        assert all(target in graph for target in destinations)
    for rule in user["aisp_contract"]["non_negotiable"]:
        assert rule["enforced_by"] == "aisop.main"


def _assert_slim_assets(directory: Path) -> None:
    # Only the shipped basic template is deliberately empty. This is not a
    # product rule forbidding packages in users' custom templates or Agents.
    for live_root in (directory, directory / "aiap", directory / "aisp"):
        assert not [path for path in live_root.iterdir()
                    if path.is_dir() and path.name.endswith(("_aiap", "_aisp"))]
    assert not (directory / "quality_baseline.json").exists()
    prompt_path = directory / ASSETS[0]
    asset = load_host_prompt(prompt_path)
    assert asset.path == prompt_path.resolve()
    assert asset.raw_bytes <= 8192 and asset.compact_bytes <= 8192
    prompt = json.loads(prompt_path.read_bytes())
    _assert_graph(prompt, "host_policy")
    assert prompt[0]["content"]["id"] == "soulbot_agent_prompt_aisp"
    assert "x_soulbot" not in prompt[1]["content"]
    selected = read_heartbeat_program(directory)
    assert selected is not None
    source, heartbeat = selected
    assert source == directory / ASSETS[1]
    _assert_graph(heartbeat, "SelectTasks")
    assert heartbeat[0]["content"]["id"] == "soulbot_heartbeat_aisp"
    assert heartbeat[0]["content"]["recurring_tasks"] == []
    assert "[heartbeat:skip]" in heartbeat[1]["content"]["functions"]["SkipOutput"]["step1"]


def _assert_empty_indexes(directory: Path) -> None:
    for folder, version, field in (("aiap", "aiap_list_version", "packages"),
                                   ("aisp", "aisp_list_version", "skills")):
        assert json.loads((directory / folder / f"{folder}_list.json").read_bytes()) == {
            version: "1.0", field: [],
        }
        result = subprocess.run(
            [sys.executable, "-B", f"{folder}_list.py", "--check"],
            cwd=directory / folder, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30, check=False,
        )
        assert result.returncode == 0, result.stderr or result.stdout


def test_host_private_assets_have_bound_graphs_and_matching_scaffold_copies(tmp_path):
    fresh = scaffold_agent("PrivateAssets", "basic", tmp_path)
    _assert_slim_assets(BASIC)
    _assert_slim_assets(fresh)
    for name in ASSETS:
        assert (fresh / name).read_bytes() == (BASIC / name).read_bytes()
        assert (EXAMPLE / name).read_bytes() == (BASIC / name).read_bytes()


def _assert_turn_projection(result: dict) -> None:
    normal, heartbeat = result["normal"], result["heartbeat"]
    assert result["installed_delegate"] is True
    assert result["prepare_calls"] == 1
    assert result["user_message"] == "synthetic framework request"
    assert normal["soulrun"] == {
        "opening": "SDK opening\nkeep original whitespace",
        "blocks": ["SDK block B\n", "SDK block A\n"],
    }
    assert "heartbeat" not in normal
    assert "soulrun" not in heartbeat
    assert json.loads(heartbeat["heartbeat"]["program"]) == result["heartbeat_source"]
    assert result["normal_mode"] == "soulrun" and result["heartbeat_mode"] == "heartbeat"
    assert result["backend"] == "soulrun" and result["prompt_format"] == "aisp_host"
    assert result["engine_data_root"] == result["expected_data_root"]
    assert result["cache_created"] is False


def test_fresh_agent_delegates_normal_turn_and_bypasses_soulrun_for_heartbeat(tmp_path):
    fresh = scaffold_agent("DelegationProbe", "basic", tmp_path)
    # A fresh interpreter avoids the installed executor's process-wide registry.
    # The spy replaces only SDK preparation's result; no model or business runs.
    script = textwrap.dedent('''
        import inspect, json, sys
        from pathlib import Path
        from types import SimpleNamespace
        import soulrun
        from soulbot.agents import InvocationContext, RunConfig
        from soulbot.events import Content, Event, Part
        from soulbot.server.agent_loader import AgentLoader
        from soulbot.sessions import Session
        folder = Path(sys.argv[1])
        agent = AgentLoader(folder.parent).load_agent(folder.name)
        entry = inspect.getmodule(agent.instruction)
        installed = entry._soulrun is soulrun.run
        calls = []
        def prepare(**kwargs):
            calls.append(kwargs)
            return SimpleNamespace(system_prompt="SDK opening\\nkeep original whitespace",
                                   blocks=["SDK block B\\n", "SDK block A\\n"])
        entry._soulrun = prepare
        session = Session(id="framework-session", app_name=folder.name, user_id="synthetic",
            events=[Event(author="user", invocation_id="framework-turn",
                          content=Content(role="user", parts=[Part(text="synthetic framework request")]))])
        def turn(channel):
            return json.loads(agent.instruction(InvocationContext(agent=agent, session=session,
                invocation_id="framework-turn", run_config=RunConfig(context={
                    "origin_channel":channel, "user_id":"synthetic"}))))
        normal = turn("web")
        heartbeat = turn("heartbeat")
        print(json.dumps(dict(installed_delegate=installed, prepare_calls=len(calls),
            user_message=calls[0]["user_message"],
            normal=normal[1]["content"]["x_soulbot"],
            heartbeat=heartbeat[1]["content"]["x_soulbot"],
            heartbeat_source=json.loads((folder/"heartbeat.aisp.aisop.json").read_bytes()),
            normal_mode=normal[0]["content"]["params"]["host_mode"],
            heartbeat_mode=heartbeat[0]["content"]["params"]["host_mode"],
            backend=agent.engine_backend, prompt_format=agent.prompt_format,
            engine_data_root=str(agent._engine_data_root),
            expected_data_root=str(folder/".soulrun_cache"),
            cache_created=(folder/".soulrun_cache").exists())))
    ''')
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
    result = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-c", script, str(fresh)],
        cwd=tmp_path, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=45, check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    _assert_turn_projection(json.loads(result.stdout))


def test_scaffold_regenerates_empty_indexes_and_preserves_only_governance_archives(tmp_path, monkeypatch):
    import soulbot.templates as templates

    template_root = tmp_path / "templates"
    dirty = template_root / "basic"
    shutil.copytree(BASIC, dirty, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    stale = b'{"historical_quality":"PASS","not_current_discovery":true}\n'
    for folder in ("aiap", "aisp"):
        (dirty / folder / f"{folder}_list.json").write_bytes(stale)
    archive = dirty / ".version_history/archive/historical_quality.json"
    archive.parent.mkdir(parents=True)
    archive.write_bytes(stale)
    cache = dirty / ".soulrun_cache/old-instance.json"
    cache.parent.mkdir()
    cache.write_bytes(b'{"old_instance":true}\n')
    monkeypatch.setattr(templates, "TEMPLATES_DIR", template_root)

    fresh = scaffold_agent("CleanFramework", "basic", tmp_path / "agents")

    _assert_empty_indexes(fresh)
    _assert_slim_assets(fresh)
    assert (fresh / archive.relative_to(dirty)).read_bytes() == stale
    assert not (fresh / ".soulrun_cache").exists()
    assert cache.read_bytes() == b'{"old_instance":true}\n'
    for folder in ("aiap", "aisp"):
        assert (dirty / folder / f"{folder}_list.json").read_bytes() == stale
