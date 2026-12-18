#!/usr/bin/env python3
"""aiap_list.py — discover AIAP packages under this folder.

Scans <this_dir>/*_aiap/main.aisop.json, reads each package's
system.content self-describing metadata (id/name/version/summary/loading_mode),
prints a human/AI-readable list, and (with --json) writes aiap_list.json.
Zero deps (stdlib). Side effect: only --json writes aiap_list.json; --check is
read-only and fails on drift. Missing entry files are skipped. An existing entry with
invalid JSON, duplicate keys, or non-finite numbers stops the scan.
  python -B aiap_list.py          # print the list
  python -B aiap_list.py --json   # also (re)generate aiap_list.json
  python -B aiap_list.py --check  # verify generated aiap_list.json
  python -B aiap_list.py --help   # print usage

Structure mirrors the sibling aisp/aisp_list.py (spec-normative reference);
if you change one, review the other.

Security guarantees (SE5 / ST1). This script MUST be zero-dependency (standard
library only) and human-auditable. It MUST NOT: access the network; import
third-party packages; execute package code; modify any file except
aiap_list.json when --json is explicitly used; read files outside the aiap/
directory. The reference implementation below meets all of these: it imports
only the standard library, checks plain in-root paths, scans only `*_aiap/main.aisop.json`
under its own directory, and writes only `aiap_list.json`.
"""
import json
import math
import os
import stat
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VALID_LOADING_MODES = ("normal", "node", "lite")
USAGE = """usage: python -B aiap_list.py [--json] [--check] [--help]

Discover AIAP packages under this directory.

Options:
  --json   regenerate aiap_list.json from *_aiap/main.aisop.json folders
  --check  verify aiap_list.json is current without writing
  --help   show this help
"""

# Keep this standalone scanner usable without SoulBot installed.
def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object key")
        result[key] = value
    return result


def _finite_float(raw):
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("Non-finite JSON number")
    return value


def _plain(path, *, directory=False, output=False):
    """Reject aliases and special files before catalog I/O, including Windows junctions."""
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError("catalog aliases are not supported")
    if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
        raise ValueError("catalog path has an invalid kind")
    if not path.resolve(strict=True).is_relative_to(ROOT):
        raise ValueError("catalog path is outside its root")
    if output and info.st_nlink != 1:
        raise ValueError("catalog index must not be hard linked")
    return info


def _identity(info):
    return info.st_dev, info.st_ino


def _read_scoped(path, *, output=False):
    """Validate both the package directory and the opened entry before reading bytes."""
    parents = [ROOT] if path.parent == ROOT else [ROOT, path.parent]
    if path.parent != ROOT and path.parent.parent != ROOT:
        raise ValueError("catalog path is outside its root")
    identities = [(parent, _plain(parent, directory=True)) for parent in parents]
    expected = _plain(path, output=output)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode) or _identity(opened) != _identity(expected):
            raise ValueError("catalog file changed before reading")
        if any(_identity(_plain(parent, directory=True)) != _identity(info)
               for parent, info in identities):
            raise ValueError("catalog directory changed before reading")
        return handle.read().decode("utf-8-sig")


def _write_scoped(path, text):
    """Replace a same-directory index atomically without following an existing alias."""
    if path.parent != ROOT:
        raise ValueError("catalog index is outside its root")
    directory = _plain(ROOT, directory=True)
    existing = None
    try:
        existing = _plain(path, output=True)
    except FileNotFoundError:
        pass
    descriptor, name = tempfile.mkstemp(prefix=".soulbot-index-", suffix=".tmp", dir=ROOT)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            if existing is not None and hasattr(os, "fchmod"):
                os.fchmod(handle.fileno(), stat.S_IMODE(existing.st_mode))
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if _identity(_plain(ROOT, directory=True)) != _identity(directory):
            raise ValueError("catalog directory changed before writing")
        try:
            _plain(path, output=True)
        except FileNotFoundError:
            pass
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def discover():
    packages = []
    errors = []
    for package in sorted(ROOT.glob("*_aiap")):
        f = package / "main.aisop.json"
        try:
            _plain(ROOT, directory=True)
            _plain(package, directory=True)
            try:
                text = _read_scoped(f)
            except FileNotFoundError:
                continue  # Preserve discovery of installed entry files only.
            data = json.loads(
                text, object_pairs_hook=_unique_object,
                parse_constant=_finite_float, parse_float=_finite_float,
            )
            sc = data[0]["content"]                  # system: self-describing metadata
        except Exception as e:
            errors.append(f"{f}: {e}")
            continue
        if not isinstance(sc, dict):
            errors.append(f"{f}: system.content must be an object")
            continue
        loading_mode = sc.get("loading_mode", "normal")   # missing -> normal (legacy default)
        if loading_mode not in VALID_LOADING_MODES:
            errors.append(f"{f}: invalid loading_mode '{loading_mode}' (expected one of {VALID_LOADING_MODES})")
            continue
        packages.append({
            "id": f.parent.name,                     # directory name incl. _aiap suffix (unique key)
            "name": sc.get("name"),
            "version": sc.get("version", ""),
            "summary": sc.get("summary") or sc.get("description", ""),
            "path": str(f.relative_to(ROOT.parent)).replace("\\", "/"),
            "loading_mode": loading_mode,
        })
    return packages, errors

def render_index(packages):
    return json.dumps({"aiap_list_version": "1.0", "packages": packages},
                      ensure_ascii=False, indent=2, allow_nan=False) + "\n"

def normalized(text):
    return text.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿").rstrip("\n")

def main():
    allowed_args = {"--json", "--check", "--help", "-h"}
    unknown_args = [arg for arg in sys.argv[1:] if arg not in allowed_args]
    if unknown_args:
        print(f"ERROR: unknown argument(s): {', '.join(unknown_args)}", file=sys.stderr)
        print(USAGE.rstrip(), file=sys.stderr)
        return 2
    if "--help" in sys.argv or "-h" in sys.argv:
        print(USAGE.rstrip())
        return 0
    packages, errors = discover()
    if errors:
        print("ERROR: cannot build AIAP index:", file=sys.stderr)
        for error in errors:
            print(f"  {error}", file=sys.stderr)
        return 1
    for p in packages:
        print(f"- {p['id']}: {p['summary']}  ->  {p['path']}")
    print(f"\n{len(packages)} AIAP package(s).")
    expected = render_index(packages)
    if "--check" in sys.argv:
        out = ROOT / "aiap_list.json"
        if not out.exists():
            print(f"{out} is missing; run python -B aiap_list.py --json", file=sys.stderr)
            return 1
        try:
            actual = _read_scoped(out, output=True)
        except (OSError, ValueError):
            print("ERROR: cannot read catalog index safely", file=sys.stderr)
            return 1
        if normalized(actual) != normalized(expected):
            print(f"{out} is stale; run python -B aiap_list.py --json", file=sys.stderr)
            return 1
        print("aiap_list.json ok")
        return 0
    if "--json" in sys.argv:
        out = ROOT / "aiap_list.json"
        try:
            _write_scoped(out, expected)
        except (OSError, ValueError):
            print("ERROR: cannot write catalog index safely", file=sys.stderr)
            return 1
        print(f"Wrote {out}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
