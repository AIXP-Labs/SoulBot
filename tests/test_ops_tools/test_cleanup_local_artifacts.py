"""Safety and behavior tests for local artifact cleanup."""

from __future__ import annotations

import subprocess
from pathlib import Path

from tools.cleanup_local_artifacts import (
    cleanup_local_artifacts,
    scan_local_artifacts,
)


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )


def _write(path: Path, content: bytes = b"x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def _repository(tmp_path: Path) -> Path:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "test@example.invalid")
    _git(tmp_path, "config", "user.name", "SoulBot Test")
    (tmp_path / ".gitignore").write_text(
        "\n".join(
            (
                "__pycache__/",
                ".pytest_cache/",
                ".execution_cache/",
                ".evolution_snapshot/",
                ".pipeline_cache/",
                ".version_history/",
                "*.egg-info/",
                ".ci-audit/",
                ".ci-release-venv/",
                ".wheel-smoke/",
                ".venv/",
                "node_modules/",
                "build/",
                "dist/",
                ".coverage",
                ".claude/",
                "data/",
                "*.bak",
                "*.log",
            )
        ),
        encoding="utf-8",
    )
    (tmp_path / "source.py").write_text("pass\n", encoding="utf-8")
    _git(tmp_path, "add", ".gitignore", "source.py")
    _git(tmp_path, "commit", "-m", "base")
    return tmp_path


def test_preview_groups_reproducible_artifacts_and_preserves_private_data(tmp_path):
    root = _repository(tmp_path)
    _write(root / "pkg" / "__pycache__" / "module.pyc", b"cache")
    _write(root / ".execution_cache" / "run.json", b"execution")
    _write(root / ".evolution_snapshot" / "v1" / "main.json", b"snapshot")
    _write(root / ".pipeline_cache" / "stage.json", b"pipeline")
    _write(root / ".version_history" / "v1.json", b"history")
    _write(root / ".ci-audit" / "Lib" / "site-packages" / "audit.py", b"audit")
    _write(root / ".ci-release-venv" / "Scripts" / "python.exe", b"release")
    _write(root / ".wheel-smoke" / "Scripts" / "python.exe", b"wheel")
    _write(root / ".venv" / "bin" / "python", b"environment")
    _write(root / "frontend" / "node_modules" / "pkg" / "index.js", b"node")
    _write(root / "dist" / "artifact.whl", b"wheel")
    _write(root / ".coverage", b"coverage")
    _write(root / ".claude" / "__pycache__" / "private.pyc", b"private")
    _write(root / "data" / "__pycache__" / "runtime.pyc", b"runtime")
    _write(root / "manual.bak", b"backup")
    _write(root / "service.log", b"log")

    artifacts = scan_local_artifacts(
        root,
        include_dependencies=True,
        include_build=True,
    )

    paths = {item.path for item in artifacts if item.eligible}
    assert paths == {
        ".coverage",
        ".ci-audit",
        ".ci-release-venv",
        ".wheel-smoke",
        ".venv",
        "dist",
        "frontend/node_modules",
        "pkg/__pycache__",
    }
    assert (root / ".execution_cache").exists()
    assert (root / ".evolution_snapshot").exists()
    assert (root / ".pipeline_cache").exists()
    assert (root / ".version_history").exists()
    assert (root / ".claude" / "__pycache__" / "private.pyc").exists()
    assert (root / "data" / "__pycache__" / "runtime.pyc").exists()


def test_execute_requires_explicit_dependency_and_build_scopes(tmp_path):
    root = _repository(tmp_path)
    _write(root / ".pytest_cache" / "state", b"cache")
    _write(root / ".ci-audit" / "Lib" / "site-packages" / "audit.py", b"audit")
    _write(root / ".ci-release-venv" / "Scripts" / "python.exe", b"release")
    _write(root / ".wheel-smoke" / "Scripts" / "python.exe", b"wheel")
    _write(root / ".venv" / "bin" / "python", b"environment")
    _write(root / "frontend" / "node_modules" / "pkg" / "index.js", b"node")
    _write(root / "build" / "artifact", b"build")
    _write(root / "manual.bak", b"backup")

    cache_result = cleanup_local_artifacts(root, execute=True)

    assert {item.path for item in cache_result.deleted} == {".pytest_cache"}
    assert not (root / ".pytest_cache").exists()
    assert (root / ".ci-audit").exists()
    assert (root / ".ci-release-venv").exists()
    assert (root / ".wheel-smoke").exists()
    assert (root / ".venv").exists()
    assert (root / "frontend" / "node_modules").exists()
    assert (root / "build").exists()
    assert (root / "manual.bak").exists()

    full_result = cleanup_local_artifacts(
        root,
        execute=True,
        include_dependencies=True,
        include_build=True,
    )

    assert {item.path for item in full_result.deleted} == {
        ".ci-audit",
        ".ci-release-venv",
        ".wheel-smoke",
        ".venv",
        "build",
        "frontend/node_modules",
    }
    assert (root / "manual.bak").exists()


def test_tracked_content_is_never_eligible(tmp_path):
    root = _repository(tmp_path)
    tracked_cache = root / "pkg" / "__pycache__" / "keep.pyc"
    _write(tracked_cache, b"tracked")
    _git(root, "add", "-f", "pkg/__pycache__/keep.pyc")
    _git(root, "commit", "-m", "tracked cache fixture")

    artifacts = scan_local_artifacts(root)

    assert len(artifacts) == 1
    assert artifacts[0].path == "pkg/__pycache__"
    assert not artifacts[0].eligible
    assert artifacts[0].reason == "contains tracked files"

    result = cleanup_local_artifacts(root, execute=True)
    assert result.deleted == ()
    assert tracked_cache.exists()


def test_execution_temp_cleanup_is_explicit_and_completed_only(tmp_path):
    root = _repository(tmp_path)
    completed = root / "pkg" / ".execution_cache" / "25"
    active = root / "pkg" / ".execution_cache" / "26"
    _write(
        completed / "_index.json",
        b'{"status":"completed","current_node":null}',
    )
    _write(completed / "_tmp_private.json", b"temporary")
    _write(completed / "node.json", b"evidence")
    _write(
        active / "_index.json",
        b'{"status":"in_progress","current_node":"Start"}',
    )
    _write(active / "_tmp_active.json", b"active")

    default_paths = {item.path for item in scan_local_artifacts(root)}
    explicit = scan_local_artifacts(root, include_execution_temp=True)
    explicit_paths = {item.path for item in explicit if item.eligible}

    assert default_paths == set()
    assert explicit_paths == {"pkg/.execution_cache/25/_tmp_private.json"}

    result = cleanup_local_artifacts(
        root,
        execute=True,
        include_execution_temp=True,
    )

    assert {item.path for item in result.deleted} == explicit_paths
    assert not (completed / "_tmp_private.json").exists()
    assert (completed / "_index.json").exists()
    assert (completed / "node.json").exists()
    assert (active / "_tmp_active.json").exists()
