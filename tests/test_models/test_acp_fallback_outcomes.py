"""Fallback outcome contracts using the installed connector and no real CLI."""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from soulacp import (
    ACPAuthenticationError,
    ACPConfig,
    ACPPoolAcquireTimeoutError,
    ACPRequestOutcomeUnknownError,
    RPCError,
)
from soulacp.adapters.base_client import ACPClientBase
from soulacp.config import FALLBACK_MAP

from soulbot.models.acp_llm import ACPLlm
from soulbot.models.acp_tool_bridge import ACPToolBridge
from soulbot.models.llm_request import LlmResponse
from soulbot.events.event import Content, Part

from .conftest import errors, make_request

PREFIX = "accepted-fallback-prefix"
PRIVATE = "SECRET_SYNTHETIC_PROVIDER_TEXT_35"


class SyntheticConnector(ACPClientBase):
    def __init__(self, directory, *, prefix=False, outcome="unknown"):
        super().__init__(ACPConfig(provider="gemini", model=FALLBACK_MAP["claude"],
            cwd=str(directory), inherit_parent_env=False, timeout_prompt=1, timeout_stream=0.02))
        self.session_id = "synthetic-fallback-session"
        self.prefix, self.outcome = prefix, outcome
        self.calls = self.effects = self.cleanup_calls = 0
        self.failure = None
        self.entered = asyncio.Event()

    def _get_acp_command(self):
        raise AssertionError("No CLI is allowed in this contract test")

    async def _initialize(self):
        raise AssertionError("No connection is allowed in this contract test")

    async def _cancel_after_timeout(self):
        self.cleanup_calls += 1

    def message(self, value):
        self._handle_stream_update({"params": {"sessionId": self.session_id,
            "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": value}}}})

    async def _rpc(self, method, params, timeout=None):
        assert method == "session/prompt"
        self.calls += 1
        self.effects += 1  # An in-memory stand-in, never a business write.
        self.entered.set()
        if self.prefix:
            self.message(PREFIX)
            await asyncio.sleep(0)
        if self.outcome in ("cancel", "stream_timeout"):
            await asyncio.Event().wait()
        if self.outcome == "prompt_timeout":
            raise TimeoutError(PRIVATE)
        if self.outcome == "protocol":
            return {"stopReason": "not-a-valid-stop-reason"}
        if self.outcome == "rpc":
            self.failure = RPCError(-32603, PRIVATE, method="session/prompt")
            raise self.failure
        if self.outcome == "auth":
            raise ACPAuthenticationError()
        if self.outcome == "unknown":
            self.failure = ACPRequestOutcomeUnknownError(ConnectionError(PRIVATE))
            raise self.failure
        self.message("fallback-success")
        return {"stopReason": "end_turn"}


class Pool:
    def __init__(self, config, client=None, *, error=None):
        self._config, self.client, self.error = config, client, error
        self.acquisitions = 0

    @asynccontextmanager
    async def acquire(self, session_id=None):
        self.acquisitions += 1
        if self.error is not None:
            raise self.error
        yield self.client, self.client.session_id


@pytest.fixture
def install(monkeypatch, tmp_path):
    def factory(*, prefix=False, outcome="unknown", fallback=True, acquire_error=None):
        config = ACPConfig(provider="claude", model="claude-acp/sonnet-4.5", cwd=str(tmp_path),
            inherit_parent_env=False, max_retries=1, retry_base_delay=0.001, enable_fallback=fallback)
        primary = Pool(config, error=ACPPoolAcquireTimeoutError(0.001, stats={"available_capacity": 0}))
        client = SyntheticConnector(tmp_path, prefix=prefix, outcome=outcome)
        secondary = Pool(client.config, client, error=acquire_error)
        monkeypatch.setattr(ACPLlm, "_get_pool", lambda self, **kwargs: primary)
        monkeypatch.setattr(ACPLlm, "_get_claude_pool", classmethod(lambda cls, **kwargs: primary))
        monkeypatch.setattr(ACPLlm, "_get_config", lambda self, **kwargs: config)
        monkeypatch.setattr(ACPLlm, "_get_pool_for", classmethod(lambda cls, *args, **kwargs: secondary))
        monkeypatch.setattr(ACPLlm, "_provider_session_store", None)
        return SimpleNamespace(llm=ACPLlm(model=config.model), client=client,
            primary=primary, secondary=secondary, request=make_request())
    return factory


