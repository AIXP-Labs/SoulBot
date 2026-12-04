"""Low-cardinality metrics for delegated AgentTool audit buffering."""

from __future__ import annotations

from functools import lru_cache
from typing import Any, NamedTuple

from . import semconv as sc

try:
    from opentelemetry import metrics
except ImportError:  # pragma: no cover - minimal installation
    metrics = None  # type: ignore[assignment]


class AgentToolMetrics(NamedTuple):
    """Instruments recording buffered internal events per delegated call."""

    event_count: Any
    event_bytes: Any
    limit_exceeded: Any


@lru_cache(maxsize=1)
def get_agent_tool_metrics() -> AgentToolMetrics | None:
    """Return lazily-created instruments, or ``None`` without OTel API."""
    if metrics is None:
        return None
    meter = metrics.get_meter("soulbot.agent_tool")
    return AgentToolMetrics(
        event_count=meter.create_histogram(
            name=sc.METRIC_AGENT_TOOL_INTERNAL_EVENT_COUNT,
            unit="{event}",
            description="Internal audit events buffered by one delegated tool call.",
        ),
        event_bytes=meter.create_histogram(
            name=sc.METRIC_AGENT_TOOL_INTERNAL_EVENT_BYTES,
            unit="By",
            description="Serialized internal audit bytes buffered by one delegated call.",
        ),
        limit_exceeded=meter.create_counter(
            name=sc.METRIC_AGENT_TOOL_INTERNAL_EVENT_LIMIT_EXCEEDED,
            unit="{call}",
            description="Delegated calls rejected by an internal-event budget.",
        ),
    )


def record_agent_tool_internal_events(
    event_count: int,
    event_bytes: int,
    *,
    limit_exceeded: bool,
) -> None:
    """Record aggregate sizes without agent names, content, or identifiers."""
    if event_count == 0 and not limit_exceeded:
        return
    instruments = get_agent_tool_metrics()
    if instruments is None:
        return
    attributes = {
        sc.SOULBOT_AGENT_TOOL_INTERNAL_EVENT_LIMIT_EXCEEDED: limit_exceeded,
    }
    try:
        instruments.event_count.record(event_count, attributes=attributes)
        instruments.event_bytes.record(event_bytes, attributes=attributes)
        if limit_exceeded:
            instruments.limit_exceeded.add(1)
    except Exception:
        # Telemetry is diagnostic and must never change tool execution.
        return


__all__ = [
    "AgentToolMetrics",
    "get_agent_tool_metrics",
    "record_agent_tool_internal_events",
]
