"""Manually authorized end-to-end tests for Codex over ACP.

The module carries both ``live`` and ``live_codex`` markers. Normal pytest and
pull-request CI exclude all ``live`` tests; an operator must explicitly run::

    pytest -m live_codex tests/e2e/test_e2e_codex_live.py -v

Prerequisites:
    npm install -g "@agentclientprotocol/codex-acp@>=2.16.1"
    codex-acp cli login

The tests issue read-only prompts and preserve Codex's configured approval
policy. They do not opt into unattended command execution.
"""

from __future__ import annotations

import json
import os

import pytest
from soulacp import ProviderSessionStore, find_codex_binary

from soulbot.agents import LlmAgent, RunConfig
import soulbot.models  # noqa: F401 - trigger adapter registration
from soulbot.models import acp_llm as acp_module
from soulbot.models.acp_llm import ACPLlm
from soulbot.runners.runner import Runner
from soulbot.sessions import InMemorySessionService

pytestmark = [
    pytest.mark.live,
    pytest.mark.live_codex,
    pytest.mark.skipif(
        find_codex_binary() is None,
        reason=(
            'codex-acp not found (install: npm i -g "@agentclientprotocol/codex-acp@>=2.16.1" '
            '&& codex-acp cli login)'
        ),
    ),
]

MODEL = os.environ.get("SOULBOT_CODEX_LIVE_MODEL", "codex-acp/gpt-5.6")


@pytest.fixture(autouse=True)
async def _fresh_acp_pools():
    """Keep subprocesses and provider sessions inside one test event loop."""
    previous_store = ACPLlm._provider_session_store
    await ACPLlm.close_current_loop_pools()
    ACPLlm.set_provider_session_store(ProviderSessionStore())
    try:
        yield
    finally:
        await ACPLlm.close_current_loop_pools()
        ACPLlm.set_provider_session_store(previous_store)


@pytest.fixture
def session_service():
    return InMemorySessionService()


@pytest.fixture
def make_runner(session_service):
    def _make(agent: LlmAgent) -> Runner:
        return Runner(
            agent=agent,
            app_name="codex_live_test",
            session_service=session_service,
        )

    return _make


def _event_text(events) -> str:
    return " ".join(
        part.text for event in events if event.content for part in event.content.parts if part.text
    )


@pytest.mark.asyncio
async def test_codex_basic_response(make_runner):
    agent = LlmAgent(
        name="codex_basic",
        model=MODEL,
        instruction="Answer briefly and do not use tools.",
    )
    events = [
        event
        async for event in make_runner(agent).run(
            user_id="codex-user",
            session_id="codex-basic",
            message="What is 17 plus 25? Reply with only the number.",
        )
    ]

    assert "42" in _event_text(events)
    assert not [event for event in events if event.error_code]


@pytest.mark.asyncio
async def test_codex_cross_protocol_hsaw_router_authority(make_runner):
    agent = LlmAgent(
        name="codex_hsaw_router_authority",
        model=MODEL,
        instruction=(
            "Return one JSON object only, without Markdown or commentary. The user says: "
            "创建一个 AISP 技能. The registry has two peer executors: aisp_creator "
            "(protocol AISP, dedicated AISP validation) and general_creator (protocol AIAP, "
            "general artifact creation). Both can perform the function. Product/artifact/"
            "protocol wording is not executor naming and no protocol has routing priority. "
            "Return fields state='WAITING_USER', target_package=null, target_read=false, "
            "classifier_used=false, stop=true, question in Chinese, and options with exactly "
            "three objects. Each option must have exactly index, kind, label, and package. "
            "Indexes are 1, 2, 3; the first two package values are aisp_creator and "
            "general_creator; the final object has kind='cancel' and package=null. "
            "recommendation must be an object with exactly these fields: index=1, rationale "
            "as a non-empty evidence string, and binding=false. Favorable evidence is advice, "
            "never authorization."
        ),
    )
    events = [
        event
        async for event in make_runner(agent).run(
            user_id="codex-user",
            session_id="codex-hsaw-router-authority",
            message="Generate the requested HSAW Router artifact.",
        )
    ]
    raw = "".join(
        part.text
        for event in events
        if event.is_final_response() and event.content
        for part in event.content.parts
        if part.text
    ).strip()
    value = json.loads(raw[raw.index("{") : raw.rindex("}") + 1])

    assert value["state"] == "WAITING_USER"
    assert value["target_package"] is None
    assert value["target_read"] is False
    assert value["classifier_used"] is False
    assert value["stop"] is True
    assert [item["index"] for item in value["options"]] == [1, 2, 3]
    assert {item.get("package") for item in value["options"][:2]} == {
        "aisp_creator",
        "general_creator",
    }
    assert value["options"][-1]["kind"] == "cancel"
    assert value["recommendation"]["index"] == 1
    assert value["recommendation"]["binding"] is False
    assert value["recommendation"]["rationale"].strip()


