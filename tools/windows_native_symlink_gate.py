"""Run the native Windows symlink boundary group without accepting silent skips.

This repository-only CI tool uses real file, directory and dangling symlinks
before invoking the fixed group. It does not enable DeveloperMode or change
account privileges. A failed capability check is ENV_UNQUALIFIED (exit 2), not
a successful or skipped test run. Reports belong in a new directory outside
the checkout; the tool never removes an existing directory.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "soulbot.windows_native_symlink_gate.v1"
NATIVE_SYMLINK_NODEIDS = (
    "tests/test_aisop/test_aisop_loader.py::TestAisopLoader::test_symbolic_link_blueprint_is_rejected",
    "tests/test_aisop/test_attestation_maintenance.py::test_symlink_artifact_is_not_followed",
    "tests/test_cli_env_identity136.py::test_symlink_project_marker_does_not_authorize_source_fallback",
    "tests/test_cli_env_identity136.py::test_symlink_source_directory_does_not_authorize_source_fallback",
    "tests/test_plugins/test_plugin_loader.py::TestPluginLoader::test_scan_skips_symbolic_link",
    "tests/test_release/test_runtime_log_evidence96.py::test_source_symlink_refused",
    "tests/test_release_support.py::test_environment_identity_accepts_python_symlink_without_accepting_source_alias",
    "tests/test_release_support.py::test_identity_rejects_directory_and_alias",
    "tests/test_runners/test_outbound_reference_scope.py::test_symlinked_public_file_does_not_escape_root",
    "tests/test_server/test_agent_crud.py::TestDeleteAisop::test_delete_rejects_symbolic_link_group",
    "tests/test_server/test_agent_crud.py::TestDeleteAisp::test_delete_rejects_symbolic_link_skill",
    "tests/test_server/test_agent_crud.py::TestListAisops::test_symbolic_link_aisop_is_not_read",
    "tests/test_server/test_agent_crud.py::TestRuntimeRegistry::test_env_endpoint_rejects_symlink_agent_directory",
    "tests/test_server/test_agent_loader.py::TestAgentEnv::test_symbolic_link_agent_env_is_rejected",
    "tests/test_server/test_agent_loader.py::TestAgentEnv::test_symbolic_link_agent_is_not_discovered",
    "tests/test_server/test_alpha149_nested_pause.py::test_nested_symlink_never_reads_private_text",
    "tests/test_server/test_blueprint_scanner.py::test_aisop_scan_does_not_traverse_linked_directory",
    "tests/test_server/test_config.py::test_load_dotenv_rejects_symbolic_link_before_loading",
    "tests/test_server/test_engine_prefix_view.py::test_symlink_prefix_not_read",
    "tests/test_server/test_env_secrets.py::test_env_api_rejects_symbolic_link_file",
    "tests/test_server/test_store_client.py::test_local_package_copy_rejects_symlink_without_partial_destination",
    "tests/test_templates/test_catalog_scanner_boundary169.py::test_external_entry_file_alias_is_rejected[templates/basic/aiap/aiap_list.py]",
    "tests/test_templates/test_catalog_scanner_boundary169.py::test_output_alias_never_overwrites_the_external_file[templates/basic/aiap/aiap_list.py-symlink]",
    "tests/test_templates/test_catalog_scanner_boundary169.py::test_check_refuses_external_index_alias[templates/basic/aiap/aiap_list.py]",
    "tests/test_templates/test_catalog_scanner_boundary169.py::test_external_entry_file_alias_is_rejected[templates/basic/aisp/aisp_list.py]",
    "tests/test_templates/test_catalog_scanner_boundary169.py::test_output_alias_never_overwrites_the_external_file[templates/basic/aisp/aisp_list.py-symlink]",
    "tests/test_templates/test_catalog_scanner_boundary169.py::test_check_refuses_external_index_alias[templates/basic/aisp/aisp_list.py]",
    "tests/test_templates/test_catalog_scanner_boundary169.py::test_external_entry_file_alias_is_rejected[simple/Soul_Agent/aiap/aiap_list.py]",
    "tests/test_templates/test_catalog_scanner_boundary169.py::test_output_alias_never_overwrites_the_external_file[simple/Soul_Agent/aiap/aiap_list.py-symlink]",
    "tests/test_templates/test_catalog_scanner_boundary169.py::test_check_refuses_external_index_alias[simple/Soul_Agent/aiap/aiap_list.py]",
    "tests/test_templates/test_catalog_scanner_boundary169.py::test_external_entry_file_alias_is_rejected[simple/Soul_Agent/aisp/aisp_list.py]",
    "tests/test_templates/test_catalog_scanner_boundary169.py::test_output_alias_never_overwrites_the_external_file[simple/Soul_Agent/aisp/aisp_list.py-symlink]",
    "tests/test_templates/test_catalog_scanner_boundary169.py::test_check_refuses_external_index_alias[simple/Soul_Agent/aisp/aisp_list.py]",
    "tests/test_templates/test_env_alignment120.py::test_refuses_existing_symlink_without_following_or_creating_the_other[dangling-.env.example]",
    "tests/test_templates/test_env_alignment120.py::test_refuses_existing_symlink_without_following_or_creating_the_other[dangling-.env]",
    "tests/test_templates/test_env_alignment120.py::test_refuses_existing_symlink_without_following_or_creating_the_other[directory-.env.example]",
    "tests/test_templates/test_env_alignment120.py::test_refuses_existing_symlink_without_following_or_creating_the_other[directory-.env]",
    "tests/test_templates/test_env_alignment120.py::test_refuses_existing_symlink_without_following_or_creating_the_other[file-.env.example]",
    "tests/test_templates/test_env_alignment120.py::test_refuses_existing_symlink_without_following_or_creating_the_other[file-.env]",
    "tests/test_templates/test_heartbeat_program.py::test_dangling_new_link_never_falls_back",
)


def _pin(path: Path) -> dict:
    raw = path.read_bytes()
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def _platform() -> str:
    return sys.platform


def _plain_parents(path: Path) -> None:
    for parent in (path, *path.parents):
        try:
            info = parent.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("OUTPUT_ALIAS")
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("OUTPUT_PARENT_NOT_DIRECTORY")


def _prepare_output(path: Path) -> Path:
    if not path.is_absolute():
        raise ValueError("OUTPUT_MUST_BE_ABSOLUTE")
    path = Path(os.path.abspath(path))
    _plain_parents(path)
    # Extended Windows spellings can evade lexical containment even after
    # resolve(). Reject any existing ancestor with the checkout's physical ID.
    inside = False
    for parent in (path, *path.parents):
        try:
            if os.path.samefile(parent, ROOT):
                inside = True
                break
        except FileNotFoundError:
            continue
    if inside or path.is_relative_to(ROOT):
        raise ValueError("OUTPUT_INSIDE_CHECKOUT")
    path.mkdir(parents=True, exist_ok=False)
    _plain_parents(path)
    return path


def probe_symlinks(folder: Path) -> dict:
    """Probe the actual filesystem; results alone do not attest a Windows OS."""
    folder.mkdir()
    file_target = folder / "target.txt"
    file_target.write_bytes(b"SYNTHETIC_NATIVE_SYMLINK_PROBE")
    directory_target = folder / "target-directory"
    directory_target.mkdir()
    absent_target = folder / "absent.txt"
    rows = []
    for kind, target, is_directory in (
        ("file", file_target, False),
        ("directory", directory_target, True),
        ("dangling", absent_target, False),
    ):
        link = folder / ("link-" + kind)
        try:
            os.symlink(target, link, target_is_directory=is_directory)
            # Windows readlink can expose an extended substitution spelling;
            # resolve the ordinary link path instead of comparing raw spelling.
            correct = link.is_symlink() and link.resolve(strict=False) == target.resolve(strict=False)
            if kind == "file":
                correct = correct and link.read_bytes() == file_target.read_bytes()
            elif kind == "directory":
                correct = correct and link.is_dir()
            else:
                correct = correct and not link.exists() and not target.exists()
            rows.append({"kind": kind, "available": bool(correct)})
        except (OSError, NotImplementedError) as exc:
            rows.append({"kind": kind, "available": False, "error_type": type(exc).__name__,
                         "winerror": getattr(exc, "winerror", None), "errno": getattr(exc, "errno", None)})
    return {"status": "AVAILABLE" if all(row["available"] for row in rows) else "UNAVAILABLE", "probes": rows}


def _case_key(nodeid: str) -> tuple[str, str]:
    path, *parts = nodeid.split("::")
    module = path.removesuffix(".py").replace("/", ".")
    return (".".join((module, *parts[:-1])), parts[-1])


def validate_junit(path: Path, expected: tuple[str, ...] = NATIVE_SYMLINK_NODEIDS) -> dict:
    """Require exact testcase identities, not self-declared suite counts."""
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400 or info.st_size > 8 * 1024 * 1024:
            return {"status": "FAIL", "reason": "JUNIT_NOT_BOUNDED_REGULAR_FILE"}
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as exc:
        return {"status": "FAIL", "reason": "JUNIT_UNREADABLE", "error_type": type(exc).__name__}
    cases = list(root.iter("testcase"))
    if root.tag not in {"testsuite", "testsuites"}:
        return {"status": "FAIL", "reason": "JUNIT_ROOT_INVALID"}
    actual = Counter((case.get("classname"), case.get("name")) for case in cases)
    wanted = Counter(_case_key(node) for node in expected)
    rejected = {tag: sum(1 for _ in root.iter(tag)) for tag in ("failure", "error", "skipped")}
    counters_consistent = True
    for suite in (node for node in root.iter() if node.tag in {"testsuite", "testsuites"}):
        children = list(suite.iter("testcase"))
        observed = {"tests": len(children), **{key: sum(case.find(tag) is not None for case in children)
                    for key, tag in (("failures", "failure"), ("errors", "error"), ("skipped", "skipped"))}}
        for key, actual_count in observed.items():
            if key in suite.attrib:
                value = suite.attrib[key]
                counters_consistent = counters_consistent and value.isdecimal() and int(value) == actual_count
    exact = actual == wanted and len(expected) == len(set(expected))
    return {"status": "PASS" if exact and counters_consistent and not any(rejected.values()) else "FAIL",
            "identity_set_exact": exact, "tests": len(cases), "rejected_outcomes": rejected,
            "declared_counters_consistent": counters_consistent,
            "missing": [[*key, count] for key, count in sorted((wanted - actual).items())],
            "unexpected": [[*key, count] for key, count in sorted((actual - wanted).items(), key=lambda item: repr(item[0]))],
            "cases": [{"classname": case.get("classname"), "name": case.get("name")} for case in cases]}


def _sources() -> list[dict]:
    files = {node.split("::", 1)[0] for node in NATIVE_SYMLINK_NODEIDS}
    files.add("tools/windows_native_symlink_gate.py")
    return [{"relative": name, **_pin(ROOT / name)} for name in sorted(files)]


def test_environment(output: Path) -> dict[str, str]:
    env = dict(os.environ)
    for key in list(env):
        if any(part in key.upper() for part in ("TOKEN", "SECRET", "PASSWORD", "API_KEY")) or key.startswith(("SOULBOT_", "SOULACP_", "SOULRUN_")):
            env.pop(key, None)
    env.pop("PYTEST_ADDOPTS", None)
    env.update(PYTHONPATH=str(ROOT / "src") + os.pathsep + str(ROOT), PYTHONNOUSERSITE="1",
               PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", TEMP=str(output), TMP=str(output),
               HOME=str(output / "home"), USERPROFILE=str(output / "home"),
               CODEX_HOME=str(output / "codex"), CLAUDE_CONFIG_DIR=str(output / "claude"),
               CODEX_CLI="false", CLAUDE_CLI="false", GEMINI_CLI="false", OPENCODE_CLI="false",
               ENABLE_FALLBACK="false", ACP_ENABLE_FALLBACK="false", ACP_AUTO_APPROVE="false",
               SOULBOT_ACP_STREAM_TRACE="0")
    return env


def run_gate(output: Path) -> tuple[int, dict]:
    output = _prepare_output(output)
    report = {"schema": SCHEMA, "native_windows": _platform() == "win32", "expected_tests": len(NATIVE_SYMLINK_NODEIDS),
              "pytest_started": False, "source_before": _sources()}
    if not report["native_windows"]:
        report.update(status="ENV_UNQUALIFIED", reason="NATIVE_WINDOWS_REQUIRED")
        code = 2
    else:
        report["capability"] = probe_symlinks(output / "probe")
        if report["capability"]["status"] != "AVAILABLE":
            report.update(status="ENV_UNQUALIFIED", reason="NATIVE_SYMLINK_CAPABILITY_UNAVAILABLE")
            code = 2
        else:
            junit, log = output / "results.xml", output / "pytest.log"
            command = [sys.executable, "-B", "-X", "utf8", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                       "-m", "not live", *NATIVE_SYMLINK_NODEIDS, "--basetemp", str(output / "test-temp"),
                       "--junitxml", str(junit), "--log-file", str(output / "pytest-internal.log")]
            report["pytest_started"] = True
            with log.open("xb") as handle:
                result = subprocess.run(command, cwd=ROOT, env=test_environment(output), stdout=handle,
                                        stderr=subprocess.STDOUT, timeout=600)
            report.update(pytest_exit_code=result.returncode, command=command, log=_pin(log), validation=validate_junit(junit))
            if junit.is_file():
                report["junit"] = _pin(junit)
            code = 0 if result.returncode == 0 and report["validation"]["status"] == "PASS" else 1
            report.update(status="PASS" if code == 0 else "FAIL", reason="EXACT_NATIVE_GROUP_PASSED" if code == 0 else "TEST_GROUP_NOT_QUALIFIED")
    report["source_after"] = _sources()
    report["source_unchanged"] = report["source_before"] == report["source_after"]
    if not report["source_unchanged"]:
        code = 1
        report.update(status="FAIL", reason="TEST_SOURCE_CHANGED")
    with (output / "report.json").open("x", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return code, report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path, help="A new absolute output directory outside the checkout")
    options = parser.parse_args()
    try:
        code, report = run_gate(options.output_dir)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(json.dumps({"schema": SCHEMA, "status": "FAIL", "reason": "GATE_SETUP_OR_PROCESS_ERROR", "error_type": type(exc).__name__}))
        return 1
    print(json.dumps({key: report[key] for key in ("schema", "status", "reason", "native_windows", "pytest_started", "expected_tests", "source_unchanged")}))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
