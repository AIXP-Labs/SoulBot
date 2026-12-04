#!/usr/bin/env python3
"""
compute_sha256.py - Deterministic file/plan SHA-256 computation for AINP evidence records.

Purpose:
  generationreport.json requires REAL sha256 values (artifacts[].sha256,
  plan_ref.sha256) — a 64-char lowercase hex digest of the actual file bytes.
  An LLM cannot compute a cryptographic hash by reasoning; this tool computes
  it deterministically so Generate never fabricates a hash value.

Scope discipline: pure stdlib (argparse, hashlib, json, os, sys). Read-only —
never writes, never modifies the file(s) it hashes.

Usage:
    python compute_sha256.py --file <path>
        -> {"path": <path>, "sha256": "<64-hex>", "size_bytes": N}
    python compute_sha256.py --files <path1> <path2> ...
        -> {"results": [{"path", "sha256", "size_bytes"}, ...]}

Exit codes:
    0 = SUCCESS
    1 = FAILURE (file not found / unreadable)
"""

import argparse
import hashlib
import json
import os
import sys


def _hash_file(path):
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    h = hashlib.sha256()
    size = 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


def main():
    parser = argparse.ArgumentParser(
        description="Compute real SHA-256 digest(s) of file(s) for AINP evidence records."
    )
    parser.add_argument("--file", default=None, help="Single file path to hash.")
    parser.add_argument("--files", nargs="*", default=None, help="Multiple file paths to hash.")
    args = parser.parse_args()

    paths = []
    if args.file:
        paths.append(args.file)
    if args.files:
        paths.extend(args.files)

    if not paths:
        print(json.dumps({"status": "FAILURE", "error": "no --file or --files given"}, indent=2))
        sys.exit(1)

    results = []
    had_error = False
    for p in paths:
        abs_p = os.path.abspath(p)
        try:
            digest, size = _hash_file(abs_p)
            results.append({"path": abs_p, "sha256": digest, "size_bytes": size})
        except Exception as e:
            had_error = True
            results.append({"path": abs_p, "error": str(e)})

    if args.file and not args.files:
        out = results[0]
        out["status"] = "FAILURE" if "error" in out else "SUCCESS"
    else:
        out = {"status": "FAILURE" if had_error else "SUCCESS", "results": results}

    print(json.dumps(out, indent=2, ensure_ascii=False))
    sys.exit(1 if had_error else 0)


if __name__ == "__main__":
    main()
