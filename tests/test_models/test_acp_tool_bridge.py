from __future__ import annotations

import asyncio

import httpx
import pytest

from soulbot.events.event import Content, FunctionCall, FunctionResponse, Part
from soulbot.models.acp_llm import (
    ACPLlm,
    ACPSettingsSnapshot,
    _ClaudeSystemPromptChanged,
    _claude_reasoning_session_options,
    _claude_system_prompt_ref,
    _claude_system_prompt_scope,
    _ensure_claude_system_prompt,
    _with_claude_reasoning_display,
    _with_claude_system_prompt,
)
from soulbot.models.acp_tool_bridge import (
    ACPToolBridge,
    ACPToolResult,
    _MCP_REQUEST_REF,
    _TokenAuthMiddleware,
    acp_toolset_fingerprint,
    normalize_acp_tool_specs,
)
from soulbot.models.llm_request import LlmRequest


def _schemas() -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": "lookup_code",
                "description": "Look up an internal project code.",
                "parameters": {
                    "type": "object",
                    "properties": {"project_name": {"type": "string"}},
                    "required": ["project_name"],
                },
            },
        }
    ]


class _Client:
    session_id = "acp-session-1"


@pytest.mark.asyncio
async def test_bridge_rejects_legacy_process_global_sse_shutdown_event(monkeypatch):
    from sse_starlette.sse import AppStatus

    monkeypatch.setattr(AppStatus, "should_exit_event", None, raising=False)
    bridge = ACPToolBridge()

    with pytest.raises(RuntimeError, match=r"sse-starlette>=3\.4\.6"):
        await bridge.ensure_started()

    assert bridge._thread is None


@pytest.mark.asyncio
async def test_bridge_serves_sse_from_its_background_event_loop():
    bridge = ACPToolBridge()
    client = _Client()
    token = bridge.register_client(normalize_acp_tool_specs([]), client)

    try:
        url = await bridge.ensure_started()
        async with httpx.AsyncClient(timeout=5.0) as http:
            async with http.stream(
                "GET",
                url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "text/event-stream",
                    "MCP-Protocol-Version": "2025-06-18",
                },
            ) as response:
                assert response.status_code == 200
                assert response.headers["content-type"].startswith("text/event-stream")
    finally:
        bridge.shutdown()


def test_bridge_captures_then_serves_host_result_without_reexecution():
    bridge = ACPToolBridge()
    specs = normalize_acp_tool_specs(_schemas())
    client = _Client()
    token = bridge.register_client(specs, client)
    args = {"project_name": "Apollo"}

    bridge.begin_capture(token)
    assert bridge.has_captured_calls(token) is False
    accepted = bridge.handle_call(token, "lookup_code", args)
    assert bridge.has_captured_calls(token) is True
    captured = bridge.finish_capture(token)
    assert bridge.has_captured_calls(token) is False

    assert accepted["soulbot_status"] == "accepted"
    assert len(captured) == 1
    assert captured[0].name == "lookup_code"
    assert captured[0].arguments == args

    completed = ACPToolResult(
        id=captured[0].id,
        name="lookup_code",
        arguments=args,
        response={"code": "SECRET-PASS"},
    )
    assert bridge.find_session_id([completed]) == "acp-session-1"

    bridge.begin_capture(token)
    bridge.prime_results(token, [completed])
    delivered = bridge.handle_call(token, "lookup_code", args)
    delivered_again = bridge.handle_call(token, "lookup_code", args)
    recaptured = bridge.finish_capture(token)

    assert delivered == {
        "soulbot_status": "completed",
        "call_id": captured[0].id,
        "tool": "lookup_code",
        "result": {"code": "SECRET-PASS"},
        "remaining_cached_results": 0,
    }
    assert delivered_again == delivered
    assert recaptured == []
    assert bridge.find_session_id([completed]) is None


def test_bridge_preserves_distinct_results_with_identical_arguments():
    bridge = ACPToolBridge()
    specs = normalize_acp_tool_specs(_schemas())
    client = _Client()
    token = bridge.register_client(specs, client)
    args = {"project_name": "Apollo"}
    results = [
        ACPToolResult(
            id=f"call-{index}",
            name="lookup_code",
            arguments=args,
            response={"sequence": index},
        )
        for index in (1, 2)
    ]

    bridge.begin_capture(token)
    bridge.prime_results(token, results)

    first = bridge.handle_call(token, "lookup_code", args)
    second = bridge.handle_call(token, "lookup_code", args)
    retried = bridge.handle_call(token, "lookup_code", args)

    assert first["result"] == {"sequence": 1}
    assert first["remaining_cached_results"] == 1
    assert second["result"] == {"sequence": 2}
    assert second["remaining_cached_results"] == 0
    assert retried == second
    assert bridge.finish_capture(token) == []


