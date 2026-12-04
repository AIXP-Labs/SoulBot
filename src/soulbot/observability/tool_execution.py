"""Privacy-safe OpenTelemetry observation for local tool execution."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator

from ..privacy import opaque_runtime_ref
from . import semconv as sc

try:
    from opentelemetry import trace
    from opentelemetry.trace import Status, StatusCode

    _OTEL_AVAILABLE = True
    _tracer = trace.get_tracer("soulbot.tools")
except ImportError:  # pragma: no cover - exercised in minimal installations
    _OTEL_AVAILABLE = False
    _tracer = None
    Status = StatusCode = None  # type: ignore[assignment,misc]


_MAX_NAME_CHARS = 128


@dataclass(slots=True)
class ToolExecutionObservation:
    """Mutable handle for setting one terminal tool outcome."""

    _span: Any = None
    _finished: bool = False

    def finish(
        self,
        outcome: str,
        *,
        error_type: str | None = None,
        outcome_unknown: bool = False,
    ) -> None:
        if self._finished:
            return
        self._finished = True
        if self._span is None:
            return

        self._span.set_attribute(sc.SOULBOT_TOOL_OUTCOME, outcome[:64])
        if outcome_unknown:
            self._span.set_attribute(sc.SOULBOT_TOOL_OUTCOME_UNKNOWN, True)
        if error_type:
            self._span.add_event(
                "tool.error",
                attributes={"error.type": error_type[:_MAX_NAME_CHARS]},
            )
        if outcome == "success" or outcome == "short_circuited":
            self._span.set_status(Status(StatusCode.OK))
        elif outcome != "cancelled":
            # Never attach an exception message or status description.
            self._span.set_status(Status(StatusCode.ERROR))


@contextmanager
def observe_tool_execution(
    *,
    tool_name: str,
    agent_name: str,
    call_id: str,
    parallel_safe: bool,
    timeout: float | None,
) -> Iterator[ToolExecutionObservation]:
    """Create an ``execute_tool`` span without arguments, output, or PII."""
    if not _OTEL_AVAILABLE or _tracer is None:
        observation = ToolExecutionObservation()
        try:
            yield observation
        except asyncio.CancelledError:
            observation.finish("cancelled", error_type="CancelledError")
            raise
        except BaseException as exc:
            observation.finish("error", error_type=type(exc).__name__)
            raise
        else:
            if not observation._finished:
                observation.finish("success")
        return

    attributes: dict[str, Any] = {
        sc.GEN_AI_OPERATION_NAME: "execute_tool",
        sc.GEN_AI_AGENT_NAME: agent_name[:_MAX_NAME_CHARS],
        sc.GEN_AI_TOOL_NAME: tool_name[:_MAX_NAME_CHARS],
        sc.GEN_AI_TOOL_CALL_ID: opaque_runtime_ref(call_id),
        sc.SOULBOT_TOOL_PARALLEL_SAFE: parallel_safe,
    }
    if timeout is not None:
        attributes[sc.SOULBOT_TOOL_TIMEOUT_SECONDS] = timeout

    with _tracer.start_as_current_span(
        "execute_tool",
        attributes=attributes,
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        observation = ToolExecutionObservation(span)
        try:
            yield observation
        except asyncio.CancelledError:
            observation.finish("cancelled", error_type="CancelledError")
            raise
        except BaseException as exc:
            observation.finish("error", error_type=type(exc).__name__)
            raise
        else:
            if not observation._finished:
                observation.finish("success")


__all__ = ["ToolExecutionObservation", "observe_tool_execution"]
