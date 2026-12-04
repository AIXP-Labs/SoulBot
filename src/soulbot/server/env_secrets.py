"""Privacy-safe helpers for editing agent ``.env`` files."""

from __future__ import annotations

import hmac
import os
import re
import secrets
import tempfile
from dataclasses import dataclass
from io import StringIO
from pathlib import Path

from dotenv.parser import parse_stream

REDACTED_VALUE = "__SOULBOT_REDACTED_SECRET__"
MAX_ENV_FILE_BYTES = 10_000
# A one-character local record plus a newline can become a marker of at most
# 61 bytes. The persisted file keeps its original bound after marker expansion.
MAX_ENV_PROJECTION_BYTES = MAX_ENV_FILE_BYTES * 32
_LOCAL_RECORD_PREFIX = "# __SOULBOT_LOCAL_RECORD__:"
_LOCAL_RECORD_KEY = secrets.token_bytes(32)

_PUBLIC_BOOLEAN_KEYS = frozenset({
    "SHOW_THOUGHTS", "TELEGRAM_ALLOW_ALL_USERS", "SOULBOT_TELEGRAM_SHARED_USER",
    "CLAUDE_CLI", "CODEX_CLI", "OPENCODE_CLI", "GEMINI_CLI",
    "ACP_ENABLE_FALLBACK", "ACP_AUTO_APPROVE", "SOULBOT_RESUME_INTERRUPTED_RUNS",
    "OPENCODE_USE_ACP", "SOULBOT_OTEL_RETENTION_ENABLED", "CODEX_NETWORK_ACCESS",
})
_PUBLIC_NUMBER_KEYS = frozenset({
    "SOULBOT_TELEGRAM_MAX_TRACKED_USERS", "TELEGRAM_CONNECT_TIMEOUT_SECONDS",
    "TELEGRAM_READ_TIMEOUT_SECONDS", "SOULBOT_RUN_RETENTION_DAYS",
    "SOULBOT_OTEL_COMPRESS_AFTER_DAYS", "SOULBOT_OTEL_RETENTION_DAYS",
    "SOULBOT_OTEL_RETENTION_MAX_BYTES",
})
_PUBLIC_MODEL_PREFIXES = {
    "CLAUDE_MODEL": "claude-acp/",
    "CODEX_MODEL": "codex-acp/",
    "GEMINI_MODEL": "gemini-acp/",
    "OPENCODE_MODEL": "opencode-acp/",
}
_PUBLIC_OPTION_VALUES = {
    "CLAUDE_CODE_EFFORT_LEVEL": frozenset({"auto", "low", "medium", "high", "max"}),
    "CODEX_REASONING_EFFORT": frozenset({"minimal", "low", "medium", "high", "xhigh"}),
    "CODEX_SANDBOX_MODE": frozenset({"danger-full-access", "read-only", "workspace-write"}),
    "CODEX_APPROVAL_POLICY": frozenset({"never", "on-request", "on-failure", "untrusted"}),
}

_ASSIGNMENT_RE = re.compile(
    r"^(?P<prefix>\s*(?:export[^\S\r\n]+)?"
    r"(?:'(?P<quoted>[^']+)'|(?P<bare>[^=#\s]+))[^\S\r\n]*=[^\S\r\n]*)"
)


@dataclass(frozen=True)
class _Assignment:
    prefix: str
    key: str
    value: str
    raw_rhs: str
    first_ending: str


def _literal_rhs(record: _Assignment) -> bool:
    raw, _ = _split_line_ending(record.raw_rhs)
    value = record.value
    return raw.strip() in (value, f"'{value}'", f'"{value}"')


def _public_assignment(record: _Assignment) -> bool:
    """Only expose simple literal values for known public template settings."""
    value = record.value
    # Reject comments, escaped syntax and multiline values.
    if not _literal_rhs(record) or "\r" in value or "\n" in value:
        return False
    if not value:
        return True
    if record.key in _PUBLIC_BOOLEAN_KEYS:
        return value.lower() in {"true", "false", "1", "0", "yes", "no", "on", "off"}
    if record.key in _PUBLIC_NUMBER_KEYS:
        return re.fullmatch(r"[0-9]{1,12}", value) is not None
    if prefix := _PUBLIC_MODEL_PREFIXES.get(record.key):
        return value.startswith(prefix) and re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}", value[len(prefix):]
        ) is not None and "://" not in value
    return value in _PUBLIC_OPTION_VALUES.get(record.key, ())


def _opaque_record(record: str | _Assignment) -> str | None:
    if isinstance(record, _Assignment):
        # Keep a possible trailing comment attached to its original assignment.
        # It must survive an unrelated edit, even if it contains private text.
        possible_comment = "#" in record.raw_rhs and not _literal_rhs(record)
        if possible_comment or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", record.key) is None:
            return record.prefix + record.raw_rhs
        return None
    return record if record.strip() else None


