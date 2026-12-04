"""Internal doc-number reference scanner (release hygiene).

Comments must state constraints, not cite private development documents:
numbered internal references do not ship with the code, so readers cannot
verify them, and they leak the shape of an internal document index. This
scanner reports such references in source content and in file names, and can
enforce a only-decreases ratchet while legacy hits are being cleaned up.

It deliberately ignores forms that are legitimate citations: bare section
numbers of a spec that ships with the text, and public standards references —
neither matches the patterns below.

Usage::

    python -m tools.check_internal_refs                 # report, exit 0
    python -m tools.check_internal_refs --enforce-max 0 # gate: fail on any hit
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import TextIO

# Assembled at import time so this file's own source never matches the
# patterns it defines (the scanner may scan its own directory).
_WORDS = "(" + "|".join(("d" + "oc", "pl" + "an", "f" + "ix")) + ")"
# Numbered form takes a trailing boundary so dates ("<w> 2026-06-10") stay out;
# the parenthesised form requires a digit so internal design labels ("(PLAN
# RULE", "(<W> C):") and placeholder prose ("(<W> NN") are not flagged.
CONTENT_PATTERN = re.compile(
    r"\b" + _WORDS + r" ?[0-9]{1,3}\b" + r"|\(" + _WORDS + r" [0-9]",
    re.IGNORECASE,
)
# File names use ``_`` as the separator, which is a word character — ``\b``
# would miss ``test_<w>11``. Require only that no letter precedes the word.
FILENAME_PATTERN = re.compile(
    r"(?<![A-Za-z])" + _WORDS + r" ?[0-9]{1,3}", re.IGNORECASE
)

CONTENT_SUFFIXES = {".py", ".json", ".md"}
SKIP_DIR_NAMES = {
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "node_modules",
    ".git",
    ".venv",
    # Engine runtime and append-only governance data: execution caches and
    # historical snapshots legitimately preserve pre-cleanup text and must
    # never be rewritten to satisfy this scanner.
    ".execution_cache",
    ".evolution_snapshot",
    ".version_history",
    ".pipeline_cache",
}

_MAX_PRINTED_LINE_CHARS = 240


def _bounded_line(line: str) -> str:
    """Bound report output without weakening full-line detection."""
    if len(line) <= _MAX_PRINTED_LINE_CHARS:
        return line
    return f"{line[:_MAX_PRINTED_LINE_CHARS]}... [truncated]"


def _write_console(text: str, *, stream: TextIO | None = None) -> None:
    """Write through narrow Windows consoles using escaped Unicode."""
    output = stream or sys.stdout
    encoding = getattr(output, "encoding", None) or "utf-8"
    safe_text = text.encode(encoding, errors="backslashreplace").decode(encoding)
    output.write(f"{safe_text}\n")


def iter_source_files(roots: list[Path]) -> list[Path]:
    """Yield scannable files under *roots*, skipping caches and VCS dirs."""
    files: list[Path] = []
    for root in roots:
        if root.is_file():
            files.append(root)
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            if any(part in SKIP_DIR_NAMES for part in path.parts):
                continue
            files.append(path)
    return files


def scan_content(path: Path) -> list[tuple[int, str]]:
    """Return (line_number, line) pairs in *path* that carry an internal ref."""
    if path.suffix.lower() not in CONTENT_SUFFIXES:
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [
        (number, line.strip())
        for number, line in enumerate(text.splitlines(), 1)
        if CONTENT_PATTERN.search(line)
    ]


def scan(roots: list[Path]) -> tuple[list[tuple[Path, int, str]], list[Path]]:
    """Scan *roots*; return (content hits, flagged file names)."""
    content_hits: list[tuple[Path, int, str]] = []
    filename_hits: list[Path] = []
    for path in iter_source_files(roots):
        if FILENAME_PATTERN.search(path.name):
            filename_hits.append(path)
        for number, line in scan_content(path):
            content_hits.append((path, number, line))
    return content_hits, filename_hits


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "roots",
        nargs="*",
        default=["src/soulbot", "tests"],
        help="files or directories to scan (default: src/soulbot tests)",
    )
    parser.add_argument(
        "--enforce-max",
        type=int,
        default=None,
        metavar="N",
        help="exit 1 if total hits exceed N (ratchet); omit for report-only",
    )
    parser.add_argument(
        "--quiet", action="store_true", help="print the summary line only"
    )
    args = parser.parse_args(argv)

    roots = [Path(r) for r in args.roots]
    missing = [r for r in roots if not r.exists()]
    if missing:
        _write_console(
            f"error: missing scan root(s): {missing}",
            stream=sys.stderr,
        )
        return 2

    content_hits, filename_hits = scan(roots)
    if not args.quiet:
        for path, number, line in content_hits:
            _write_console(f"{path}:{number}: {_bounded_line(line)}")
        for path in filename_hits:
            _write_console(
                f"{path}: file name carries an internal reference number"
            )

    total = len(content_hits) + len(filename_hits)
    _write_console(
        f"internal-refs: {len(content_hits)} content hit(s), "
        f"{len(filename_hits)} flagged file name(s), total {total}"
    )

    if args.enforce_max is not None and total > args.enforce_max:
        _write_console(
            f"internal-refs: FAIL — total {total} exceeds allowed "
            f"{args.enforce_max}",
            stream=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - thin CLI wrapper
    raise SystemExit(main())
