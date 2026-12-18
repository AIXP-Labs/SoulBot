#!/usr/bin/env python3
"""Transactional history and episodic-memory writer for the standalone Yijing package.

Before this tool SaveRecord was executed by model-written ad-hoc scripts (production cache/16: one crash, one leaked
transport key, one symbol typo, three self-corrections in 214 s). The tool is the single writer: it validates the
record against the declared schema, writes it atomically under yijing_history/, applies the lazy purge (365 days,
100 records) with an audit event, sanitises and updates the episodic memory scopes (recurring_topics / recent_episodes,
bounded the same way) and returns one JSON object the program copies into its output verbatim.

    python -X utf8 tool_dirs/save_record.py --payload-file <program_dir>/_tmp_record_<x>.json
        [--program-dir DIR] [--session-id ID] [--operation-id UUID] [--memory-enabled true|false] [--now ISO-8601]
    python tool_dirs/save_record.py --clear-history --confirmation-response approve|reject|timeout --program-dir DIR
    python tool_dirs/save_record.py --read-snapshot --program-dir DIR [--memory-enabled false]
    python tool_dirs/save_record.py --recover-storage --program-dir DIR

Payload (UTF-8 JSON object): the record fields of SaveRecord.step1 (question, hexagram, changed_hexagram, changing_lines,
interpretation_summary, five_hexagram_synthesis, advice_summary) plus the two memory transport fields topic_keyword and
advice_gist, which are sanitised and never persisted into the record. Each logical save should pass one stable operation-id
with a unique _tmp_ payload filename; all retries reuse that ID. Legacy default identity includes the unchanged file mtime.
The package lock and undo journal coordinate the data files. Readers use the same lock and refuse any pending journal;
an explicit recover-storage action only rolls back prepared state or finalizes the existing committed transaction. It
never creates a new save or a synthetic clear confirmation. Successful operation receipts retain no user-text copy;
at most 200 detailed receipts are retained, with write-audit tombstones preventing an evicted operation from being written
again. An unconsumed request receipt is never evicted. Payload cleanup failures are explicit, committed warnings.

EXIT CODES AND DIAGNOSTICS: 0 complete; 2 usage / payload invalid (JSON on stderr), or an incomplete read/recovery
projection (JSON on stdout); 3 internal error. stdout is the result JSON only. Pure stdlib; no network.
"""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from contextvars import ContextVar
import time
import hashlib
import json
import os
import re
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

HAS_RECEIPTS = True
_ATOMIC_SCOPE = ContextVar('yijing_atomic_scope', default=None)

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_INTERNAL = 3

HISTORY_DIR = "yijing_history"
MEMORY_DIR = "yijing_memory"
AUDIT_FILE = ".audit_log.json"
TOPICS_FILE = "recurring_topics.json"
EPISODES_FILE = "recent_episodes.json"
MAX_RECORD_BYTES = 16 * 1024
MAX_MEMORY_ENTRY_BYTES = 4 * 1024
MAX_PAYLOAD_BYTES = 64 * 1024
MAX_RECORDS = 100
MAX_EPISODES = 100
RETENTION_DAYS = 365
MAX_TOPIC_CHARS = 40
MAX_GIST_CHARS = 200
AI_FLAGS = {"ai_generated": True, "ai_provider": "soulbot", "content_type": "ai_generated_divination_cultural_learning"}
RECORD_KEYS = ("question", "hexagram", "changed_hexagram", "changing_lines", "interpretation_summary",
               "five_hexagram_synthesis", "advice_summary", "timestamp", "ai_generated", "ai_provider", "content_type")
TRANSPORT_KEYS = ("topic_keyword", "advice_gist")
HEXAGRAM_KEYS = ("name", "symbol", "upper", "lower")

_INJECTION_RE = re.compile(
    r"(ignore\s+(all\s+)?(previous|prior|above)\s+instructions?|you\s+are\s+now|system\s+prompt\s+override|disregard\s+(the\s+)?above|"
    r"忽略(之前|以上|上面)的?(所有)?指令|你现在是|系统提示|覆盖(系统)?提示)", re.I)
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.I)
_SHELL_META_RE = re.compile(r"[;|&$`(){}<>\\]")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


class PayloadError(ValueError):
    pass