def _local_record_marker(document_key: bytes, index: int) -> str:
    tag = hmac.digest(document_key, str(index).encode("ascii"), "sha256").hex()[:32]
    return _LOCAL_RECORD_PREFIX + tag


def _split_line_ending(line: str) -> tuple[str, str]:
    if line.endswith("\r\n"):
        return line[:-2], "\r\n"
    if line.endswith("\n") or line.endswith("\r"):
        return line[:-1], line[-1]
    return line, ""


def _parse_records(content: str) -> list[str | _Assignment]:
    """Use dotenv's own bindings while retaining every original assignment byte.

    The small prefix matcher only locates the RHS. Its key must agree with the
    authoritative binding; unsupported/invalid syntax is rejected without echo.
    """
    records: list[str | _Assignment] = []
    for binding in parse_stream(StringIO(content)):
        original = binding.original.string
        if binding.error:
            raise ValueError("Invalid .env assignment syntax")
        if binding.key is None or binding.value is None:
            records.append(original)
            continue
        match = _ASSIGNMENT_RE.match(original)
        if match is None or (match.group("quoted") or match.group("bare")) != binding.key:
            raise ValueError("Unsupported .env assignment syntax")
        rhs = original[match.end():]
        _, ending = _split_line_ending(rhs.splitlines(keepends=True)[0] if rhs else "")
        records.append(
            _Assignment(
                prefix=match.group("prefix"),
                key=binding.key,
                value=binding.value,
                raw_rhs=rhs,
                first_ending=ending,
            )
        )
    return records


def mask_env_content(content: str) -> tuple[str, list[str]]:
    """Project public configuration and preserve private records as placeholders."""
    masked: list[str] = []
    redacted_keys: set[str] = set()
    document_key = hmac.digest(_LOCAL_RECORD_KEY, content.encode("utf-8"), "sha256")
    for index, record in enumerate(_parse_records(content)):
        if (original := _opaque_record(record)) is not None:
            _, ending = _split_line_ending(original)
            masked.append(_local_record_marker(document_key, index) + ending)
            continue
        if isinstance(record, _Assignment):
            if _public_assignment(record):
                masked.append(record.prefix + record.raw_rhs)
            else:
                redacted_keys.add(record.key)
                masked.append(f"{record.prefix}{REDACTED_VALUE}{record.first_ending}")
        else:
            masked.append(record)
    return "".join(masked), sorted(redacted_keys)


def merge_redacted_env(incoming: str, current: str) -> str:
    """Restore unchanged placeholders from the current on-disk content.

    A redacted value must match a private assignment of the same key and
    occurrence. Local record markers must match the current file in order.
    """
    current_values: dict[str, list[_Assignment]] = {}
    local_records: dict[str, str] = {}
    document_key = hmac.digest(_LOCAL_RECORD_KEY, current.encode("utf-8"), "sha256")
    for index, record in enumerate(_parse_records(current)):
        if (original := _opaque_record(record)) is not None:
            local_records[_local_record_marker(document_key, index)] = original
        if isinstance(record, _Assignment) and original is None:
            current_values.setdefault(record.key, []).append(record)

    incoming_records = _parse_records(incoming)
    incoming_counts: dict[str, int] = {}
    for record in incoming_records:
        if isinstance(record, _Assignment):
            incoming_counts[record.key] = incoming_counts.get(record.key, 0) + 1

    merged: list[str] = []
    restored_records: list[str] = []
    incoming_positions: dict[str, int] = {}
    for record in incoming_records:
        if isinstance(record, str) and record.strip().startswith(_LOCAL_RECORD_PREFIX):
            marker = record.strip()
            if marker not in local_records:
                raise ValueError("Local .env record changed; reload settings before saving")
            restored_records.append(marker)
            merged.append(local_records[marker])
            continue
        position = 0
        if isinstance(record, _Assignment):
            position = incoming_positions.get(record.key, 0)
            incoming_positions[record.key] = position + 1
        if (
            isinstance(record, _Assignment)
            and record.value == REDACTED_VALUE
        ):
            values = current_values.get(record.key, [])
            count = incoming_counts[record.key]
            if count != len(values) and max(count, len(values)) > 1:
                # Identical sentinels cannot identify which duplicate the user
                # kept. Keep ordinal restoration only for an unchanged shape.
                raise ValueError(
                    "Redacted secret placeholder has no stored value at an "
                    "unambiguous duplicate position; duplicate assignment count changed"
                )
            if position >= len(values) or _public_assignment(values[position]):
                raise ValueError("Redacted secret placeholder has no stored value")
            merged.append(record.prefix + values[position].raw_rhs)
            continue
        if isinstance(record, _Assignment):
            merged.append(record.prefix + record.raw_rhs)
        else:
            merged.append(record)
    if restored_records != list(local_records):
        raise ValueError("Keep the local .env placeholders unmodified and in order")
    return "".join(merged)


def atomic_write_text(path: Path, content: str) -> None:
    """Atomically replace a small UTF-8 text file without a shared temp filename."""
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise
