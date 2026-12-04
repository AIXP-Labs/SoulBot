"""Deferred Schedule/Message execution preserves bounded W3C context."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from opentelemetry import trace

from soulbot.events import Content, Event, Part
from soulbot.messaging.message_entry import AgentMessageEntry, STATUS_DELIVERED
from soulbot.messaging.message_service import AgentMessageService
from soulbot.observability.trace_carrier import (
    MAX_TRACE_CARRIER_BYTES,
    decode_trace_carrier,
    normalize_trace_carrier,
)
from soulbot.observability.trace_context import inject_current
from soulbot.scheduler.schedule_service import ScheduleService


def _carrier_from_current_span() -> dict[str, str]:
    carrier: dict[str, str] = {}
    inject_current(carrier)
    return carrier


def test_trace_carrier_is_bounded_and_header_safe():
    normalized = normalize_trace_carrier({
        "TraceParent": "00-11111111111111111111111111111111-2222222222222222-01",
        "authorization": "must-not-persist",
    })

    assert set(normalized) == {"traceparent"}
    with pytest.raises(ValueError, match="byte limit"):
        normalize_trace_carrier({"baggage": "x" * MAX_TRACE_CARRIER_BYTES})
    with pytest.raises(ValueError, match="line breaks"):
        normalize_trace_carrier({"tracestate": "ok\r\nforged: value"})
    with pytest.raises(ValueError, match="ASCII"):
        normalize_trace_carrier({"baggage": "tenant=\u79df\u6237"})


@pytest.mark.parametrize(
    "payload",
    [
        '{"traceparent":NaN}',
        '{"traceparent":"first","traceparent":"second"}',
    ],
)
def test_corrupt_or_ambiguous_durable_carrier_degrades_to_empty(payload):
    assert decode_trace_carrier(payload) == {}


@pytest.mark.asyncio
async def test_schedule_fire_restores_persisted_trace_context(otel_trace):
    tracer = trace.get_tracer("test.deferred.schedule")
    captured: dict[str, int] = {}

    with tracer.start_as_current_span("producer") as producer:
        producer_trace_id = producer.get_span_context().trace_id
        carrier = _carrier_from_current_span()

    async def runner_factory(agent_name, message, context):
        captured["trace_id"] = trace.get_current_span().get_span_context().trace_id
        yield Event(
            author=agent_name,
            content=Content(role="model", parts=[Part(text="done")]),
        )

    service = ScheduleService(
        cron=MagicMock(),
        runner_factory=runner_factory,
    )
    service.add(
        trigger={"type": "once", "delay": 60},
        task={"id": "trace_schedule", "message": "run"},
        to_agent="worker",
        otel_headers=carrier,
    )

    await service.fire_now("trace_schedule")

    assert captured["trace_id"] == producer_trace_id


@pytest.mark.asyncio
async def test_message_dispatch_restores_persisted_trace_context(otel_trace):
    tracer = trace.get_tracer("test.deferred.message")
    captured: dict[str, int] = {}

    with tracer.start_as_current_span("producer") as producer:
        producer_trace_id = producer.get_span_context().trace_id
        carrier = _carrier_from_current_span()

    async def runner_factory(agent_name, message, context):
        captured["trace_id"] = trace.get_current_span().get_span_context().trace_id
        yield Event(
            author=agent_name,
            content=Content(role="model", parts=[Part(text="done")]),
        )

    service = AgentMessageService(runner_factory=runner_factory)
    entry = AgentMessageEntry(
        id="trace_message",
        from_agent="sender",
        to_agent="receiver",
        aisop=[],
        otel_headers=carrier,
    )

    await service._dispatch(entry)

    assert entry.status == STATUS_DELIVERED
    assert captured["trace_id"] == producer_trace_id
