from __future__ import annotations

import os
from pathlib import Path
import subprocess

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "ci.yml"


def _workflow() -> dict:
    loaded = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _run_commands(job: dict) -> str:
    return "\n".join(
        str(step.get("run", ""))
        for step in job.get("steps", [])
        if isinstance(step, dict)
    )


def test_windows_smoke_covers_cross_platform_release_gates() -> None:
    workflow = _workflow()
    job = workflow["jobs"]["windows-smoke"]

    assert job["runs-on"] == "windows-latest"
    assert job["timeout-minutes"] == 30

    setup_python = next(
        step for step in job["steps"] if str(step.get("uses", "")).startswith("actions/setup-python@")
    )
    assert setup_python["with"]["python-version"] == "${{ matrix.python-version }}"
    assert job["strategy"]["matrix"]["python-version"] == [
        "3.11", "3.12", "3.13", "3.14", "3.15",
    ]

    commands = _run_commands(job)
    required = {
        'python -m pip install -e ".[dev,sqlite,telegram,observability]"',
        "python -m pip check",
        "python -m ruff check src tests tools start.py",
        "python -m tools.check_docs",
        "soulrun --verify-engine",          # docs/05SoulRun 80 C2/C4: the engine is the installed SoulRun's, not a v6 copy
        'python -m pytest -q -m "not live"',
    }
    for snippet in required:
        assert snippet in commands


def test_windows_smoke_does_not_authorize_live_provider_tests() -> None:
    workflow = _workflow()
    commands = _run_commands(workflow["jobs"]["windows-smoke"])

    assert '-m "not live"' in commands
    assert "--run-live" not in commands
    assert "live_codex" not in commands


def test_linux_version_matrix_remains_intact() -> None:
    workflow = _workflow()
    python_job = workflow["jobs"]["python"]

    assert python_job["runs-on"] == "ubuntu-latest"
    assert python_job["strategy"]["matrix"]["python-version"] == [
        "3.11",
        "3.12",
        "3.13",
        "3.14",
        "3.15",
    ]


def test_security_audits_independent_locks_with_the_used_extras() -> None:
    steps = _workflow()["jobs"]["security"]["steps"]
    export = next(step["run"] for step in steps if step.get("id") == "dependency_locks")
    assert export.count(" --check ") == 2
    assert export.count("--locked --no-emit-project") == 2
    assert "--all-extras --output-file" in export
    assert "--extra test --extra outlook --extra parser" in export
    assert 'root/pylock.toml"' in export and 'aibp/pylock.toml"' in export

    audits = [step for step in steps if " -m pip_audit " in step.get("run", "")]
    assert {step["run"].rsplit("/", 1)[-1] for step in audits} == {'root"', 'aibp"'}
    for step in audits:
        assert "--strict --locked" in step["run"]
        assert "steps.dependency_locks.outcome == 'success'" in step["if"]
        assert "!cancelled()" in step["if"]


def test_package_contract_verifies_thin_soulrun_entry_and_installed_engine():
    jobs = _workflow()["jobs"]
    package_job = next(job for job in jobs.values() if any(
        step.get("name") == "Inspect archive paths" for step in job.get("steps", [])
    ))
    commands = _run_commands(package_job)
    assert '"-m", "soulrun", "--verify-engine"' in commands
    assert '"from soulrun import run as _soulrun" in entry' in commands
    assert '"engine_backend=\'soulrun\'" in entry' in commands
    assert '".soulrun_cache"' in commands
    assert "python -B -m tools.check_release_privacy --tree HEAD" in commands
    assert "scan_payload(name, payload, in_archive=True)" in commands
    assert "assert aiap_index not in packaged" in commands
    assert "assert aisp_index not in packaged" in commands
    assert 'json.loads((agent / "aiap/aiap_list.json").read_text())["packages"] == []' in commands
    assert 'json.loads((agent / "aisp/aisp_list.json").read_text())["skills"] == []' in commands
    assert "python -m twine check --strict dist/*" in commands
    assert "git diff --quiet HEAD -- src/soulbot/server/static" in commands
    assert "git ls-files --others -- src/soulbot/server/static" in commands
    assert ".wheel-smoke/bin/python -m pip check" in commands
    assert 'sys.executable, "-I", "-B"' in commands
    assert 'soulbot.__version__ == importlib.metadata.version("soulbot")' in commands
    assert "assert expected" not in commands
    assert 'str(engine / "python_tools/execute_engine_report.py")' not in commands


def test_ci_keeps_main_push_without_restoring_the_deleted_acceptance_branch():
    workflow = _workflow()
    triggers = workflow["on"]
    assert triggers["push"]["branches"] == ["main"]
    assert "pull_request" in triggers and "workflow_dispatch" in triggers
    assert workflow["permissions"] == {"contents": "read"}


def test_jobs_use_pinned_actions_without_persisting_checkout_credentials():
    import re

    for job in _workflow()["jobs"].values():
        for step in job["steps"]:
            if action := step.get("uses"):
                assert re.fullmatch(r"[^@]+@[a-f0-9]{40}", action)
                if action.startswith("actions/checkout@"):
                    assert step["with"]["persist-credentials"] is False


@pytest.mark.parametrize("job_id", ["windows-smoke", "windows-native-symlinks"])
def test_windows_install_checks_each_native_command_before_continuing(job_id):
    install = next(step for step in _workflow()["jobs"][job_id]["steps"]
                   if step.get("name") == "Install")
    lines = [line.strip() for line in install["run"].splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    native_lines = [index for index, line in enumerate(lines) if line.startswith("python ")]
    assert len(native_lines) >= 3
    for index in native_lines:
        assert index + 1 < len(lines)
        assert lines[index + 1] == "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }"


def test_git_attributes_preserve_committed_bytes_and_keep_public_env_lf(tmp_path):
    repo = tmp_path / "attribute-contract"
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS="0")
    subprocess.run(["git", "init", "-q", str(repo)], env=env, check=True, capture_output=True)
    (repo / ".gitattributes").write_bytes((ROOT / ".gitattributes").read_bytes())
    plain = ["src/soulbot/transport.py", "examples/simple/aiap_store/sample_aiap/main.aisop.json",
             "tests/fixtures/legacy_crlf.txt", "tests/fixtures/non_ascii.txt", "tests/fixtures/binary.bin"]
    env_examples = ["src/soulbot/templates/default.env.example",
                    "examples/simple/Soul_Agent/.env.example"]
    output = subprocess.check_output(
        ["git", "check-attr", "-z", "text", "eol", "--", *plain, *env_examples], cwd=repo, env=env,
    ).split(b"\0")
    assert output[-1] == b""
    observed = {(output[index].decode(), output[index + 1].decode()): output[index + 2].decode()
                for index in range(0, len(output) - 1, 3)}
    for name in plain:
        assert observed[name, "text"] == "unset"
        assert observed[name, "eol"] == "unspecified"
    for name in env_examples:
        assert observed[name, "text"] == "set"
        assert observed[name, "eol"] == "lf"
