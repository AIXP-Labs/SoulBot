"""Shared fakes for ACP model-layer tests.

Span capture uses an InMemorySpanExporter deliberately: it observes the span's
*own* attributes before any exporter-side scrubbing. Asserting there that no
raw provider text is present proves the source never writes it, which is
strictly stronger than proving one exporter happens to strip it.
"""
from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from soulbot.models.llm_request import LlmRequest


class FakeACPConfig:
    max_retries = 3
    retry_base_delay = 0.001
    provider = "claude"
    enable_fallback = False


class RaisingClient:
    """Raises ``exc`` on the first ``fail_times`` queries, then succeeds."""

    def __init__(self, exc: Exception, fail_times: int = 1, response: str = "ok"):
        self.exc = exc
        self.fail_times = fail_times
        self.response = response
        self.calls = 0
        self.prompts: list[str] = []

    async def query(self, prompt: str) -> str:
        self.calls += 1
        self.prompts.append(prompt)
        if self.calls <= self.fail_times:
            raise self.exc
        return self.response

    async def query_stream(self, prompt: str):
        self.calls += 1
        self.prompts.append(prompt)
        if self.calls <= self.fail_times:
            raise self.exc
        yield self.response


class FakePool:
    """Pool whose client raises; ``acquire_fails_after`` simulates a dead pool."""

    def __init__(
        self,
        client: RaisingClient,
        sid: str = "sid-new",
        acquire_fails_after: int | None = None,
    ):
        self.client = client
        self.sid = sid
        self.acquire_fails_after = acquire_fails_after
        self._config = FakeACPConfig()
        self.requested_sids: list[str | None] = []

    def acquire(self, session_id=None):
        pool = self

        @asynccontextmanager
        async def _cm():
            pool.requested_sids.append(session_id)
            if (
                pool.acquire_fails_after is not None
                and len(pool.requested_sids) > pool.acquire_fails_after
            ):
                raise ConnectionError("pool is dead")
            yield (pool.client, pool.sid)

        return _cm()


class FakeSessionStore:
    """Records the exact keys used, so scoped-key mismatches are visible."""

    def __init__(self, initial: dict[tuple[str, str], str] | None = None):
        self.data: dict[tuple[str, str], str] = dict(initial or {})
        self.clear_calls: list[tuple[str, str]] = []
        self.set_calls: list[tuple[str, str, str]] = []

    async def get_session_id(self, user: str, provider: str) -> str | None:
        return self.data.get((user, provider))

    async def set_session_id(self, user: str, provider: str, sid: str) -> None:
        self.set_calls.append((user, provider, sid))
        self.data[(user, provider)] = sid

    async def clear(self, user: str, provider: str) -> None:
        self.clear_calls.append((user, provider))
        self.data.pop((user, provider), None)


@pytest.fixture
def otel_span_capture(monkeypatch):
    """Capture spans in memory with production-like PII settings."""
    monkeypatch.setenv("SOULBOT_SAMPLE_RATE", "1.0")
    monkeypatch.setenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "false")
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)

    provider = trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider):
        provider = TracerProvider(resource=Resource.create({"service.name": "test"}))
        trace.set_tracer_provider(provider)

    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    try:
        yield exporter
    finally:
        exporter.clear()


@pytest.fixture
def acp_env(monkeypatch):
    """Install a FakePool (+ optional store) onto ACPLlm."""

    def _install(
        exc: Exception,
        fail_times: int = 1,
        store: FakeSessionStore | None = None,
        sid: str = "sid-new",
        acquire_fails_after: int | None = None,
    ) -> FakePool:
        from soulbot.models import acp_llm as mod

        pool = FakePool(RaisingClient(exc, fail_times), sid=sid,
                        acquire_fails_after=acquire_fails_after)
        monkeypatch.setattr(mod.ACPLlm, "_get_pool", lambda self, **kwargs: pool)
        monkeypatch.setattr(
            mod.ACPLlm,
            "_get_claude_pool",
            classmethod(lambda cls, **kwargs: pool),
        )
        async def _metadata_out_of_scope(
            client,
            session_id,
            system_prompt,
            **kwargs,
        ):
            return None

        monkeypatch.setattr(
            mod,
            "_ensure_claude_system_prompt",
            _metadata_out_of_scope,
        )
        monkeypatch.setattr(
            mod.ACPLlm,
            "_get_config",
            lambda self, **kwargs: FakeACPConfig(),
        )
        if store is not None:
            monkeypatch.setattr(
                mod.ACPLlm, "_provider_session_store", store, raising=False
            )
        return pool

    return _install


def make_request(text: str = "hi", user_id: str | None = None) -> LlmRequest:
    from soulbot.events.event import Content, Part

    r = LlmRequest()
    r.contents.append(Content(role="user", parts=[Part(text=text)]))
    if user_id:
        r.metadata["user_id"] = user_id
    return r


async def collect(llm, request=None):
    request = request if request is not None else make_request()
    return [resp async for resp in llm.generate_content_async(request, stream=False)]


def errors(responses):
    return [r for r in responses if getattr(r, "error_code", None)]


def span_text_blob(spans) -> str:
    """Flatten every span attribute and event field into one searchable string."""
    parts: list[str] = []
    for span in spans:
        for key, value in (span.attributes or {}).items():
            parts.append(f"{key}={value}")
        for event in span.events:
            parts.append(event.name)
            for key, value in (event.attributes or {}).items():
                parts.append(f"{key}={value}")
    return " | ".join(parts)
