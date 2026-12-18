#!/usr/bin/env python3
"""aisp_list.py — discover AISP skills under this folder.

Scans <this_dir>/*_aisp/aisp.aisop.json, reads each skill's
user.content.aisp_contract, prints a human/AI-readable list, and (with --json)
writes aisp_list.json. Zero deps (stdlib). Side effect: only --json writes
aisp_list.json; --check is read-only and fails on drift. Missing entry files are skipped. An existing entry with
invalid JSON, duplicate keys, or non-finite numbers stops the scan.
  python -B aisp_list.py          # print the list
  python -B aisp_list.py --json   # also (re)generate aisp_list.json
  python -B aisp_list.py --check  # verify generated aisp_list.json
  python -B aisp_list.py --help   # print usage

Security guarantees (SE5 / ST1). This script MUST be zero-dependency (standard
library only) and human-auditable. It MUST NOT: access the network; import
third-party packages; execute skill scripts; modify any file except
aisp_list.json when --json is explicitly used; read files outside the aisp/
directory (except declared _shared metadata). The reference implementation below
meets all of these: it imports only the standard library, checks plain in-root paths, scans only
`*_aisp/aisp.aisop.json` under its own directory, and writes only
`aisp_list.json`.
"""
import json
import math
import os
import stat
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
USAGE = """usage: python -B aisp_list.py [--json] [--check] [--help]

Discover AISP skills under this directory.

Options:
  --json   regenerate aisp_list.json from *_aisp/aisp.aisop.json folders
  --check  verify aisp_list.json is current without writing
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
    skills = []
    errors = []
    for package in sorted(ROOT.glob("*_aisp")):
        f = package / "aisp.aisop.json"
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
            sc = data[0]["content"]                  # system: id/name/summary metadata
            uc = data[1]["content"]                  # user: instruction/aisop/functions + aisp_contract
        except Exception as e:
            errors.append(f"{f}: {e}")
            continue
        if not isinstance(sc, dict):
            errors.append(f"{f}: system.content must be an object")
            continue
        if not isinstance(uc, dict):
            errors.append(f"{f}: user.content must be an object")
            continue
        c = uc.get("aisp_contract", {})              # real object field in the user message
        skill_id = sc.get("id")
        if not isinstance(skill_id, str) or not skill_id.endswith("_aisp") or skill_id != package.name:
            errors.append(f"{f}: system.content.id must be a string matching its *_aisp directory")
            continue
        if not isinstance(c, dict) or not str(c.get("profile", "")).startswith("aisp.skill."):
            errors.append(f"{f}: missing aisp.skill.* profile")
            continue
        discovery = c.get("discovery", {})
        invocation = c.get("invocation", {})
        if not isinstance(discovery, dict) or not isinstance(invocation, dict):
            errors.append(f"{f}: discovery and invocation metadata must be objects")
            continue
        skills.append({
            "id": skill_id,
            "name": sc.get("name"),
            "summary": sc.get("summary") or sc.get("description", ""),
            "path": str(f.relative_to(ROOT.parent)).replace("\\", "/"),
            "category": discovery.get("category"),
            "tags": discovery.get("tags", []),
            "when_to_use": invocation.get("when_to_use", []),
            "risk_level": c.get("risk_level"),
        })
    return skills, errors

def render_index(skills):
    return json.dumps({"aisp_list_version": "1.0", "skills": skills},
                      ensure_ascii=False, indent=2, allow_nan=False) + "\n"

def normalized(text):
    return text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff").rstrip("\n")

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
    skills, errors = discover()
    if errors:
        print("ERROR: cannot build AISP index:", file=sys.stderr)
        for error in errors:
            print(f"  {error}", file=sys.stderr)
        return 1
    for s in skills:
        print(f"- {s['id']}: {s['summary']}  ->  {s['path']}")
    print(f"\n{len(skills)} AISP skill(s).")
    expected = render_index(skills)
    if "--check" in sys.argv:
        out = ROOT / "aisp_list.json"
        if not out.exists():
            print(f"{out} is missing; run python -B aisp_list.py --json", file=sys.stderr)
            return 1
        try:
            actual = _read_scoped(out, output=True)
        except (OSError, ValueError):
            print("ERROR: cannot read catalog index safely", file=sys.stderr)
            return 1
        if normalized(actual) != normalized(expected):
            print(f"{out} is stale; run python -B aisp_list.py --json", file=sys.stderr)
            return 1
        print("aisp_list.json ok")
        return 0
    if "--json" in sys.argv:
        out = ROOT / "aisp_list.json"
        try:
            _write_scoped(out, expected)
        except (OSError, ValueError):
            print("ERROR: cannot write catalog index safely", file=sys.stderr)
            return 1
        print(f"Wrote {out}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
