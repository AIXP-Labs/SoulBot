"""Synthetic gate controls; these tests do not attest native Windows execution."""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
import xml.etree.ElementTree as ET

import pytest
import yaml

from tools import windows_native_symlink_gate as gate


EXAMPLE_NODES = (
    "tests/sample.py::Example::test_first",
    "tests/sample.py::test_second[x]",
)


def _xml(path, nodes=EXAMPLE_NODES):
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite", tests=str(len(nodes)), failures="0", errors="0", skipped="0")
    for node in nodes:
        classname, name = gate._case_key(node)
        ET.SubElement(suite, "testcase", classname=classname, name=name)
    ET.ElementTree(root).write(path, encoding="utf-8")
    return root, suite


def test_exact_junit_identities_are_required(tmp_path):
    path = tmp_path / "results.xml"
    _xml(path)
    result = gate.validate_junit(path, EXAMPLE_NODES)
    assert result["status"] == "PASS"
    assert result["tests"] == 2 and result["identity_set_exact"]


@pytest.mark.parametrize("change", ["missing", "extra", "duplicate", "different_parameter", "same_count_wrong_name"])
def test_changed_junit_identity_is_not_qualified(tmp_path, change):
    path = tmp_path / "results.xml"
    nodes = {
        "missing": EXAMPLE_NODES[:1],
        "extra": (*EXAMPLE_NODES, "tests/sample.py::test_extra"),
        "duplicate": (EXAMPLE_NODES[0], EXAMPLE_NODES[0]),
        "different_parameter": (EXAMPLE_NODES[0], "tests/sample.py::test_second[y]"),
        "same_count_wrong_name": (EXAMPLE_NODES[0], "tests/sample.py::test_other[x]"),
    }[change]
    _xml(path, nodes)
    assert gate.validate_junit(path, EXAMPLE_NODES)["status"] == "FAIL"


@pytest.mark.parametrize("tag", ["failure", "error", "skipped"])
def test_any_rejected_outcome_is_not_qualified(tmp_path, tag):
    path = tmp_path / "results.xml"
    root, suite = _xml(path)
    ET.SubElement(next(suite.iter("testcase")), tag)
    ET.ElementTree(root).write(path, encoding="utf-8")
    assert gate.validate_junit(path, EXAMPLE_NODES)["status"] == "FAIL"


@pytest.mark.parametrize("kind", ["empty", "malformed", "false_counter", "nondecimal_counter", "invalid_root"])
def test_invalid_or_dishonest_junit_is_not_qualified(tmp_path, kind):
    path = tmp_path / "results.xml"
    root, suite = _xml(path)
    if kind == "empty":
        suite.clear()
        suite.set("tests", "2")
    elif kind == "malformed":
        path.write_text("<testsuites>", encoding="utf-8")
        assert gate.validate_junit(path, EXAMPLE_NODES)["status"] == "FAIL"
        return
    elif kind == "false_counter":
        suite.set("tests", "28")
    elif kind == "nondecimal_counter":
        suite.set("errors", "not-a-count")
    elif kind == "invalid_root":
        root.tag = "not-junit"
    ET.ElementTree(root).write(path, encoding="utf-8")
    assert gate.validate_junit(path, EXAMPLE_NODES)["status"] == "FAIL"


def test_unqualified_environment_never_starts_pytest(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "_platform", lambda: "win32")
    monkeypatch.setattr(gate, "probe_symlinks", lambda folder: {"status": "UNAVAILABLE", "probes": [{"winerror": 1314}]})
    calls = []
    monkeypatch.setattr(gate.subprocess, "run", lambda *args, **kwargs: calls.append(args))
    code, report = gate.run_gate(tmp_path / "gate-output")
    assert code == 2 and report["status"] == "ENV_UNQUALIFIED"
    assert report["reason"] == "NATIVE_SYMLINK_CAPABILITY_UNAVAILABLE"
    assert not report["pytest_started"] and calls == []
    assert json.loads((tmp_path / "gate-output/report.json").read_text())["status"] == "ENV_UNQUALIFIED"


def test_other_os_is_not_native_windows_qualification(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "_platform", lambda: "linux")
    monkeypatch.setattr(gate, "probe_symlinks", lambda *args: pytest.fail("must not probe another OS as native Windows"))
    code, report = gate.run_gate(tmp_path / "gate-output")
    assert code == 2 and report["reason"] == "NATIVE_WINDOWS_REQUIRED" and not report["pytest_started"]


