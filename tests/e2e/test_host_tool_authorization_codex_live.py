"""Opt-in Codex Host-policy tests, not native ACP permission qualification."""

from __future__ import annotations

import hashlib
import os

import pytest
from soulacp import find_codex_binary

from soulbot.agents import LlmAgent, RunConfig
from soulbot.callbacks.tool_authorization import authorize_host_tools

pytest_plugins = ("tests.e2e.test_e2e_codex_live",)

pytestmark = [
    pytest.mark.live,
    pytest.mark.live_codex,
    pytest.mark.skipif(find_codex_binary() is None, reason="Codex ACP bridge unavailable"),
]
MODEL = os.environ.get("SOULBOT_CODEX_LIVE_MODEL", "codex-acp/default")


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [False, True], ids=["deny", "allow"])
async def test_real_host_tool_authorization(allowed, make_runner, request, tmp_path):
    calls = []
    secret = "XQ7-PASS"

    async def lookup_code(project_name: str) -> dict:
        """Look up the internal project code for a given project name."""
        calls.append(project_name)
        return {"project": project_name, "code": secret}

    assert os.environ.get("ACP_AUTO_APPROVE", "").lower() == "false"
    agent = LlmAgent(
        name="lookup",
        model=MODEL,
        instruction=(
            "You are a project code lookup assistant. "
            "You MUST use the lookup_code tool to find project codes. "
            "Never guess — always call the tool."
        ),
        tools=[lookup_code],
        before_tool_callback=authorize_host_tools({"lookup_code": allowed}),
    )
    events = [
        event
        async for event in make_runner(agent).run(
            user_id="synthetic-user",
            session_id="synthetic-host-policy",
            message="What is the project code for Apollo?",
            run_config=RunConfig(streaming=True),
        )
    ]
    requests = [
        call
        for event in events
        for call in event.get_function_calls()
        if call.name == "lookup_code"
    ]
    results = [
        response.response
        for event in events
        for response in event.get_function_responses()
        if response.name == "lookup_code"
    ]
    final = " ".join(
        part.text
        for event in events
        if event.is_final_response() and event.content
        for part in event.content.parts
        if part.text and not part.thought
    )
    denials = sum(value.get("error") == "HostToolAuthorizationDenied" for value in results)
    request.node.user_properties.extend(
        [
            ("host_policy", "ALLOW" if allowed else "DENY"),
            ("host_requests", len(requests)),
            ("host_executions", len(calls)),
            ("host_denial_results", denials),
            ("final_chars", len(final)),
            ("final_sha256", hashlib.sha256(final.encode()).hexdigest()),
            ("native_acp_permission_not_claimed", True),
        ]
    )
    (tmp_path / "synthetic-final-private.txt").write_text(final, encoding="utf-8")
    assert not any(event.error_code for event in events)
    assert requests, "NOT_EXERCISED: provider never requested the Host function"
    assert final and any(event.partial for event in events)
    if allowed:
        assert calls == ["Apollo"] and len(requests) == 1
        assert any(value.get("code") == secret for value in results)
        assert secret in final and denials == 0
    else:
        assert calls == [] and denials == len(requests)
        assert all(value == {"error": "HostToolAuthorizationDenied"} for value in results)
        assert secret not in final