def test_bridge_json_rpc_retry_is_idempotent_but_distinct_ids_are_not_collapsed():
    bridge = ACPToolBridge()
    specs = normalize_acp_tool_specs(_schemas())
    client = _Client()
    token = bridge.register_client(specs, client)
    args = {"project_name": "Apollo"}
    results = [
        ACPToolResult(
            id=f"call-{index}",
            name="lookup_code",
            arguments=args,
            response={"sequence": index},
        )
        for index in (1, 2)
    ]
    bridge.begin_capture(token)
    bridge.prime_results(token, results)

    first_token = _MCP_REQUEST_REF.set("request-one")
    try:
        first = bridge.handle_call(token, "lookup_code", args)
        first_retry = bridge.handle_call(token, "lookup_code", args)
    finally:
        _MCP_REQUEST_REF.reset(first_token)

    second_token = _MCP_REQUEST_REF.set("request-two")
    try:
        second = bridge.handle_call(token, "lookup_code", args)
    finally:
        _MCP_REQUEST_REF.reset(second_token)

    assert first_retry == first
    assert first["result"] == {"sequence": 1}
    assert first["remaining_cached_results"] == 1
    assert second["result"] == {"sequence": 2}
    assert second["remaining_cached_results"] == 0
    assert bridge.finish_capture(token) == []


def test_mcp_request_ref_is_canonical_bounded_and_tool_call_specific():
    first = _TokenAuthMiddleware._request_ref(
        b'{"jsonrpc":"2.0","id":7,"method":"tools/call",'
        b'"params":{"name":"lookup_code","arguments":{"x":1}}}'
    )
    reordered = _TokenAuthMiddleware._request_ref(
        b'{"params":{"arguments":{"x":1},"name":"lookup_code"},'
        b'"method":"tools/call","id":7,"jsonrpc":"2.0"}'
    )
    distinct_id = _TokenAuthMiddleware._request_ref(
        b'{"jsonrpc":"2.0","id":8,"method":"tools/call",'
        b'"params":{"name":"lookup_code","arguments":{"x":1}}}'
    )

    assert first == reordered
    assert first != distinct_id
    assert len(first or "") == 24
    assert _TokenAuthMiddleware._request_ref(b'{"method":"tools/list","id":7}') is None
    assert _TokenAuthMiddleware._request_ref(b"not-json") is None
    assert _TokenAuthMiddleware._request_ref(b'{"method":"tools/call","id":7,"id":8}') is None
    assert _TokenAuthMiddleware._request_ref(b'{"method":"tools/call","id":NaN}') is None


def test_bridge_isolates_clients_and_rejects_inactive_or_unknown_calls():
    bridge = ACPToolBridge()
    specs = normalize_acp_tool_specs(_schemas())
    first_client = _Client()
    first = bridge.register_client(specs, first_client)
    second_client = _Client()
    second_client.session_id = "acp-session-2"
    second = bridge.register_client(specs, second_client)

    bridge.begin_capture(first)
    with pytest.raises(RuntimeError, match="not accepting"):
        bridge.handle_call(second, "lookup_code", {"project_name": "Apollo"})
    with pytest.raises(KeyError, match="Unknown SoulBot host tool"):
        bridge.handle_call(first, "missing", {})
    accepted = bridge.handle_call(first, "lookup_code", {"project_name": "Apollo"})
    abandoned = ACPToolResult(
        id=accepted["call_id"],
        name="lookup_code",
        arguments={"project_name": "Apollo"},
        response={"code": "unused"},
    )
    assert bridge.find_session_id([abandoned]) == "acp-session-1"
    bridge.abort_capture(first)
    assert bridge.find_session_id([abandoned]) is None