@pytest.mark.parametrize("exit_code,junit_valid,expected_code", [(0, True, 0), (0, False, 1), (1, True, 1)])
def test_only_exact_passes_and_successful_process_qualify(tmp_path, monkeypatch, exit_code, junit_valid, expected_code):
    monkeypatch.setattr(gate, "_platform", lambda: "win32")
    monkeypatch.setattr(gate, "probe_symlinks", lambda folder: {"status": "AVAILABLE", "probes": []})
    observed = []

    def run(command, **kwargs):
        observed.append(command)
        path = Path(command[command.index("--junitxml") + 1])
        _xml(path, gate.NATIVE_SYMLINK_NODEIDS if junit_valid else gate.NATIVE_SYMLINK_NODEIDS[:-1])
        return SimpleNamespace(returncode=exit_code)

    monkeypatch.setattr(gate.subprocess, "run", run)
    code, report = gate.run_gate(tmp_path / "gate-output")
    assert code == expected_code and report["pytest_started"]
    assert report["status"] == ("PASS" if expected_code == 0 else "FAIL")
    assert [value for value in observed[0] if value.startswith("tests/")] == list(gate.NATIVE_SYMLINK_NODEIDS)
    assert observed[0][observed[0].index("-m") + 1] == "pytest"
    assert "not live" in observed[0]


def test_private_output_must_be_new_absolute_and_outside_checkout(tmp_path):
    with pytest.raises(ValueError, match="ABSOLUTE"):
        gate._prepare_output(Path("relative-gate-output"))
    with pytest.raises(ValueError, match="INSIDE_CHECKOUT"):
        gate._prepare_output(gate.ROOT / "gate-output")
    existing = tmp_path / "existing"
    existing.mkdir()
    with pytest.raises(FileExistsError):
        gate._prepare_output(existing)


def test_physical_checkout_ancestor_blocks_extended_windows_spelling(tmp_path, monkeypatch):
    checkout = tmp_path / "synthetic-checkout"
    checkout.mkdir()
    monkeypatch.setattr(gate, "ROOT", checkout)
    ordinary = checkout / "must-not-be-created"
    output = Path("\\\\?\\" + str(ordinary)) if os.name == "nt" else ordinary
    if os.name == "nt":
        assert not output.is_relative_to(checkout)
    with pytest.raises(ValueError, match="INSIDE_CHECKOUT"):
        gate._prepare_output(output)
    assert not ordinary.exists()


def test_outside_output_accepts_extended_windows_spelling(tmp_path, monkeypatch):
    checkout = tmp_path / "synthetic-checkout"
    checkout.mkdir()
    monkeypatch.setattr(gate, "ROOT", checkout)
    ordinary = tmp_path / "new-output"
    output = Path("\\\\?\\" + str(ordinary)) if os.name == "nt" else ordinary
    result = gate._prepare_output(output)
    assert ordinary.is_dir() and result.samefile(ordinary)
    assert not list(checkout.iterdir())


def test_child_provider_environment_is_closed_without_mutating_parent(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "SYNTHETIC_PRIVATE_VALUE")
    monkeypatch.setenv("PYTEST_ADDOPTS", "--run-live")
    monkeypatch.setenv("SOULBOT_TEST_LIVE_EXAMPLES", "1")
    env = gate.test_environment(tmp_path)
    assert "OPENAI_API_KEY" not in env and "PYTEST_ADDOPTS" not in env and "SOULBOT_TEST_LIVE_EXAMPLES" not in env
    assert env["CODEX_CLI"] == env["CLAUDE_CLI"] == env["ENABLE_FALLBACK"] == env["ACP_ENABLE_FALLBACK"] == "false"
    assert env["CODEX_HOME"] == str(tmp_path / "codex") and env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "claude")
    assert os.environ["OPENAI_API_KEY"] == "SYNTHETIC_PRIVATE_VALUE"


def test_ci_has_a_separate_native_group_without_live_authorization():
    workflow = yaml.safe_load((gate.ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    job = workflow["jobs"]["windows-native-symlinks"]
    assert job["runs-on"] == "windows-latest"
    assert job["strategy"]["matrix"]["python-version"] == ["3.11", "3.12", "3.13", "3.14", "3.15"]
    commands = "\n".join(str(step.get("run", "")) for step in job["steps"])
    assert "python -B -m tools.windows_native_symlink_gate" in commands
    assert "--output-dir" in commands and "$env:RUNNER_TEMP" in commands
    assert "continue-on-error" not in job
    assert "--run-live" not in commands and "-m live" not in commands
    assert len(gate.NATIVE_SYMLINK_NODEIDS) == len(set(gate.NATIVE_SYMLINK_NODEIDS)) == 40
    catalog = [case for case in gate.NATIVE_SYMLINK_NODEIDS if "test_catalog_scanner_boundary169.py::" in case]
    assert len(catalog) == 12
    assert all("hardlink" not in case for case in catalog)
    assert any(f"all {len(gate.NATIVE_SYMLINK_NODEIDS)} boundary cases" in step.get("name", "")
               for step in job["steps"])
