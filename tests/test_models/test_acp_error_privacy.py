"""Privacy and correctness of the ACP error path.

Two rules pinned here:

1. Provider-controlled text (message / data / stderr) may be read *in memory*
   to classify an error, but must never reach a span, an event, or the error
   surface the caller sees — those get persisted and re-exported. The opt-in
   diagnostic switch must not widen that surface either; it exists for an
   operator reading a live log, not for durable records.
2. Safe pre-prompt resume recovery must clear the same store key it read;
   an issued overflowed prompt must instead remain visibly interrupted.
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

import pytest
from soulacp import ACPResumeError, RPCError

from soulbot.models.acp_llm import (
    ACPLlm,
    _enrich_auth_error,
    _provider_session_owner,
)

from .conftest import (
    FakeSessionStore,
    collect,
    errors,
    make_request,
    span_text_blob,
)

SENTINEL = "ZZ-PROVIDER-SENTINEL-9x7"


def _rpc(message: str, **kw) -> RPCError:
    kw.setdefault("code", -32603)
    kw.setdefault("method", "session/prompt")
    return RPCError(message=message, **kw)


def _llm(agent_name: str = "agent-a") -> ACPLlm:
    llm = ACPLlm(model="claude-acp/sonnet-4.5")
    # BaseLlm is a pydantic model without an agent_name field; the runtime
    # attaches it the same way, so bypass validation to mirror production.
    object.__setattr__(llm, "agent_name", agent_name)
    return llm


def _session_request():
    request = make_request(user_id="u1")
    request.metadata["session_id"] = "soulbot-session-a"
    return request


_SESSION_OWNER = _provider_session_owner("agent-a", "u1", "soulbot-session-a")
assert _SESSION_OWNER is not None


# --- 1. Privacy of the observability + error surface ----------------------


@pytest.mark.asyncio
async def test_span_never_carries_raw_provider_text(acp_env, otel_span_capture):
    exc = _rpc(
        f"Internal failure {SENTINEL}",
        data={"details": f"trace {SENTINEL}"},
        stderr_tail=[f"stderr {SENTINEL}"],
        session_id="sid-secret-abc",
    )
    acp_env(exc, fail_times=99)

    await collect(_llm())

    blob = span_text_blob(otel_span_capture.get_finished_spans())
    assert SENTINEL not in blob, "raw provider text leaked into a span"
    assert "sid-secret-abc" not in blob, "raw session id leaked into a span"


@pytest.mark.asyncio
async def test_span_stays_clean_even_when_diagnostics_opted_in(
    acp_env, otel_span_capture, monkeypatch
):
    """The opt-in switch must not widen durable records."""
    monkeypatch.setenv("ACP_LOG_SENSITIVE_DATA", "1")
    exc = _rpc(
        f"Internal failure {SENTINEL}",
        data={"details": SENTINEL},
        stderr_tail=[SENTINEL],
    )
    acp_env(exc, fail_times=99)

    await collect(_llm())

    blob = span_text_blob(otel_span_capture.get_finished_spans())
    assert SENTINEL not in blob


@pytest.mark.asyncio
async def test_error_surface_never_carries_raw_text(acp_env, monkeypatch):
    """error_message reaches Event/session persistence and the API — keep it clean."""
    monkeypatch.setenv("ACP_LOG_SENSITIVE_DATA", "1")
    acp_env(_rpc(f"Usage limit {SENTINEL}"), fail_times=99)

    responses = await collect(_llm())

    surfaced = errors(responses)
    assert surfaced
    assert SENTINEL not in (surfaced[-1].error_message or "")


@pytest.mark.asyncio
async def test_plain_connection_error_never_reaches_span_log_or_surface(
    acp_env, otel_span_capture, caplog
):
    """Non-RPC exceptions need the same source-level privacy boundary."""
    caplog.set_level(logging.DEBUG, logger="soulbot.models.acp_llm")
    acp_env(ConnectionError(f"transport failed {SENTINEL}"), fail_times=99)

    responses = await collect(_llm())

    assert SENTINEL not in span_text_blob(otel_span_capture.get_finished_spans())
    assert SENTINEL not in caplog.text
    assert SENTINEL not in (errors(responses)[-1].error_message or "")


# --- 2. Session rotation correctness --------------------------------------


def _refuse_stored_resume(pool):
    """A Host-known acquire failure before any query, not an inferred prompt rejection."""
    acquire = pool.acquire

    @asynccontextmanager
    async def checked(session_id=None):
        if session_id is not None:
            raise ACPResumeError(session_id)
        async with acquire(session_id=session_id) as result:
            yield result

    pool.acquire = checked


@pytest.mark.asyncio
async def test_pre_prompt_resume_recovery_clears_the_scoped_key(acp_env):
    """Safe acquire-time recovery clears the conversation-scoped key it read."""
    store = FakeSessionStore({(_SESSION_OWNER, "claude"): "sid-old"})
    pool = acp_env(_rpc("unused"), fail_times=0, store=store)
    _refuse_stored_resume(pool)

    responses = await collect(_llm(), _session_request())

    assert not errors(responses)
    assert pool.client.calls == 1
    assert (_SESSION_OWNER, "claude") in store.clear_calls, (
        f"expected the scoped key to be cleared, got {store.clear_calls}"
    )
    assert ("u1", "claude") not in store.clear_calls, "cleared an unscoped key"


@pytest.mark.asyncio
async def test_safe_resume_recovery_failure_leaves_no_stale_mapping(acp_env):
    """A refused resume is cleared even if fresh initialization also fails."""
    store = FakeSessionStore({(_SESSION_OWNER, "claude"): "sid-old"})
    pool = acp_env(
        _rpc("unused"),
        fail_times=0,
        store=store,
        acquire_fails_after=0,
    )
    _refuse_stored_resume(pool)

    await collect(_llm(), _session_request())

    assert store.data.get((_SESSION_OWNER, "claude")) != "sid-old", (
        "the refused provider session must not be restored again next turn"
    )
    assert pool.client.calls == 0


@pytest.mark.parametrize(
    "message",
    [
        "Prompt is too long",
        "Your context length is exceeded",
        "context window is full",
        "too many tokens in request",
        "context limit reached",
    ],
)
@pytest.mark.asyncio
async def test_upstream_overflow_markers_do_not_authorize_prompt_replay(acp_env, message):
    """Neither zero output nor a recognized overflow marker proves no side effects."""
    pool = acp_env(_rpc(message), fail_times=1)

    responses = await collect(_llm())

    assert pool.client.calls == 1, f"{message!r} incorrectly authorized prompt replay"
    assert errors(responses)[-1].error_code == "ACP_PROMPT_INTERRUPTED"


@pytest.mark.asyncio
async def test_issued_overflow_preserves_the_scoped_provider_mapping(acp_env):
    store = FakeSessionStore({(_SESSION_OWNER, "claude"): "sid-old"})
    pool = acp_env(_rpc("Prompt is too long"), store=store, sid="sid-old")

    responses = await collect(_llm(), _session_request())

    assert pool.client.calls == 1
    assert errors(responses)[-1].error_code == "ACP_PROMPT_INTERRUPTED"
    assert store.clear_calls == []
    assert store.data[(_SESSION_OWNER, "claude")] == "sid-old"


@pytest.mark.asyncio
async def test_rotation_event_keeps_a_reference_to_the_old_session(
    acp_env, otel_span_capture
):
    """The old id must be captured before it is cleared — and must not be raw."""
    store = FakeSessionStore({(_SESSION_OWNER, "claude"): "sid-old-secret"})
    pool = acp_env(_rpc("unused"), fail_times=0, store=store)
    _refuse_stored_resume(pool)

    await collect(_llm(), _session_request())

    rotation_events = [
        event
        for span in otel_span_capture.get_finished_spans()
        for event in span.events
        if "rotated" in event.name
    ]
    assert rotation_events, "rotation produced no span event"
    refs = [
        str(value)
        for event in rotation_events
        for key, value in (event.attributes or {}).items()
        if "old" in key
    ]
    assert refs and all(r for r in refs), "old session reference was recorded empty"
    assert all("sid-old-secret" not in r for r in refs), "raw session id recorded"


# --- 3. Auth hint precision ------------------------------------------------


def test_auth_hint_ignores_unrelated_words_containing_auth():
    """A bare 'auth' substring must not turn any error into a login prompt."""
    message = "The author of the config file could not be determined"

    enriched = _enrich_auth_error("redacted-summary", "claude-acp/sonnet",
                                  classify_text=message)

    assert "login" not in enriched
    assert enriched == "redacted-summary"


@pytest.mark.parametrize(
    "model,expected",
    [
        ("claude-acp/sonnet-4.5", "claude login"),
        ("gemini-acp/gemini-3", "gemini auth"),
        ("opencode-acp/x", "opencode auth login"),
        ("openclaw/y", "openclaw login"),
    ],
)
def test_auth_hint_uses_the_resolved_provider(model, expected):
    enriched = _enrich_auth_error("summary", model,
                                  classify_text="Authentication required")

    assert expected in enriched


def test_auth_hint_stays_generic_for_an_unresolvable_model():
    """Never fabricate a provider-specific command we cannot justify."""
    enriched = _enrich_auth_error("summary", "not-a-known-model",
                                  classify_text="Authentication required")

    assert "claude login" not in enriched
    assert "re-authenticate" in enriched.lower()