def test_bridge_result_matching_ignores_framework_scheduling_argument():
    class _HostTool:
        @staticmethod
        def declares_parameter(name: str) -> bool:
            assert name == "wait_for_previous"
            return False

    schemas = _schemas()
    schemas[0]["function"]["parameters"]["properties"]["wait_for_previous"] = {"type": "boolean"}
    bridge = ACPToolBridge()
    specs = normalize_acp_tool_specs(schemas, {"lookup_code": _HostTool()})
    client = _Client()
    token = bridge.register_client(specs, client)

    bridge.begin_capture(token)
    bridge.handle_call(
        token,
        "lookup_code",
        {"project_name": "Apollo", "wait_for_previous": True},
    )
    captured = bridge.finish_capture(token)[0]
    bridge.begin_capture(token)
    bridge.prime_results(
        token,
        [
            ACPToolResult(
                id=captured.id,
                name=captured.name,
                arguments=captured.arguments,
                response={"code": "SECRET-PASS"},
            )
        ],
    )

    delivered = bridge.handle_call(
        token,
        "lookup_code",
        {"project_name": "Apollo"},
    )

    assert delivered["soulbot_status"] == "completed"
    assert bridge.finish_capture(token) == []


def test_tool_schema_validation_and_fingerprint_exclude_per_turn_system_prompt():
    specs = normalize_acp_tool_specs(_schemas())

    first = acp_toolset_fingerprint("agent", specs, "instruction one")
    second = acp_toolset_fingerprint("agent", specs, "instruction two")

    assert first == second
    assert len(first) == 24
    with pytest.raises(ValueError, match="Duplicate"):
        normalize_acp_tool_specs([*_schemas(), *_schemas()])


@pytest.mark.asyncio
async def test_authenticated_mcp_post_rejects_oversized_chunked_body():
    bridge = ACPToolBridge()
    specs = normalize_acp_tool_specs(_schemas())
    client = _Client()
    token = bridge.register_client(specs, client)
    downstream_called = False

    async def app(scope, receive, send):
        nonlocal downstream_called
        downstream_called = True
        await receive()
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    middleware = _TokenAuthMiddleware(app, bridge)
    received = False

    async def receive():
        nonlocal received
        if received:
            return {"type": "http.disconnect"}
        received = True
        return {
            "type": "http.request",
            "body": b"x" * (2 * 1024 * 1024 + 1),
            "more_body": False,
        }

    sent = []

    async def send(message):
        sent.append(message)

    await middleware(
        {
            "type": "http",
            "method": "POST",
            "headers": [
                (b"authorization", f"Bearer {token}".encode("ascii")),
                (b"transfer-encoding", b"chunked"),
            ],
        },
        receive,
        send,
    )

    assert downstream_called is False
    assert sent[0]["status"] == 413

    downstream_called = False
    declared_body_read = False
    sent.clear()

    async def declared_receive():
        nonlocal declared_body_read
        declared_body_read = True
        return {"type": "http.request", "body": b"", "more_body": False}

    await middleware(
        {
            "type": "http",
            "method": "POST",
            "headers": [
                (b"authorization", f"Bearer {token}".encode("ascii")),
                (b"content-length", str(2 * 1024 * 1024 + 1).encode("ascii")),
            ],
        },
        declared_receive,
        send,
    )

    assert downstream_called is False
    assert declared_body_read is False
    assert sent[0]["status"] == 413

    sent.clear()
    await middleware(
        {
            "type": "http",
            "method": "POST",
            "headers": [
                (b"authorization", f"Bearer {token}".encode("ascii")),
                (b"content-length", b"invalid"),
            ],
        },
        declared_receive,
        send,
    )

    assert declared_body_read is False
    assert sent[0]["status"] == 400

    downstream_called = False
    message_count = 0
    sent.clear()

    async def fragmented_receive():
        nonlocal message_count
        message_count += 1
        return {
            "type": "http.request",
            "body": b"",
            "more_body": True,
        }

    await middleware(
        {
            "type": "http",
            "method": "POST",
            "headers": [
                (b"authorization", f"Bearer {token}".encode("ascii")),
                (b"transfer-encoding", b"chunked"),
            ],
        },
        fragmented_receive,
        send,
    )

    assert downstream_called is False
    assert message_count == 1025
    assert sent[0]["status"] == 413

    downstream_called = False
    malformed_read = False
    sent.clear()

    async def malformed_receive():
        nonlocal malformed_read
        if malformed_read:
            return {"type": "http.disconnect"}
        malformed_read = True
        return {
            "type": "http.request",
            "body": b'{"jsonrpc":"2.0","id":1,"id":2}',
            "more_body": False,
        }

    await middleware(
        {
            "type": "http",
            "method": "POST",
            "headers": [
                (b"authorization", f"Bearer {token}".encode("ascii")),
            ],
        },
        malformed_receive,
        send,
    )

    assert downstream_called is False
    assert malformed_read is True
    assert sent[0]["status"] == 400


