"""Validate repository Markdown links and release-hygiene boundaries.

The default scan covers every tracked Markdown document while excluding
append-only protocol snapshots and generated output directories.  Explicit
paths can be supplied for focused checks or tests.

Usage::

    python -m tools.check_docs
    python -m tools.check_docs README.md docs src/soulbot/docs
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import html
import json
import re
import string
import subprocess
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO
from urllib.parse import unquote, urlsplit

DOC_SUFFIXES = {".md", ".mdx"}
INTEGRITY_MANIFEST_NAME = "MANIFEST.sha256.json"
SKIP_DIR_NAMES = {
    ".evolution_snapshot",
    ".execution_cache",
    ".git",
    ".pipeline_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    ".version_history",
    "build",
    "dist",
    "node_modules",
    "out",
}

_FENCE_RE = re.compile(r"^ {0,3}(?P<marker>`{3,}|~{3,})(?P<rest>.*)$")
_INLINE_LINK_RE = re.compile(
    r"!?\[[^\]\r\n]*\]\(\s*(?P<target><[^>\r\n]+>|[^)\s]+)",
)
_REFERENCE_LINK_RE = re.compile(
    r"^\s*\[[^\]\r\n]+\]:\s*(?P<target><[^>\r\n]+>|\S+)",
    re.MULTILINE,
)
_HTML_LINK_RE = re.compile(
    r"\b(?:href|src)\s*=\s*[\"'](?P<target>[^\"']+)[\"']",
    re.IGNORECASE,
)
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", re.MULTILINE)
_EXPLICIT_ANCHOR_RE = re.compile(
    r"<(?:a|span)\b[^>]*\b(?:id|name)\s*=\s*[\"']([^\"']+)[\"'][^>]*>",
    re.IGNORECASE,
)

_WINDOWS_LOCAL_PATH_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])[A-Z]:[\\/](?:Users|newworkspace|workspace)[\\/]"
)
_POSIX_HOME_PATH_RE = re.compile(r"(?<![A-Za-z0-9])/(?:Users|home)/[^/\s]+/")
_WINDOWS_ABSOLUTE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_SHA256_RE = re.compile(r"^[A-Fa-f0-9]{64}$")
_SECRET_PATTERNS = {
    "pypi token": re.compile(r"(?<![A-Za-z0-9_-])pypi-AgEI[A-Za-z0-9_-]{20,}"),
    "OpenAI key": re.compile(
        r"(?<![A-Za-z0-9_-])sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}"
    ),
    "GitHub token": re.compile(
        r"(?<![A-Za-z0-9_])gh(?:p|o|u|s|r)_[A-Za-z0-9]{30,}"
    ),
    "private key": re.compile(
        r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"
    ),
}


@dataclass(frozen=True, order=True)
class Finding:
    """One documentation validation failure."""

    path: Path
    line: int
    kind: str
    detail: str


def _write_console(text: str, *, stream: TextIO | None = None) -> None:
    """Write through narrow Windows consoles without crashing on Unicode."""
    output = stream or sys.stdout
    encoding = getattr(output, "encoding", None) or "utf-8"
    safe_text = text.encode(encoding, errors="backslashreplace").decode(encoding)
    output.write(f"{safe_text}\n")


def _line_number(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def _without_fenced_code(text: str) -> str:
    """Blank fenced-code content while preserving line numbers and offsets."""
    output: list[str] = []
    fence: str | None = None
    for line in text.splitlines(keepends=True):
        content = line.rstrip("\r\n")
        match = _FENCE_RE.match(content)
        marker = match.group("marker") if match else None
        if fence is None and marker is not None:
            fence = marker
            output.append(" " * (len(line.rstrip("\r\n"))))
            output.append(line[len(line.rstrip("\r\n")):])
            continue
        if fence is not None:
            if (
                marker is not None
                and marker[0] == fence[0]
                and len(marker) >= len(fence)
                and not match.group("rest").strip()
            ):
                fence = None
            output.append(" " * (len(line.rstrip("\r\n"))))
            output.append(line[len(line.rstrip("\r\n")):])
            continue
        output.append(line)
    return "".join(output)


def _unclosed_fence_line(text: str) -> int | None:
    """Return the opening line of an unterminated Markdown fence, if any."""
    fence: str | None = None
    opening_line = 0
    for line_number, line in enumerate(text.splitlines(), start=1):
        match = _FENCE_RE.match(line)
        if match is None:
            continue
        marker = match.group("marker")
        if fence is None:
            fence = marker
            opening_line = line_number
            continue
        if (
            marker[0] == fence[0]
            and len(marker) >= len(fence)
            and not match.group("rest").strip()
        ):
            fence = None
            opening_line = 0
    return opening_line or None


def _iter_fenced_blocks(text: str) -> list[tuple[int, str, str]]:
    """Return closed fenced blocks as ``(opening line, language, body)``."""
    blocks: list[tuple[int, str, str]] = []
    fence: str | None = None
    opening_line = 0
    language = ""
    body: list[str] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        match = _FENCE_RE.match(line)
        marker = match.group("marker") if match else None
        if fence is None and marker is not None:
            fence = marker
            opening_line = line_number
            info = match.group("rest").strip()
            language = info.split(maxsplit=1)[0].lower() if info else ""
            body = []
            continue
        if fence is None:
            continue
        if (
            marker is not None
            and marker[0] == fence[0]
            and len(marker) >= len(fence)
            and not match.group("rest").strip()
        ):
            blocks.append((opening_line, language, "\n".join(body)))
            fence = None
            opening_line = 0
            language = ""
            body = []
            continue
        body.append(line)
    return blocks


def _github_slug(value: str) -> str:
    """Return the GitHub-style base slug for a Markdown heading."""
    value = html.unescape(value)
    value = re.sub(r"<[^>]+>", "", value)
    value = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", value)
    value = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", value)
    value = value.replace("`", "").replace("*", "").replace("~", "")
    value = value.strip().lower()
    value = "".join(
        char
        for char in value
        if (
            not unicodedata.category(char).startswith("P")
            and char not in string.punctuation
        )
        or char in {"-", "_"}
    )
    # GitHub replaces each remaining space, rather than collapsing runs.  A
    # removed punctuation mark between two spaces therefore leaves ``--``
    # (for example, ``A & B`` becomes ``a--b``).
    return re.sub(r"\s", "-", value)


def _anchors(path: Path, cache: dict[Path, set[str]]) -> set[str]:
    resolved = path.resolve()
    cached = cache.get(resolved)
    if cached is not None:
        return cached
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        cache[resolved] = set()
        return set()

    anchors = {unquote(value) for value in _EXPLICIT_ANCHOR_RE.findall(text)}
    seen: dict[str, int] = {}
    for heading in _HEADING_RE.findall(_without_fenced_code(text)):
        base = _github_slug(heading)
        if not base:
            continue
        duplicate = seen.get(base, 0)
        anchors.add(base if duplicate == 0 else f"{base}-{duplicate}")
        seen[base] = duplicate + 1
    cache[resolved] = anchors
    return anchors


def _iter_link_targets(text: str) -> list[tuple[int, str]]:
    visible = _without_fenced_code(text)
    matches = [
        *(_match for _match in _INLINE_LINK_RE.finditer(visible)),
        *(_match for _match in _REFERENCE_LINK_RE.finditer(visible)),
        *(_match for _match in _HTML_LINK_RE.finditer(visible)),
    ]
    return sorted(
        (
            _line_number(visible, match.start()),
            match.group("target").strip().strip("<>"),
        )
        for match in matches
    )


def _is_external_or_placeholder(target: str) -> bool:
    if target.startswith("//"):
        return True
    split = urlsplit(target)
    if split.scheme or split.netloc:
        return True
    return any(marker in target for marker in ("{", "}", "$"))


def scan_path(path: Path, anchor_cache: dict[Path, set[str]] | None = None) -> list[Finding]:
    """Return documentation findings for one Markdown file."""
    cache = anchor_cache if anchor_cache is not None else {}
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return [Finding(path, 1, "encoding", "file is not valid UTF-8")]
    except OSError as exc:
        return [Finding(path, 1, "read", f"cannot read file: {exc}")]

    findings: list[Finding] = []
    unclosed_fence = _unclosed_fence_line(text)
    if unclosed_fence is not None:
        findings.append(
            Finding(path, unclosed_fence, "fence", "unterminated fenced code block")
        )
    for opening_line, language, body in _iter_fenced_blocks(text):
        if language not in {"py", "python"}:
            continue
        try:
            ast.parse(body)
        except SyntaxError as exc:
            findings.append(
                Finding(
                    path,
                    opening_line + (exc.lineno or 1),
                    "python",
                    f"invalid fenced Python: {exc.msg}",
                )
            )
    for label, pattern in _SECRET_PATTERNS.items():
        for match in pattern.finditer(text):
            findings.append(
                Finding(path, _line_number(text, match.start()), "secret", label)
            )
    for pattern in (_WINDOWS_LOCAL_PATH_RE, _POSIX_HOME_PATH_RE):
        for match in pattern.finditer(text):
            findings.append(
                Finding(
                    path,
                    _line_number(text, match.start()),
                    "local-path",
                    "machine-specific absolute path",
                )
            )

    for line, target in _iter_link_targets(text):
        if not target or _is_external_or_placeholder(target):
            continue
        split = urlsplit(target)
        raw_path = unquote(split.path)
        fragment = unquote(split.fragment)
        if raw_path.startswith("/"):
            continue
        destination = path if not raw_path else path.parent / raw_path
        if not destination.exists():
            findings.append(Finding(path, line, "link", f"missing target: {target}"))
            continue
        if fragment and destination.is_file() and destination.suffix.lower() in DOC_SUFFIXES:
            if fragment not in _anchors(destination, cache):
                findings.append(
                    Finding(path, line, "anchor", f"missing fragment: {target}")
                )
    return findings


def _manifest_record_line(text: str, relative_path: str) -> int:
    needle = json.dumps(relative_path, ensure_ascii=False)
    index = text.find(needle)
    return _line_number(text, index) if index >= 0 else 1


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def scan_integrity_manifest(path: Path) -> list[Finding]:
    """Validate one local SHA256 snapshot manifest and its declared files."""
    try:
        text = path.read_text(encoding="utf-8-sig")
        payload = json.loads(text)
    except UnicodeDecodeError:
        return [Finding(path, 1, "encoding", "file is not valid UTF-8")]
    except json.JSONDecodeError as exc:
        return [Finding(path, exc.lineno, "manifest", f"invalid JSON: {exc.msg}")]
    except OSError as exc:
        return [Finding(path, 1, "read", f"cannot read file: {exc}")]

    if not isinstance(payload, dict) or not isinstance(payload.get("files"), list):
        return [Finding(path, 1, "manifest", "root must contain a files array")]

    findings: list[Finding] = []
    base = path.parent.resolve()
    seen: set[str] = set()
    for record in payload["files"]:
        if not isinstance(record, dict) or not isinstance(record.get("path"), str):
            findings.append(Finding(path, 1, "manifest", "invalid file record"))
            continue
        relative_path = record["path"]
        line = _manifest_record_line(text, relative_path)
        if relative_path in seen:
            findings.append(
                Finding(path, line, "manifest-path", f"duplicate path: {relative_path}")
            )
            continue
        seen.add(relative_path)
        if (
            not relative_path
            or "\\" in relative_path
            or _WINDOWS_ABSOLUTE_RE.match(relative_path)
            or Path(relative_path).is_absolute()
            or any(part == ".." for part in relative_path.split("/"))
        ):
            findings.append(
                Finding(path, line, "manifest-path", f"unsafe path: {relative_path}")
            )
            continue

        destination = (path.parent / relative_path).resolve()
        try:
            destination.relative_to(base)
        except ValueError:
            findings.append(
                Finding(path, line, "manifest-path", f"path escapes snapshot: {relative_path}")
            )
            continue
        if not destination.is_file():
            findings.append(
                Finding(path, line, "manifest-file", f"missing file: {relative_path}")
            )
            continue

        expected_bytes = record.get("bytes")
        if isinstance(expected_bytes, bool) or not isinstance(expected_bytes, int):
            findings.append(
                Finding(path, line, "manifest-size", f"invalid bytes for {relative_path}")
            )
        else:
            actual_bytes = destination.stat().st_size
            if expected_bytes != actual_bytes:
                findings.append(
                    Finding(
                        path,
                        line,
                        "manifest-size",
                        f"size mismatch for {relative_path}: {expected_bytes} != {actual_bytes}",
                    )
                )

        expected_hash = record.get("sha256")
        if not isinstance(expected_hash, str) or not _SHA256_RE.fullmatch(expected_hash):
            findings.append(
                Finding(path, line, "manifest-sha256", f"invalid hash for {relative_path}")
            )
            continue
        actual_hash = _sha256_file(destination)
        if expected_hash.lower() != actual_hash:
            findings.append(
                Finding(
                    path,
                    line,
                    "manifest-sha256",
                    f"hash mismatch for {relative_path}: {expected_hash} != {actual_hash}",
                )
            )
    return findings


def iter_doc_files(roots: list[Path]) -> list[Path]:
    """Collect Markdown files from explicit roots, skipping generated trees."""
    files: set[Path] = set()
    for root in roots:
        if root.is_file() and root.suffix.lower() in DOC_SUFFIXES:
            files.add(root)
            continue
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in DOC_SUFFIXES:
                continue
            if any(part in SKIP_DIR_NAMES for part in path.parts):
                continue
            files.add(path)
    return sorted(files)


def iter_integrity_manifests(roots: list[Path]) -> list[Path]:
    """Collect active local-integrity manifests from explicit roots."""
    files: set[Path] = set()
    for root in roots:
        if root.is_file() and root.name == INTEGRITY_MANIFEST_NAME:
            files.add(root)
            continue
        if not root.exists():
            continue
        for path in root.rglob(INTEGRITY_MANIFEST_NAME):
            if path.is_file() and not any(part in SKIP_DIR_NAMES for part in path.parts):
                files.add(path)
    return sorted(files)


def tracked_doc_files() -> list[Path]:
    """Return existing tracked Markdown files from the current Git checkout."""
    try:
        result = subprocess.run(
            ["git", "ls-files", "-z", "--", "*.md", "*.mdx"],
            check=True,
            capture_output=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return iter_doc_files([Path(".")])
    paths = []
    for raw in result.stdout.split(b"\0"):
        if not raw:
            continue
        path = Path(raw.decode("utf-8", errors="surrogateescape"))
        if path.exists() and not any(part in SKIP_DIR_NAMES for part in path.parts):
            paths.append(path)
    return sorted(paths)


def tracked_integrity_manifests() -> list[Path]:
    """Return existing tracked local-integrity manifests."""
    try:
        result = subprocess.run(
            ["git", "ls-files", "-z"],
            check=True,
            capture_output=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return iter_integrity_manifests([Path(".")])
    paths = []
    for raw in result.stdout.split(b"\0"):
        if not raw:
            continue
        path = Path(raw.decode("utf-8", errors="surrogateescape"))
        if (
            path.name == INTEGRITY_MANIFEST_NAME
            and path.exists()
            and not any(part in SKIP_DIR_NAMES for part in path.parts)
        ):
            paths.append(path)
    return sorted(paths)


def scan(paths: list[Path]) -> list[Finding]:
    """Scan all paths with one shared target-anchor cache."""
    cache: dict[Path, set[str]] = {}
    findings = [finding for path in paths for finding in scan_path(path, cache)]
    return sorted(set(findings))


def scan_integrity_manifests(paths: list[Path]) -> list[Finding]:
    """Scan local-integrity manifests."""
    return sorted(
        set(finding for path in paths for finding in scan_integrity_manifest(path))
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("roots", nargs="*", help="files/directories; default: tracked docs")
    parser.add_argument("--quiet", action="store_true", help="print only the summary")
    args = parser.parse_args(argv)

    requested = [Path(value) for value in args.roots]
    missing = [path for path in requested if not path.exists()]
    if missing:
        _write_console(f"docs: missing scan root(s): {missing}", stream=sys.stderr)
        return 2
    paths = iter_doc_files(requested) if requested else tracked_doc_files()
    manifests = (
        iter_integrity_manifests(requested)
        if requested
        else tracked_integrity_manifests()
    )
    findings = [*scan(paths), *scan_integrity_manifests(manifests)]
    if not args.quiet:
        for finding in findings:
            _write_console(
                f"{finding.path}:{finding.line}: {finding.kind}: {finding.detail}"
            )
    _write_console(
        f"docs: {len(paths)} file(s), {len(manifests)} integrity manifest(s), "
        f"{len(findings)} finding(s)"
    )
    return 1 if findings else 0


if __name__ == "__main__":  # pragma: no cover - thin CLI wrapper
    raise SystemExit(main())
