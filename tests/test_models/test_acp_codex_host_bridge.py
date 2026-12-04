"""Codex AISP Host tools retain native roles, ownership and one Host execution."""

from __future__ import annotations

import copy
import json
import subprocess
from contextlib import asynccontextmanager

import pytest
from soulacp import ACPConfig, ACPProtocolError, ACPUnsupportedCapabilityError
from soulacp.adapters.base_client import ACPClientBase

from soulbot.agents import LlmAgent, RunConfig
from soulbot.agents.invocation_context import InvocationContext
from soulbot.events import Content, Event, Part
from soulbot.models import acp_llm as module
from soulbot.models.acp_tool_bridge import ACPToolBridge, ACPToolResult, normalize_acp_tool_specs
from soulbot.models.aisp_prompt import prepare_payload
from soulbot.models.codex_config import CodexSessionConfigMixin
from soulbot.sessions import InMemorySessionService

from tests.test_agents.test_aisp_host_instruction import document


@pytest.fixture(autouse=True)
def isolated_configuration(monkeypatch, tmp_path):
    monkeypatch.setenv("ACP_CWD", str(tmp_path))
    monkeypatch.setenv("ACP_INHERIT_PARENT_ENV", "false")

    def no_native(*args, **kwargs):
        raise AssertionError("This offline contract must not start a provider process")

    monkeypatch.setattr(subprocess, "Popen", no_native)


