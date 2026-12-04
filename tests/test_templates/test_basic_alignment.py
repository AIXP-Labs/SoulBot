from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from soulbot.templates import _scaffold_ignore, scaffold_agent


ROOT = Path(__file__).resolve().parents[2]
BASIC = ROOT / "src/soulbot/templates/basic"
EXAMPLE = ROOT / "examples/simple/Soul_Agent"

SHARED_FILES = (
    "agent.py",
    "heartbeat.aisp.aisop.json",
    "aiap/aiap_list.py",
    "aisp/aisp_list.py",
    "aisp/_shared/README.md",
)

HOST_PROMPT_FILES = ("prompt.aisp.aisop.json", "heartbeat.aisp.aisop.json")


def _run(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def test_basic_template_has_zero_aiap_and_zero_aisp_packages():
    assert list((BASIC / "aiap").glob("*_aiap")) == []
    assert list((BASIC / "aisp").glob("*_aisp")) == []
    for name in ("aiap/aiap_list.json", "aisp/aisp_list.json"):
        index = BASIC / name
        assert not index.exists() and not index.is_symlink()


def test_heartbeat_is_a_private_aisp_asset_not_a_discovered_business_package():
    filename = 'heartbeat.aisp.aisop.json'
    raw = (BASIC / filename).read_bytes()
    assert raw == (EXAMPLE / filename).read_bytes()
    assert len(raw) <= 8192
    document = json.loads(raw)
    assert [row['role'] for row in document] == ['system', 'user']
    assert document[0]['content']['protocol'] == 'AISP V1.0.0'
    assert document[0]['content']['system_prompt'] == ''
    assert document[0]['content']['recurring_tasks'] == []
    assert document[1]['content']['aisp_contract']['invocation']['mode'] == 'internal_only'
    assert isinstance(document[1]['content']['aisop']['main'], dict)
    assert not (BASIC / 'heartbeat.aisop.json').exists()
    assert not (EXAMPLE / 'heartbeat.aisop.json').exists()


def test_scaffold_copies_only_the_new_heartbeat_with_identical_program_bytes(tmp_path):
    target = scaffold_agent('HeartbeatClone', 'basic', tmp_path)
    assert (target / 'heartbeat.aisp.aisop.json').read_bytes() == (BASIC / 'heartbeat.aisp.aisop.json').read_bytes()
    assert not (target / 'heartbeat.aisop.json').exists()
    assert json.loads((target / 'aisp/aisp_list.json').read_text(encoding='utf-8'))['skills'] == []


def test_scaffold_ignore_keeps_governance_archives_and_rejects_instance_state():
    engine_ignored = _scaffold_ignore(
        str(BASIC / "soulrun_aiap"),
        [".execution_cache", ".evolution_snapshot", ".version_history", "history"],
    )
    assert engine_ignored == {".execution_cache", ".evolution_snapshot"}

    version_ignored = _scaffold_ignore(
        str(BASIC / "soulrun_aiap/.version_history"),
        [".cache", ".pipeline_cache", "archive"],
    )
    assert version_ignored == {".cache", ".pipeline_cache"}

    aiap_ignored = _scaffold_ignore(
        str(BASIC / "aiap"),
        ["aiap_list.json", "sample_aiap", "stock_reports", "README.md"],
    )
    assert aiap_ignored == {"aiap_list.json", "sample_aiap", "stock_reports"}

    aisp_ignored = _scaffold_ignore(
        str(BASIC / "aisp"),
        ["aisp_list.json", "sample_aisp", "_shared", "README.md"],
    )
    assert aisp_ignored == {"aisp_list.json", "sample_aisp"}


def test_scaffold_excludes_soulrun_cache_without_removing_source_or_archives(
    tmp_path: Path, monkeypatch,
):
    import soulbot.templates as templates

    template_root = tmp_path / "templates"
    dirty = template_root / "basic"
    shutil.copytree(BASIC, dirty, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    cache = dirty / ".soulrun_cache/1/index.json"
    cache.parent.mkdir(parents=True)
    cache.write_bytes(b'{"synthetic_runtime":true}\n')
    archive = dirty / ".version_history/archive/proof.json"
    archive.parent.mkdir(parents=True)
    archive.write_bytes(b'{"synthetic_governance":true}\n')
    resource = dirty / "soulrun_cache_notes/readme.txt"
    resource.parent.mkdir()
    resource.write_bytes(b"legitimate resource, not runtime cache\n")
    monkeypatch.setattr(templates, "TEMPLATES_DIR", template_root)

    target = scaffold_agent("CacheBoundary", "basic", tmp_path / "agents")

    assert not (target / ".soulrun_cache").exists()
    assert cache.read_bytes() == b'{"synthetic_runtime":true}\n'
    assert (target / archive.relative_to(dirty)).read_bytes() == archive.read_bytes()
    assert (target / resource.relative_to(dirty)).read_bytes() == resource.read_bytes()


ENGINE_FOLDERS = ("soulrun_aiap", "soulbot_execute_engine_aiap", "Soul_Agent")   # an agent's own engine (and the v6 copy)


def test_shared_template_core_matches_soul_agent_reference():
    for relative in SHARED_FILES:
        if relative == 'agent.py':
            from tests.agent_entry_contract import assert_backend_entry_copies
            assert_backend_entry_copies(ROOT)
        else:
            assert (BASIC / relative).read_bytes() == (EXAMPLE / relative).read_bytes(), relative

    # docs/05SoulRun 80 C2: the template carries no engine of its own - its agents run on the installed SoulRun, as the
    # example agent does. An engine folder in a new agent would clash with SoulRun agents in one process (ENGINE_NAME_CLASH).
    assert not any((BASIC / name).exists() for name in ENGINE_FOLDERS)


@pytest.fixture(scope="module")
def fresh_agent(tmp_path_factory: pytest.TempPathFactory) -> Path:
    output = tmp_path_factory.mktemp("basic-alignment")
    return scaffold_agent("Aligned_Agent", "basic", output)


def test_fresh_scaffold_is_empty_and_has_no_runtime_artifacts(fresh_agent: Path):
    assert list((fresh_agent / "aiap").glob("*_aiap")) == []
    assert list((fresh_agent / "aisp").glob("*_aisp")) == []
    assert json.loads((fresh_agent / "aiap/aiap_list.json").read_text(encoding="utf-8"))[
        "packages"
    ] == []
    assert json.loads((fresh_agent / "aisp/aisp_list.json").read_text(encoding="utf-8"))[
        "skills"
    ] == []

    forbidden_names = {
        ".soulrun_cache",
        ".execution_cache",
        ".evolution_snapshot",
        ".pytest_cache",
        ".ruff_cache",
        "__pycache__",
    }
    assert not any(path.name in forbidden_names for path in fresh_agent.rglob("*"))
    assert not any(path.suffix in {".pyc", ".pyo"} for path in fresh_agent.rglob("*"))
    assert not any((fresh_agent / name).exists() for name in ENGINE_FOLDERS)


def test_fresh_scaffold_preserves_loadable_host_prompt_assets(fresh_agent: Path):
    """Replace the retired classifier-copy contract with the shipped Host assets."""
    from soulbot.heartbeat_program import read_heartbeat_program
    from soulbot.host_prompt import load_host_prompt

    for name in HOST_PROMPT_FILES:
        assert (fresh_agent / name).read_bytes() == (BASIC / name).read_bytes(), name
    asset = load_host_prompt(fresh_agent / "prompt.aisp.aisop.json")
    assert asset.path == (fresh_agent / "prompt.aisp.aisop.json").resolve()
    assert asset.description(fresh_agent.name).startswith(fresh_agent.name + ":")
    selected = read_heartbeat_program(fresh_agent)
    assert selected is not None
    path, document = selected
    assert path == fresh_agent / "heartbeat.aisp.aisop.json"
    assert document == json.loads((BASIC / "heartbeat.aisp.aisop.json").read_bytes())


@pytest.mark.parametrize(
    ("directory", "script"),
    (("aiap", "aiap_list.py"), ("aisp", "aisp_list.py")),
)
def test_fresh_scaffold_empty_indexes_are_current(
    fresh_agent: Path,
    directory: str,
    script: str,
):
    result = _run(script, "--check", cwd=fresh_agent / directory)
    assert result.returncode == 0, result.stderr or result.stdout


def test_fresh_scaffold_is_a_soulrun_agent_bound_to_its_own_run_data(fresh_agent: Path):
    """docs/05SoulRun 80 C2: a new agent runs on the installed SoulRun engine, its runs in its own .soulrun_cache (not
    created before its first run). Loaded in a fresh interpreter: the engine's module names are process-wide."""
    from tests.test_server.test_soulrun_backend import cold
    result = cold('''
import json, sys
from pathlib import Path
from soulbot.server.agent_loader import AgentLoader
folder = Path(sys.argv[1])
agent = AgentLoader(folder.parent).load_agent(folder.name)
print(json.dumps(dict(backend=agent.engine_backend, root=str(agent._engine_data_root))))
''', fresh_agent)
    assert result == dict(backend="soulrun", root=str(fresh_agent / ".soulrun_cache"))
    assert not (fresh_agent / ".soulrun_cache").exists()


def test_the_engine_a_new_agent_runs_matches_its_manifest():
    """In place of the per-agent engine self-check: the one engine every SoulRun agent runs is the installed package's."""
    result = _run("-m", "soulrun", "--verify-engine", cwd=ROOT)
    assert result.returncode == 0 and "unchanged" in result.stdout, result.stderr or result.stdout
