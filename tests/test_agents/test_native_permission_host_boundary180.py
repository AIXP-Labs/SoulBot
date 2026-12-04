"""A native decision does not replace or prematurely execute Host authorization."""
from __future__ import annotations

import asyncio

import pytest
from soulacp.adapters.base_client import ACPClientBase

from soulbot.agents import LlmAgent
from soulbot.callbacks.tool_authorization import authorize_host_tools
from soulbot.events import Content, FunctionCall, Part
from soulbot.models.acp_llm import ACPLlm
from soulbot.models.base_llm import BaseLlm
from soulbot.models.llm_request import LlmResponse
from soulbot.models.registry import ModelRegistry
from soulbot.runners import Runner
from soulbot.sessions import InMemorySessionService


class SyntheticSDKClient(ACPClientBase):
    """Deliver host requests through the actual SDK without a transport."""

    def __init__(self, config):
        super().__init__(config)
        self._connected = True
        self.session_id = "synthetic-native-session"
        self._begin_permission_turn()
        self.results = []

    def _get_acp_command(self):
        raise AssertionError("Native processes are forbidden in this fixture")

    async def _initialize(self):
        raise AssertionError("Native initialization is forbidden in this fixture")

    async def _send_result(self, mid, result):
        self.results.append((mid, result))

    async def _send_error(self, mid, code, message):
        raise AssertionError("Synthetic permission request must remain valid")


@pytest.mark.asyncio
@pytest.mark.parametrize("host_allowed", [True, False])
async def test_synthetic_native_allow_leaves_actual_host_authorization_independent(
    monkeypatch, tmp_path, host_allowed,
):
    monkeypatch.setenv("ACP_CWD", str(tmp_path / "synthetic-cwd"))
    monkeypatch.setenv("ACP_INHERIT_PARENT_ENV", "false")
    order = []
    executions = []

    async def native_permission(request):
        order.append("native-decision")
        return request.allow_once("synthetic-allow")

    def lookup(value: int):
        order.append("actual-tool")
        executions.append(value)
        return value + 1

    def legacy_before(context, name, args):
        order.append("legacy-before")

    native_policy = authorize_host_tools({"lookup": host_allowed}, before_tool_callback=legacy_before)

    async def actual_host_authorization(context, name, args):
        order.append("host-authorization")
        return await native_policy(context, name, args)

    generated = 0

    class SyntheticLlm(BaseLlm):
        async def generate_content_async(self, request, *, stream=False):
            nonlocal generated
            generated += 1
            # This is an in-process protocol fixture, not a native request.
            # It exercises exactly the snapshot selected by the real Agent.
            snapshot = ACPLlm(model=self.model)._settings_for_request(request)
            if generated == 1:
                assert order == []
                config = snapshot.build_config()
                assert config.permission_handler is native_permission
                client = SyntheticSDKClient(config)
                await client._dispatch({
                    "jsonrpc": "2.0", "id": 1, "method": "session/request_permission",
                    "params": {
                        "sessionId": client.session_id,
                        "toolCall": {"toolCallId": "synthetic-call"},
                        "options": [
                            {"optionId": "synthetic-allow", "name": "synthetic allow", "kind": "allow_once"},
                            {"optionId": "synthetic-reject", "name": "synthetic reject", "kind": "reject_once"},
                        ],
                    },
                })
                await asyncio.gather(*list(client._request_tasks))
                assert client.results == [
                    (1, {"outcome": {"outcome": "selected", "optionId": "synthetic-allow"}}),
                ]
                assert order == ["native-decision"]
                yield LlmResponse(content=Content(role="model", parts=[Part(
                    function_call=FunctionCall(name="lookup", args={"value": 2}, id="synthetic-call"),
                )]))
            else:
                yield LlmResponse(content=Content(role="model", parts=[Part(text="synthetic complete")]))

    monkeypatch.setattr(ModelRegistry, "resolve", lambda name: SyntheticLlm(model=name))
    agent = LlmAgent(
        name="synthetic", model="claude-acp/sonnet", tools=[lookup],
        native_permission_handler=native_permission,
        permission_handler_timeout=0.5,
        before_tool_callback=actual_host_authorization,
    )
    runner = Runner(agent=agent, app_name="synthetic-permission", session_service=InMemorySessionService())
    events = [event async for event in runner.run(
        user_id="synthetic-user", session_id="synthetic-session", message="synthetic request",
    )]
    results = [result.response for event in events for result in event.get_function_responses()]
    assert generated == 2
    assert order[:2] == ["native-decision", "host-authorization"]
    if host_allowed:
        assert order == ["native-decision", "host-authorization", "legacy-before", "actual-tool"]
        assert executions == [2] and results == [{"result": 3}]
    else:
        assert order == ["native-decision", "host-authorization"]
        assert executions == [] and results == [{"error": "HostToolAuthorizationDenied"}]