async def collect(harness, *, stream):
    return [response async for response in harness.llm.generate_content_async(harness.request, stream=stream)]


def visible_partial(responses):
    return "".join(part.text or "" for response in responses if response.partial and response.content
        for part in response.content.parts if not part.thought)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("prefix", [False, True])
@pytest.mark.asyncio
async def test_started_fallback_unknown_outcome_replaces_primary_not_sent(install, stream, prefix):
    h = install(prefix=prefix)
    responses = await collect(h, stream=stream)
    failure = errors(responses)[-1]

    assert h.primary.acquisitions == h.secondary.acquisitions == h.client.calls == h.client.effects == 1
    assert failure.error_code == "ACP_OUTCOME_UNKNOWN"
    assert failure.error_details["provider"] == "gemini"
    assert failure.error_details["model"] == FALLBACK_MAP["claude"]
    assert failure.error_details["request_may_have_started"] is True
    assert failure.error_details["partial_output_chars"] == (len(PREFIX) if prefix else 0)
    assert failure.error_details["attempt"] == "fallback" and failure.error_details["phase"] == "prompt"
    primary = failure.error_details["primary_cause"]
    assert primary["provider"] == "claude" and primary["error_code"] == "ACP_POOL_ACQUIRE_TIMEOUT"
    assert primary["request_may_have_started"] is False
    assert visible_partial(responses) == (PREFIX if stream and prefix else "")
    assert not any(response.content and not response.partial and not response.error_code for response in responses)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.asyncio