@pytest.mark.asyncio
async def test_authenticated_mcp_disconnect_is_replayed_once():
    bridge = ACPToolBridge()
    client = _Client()
    token = bridge.register_client(normalize_acp_tool_specs(_schemas()), client)
    downstream_messages = []
    receive_count = 0

    async def app(scope, receive, send):
        downstream_messages.append(await receive())
        downstream_messages.append(await receive())

    async def receive():
        nonlocal receive_count
        receive_count += 1
        return {
            "type": "http.disconnect",
            "receive_count": receive_count,
        }

    async def send(message):
        raise AssertionError(f"Unexpected response: {message!r}")

    await _TokenAuthMiddleware(app, bridge)(
        {
            "type": "http",
            "method": "POST",
            "headers": [
                (b"authorization", f"Bearer {token}".encode("ascii")),
            ],
        },
        receive,
        send,
    )

    assert downstream_messages == [
        {"type": "http.disconnect", "receive_count": 1},
        {"type": "http.disconnect", "receive_count": 2},
    ]
    assert receive_count == 2


def test_claude_pool_key_is_stable_across_dynamic_system_prompts(monkeypatch):
    captured_discriminators = []
    sentinel_pool = object()

    class _BaseClient:
        pass

    def fake_get_pool_for(cls, provider, model, **kwargs):
        captured_discriminators.append(kwargs["pool_discriminator"])
        return sentinel_pool

    monkeypatch.setattr(
        "soulbot.models.acp_llm.resolve_client_class",
        lambda provider: _BaseClient,
    )
    monkeypatch.setattr(
        ACPLlm,
        "_get_pool_for",
        classmethod(fake_get_pool_for),
    )
    specs = normalize_acp_tool_specs(_schemas())

    first = ACPLlm._get_claude_pool(
        provider="claude",
        model="claude-acp/test",
        agent_name="dynamic-agent",
        specs=specs,
        system_prompt="first instruction",
        bridge=None,
    )
    second = ACPLlm._get_claude_pool(
        provider="claude",
        model="claude-acp/test",
        agent_name="dynamic-agent",
        specs=specs,
        system_prompt="second instruction",
        bridge=None,
    )

    assert first is sentinel_pool
    assert second is sentinel_pool
    assert captured_discriminators[0] == captured_discriminators[1]


def test_claude_reasoning_acquisition_is_shared_across_visibility_modes(monkeypatch):
    captured_discriminators = []

    class _BaseClient:
        pass

    def fake_get_pool_for(cls, provider, model, **kwargs):
        captured_discriminators.append(kwargs["pool_discriminator"])
        return object()

    monkeypatch.setattr(
        "soulbot.models.acp_llm.resolve_client_class",
        lambda provider: _BaseClient,
    )
    monkeypatch.setattr(
        ACPLlm,
        "_get_pool_for",
        classmethod(fake_get_pool_for),
    )
    monkeypatch.setenv("SHOW_THOUGHTS", "false")
    hidden = ACPSettingsSnapshot.capture(
        provider="claude",
        model="claude-acp/claude-opus-5",
        extra_env={},
    )
    monkeypatch.setenv("SHOW_THOUGHTS", "true")
    visible = ACPSettingsSnapshot.capture(
        provider="claude",
        model="claude-acp/claude-opus-5",
        extra_env={},
    )

    for snapshot in (hidden, visible):
        ACPLlm._get_claude_pool(
            provider="claude",
            model="claude-acp/claude-opus-5",
            agent_name="agent",
            specs=(),
            system_prompt="instruction",
            bridge=None,
            settings_snapshot=snapshot,
        )

    assert captured_discriminators[0] == captured_discriminators[1]
    assert captured_discriminators[0].endswith(":reasoning-summary-v1")


