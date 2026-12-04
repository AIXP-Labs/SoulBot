#!/usr/bin/env python3
"""
attestation_advance.py - Deterministic SOLE-AUTHORITY attestation_chain advancement

SOLE AUTHORITY for advancing quality_baseline.json::attestation_chain (dict-aware)
and synchronizing the per-version final_adjusted_reconciliation block to the current
version + current SOLE-AUTHORITY governance_hash.

LLM/ReviewFinalize MUST NOT fill attestation_chain / final_adjusted_reconciliation
provenance fields directly; all advancement is produced exclusively by this tool.
This is a SIBLING tool to governance_hash.py: it CONSUMES the canonical governance_hash
that governance_hash.py already computed and wrote to the top level — it NEVER recomputes
the hash (governance_hash.py remains SOLE AUTHORITY for hash COMPUTATION).

Root cause this tool fixes (ATTESTATION_CHAIN_STALE / band-out E1 SG-10):
  governance_hash.py update_json_hash(update_attestation=True) only mutates chain[-1]
  WHEN isinstance(chain, list). On disk quality_baseline.json::attestation_chain is a
  version-keyed DICT, so that branch SILENTLY NO-OPS -> attestation_chain froze several
  versions behind the top-level version/governance_hash, with skipped versions and
  stale 'synced; <old hash>' citations.

Algorithm (normal / advance mode):
  1. Read quality_baseline.json top-level version + top-level governance_hash
     (current SOLE-AUTHORITY hash, already written by governance_hash.py TRI-SYNC).
  2. DICT-AWARE advance of attestation_chain:
     - Determine the semver-max EXISTING key (immediately-prior version).
     - INSERT a new entry keyed 'v{current_version}' with version/from/governance_hash=
       current/prev_hash/pipeline_run_id/timestamp/all_pass/attested_by.
     - 'from'/previous_chain pointer = immediately-prior semver-max existing key
       (NO version skip relative to the existing chain).
     - APPEND-ONLY INSERT: existing entries are NEVER mutated.
  3. Advance top-level attestation_chain_length = len(attestation_chain) after insert
     (absent -> initialize to count).
  4. final_adjusted_reconciliation sync: in evolution_history.{current_version}, ensure
     the per-version reconciliation block ('final_adjusted' OR 'deferred_reconciled')
     cites the current version + current governance_hash (NEVER a stale
     'synced; <old hash>' citation). RESPECTS both on-disk shapes.
  5. ATOMIC write .tmp then os.replace; 6. read-back verify; 7. exit 0/1.

--verify-only (read-only ATTESTATION_CHAIN_STALE detector):
  Asserts (a) attestation_chain semver-max key == top-level version,
  (b) chain[max-key].governance_hash == top-level governance_hash,
  (c) the new entry's 'from'/prev pointer chains to the immediately-prior existing
      version (no skipped version within the chain), and
  (d) evolution_history.{version} reconciliation block cites current version + hash.
  Any failure -> emit ATTESTATION_CHAIN_STALE with detail, exit 1. All-pass -> exit 0.
  Consumed by ValidateStep.step3 MF29 QUAD-SYNC (mirrors governance_hash.py
  --verify-only reuse pattern).

Pure stdlib: argparse, hashlib, json, os, re, sys. No network, no LLM.

Usage:
    python attestation_advance.py --program_dir <path>
    python attestation_advance.py --program_dir <path> --verify-only
    python attestation_advance.py --program_dir <path> --maintenance-evidence maintenance_evidence/current.json

Maintenance mode appends only a typed metadata-alignment record backed by current
package files and passing reports. It NEVER claims a fresh Creator quality run.
Maintenance verification reports its limited scope and full_evaluation=NOT_PERFORMED.

Exit codes:
    0 = SUCCESS (chain advanced + read-back verified | verify-only all-pass)
    1 = FAILURE / ATTESTATION_CHAIN_STALE (read-back mismatch, missing file, stale chain)

Output: JSON to stdout with status, hash, chain_length, and verification results.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path


VERSION_KEY_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
MAINTENANCE_SCOPE = "governance_metadata_alignment"
MAINTENANCE_CHECKS = {"governance_hash", "code_trust", "targeted_regression"}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def parse_semver(key: str):
    """Parse a 'v{X}.{Y}.{Z}' or '{X}.{Y}.{Z}' key into a (X, Y, Z) tuple.

    Returns None when the key is not a clean semver key (so non-version keys in the
    attestation_chain dict, if any, are ignored for semver-max determination).
    """
    m = VERSION_KEY_RE.match(key.strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def semver_max_key(chain: dict):
    """Return the existing attestation_chain key with the maximum semver, or None."""
    best_key = None
    best_tuple = None
    for key in chain.keys():
        t = parse_semver(key)
        if t is None:
            continue
        if best_tuple is None or t > best_tuple:
            best_tuple = t
            best_key = key
    return best_key, best_tuple


def normalize_version(version: str) -> str:
    """Return a 'v{X.Y.Z}' canonical attestation_chain key for a version string."""
    v = version.strip()
    if not v.startswith("v"):
        v = "v" + v
    return v


def reconciliation_block(eh_entry: dict):
    """Return (block_name, block) for the per-version reconciliation block.

    Respects BOTH on-disk shapes:
      - 'final_adjusted'      {D6_version_sync, D8_agent_card_completeness,
                               D10_quality_baseline_sync, note, ...}
      - 'deferred_reconciled' {generate2_weighted, final_weighted[_deferred_excl],
                               deferred_items_rescored, note}
    Returns (None, None) when neither block is present.
    """
    if not isinstance(eh_entry, dict):
        return None, None
    if "final_adjusted" in eh_entry and isinstance(eh_entry["final_adjusted"], dict):
        return "final_adjusted", eh_entry["final_adjusted"]
    if "deferred_reconciled" in eh_entry and isinstance(eh_entry["deferred_reconciled"], dict):
        return "deferred_reconciled", eh_entry["deferred_reconciled"]
    return None, None


def note_cites_current(note: str, version_key: str, current_hash: str) -> bool:
    """True iff the reconciliation note cites the current version AND current hash.

    Fail-closed: a note that cites only a stale hash (no current-hash substring) or
    that lacks the current version is treated as ATTESTATION_CHAIN_STALE.
    """
    if not isinstance(note, str) or not note:
        return False
    short = current_hash[:8]
    has_hash = (current_hash in note) or (short in note)
    bare = version_key[1:] if version_key.startswith("v") else version_key
    has_version = (version_key in note) or (bare in note)
    return has_hash and has_version


def atomic_write_json(filepath: str, data: dict) -> None:
    """Atomic .tmp + os.replace write of a JSON file (Windows-safe rename)."""
    tmp_path = filepath + ".tmp"
    with open(tmp_path, "w", encoding="utf-8", newline="") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp_path, filepath)


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _strict_json(raw: bytes):
    def nonfinite(value):
        raise ValueError(f"non-finite JSON value: {value}")
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_pairs,
                      parse_constant=nonfinite)


def _package_path(root: Path, relative: str, *, directory: bool = False) -> Path:
    """Resolve only canonical package-relative paths without following links."""
    if root.is_symlink() or getattr(root, "is_junction", lambda: False)():
        raise ValueError("linked package root is not allowed")
    if not isinstance(relative, str) or not relative or "\\" in relative or ":" in relative:
        raise ValueError("expected a package-relative POSIX path")
    parts = relative.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"non-canonical package path: {relative}")
    path = root
    for part in parts:
        path = path / part
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError(f"linked package path is not allowed: {relative}")
    path.resolve(strict=True).relative_to(root.resolve(strict=True))
    if not (path.is_dir() if directory else path.is_file()):
        raise ValueError(f"expected {'directory' if directory else 'file'}: {relative}")
    return path


def _utc_timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00)", value):
        raise ValueError("timestamp must be an ISO-8601 UTC string")
    parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    if parsed.tzinfo is None or parsed.utcoffset().total_seconds() != 0:
        raise ValueError("timestamp must include UTC timezone")
    if parsed.timestamp() > datetime.now(timezone.utc).timestamp() + 300:
        raise ValueError("timestamp is in the future")
    return parsed


def _is_maintenance_entry(entry):
    # A damaged discriminator must not drop a maintenance record into legacy
    # structural verification, or allow default advance to upgrade its claim.
    return isinstance(entry, dict) and (
        entry.get("kind") == "maintenance" or "maintenance_run_id" in entry
        or entry.get("verification_scope") == MAINTENANCE_SCOPE
        or entry.get("full_evaluation") == "NOT_PERFORMED")


def _maintenance_claims(value):
    if value.get("all_pass", False) is not False or value.get("pipeline_run_id") is not None:
        raise ValueError("maintenance cannot claim all_pass or a Creator pipeline run")
    if value.get("full_evaluation") != "NOT_PERFORMED" \
            or value.get("full_pipeline_completed") is not False \
            or value.get("quality_claim") != "NOT_REASSESSED":
        raise ValueError("maintenance cannot claim a fresh full quality evaluation")


def _required_maintenance_files(root: Path) -> set[str]:
    required = {"mcp_tools/mcp_server.json"}
    for relative in ("AIAP.md", "AIAP_cn.md", "agent_card.json", "CHANGELOG.md"):
        if (root / relative).exists():
            _package_path(root, relative)
            required.add(relative)
    tool_dirs = set()
    if (root / "tool_dirs").exists():
        tool_dirs.add("tool_dirs")
    modules = sorted(p.name for p in root.iterdir() if p.name.endswith(".aisop.json"))
    if not modules:
        raise ValueError("maintenance requires current root AISOP modules")
    for relative in modules:
        required.add(relative)
        document = _strict_json(_package_path(root, relative).read_bytes())
        for item in document if isinstance(document, list) else [document]:
            if not isinstance(item, dict):
                continue
            content = item.get("content", item)
            declarations = content.get("tool_dirs", []) if isinstance(content, dict) else []
            if not isinstance(declarations, list):
                raise ValueError("tool_dirs declaration must be a list")
            for declaration in declarations:
                relative_dir = declaration.get("path") if isinstance(declaration, dict) else declaration
                if not isinstance(relative_dir, str):
                    raise ValueError("tool_dirs declaration is missing its path")
                tool_dirs.add(relative_dir.rstrip("/"))
    for relative in tool_dirs:
        directory = _package_path(root, relative, directory=True)
        for current, directories, files in os.walk(directory, followlinks=False):
            for name in directories:
                nested = (Path(current) / name).relative_to(root).as_posix()
                _package_path(root, nested, directory=True)
            for name in files:
                nested = (Path(current) / name).relative_to(root).as_posix()
                _package_path(root, nested)
                required.add(nested)
    return required


def _read_maintenance_evidence(root: Path, relative: str, data: dict):
    evidence_path = _package_path(root, relative)
    baseline_path = _package_path(root, "quality_baseline.json")
    if evidence_path.samefile(baseline_path):
        raise ValueError("baseline cannot be its own maintenance evidence")
    raw = evidence_path.read_bytes()
    evidence = _strict_json(raw)
    if not isinstance(evidence, dict):
        raise ValueError("maintenance evidence must be an object")
    if evidence.get("schema_version") != "1.0" or evidence.get("scope") != MAINTENANCE_SCOPE:
        raise ValueError("unsupported maintenance evidence schema or scope")
    if evidence.get("version") != data.get("version") \
            or evidence.get("governance_hash") != data.get("governance_hash"):
        raise ValueError("maintenance evidence version/hash does not match current baseline")
    if not isinstance(data.get("governance_hash"), str) or not SHA256_RE.fullmatch(data["governance_hash"]):
        raise ValueError("maintenance requires a canonical SHA256 governance hash")
    _utc_timestamp(evidence.get("created_at"))
    run_id = evidence.get("maintenance_run_id")
    if not isinstance(run_id, str) or not re.fullmatch(r"maintenance-[0-9a-f]{32}", run_id) \
            or uuid.UUID(run_id[12:]).version != 4:
        raise ValueError("maintenance_run_id must be maintenance- followed by fresh UUIDv4 hex")
    _maintenance_claims(evidence)
    files = evidence.get("files")
    if not isinstance(files, list) or not files:
        raise ValueError("maintenance evidence requires file receipts")
    captured, identities, captured_paths = {}, set(), []
    protected_paths = (baseline_path, evidence_path)
    protected_identities = {os.path.normcase(str(path.resolve())) for path in protected_paths}
    for receipt in files:
        if not isinstance(receipt, dict):
            raise ValueError("invalid maintenance file receipt")
        path_string = receipt.get("path")
        path = _package_path(root, path_string)
        identity = os.path.normcase(str(path.resolve()))
        if path_string in captured or identity in identities \
                or any(path.samefile(previous) for previous in captured_paths):
            raise ValueError("duplicate maintenance file receipt")
        if identity in protected_identities or any(path.samefile(protected) for protected in protected_paths):
            raise ValueError("evidence/baseline self-receipts would create a circular digest")
        contents = path.read_bytes()
        digest = receipt.get("sha256")
        if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest) \
                or hashlib.sha256(contents).hexdigest() != digest \
                or type(receipt.get("bytes")) is not int or receipt["bytes"] != len(contents):
            raise ValueError(f"maintenance file receipt mismatch: {path_string}")
        captured[path_string] = contents
        identities.add(identity)
        captured_paths.append(path)
    missing = _required_maintenance_files(root) - set(captured)
    if missing:
        raise ValueError(f"maintenance receipts omit required files: {sorted(missing)}")
    checks = evidence.get("checks")
    if not isinstance(checks, list) or not checks:
        raise ValueError("maintenance evidence requires passing checks")
    names = set()
    for check in checks:
        if not isinstance(check, dict) or not isinstance(check.get("name"), str) \
                or not check["name"] or check["name"] in names or check.get("status") != "PASS":
            raise ValueError("maintenance checks must be unique and all PASS")
        names.add(check["name"])
        report_path = check.get("report_path")
        _package_path(root, report_path)
        if report_path not in captured:
            raise ValueError("check report is missing its bound file receipt")
        result = _strict_json(captured[report_path])
        if not isinstance(result, dict) or result.get("check") != check["name"] \
                or result.get("status") != "PASS" or result.get("version") != data["version"] \
                or result.get("governance_hash") != data["governance_hash"] \
                or result.get("maintenance_run_id") != run_id \
                or not isinstance(result.get("details"), dict) or not result["details"]:
            raise ValueError(f"check report does not substantiate this PASS: {check['name']}")
    if not MAINTENANCE_CHECKS <= names:
        raise ValueError("maintenance evidence is missing a required check")
    return evidence, hashlib.sha256(raw).hexdigest()


def _preserved_baseline_digest(data: dict, current_key: str) -> str:
    preserved = {key: value for key, value in data.items()
                 if key not in ("attestation_chain", "attestation_chain_length")}
    preserved["attestation_chain"] = {key: value for key, value in data["attestation_chain"].items()
                                      if key != current_key}
    raw = json.dumps(preserved, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                     allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _verify_maintenance_data(root: Path, data: dict, report: dict) -> int:
    report["verification_scope"] = MAINTENANCE_SCOPE
    report["full_evaluation"] = "NOT_PERFORMED"
    try:
        chain = data["attestation_chain"]
        current_key = normalize_version(data["version"])
        entry = chain[current_key]
        if not isinstance(entry, dict) or semver_max_key(chain)[0] != current_key \
                or entry.get("version") != current_key \
                or entry.get("kind") != "maintenance" \
                or entry.get("verification_scope") != MAINTENANCE_SCOPE \
                or entry.get("governance_hash") != data.get("governance_hash"):
            raise ValueError("maintenance record identity/version/hash is inconsistent")
        _maintenance_claims(entry)
        if "all_pass" not in entry or "pipeline_run_id" not in entry:
            raise ValueError("maintenance record must explicitly disclaim full certification")
        _utc_timestamp(entry.get("recorded_at"))
        others = {key: value for key, value in chain.items() if key != current_key}
        if entry.get("from") != semver_max_key(others)[0] \
                or type(data.get("attestation_chain_length")) is not int \
                or data["attestation_chain_length"] != len(chain):
            raise ValueError("maintenance chain link or count is inconsistent")
        binding = entry.get("evidence")
        if not isinstance(binding, dict):
            raise ValueError("maintenance record is missing its evidence binding")
        evidence, digest = _read_maintenance_evidence(root, binding.get("path"), data)
        if binding.get("sha256") != digest or entry.get("maintenance_run_id") != evidence["maintenance_run_id"]:
            raise ValueError("maintenance evidence changed since the record was sealed")
        if entry.get("preserved_baseline_sha256") != _preserved_baseline_digest(data, current_key):
            raise ValueError("historical baseline, scores or pipeline identity drifted")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        report["status"] = "MAINTENANCE_EVIDENCE_INVALID"
        report["verify_failures"] = [str(exc)]
        return 1
    report["status"] = "SUCCESS"
    report["verify_failures"] = []
    report["maintenance_run_id"] = evidence["maintenance_run_id"]
    report["attestation_chain_length"] = len(chain)
    return 0


def _object_spans(text: str, start: int):
    """Locate raw JSON value spans; never reserialize pre-existing ledger entries."""
    decoder = json.JSONDecoder(object_pairs_hook=_unique_pairs)
    cursor = start
    while text[cursor].isspace():
        cursor += 1
    if text[cursor] != "{":
        raise ValueError("maintenance requires an object-shaped ledger")
    cursor += 1
    result = {}
    while True:
        while text[cursor].isspace():
            cursor += 1
        if text[cursor] == "}":
            return result
        key, cursor = decoder.raw_decode(text, cursor)
        while text[cursor].isspace():
            cursor += 1
        if text[cursor] != ":":
            raise ValueError("invalid object separator")
        cursor += 1
        while text[cursor].isspace():
            cursor += 1
        value_start = cursor
        _, cursor = decoder.raw_decode(text, cursor)
        result[key] = (value_start, cursor)
        while text[cursor].isspace():
            cursor += 1
        if text[cursor] == ",":
            cursor += 1
        elif text[cursor] != "}":
            raise ValueError("invalid object terminator")


def _maintenance_bytes(raw: bytes, current_key: str, entry: dict, new_length: int) -> bytes:
    text = raw.decode("utf-8-sig")
    newline = "\r\n" if "\r\n" in text else "\n"
    if "\r" in text.replace("\r\n", "") or (newline == "\r\n" and "\n" in text.replace("\r\n", "")):
        raise ValueError("mixed baseline newlines cannot be preserved safely")
    top = _object_spans(text, 0)
    start, end = top["attestation_chain"]
    spans = _object_spans(text, start)
    header = text[:start].rsplit(newline, 1)[-1]
    indent = header[:len(header) - len(header.lstrip(" "))]
    if not spans:
        raise ValueError("maintenance requires an existing historical ledger")
    insertion_at = max(value[1] for value in spans.values())
    if text[insertion_at:end - 1] != newline + indent:
        raise ValueError("unsupported ledger formatting; refusing to rewrite history")
    rendered = json.dumps({current_key: entry}, indent=2, ensure_ascii=False).splitlines()[1:-1]
    insertion = "," + newline + newline.join(indent + line for line in rendered)
    count_start, count_end = top["attestation_chain_length"]
    edits = [(insertion_at, insertion_at, insertion), (count_start, count_end, str(new_length))]
    for left, right, replacement in sorted(edits, reverse=True):
        text = text[:left] + replacement + text[right:]
    prefix = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
    return prefix + text.encode("utf-8")


def advance_maintenance(quality_baseline_path: str, evidence_relative_path: str, report: dict) -> int:
    """Append a scoped maintenance record; preserve all existing ledger bytes."""
    report["verification_scope"] = MAINTENANCE_SCOPE
    report["full_evaluation"] = "NOT_PERFORMED"
    temporary = None
    try:
        path = Path(os.path.abspath(quality_baseline_path))
        root = path.parent
        _package_path(root, path.name)
        original = path.read_bytes()
        data = _strict_json(original)
        if not isinstance(data, dict) or not isinstance(data.get("version"), str):
            raise ValueError("maintenance baseline must declare its version")
        current_key = normalize_version(data["version"])
        if parse_semver(current_key) is None:
            raise ValueError("maintenance requires a semantic version")
        chain = data.get("attestation_chain")
        if not isinstance(chain, dict) or not chain or any(
                parse_semver(key) is None or not isinstance(value, dict) for key, value in chain.items()):
            raise ValueError("maintenance requires an existing version-keyed historical chain")
        if type(data.get("attestation_chain_length")) is not int or data["attestation_chain_length"] != len(chain):
            raise ValueError("historical chain length is inconsistent")
        evidence, digest = _read_maintenance_evidence(root, evidence_relative_path, data)
        if current_key in chain:
            entry = chain[current_key]
            if not _is_maintenance_entry(entry) or entry.get("evidence") != {
                    "path": evidence_relative_path, "sha256": digest}:
                raise ValueError("existing current attestation cannot be overwritten")
            result = _verify_maintenance_data(root, data, report)
            if result == 0:
                report["maintenance_already_current"] = True
            return result
        prior_key, prior_version = semver_max_key(chain)
        if prior_version >= parse_semver(current_key):
            raise ValueError("maintenance cannot be inserted behind an existing release")
        run_id = evidence["maintenance_run_id"]
        if data.get("pipeline_run_id") == run_id or any(
                entry.get("maintenance_run_id") == run_id or entry.get("pipeline_run_id") == run_id
                for entry in chain.values()):
            raise ValueError("maintenance_run_id was already used by historical evidence")
        entry = {
            "version": current_key, "from": prior_key, "kind": "maintenance",
            "verification_scope": MAINTENANCE_SCOPE,
            "governance_hash": data["governance_hash"], "governance_hash_canonical_version": "1.0",
            "all_pass": False, "pipeline_run_id": None, "full_evaluation": "NOT_PERFORMED",
            "full_pipeline_completed": False, "quality_claim": "NOT_REASSESSED",
            "maintenance_run_id": run_id, "recorded_at": datetime.now(timezone.utc).isoformat(),
            "evidence": {"path": evidence_relative_path, "sha256": digest},
            "preserved_baseline_sha256": _preserved_baseline_digest(data, current_key),
            "attested_by": "attestation_advance.py (MAINTENANCE AUTHORITY)",
        }
        updated = _maintenance_bytes(original, current_key, entry, len(chain) + 1)
        if _verify_maintenance_data(root, _strict_json(updated), report) != 0:
            return 1
        if path.read_bytes() != original:
            raise ValueError("baseline changed concurrently; refusing maintenance write")
        descriptor, temporary = tempfile.mkstemp(prefix=".quality_baseline.", suffix=".tmp", dir=root)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(updated)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
        report["maintenance_inserted"] = current_key
        return _verify_maintenance_data(root, _strict_json(path.read_bytes()), report)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        report["status"] = "MAINTENANCE_EVIDENCE_INVALID"
        report["error"] = str(exc)
        return 1
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)


def _refresh_flat_integrity(chain: dict, report: dict) -> None:
    """Recompute declared flat-chain hashes when all material is present."""
    material_fields = (
        "version",
        "governance_hash",
        "weighted",
        "grade",
        "pipeline_run_id",
        "finalized_at",
    )
    if any(field not in chain for field in material_fields):
        report["flat_integrity_refreshed"] = False
        report["flat_integrity_reason"] = "material_incomplete"
        return

    material = "|".join(str(chain[field]) for field in material_fields)
    integrity_hash = hashlib.sha256(material.encode()).hexdigest()
    chain["integrity_hash"] = integrity_hash
    previous = chain.get("previous_chain")
    previous_hash = previous.get("integrity_hash") if isinstance(previous, dict) else None
    if previous_hash:
        chained = f"{integrity_hash}|{previous_hash}"
        chain["chain_integrity_hash"] = hashlib.sha256(chained.encode()).hexdigest()
    chain["integrity_hash_method"] = (
        "sha256(version|governance_hash|weighted|grade|pipeline_run_id|finalized_at); "
        "chain_integrity_hash=sha256(integrity_hash|previous_chain.integrity_hash)"
    )
    report["flat_integrity_refreshed"] = True


def _advance_flat(quality_baseline_path: str, data: dict, chain: dict,
                  top_version: str, top_hash: str, report: dict) -> int:
    """Advance a FLAT (engine-shape) attestation_chain: a single current attestation +
    previous_chain link + length counter (NOT a version-keyed dict). Push the prior
    current into previous_chain only when the version changes, then set the current
    governance_hash/version from top-level and bump attestation_chain_length. A hash-only
    refresh of the same unfinalized version updates in place without inventing a chain
    hop. Declared secondary hashes are deterministically recomputed when their complete
    material is present. Self-contained (write + read-back) so the version-keyed path
    below is never touched for flat chains."""
    report["chain_shape"] = "flat"
    version_changed = str(chain.get("version")) != str(top_version)
    hash_changed = chain.get("governance_hash") != top_hash
    if version_changed:
        chain["previous_chain"] = {
            "version": chain.get("version"),
            "governance_hash": chain.get("governance_hash"),
            "integrity_hash": chain.get("integrity_hash"),
            "finalized_at": chain.get("finalized_at"),
        }
        chain["version"] = top_version
        chain["governance_hash"] = top_hash
        chain["attestation_chain_length"] = int(chain.get("attestation_chain_length") or 0) + 1
        # RF-1 (Engine doc 326): the creator spec nests scores under
        # three_dim_test while this read only checked the top level - the
        # integrity material stayed incomplete and the token silently never
        # refreshed. Top level stays authoritative; the nested block is the
        # documented fallback.
        nested = data.get("three_dim_test")
        nested = nested if isinstance(nested, dict) else {}
        for fld in ("grade", "weighted", "weighted_score", "final_adjusted_score"):
            if fld in data:
                chain[fld] = data[fld]
            elif fld in nested:
                chain[fld] = nested[fld]
        report["flat_advanced"] = True
    elif hash_changed:
        chain["governance_hash"] = top_hash
        report["flat_hash_refreshed"] = True
    else:
        report["flat_already_current"] = True
    _refresh_flat_integrity(chain, report)
    data["attestation_chain_length"] = chain.get("attestation_chain_length")
    report["current_version"] = top_version
    report["current_governance_hash"] = top_hash
    report["attestation_chain_length"] = chain.get("attestation_chain_length")
    report["previous_chain"] = (chain.get("previous_chain") or {}).get("version")
    far = data.get("final_adjusted_reconciliation")
    if isinstance(far, dict):
        far["version"] = top_version
        far["governance_hash_current"] = top_hash
        report["reconciliation_synced"] = True
    atomic_write_json(quality_baseline_path, data)
    vr = verify(quality_baseline_path, report, readback=True)
    if vr != 0:
        report["status"] = "FAILURE"
        return 1
    report["status"] = "SUCCESS"
    return 0


def advance(quality_baseline_path: str, report: dict) -> int:
    """Advance attestation_chain + reconciliation; ATOMIC write; read-back. Returns exit code."""
    with open(quality_baseline_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    top_version = data.get("version")
    top_hash = data.get("governance_hash")
    if not top_version or not top_hash:
        report["status"] = "FAILURE"
        report["error"] = "quality_baseline.json missing top-level version or governance_hash"
        return 1

    current_key = normalize_version(top_version)
    report["current_version"] = top_version
    report["current_governance_hash"] = top_hash

    chain = data.get("attestation_chain")
    if not isinstance(chain, dict):
        report["status"] = "FAILURE"
        report["error"] = (
            "attestation_chain is not a dict (this tool is dict-aware; "
            f"found {type(chain).__name__})"
        )
        return 1

    if _is_maintenance_entry(chain.get(current_key)) or _is_maintenance_entry(chain):
        report["status"] = "MAINTENANCE_EVIDENCE_INVALID"
        report["error"] = "default advance cannot rewrite a maintenance record; use its evidence-aware mode"
        return 1

    # SHAPE-AWARE dispatch: FLAT shape (engine: governance_hash/previous_chain as DIRECT
    # keys) handled separately so we NEVER INSERT a version key into a flat dict (would
    # corrupt). Version-keyed shape (creator: {"v2.x": {...}}) falls through unchanged.
    if ("governance_hash" in chain) or ("previous_chain" in chain):
        return _advance_flat(quality_baseline_path, data, chain, top_version, top_hash, report)

    prior_key, _ = semver_max_key(chain)

    # (2) DICT-AWARE APPEND-ONLY INSERT of the current-version entry.
    if current_key not in chain:
        chain[current_key] = {
            "version": current_key,
            "from": prior_key,
            "governance_hash": top_hash,
            "governance_hash_canonical_version": "1.0",
            "pipeline_run_id": data.get("pipeline_run_id"),
            "all_pass": True,
            "attested_by": "attestation_advance.py (SOLE AUTHORITY)",
        }
        report["chain_inserted"] = current_key
    else:
        # Entry already present (idempotent re-run): refresh provenance fields only,
        # never destroying sibling fields a prior writer recorded.
        entry = chain[current_key]
        if isinstance(entry, dict):
            entry["version"] = current_key
            if entry.get("from") is None:
                entry["from"] = prior_key
            entry["governance_hash"] = top_hash
            entry["governance_hash_canonical_version"] = "1.0"
        report["chain_refreshed"] = current_key

    report["previous_chain"] = prior_key

    # (3) Advance attestation_chain_length (absent -> initialize to count).
    data["attestation_chain_length"] = len(chain)
    report["attestation_chain_length"] = data["attestation_chain_length"]

    # (4) final_adjusted_reconciliation sync for evolution_history.{current_version}.
    bare = top_version if not top_version.startswith("v") else top_version[1:]
    eh = data.get("evolution_history")
    reconciliation_synced = False
    if isinstance(eh, dict):
        eh_entry = eh.get(current_key)
        if eh_entry is None:
            eh_entry = eh.get(bare)
        block_name, block = reconciliation_block(eh_entry)
        if block is not None:
            note = block.get("note", "")
            if not note_cites_current(note, current_key, top_hash):
                block["note"] = (
                    f"Provenance synced by attestation_advance.py to {current_key} "
                    f"(governance_hash {top_hash}); D6/D8/D10 cite current version + "
                    f"current SOLE-AUTHORITY governance_hash."
                    + ((" " + note) if note else "")
                )
            reconciliation_synced = True
            report["reconciliation_block"] = block_name
    report["reconciliation_synced"] = reconciliation_synced

    # (5) ATOMIC write.
    atomic_write_json(quality_baseline_path, data)

    # (6) Read-back verify.
    vr = verify(quality_baseline_path, report, readback=True)
    if vr != 0:
        report["status"] = "FAILURE"
        return 1

    report["status"] = "SUCCESS"
    return 0


def verify(quality_baseline_path: str, report: dict, readback: bool = False) -> int:
    """Verify attestation_chain currency. Returns 0 (all-pass) or 1 (ATTESTATION_CHAIN_STALE)."""
    with open(quality_baseline_path, "r", encoding="utf-8-sig") as f:
        data = json.load(f)

    top_version = data.get("version")
    top_hash = data.get("governance_hash")
    chain = data.get("attestation_chain")

    failures = []

    if not top_version or not top_hash:
        failures.append("missing top-level version or governance_hash")
    if not isinstance(chain, dict):
        failures.append("attestation_chain is not a dict")
        report["verify_failures"] = failures
        report["status"] = "ATTESTATION_CHAIN_STALE"
        return 1

    latest = chain.get(semver_max_key(chain)[0])
    current = chain.get(normalize_version(top_version)) if isinstance(top_version, str) else None
    if _is_maintenance_entry(latest) or _is_maintenance_entry(current) or _is_maintenance_entry(chain):
        try:
            strict_data = _strict_json(Path(quality_baseline_path).read_bytes())
        except (OSError, ValueError, TypeError) as exc:
            report["status"] = "MAINTENANCE_EVIDENCE_INVALID"
            report["verification_scope"] = MAINTENANCE_SCOPE
            report["full_evaluation"] = "NOT_PERFORMED"
            report["verify_failures"] = [str(exc)]
            return 1
        return _verify_maintenance_data(Path(os.path.abspath(quality_baseline_path)).parent,
                                        strict_data, report)

    # SHAPE-AWARE: FLAT (engine) attestation_chain = single current attestation object.
    if ("governance_hash" in chain) or ("previous_chain" in chain):
        report["chain_shape"] = "flat"
        if chain.get("governance_hash") != top_hash:
            failures.append(
                f"ATTESTATION_CHAIN_STALE: [flat] attestation_chain.governance_hash "
                f"{chain.get('governance_hash')} != top-level governance_hash {top_hash}"
            )
        if str(chain.get("version")) != str(top_version):
            failures.append(
                f"ATTESTATION_CHAIN_STALE: [flat] attestation_chain.version "
                f"{chain.get('version')} != top-level version {top_version}"
            )
        if data.get("attestation_chain_length") != chain.get("attestation_chain_length"):
            failures.append(
                "ATTESTATION_CHAIN_STALE: [flat] top-level attestation_chain_length "
                f"{data.get('attestation_chain_length')} != chain value "
                f"{chain.get('attestation_chain_length')}"
            )
        far = data.get("final_adjusted_reconciliation")
        if isinstance(far, dict):
            if str(far.get("version")) != str(top_version):
                failures.append(
                    "ATTESTATION_CHAIN_STALE: [flat] final reconciliation version "
                    f"{far.get('version')} != top-level version {top_version}"
                )
            if far.get("governance_hash_current") != top_hash:
                failures.append(
                    "ATTESTATION_CHAIN_STALE: [flat] final reconciliation hash "
                    f"{far.get('governance_hash_current')} != top-level hash {top_hash}"
                )
        report["top_level_version"] = top_version
        report["top_level_governance_hash"] = top_hash
        if failures:
            report["verify_failures"] = failures
            if not readback:
                report["status"] = "ATTESTATION_CHAIN_STALE"
            report["readback_failures" if readback else "stale_detail"] = failures
            return 1
        report["verify_failures"] = []
        return 0

    current_key = normalize_version(top_version)
    max_key, _ = semver_max_key(chain)

    # (a) semver-max key == top-level version.
    if max_key != current_key:
        failures.append(
            f"ATTESTATION_CHAIN_STALE: semver-max attestation_chain key {max_key} "
            f"!= top-level version {current_key}"
        )

    # (b) chain[max-key].governance_hash == top-level governance_hash.
    max_entry = chain.get(max_key) if max_key else None
    if isinstance(max_entry, dict):
        entry_hash = max_entry.get("governance_hash")
        if entry_hash != top_hash:
            failures.append(
                f"ATTESTATION_CHAIN_STALE: attestation_chain[{max_key}].governance_hash "
                f"{entry_hash} != top-level governance_hash {top_hash}"
            )
        # (c) the current entry's 'from'/prev pointer chains to an existing prior key
        #     (no skipped version within the chain — prev MUST be the immediately-prior
        #     existing semver-max key, or None only when this is the genesis entry).
        if max_key == current_key:
            prev_pointer = max_entry.get("from")
            others = {k for k in chain.keys() if k != current_key and parse_semver(k)}
            if others:
                expected_prev, _ = semver_max_key({k: chain[k] for k in others})
                if prev_pointer != expected_prev:
                    failures.append(
                        f"ATTESTATION_CHAIN_STALE: attestation_chain[{current_key}].from "
                        f"{prev_pointer} skips a version (immediately-prior existing key "
                        f"is {expected_prev})"
                    )
    else:
        failures.append(f"ATTESTATION_CHAIN_STALE: attestation_chain[{max_key}] is not a dict")

    # (d) evolution_history.{version} reconciliation block cites current version + hash.
    bare = top_version if not top_version.startswith("v") else top_version[1:]
    eh = data.get("evolution_history")
    if isinstance(eh, dict):
        eh_entry = eh.get(current_key)
        if eh_entry is None:
            eh_entry = eh.get(bare)
        block_name, block = reconciliation_block(eh_entry)
        if block is not None:
            if not note_cites_current(block.get("note", ""), current_key, top_hash):
                failures.append(
                    f"ATTESTATION_CHAIN_STALE: evolution_history.{current_key}.{block_name}.note "
                    f"does not cite current version + current governance_hash "
                    f"(stale 'synced; <old hash>' citation)"
                )

    report["semver_max_key"] = max_key
    report["top_level_version"] = current_key
    report["top_level_governance_hash"] = top_hash

    if failures:
        report["verify_failures"] = failures
        if not readback:
            report["status"] = "ATTESTATION_CHAIN_STALE"
        report["readback_failures" if readback else "stale_detail"] = failures
        return 1

    report["verify_failures"] = []
    return 0


def main():
    parser = argparse.ArgumentParser(
        description="Deterministic SOLE-AUTHORITY attestation_chain + "
                    "final_adjusted_reconciliation advancement (dict-aware)"
    )
    parser.add_argument(
        "--program_dir",
        required=True,
        help="Absolute path to the AIAP program directory containing quality_baseline.json",
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--verify-only",
        action="store_true",
        default=False,
        help="READ-ONLY ATTESTATION_CHAIN_STALE detector for ValidateStep QUAD-SYNC reuse.",
    )
    modes.add_argument(
        "--maintenance-evidence", default=None, metavar="PACKAGE_RELATIVE_JSON",
        help="Append a scoped maintenance record from current package-relative evidence; no full quality claim.",
    )

    args = parser.parse_args()
    program_dir = os.path.abspath(args.program_dir)
    verify_only = args.verify_only

    report = {
        "status": "SUCCESS",
        "tool": "attestation_advance.py",
        "program_dir": program_dir,
        "mode": "maintenance" if args.maintenance_evidence is not None else "verify_only" if verify_only else "advance",
    }

    quality_baseline = os.path.join(program_dir, "quality_baseline.json")
    if not os.path.isfile(quality_baseline):
        report["status"] = "FAILURE"
        report["error"] = f"quality_baseline.json not found in {program_dir}"
        print(json.dumps(report, indent=2, ensure_ascii=False))
        sys.exit(1)

    try:
        if args.maintenance_evidence is not None:
            rc = advance_maintenance(quality_baseline, args.maintenance_evidence, report)
            print(json.dumps(report, indent=2, ensure_ascii=False))
            sys.exit(0 if rc == 0 else 1)
        elif verify_only:
            rc = verify(quality_baseline, report, readback=False)
            if rc == 0:
                report["status"] = "SUCCESS"
            print(json.dumps(report, indent=2, ensure_ascii=False))
            sys.exit(0 if rc == 0 else 1)
        else:
            rc = advance(quality_baseline, report)
            print(json.dumps(report, indent=2, ensure_ascii=False))
            sys.exit(0 if rc == 0 else 1)
    except Exception as e:
        report["status"] = "FAILURE"
        report["error"] = f"{type(e).__name__}: {e}"
        print(json.dumps(report, indent=2, ensure_ascii=False))
        sys.exit(1)


if __name__ == "__main__":
    main()