async def test_disabled_fallback_control_never_sends_secondary(install, stream):
    h = install(fallback=False)
    failure = errors(await collect(h, stream=stream))[-1]
    assert failure.error_code == "ACP_POOL_ACQUIRE_TIMEOUT"
    assert failure.error_details["request_may_have_started"] is False
    assert h.secondary.acquisitions == h.client.calls == h.client.effects == 0


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.asyncio
async def test_successful_fallback_control_keeps_one_result(install, stream):
    h = install(outcome="success")
    responses = await collect(h, stream=stream)
    assert errors(responses) == []
    assert h.client.calls == h.client.effects == h.secondary.acquisitions == 1
    finals = [response for response in responses if not response.partial]
    assert len(finals) == 1 and finals[0].content.parts[0].text == "fallback-success"


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.asyncio
async def test_caller_cancels_actual_fallback_task(install, stream):
    h = install(outcome="cancel")
    task = asyncio.create_task(collect(h, stream=stream))
    await asyncio.wait_for(h.client.entered.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert h.client.calls == h.client.effects == h.secondary.acquisitions == 1


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("kind", ["capacity", "auth", "connection"])
@pytest.mark.asyncio
async def test_fallback_acquire_failure_keeps_own_unsent_outcome(install, stream, kind):
    failure = {"capacity": lambda: ACPPoolAcquireTimeoutError(0.002, stats={"available_capacity": 0}),
        "auth": ACPAuthenticationError, "connection": lambda: ConnectionError(PRIVATE)}[kind]()
    h = install(acquire_error=failure)
    result = errors(await collect(h, stream=stream))[-1]
    expected = {"capacity": "ACP_POOL_ACQUIRE_TIMEOUT", "auth": "ACP_AUTHENTICATION_FAILED", "connection": "ACP_ERROR"}
    assert result.error_code == expected[kind]
    assert result.error_details["provider"] == "gemini"
    assert result.error_details["request_may_have_started"] is False
    assert result.error_details["phase"] == "acquire" and result.error_details["attempt"] == "fallback"
    assert result.error_details["primary_cause"]["provider"] == "claude"
    assert h.secondary.acquisitions == 1 and h.client.calls == h.client.effects == 0


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("outcome,code", [("protocol", "ACP_PROTOCOL_ERROR"),
    ("prompt_timeout", "ACP_PROMPT_TIMEOUT"), ("rpc", "ACP_PROMPT_INTERRUPTED"),
    ("auth", "ACP_AUTHENTICATION_FAILED")])
@pytest.mark.asyncio
async def test_fallback_prompt_public_failure_not_replayed(install, stream, outcome, code):
    h = install(prefix=True, outcome=outcome)
    responses = await collect(h, stream=stream)
    failure = errors(responses)[-1]
    assert failure.error_code == code
    assert failure.error_details["provider"] == "gemini"
    assert failure.error_details["request_may_have_started"] is True
    assert failure.error_details["partial_output_chars"] == len(PREFIX)
    assert failure.error_details["streamed_partial_chars"] == (len(PREFIX) if stream else 0)
    assert h.client.calls == h.client.effects == h.secondary.acquisitions == 1
    assert PRIVATE not in json.dumps(failure.model_dump(), default=str)


@pytest.mark.asyncio
async def test_fallback_real_connector_stream_inactivity_timeout(install):
    h = install(prefix=True, outcome="stream_timeout")
    failure = errors(await collect(h, stream=True))[-1]
    assert failure.error_code == "ACP_STREAM_TIMEOUT"
    assert failure.error_details["provider"] == "gemini"
    assert failure.error_details["partial_output_chars"] == len(PREFIX)
    assert h.client.calls == h.client.effects == 1


@pytest.mark.asyncio
async def test_fallback_primary_cause_and_response_do_not_export_private_provider_text(install, caplog):
    h = install(prefix=True)
    responses = await collect(h, stream=True)
    assert PRIVATE not in json.dumps([response.model_dump() for response in responses], default=str)
    assert PRIVATE not in caplog.text


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.asyncio
async def test_system_instruction_still_forbids_fallback(install, stream):
    h = install()
    h.request.system_instruction = "trusted fixed policy"
    failure = errors(await collect(h, stream=stream))[-1]
    assert failure.error_code == "ACP_POOL_ACQUIRE_TIMEOUT"
    assert h.secondary.acquisitions == h.client.calls == 0


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.asyncio
async def test_tools_still_forbid_fallback_without_starting_a_listener(install, monkeypatch, stream):
    from soulbot.models import acp_llm as module

    h = install()
    bridge = ACPToolBridge()

    async def no_listener():
        return "offline://no-listener"

    class Tool:
        def get_llm_declaration(self):
            return {"name": "offline_tool", "parameters": {"type": "object"}}

    h.request.tools_dict["offline_tool"] = Tool()
    monkeypatch.setattr(bridge, "ensure_started", no_listener)
    monkeypatch.setattr(module, "get_acp_tool_bridge", lambda: bridge)
    failure = errors(await collect(h, stream=stream))[-1]
    assert failure.error_code == "ACP_POOL_ACQUIRE_TIMEOUT"
    assert h.secondary.acquisitions == h.client.calls == 0


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("prefix", [False, True])
@pytest.mark.asyncio
async def test_unstructured_custom_fallback_cannot_claim_not_sent(install, monkeypatch, stream, prefix):
    h = install()
    calls = []

    async def custom(self, *args, **kwargs):
        calls.append(True)
        if prefix:
            yield LlmResponse(content=Content(role="model", parts=[Part(text=PREFIX)]), partial=True)
        raise ConnectionError(PRIVATE)

    monkeypatch.setattr(ACPLlm, "_query_fallback", custom)
    responses = await collect(h, stream=stream)
    failure = errors(responses)[-1]
    assert calls == [True]
    assert failure.error_code == "ACP_OUTCOME_UNKNOWN"
    assert failure.error_details["request_may_have_started"] is True
    assert failure.error_details["attempt"] == "fallback" and failure.error_details["phase"] == "unknown"
    assert failure.error_details["streamed_partial_chars"] == (len(PREFIX) if prefix else 0)
    assert visible_partial(responses) == (PREFIX if prefix else "")
    assert PRIVATE not in json.dumps(failure.model_dump(), default=str)