@pytest.mark.asyncio
async def test_claude_client_keeps_concurrent_system_metadata_task_local(monkeypatch):
    factories = []

    class _BaseClient:
        def __init__(self, config):
            self.config = config
            self.session_id = "session-1"
            self.rpc_params = []

        async def _rpc(self, method, params, *args, **kwargs):
            self.rpc_params.append((method, params))
            return {"sessionId": self.session_id}

    def fake_get_pool_for(cls, provider, model, **kwargs):
        factories.append(kwargs["client_factory"])
        return object()

    monkeypatch.setattr(
        "soulbot.models.acp_llm.resolve_client_class",
        lambda provider: _BaseClient,
    )
    monkeypatch.setattr(
        ACPLlm,
        "_get_pool_for",
        classmethod(fake_get_pool_for),
    )
    ACPLlm._get_claude_pool(
        provider="claude",
        model="claude-acp/test",
        agent_name="agent",
        specs=(),
        system_prompt="ignored pool dimension",
        bridge=None,
    )
    first = factories[0](object())
    second = factories[0](object())

    async def create_session(client, instruction):
        async with _claude_system_prompt_scope(instruction):
            await client._rpc(
                "session/new",
                {"_meta": {"claudeCode": {"options": {"maxTurns": 8}}}},
            )

    await asyncio.gather(
        create_session(first, "first trusted instruction"),
        create_session(second, "second trusted instruction"),
    )

    first_meta = first.rpc_params[0][1]["_meta"]
    second_meta = second.rpc_params[0][1]["_meta"]
    assert first_meta["systemPrompt"]["append"] == "first trusted instruction"
    assert second_meta["systemPrompt"]["append"] == "second trusted instruction"
    assert first_meta["claudeCode"]["options"]["maxTurns"] == 8
    assert second_meta["claudeCode"]["options"]["maxTurns"] == 8
    assert first._soulbot_system_prompt_ref == _claude_system_prompt_ref(
        "first trusted instruction"
    )
    assert second._soulbot_system_prompt_ref == _claude_system_prompt_ref(
        "second trusted instruction"
    )


@pytest.mark.asyncio
async def test_claude_session_rotates_when_trusted_instruction_changes(monkeypatch):
    factories = []

    class _BaseClient:
        def __init__(self, config):
            self.config = config
            self.session_id = "session-1"
            self.rpc_params = []

        async def _rpc(self, method, params, *args, **kwargs):
            self.rpc_params.append((method, params))
            return {"sessionId": self.session_id}

    def fake_get_pool_for(cls, provider, model, **kwargs):
        factories.append(kwargs["client_factory"])
        return object()

    monkeypatch.setattr(
        "soulbot.models.acp_llm.resolve_client_class",
        lambda provider: _BaseClient,
    )
    monkeypatch.setattr(
        ACPLlm,
        "_get_pool_for",
        classmethod(fake_get_pool_for),
    )
    ACPLlm._get_claude_pool(
        provider="claude",
        model="claude-acp/test",
        agent_name="agent",
        specs=(),
        system_prompt="initial instruction",
        bridge=None,
    )
    client = factories[0](object())
    client._soulbot_system_prompt_ref = _claude_system_prompt_ref("initial instruction")

    async with _claude_system_prompt_scope("initial instruction"):
        await _ensure_claude_system_prompt(
            client,
            "session-1",
            "initial instruction",
        )

    async with _claude_system_prompt_scope("changed instruction"):
        with pytest.raises(_ClaudeSystemPromptChanged):
            await _ensure_claude_system_prompt(
                client,
                "session-1",
                "changed instruction",
            )

        await _ensure_claude_system_prompt(
            client,
            "session-1",
            "changed instruction",
            preserve_session=True,
        )

    assert client._soulbot_system_prompt_ref == _claude_system_prompt_ref("initial instruction")


def test_claude_system_prompt_metadata_is_trusted_merged_and_non_mutating():
    original = {
        "cwd": "C:/workspace",
        "_meta": {"claudeCode": {"options": {"maxTurns": 10}}},
    }

    result = _with_claude_system_prompt(original, "Trusted host instruction")

    assert "systemPrompt" not in original["_meta"]
    assert result["_meta"]["claudeCode"]["options"]["maxTurns"] == 10
    assert result["_meta"]["systemPrompt"] == {
        "type": "preset",
        "preset": "claude_code",
        "append": "Trusted host instruction",
    }

    request = LlmRequest(
        system_instruction="Trusted host instruction",
        contents=[Content(role="user", parts=[Part(text="Hello")])],
    )
    prompt = ACPLlm._build_prompt(
        request,
        trusted_system_prompt=True,
    )
    assert prompt == "User: Hello"


