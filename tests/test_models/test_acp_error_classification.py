"""ACP error classification must not read the redacted str(exc).

soulacp redacts ``RPCError.__str__`` (only 8 standard JSON-RPC messages
pass through) and freezes that form at construction time. Every SoulBot branch
that classified on ``str(exc)`` went silently dead: the auth re-login hint and
the retry guard. An overflow marker never proves prompt replay safe. The provider text still
lives on ``.message``; these tests pin classification to that attribute and pin
the surfaced error text to ``exception_summary``.
"""
from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from soulacp import ACPResumeError, RPCError

from soulbot.models.acp_llm import ACPLlm, _enrich_auth_error, _provider_session_owner
from soulbot.models.llm_request import LlmRequest

# the Claude bridge's quota text (doc 258 §1; the alpha.105 harness sends it verbatim)
QUOTA_TEXT = "You've hit your session limit · resets 2:50pm (America/New_York)"


class _Config:
    max_retries = 3
    retry_base_delay = 0.001
    provider = "claude"
    enable_fallback = False


class _RaisingClient:
    """Raises ``exc`` on the first ``fail_times`` queries, then succeeds."""

    def __init__(self, exc: Exception, fail_times: int = 1, response: str = "ok"):
        self.exc = exc
        self.fail_times = fail_times
        self.response = response
        self.calls = 0

    async def query(self, prompt: str) -> str:
        self.calls += 1
        if self.calls <= self.fail_times:
            raise self.exc
        return self.response

    async def query_stream(self, prompt: str):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise self.exc
        yield self.response


class _Pool:
    def __init__(self, client: _RaisingClient):
        self.client = client
        self._config = _Config()
        self.requested_sids: list[str | None] = []
        # stored CLI sessions the bridge cannot resume (their only prompt never reached the CLI, or the
        # transcript is gone): soulacp's pool raises ACPResumeError in acquire, before any prompt is sent
        self.unresumable: set[str] = set()

    def acquire(self, session_id=None):
        pool = self

        @asynccontextmanager
        async def _cm():
            pool.requested_sids.append(session_id)
            if session_id is not None and session_id in pool.unresumable:
                raise ACPResumeError(session_id)
            yield (pool.client, "sid-1")

        return _cm()


class _Store:
    """a ProviderSessionStore stand-in: one stored CLI session for the conversation under test"""

    def __init__(self, session_id: str | None = None):
        self.stored = session_id
        self.lookups: list[tuple[str, str]] = []
        self.sets: list[tuple[str, str, str]] = []
        self.cleared: list[tuple[str, str | None]] = []

    async def get_session_id(self, user_id: str, provider: str) -> str | None:
        self.lookups.append((user_id, provider))
        return self.stored

    async def set_session_id(self, user_id: str, provider: str, session_id: str) -> None:
        self.sets.append((user_id, provider, session_id))
        self.stored = session_id

    async def clear(self, user_id: str, provider: str | None = None) -> None:
        self.cleared.append((user_id, provider))
        self.stored = None


@pytest.fixture
def provider_store():
    """Install a provider session store holding one (unresumable) CLI session for the conversation."""
    previous = ACPLlm._provider_session_store

    def _install(session_id: str | None) -> _Store:
        store = _Store(session_id)
        ACPLlm.set_provider_session_store(store)
        return store

    try:
        yield _install
    finally:
        ACPLlm.set_provider_session_store(previous)


@pytest.fixture
def acp_pool(monkeypatch):
    """Install a pool whose client raises a chosen exception."""

    def _install(exc: Exception, fail_times: int = 1) -> _Pool:
        from soulbot.models import acp_llm as mod

        pool = _Pool(_RaisingClient(exc, fail_times))
        monkeypatch.setattr(mod.ACPLlm, "_get_pool", lambda self, **kwargs: pool)
        monkeypatch.setattr(
            mod.ACPLlm,
            "_get_claude_pool",
            classmethod(lambda cls, **kwargs: pool),
        )
        monkeypatch.setattr(
            mod.ACPLlm,
            "_get_config",
            lambda self, **kwargs: _Config(),
        )
        return pool

    return _install