def schemas(name="lookup"):
    return [{"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}]


def factory(monkeypatch, bridge, *, specs=None, text="TRUSTED_HOST_POLICY"):
    captured = []

    def collect(cls, provider, model, **kwargs):
        captured.append((provider, model, kwargs))
        return object()

    monkeypatch.setattr(module.ACPLlm, "_get_pool_for", classmethod(collect))
    module.ACPLlm._get_codex_host_pool(
        model="codex-acp/test-model",
        agent_name="host",
        bridge=bridge,
        specs=specs or normalize_acp_tool_specs(schemas()),
        system_prompt=text,
    )
    return captured[-1]


def config(tmp_path):
    return ACPConfig(
        provider="codex",
        model="codex-acp/test-model",
        cwd=str(tmp_path),
        inherit_parent_env=False,
        max_retries=0,
        enable_fallback=False,
        auto_approve_permissions=False,
    )


def bridge():
    value = ACPToolBridge()
    value._url = "http://127.0.0.1:1/mcp"
    return value


def test_codex_pool_is_partitioned_by_native_tools_and_stable_policy(monkeypatch):
    endpoint = bridge()
    first = factory(monkeypatch, endpoint)
    same = factory(monkeypatch, endpoint)
    policy = factory(monkeypatch, endpoint, text="OTHER_TRUSTED_POLICY")
    tools = factory(monkeypatch, endpoint, specs=normalize_acp_tool_specs(schemas("other")))
    assert first[:2] == ("codex", "codex-acp/test-model")
    key = first[2]["pool_discriminator"]
    assert key.startswith("codex-native-host-")
    assert key == same[2]["pool_discriminator"]
    assert key != policy[2]["pool_discriminator"] != tools[2]["pool_discriminator"]


@pytest.mark.parametrize("method", ["session/new", "session/load", "session/resume"])
async def test_actual_sdk_session_params_keep_http_and_codex_system_role(
    monkeypatch, tmp_path, method
):
    endpoint = bridge()
    _, _, selected = factory(monkeypatch, endpoint)
    packets = []

    async def memory_rpc(self, method, params, *args, **kwargs):
        packets.append(ACPClientBase._apply_configured_session_params(self, method, params))
        return {"sessionId": "synthetic-session"}

    monkeypatch.setattr(ACPClientBase, "_rpc", memory_rpc)
    client = selected["client_factory"](config(tmp_path))
    client.agent_capabilities = {
        "sessionCapabilities": {"systemPrompt": {}},
        "mcpCapabilities": {"http": True},
    }
    assert isinstance(client, CodexSessionConfigMixin)
    assert isinstance(client, module._CredentialEnvironmentMixin)
    original = {"mcpServers": [], "_meta": {"synthetic": True}}
    before = copy.deepcopy(original)
    await client._rpc(method, original)
    assert original == before
    assert packets[0]["mcpServers"] == client.config.mcp_servers
    assert packets[0]["mcpServers"][0]["type"] == "http"
    assert packets[0]["systemPrompt"] == {
        "mode": "append",
        "content": [{"type": "text", "text": "TRUSTED_HOST_POLICY"}],
    }
    assert packets[0]["_meta"] == {"synthetic": True}


@pytest.mark.parametrize("missing", ["http", "systemPrompt", "bound-policy"])
async def test_missing_capability_or_unbound_policy_never_reaches_rpc(
    monkeypatch, tmp_path, missing
):
    endpoint = bridge()
    _, _, selected = factory(monkeypatch, endpoint)
    packets = []

    async def memory_rpc(self, method, params, *args, **kwargs):
        value = ACPClientBase._apply_configured_session_params(self, method, params)
        packets.append(value)
        return {}

    monkeypatch.setattr(ACPClientBase, "_rpc", memory_rpc)
    client = selected["client_factory"](config(tmp_path))
    client.agent_capabilities = {
        "sessionCapabilities": {"systemPrompt": {}},
        "mcpCapabilities": {"http": True},
    }
    if missing == "http":
        client.agent_capabilities["mcpCapabilities"]["http"] = False
    elif missing == "systemPrompt":
        client.agent_capabilities["sessionCapabilities"] = {}
    with pytest.raises((ACPProtocolError, ACPUnsupportedCapabilityError)):
        await client._rpc("session/prompt" if missing == "bound-policy" else "session/new", {})
    assert packets == []


def test_codex_result_owner_is_exact_client_session_and_unique_call(monkeypatch, tmp_path):
    endpoint = bridge()
    _, _, selected = factory(monkeypatch, endpoint)
    client = selected["client_factory"](config(tmp_path))
    client.session_id = "synthetic-session"
    token = client._soulbot_mcp_token
    endpoint.begin_capture(token)
    endpoint.handle_call(token, "lookup", {"value": "synthetic"})
    call = endpoint.finish_capture(token)[0]
    results = [ACPToolResult(call.id, call.name, call.arguments, {"value": "result"})]
    module._require_codex_host_result_owner(endpoint, client, client.session_id, results)
    foreign = selected["client_factory"](config(tmp_path))
    foreign.session_id = client.session_id
    for owner, session, values in (
        (client, "foreign-session", results),
        (foreign, client.session_id, results),
        (client, client.session_id, results * 2),
    ):
        with pytest.raises(ACPProtocolError):
            module._require_codex_host_result_owner(endpoint, owner, session, values)
    endpoint.unregister_client(token)
    with pytest.raises(ACPProtocolError):
        module._require_codex_host_result_owner(endpoint, client, client.session_id, results)


@pytest.mark.parametrize(
    "text",
    [
        '{"function_call":{"name":"lookup","arguments":{"value":"x"}}}',
        '{"name":"lookup","arguments":{"value":"x"}}',
        '{"tool_calls":[{"name":"lookup","arguments":{"value":"x"}}]}',
    ],
)
def test_native_host_bridge_never_executes_text_or_reasoning_as_tools(text):
    runs = module._ChannelRuns()
    runs.add("thought_text", text)
    runs.add("message_text", text)
    response = module.ACPLlm._parse_channel_response(runs, allow_text_function_calls=False)
    assert not any(part.function_call for part in response.content.parts)
    assert any(part.text == text for part in response.content.parts)


async def test_native_capture_host_execution_and_cached_result_are_distinct(monkeypatch, tmp_path):
    executed = []

    async def lookup(value: str):
        executed.append(value)
        return {"result": "synthetic-result"}

    agent = LlmAgent(
        name="host",
        model="codex-acp/test-model",
        prompt_format="aisp_host",
        instruction=document(),
        tools=[lookup],
        include_contents="current_turn",
    )
    service = InMemorySessionService()
    session = await service.create_session("host", "synthetic-user", agent_name="host")
    invocation = "synthetic-invocation"
    await service.append_event(
        session,
        Event(
            author="user",
            invocation_id=invocation,
            content=Content(role="user", parts=[Part(text="SYNTHETIC_CURRENT_USER_INPUT")]),
        ),
    )
    context = InvocationContext(
        agent=agent,
        session=session,
        session_service=service,
        invocation_id=invocation,
        run_config=RunConfig(context={"channel": "web", "user_id": session.user_id}),
    )
    request = await agent._build_request(context)
    prepared = prepare_payload(
        request,
        skip_tools=True,
        bridge_tools=True,
        trusted_system_prompt=True,
        latest_user_only=True,
        model=agent.model,
        tool_schemas=request.get_tools_schema(),
    )
    assert "SYNTHETIC_CURRENT_USER_INPUT" not in prepared.trusted_system
    assert "SYNTHETIC_CURRENT_USER_INPUT" in prepared.query
    endpoint = bridge()

    async def no_listener():
        return endpoint._url

    endpoint.ensure_started = no_listener
    client_config = config(tmp_path)
    client = None
    acquisitions = []
    pool_keys = []
    phases = []

    async def scripted_rpc(self, method, params, *args, **kwargs):
        assert self is client and method == "session/prompt"
        token = self._soulbot_mcp_token
        arguments = {"value": "synthetic"}
        if not phases:
            assert endpoint.handle_call(token, "lookup", arguments)["soulbot_status"] == "accepted"
            assert executed == []
            text = "Deferred Host selection."
        else:
            cached = endpoint.handle_call(token, "lookup", arguments)
            assert cached["soulbot_status"] == "completed"
            assert cached["result"] == {"result": "synthetic-result"}
            assert endpoint.handle_call(token, "lookup", arguments) == cached
            text = json.dumps({"function_call": {"name": "lookup", "arguments": arguments}})
            self._handle_stream_update(
                {
                    "params": {
                        "update": {
                            "sessionUpdate": "tool_call",
                            "toolCallId": "synthetic-activity",
                            "kind": "execute",
                            "status": "completed",
                            "title": "Observed Native operation",
                            "rawInput": arguments,
                        }
                    }
                }
            )
            self._handle_stream_update(
                {
                    "params": {
                        "update": {
                            "sessionUpdate": "agent_thought_chunk",
                            "content": {"type": "text", "text": text},
                        }
                    }
                }
            )
        self._handle_stream_update(
            {
                "params": {
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": text},
                    }
                }
            }
        )
        phases.append(method)
        return {"stopReason": "end_turn"}

    class Pool:
        _config = client_config

        @asynccontextmanager
        async def acquire(self, session_id=None):
            assert client is not None
            assert session_id in (None, client.session_id)
            acquisitions.append(session_id)
            yield client, client.session_id

    pool = Pool()

    def selected_pool(cls, provider, model, *, client_factory, pool_discriminator, **kwargs):
        nonlocal client
        assert (provider, model) == ("codex", agent.model)
        assert pool_discriminator.endswith(":" + prepared.trusted_sha256)
        pool_keys.append(pool_discriminator)
        if client is None:
            client = client_factory(client_config)
            client.session_id = "synthetic-native-session"
            client._soulbot_codex_host_policy_ref = prepared.trusted_sha256
        return pool

    monkeypatch.setattr(ACPClientBase, "_rpc", scripted_rpc)
    monkeypatch.setattr(module, "get_acp_tool_bridge", lambda: endpoint)
    monkeypatch.setattr(module.ACPLlm, "_get_pool_for", classmethod(selected_pool))
    monkeypatch.setattr(module.ACPLlm, "_get_config", lambda self, **kwargs: client_config)
    monkeypatch.setattr(module.ACPLlm, "_provider_session_store", None)
    llm = module.ACPLlm(model=agent.model)
    first = [response async for response in llm.generate_content_async(request)]
    calls = [
        part.function_call
        for response in first
        if response.content
        for part in response.content.parts
        if part.function_call
    ]
    assert len(calls) == 1 and calls[0].name == "lookup" and executed == []
    await service.append_event(
        session,
        Event(
            author=agent.name,
            invocation_id=invocation,
            content=Content(role="model", parts=[Part(function_call=calls[0])]),
        ),
    )
    _, result = await agent._handle_function_calls(context, request, calls)
    await service.append_event(session, result)
    assert executed == ["synthetic"]
    second_request = await agent._build_request(context)
    final = [response async for response in llm.generate_content_async(second_request)]
    assert len(phases) == 2 and executed == ["synthetic"]
    assert acquisitions == [None, client.session_id]
    assert len(pool_keys) == 2 and pool_keys[0] == pool_keys[1]
    assert not any(response.error_code for response in final)
    assert not any(
        part.function_call
        for response in final
        if response.content
        for part in response.content.parts
    )