def test_claude_reasoning_acquisition_is_visibility_independent_and_non_mutating(
    monkeypatch,
):
    monkeypatch.delenv("MAX_THINKING_TOKENS", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_DISABLE_ADAPTIVE_THINKING", raising=False)
    monkeypatch.setenv("SHOW_THOUGHTS", "false")
    snapshot = ACPSettingsSnapshot.capture(
        provider="claude",
        model="claude-acp/claude-opus-5",
        extra_env=ACPLlm._build_extra_env(),
    )
    thinking = _claude_reasoning_session_options(
        "claude-acp/claude-opus-5",
        snapshot,
    )
    original = {
        "cwd": "C:/workspace",
        "_meta": {"claudeCode": {"options": {"maxTurns": 10}}},
    }

    assert thinking == {"type": "adaptive", "display": "summarized"}
    result = _with_claude_reasoning_display(original, thinking)

    assert "thinking" not in original["_meta"]["claudeCode"]["options"]
    assert result["_meta"]["claudeCode"]["options"] == {
        "maxTurns": 10,
        "thinking": {"type": "adaptive", "display": "summarized"},
    }


def test_claude_reasoning_metadata_respects_explicit_thinking_disable(monkeypatch):
    monkeypatch.setenv("SHOW_THOUGHTS", "true")
    monkeypatch.setenv("MAX_THINKING_TOKENS", "0")
    snapshot = ACPSettingsSnapshot.capture(
        provider="claude",
        model="claude-acp/claude-opus-5",
        extra_env=ACPLlm._build_extra_env(),
    )

    assert _claude_reasoning_session_options(
        "claude-acp/claude-opus-5",
        snapshot,
    ) is None


def test_bridge_prompt_omits_synthetic_tool_transcript_and_global_assertions():
    call = FunctionCall(
        id="call-1",
        name="lookup_code",
        args={"project_name": "Apollo"},
    )
    request = LlmRequest(
        system_instruction="Trusted system instruction",
        contents=[
            Content(role="user", parts=[Part(text="Find Apollo")]),
            Content(role="model", parts=[Part(function_call=call)]),
            Content(
                role="user",
                parts=[
                    Part(
                        function_response=FunctionResponse(
                            id="call-1",
                            name="lookup_code",
                            response={"code": "SECRET-PASS"},
                        )
                    )
                ],
            ),
        ],
    )

    prompt = ACPLlm._build_prompt(
        request,
        skip_tools=True,
        bridge_tools=True,
        latest_user_only=True,
    )
    results = ACPLlm._latest_tool_results(request)

    assert "Find Apollo" in prompt
    assert "Trusted system instruction" not in prompt
    assert "SECRET-PASS" not in prompt
    assert "Assistant called tool" not in prompt
    assert "Assert 1" not in prompt
    assert "all cached authoritative results" in prompt
    assert results == [
        ACPToolResult(
            id="call-1",
            name="lookup_code",
            arguments={"project_name": "Apollo"},
            response={"code": "SECRET-PASS"},
        )
    ]


def test_policy_rotation_prompt_contains_only_latest_real_user_message():
    request = LlmRequest(
        system_instruction="Trusted changed policy",
        contents=[
            Content(role="user", parts=[Part(text="old user message")]),
            Content(role="model", parts=[Part(text="old assistant response")]),
            Content(role="user", parts=[Part(text="current user message")]),
        ],
    )

    prompt = ACPLlm._build_prompt(
        request,
        trusted_system_prompt=True,
        latest_user_only=True,
    )

    assert prompt == "User: current user message"
    assert "old user message" not in prompt
    assert "old assistant response" not in prompt
    assert "Trusted changed policy" not in prompt


def test_captured_calls_convert_to_normal_soulbot_function_calls():
    bridge = ACPToolBridge()
    specs = normalize_acp_tool_specs(_schemas())
    client = _Client()
    token = bridge.register_client(specs, client)
    bridge.begin_capture(token)
    bridge.handle_call(token, "lookup_code", {"project_name": "Apollo"})
    calls = bridge.finish_capture(token)

    response = ACPLlm._tool_calls_response(calls)
    function_call = response.content.parts[0].function_call

    assert function_call is not None
    assert function_call.id == calls[0].id
    assert function_call.name == "lookup_code"
    assert function_call.args == {"project_name": "Apollo"}