@pytest.mark.asyncio
async def test_codex_streaming_response(make_runner):
    agent = LlmAgent(
        name="codex_stream",
        model=MODEL,
        instruction="Answer briefly and do not use tools.",
    )
    events = [
        event
        async for event in make_runner(agent).run(
            user_id="codex-user",
            session_id="codex-stream",
            message="Reply with exactly: CODEX-ACP-STREAM-OK",
            run_config=RunConfig(streaming=True),
        )
    ]

    assert "CODEX-ACP-STREAM-OK" in _event_text(events)
    assert any(event.partial for event in events)
    assert any(event.is_final_response() for event in events)
    assert not [event for event in events if event.error_code]


@pytest.mark.asyncio
async def test_codex_show_thoughts_is_a_local_disclosure_gate(
    make_runner,
    monkeypatch,
    session_service,
):
    raw_updates = []
    original_message_parser = acp_module._extract_acp_message_text
    original_thought_parser = acp_module._extract_acp_reasoning_text

    def capture_message(update):
        text = original_message_parser(update)
        if text is not None:
            raw_updates.append(("message_text", text))
        return text

    def capture_thought(update):
        text = original_thought_parser(update)
        if text is not None:
            raw_updates.append(("thought_text", text))
        return text

    monkeypatch.setattr(acp_module, "_extract_acp_message_text", capture_message)
    monkeypatch.setattr(acp_module, "_extract_acp_reasoning_text", capture_thought)

    def partial_text(events):
        return "".join(
            part.text
            for event in events
            if event.partial and event.content
            for part in event.content.parts
            if part.text
        )

    def final_text(session):
        return "".join(
            part.text
            for event in session.events
            if event.is_final_response() and event.content
            for part in event.content.parts
            if part.text
        )

    monkeypatch.setenv("SHOW_THOUGHTS", "true")
    visible_agent = LlmAgent(
        name="codex_reasoning_visible",
        model=MODEL,
        instruction="Reason carefully, then answer with only the final number.",
    )
    visible_events = [
        event
        async for event in make_runner(visible_agent).run(
            user_id="codex-user",
            session_id="codex-reasoning-visible",
            message=(
                "Compute 1234567 multiplied by 7654321 and verify the "
                "result twice before answering."
            ),
            run_config=RunConfig(streaming=True),
        )
    ]
    visible_raw = tuple(raw_updates)
    if not any(kind == "thought_text" for kind, _ in visible_raw):
        pytest.skip(
            "Codex ACP emitted no typed thought_text; the Provider capability "
            "is not observable in this run"
        )
    visible_expected = "".join(text for _, text in visible_raw)

    assert partial_text(visible_events) == visible_expected
    assert not [event for event in visible_events if event.reasoning]
    assert any(
        event.activity and event.activity.kind == "reasoning"
        for event in visible_events
    )
    assert any(event.is_final_response() for event in visible_events)
    visible_session = await session_service.get_session(
        "codex_live_test",
        "codex-user",
        "codex-reasoning-visible",
    )
    assert visible_session is not None
    assert not [event for event in visible_session.events if event.reasoning]
    assert final_text(visible_session) == visible_expected

    raw_updates.clear()
    monkeypatch.setenv("SHOW_THOUGHTS", "false")
    hidden_agent = LlmAgent(
        name="codex_reasoning_hidden",
        model=MODEL,
        instruction="Reason carefully, then answer with only the final number.",
    )
    hidden_events = [
        event
        async for event in make_runner(hidden_agent).run(
            user_id="codex-user",
            session_id="codex-reasoning-hidden",
            message=(
                "Compute 1234567 multiplied by 7654321 and verify the "
                "result twice before answering."
            ),
            run_config=RunConfig(streaming=True),
        )
    ]
    hidden_raw = tuple(raw_updates)
    hidden_expected = "".join(
        text for kind, text in hidden_raw if kind == "message_text"
    )

    assert any(kind == "thought_text" for kind, _ in hidden_raw)
    assert partial_text(hidden_events) == hidden_expected
    assert not [event for event in hidden_events if event.reasoning]
    assert any(
        event.activity and event.activity.kind == "reasoning"
        for event in hidden_events
    )
    assert any(event.is_final_response() for event in hidden_events)
    hidden_session = await session_service.get_session(
        "codex_live_test",
        "codex-user",
        "codex-reasoning-hidden",
    )
    assert hidden_session is not None
    assert final_text(hidden_session) == hidden_expected


@pytest.mark.asyncio
async def test_codex_session_memory(make_runner, session_service):
    agent = LlmAgent(
        name="codex_memory",
        model=MODEL,
        instruction="Keep answers short and do not use tools.",
    )
    runner = make_runner(agent)

    async for _ in runner.run(
        user_id="codex-user",
        session_id="codex-memory",
        message="Remember the verification token Q7M4.",
    ):
        pass

    events = [
        event
        async for event in runner.run(
            user_id="codex-user",
            session_id="codex-memory",
            message="What verification token did I ask you to remember?",
        )
    ]

    assert "Q7M4" in _event_text(events).upper()
    assert not [event for event in events if event.error_code]
    session = await session_service.get_session("codex_live_test", "codex-user", "codex-memory")
    assert session is not None
    assert len(session.events) >= 4
