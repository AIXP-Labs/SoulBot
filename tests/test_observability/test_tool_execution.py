"""Tests for privacy-safe local tool execution spans."""

from __future__ import annotations

import asyncio

import pytest

from soulbot.observability import tool_execution


class _FakeStatusCode:
    OK = "ok"
    ERROR = "error"


class _FakeStatus:
    def __init__(self, code):
        self.code = code


class _FakeSpan:
    def __init__(self):
        self.attributes = {}
        self.events = []
        self.statuses = []

    def set_attribute(self, key, value):
        self.attributes[key] = value

    def add_event(self, name, attributes=None):
        self.events.append((name, attributes or {}))

    def set_status(self, status):
        self.statuses.append(status)


class _FakeSpanContext:
    def __init__(self, span):
        self.span = span

    def __enter__(self):
        return self.span

    def __exit__(self, *args):
        return False


class _FakeTracer:
    def __init__(self):
        self.span = _FakeSpan()
        self.calls = []

    def start_as_current_span(self, name, **kwargs):
        self.calls.append((name, kwargs))
        return _FakeSpanContext(self.span)


@pytest.fixture
def fake_otel(monkeypatch):
    tracer = _FakeTracer()
    monkeypatch.setattr(tool_execution, "_OTEL_AVAILABLE", True)
    monkeypatch.setattr(tool_execution, "_tracer", tracer)
    monkeypatch.setattr(tool_execution, "Status", _FakeStatus)
    monkeypatch.setattr(tool_execution, "StatusCode", _FakeStatusCode)
    return tracer


def test_tool_span_contains_only_bounded_operational_metadata(fake_otel):
    secret_call_id = "call-secret-123"

    with tool_execution.observe_tool_execution(
        tool_name="lookup",
        agent_name="agent",
        call_id=secret_call_id,
        parallel_safe=True,
        timeout=30.0,
    ) as observation:
        observation.finish("timeout", error_type="TimeoutError", outcome_unknown=True)

    name, options = fake_otel.calls[0]
    attributes = options["attributes"]
    assert name == "execute_tool"
    assert options["record_exception"] is False
    assert options["set_status_on_exception"] is False
    assert attributes["gen_ai.tool.name"] == "lookup"
    assert attributes["gen_ai.tool.call_id"] != secret_call_id
    assert secret_call_id not in repr(attributes)
    assert fake_otel.span.attributes["soulbot.tool.outcome"] == "timeout"
    assert fake_otel.span.attributes["soulbot.tool.outcome_unknown"] is True
    assert fake_otel.span.events == [("tool.error", {"error.type": "TimeoutError"})]
    assert fake_otel.span.statuses[-1].code == _FakeStatusCode.ERROR


def test_cancelled_tool_span_propagates_control_flow(fake_otel):
    with pytest.raises(asyncio.CancelledError):
        with tool_execution.observe_tool_execution(
            tool_name="cancel",
            agent_name="agent",
            call_id="c1",
            parallel_safe=False,
            timeout=None,
        ):
            raise asyncio.CancelledError

    assert fake_otel.span.attributes["soulbot.tool.outcome"] == "cancelled"
    assert fake_otel.span.events == [("tool.error", {"error.type": "CancelledError"})]


def test_noop_observation_still_propagates_exceptions(monkeypatch):
    monkeypatch.setattr(tool_execution, "_OTEL_AVAILABLE", False)
    monkeypatch.setattr(tool_execution, "_tracer", None)

    with pytest.raises(RuntimeError):
        with tool_execution.observe_tool_execution(
            tool_name="fail",
            agent_name="agent",
            call_id="f1",
            parallel_safe=True,
            timeout=None,
        ):
            raise RuntimeError("private detail")
