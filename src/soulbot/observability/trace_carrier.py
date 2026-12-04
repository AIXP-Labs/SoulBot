"""Bounded persistence helpers for deferred OpenTelemetry context."""

from __future__ import annotations

import json
from typing import Mapping

from .._json import loads_strict

MAX_TRACE_CARRIER_BYTES = 8 * 1024
_ALLOWED_TRACE_HEADERS = frozenset({"traceparent", "tracestate", "baggage"})


def normalize_trace_carrier(carrier: object) -> dict[str, str]:
    """Return a bounded W3C carrier containing only supported text headers."""
    if carrier is None:
        return {}
    if not isinstance(carrier, Mapping):
        raise ValueError("trace carrier must be an object")

    normalized: dict[str, str] = {}
    for raw_key, raw_value in carrier.items():
        if not isinstance(raw_key, str) or not isinstance(raw_value, str):
            raise ValueError("trace carrier keys and values must be strings")
        key = raw_key.casefold()
        if key not in _ALLOWED_TRACE_HEADERS:
            continue
        if "\r" in raw_value or "\n" in raw_value:
            raise ValueError("trace carrier values cannot contain line breaks")
        if not raw_value.isascii():
            raise ValueError("trace carrier values must be ASCII")
        normalized[key] = raw_value

    encoded = json.dumps(
        normalized,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(encoded) > MAX_TRACE_CARRIER_BYTES:
        raise ValueError(
            f"trace carrier exceeds the {MAX_TRACE_CARRIER_BYTES}-byte limit"
        )
    return normalized


def encode_trace_carrier(carrier: object) -> str:
    """Serialize a validated carrier for durable storage."""
    return json.dumps(
        normalize_trace_carrier(carrier),
        ensure_ascii=False,
        separators=(",", ":"),
    )


def decode_trace_carrier(payload: object) -> dict[str, str]:
    """Decode optional durable context, degrading corrupt metadata to empty."""
    if not isinstance(payload, str) or not payload:
        return {}
    try:
        decoded = loads_strict(payload)
        return normalize_trace_carrier(decoded)
    except (RecursionError, ValueError):
        return {}


def attach_trace_carrier(carrier: object) -> object | None:
    """Attach a carrier to the current context when OTel is installed."""
    try:
        normalized = normalize_trace_carrier(carrier)
    except ValueError:
        return None
    if not normalized:
        return None
    try:
        from opentelemetry import context as otel_context

        from .trace_context import extract_to_context

        return otel_context.attach(extract_to_context(normalized))
    except Exception:
        # Trace propagation is optional infrastructure and must not prevent
        # the deferred workload from running if an installed provider fails.
        return None


def detach_trace_carrier(token: object | None) -> None:
    """Detach a token returned by :func:`attach_trace_carrier`."""
    if token is None:
        return
    try:
        from opentelemetry import context as otel_context

        otel_context.detach(token)
    except Exception:
        return


__all__ = [
    "MAX_TRACE_CARRIER_BYTES",
    "attach_trace_carrier",
    "decode_trace_carrier",
    "detach_trace_carrier",
    "encode_trace_carrier",
    "normalize_trace_carrier",
]
