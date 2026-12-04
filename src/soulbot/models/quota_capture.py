"""One-shot diagnostic capture for unclassified ACP prompt failures.

Provider error text is privacy-redacted everywhere by default, which also
blinds us to *why* a prompt was rejected (quota exhaustion being the open
case). This module is the controlled alternative to a global sensitive-log
switch: an operator arms it by pointing ``SOULBOT_QUOTA_CAPTURE_FILE`` at a
local file; the **first** matching ``session/prompt`` RPC error is scrubbed
and written there, and the capture disarms itself.

Containment properties:

- Disarmed unless the environment variable names a path.
- The file is created with ``O_CREAT | O_EXCL`` and mode ``0600`` where the
  operating system honors POSIX modes (Windows still relies on directory
  ACLs): at most one capture ever lands, including across restarts — an
  existing file *is* the disarmed state.
- Known-classified errors (context overflow) are not captured; they would
  waste the single shot on an already-understood case.
- Session ids are dropped; free text, object keys, provider/model labels, and
  exception types are scrubbed of filesystem paths, credential-shaped tokens,
  e-mail addresses, and long opaque strings before anything touches disk.
  stderr is recorded as a line count only.
- Traversal has a global node budget and the final UTF-8 record is capped at
  64 KiB. Oversized scrubbed data is replaced by an explicit omission marker.
- Capture failures are swallowed: diagnostics must never break the request
  path.
- In-process attempts are serialized across runtime threads so a failed writer
  cannot race a second caller into a false process-level disarmed state.

The mechanism is provider-agnostic: it matches the shared ACP JSON-RPC error
shape every bridge raises, and records which provider/model produced the
failure so multi-provider deployments can tell whose quota tripped.

Operator procedure: arm with a bare file name (portable — it lands in the
SoulBot ``data/`` runtime directory next to the databases, or ``./data`` for
an ad-hoc embedding without a configured agents directory; an absolute path
is honoured for operators who want a different location), restart the
backend, wait for the next failure, copy the *structure* (not raw values)
into the investigation notes, then delete the file. Deleting re-arms nothing
by itself — unset the variable once evidence is in hand.
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CAPTURE_FILE_ENV = "SOULBOT_QUOTA_CAPTURE_FILE"
_AGENTS_DIR_ENV = "SOULBOT_AGENTS_DIR"

_MAX_TEXT_CHARS = 2000
_MAX_DATA_DEPTH = 4
_MAX_DATA_ITEMS = 30
_MAX_DATA_NODES = 256
_MAX_DATA_KEY_CHARS = 256
_MAX_LABEL_CHARS = 256
_MAX_SAFE_INTEGER_ABS = (1 << 63) - 1
MAX_CAPTURE_BYTES = 64 * 1024

_captured_this_process = False
_capture_lock = threading.Lock()

_SCRUBBERS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"Bearer\s+\S+"), "Bearer <token>"),
    (re.compile(r"\b(?:sk|pk|rk|xoxb|ghp)-[A-Za-z0-9_\-]{6,}"), "<token>"),
    (re.compile(r"[A-Za-z]:[\\/][^\s\"']+"), "<path>"),
    (re.compile(r"(?<![\w.])/(?:home|Users|tmp|var|etc|root)/[^\s\"']+"), "<path>"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "<email>"),
    # Long opaque identifiers (api keys, session tokens, hashes) — anything a
    # human sentence would not contain.
    (re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9_\-]{24,}(?![A-Za-z0-9])"), "<opaque>"),
)

_SECRETISH_KEY = re.compile(
    r"(?:^|[_\-])(?:key|token|secret|password|credential|authorization|cookie)"
    r"(?:$|[_\-])|apikey|sessionid|session_id",
    re.IGNORECASE,
)


def scrub_text(value: str) -> str:
    """Remove path/credential/identity-shaped substrings from free text."""
    text = value[:_MAX_TEXT_CHARS]
    for pattern, replacement in _SCRUBBERS:
        text = pattern.sub(replacement, text)
    return text


@dataclass
class _ScrubBudget:
    remaining: int = _MAX_DATA_NODES
    truncated: bool = False

    def claim(self) -> bool:
        if self.remaining <= 0:
            self.truncated = True
            return False
        self.remaining -= 1
        return True


def _safe_number(value: object) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, int):
        return value if abs(value) <= _MAX_SAFE_INTEGER_ABS else None
    return value if math.isfinite(value) else None


def _scrub_label(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return scrub_text(value)[:_MAX_LABEL_CHARS]


def _type_marker(value: object) -> str:
    label = _scrub_label(type(value).__name__) or "object"
    return f"<{label}>"


def _scrub_value(
    value: Any,
    depth: int = 0,
    *,
    budget: _ScrubBudget | None = None,
) -> Any:
    if budget is None:
        budget = _ScrubBudget()
    if not budget.claim():
        return "<truncated>"
    if depth >= _MAX_DATA_DEPTH:
        budget.truncated = True
        return _type_marker(value)
    if isinstance(value, str):
        return scrub_text(value)
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value if abs(value) <= _MAX_SAFE_INTEGER_ABS else "<out-of-range>"
    if isinstance(value, float):
        return value if math.isfinite(value) else "<non-finite>"
    if isinstance(value, dict):
        scrubbed: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= _MAX_DATA_ITEMS:
                scrubbed["..."] = f"{len(value) - index} more"
                budget.truncated = True
                break
            if budget.remaining <= 0:
                scrubbed["..."] = "<truncated>"
                budget.truncated = True
                break
            try:
                raw_key_text = str(key)
            except Exception:
                raw_key_text = _type_marker(key)
            key_is_secret = (
                len(raw_key_text) > _MAX_DATA_KEY_CHARS
                or _SECRETISH_KEY.search(raw_key_text) is not None
            )
            key_text = scrub_text(raw_key_text)[:_MAX_DATA_KEY_CHARS]
            if not key_text:
                key_text = "<empty>"
            if key_is_secret or _SECRETISH_KEY.search(key_text):
                scrubbed[key_text] = "<redacted>"
            else:
                scrubbed[key_text] = _scrub_value(
                    item,
                    depth + 1,
                    budget=budget,
                )
        return scrubbed
    if isinstance(value, (list, tuple)):
        items = []
        for item in value[:_MAX_DATA_ITEMS]:
            if budget.remaining <= 0:
                budget.truncated = True
                break
            items.append(_scrub_value(item, depth + 1, budget=budget))
        if len(value) > len(items):
            budget.truncated = True
            items.append(f"<{len(value) - len(items)} more>")
        return items
    return _type_marker(value)


def _resolve_target(raw: str) -> Path:
    """Anchor relative paths at the deployment's ``data/`` runtime directory.

    Standard CLI entrypoints export the resolved agents directory before
    optional services start, so a bare file name lands beside the session
    databases regardless of the process CWD. That keeps the one-shot
    ``O_EXCL`` disarm check pointing at one stable file across restarts.
    Absolute paths are used as given. Without the exported anchor (for example
    in an ad-hoc embedding), a relative path lands in ``./data`` rather than
    the repository root, where runtime diagnostics are easier to commit by
    accident.
    """
    candidate = Path(raw)
    if candidate.is_absolute():
        return candidate
    agents_dir = os.environ.get(_AGENTS_DIR_ENV, "").strip()
    data_dir = Path(agents_dir) / "data" if agents_dir else Path.cwd() / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / candidate


def _is_capture_target(exc: BaseException) -> bool:
    """First unclassified prompt-level RPC failure only."""
    if getattr(exc, "method", None) != "session/prompt":
        return False
    code = getattr(exc, "code", None)
    if isinstance(code, bool) or not isinstance(code, int):
        return False
    try:
        from soulacp import is_context_overflow

        if is_context_overflow(exc):
            return False
    except Exception:
        pass
    return True


def _build_record(
    exc: BaseException,
    *,
    provider: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    stderr_tail = getattr(exc, "stderr_tail", None) or []
    try:
        stderr_line_count = min(len(stderr_tail), _MAX_SAFE_INTEGER_ABS)
    except (OverflowError, TypeError, ValueError):
        stderr_line_count = 0
    budget = _ScrubBudget()
    data_scrubbed = _scrub_value(
        getattr(exc, "data", None),
        budget=budget,
    )
    return {
        "captured_at_unix": int(time.time()),
        "provider": _scrub_label(provider),
        "model": _scrub_label(model),
        "exception_type": _scrub_label(type(exc).__name__) or "Exception",
        "code": _safe_number(getattr(exc, "code", None)),
        "method": _scrub_label(getattr(exc, "method", None)),
        "elapsed_ms": _safe_number(getattr(exc, "elapsed_ms", None)),
        "message_scrubbed": scrub_text(str(getattr(exc, "message", ""))),
        "data_scrubbed": data_scrubbed,
        "data_truncated": budget.truncated,
        "stderr_line_count": stderr_line_count,
        "note": (
            "Single-shot scrubbed diagnostic capture. Copy the shape into the "
            "investigation record, then delete this file and unset "
            f"{CAPTURE_FILE_ENV}."
        ),
    }


def _encode_record(record: dict[str, Any]) -> bytes:
    def encode(value: dict[str, Any]) -> bytes:
        return json.dumps(
            value,
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        ).encode("utf-8")

    payload = encode(record)
    if len(payload) <= MAX_CAPTURE_BYTES:
        return payload

    bounded = dict(record)
    bounded["data_scrubbed"] = "<omitted: scrubbed data exceeded capture limit>"
    bounded["data_truncated"] = True
    payload = encode(bounded)
    if len(payload) > MAX_CAPTURE_BYTES:
        raise ValueError("Scrubbed diagnostic capture exceeded size limit")
    return payload


def _write_all(descriptor: int, payload: bytes) -> None:
    remaining = memoryview(payload)
    while remaining:
        written = os.write(descriptor, remaining)
        if (
            not isinstance(written, int)
            or written <= 0
            or written > len(remaining)
        ):
            raise OSError("Diagnostic capture write made no progress")
        remaining = remaining[written:]


def maybe_capture_acp_payload(
    exc: BaseException,
    *,
    provider: str | None = None,
    model: str | None = None,
) -> bool:
    """Capture the first matching error to the armed file; never raise.

    Returns True only when this call performed the capture. ``provider`` and
    ``model`` are expected to be low-cardinality configuration names, but are
    still scrubbed and bounded before persistence.
    """
    with _capture_lock:
        return _maybe_capture_acp_payload_locked(
            exc,
            provider=provider,
            model=model,
        )


def _maybe_capture_acp_payload_locked(
    exc: BaseException,
    *,
    provider: str | None = None,
    model: str | None = None,
) -> bool:
    global _captured_this_process
    try:
        raw_target = os.environ.get(CAPTURE_FILE_ENV, "").strip()
        if not raw_target or _captured_this_process:
            return False
        if not _is_capture_target(exc):
            return False
        target_path = _resolve_target(raw_target)

        payload = _encode_record(
            _build_record(exc, provider=provider, model=model),
        )
        # O_EXCL makes "already captured" atomic across processes and restarts;
        # 0o600 keeps the record owner-only where the OS honours modes.
        fd = os.open(
            target_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
        try:
            _write_all(fd, payload)
            os.fsync(fd)
        except BaseException:
            os.close(fd)
            fd = -1
            try:
                target_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        finally:
            if fd >= 0:
                os.close(fd)
        _captured_this_process = True
        print(
            "quota-capture: wrote one scrubbed ACP failure record and disarmed",
            file=sys.stderr,
        )
        return True
    except FileExistsError:
        _captured_this_process = True
        return False
    except Exception:
        return False
