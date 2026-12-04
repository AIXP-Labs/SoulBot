"""Actual installed connector lifecycle under a synthetic, side-effect-counted transport.

No CLI, HTTP service or model is started. Only the transport and process cleanup
are replaced; connector query/query_stream and Host outcome policy execute.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest
from soulacp import (
    ACPAuthenticationError,
    ACPConfig,
    ACPPoolAcquireTimeoutError,
    ACPResponseError,
    ACPResumeError,
    RPCError,
)
from soulacp.adapters.base_client import ACPClientBase
from soulacp.session import ManagedSession

from soulbot.models.acp_llm import ACPLlm, _claude_system_prompt_ref
from soulbot.models.acp_tool_bridge import ACPToolBridge, normalize_acp_tool_specs

from .conftest import collect, errors, make_request


class _SyntheticConnector(ACPClientBase):
    def __init__(self, directory, failure=None, *, prefix=False, fallback=False):
        super().__init__(ACPConfig(
            provider="claude", model="claude-acp/sonnet-4.5", cwd=str(directory),
            inherit_parent_env=False, max_retries=3, retry_base_delay=0.001,
            enable_fallback=fallback,
        ))
        self.failure = failure
        self.prefix = prefix
        self.calls = 0
        self.synthetic_effects = 0
        self.cleanup_calls = 0
        self.session_id = "offline-contract-session"

    def _get_acp_command(self):
        raise AssertionError("This test must not start a CLI")

    async def _initialize(self):
        raise AssertionError("This test must not initialize a connection")

    async def _cancel_after_timeout(self):
        self.cleanup_calls += 1

    def _message(self, text):
        self._handle_stream_update({"params": {
            "sessionId": self.session_id,
            "update": {"sessionUpdate": "agent_message_chunk",
                       "content": {"type": "text", "text": text}},
        }})

    async def _rpc(self, method, params, timeout=None):
        assert method == "session/prompt"
        self.calls += 1
        # Stand-in for work already performed; this never writes business data.
        self.synthetic_effects += 1
        if self.calls == 1 and self.failure is not None:
            if self.prefix:
                self._message("accepted-prefix")
                await asyncio.sleep(0)
            raise self.failure
        self._message("accepted-result")
        return {"stopReason": "end_turn"}


class _Pool:
    def __init__(self, client, failures=()):
        self.client = client
        self._config = client.config
        self.failures = list(failures)
        self.acquisitions = 0

    @asynccontextmanager
    async def acquire(self, session_id=None):
        self.acquisitions += 1
        if self.failures:
            raise self.failures.pop(0)
        yield self.client, self.client.session_id


def _install(monkeypatch, pool):
    monkeypatch.setattr(ACPLlm, "_get_pool", lambda self, **kwargs: pool)
    monkeypatch.setattr(ACPLlm, "_get_claude_pool", classmethod(lambda cls, **kwargs: pool))
    monkeypatch.setattr(ACPLlm, "_get_config", lambda self, **kwargs: pool._config)
    monkeypatch.setattr(ACPLlm, "_provider_session_store", None)
    return ACPLlm(model=pool._config.model)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("prefix", [False, True])
@pytest.mark.asyncio
async def test_installed_connector_overflow_is_not_replayed(monkeypatch, tmp_path, stream, prefix):
    failure = RPCError(-32603, "Prompt is too long", method="session/prompt")
    client = _SyntheticConnector(tmp_path, failure, prefix=prefix)
    pool = _Pool(client)
    llm = _install(monkeypatch, pool)

    responses = [r async for r in llm.generate_content_async(make_request(), stream=stream)]

    assert failure.is_retryable is False
    assert client.calls == client.synthetic_effects == pool.acquisitions == 1
    assert len(getattr(failure, "partial_output", "")) == (15 if prefix else 0)
    assert errors(responses)[-1].error_code == "ACP_PROMPT_INTERRUPTED"
    assert errors(responses)[-1].error_details["request_may_have_started"] is True
    assert not any(r.content and not r.partial and not r.error_code for r in responses)


@pytest.mark.asyncio
async def test_installed_managed_session_preserves_same_overflow_boundary(tmp_path):
    client = _SyntheticConnector(
        tmp_path, RPCError(-32603, "Prompt is too long", method="session/prompt"), prefix=True,
    )
    pool = _Pool(client)
    session = ManagedSession("claude", client.config.model, session_store=object(), config=client.config)
    session._get_pool = lambda *args, **kwargs: pool
    with pytest.raises(RPCError, match="code=-32603"):
        _ = [text async for text in session.stream("offline fixture")]
    assert client.calls == client.synthetic_effects == 1


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("failure", [
    ConnectionError("offline transport failed"),
    TimeoutError("offline transport timed out"),
    ACPResumeError("offline-session"),
    ValueError("context window synthetic unclassified failure"),
    ACPResponseError("future connector response failure"),
    RPCError(-32603, "Internal error", method="session/load"),
    ACPPoolAcquireTimeoutError(0.1, stats={"available_capacity": 0}),
])
@pytest.mark.asyncio
async def test_entered_prompt_unknown_failure_never_retries_or_falls_back(
    monkeypatch, tmp_path, stream, failure,
):
    client = _SyntheticConnector(tmp_path, failure, fallback=True)
    pool = _Pool(client)
    llm = _install(monkeypatch, pool)
    fallback_calls = []

    async def fallback(self, *args, **kwargs):
        fallback_calls.append(True)
        yield None

    monkeypatch.setattr(ACPLlm, "_query_fallback", fallback)
    responses = [r async for r in llm.generate_content_async(make_request(), stream=stream)]

    assert client.calls == client.synthetic_effects == pool.acquisitions == 1
    assert fallback_calls == []
    failure_response = errors(responses)[-1]
    expected = "ACP_PROMPT_TIMEOUT" if isinstance(failure, TimeoutError) else "ACP_OUTCOME_UNKNOWN"
    assert failure_response.error_code == expected
    assert failure_response.error_details["request_may_have_started"] is True


@pytest.mark.parametrize("failure", [
    ConnectionError("offline connect refused"),
    TimeoutError("offline initialize timed out"),
    RPCError(-32603, "Internal error", method="initialize"),
    ACPResumeError("offline-session"),
])
@pytest.mark.asyncio
async def test_known_pre_prompt_failures_keep_safe_retry(monkeypatch, tmp_path, failure):
    client = _SyntheticConnector(tmp_path)
    pool = _Pool(client, [failure])
    llm = _install(monkeypatch, pool)

    responses = await collect(llm)

    assert pool.acquisitions == 2
    assert client.calls == client.synthetic_effects == 1
    assert errors(responses) == []


@pytest.mark.asyncio
async def test_explicit_auth_failure_is_terminal_even_with_global_fallback(monkeypatch, tmp_path):
    client = _SyntheticConnector(tmp_path, fallback=True)
    pool = _Pool(client, [ACPAuthenticationError()])
    llm = _install(monkeypatch, pool)
    fallback_calls = []

    async def fallback(self, *args, **kwargs):
        fallback_calls.append(True)
        yield None

    monkeypatch.setattr(ACPLlm, "_query_fallback", fallback)
    responses = await collect(llm)

    assert pool.acquisitions == 1
    assert client.calls == client.synthetic_effects == 0
    assert fallback_calls == []
    failure_response = errors(responses)[-1]
    assert failure_response.error_code == "ACP_AUTHENTICATION_FAILED"
    assert failure_response.error_details["request_may_have_started"] is False


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("overflow", [False, True])
@pytest.mark.asyncio
async def test_native_host_tool_capture_does_not_make_failed_prompt_replayable(
    monkeypatch, tmp_path, stream, overflow,
):
    from soulbot.models import acp_llm as module

    bridge = ACPToolBridge()
    failure = (RPCError(-32603, "Prompt is too long", method="session/prompt")
               if overflow else ConnectionError("offline transport lost"))
    client = _SyntheticConnector(tmp_path, failure, prefix=True)
    pool = _Pool(client)
    llm = _install(monkeypatch, pool)
    request = make_request()

    class Tool:
        def get_llm_declaration(self):
            return {"name": "offline_tool", "parameters": {"type": "object"}}

    request.tools_dict["offline_tool"] = Tool()
    token = bridge.register_client(normalize_acp_tool_specs(request.get_tools_schema()), client)
    client._soulbot_mcp_token = token
    client._soulbot_system_prompt_ref = _claude_system_prompt_ref("")

    async def no_listener():
        return "offline://no-listener"

    monkeypatch.setattr(bridge, "ensure_started", no_listener)
    monkeypatch.setattr(module, "get_acp_tool_bridge", lambda: bridge)
    rpc = client._rpc

    async def capture_then_rpc(method, params, timeout=None):
        bridge.capture_call(token, "offline_tool", {})
        return await rpc(method, params, timeout)

    monkeypatch.setattr(client, "_rpc", capture_then_rpc)
    try:
        responses = [r async for r in llm.generate_content_async(request, stream=stream)]
        assert client.calls == client.synthetic_effects == pool.acquisitions == 1
        expected = "ACP_PROMPT_INTERRUPTED" if overflow else "ACP_OUTCOME_UNKNOWN"
        assert errors(responses)[-1].error_code == expected
        assert bridge.has_captured_calls(token) is False
        # The abandoned capture must not keep stale MCP call identities alive.
        bridge.begin_capture(token)
        assert bridge.finish_capture(token) == []
    finally:
        bridge.unregister_client(token)


@pytest.mark.parametrize("unreadable", [False, True])
@pytest.mark.asyncio
async def test_pre_prompt_error_with_uncertain_partial_metadata_is_not_safe_retry(
    monkeypatch, tmp_path, unreadable,
):
    class Unreadable(ConnectionError):
        @property
        def partial_output(self):
            raise ValueError("unreadable private outcome metadata")

    failure = Unreadable() if unreadable else ConnectionError("prior work")
    if not unreadable:
        failure.partial_output = "prior accepted output"
    client = _SyntheticConnector(tmp_path)
    pool = _Pool(client, [failure])
    llm = _install(monkeypatch, pool)

    responses = await collect(llm)

    assert pool.acquisitions == 1
    assert client.calls == 0
    assert errors(responses)[-1].error_code == "ACP_OUTCOME_UNKNOWN"


@pytest.mark.asyncio
async def test_fatal_prompt_exit_stays_with_agent_recovery_instead_of_provider_fallback(
    monkeypatch, tmp_path,
):
    failure = RPCError(-32603, "Internal error", method="session/prompt",
                       data={"details": "process exited with code 137"})
    client = _SyntheticConnector(tmp_path, failure, fallback=True)
    pool = _Pool(client)
    llm = _install(monkeypatch, pool)
    fallback_calls = []

    async def fallback(self, *args, **kwargs):
        fallback_calls.append(True)
        yield None

    monkeypatch.setattr(ACPLlm, "_query_fallback", fallback)
    responses = await collect(llm)

    assert client.calls == client.synthetic_effects == 1
    assert fallback_calls == []
    assert errors(responses)[-1].error_code == "ACP_CRASH"
    assert errors(responses)[-1].crash_zero_progress is True
