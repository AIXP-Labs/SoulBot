"""Project metadata and public installation-contract tests."""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


ROOT = Path(__file__).resolve().parents[1]
AIBP_TOOLS = (
    ROOT
    / "examples"
    / "simple"
    / "aiap_store"
    / "soulbot_aibp_bot_aiap"
    / "python_tools"
)
PUBLIC_INSTALL_DOCS = (
    "README.md",
    "README_CN.md",
    "GUIDE.md",
    "INSTALL.md",
    "DEPENDENCIES.md",
    "DEPENDENCIES_CN.md",
)
EXTRAS_RE = re.compile(r"\.\[([a-z0-9_, -]+)\]", re.IGNORECASE)


def _declared_extras() -> set[str]:
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return set(metadata["project"]["optional-dependencies"])


def test_public_install_commands_reference_only_declared_extras():
    declared = _declared_extras()
    unknown: dict[str, set[str]] = {}

    for relative_path in PUBLIC_INSTALL_DOCS:
        text = (ROOT / relative_path).read_text(encoding="utf-8")
        referenced = {
            item.strip()
            for line in text.splitlines()
            if "pip install -e" in line
            for group in EXTRAS_RE.findall(line)
            for item in group.split(",")
            if item.strip()
        }
        missing = referenced - declared
        if missing:
            unknown[relative_path] = missing

    assert unknown == {}


def test_unimplemented_distributed_backends_are_not_advertised_as_extras():
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    extras = metadata["project"]["optional-dependencies"]

    assert "distributed" not in extras
    assert not any(
        dependency.lower().startswith(("redis", "asyncpg"))
        for dependencies in extras.values()
        for dependency in dependencies
    )


def test_codex_acp_external_cli_floor_is_documented_consistently():
    install = 'npm install -g "@agentclientprotocol/codex-acp@>=2.16.1"'
    for relative_path in (*PUBLIC_INSTALL_DOCS, "start.py"):
        assert install in (ROOT / relative_path).read_text(encoding="utf-8")

    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert not any(
        "codex-acp" in dependency for dependency in metadata["project"]["dependencies"]
    )


def test_claude_agent_acp_adapter_floor_is_documented_consistently():
    install = 'npm install -g "@agentclientprotocol/claude-agent-acp@>=0.118.1"'
    for relative_path in (*PUBLIC_INSTALL_DOCS, "start.py"):
        assert install in (ROOT / relative_path).read_text(encoding="utf-8")

    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert not any(
        "claude-agent-acp" in dependency
        for dependency in metadata["project"]["dependencies"]
    )


def test_claude_code_external_cli_override_is_documented_as_optional():
    optional_override = re.compile(r"optional (?:Claude Code CLI )?override|可选覆盖", re.IGNORECASE)
    for relative_path in PUBLIC_INSTALL_DOCS:
        text = (ROOT / relative_path).read_text(encoding="utf-8")
        assert optional_override.search(text), relative_path
        assert "`CLAUDE_CODE_EXECUTABLE`" in text, relative_path
        assert "`claude-agent-acp --cli auth login`" in text, relative_path

    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert not any(
        "claude-code" in dependency for dependency in metadata["project"]["dependencies"]
    )


def test_canonical_quota_diagnostics_are_gitignored_at_repo_root():
    patterns = {
        line.strip()
        for line in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }

    assert {
        "/quota_payload_capture.json",
        "/quota_capture.json",
        "/quota-capture.json",
    } <= patterns


def test_aibp_uv_lock_metadata_matches_declared_direct_dependencies():
    project = tomllib.loads(
        (AIBP_TOOLS / "pyproject.toml").read_text(encoding="utf-8")
    )
    lock = tomllib.loads((AIBP_TOOLS / "uv.lock").read_text(encoding="utf-8"))

    declarations = list(project["project"]["dependencies"])
    for dependencies in project["project"]["optional-dependencies"].values():
        declarations.extend(dependencies)

    expected: dict[str, str] = {}
    for declaration in declarations:
        match = re.fullmatch(r"([A-Za-z0-9_.-]+)(.*)", declaration)
        assert match is not None
        expected[match.group(1).lower().replace("_", "-")] = match.group(2)

    root_package = next(
        package
        for package in lock["package"]
        if package["name"] == project["project"]["name"]
    )
    actual = {
        dependency["name"]: dependency.get("specifier", "")
        for dependency in root_package["metadata"]["requires-dist"]
    }

    assert actual == expected


