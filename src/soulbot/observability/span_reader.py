"""Bounded, privacy-safe readers for SoulBot JSONL span files."""

from __future__ import annotations

import json
import math
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class SpanReadResult:
    """Result of a bounded JSONL read."""

    spans: list[dict]
    truncated: bool = False
    skipped_lines: int = 0


_PUBLIC_SPAN_ATTRIBUTES = frozenset({
    "gen_ai.operation.name",
    "gen_ai.agent.name",
    "gen_ai.provider.name",
    "gen_ai.request.model",
    "gen_ai.conversation.id",
    "gen_ai.tool.name",
    "gen_ai.tool.call_id",
    "gen_ai.usage.input_tokens",
    "gen_ai.usage.output_tokens",
    "gen_ai.server.time_to_first_token",
    "acp.provider.name",
    "acp.session.id",
    "acp.session.rotated",
    "acp.session.restored_from_store",
    "acp.pool.hit",
    "acp.pool.queue_time_s",
    "acp.pool.attempt",
    "acp.prompt.length_chars",
    "acp.output.length_chars",
    "acp.auth.error_detected",
    "acp.error.code",
    "acp.rpc.code",
    "acp.rpc.method",
    "acp.rpc.elapsed_ms",
    "acp.rpc.stderr_line_count",
    "soulbot.node.name",
    "soulbot.aiap.name",
    "soulbot.turn.index",
    "soulbot.turn.id",
    "soulbot.streaming",
    "soulbot.tool.parallel_safe",
    "soulbot.tool.outcome",
    "soulbot.tool.outcome_unknown",
    "soulbot.tool.timeout_seconds",
    "soulbot.command.service",
    "soulbot.command.action",
    "soulbot.selection.winner",
    "soulbot.selection.strategy",
    "soulbot.selection.round_index",
})

_PUBLIC_EVENT_ATTRIBUTES = frozenset({
    "attempt",
    "code",
    "error.kind",
    "error.type",
    "kind",
    "method",
    "new_session_ref",
    "old_session_ref",
    "partial_output_chars",
    "request_may_have_started",
    "timeout_seconds",
    "soulbot.candidate.name",
    "soulbot.candidate.reason_chars",
    "soulbot.candidate.score",
    "soulbot.security.agent",
    "soulbot.security.matched_pattern_count",
    "soulbot.security.matched_patterns",
})

_MAX_PUBLIC_STRING_CHARS = 256
_MAX_PUBLIC_SEQUENCE_ITEMS = 20
_MAX_PUBLIC_INTEGER_ABS = (1 << 63) - 1
_OMIT = object()


def read_spans_jsonl(
    path: Path,
    *,
    max_bytes: int | None = None,
    max_spans: int | None = None,
) -> SpanReadResult:
    """Read JSONL spans, optionally limiting bytes and retained records.

    When ``max_bytes`` is set, only the newest complete lines in that byte
    window are considered.  ``max_spans`` keeps the newest parsed records.
    Malformed and non-object lines are skipped.
    """
    if (
        max_bytes is not None
        and (isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0)
    ):
        raise ValueError("max_bytes must be a positive integer")
    if (
        max_spans is not None
        and (isinstance(max_spans, bool) or not isinstance(max_spans, int) or max_spans <= 0)
    ):
        raise ValueError("max_spans must be a positive integer")

    file_size = path.stat().st_size
    offset = max(0, file_size - max_bytes) if max_bytes is not None else 0
    records: deque[dict] = deque(maxlen=max_spans)
    truncated = offset > 0
    skipped_lines = 0

    with path.open("rb") as handle:
        if offset:
            handle.seek(offset - 1)
            if handle.read(1) not in (b"\n", b"\r"):
                handle.readline(file_size - offset)

        while handle.tell() < file_size:
            raw = handle.readline(file_size - handle.tell())
            if not raw:
                break
            raw = raw.strip()
            if not raw:
                continue
            try:
                value = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError, RecursionError):
                skipped_lines += 1
                continue
            if not isinstance(value, dict):
                skipped_lines += 1
                continue
            if max_spans is not None and len(records) == max_spans:
                truncated = True
            records.append(value)

    return SpanReadResult(
        spans=list(records),
        truncated=truncated,
        skipped_lines=skipped_lines,
    )


def parse_spans_jsonl(path: Path) -> list[dict]:
    """Compatibility wrapper used by the offline pipeline viewer."""
    return read_spans_jsonl(path).spans


def _public_value(value: Any) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value if abs(value) <= _MAX_PUBLIC_INTEGER_ABS else _OMIT
    if isinstance(value, float):
        return value if math.isfinite(value) else _OMIT
    if isinstance(value, str):
        return value[:_MAX_PUBLIC_STRING_CHARS]
    if isinstance(value, (list, tuple)):
        result = []
        for item in value[:_MAX_PUBLIC_SEQUENCE_ITEMS]:
            public_item = _public_value(item)
            if public_item is not _OMIT and not isinstance(public_item, (dict, list)):
                result.append(public_item)
        return result
    return _OMIT


def _allowlisted_attributes(value: Any, allowed: frozenset[str]) -> dict:
    if not isinstance(value, dict):
        return {}
    result: dict[str, Any] = {}
    for key in allowed:
        if key not in value:
            continue
        public_value = _public_value(value[key])
        if public_value is not _OMIT:
            result[key] = public_value
    return result


def sanitize_span_for_api(span: dict) -> dict:
    """Return the operational span fields safe for the local Web API.

    Resource metadata, status descriptions, exception stack traces, content
    attributes, and unknown extension fields are intentionally excluded.  This
    also protects API reads of span files created by older SoulBot versions.
    """
    context = span.get("context") if isinstance(span.get("context"), dict) else {}
    public_context = {}
    for key in ("trace_id", "span_id"):
        value = _public_value(context.get(key))
        if isinstance(value, str):
            public_context[key] = value

    status = span.get("status") if isinstance(span.get("status"), dict) else {}
    status_code = _public_value(status.get("status_code", ""))

    public_events = []
    events = span.get("events")
    if isinstance(events, list):
        for event in events[:100]:
            if not isinstance(event, dict):
                continue
            event_name = event.get("name")
            public_event = {
                "name": (
                    event_name[:_MAX_PUBLIC_STRING_CHARS]
                    if isinstance(event_name, str)
                    else ""
                ),
                "attributes": _allowlisted_attributes(
                    event.get("attributes"),
                    _PUBLIC_EVENT_ATTRIBUTES,
                ),
            }
            timestamp = _public_value(event.get("timestamp"))
            if timestamp is not _OMIT and timestamp is not None:
                public_event["timestamp"] = timestamp
            public_events.append(public_event)

    parent_id = _public_value(span.get("parent_id"))
    start_time = _public_value(span.get("start_time"))
    end_time = _public_value(span.get("end_time"))
    span_name = span.get("name")

    return {
        "name": (
            span_name[:_MAX_PUBLIC_STRING_CHARS]
            if isinstance(span_name, str)
            else ""
        ),
        "context": public_context,
        "parent_id": None if parent_id is _OMIT else parent_id,
        "start_time": None if start_time is _OMIT else start_time,
        "end_time": None if end_time is _OMIT else end_time,
        "status": {
            "status_code": status_code if isinstance(status_code, str) else "",
            "description": "",
        },
        "attributes": _allowlisted_attributes(
            span.get("attributes"),
            _PUBLIC_SPAN_ATTRIBUTES,
        ),
        "events": public_events,
    }


__all__ = [
    "SpanReadResult",
    "parse_spans_jsonl",
    "read_spans_jsonl",
    "sanitize_span_for_api",
]