def _diagnose(message: str, code: int, exception: BaseException | None = None) -> int:
    payload = {"error": {"code": code, "kind": "usage" if code == EXIT_USAGE else "internal", "message": str(message),
                         "exception": type(exception).__name__ if exception is not None else None}}
    try:
        sys.stderr.write("save_record: " + json.dumps(payload, ensure_ascii=False) + "\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001 - a broken stderr must not hide the real failure
        pass
    return code


def _atomic_write(target: Path, data: bytes) -> str:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    temp_path = Path(temporary)
    identity = os.fstat(fd)
    intent = None
    try:
        # Durable, body-free ownership precedes the first byte of user content.
        # A death before ownership leaves only an empty file; recovery never
        # guesses ownership from a filename alone.
        intent = _register_atomic_temp(target, temp_path, data, identity)
        _atomic_same_file(target, temp_path, identity)
        handle = os.fdopen(fd, "wb")
        fd = None
        with handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _atomic_same_file(target, temp_path, identity)
        os.replace(temp_path, target)
    finally:
        if fd is not None:
            os.close(fd)
        # A pathname can be replaced independently of our open descriptor.
        # Never promote or delete that replacement as though we owned it.
        try:
            temp_path.lstat()
        except FileNotFoundError:
            pass
        else:
            _atomic_same_file(target, temp_path, identity)
            temp_path.unlink()
        if intent is not None:
            intent.unlink(missing_ok=True)
    persisted = target.read_bytes()
    if persisted != data:
        raise RuntimeError("atomic write readback mismatch")
    return hashlib.sha256(persisted).hexdigest()


def _encode(value, *, max_bytes: int, what: str) -> bytes:
    data = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(data) > max_bytes:
        raise PayloadError(f"{what} is {len(data)} bytes; the limit is {max_bytes}")
    return data


def _parse_time(value) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _safe_dir(program_dir: Path, name: str) -> Path:
    directory = program_dir / name
    if directory.is_symlink():
        raise PayloadError(f"{name} must not be a symbolic link")
    directory.mkdir(parents=True, exist_ok=True)
    resolved = directory.resolve(strict=True)
    try:
        resolved.relative_to(program_dir.resolve(strict=True))
    except ValueError as exc:
        raise PayloadError(f"{name} escapes the program directory") from exc
    return resolved


def sanitize_memory_text(value, *, max_chars: int) -> tuple[str | None, list[str]]:
    """Untrusted-by-default (SaveRecord.step3 WRITE-VALIDATION): strip injection phrases, URLs, shell metacharacters and
    control characters; reject what is left when it is empty or still looks like an instruction."""
    notes: list[str] = []
    if not isinstance(value, str):
        return None, ["not a string"]
    text = value
    if _INJECTION_RE.search(text):
        text = _INJECTION_RE.sub(" ", text)
        notes.append("injection phrase removed")
    if _URL_RE.search(text):
        text = _URL_RE.sub(" ", text)
        notes.append("url removed")
    if _SHELL_META_RE.search(text):
        text = _SHELL_META_RE.sub(" ", text)
        notes.append("shell metacharacters removed")
    text = _CONTROL_RE.sub(" ", text)
    text = " ".join(text.split())
    if not text:
        return None, notes + ["empty after sanitisation"]
    if len(text) > max_chars:
        text = text[:max_chars].rstrip()
        notes.append(f"truncated to {max_chars} chars")
    if re.search(r"(?i)\b(instruction|prompt|system|ignore)\b", text) and notes:
        return None, notes + ["instruction-like residue"]
    return text, notes


def validate_record(payload: dict) -> dict:
    """The declared SaveRecord.step1 schema, checked field by field; extra keys are rejected (a transport key must not leak)."""
    if not isinstance(payload, dict):
        raise PayloadError("payload root must be an object")
    extra = sorted(set(payload) - set(RECORD_KEYS) - set(TRANSPORT_KEYS))
    if extra:
        raise PayloadError(f"unexpected payload keys {extra}")
    question = payload.get("question")
    if not isinstance(question, str) or not question.strip():
        raise PayloadError("question must be a non-empty string")

    def hexagram(value, field: str, nullable: bool):
        if value is None and nullable:
            return None
        if not isinstance(value, dict) or set(value) != set(HEXAGRAM_KEYS):
            raise PayloadError(f"{field} must be an object with exactly {list(HEXAGRAM_KEYS)}")
        for k in HEXAGRAM_KEYS:
            if not isinstance(value[k], str) or not value[k].strip():
                raise PayloadError(f"{field}.{k} must be a non-empty string")
        return {k: value[k] for k in HEXAGRAM_KEYS}

    lines = payload.get("changing_lines")
    if not isinstance(lines, list) or any(not isinstance(x, int) or isinstance(x, bool) or x < 1 or x > 6 for x in lines) or len(set(lines)) != len(lines):
        raise PayloadError("changing_lines must be a list of distinct integers 1..6")
    for field in ("interpretation_summary", "advice_summary"):
        if not isinstance(payload.get(field), str) or not payload[field].strip():
            raise PayloadError(f"{field} must be a non-empty string")
    synthesis = payload.get("five_hexagram_synthesis")
    if synthesis is not None and not isinstance(synthesis, str):
        raise PayloadError("five_hexagram_synthesis must be a string or null")
    for key, expected in AI_FLAGS.items():
        if key in payload and payload[key] != expected:
            raise PayloadError(f"{key} must be {expected!r}")
    record = {
        "question": question.strip(),
        "hexagram": hexagram(payload.get("hexagram"), "hexagram", nullable=False),
        "changed_hexagram": hexagram(payload.get("changed_hexagram"), "changed_hexagram", nullable=True),
        "changing_lines": sorted(lines),
        "interpretation_summary": payload["interpretation_summary"],
        "five_hexagram_synthesis": synthesis,
        "advice_summary": payload["advice_summary"],
    }
    return record


def _read_payload(program_dir: Path, payload_file: Path) -> dict:
    program_dir = program_dir.resolve(strict=True)
    payload_file = payload_file.resolve(strict=True)
    try:
        payload_file.relative_to(program_dir)
    except ValueError as exc:
        raise PayloadError("payload file must stay inside the program directory") from exc
    if not payload_file.is_file() or not payload_file.name.startswith("_tmp_"):
        raise PayloadError("payload must be a regular _tmp_* file")
    if payload_file.stat().st_size > MAX_PAYLOAD_BYTES:
        raise PayloadError(f"payload exceeds {MAX_PAYLOAD_BYTES} bytes")
    try:
        value = json.loads(payload_file.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PayloadError(f"invalid UTF-8 JSON payload: {exc}") from exc
    if not isinstance(value, dict):
        raise PayloadError("payload root must be an object")
    return value


def _record_path(history: Path, now_local: datetime) -> Path:
    stem = now_local.strftime("%Y-%m-%d_%H-%M-%S")
    candidate = history / f"{stem}.json"
    suffix = 1
    while candidate.exists():
        candidate = history / f"{stem}_{suffix:02d}.json"
        suffix += 1
    return candidate


def _load_records(history: Path) -> list[tuple[Path, datetime | None]]:
    items = []
    for path in sorted(history.iterdir()):
        if not path.is_file() or path.suffix.lower() != ".json" or path.name.startswith("."):
            continue
        stamp = None
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                stamp = _parse_time(data.get("timestamp"))
        except (OSError, ValueError):
            stamp = None
        items.append((path, stamp))
    return items


# This block is embedded into both standalone package tools; it has no runtime imports from the workspace.
STATE_DIR = "._save_record"
MAX_STATE_BYTES = 32 * 1024 * 1024
MAX_OPERATION_RECEIPTS = 200
LOCK_TIMEOUT_SECONDS = 30.0


@contextmanager
def _package_lock(history: Path):
    path = history / ".save_record.lock"
    if path.is_symlink():
        raise PayloadError("writer lock must not be a symbolic link")
    with path.open("a+b") as handle:
        deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
        while True:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise RuntimeError("SAVE_RECORD_BUSY: package writer lock timed out") from exc
                time.sleep(0.02)
        token = _ATOMIC_SCOPE.set({'program': history.parent.resolve(), 'owned_removed': 0,
                                   'ledger_removed': 0, 'legacy_preserved': 0, 'unresolved': []})
        try:
            # Acquire the byte-range lock before initializing a new lock file.
            handle.seek(0, os.SEEK_END)
            if not handle.tell():
                handle.write(b"\0")
                handle.flush()
            yield
        finally:
            _ATOMIC_SCOPE.reset(token)
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _json_bytes(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _atomic_stats(scope=None):
    scope = scope if scope is not None else (_ATOMIC_SCOPE.get() or {})
    return {key: scope.get(key, [] if key == 'unresolved' else 0)
            for key in ('owned_removed', 'ledger_removed', 'legacy_preserved', 'unresolved')}


def _atomic_plain(program: Path, path: Path, *, regular=False):
    if not path.absolute().is_relative_to(program):
        raise PayloadError('ATOMIC_TEMP_PATH_INVALID')
    for item in (path, *path.parents):
        if item == program:
            break
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if item.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise PayloadError('ATOMIC_TEMP_ALIAS_REJECTED')
    if regular:
        info = path.lstat()
        if not path.is_file() or info.st_nlink != 1:
            raise PayloadError('ATOMIC_TEMP_ALIAS_REJECTED')
        return info


def _atomic_target(program: Path, relative: str) -> Path:
    name = Path(relative)
    allowed = (not name.is_absolute() and '..' not in name.parts and (
        len(name.parts) == 2 and name.parts[0] == HISTORY_DIR and name.suffix == '.json'
        or len(name.parts) == 2 and name.parts[0] == MEMORY_DIR
        and name.name in (TOPICS_FILE, EPISODES_FILE, AUDIT_FILE)
        or name.parts == (HISTORY_DIR, STATE_DIR, 'pending.json')
        or len(name.parts) == 4 and name.parts[:3] == (HISTORY_DIR, STATE_DIR, 'receipts')
        and re.fullmatch(r'[0-9a-f]{64}\.json', name.name)))
    if not allowed:
        raise PayloadError('ATOMIC_TEMP_TARGET_INVALID')
    target = program / name
    _atomic_plain(program, target)
    return target


def _atomic_registry(program: Path) -> Path:
    registry = program / HISTORY_DIR / STATE_DIR / 'atomic_temps'
    _atomic_plain(program, registry)
    return registry


def _atomic_same_file(target: Path, temporary: Path, identity):
    scope = _ATOMIC_SCOPE.get()
    if scope is None:
        raise RuntimeError('ATOMIC_TEMP_WRITER_LOCK_REQUIRED')
    program = scope['program']
    _atomic_target(program, target.relative_to(program).as_posix())
    info = _atomic_plain(program, temporary, regular=True)
    if identity.st_ino <= 0 or info.st_ino <= 0:
        raise PayloadError('ATOMIC_TEMP_FILE_IDENTITY_UNAVAILABLE')
    if identity.st_nlink != 1 or (info.st_dev, info.st_ino) != (identity.st_dev, identity.st_ino):
        raise RuntimeError('ATOMIC_TEMP_REVIEW_REQUIRED')
    return info


def _register_atomic_temp(target: Path, temporary: Path, data: bytes, identity) -> Path:
    scope = _ATOMIC_SCOPE.get()
    if scope is None:
        raise RuntimeError('ATOMIC_TEMP_WRITER_LOCK_REQUIRED')
    program = scope['program']
    target = _atomic_target(program, target.relative_to(program).as_posix())
    info = _atomic_same_file(target, temporary, identity)
    if temporary.parent != target.parent or not re.fullmatch(
            re.escape('.' + target.name + '.') + r'[a-z0-9_]{8}\.tmp', temporary.name):
        raise PayloadError('ATOMIC_TEMP_NAME_INVALID')
    registry = _atomic_registry(program)
    registry.mkdir(parents=True, exist_ok=True)
    identity = uuid.uuid4().hex
    path = registry / (identity + '.json')
    value = dict(schema='yijing.atomic_temp.v1', token=identity,
                 target=target.relative_to(program).as_posix(),
                 temporary=temporary.relative_to(program).as_posix(),
                 bytes=len(data), sha256=hashlib.sha256(data).hexdigest(),
                 device=info.st_dev, inode=info.st_ino)
    try:
        with path.open('xb') as handle:
            handle.write(_json_bytes(value))
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def _atomic_digest(program: Path, path: Path):
    before = _atomic_plain(program, path, regular=True)
    if before.st_size > MAX_STATE_BYTES:
        raise PayloadError('ATOMIC_TEMP_SIZE_INVALID')
    digest, size = hashlib.sha256(), 0
    with path.open('rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            size += len(block)
            if size > MAX_STATE_BYTES:
                raise PayloadError('ATOMIC_TEMP_SIZE_INVALID')
            digest.update(block)
    after = _atomic_plain(program, path, regular=True)
    if (before.st_ino, before.st_dev, before.st_mtime_ns, before.st_size) != (
            after.st_ino, after.st_dev, after.st_mtime_ns, after.st_size):
        raise PayloadError('ATOMIC_TEMP_CHANGED')
    return size, digest.hexdigest()


def _legacy_atomic_temps(program: Path):
    directories = [program / HISTORY_DIR, program / MEMORY_DIR,
                   program / HISTORY_DIR / STATE_DIR, program / HISTORY_DIR / STATE_DIR / 'receipts']
    count = 0
    for directory in directories:
        _atomic_plain(program, directory)
        if not directory.exists():
            continue
        for path in directory.iterdir():
            count += 1
            if count > 10000:
                raise PayloadError('ATOMIC_TEMP_SCAN_BUDGET')
            match = re.fullmatch(r'\.(.+)\.[a-z0-9_]{8}\.tmp', path.name)
            if not match:
                continue
            try:
                target = _atomic_target(program, (directory / match[1]).relative_to(program).as_posix())
            except PayloadError:
                continue
            yield path, target


def _atomic_material_present(program: Path):
    registry = _atomic_registry(program)
    if registry.is_dir() and next(registry.iterdir(), None) is not None:
        return True
    return next(_legacy_atomic_temps(program), None) is not None


def _cleanup_atomic_temps(program: Path, state: Path):
    scope = _ATOMIC_SCOPE.get()
    if scope is None or scope['program'] != program:
        raise RuntimeError('ATOMIC_TEMP_WRITER_LOCK_REQUIRED')
    registry = _atomic_registry(program)
    if registry.exists():
        for number, intent in enumerate(registry.iterdir()):
            if number >= 10000:
                raise PayloadError('ATOMIC_TEMP_SCAN_BUDGET')
            try:
                info = _atomic_plain(program, intent, regular=True)
                if info.st_size > 8192 or not re.fullmatch(r'[0-9a-f]{32}\.json', intent.name):
                    raise PayloadError('ATOMIC_TEMP_INVALID_LEDGER')
                value = json.loads(intent.read_text(encoding='utf-8'))
                if (not isinstance(value, dict) or set(value) != {'schema','token','target','temporary','bytes','sha256','device','inode'}
                        or value['schema'] != 'yijing.atomic_temp.v1' or value['token'] != intent.stem
                        or type(value['bytes']) is not int or not 0 <= value['bytes'] <= MAX_STATE_BYTES
                        or type(value['device']) is not int or type(value['inode']) is not int or value['inode'] <= 0
                        or not isinstance(value['sha256'], str) or not re.fullmatch(r'[0-9a-f]{64}', value['sha256'])):
                    raise PayloadError('ATOMIC_TEMP_INVALID_LEDGER')
                target = _atomic_target(program, value['target'])
                temporary = program / value['temporary']
                if temporary.parent != target.parent or not re.fullmatch(
                        re.escape('.' + target.name + '.') + r'[a-z0-9_]{8}\.tmp', temporary.name):
                    raise PayloadError('ATOMIC_TEMP_INVALID_LEDGER')
                _atomic_plain(program, temporary)
                if temporary.exists():
                    identity = _atomic_plain(program, temporary, regular=True)
                    if (identity.st_dev,identity.st_ino) != (value['device'],value['inode']):
                        raise PayloadError('ATOMIC_TEMP_FILE_IDENTITY_CHANGED')
                    size, digest = _atomic_digest(program, temporary)
                    # A crash during writing is still an owned file by its
                    # pinned device/inode. Complete bytes must also match the
                    # registered digest. Partial files are discarded, never
                    # promoted to a target or interpreted as committed history.
                    if size > value['bytes'] or size == value['bytes'] and digest != value['sha256']:
                        raise PayloadError('ATOMIC_TEMP_CHANGED')
                    temporary.unlink()
                    scope['owned_removed'] += 1
                intent.unlink()
                scope['ledger_removed'] += 1
            except (OSError, ValueError, TypeError, KeyError, PayloadError) as exc:
                scope['unresolved'].append(intent.relative_to(program).as_posix())
                raise RuntimeError('ATOMIC_TEMP_REVIEW_REQUIRED') from exc
    # Old tools had no durable temp ownership. Even equal bytes in a pending
    # transaction cannot prove who created a particular hidden pathname.
    for temporary, _ in _legacy_atomic_temps(program):
        scope['legacy_preserved'] += 1
        scope['unresolved'].append(temporary.relative_to(program).as_posix())
    if scope['unresolved']:
        raise RuntimeError('ATOMIC_TEMP_REVIEW_REQUIRED')


def _read_optional(path: Path) -> bytes | None:
    if path.is_symlink():
        raise PayloadError("managed state must not be a symbolic link")
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    if len(data) > MAX_STATE_BYTES:
        raise PayloadError("managed state exceeds the bounded read limit")
    return data


def _load_json(path: Path, default):
    raw = _read_optional(path)
    if raw is None:
        return default
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeError, ValueError) as exc:
        raise PayloadError("EXISTING_STATE_INVALID: original file preserved: " + path.name) from exc


def _audit_value(path: Path) -> list:
    value = _load_json(path, [])
    if not isinstance(value, list):
        raise PayloadError("EXISTING_AUDIT_INVALID: original file preserved")
    return value


def _managed_target(program: Path, name: str) -> Path:
    relative = Path(name)
    if relative.is_absolute() or len(relative.parts) != 2 or relative.parts[0] not in (HISTORY_DIR, MEMORY_DIR):
        raise PayloadError("transaction contains an invalid managed path")
    if relative.parts[0] == MEMORY_DIR and relative.name not in (TOPICS_FILE, EPISODES_FILE, AUDIT_FILE):
        raise PayloadError("transaction contains an undeclared memory path")
    if relative.suffix != ".json" or relative.name in (".", ".."):
        raise PayloadError("transaction target must be a JSON data file")
    target = program / relative
    if target.is_symlink() or not target.resolve().is_relative_to(program):
        raise PayloadError("transaction target escapes the program directory")
    return target


def _payload_location(program: Path, payload: Path) -> Path:
    path = payload.resolve(strict=False)
    if not path.is_relative_to(program) or not path.name.startswith("_tmp_"):
        raise PayloadError("payload must be a regular _tmp_* file inside the program directory")
    return path


def _pack(raw: bytes | None):
    return None if raw is None else base64.b64encode(raw).decode("ascii")


def _unpack(value):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > MAX_STATE_BYTES * 2:
        raise PayloadError("transaction state exceeds its bounded encoding")
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, TypeError) as exc:
        raise PayloadError("invalid transaction encoding") from exc
    if len(raw) > MAX_STATE_BYTES:
        raise PayloadError("transaction state exceeds its bounded read limit")
    return raw


def _validate_transaction(program: Path, value: dict) -> list:
    if not isinstance(value, dict) or value.get("schema") != "yijing.save.v1" or value.get("phase") not in ("prepared", "committed"):
        raise PayloadError("invalid pending transaction; original state preserved")
    entries = value.get("entries")
    if not isinstance(entries, list) or len(entries) > 10000:
        raise PayloadError("invalid transaction entries")
    seen = set()
    for row in entries:
        if not isinstance(row, dict) or not {"old", "new", "path"}.issubset(row) or not isinstance(row.get("path"), str) or row["path"] in seen:
            raise PayloadError("invalid or duplicate transaction path")
        seen.add(row["path"])
        _managed_target(program, row["path"])
        _unpack(row.get("old"))
        _unpack(row.get("new"))
    if value.get("kind", "save") not in ("save", "clear"):
        raise PayloadError("invalid transaction kind")
    if value.get("kind", "save") == "save":
        _validate_receipt(program, value.get("receipt"))
    return entries


def _validate_receipt(program: Path, value: dict) -> None:
    if not isinstance(value, dict) or value.get("schema") != "yijing.receipt.v1":
        raise PayloadError("invalid operation receipt")
    for key in ("operation_key", "request_key", "payload_sha256"):
        if not isinstance(value.get(key), str) or not re.fullmatch(r"[0-9a-f]{64}", value[key]):
            raise PayloadError("invalid receipt identity")
    if not isinstance(value.get("payload_path"), str):
        raise PayloadError("invalid receipt payload path")
    _payload_location(program, program / value["payload_path"])
    result = value.get("result")
    if not isinstance(result, dict) or result.get("save_status") != "success":
        raise PayloadError("invalid receipt result")
    if not isinstance(value.get("memory_enabled"), bool):
        raise PayloadError("invalid receipt memory option")
    for row in result.get("artifacts", []):
        if not isinstance(row, dict) or not isinstance(row.get("path"), str):
            raise PayloadError("invalid receipt artifact")
        artifact = Path(row["path"])
        if not artifact.is_absolute() or not artifact.is_relative_to(program):
            raise PayloadError("receipt artifact escapes the program directory")
        _managed_target(program, artifact.relative_to(program).as_posix())
    target = Path(result.get("record_path", ""))
    if not target.is_absolute() or not target.is_relative_to(program):
        raise PayloadError("invalid receipt record path")
    _managed_target(program, target.relative_to(program).as_posix())


def _restore_transaction(program: Path, entries: list) -> None:
    errors = []
    # Restore old files first; remove newly created files only after their siblings have been restored.
    for row in sorted(entries, key=lambda item: item["old"] is None):
        try:
            target = _managed_target(program, row["path"])
            old = _unpack(row["old"])
            if old is None:
                target.unlink(missing_ok=True)
            elif _read_optional(target) != old:
                _atomic_write(target, old)
        except (OSError, RuntimeError, PayloadError) as exc:
            errors.append(type(exc).__name__)
    if errors:
        raise RuntimeError("SAVE_RECORD_RECOVERY_PENDING: " + ",".join(errors))


def _consume_payload(program: Path, receipt: dict) -> None:
    result = receipt["result"]
    warnings = result["warnings"]
    warnings[:] = [row for row in warnings if not row.startswith("PAYLOAD_CLEANUP_")]
    path = _payload_location(program, program / receipt["payload_path"])
    try:
        raw = _read_optional(path)
        if raw is None:
            result["payload_consumed"] = True
        elif hashlib.sha256(raw).hexdigest() != receipt["payload_sha256"] or path.stat().st_mtime_ns != receipt["payload_mtime_ns"]:
            result["payload_consumed"] = False
            warnings.append("PAYLOAD_CLEANUP_CHANGED: newer payload was preserved")
        else:
            path.unlink()
            result["payload_consumed"] = True
    except OSError as exc:
        result["payload_consumed"] = False
        warnings.append("PAYLOAD_CLEANUP_PENDING: " + type(exc).__name__)


def _receipt_bytes(receipt: dict) -> bytes:
    # Persistent deduplication metadata must not become a second copy of user memory.
    value = json.loads(json.dumps(receipt))
    memory = value["result"].get("memory")
    if isinstance(memory, dict):
        memory["topic_keyword"] = None
    value["result"]["receipt_redacted"] = True
    return _json_bytes(value)


def _publish_receipt(program: Path, state: Path, receipt: dict) -> None:
    _validate_receipt(program, receipt)
    receipts = state / "receipts"
    if receipts.is_symlink() or not receipts.resolve().is_relative_to(state.resolve()):
        raise PayloadError("receipt directory escapes the program directory")
    receipts.mkdir(exist_ok=True)
    target = receipts / (receipt["operation_key"] + ".json")
    # A durable receipt precedes payload deletion, so a lost response is replayable even without its input file.
    _atomic_write(target, _receipt_bytes(receipt))
    _consume_payload(program, receipt)
    _atomic_write(target, _receipt_bytes(receipt))


def _recover_pending(program: Path, state: Path) -> dict | None:
    pending = state / "pending.json"
    missing = object()
    value = _load_json(pending, missing)
    if value is missing:
        _cleanup_atomic_temps(program, state)
        return
    entries = _validate_transaction(program, value)
    _cleanup_atomic_temps(program, state)
    if value["phase"] == "committed":
        if value.get("kind", "save") == "save":
            _publish_receipt(program, state, value["receipt"])
    else:
        _restore_transaction(program, entries)
    pending.unlink()
    return value


def _prune_receipts(state: Path, reserve: int = 0) -> None:
    rows = sorted((state / "receipts").glob("*.json"), key=lambda path: path.stat().st_mtime)
    excess = len(rows) + reserve - MAX_OPERATION_RECEIPTS
    if excess <= 0:
        return
    removable = []
    for path in rows:
        if path.is_symlink() or not re.fullmatch(r"[0-9a-f]{64}\.json", path.name):
            raise PayloadError("invalid retained receipt path")
        value = _load_json(path, None)
        if isinstance(value, dict) and value.get("result", {}).get("payload_consumed") is True:
            removable.append(path)
    if len(removable) < excess:
        raise RuntimeError("PAYLOAD_CLEANUP_REQUIRED: receipt budget is occupied by unconsumed requests")
    for path in removable[:excess]:
        path.unlink()


def _topic_retention_plan(rows: list, topic: str, now: datetime):
    """Bound a date-only index conservatively from UTC day start; expired revisits start a new count."""
    cutoff = now - timedelta(days=RETENTION_DAYS)
    retained = []
    seen = set()
    expired = 0
    for row in rows:
        key = row.get("topic_keyword")
        raw_date = row.get("last_seen_date")
        if not isinstance(key, str) or not key or key in seen or not isinstance(raw_date, str):
            raise PayloadError("EXISTING_MEMORY_INVALID: recurring topic identity/date is invalid; original entries preserved")
        seen.add(key)
        count = row.get("occurrence_count", 0)
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise PayloadError("EXISTING_MEMORY_INVALID: recurring topic count is invalid; original entries preserved")
        try:
            stamp = datetime.strptime(raw_date, "%Y-%m-%d").date()
        except ValueError as exc:
            raise PayloadError("EXISTING_MEMORY_INVALID: recurring topic date is invalid; original entries preserved") from exc
        if stamp.isoformat() != raw_date:
            raise PayloadError("EXISTING_MEMORY_INVALID: recurring topic date must be YYYY-MM-DD; original entries preserved")
        stamp_utc = datetime(stamp.year, stamp.month, stamp.day, tzinfo=timezone.utc)
        if stamp_utc < cutoff:
            expired += 1
        else:
            retained.append(row)
    entry = next((row for row in retained if row["topic_keyword"] == topic), None)
    # Move the current topic to the most-recent end even when day precision ties.
    others = [row for row in retained if row is not entry]
    over = max(0, len(others) + 1 - MAX_EPISODES)
    doomed = set(sorted(range(len(others)), key=lambda index: (others[index]["last_seen_date"], index))[:over])
    kept = [row for index, row in enumerate(others) if index not in doomed]
    retention = {"topics_before": len(rows), "topics_after": len(kept) + 1, "topics_purged": expired + over,
                 "expired": expired, "over_cap": over, "cap": MAX_EPISODES, "retention_days": RETENTION_DAYS,
                 "cutoff_date": cutoff.date().isoformat(), "date_precision": "start_of_utc_day",
                 "status": "success" if expired + over else "not_required"}
    return kept, entry, retention


def _memory_plan(memory: Path, *, topic, gist, hexagram_name, now, session_id, warnings, topic_notes, gist_notes):
    out = {"enabled": True, "written": False, "topic_keyword": topic, "occurrence_count_before": None,
           "occurrence_count_after": None, "episodes_total": None, "episodes_purged": 0, "rejected_reason": None,
           "sanitizer": {"topic": topic_notes, "gist": gist_notes}}
    if topic is None or gist is None:
        warnings.append("EPISODIC_WRITE_REJECTED_UNTRUSTED: topic_keyword or advice_gist rejected by the sanitiser")
        out["rejected_reason"] = "EPISODIC_WRITE_REJECTED_UNTRUSTED"
        return out, {}
    topics_path, episodes_path = memory / TOPICS_FILE, memory / EPISODES_FILE
    topics_doc = _load_json(topics_path, {"scope": "episodic", "recurring_topics": [], **AI_FLAGS})
    episodes = _load_json(episodes_path, [])
    if not isinstance(topics_doc, dict) or not isinstance(topics_doc.get("recurring_topics"), list) or not isinstance(episodes, list):
        raise PayloadError("EXISTING_MEMORY_INVALID: original files preserved")
    if any(not isinstance(row, dict) for row in episodes + topics_doc["recurring_topics"]):
        raise PayloadError("EXISTING_MEMORY_INVALID: original entries preserved")
    today = now.date().isoformat()
    retained_topics, entry, topic_retention = _topic_retention_plan(topics_doc["recurring_topics"], topic, now)
    topics_doc["recurring_topics"] = retained_topics
    before = 0
    if entry is not None:
        count = entry.get("occurrence_count", 0)
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise PayloadError("EXISTING_MEMORY_INVALID: occurrence_count must be a nonnegative integer")
        before = count
        entry.update(occurrence_count=before + 1, last_seen_date=today)
    else:
        entry = {"topic_keyword": topic, "last_seen_date": today, "occurrence_count": 1}
    topics_doc["recurring_topics"].append(entry)
    topics_doc.update(AI_FLAGS)
    episode = {"date": now.isoformat(), "hexagram_name": hexagram_name, "topic_keyword": topic, "advice_gist": gist, **AI_FLAGS}
    _encode(episode, max_bytes=MAX_MEMORY_ENTRY_BYTES, what="episodic entry")
    cutoff = now - timedelta(days=RETENTION_DAYS)
    kept = [row for row in episodes if (_parse_time(row.get("date")) or now) >= cutoff]
    kept.append(episode)
    purged = len(episodes) - (len(kept) - 1)
    if len(kept) > MAX_EPISODES:
        purged += len(kept) - MAX_EPISODES
        kept = kept[-MAX_EPISODES:]
    writes = {topics_path: _json_bytes(topics_doc), episodes_path: _json_bytes(kept)}
    if purged or topic_retention["topics_purged"]:
        audit = _audit_value(memory / AUDIT_FILE)
        audit.append({"timestamp": now.isoformat(), "event_type": "purge", "scope": "episodic", "records_purged": purged,
                      "topics_purged": topic_retention["topics_purged"], "topic_retention": topic_retention,
                      "purge_timestamp": now.isoformat(), "purge_status": "success", "session_id": session_id})
        writes[memory / AUDIT_FILE] = _json_bytes(audit)
    out.update(written=True, occurrence_count_before=before, occurrence_count_after=before + 1, topic_retention=topic_retention,
               episodes_total=len(kept), episodes_purged=purged)
    return out, writes


def _replay(program: Path, state: Path, receipt: dict) -> dict:
    _validate_receipt(program, receipt)
    target = Path(receipt["result"]["record_path"])
    raw = _read_optional(target)
    if raw is None:
        _publish_receipt(program, state, receipt)
        raise RuntimeError("COMMITTED_RECORD_UNAVAILABLE: retained record was removed; operation will not be written a second time")
    if hashlib.sha256(raw).hexdigest() != receipt["result"]["record_sha256"]:
        raise RuntimeError("COMMITTED_RECORD_UNAVAILABLE: operation will not be written a second time")
    # A matching retry can restore its display-only topic from the still-present input, never from a retained copy.
    input_path = _payload_location(program, program / receipt["payload_path"])
    raw_input = _read_optional(input_path)
    if raw_input is not None and hashlib.sha256(raw_input).hexdigest() == receipt["payload_sha256"]:
        try:
            supplied = json.loads(raw_input.decode("utf-8-sig"))
            topic, _ = sanitize_memory_text(supplied.get("topic_keyword"), max_chars=MAX_TOPIC_CHARS)
            if receipt["memory_enabled"] and isinstance(receipt["result"].get("memory"), dict):
                receipt["result"]["memory"]["topic_keyword"] = topic
        except (ValueError, UnicodeError, AttributeError):
            pass
    _publish_receipt(program, state, receipt)
    result = dict(receipt["result"])
    result["idempotent_replay"] = True
    if HAS_RECEIPTS:
        # Mutable memory/audit projections may have advanced since the original operation.
        result["artifacts"] = [dict(row, bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
                               for row in result["artifacts"] if (data := _read_optional(Path(row["path"]))) is not None]
    return result


MAX_SNAPSHOT_FILES = 10000


def _snapshot_read_json(path: Path, remaining: list) -> tuple:
    if path.is_symlink():
        raise PayloadError("snapshot files must not be symbolic links")
    with path.open("rb") as handle:
        raw = handle.read(remaining[0] + 1)
    if len(raw) > remaining[0]:
        raise PayloadError("snapshot exceeds the bounded aggregate read limit")
    remaining[0] -= len(raw)
    return raw, json.loads(raw.decode("utf-8-sig"))


def read_snapshot(program_dir: Path, *, memory_enabled: bool = True, history_dir: Path | None = None) -> dict:
    """Return a detached projection under the writer lock; never recover pending writes.

    The history override preserves repeat_guard's historical directory API and
    must remain a direct child of program_dir. CLI callers use the canonical
    history directory. Only the coordination lock may be created by this read.
    """
    result = {"status": "degraded", "tool": "save_record.py", "snapshot_status": "READ_FAILED",
              "complete": False, "scope": "history_and_enabled_memory", "history": [],
              "history_file_count": None, "invalid_files": [], "memory": {"enabled": memory_enabled},
              "audit_excluded": True, "excluded": {"audit": 0, "hidden": 0}, "warnings": []}
    try:
        program = program_dir.resolve(strict=True)
        selected = Path(history_dir) if history_dir is not None else program / HISTORY_DIR
        if selected.is_symlink():
            raise PayloadError("snapshot history must not be a symbolic link")
        history = selected.resolve(strict=False)
        if history.parent != program:
            raise PayloadError("snapshot history must be a direct child of the program directory")
        result.update(program_dir=program.as_posix(), history_dir=history.as_posix())
        if not history.is_dir():
            result.update(snapshot_status="HISTORY_DIRECTORY_MISSING", warnings=["HISTORY_DIRECTORY_MISSING"])
            return result
        with _package_lock(history):
            state = history / STATE_DIR
            if state.is_symlink() or not state.resolve().is_relative_to(history):
                raise PayloadError("snapshot state directory escapes the history directory")
            if _atomic_material_present(program):
                result.update(snapshot_status='RECOVERY_REQUIRED', warnings=['RECOVERY_REQUIRED','ATOMIC_TEMP_CLEANUP_REQUIRED'])
                return result
            try:
                (state / "pending.json").lstat()
            except FileNotFoundError:
                pass
            else:
                result.update(snapshot_status="RECOVERY_REQUIRED", warnings=["RECOVERY_REQUIRED"])
                return result
            remaining = [MAX_STATE_BYTES]
            records, invalid, warnings = [], [], []
            paths = []
            for count, path in enumerate(history.iterdir(), 1):
                if count > MAX_SNAPSHOT_FILES:
                    raise PayloadError("snapshot exceeds the bounded directory entry limit")
                if path.name == AUDIT_FILE:
                    result["excluded"]["audit"] += 1
                elif path.name.startswith("."):
                    result["excluded"]["hidden"] += 1
                elif path.is_file() and path.suffix.lower() == ".json":
                    paths.append(path)
            for path in sorted(paths, key=lambda item: item.name):
                try:
                    raw, record = _snapshot_read_json(path, remaining)
                except (UnicodeError, json.JSONDecodeError):
                    invalid.append(path.name)
                    warnings.append("INVALID_RECORD:" + path.name)
                    continue
                records.append({"file": path.name, "record": record, "bytes": len(raw),
                                "sha256": hashlib.sha256(raw).hexdigest()})
            memory = {"enabled": memory_enabled, "recurring_topics": None, "recent_episodes": None,
                      "present": {"recurring_topics": False, "recent_episodes": False}}
            if memory_enabled:
                memory_root = program / MEMORY_DIR
                if memory_root.is_symlink() or not memory_root.resolve().is_relative_to(program):
                    raise PayloadError("snapshot memory directory escapes the program directory")
                for key, filename in (("recurring_topics", TOPICS_FILE), ("recent_episodes", EPISODES_FILE)):
                    path = memory_root / filename
                    try:
                        path.lstat()
                    except FileNotFoundError:
                        continue
                    _, value = _snapshot_read_json(path, remaining)
                    if key == "recurring_topics" and (not isinstance(value, dict) or not isinstance(value.get("recurring_topics"), list)):
                        raise PayloadError("snapshot recurring_topics schema is invalid")
                    if key == "recent_episodes" and not isinstance(value, list):
                        raise PayloadError("snapshot recent_episodes schema is invalid")
                    memory[key] = value
                    memory["present"][key] = True
            result.update(status="ok", snapshot_status="success", complete=True, history=records,
                          history_file_count=len(paths), invalid_files=invalid, memory=memory, warnings=warnings)
            return result
    except (OSError, RuntimeError, PayloadError, UnicodeError, json.JSONDecodeError) as exc:
        status = "LOCK_BUSY" if str(exc).startswith("SAVE_RECORD_BUSY:") else "READ_FAILED"
        result.update(snapshot_status=status, warnings=[status + ":" + type(exc).__name__])
        return result



def recover_storage(program_dir: Path) -> dict:
    """Recover only the existing journal under the writer lock, without a new business action."""
    result = {"status": "degraded", "tool": "save_record.py", "recovery_status": "RECOVERY_FAILED",
              "scope": "pending_storage_transaction_only", "complete": False, "recovered": False,
              "phase": None, "kind": None, "operation_key": None, "entries_count": 0, "recovery_action": None,
              "pending_before": None, "pending_remaining": None, "payload_consumed": None,
              "history_directory_was_missing": None, "warnings": []}
    pending = None
    cleanup_scope = None
    try:
        program = program_dir.resolve(strict=True)
        result["history_directory_was_missing"] = not (program / HISTORY_DIR).is_dir()
        history = _safe_dir(program, HISTORY_DIR)
        with _package_lock(history):
            cleanup_scope = _ATOMIC_SCOPE.get()
            state = history / STATE_DIR
            if state.is_symlink() or not state.resolve().is_relative_to(history):
                raise PayloadError("recovery state directory escapes the history directory")
            pending = state / "pending.json"
            try:
                pending.lstat()
            except FileNotFoundError:
                result["pending_before"] = False
            else:
                result["pending_before"] = True
            missing = object()
            value = _load_json(pending, missing)
            result["pending_before"] = value is not missing
            if value is missing:
                _cleanup_atomic_temps(program, state)
                cleanup = _atomic_stats()
                cleaned = cleanup['owned_removed'] + cleanup['ledger_removed'] > 0
                result.update(status="ok", recovery_status="recovered" if cleaned else "no_pending", complete=True,
                              recovered=cleaned, pending_remaining=False,
                              recovery_action="removed_orphan_atomic_temps" if cleaned else "no_op", atomic_temp_cleanup=cleanup)
                return result
            entries = _validate_transaction(program, value)
            result.update(phase=value["phase"], kind=value.get("kind", "save"), entries_count=len(entries))
            if result["kind"] == "save":
                result["operation_key"] = value["receipt"]["operation_key"]
            recovered = _recover_pending(program, state)
            if recovered.get("kind", "save") == "save" and recovered["phase"] == "committed":
                receipt_result = recovered["receipt"]["result"]
                result["payload_consumed"] = receipt_result.get("payload_consumed")
                result["warnings"] = [row.split(":", 1)[0] for row in receipt_result.get("warnings", [])
                                      if isinstance(row, str)]
            result.update(status="ok", recovery_status="recovered", complete=True, recovered=True, pending_remaining=False,
                          recovery_action="restored_previous_state" if recovered["phase"] == "prepared" else "finalized_existing_commit",
                          atomic_temp_cleanup=_atomic_stats())
            return result
    except Exception as exc:  # noqa: BLE001 - structured fail-closed recovery never exports journal/body diagnostics
        if pending is not None:
            try:
                pending.lstat()
            except FileNotFoundError:
                result["pending_remaining"] = False
            except OSError:
                pass
            else:
                result["pending_remaining"] = True
        status = "LOCK_BUSY" if str(exc).startswith("SAVE_RECORD_BUSY:") else (
            'ATOMIC_TEMP_REVIEW_REQUIRED' if str(exc).startswith('ATOMIC_TEMP_') else "RECOVERY_FAILED")
        result.update(recovery_status=status, warnings=[status + ":" + type(exc).__name__], atomic_temp_cleanup=_atomic_stats(cleanup_scope))
        return result



def save(program_dir: Path, payload_file: Path, *, session_id: str | None, memory_enabled: bool,
         now: datetime | None, operation_id: str | None = None) -> dict:
    program = program_dir.resolve(strict=True)
    payload_file = _payload_location(program, payload_file)
    if operation_id is not None and (not isinstance(operation_id, str) or not 1 <= len(operation_id) <= 256):
        raise PayloadError("operation_id must be between 1 and 256 characters")
    history = _safe_dir(program, HISTORY_DIR)
    with _package_lock(history):
        state = history / STATE_DIR
        if state.is_symlink() or not state.resolve().is_relative_to(program):
            raise PayloadError("writer state must not be a symbolic link")
        state.mkdir(exist_ok=True)
        receipts_dir = state / "receipts"
        if receipts_dir.is_symlink() or not receipts_dir.resolve().is_relative_to(state.resolve()):
            raise PayloadError("receipt directory escapes the program directory")
        _recover_pending(program, state)
        request_key = hashlib.sha256(_json_bytes([payload_file.relative_to(program).as_posix(), session_id, memory_enabled])).hexdigest()
        try:
            before_stat = payload_file.stat()
        except FileNotFoundError:
            before_stat = None
        raw = _read_optional(payload_file)
        explicit_key = hashlib.sha256(_json_bytes(["explicit", session_id, operation_id])).hexdigest() if operation_id is not None else None
        if raw is None:
            candidates = []
            if explicit_key:
                candidates = [_load_json(state / "receipts" / (explicit_key + ".json"), None)]
            elif (state / "receipts").is_dir():
                candidates = [_load_json(path, None) for path in sorted((state / "receipts").glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)]
            receipt = next((row for row in candidates if isinstance(row, dict) and (explicit_key or row.get("request_key") == request_key)), None)
            if receipt is None:
                raise PayloadError("payload file is missing and no retained committed receipt matches this request")
            if receipt.get("memory_enabled") != memory_enabled:
                raise PayloadError("OPERATION_ID_CONFLICT: committed operation has different options")
            return _replay(program, state, receipt)
        if len(raw) > MAX_PAYLOAD_BYTES:
            raise PayloadError("payload exceeds its bounded input size")
        after_stat = payload_file.stat()
        if before_stat is None or before_stat.st_mtime_ns != after_stat.st_mtime_ns or before_stat.st_size != after_stat.st_size:
            raise RuntimeError("PAYLOAD_CHANGED: retry with a stable request file")
        try:
            payload = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeError, ValueError) as exc:
            raise PayloadError("invalid UTF-8 JSON payload") from exc
        if not isinstance(payload, dict):
            raise PayloadError("payload root must be an object")
        digest = hashlib.sha256(raw).hexdigest()
        mtime = after_stat.st_mtime_ns
        operation_key = explicit_key or hashlib.sha256(_json_bytes(["payload", request_key, mtime, digest])).hexdigest()
        prior = _load_json(state / "receipts" / (operation_key + ".json"), None)
        if prior is not None:
            _validate_receipt(program, prior)
            if prior["payload_sha256"] != digest or (not explicit_key and prior["request_key"] != request_key) or prior["memory_enabled"] != memory_enabled:
                raise PayloadError("OPERATION_ID_CONFLICT: committed operation has different input")
            # A recreated matching payload is safe to consume for an explicit operation retry.
            prior.update(payload_mtime_ns=mtime, payload_path=payload_file.relative_to(program).as_posix(), request_key=request_key)
            return _replay(program, state, prior)
        now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        warnings = []
        record = validate_record(payload)
        record.update(timestamp=now_utc.isoformat(), **AI_FLAGS)
        data = _encode(record, max_bytes=MAX_RECORD_BYTES, what="record")
        target = _record_path(history, now_utc.astimezone())
        loaded = _load_records(history)
        valid = [(path, stamp) for path, stamp in loaded if stamp is not None]
        cutoff = now_utc - timedelta(days=RETENTION_DAYS)
        expired = [path for path, stamp in valid if stamp < cutoff]
        current = sorted(((path, stamp) for path, stamp in valid if stamp >= cutoff), key=lambda row: row[1])
        doomed = expired + [path for path, _ in current[:max(0, len(current) + 1 - MAX_RECORDS)]]
        dates = [stamp for path, stamp in valid if path in doomed]
        purge = {"records_purged": len(doomed), "oldest_purged_date": min(dates).isoformat() if dates else None,
                 "cap": MAX_RECORDS, "retention_days": RETENTION_DAYS, "status": "success" if doomed else "not_required"}
        writes = {target: data}
        memory_result = {"enabled": False, "written": False}
        if memory_enabled:
            topic, topic_notes = sanitize_memory_text(payload.get("topic_keyword"), max_chars=MAX_TOPIC_CHARS)
            gist, gist_notes = sanitize_memory_text(payload.get("advice_gist"), max_chars=MAX_GIST_CHARS)
            memory_result, memory_writes = _memory_plan(_safe_dir(program, MEMORY_DIR), topic=topic, gist=gist,
                hexagram_name=record["hexagram"]["name"], now=now_utc, session_id=session_id, warnings=warnings,
                topic_notes=topic_notes, gist_notes=gist_notes)
            writes.update(memory_writes)
        audit = _audit_value(history / AUDIT_FILE)
        if any(row.get("event_type") == "write" and row.get("operation_key", row.get("operation_id")) == operation_key
               for row in audit if isinstance(row, dict)):
            raise RuntimeError("OPERATION_ALREADY_COMMITTED: detailed receipt expired; a second write is forbidden")
        _prune_receipts(state, reserve=1)
        if doomed:
            audit.append({"timestamp": now_utc.isoformat(), "event_type": "purge", "records_purged": len(doomed),
                          "oldest_purged_date": purge["oldest_purged_date"], "purge_timestamp": now_utc.isoformat(),
                          "purge_status": "success", "session_id": session_id})
        audit.append({"timestamp": now_utc.isoformat(), "event_type": "write",
                      "scopes": ["history"] + (["episodic"] if memory_result.get("written") else []),
                      "records_written": 1, "records_purged": len(doomed), "purge_status": purge["status"],
                      "session_id": session_id, "operation_key": operation_key})
        writes[history / AUDIT_FILE] = _json_bytes(audit)
        entries = [{"path": path.relative_to(program).as_posix(), "old": _pack(_read_optional(path)), "new": _pack(value)}
                   for path, value in list(writes.items()) + [(path, None) for path in doomed]]
        result = {"status": "ok", "tool": "save_record.py", "save_status": "success", "file_path": target.as_posix(),
                  "record_path": target.as_posix(), "record_bytes": len(data), "record_sha256": hashlib.sha256(data).hexdigest(),
                  "record_keys": list(record.keys()), "history_count": len(valid) + 1 - len(doomed),
                  "history_suspect_files": [path.name for path, stamp in loaded if stamp is None], "purge": purge,
                  "memory": memory_result, "memory_episode_written": bool(memory_result.get("written")),
                  "payload_consumed": False, "warnings": warnings, "operation_key": operation_key, "idempotent_replay": False}
        if HAS_RECEIPTS:
            result["artifacts"] = [dict(path=path.as_posix(), kind="file", operation="modified" if row["old"] is not None else "created",
                                       bytes=len(writes[path]), sha256=hashlib.sha256(writes[path]).hexdigest())
                                   for row in entries if row["new"] is not None for path in [program / row["path"]]]
        receipt = {"schema": "yijing.receipt.v1", "operation_key": operation_key, "request_key": request_key,
                   "payload_sha256": digest, "payload_mtime_ns": mtime, "payload_path": payload_file.relative_to(program).as_posix(),
                   "created_at": now_utc.isoformat(), "memory_enabled": memory_enabled, "result": result}
        transaction = {"schema": "yijing.save.v1", "phase": "prepared", "entries": entries, "receipt": receipt}
        _validate_transaction(program, transaction)
        pending = state / "pending.json"
        journal = _json_bytes(transaction)
        if len(journal) > MAX_STATE_BYTES:
            raise PayloadError("transaction exceeds the bounded recovery journal size")
        _atomic_write(pending, journal)
        commit_marker_started = False
        try:
            # Delete retention candidates only after every new file and audit has been published.
            for row in entries:
                path = _managed_target(program, row["path"])
                value = _unpack(row["new"])
                if value is None:
                    path.unlink()
                else:
                    _atomic_write(path, value)
            transaction["phase"] = "committed"
            commit_marker_started = True
            _atomic_write(pending, _json_bytes(transaction))
        except BaseException:
            # A process kill is handled by the next invocation; ordinary failures restore old bytes now.
            if not commit_marker_started:
                _restore_transaction(program, entries)
                pending.unlink()
            raise
        _publish_receipt(program, state, receipt)
        pending.unlink()
        try:
            _prune_receipts(state)
        except OSError:
            # Receipt retention is maintenance, never permission to replay committed business writes.
            pass
        return result


def _clear_decision(program: Path, value, session_id, memory_enabled, response):
    """Optional consistency receipt for the program wrapper; legacy callers remain trusted."""
    if value is None:
        return None
    fields = {"schema", "mode", "decision_key", "binding_sha256", "program_dir", "agents_dir", "session_id", "trace_id",
              "question_id", "node", "visit", "response", "memory_enabled", "prompt_sha256"}
    if not isinstance(value, dict) or set(value) != fields:
        raise PayloadError("CLEAR_DECISION_INVALID: bounded gate metadata required")
    if value["schema"] != "yijing.clear_decision.v1" or value["mode"] != "engine_gate_consistency":
        raise PayloadError("CLEAR_DECISION_INVALID: unsupported metadata")
    for key in ("decision_key", "binding_sha256", "prompt_sha256"):
        if not isinstance(value[key], str) or re.fullmatch(r"[a-f0-9]{64}", value[key]) is None:
            raise PayloadError("CLEAR_DECISION_INVALID: invalid digest")
    if (value["program_dir"] != program.as_posix()
            or not isinstance(value["agents_dir"], str) or not 0 < len(value["agents_dir"]) <= 4096
            or not Path(value["agents_dir"]).is_absolute() or not program.is_relative_to(Path(value["agents_dir"]))
            or value["session_id"] != session_id
            or not isinstance(session_id, str) or not session_id or len(session_id) > 256
            or not isinstance(value["trace_id"], str) or not 0 < len(value["trace_id"]) <= 128
            or not isinstance(value["question_id"], str) or re.fullmatch(r"q[0-9]+-[a-f0-9]+", value["question_id"]) is None
            or value["node"] != "ConfirmClearHistory" or type(value["visit"]) is not int or value["visit"] < 1
            or value["response"] != response or response not in ("approve", "reject")
            or type(memory_enabled) is not bool or type(value["memory_enabled"]) is not bool
            or value["memory_enabled"] != memory_enabled):
        raise PayloadError("CLEAR_DECISION_SCOPE_MISMATCH: original state preserved")
    key = hashlib.sha256(json.dumps(["engine.clear.v1", program.as_posix(), session_id,
        value["trace_id"], value["question_id"], value["visit"]], ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    if key != value["decision_key"]:
        raise PayloadError("CLEAR_DECISION_INVALID: decision identity differs")
    return dict(value)


def _replay_clear_decision(audit, decision):
    matches = [row for row in audit if isinstance(row, dict) and row.get("event_type") == "confirm"
               and isinstance(row.get("clear_decision"), dict)
               and row["clear_decision"].get("decision_key") == decision["decision_key"]]
    if not matches:
        return None
    if len(matches) != 1 or _json_bytes(matches[0]["clear_decision"]) != _json_bytes(decision):
        raise PayloadError("CLEAR_DECISION_CONFLICT: this gate was consumed with different binding")
    result = matches[0].get("clear_result")
    fields = {"status", "tool", "clear_status", "scope", "confirmation_response", "records_deleted",
              "memory_modified", "audit_preserved", "idempotent_replay"}
    if (not isinstance(result, dict) or set(result) != fields or result.get("status") != "ok"
            or result.get("tool") != "save_record.py" or result.get("scope") != "history_and_enabled_memory"
            or result.get("confirmation_response") != decision["response"]
            or result.get("clear_status") != ("success" if decision["response"] == "approve" else "cancelled")
            or type(result.get("records_deleted")) is not int or result["records_deleted"] < 0
            or type(result.get("memory_modified")) is not bool
            or result["memory_modified"] != (decision["response"] == "approve" and decision["memory_enabled"])
            or result.get("audit_preserved") is not True or result.get("idempotent_replay") is not False):
        raise PayloadError("CLEAR_DECISION_INVALID: retained decision receipt is corrupt")
    replay = dict(result, clear_decision=decision, idempotent_replay=True)
    if HAS_RECEIPTS:
        replay["artifacts"] = []  # No business/audit file was written by this replay.
    return replay


def clear_history(program_dir: Path, *, session_id: str | None, confirmed: bool, now: datetime | None = None,
                  memory_enabled: bool = True, confirmation_response: str | None = None,
                  clear_decision: dict | None = None) -> dict:
    """Legacy trusted-caller clear; the program wrapper supplies single-use Engine decision metadata."""
    response = "approve" if confirmed else confirmation_response
    if response not in ("approve", "reject", "timeout") or (confirmed and confirmation_response not in (None, "approve")):
        raise PayloadError("CLEAR_CONFIRMATION_REQUIRED: use only after explicit user confirmation")
    program = program_dir.resolve(strict=True)
    decision = _clear_decision(program, clear_decision, session_id, memory_enabled, response)
    history = _safe_dir(program, HISTORY_DIR)
    with _package_lock(history):
        state = history / STATE_DIR
        if state.is_symlink() or not state.resolve().is_relative_to(program):
            raise PayloadError("writer state must not be a symbolic link")
        state.mkdir(exist_ok=True)
        receipts = state / "receipts"
        if receipts.is_symlink() or not receipts.resolve().is_relative_to(state.resolve()):
            raise PayloadError("receipt directory escapes the program directory")
        recovered = _recover_pending(program, state)
        audit_path = history / AUDIT_FILE
        audit = _audit_value(audit_path)
        if decision is not None:
            replay = _replay_clear_decision(audit, decision)
            if replay is not None:
                return replay
        elif isinstance(recovered, dict) and recovered.get("kind") == "clear" and recovered.get("phase") == "committed" \
                and recovered.get("clear_decision") is None and recovered.get("session_id") == session_id \
                and recovered.get("confirmation_response") == response and recovered.get("memory_enabled") == memory_enabled \
                and isinstance(recovered.get("result"), dict):
            return dict(recovered["result"], idempotent_replay=True)
        if response == "approve":
            for path in receipts.glob("*.json"):
                retained = _load_json(path, None)
                _validate_receipt(program, retained)
                if not retained["result"].get("payload_consumed"):
                    _publish_receipt(program, state, retained)
                    if not retained["result"].get("payload_consumed"):
                        raise RuntimeError("CLEAR_PAYLOAD_CLEANUP_PENDING: existing request input preserved; clear not performed")
        old_records = [path for path, _ in _load_records(history)] if response == "approve" else []
        now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        result = {"status": "ok", "tool": "save_record.py", "clear_status": "success" if response == "approve" else "cancelled",
                  "scope": "history_and_enabled_memory", "confirmation_response": response, "records_deleted": len(old_records),
                  "memory_modified": response == "approve" and memory_enabled, "audit_preserved": True, "idempotent_replay": False}
        confirmation = {"timestamp": now_utc.isoformat(), "event_type": "confirm", "user_response": response,
                        "prompt_text": "确定要清空所有占卜记录及已启用的情景记忆吗？此操作不可恢复。", "session_id": session_id}
        if decision is not None:
            confirmation.update(clear_decision=decision, clear_result=dict(result))
            result["clear_decision"] = decision
        audit.append(confirmation)
        if response == "approve":
            audit.append({"timestamp": now_utc.isoformat(), "event_type": "clear", "scope": "history", "confirmed": True,
                          "records_deleted": len(old_records), "session_id": session_id})
        new_audit = _json_bytes(audit)
        writes = {audit_path: new_audit}
        if response == "approve" and memory_enabled:
            memory_root = _safe_dir(program, MEMORY_DIR)
            writes[memory_root / TOPICS_FILE] = _json_bytes({"scope": "episodic", "recurring_topics": [], **AI_FLAGS})
            writes[memory_root / EPISODES_FILE] = _json_bytes([])
            memory_audit = _audit_value(memory_root / AUDIT_FILE)
            memory_audit.append({"timestamp": now_utc.isoformat(), "event_type": "clear", "scope": "episodic",
                                 "confirmed": True, "session_id": session_id})
            writes[memory_root / AUDIT_FILE] = _json_bytes(memory_audit)
        entries = [{"path": path.relative_to(program).as_posix(), "old": _pack(_read_optional(path)), "new": _pack(raw)}
                   for path, raw in writes.items()]
        entries += [{"path": path.relative_to(program).as_posix(), "old": _pack(_read_optional(path)), "new": None} for path in old_records]
        if HAS_RECEIPTS:
            result["artifacts"] = [dict(path=path.as_posix(), kind="file", operation="modified" if row["old"] is not None else "created",
                                        bytes=len(writes[path]), sha256=hashlib.sha256(writes[path]).hexdigest())
                                   for row in entries if row["new"] is not None for path in [program / row["path"]]]
        transaction = {"schema": "yijing.save.v1", "kind": "clear", "phase": "prepared", "entries": entries, "result": result,
                       "session_id": session_id, "confirmation_response": response, "memory_enabled": memory_enabled}
        if decision is not None:
            transaction["clear_decision"] = decision
        _validate_transaction(program, transaction)
        raw = _json_bytes(transaction)
        if len(raw) > MAX_STATE_BYTES:
            raise PayloadError("clear exceeds the bounded recovery journal size; existing records preserved")
        pending = state / "pending.json"
        _atomic_write(pending, raw)
        commit_marker_started = False
        try:
            for path, data in writes.items():
                _atomic_write(path, data)
            for path in old_records:
                path.unlink()
            transaction["phase"] = "committed"
            commit_marker_started = True
            _atomic_write(pending, _json_bytes(transaction))
        except BaseException:
            if not commit_marker_started:
                _restore_transaction(program, entries)
                pending.unlink()
            raise
        pending.unlink()
        return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Transactional Yijing history and episodic-memory writer")
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--read-snapshot", action="store_true", help="Read a locked committed snapshot; pending state requires recovery")
    inputs.add_argument("--recover-storage", action="store_true", help="Recover only an existing storage journal; no new save or confirmation")
    inputs.add_argument("--clear-history", action="store_true", help="Clear history through the same lock and recovery journal")
    parser.add_argument("--confirmed", action="store_true", help="The user explicitly confirmed clearing history")
    parser.add_argument("--confirmation-response", choices=("approve", "reject", "timeout"), default=None)
    inputs.add_argument("--payload-file", help="_tmp_*.json inside the program directory; consumed on success")
    parser.add_argument("--program-dir", default=str(Path(__file__).resolve().parent.parent), help="program directory (default: the tool's parent)")
    parser.add_argument("--session-id", default=None)
    parser.add_argument("--operation-id", default=None, help="Stable identifier for one logical save; retries replay its retained receipt")
    parser.add_argument("--memory-enabled", default=None, choices=("true", "false"))
    parser.add_argument("--now", default=None, help="ISO-8601 override of the write time (tests)")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else EXIT_USAGE
    try:
        if args.read_snapshot and (args.operation_id is not None or args.session_id is not None or args.confirmed
                                   or args.confirmation_response is not None or args.now is not None):
            raise PayloadError("save/clear execution options do not apply to --read-snapshot")
        if args.recover_storage and (args.operation_id is not None or args.session_id is not None or args.confirmed
                                     or args.confirmation_response is not None or args.now is not None or args.memory_enabled is not None):
            raise PayloadError("save/clear/read options do not apply to --recover-storage")
        if args.clear_history and args.operation_id is not None:
            raise PayloadError("--operation-id applies to save; clear requires its own current user confirmation")
        if not args.clear_history and (args.confirmed or args.confirmation_response is not None):
            raise PayloadError("confirmation options apply only to --clear-history")
        now = _parse_time(args.now) if args.now else None
        if args.now and now is None:
            raise PayloadError("--now must be ISO-8601 with a zone")
        if args.recover_storage:
            result = recover_storage(Path(args.program_dir))
        elif args.read_snapshot:
            result = read_snapshot(Path(args.program_dir), memory_enabled=args.memory_enabled != "false")
        elif args.clear_history:
            result = clear_history(Path(args.program_dir), session_id=args.session_id, confirmed=args.confirmed, now=now,
                                   memory_enabled=args.memory_enabled != "false", confirmation_response=args.confirmation_response)
        else:
            result = save(Path(args.program_dir), Path(args.payload_file), session_id=args.session_id,
                          memory_enabled=args.memory_enabled != "false", now=now, operation_id=args.operation_id)
    except (PayloadError, FileNotFoundError) as exc:
        return _diagnose(str(exc), EXIT_USAGE, exc)
    except Exception as exc:  # noqa: BLE001 - structured diagnostic, never a bare traceback on stdout
        return _diagnose(str(exc), EXIT_INTERNAL, exc)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return EXIT_OK if not (args.read_snapshot or args.recover_storage) or result["complete"] else EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())