def _req(text: str = "hi", *, conversation: bool = False) -> LlmRequest:
    from soulbot.events.event import Content, Part

    r = LlmRequest()
    r.contents.append(Content(role="user", parts=[Part(text=text)]))
    if conversation:   # what llm_agent._build_request adds: the store key is scoped by agent + user + SoulBot session
        r.metadata.update(agent_name="acp_agent", user_id="u1", session_id="s1")
    return r


OWNER = _provider_session_owner("acp_agent", "u1", "s1")


async def _collect(llm: ACPLlm, request: LlmRequest | None = None):
    return [resp async for resp in llm.generate_content_async(request or _req(), stream=False)]


def _errors(responses):
    return [r for r in responses if getattr(r, "error_code", None)]


@pytest.mark.asyncio
async def test_prompt_overflow_is_terminal_without_pre_dispatch_proof(acp_pool):
    """A provider message does not prove that the prompt performed no tools."""
    exc = RPCError(code=-32603, message="Prompt is too long", method="session/prompt")
    pool = acp_pool(exc, fail_times=1)

    responses = await _collect(ACPLlm(model="claude-acp/sonnet-4.5"))

    assert pool.client.calls == 1
    assert len(pool.requested_sids) == 1
    assert _errors(responses)[-1].error_code == "ACP_PROMPT_INTERRUPTED"
    assert _errors(responses)[-1].error_details["request_may_have_started"] is True


@pytest.mark.asyncio
async def test_rotation_does_not_fire_on_unrelated_rpc_error(acp_pool):
    """Negative control: a non-overflow RPCError must not rotate."""
    exc = RPCError(code=-32603, message="Internal error", method="session/prompt")
    pool = acp_pool(exc, fail_times=99)

    responses = await _collect(ACPLlm(model="claude-acp/sonnet-4.5"))

    assert pool.client.calls == 1, "session/prompt is not replayable — no retry expected"
    errors = _errors(responses)
    assert errors, "the failure must surface"
    assert errors[-1].error_code == "ACP_PROMPT_INTERRUPTED"
    assert errors[-1].error_details["error_class"] == "prompt_rpc_error"
    assert errors[-1].error_details["rpc_error_code"] == -32603
    assert errors[-1].error_details["rpc_method"] == "session/prompt"
    assert errors[-1].error_details["request_may_have_started"] is True


@pytest.mark.asyncio
async def test_unclassified_prompt_error_reaches_quota_capture(
    acp_pool, monkeypatch,
):
    from soulbot.models import acp_llm as mod

    exc = RPCError(
        code=-32603,
        message="Usage limit reached",
        method="session/prompt",
    )
    acp_pool(exc, fail_times=99)
    captured: list[tuple[BaseException, str | None, str | None]] = []

    def capture(error, *, provider=None, model=None):
        captured.append((error, provider, model))
        return True

    monkeypatch.setattr(mod, "maybe_capture_acp_payload", capture)

    responses = await _collect(ACPLlm(model="claude-acp/sonnet-4.5"))

    assert _errors(responses)
    assert captured == [(exc, "claude", "claude-acp/sonnet-4.5")]


def test_auth_hint_classifies_on_raw_message_not_the_redacted_form():
    """error_msg is redacted unless opted in; the hint must still fire."""
    redacted = "code=-32000 | msg='<redacted>' | method=session/prompt"

    enriched = _enrich_auth_error(
        redacted, "claude-acp/sonnet", classify_text="Authentication required"
    )

    assert "claude login" in enriched
    assert redacted in enriched, "the original text must be preserved, only appended to"


@pytest.mark.asyncio
async def test_plain_exception_does_not_break_classification(acp_pool):
    """The classifier reads .message via getattr — a plain Exception has none."""
    acp_pool(ValueError("boom"), fail_times=99)

    responses = await _collect(ACPLlm(model="claude-acp/sonnet-4.5"))

    errors = _errors(responses)
    assert errors, "a plain exception must still surface as an error response"
    assert errors[-1].error_code == "ACP_OUTCOME_UNKNOWN"