def _runtime_requirement(name: str) -> Requirement:
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    matches = [
        requirement
        for text in metadata["project"]["dependencies"]
        if canonicalize_name((requirement := Requirement(text)).name) == name
    ]
    assert len(matches) == 1
    return matches[0]


@pytest.mark.parametrize("name,floor", [("soulacp", "0.2.7"), ("soulrun", "1.0.4")])
def test_soul_dependencies_use_the_approved_minimum_without_upper_bound(name, floor):
    requirement = _runtime_requirement(name)
    assert str(requirement.specifier) == f">={floor}"
    assert requirement.marker is None and requirement.url is None and not requirement.extras


@pytest.mark.parametrize(
    "name,version,accepted",
    [
        ("soulacp", "0.2.0", False),
        ("soulacp", "0.2.4", False),
        ("soulacp", "0.2.5rc1", False),
        ("soulacp", "0.2.5", False),
        ("soulacp", "0.2.6rc1", False),
        ("soulacp", "0.2.6", False),
        ("soulacp", "0.2.6+codex259", False),
        ("soulacp", "0.2.7rc1", False),
        ("soulacp", "0.2.7", True),
        ("soulacp", "0.3.0", True),
        ("soulacp", "1.0.0", True),
        ("soulrun", "0.0.1", False),
        ("soulrun", "0.9.9", False),
        ("soulrun", "1.0.0rc1", False),
        ("soulrun", "1.0.0", False),
        ("soulrun", "1.0.1rc1", False),
        ("soulrun", "1.0.1", False),
        ("soulrun", "1.0.2", False),
        ("soulrun", "1.0.3rc1", False),
        ("soulrun", "1.0.3", False),
        ("soulrun", "1.0.4rc1", False),
        ("soulrun", "1.0.4", True),
        ("soulrun", "1.0.5", True),
        ("soulrun", "2.0.0", True),
    ],
)
def test_soul_dependency_version_selection_contract(name, version, accepted):
    assert _runtime_requirement(name).specifier.contains(version) is accepted


@pytest.mark.parametrize("document", ["DEPENDENCIES.md", "DEPENDENCIES_CN.md"])
@pytest.mark.parametrize("name,floor", [("soulacp", "0.2.7"), ("soulrun", "1.0.4")])
def test_bilingual_soul_dependency_floors_match_metadata(document, name, floor):
    text = (ROOT / document).read_text(encoding="utf-8")
    rows = [line for line in text.splitlines() if line.startswith(f"| {name} |")]
    assert rows == [f"| {name} | `>={floor}` | {floor} |"]
    assert str(_runtime_requirement(name).specifier) == f">={floor}"


def test_soulrun_lock_and_install_instructions_match_runtime_requirement():
    requirement = _runtime_requirement("soulrun")
    packages = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]
    bot, = (p for p in packages if p["name"] == "soulbot")
    executor, = (p for p in packages if p["name"] == "soulrun")
    entries = [r for r in bot["metadata"]["requires-dist"] if r["name"] == "soulrun"]
    assert entries == [{"name": "soulrun", "specifier": str(requirement.specifier)}]
    assert requirement.specifier.contains(executor["version"])
    assert executor["source"] == {"registry": "https://pypi.org/simple"}
    for path in (*PUBLIC_INSTALL_DOCS, "SECURITY.md"):
        assert str(requirement) in (ROOT / path).read_text(encoding="utf-8"), path


def test_opentelemetry_api_security_floor_keeps_exporters_optional():
    api = _runtime_requirement("opentelemetry-api")
    assert {str(bound) for bound in api.specifier} == {">=1.45.2", "<2"}
    assert api.marker is None

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    core = {Requirement(declaration).name for declaration in project["dependencies"]}
    extra = {Requirement(declaration).name for declaration in project["optional-dependencies"]["observability"]}
    assert extra == {
        "opentelemetry-sdk",
        "opentelemetry-exporter-otlp-proto-grpc",
        "opentelemetry-exporter-otlp-proto-http",
    }
    assert core.isdisjoint(extra)
