"""Preview or remove reproducible local artifacts without touching source data."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


_CACHE_DIRECTORIES = frozenset(
    {
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".hypothesis",
        ".tox",
        ".nox",
        "htmlcov",
    }
)
_DEPENDENCY_DIRECTORIES = frozenset(
    {
        ".ci-audit",
        ".ci-release-venv",
        ".wheel-smoke",
        ".venv",
        "venv",
        "env",
        "node_modules",
    }
)
_BUILD_DIRECTORIES = frozenset({"build", "dist"})
_CACHE_FILES = frozenset({".coverage", ".ds_store", "thumbs.db", "desktop.ini"})
_PROTECTED_DIRECTORIES = frozenset(
    {
        ".git",
        ".claude",
        ".execution_cache",
        ".evolution_snapshot",
        ".pipeline_cache",
        ".version_history",
        "data",
        "memory",
    }
)


@dataclass(frozen=True, slots=True)
class LocalArtifact:
    path: str
    bytes: int
    files: int
    category: str
    eligible: bool
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class CleanupResult:
    root: str
    artifacts: tuple[LocalArtifact, ...]
    deleted: tuple[LocalArtifact, ...]

    @property
    def reclaimable_bytes(self) -> int:
        return sum(item.bytes for item in self.artifacts if item.eligible)

    @property
    def deleted_bytes(self) -> int:
        return sum(item.bytes for item in self.deleted)


def _run_git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        check=False,
        capture_output=True,
    )


def find_repo_root(start: Path) -> Path:
    """Resolve the enclosing Git worktree root or raise a clear error."""
    resolved = start.resolve()
    result = _run_git(resolved, "rev-parse", "--show-toplevel")
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise ValueError(f"not inside a Git worktree: {resolved}: {detail}")
    return Path(result.stdout.decode("utf-8", "surrogateescape").strip()).resolve()


def _candidate_category(name: str) -> str | None:
    normalized = name.casefold()
    if normalized in _CACHE_DIRECTORIES or normalized.endswith(".egg-info"):
        return "cache"
    if normalized in _DEPENDENCY_DIRECTORIES:
        return "dependency"
    if normalized in _BUILD_DIRECTORIES:
        return "build"
    return None


def _iter_candidates(
    root: Path,
    *,
    include_dependencies: bool,
    include_build: bool,
    include_execution_temp: bool,
):
    for current, directory_names, file_names in os.walk(root, followlinks=False):
        current_path = Path(current)
        retained_directories: list[str] = []
        for name in directory_names:
            normalized = name.casefold()
            if normalized in _PROTECTED_DIRECTORIES:
                if normalized == ".execution_cache" and include_execution_temp:
                    yield from _iter_completed_execution_temp_files(current_path / name)
                continue
            category = _candidate_category(name)
            if category is None:
                retained_directories.append(name)
                continue
            enabled = (
                category == "cache"
                or category == "dependency"
                and include_dependencies
                or category == "build"
                and include_build
            )
            if enabled:
                yield current_path / name, category
        directory_names[:] = retained_directories

        for name in file_names:
            normalized = name.casefold()
            if normalized in _CACHE_FILES or normalized.endswith((".pyc", ".pyo")):
                yield current_path / name, "cache"


def _iter_completed_execution_temp_files(execution_root: Path):
    """Yield disposable temp files without traversing execution evidence."""
    try:
        cache_directories = tuple(execution_root.iterdir())
    except OSError:
        return
    for cache_dir in cache_directories:
        if not cache_dir.is_dir() or cache_dir.is_symlink():
            continue
        index_path = cache_dir / "_index.json"
        try:
            index = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if index.get("status") != "completed" or index.get("current_node") is not None:
            continue
        try:
            children = tuple(cache_dir.iterdir())
        except OSError:
            continue
        for path in children:
            name = path.name.casefold()
            if path.is_file() and not path.is_symlink() and (
                name.startswith("_tmp_") or name.endswith(".tmp")
            ):
                yield path, "execution-temp"


def _measure(path: Path) -> tuple[int, int]:
    if path.is_symlink() or path.is_file():
        try:
            return path.lstat().st_size, 1
        except OSError:
            return 0, 0

    total_bytes = 0
    total_files = 0
    for current, directory_names, file_names in os.walk(path, followlinks=False):
        current_path = Path(current)
        directory_names[:] = [
            name for name in directory_names if not (current_path / name).is_symlink()
        ]
        for name in file_names:
            try:
                total_bytes += (current_path / name).lstat().st_size
                total_files += 1
            except OSError:
                continue
    return total_bytes, total_files


def _has_tracked_files(root: Path, relative: str) -> bool:
    literal_pathspec = f":(top,literal){relative}"
    result = _run_git(root, "ls-files", "-z", "--", literal_pathspec)
    return bool(result.stdout)


def _is_ignored(root: Path, relative: str) -> bool:
    return _run_git(root, "check-ignore", "-q", "--", relative).returncode == 0


def _validate_candidate(
    root: Path,
    path: Path,
    category: str,
) -> str | None:
    try:
        relative_path = path.absolute().relative_to(root)
    except ValueError:
        return "outside repository"
    relative = relative_path.as_posix()
    if path.is_symlink():
        return "symbolic link"
    try:
        resolved = path.resolve()
        resolved.relative_to(root)
    except (OSError, ValueError):
        return "resolves outside repository"
    if _has_tracked_files(root, relative):
        return "contains tracked files"
    if not _is_ignored(root, relative):
        return "not ignored by Git"
    if category == "dependency":
        try:
            active_prefix = Path(sys.prefix).resolve()
            active_prefix.relative_to(resolved)
        except (OSError, ValueError):
            pass
        else:
            return "active Python environment"
    return None


def scan_local_artifacts(
    root: Path,
    *,
    include_dependencies: bool = False,
    include_build: bool = False,
    include_execution_temp: bool = False,
) -> tuple[LocalArtifact, ...]:
    """Return deterministic cleanup candidates and their safety status."""
    repo_root = find_repo_root(root)
    artifacts: list[LocalArtifact] = []
    for path, category in _iter_candidates(
        repo_root,
        include_dependencies=include_dependencies,
        include_build=include_build,
        include_execution_temp=include_execution_temp,
    ):
        relative = path.relative_to(repo_root).as_posix()
        reason = _validate_candidate(repo_root, path, category)
        size, files = _measure(path)
        artifacts.append(
            LocalArtifact(
                path=relative,
                bytes=size,
                files=files,
                category=category,
                eligible=reason is None,
                reason=reason,
            )
        )
    return tuple(sorted(artifacts, key=lambda item: (-item.bytes, item.path)))


def _remove_readonly(function, path: str, _error) -> None:
    os.chmod(path, stat.S_IWRITE)
    function(path)


def cleanup_local_artifacts(
    root: Path,
    *,
    execute: bool = False,
    include_dependencies: bool = False,
    include_build: bool = False,
    include_execution_temp: bool = False,
) -> CleanupResult:
    """Preview cleanup by default; delete only revalidated eligible candidates."""
    repo_root = find_repo_root(root)
    artifacts = scan_local_artifacts(
        repo_root,
        include_dependencies=include_dependencies,
        include_build=include_build,
        include_execution_temp=include_execution_temp,
    )
    deleted: list[LocalArtifact] = []
    if execute:
        for artifact in artifacts:
            if not artifact.eligible:
                continue
            path = repo_root / artifact.path
            reason = _validate_candidate(repo_root, path, artifact.category)
            if reason is not None:
                raise RuntimeError(f"cleanup safety status changed for {artifact.path}: {reason}")
            if path.is_dir():
                shutil.rmtree(path, onerror=_remove_readonly)
            else:
                path.unlink()
            deleted.append(artifact)
    return CleanupResult(
        root=str(repo_root),
        artifacts=artifacts,
        deleted=tuple(deleted),
    )


def _format_bytes(value: int) -> str:
    amount = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if amount < 1024 or unit == "TiB":
            return f"{amount:.1f} {unit}"
        amount /= 1024
    return f"{value} B"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument(
        "--execute",
        action="store_true",
        help="delete eligible artifacts; the default is a read-only preview",
    )
    parser.add_argument(
        "--include-dependencies",
        action="store_true",
        help=(
            "include temporary CI/release environments, .venv, venv, env, "
            "and node_modules directories"
        ),
    )
    parser.add_argument(
        "--include-build",
        action="store_true",
        help="include ignored build and dist directories",
    )
    parser.add_argument(
        "--include-execution-temp",
        action="store_true",
        help=(
            "include only _tmp_* and *.tmp files directly inside completed, "
            "idle .execution_cache runs; preserve indexes and node evidence"
        ),
    )
    args = parser.parse_args()

    try:
        result = cleanup_local_artifacts(
            args.root,
            execute=args.execute,
            include_dependencies=args.include_dependencies,
            include_build=args.include_build,
            include_execution_temp=args.include_execution_temp,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(2, f"error: {exc}\n")

    mode = "execute" if args.execute else "dry-run"
    print(f"Mode: {mode}")
    print(f"Repository: {result.root}")
    for artifact in result.artifacts:
        status = "eligible" if artifact.eligible else f"skip: {artifact.reason}"
        print(
            f"  {_format_bytes(artifact.bytes):>10}  "
            f"{artifact.category:10}  {status:28}  {artifact.path}"
        )
    print(
        f"Eligible: {sum(item.eligible for item in result.artifacts)} artifacts, "
        f"{_format_bytes(result.reclaimable_bytes)}"
    )
    if args.execute:
        print(f"Deleted: {len(result.deleted)} artifacts, {_format_bytes(result.deleted_bytes)}")
    else:
        print("No files were deleted. Add --execute after reviewing this list.")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "CleanupResult",
    "LocalArtifact",
    "cleanup_local_artifacts",
    "find_repo_root",
    "main",
    "scan_local_artifacts",
]