@pytest.mark.asyncio
async def test_surfaced_error_ignores_the_diagnostic_opt_in(acp_pool, monkeypatch):
    """The diagnostic opt-in must not change what the caller receives.

    An earlier revision let ACP_LOG_SENSITIVE_DATA widen this string. That was
    reverted after a privacy review: error_message flows into Event and session
    persistence, so honouring the switch here would make durable records depend
    on an operator's environment. Raw text is classified in memory instead.
    """
    monkeypatch.setenv("ACP_LOG_SENSITIVE_DATA", "1")
    exc = RPCError(
        code=-32603,
        message="Usage limit reached; resets at 4am",
        method="session/prompt",
    )
    acp_pool(exc, fail_times=99)

    responses = await _collect(ACPLlm(model="claude-acp/sonnet-4.5"))

    errors = _errors(responses)
    assert errors
    assert "Usage limit reached" not in errors[-1].error_message
    assert "<redacted>" in errors[-1].error_message


@pytest.mark.asyncio
async def test_surfaced_error_stays_redacted_by_default(acp_pool, monkeypatch):
    """Without the opt-in, provider text must not leak into the error surface."""
    monkeypatch.delenv("ACP_LOG_SENSITIVE_DATA", raising=False)
    exc = RPCError(
        code=-32603,
        message="Usage limit reached; resets at 4am",
        method="session/prompt",
    )
    acp_pool(exc, fail_times=99)

    responses = await _collect(ACPLlm(model="claude-acp/sonnet-4.5"))

    errors = _errors(responses)
    assert errors
    assert "Usage limit reached" not in errors[-1].error_message
    assert "<redacted>" in errors[-1].error_message


# --- alpha.105 resume fallback (doc 259 isolated acceptance finding) ---------------------------------------------
# The stored CLI session of a conversation could not be resumed (its only prompt was intercepted before it reached
# the CLI, so the CLI had no transcript; a lost transcript after a power loss has the same shape). soulacp raised
# ACPResumeError from pool.acquire, acp_llm had no branch for it and answered ACP_ERROR - not a recovery candidate,
# so the runner ended the run FAILED at recovery attempt 1 and the engine never got to wait / ask.


@pytest.mark.asyncio
async def test_unresumable_stored_session_is_dropped_and_retried_fresh(acp_pool, provider_store):
    """resume failure -> the same prompt is retried once in a fresh session -> the call succeeds"""
    pool = acp_pool(ValueError("never raised"), fail_times=0)
    pool.unresumable.add("S-dead")
    store = provider_store("S-dead")

    responses = await _collect(ACPLlm(model="claude-acp/sonnet-4.5"), _req(conversation=True))

    assert not _errors(responses), "the fresh session answered: no error may surface"
    assert pool.requested_sids == ["S-dead", None], "resume once, then a fresh session"
    assert pool.client.calls == 1, "the prompt was never sent to the dead session"
    assert store.lookups == [(OWNER, "claude")]
    assert store.cleared == [(OWNER, "claude")], "the dead session is forgotten under the key the lookup used"
    assert store.stored == "sid-1" and store.sets == [(OWNER, "claude", "sid-1")]


@pytest.mark.asyncio
async def test_unresumable_session_then_quota_error_is_prompt_interrupted(acp_pool, provider_store):
    """resume failure -> fresh session -> the supply error on its prompt keeps the alpha.105 classification"""
    exc = RPCError(code=-32603, message=QUOTA_TEXT, method="session/prompt")
    pool = acp_pool(exc, fail_times=99)
    pool.unresumable.add("S-dead")
    store = provider_store("S-dead")

    responses = await _collect(ACPLlm(model="claude-acp/sonnet-4.5"), _req(conversation=True))

    errors = _errors(responses)
    assert errors and errors[-1].error_code == "ACP_PROMPT_INTERRUPTED", "the runner's recovery candidate, not ACP_ERROR"
    details = errors[-1].error_details
    assert details["rpc_method"] == "session/prompt" and details["rpc_error_code"] == -32603
    assert details["supply_interruption"] is True and details["supply_kind"] == "session_limit"
    assert details["supply_reset_text"] == "resets 2:50pm (America/New_York)"
    assert pool.requested_sids == ["S-dead", None] and pool.client.calls == 1, "one fallback, no prompt replay"
    assert store.cleared == [(OWNER, "claude")]
    assert store.stored == "sid-1", "the fresh session is stored (the next re-entry resumes it or falls back again)"
