"""Read-only repository size report and tracked-growth CI gate."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable

DEFAULT_MAX_TRACKED_BYTES = 25_000_000
DEFAULT_MAX_TRACKED_FILE_BYTES = 1_000_000
DEFAULT_MAX_TRACKED_GROWTH_BYTES = 3_000_000

_BUILD_CACHE_PARTS = {
    ".execution_cache",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".venv",
    ".ci-audit",
    "build",
    "dist",
    "htmlcov",
    "node_modules",
    "venv",
    "__pycache__",
}
_LOCAL_CONFIG_PARTS = {".claude", ".env"}
_REPOSITORY_METADATA_PARTS = {".git"}
_SNAPSHOT_PARTS = {
    ".evolution_snapshot",
    ".pipeline_cache",
    ".version_history",
    "snapshots",
}
_SNAPSHOT_FILES = {
    "pipeline_run_metadata.json",
    "protocol_alignment_result.json",
    "quality_baseline.json",
}


@dataclass(frozen=True, slots=True)
class SizeEntry:
    path: str
    bytes: int
    category: str
    tracked: bool


@dataclass(frozen=True, slots=True)
class SizeReport:
    root: str
    tracked_files: int
    tracked_bytes: int
    categories: dict[str, dict[str, int]]
    largest: tuple[SizeEntry, ...]
    base_ref: str | None = None
    base_tracked_bytes: int | None = None
    tracked_growth_bytes: int | None = None


def _run_git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(
        ["git", *args],
        cwd=root,
        stderr=subprocess.STDOUT,
    )


def _decode_paths(payload: bytes) -> list[str]:
    return [item.decode("utf-8", "surrogateescape") for item in payload.split(b"\0") if item]


def classify_path(path: str, *, tracked: bool) -> str:
    """Classify by ownership rather than by filename extension alone."""
    normalized = path.replace("\\", "/").strip("/")
    parts = tuple(part.lower() for part in normalized.split("/") if part)
    part_set = set(parts)
    name = parts[-1] if parts else ""

    if part_set & _LOCAL_CONFIG_PARTS:
        return "local_config"
    if part_set & _REPOSITORY_METADATA_PARTS:
        return "git_metadata"
    if part_set & _BUILD_CACHE_PARTS:
        return "build_cache"
    if part_set & _SNAPSHOT_PARTS or name in _SNAPSHOT_FILES:
        return "snapshot"
    if not tracked and (name.endswith(".bak") or ".backup" in name):
        return "manual_backup"
    if not tracked and (
        "data" in part_set
        or "memory" in part_set
        or name.endswith((".db", ".sqlite", ".jsonl", ".log", ".pid"))
    ):
        return "runtime_data"
    if (
        normalized.startswith("src/soulbot/server/static/")
        or normalized.startswith("examples/simple/Soul_Agent/aiap/")
        or normalized.startswith("examples/simple/Soul_Agent/soulbot_execute_engine_aiap/")
    ):
        return "generated_mirror"
    if tracked:
        return "tracked_source"
    return "untracked_other"


def _path_size(path: Path) -> int:
    try:
        if path.is_symlink():
            return path.lstat().st_size
        if path.is_file():
            return path.stat().st_size
        if not path.is_dir():
            return 0
    except OSError:
        return 0

    total = 0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            total += entry.stat(follow_symlinks=False).st_size
                        elif entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _tracked_entries(root: Path) -> list[SizeEntry]:
    entries: list[SizeEntry] = []
    for relative in _decode_paths(_run_git(root, "ls-files", "-z")):
        size = _path_size(root / relative)
        entries.append(
            SizeEntry(
                path=relative.replace("\\", "/"),
                bytes=size,
                category=classify_path(relative, tracked=True),
                tracked=True,
            )
        )
    return entries


def _other_entries(root: Path) -> list[SizeEntry]:
    paths: set[str] = set()
    for args in (
        ("ls-files", "--others", "--exclude-standard", "--directory", "-z"),
        (
            "ls-files",
            "--others",
            "--ignored",
            "--exclude-standard",
            "--directory",
            "-z",
        ),
    ):
        paths.update(_decode_paths(_run_git(root, *args)))
    if (root / ".git").exists():
        paths.add(".git/")

    normalized_paths = {relative.replace("\\", "/") for relative in paths}
    sizes = {relative: _path_size(root / relative) for relative in normalized_paths}
    direct_children: dict[str, list[str]] = defaultdict(list)
    ordered = sorted(
        normalized_paths,
        key=lambda relative: (relative.count("/"), len(relative)),
    )
    seen: list[str] = []
    for relative in ordered:
        parents = [
            candidate for candidate in seen if relative.startswith(candidate.rstrip("/") + "/")
        ]
        if parents:
            direct_parent = max(parents, key=len)
            direct_children[direct_parent].append(relative)
        seen.append(relative)

    entries = []
    for relative in sorted(normalized_paths):
        residual_size = max(
            0,
            sizes[relative] - sum(sizes[child] for child in direct_children[relative]),
        )
        if residual_size == 0:
            continue
        entries.append(
            SizeEntry(
                path=relative,
                bytes=residual_size,
                category=classify_path(relative, tracked=False),
                tracked=False,
            )
        )
    return entries


def _tree_size(root: Path, ref: str) -> int:
    payload = _run_git(root, "ls-tree", "-r", "-l", "-z", ref)
    total = 0
    for record in payload.split(b"\0"):
        if not record:
            continue
        metadata, _, _path = record.partition(b"\t")
        fields = metadata.split()
        if len(fields) < 4 or fields[3] == b"-":
            continue
        total += int(fields[3])
    return total


def build_report(
    root: Path,
    *,
    include_worktree: bool = True,
    base_ref: str | None = None,
    largest_count: int = 20,
) -> SizeReport:
    """Build a deterministic report without changing the index or files."""
    resolved = root.resolve()
    tracked = _tracked_entries(resolved)
    entries = [*tracked]
    if include_worktree:
        entries.extend(_other_entries(resolved))

    categories: dict[str, dict[str, int]] = defaultdict(lambda: {"files": 0, "bytes": 0})
    for entry in entries:
        categories[entry.category]["files"] += 1
        categories[entry.category]["bytes"] += entry.bytes

    tracked_bytes = sum(entry.bytes for entry in tracked)
    base_bytes = _tree_size(resolved, base_ref) if base_ref else None
    return SizeReport(
        root=str(resolved),
        tracked_files=len(tracked),
        tracked_bytes=tracked_bytes,
        categories=dict(sorted(categories.items())),
        largest=tuple(sorted(entries, key=lambda item: item.bytes, reverse=True)[:largest_count]),
        base_ref=base_ref,
        base_tracked_bytes=base_bytes,
        tracked_growth_bytes=(tracked_bytes - base_bytes) if base_bytes is not None else None,
    )


def check_report(
    report: SizeReport,
    *,
    max_tracked_bytes: int = DEFAULT_MAX_TRACKED_BYTES,
    max_file_bytes: int = DEFAULT_MAX_TRACKED_FILE_BYTES,
    max_growth_bytes: int = DEFAULT_MAX_TRACKED_GROWTH_BYTES,
) -> list[str]:
    """Return stable findings; an empty list means the CI gate passes."""
    findings: list[str] = []
    if report.tracked_bytes > max_tracked_bytes:
        findings.append(f"tracked total {report.tracked_bytes} exceeds {max_tracked_bytes} bytes")
    oversized = [
        entry for entry in report.largest if entry.tracked and entry.bytes > max_file_bytes
    ]
    for entry in oversized:
        findings.append(f"tracked file {entry.path} is {entry.bytes} bytes; limit {max_file_bytes}")
    growth = report.tracked_growth_bytes
    if growth is not None and growth > max_growth_bytes:
        findings.append(
            f"tracked growth {growth} exceeds {max_growth_bytes} bytes "
            f"relative to {report.base_ref}"
        )
    return findings


def _format_bytes(value: int) -> str:
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    amount = float(value)
    for unit in units:
        if amount < 1024 or unit == units[-1]:
            return f"{amount:.1f} {unit}"
        amount /= 1024
    return f"{value} B"


def _render_text(report: SizeReport, findings: Iterable[str]) -> str:
    lines = [
        f"Tracked: {report.tracked_files} files, {_format_bytes(report.tracked_bytes)}",
    ]
    if report.tracked_growth_bytes is not None:
        lines.append(
            f"Tracked growth vs {report.base_ref}: {_format_bytes(report.tracked_growth_bytes)}"
        )
    lines.append("Categories:")
    for category, values in report.categories.items():
        lines.append(f"  {category:18} {values['files']:6d}  {_format_bytes(values['bytes'])}")
    lines.append("Largest entries:")
    for entry in report.largest:
        lines.append(f"  {_format_bytes(entry.bytes):>10}  {entry.category:18}  {entry.path}")
    listed_findings = list(findings)
    lines.append(f"Gate findings: {len(listed_findings)}")
    lines.extend(f"  - {finding}" for finding in listed_findings)
    return "\n".join(lines)


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--tracked-only", action="store_true")
    parser.add_argument("--base-ref")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--max-tracked-bytes",
        type=_positive_int,
        default=DEFAULT_MAX_TRACKED_BYTES,
    )
    parser.add_argument(
        "--max-file-bytes",
        type=_positive_int,
        default=DEFAULT_MAX_TRACKED_FILE_BYTES,
    )
    parser.add_argument(
        "--max-growth-bytes",
        type=_positive_int,
        default=DEFAULT_MAX_TRACKED_GROWTH_BYTES,
    )
    args = parser.parse_args()

    report = build_report(
        args.root,
        include_worktree=not args.tracked_only,
        base_ref=args.base_ref,
    )
    findings = check_report(
        report,
        max_tracked_bytes=args.max_tracked_bytes,
        max_file_bytes=args.max_file_bytes,
        max_growth_bytes=args.max_growth_bytes,
    )
    if args.json:
        payload = asdict(report)
        payload["findings"] = findings
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(_render_text(report, findings))
    return 1 if args.check and findings else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "DEFAULT_MAX_TRACKED_BYTES",
    "DEFAULT_MAX_TRACKED_FILE_BYTES",
    "DEFAULT_MAX_TRACKED_GROWTH_BYTES",
    "SizeEntry",
    "SizeReport",
    "build_report",
    "check_report",
    "classify_path",
    "main",
]
