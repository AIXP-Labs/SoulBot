"""JSON-safe, bounded tool-result normalization."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from pydantic_core import to_jsonable_python


@dataclass(frozen=True, slots=True)
class NormalizedToolResult:
    """A transport-safe tool result plus non-content diagnostics."""

    response: dict[str, Any]
    original_chars: int
    serialized_chars: int
    truncated: bool = False
    serialization_error: bool = False


def _unknown_value(value: Any) -> str:
    """Represent an unsupported value without executing its arbitrary repr."""
    value_type = type(value)
    return f"<{value_type.__module__}.{value_type.__qualname__}>"


def _serialize(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _preview(text: str, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text

    omitted_chars = len(text)
    while True:
        marker = f"\n... [{omitted_chars} characters omitted] ...\n"
        content_budget = max(0, max_chars - len(marker))
        updated_omitted_chars = len(text) - content_budget
        if updated_omitted_chars == omitted_chars:
            break
        omitted_chars = updated_omitted_chars

    if len(marker) >= max_chars:
        return marker[:max_chars]
    head_chars = int(content_budget * 0.2)
    tail_chars = content_budget - head_chars
    head = text[:head_chars]
    tail = text[-tail_chars:] if tail_chars else ""
    return f"{head}{marker}{tail}"


def normalize_tool_result(
    value: Any,
    *,
    max_chars: int | None,
) -> NormalizedToolResult:
    """Convert a result to a JSON-safe dict and enforce a serialized limit.

    ``max_chars`` is measured after compact JSON serialization. ``None`` or
    ``0`` disables truncation but still enforces JSON transport safety.
    """
    try:
        jsonable = to_jsonable_python(
            value,
            inf_nan_mode="null",
            fallback=_unknown_value,
        )
        response = jsonable if isinstance(jsonable, dict) else {"result": jsonable}
        serialized = _serialize(response)
    except (RecursionError, TypeError, ValueError):
        response = {
            "error": "Tool returned a result that could not be serialized",
            "error_code": "INVALID_TOOL_RESULT",
            "result_type": type(value).__name__,
        }
        serialized = _serialize(response)
        return NormalizedToolResult(
            response=response,
            original_chars=len(serialized),
            serialized_chars=len(serialized),
            serialization_error=True,
        )

    original_chars = len(serialized)
    if not max_chars or original_chars <= max_chars:
        return NormalizedToolResult(
            response=response,
            original_chars=original_chars,
            serialized_chars=original_chars,
        )

    # The preview itself is JSON-escaped when placed in the envelope. Reduce
    # its budget until the final compact payload is within the configured cap.
    preview_budget = max(0, max_chars - 160)
    while True:
        truncated_response = {
            "result_preview": _preview(serialized, preview_budget),
            "soulbot_result": {
                "original_chars": original_chars,
                "truncated": True,
            },
        }
        truncated_serialized = _serialize(truncated_response)
        if len(truncated_serialized) <= max_chars or preview_budget == 0:
            break
        overflow = len(truncated_serialized) - max_chars
        preview_budget = max(0, preview_budget - overflow - 8)

    return NormalizedToolResult(
        response=truncated_response,
        original_chars=original_chars,
        serialized_chars=len(truncated_serialized),
        truncated=True,
    )


__all__ = ["NormalizedToolResult", "normalize_tool_result"]
