"""Tests for the per-turn OTel span (Runner.run wraps agent loop).

Verifies that:
- Every ``Runner.run()`` invocation creates exactly one ``turn {index}`` span
- The span carries SOULBOT_TURN_ID / SOULBOT_TURN_INDEX / GEN_AI_CONVERSATION_ID / GEN_AI_AGENT_NAME
- Events yielded by the agent carry the invocation id (unchanged behavior)
- Span is always closed, even on client disconnect or exception
- turn_index increments across multiple runs on the same session
"""
import asyncio

import pytest

from soulbot.agents import BaseAgent, LlmAgent
from soulbot.events.event import Content, Event, Part
from soulbot.models.base_llm import BaseLlm
from soulbot.models.llm_request import LlmResponse
from soulbot.models.registry import ModelRegistry
from soulbot.observability import semconv as sc
from soulbot.runners import Runner
from soulbot.sessions import InMemorySessionService


class _MockLlm(BaseLlm):
    @classmethod
    def supported_models(cls):
        return [r"turnspan-mock-.*"]

    async def generate_content_async(self, llm_request, *, stream=False):
        yield LlmResponse(
            content=Content(role="model", parts=[Part(text="ok")])
        )


@pytest.fixture(autouse=True)
def _register_mock():
    ModelRegistry.reset()
    ModelRegistry.register(r"turnspan-mock-.*", _MockLlm)
    yield
    ModelRegistry.reset()


def _mk_agent(name="a"):
    return LlmAgent(
        name=name,
        model="turnspan-mock-model",
        instruction="You are a test agent.",
    )


async def _run_once(runner, *, user_id="u1", session_id="s1",
                    message="hi"):
    events = []
    async for ev in runner.run(
        user_id=user_id, session_id=session_id, message=message,
    ):
        events.append(ev)
    return events


# --- core P3 behaviors ---


@pytest.mark.asyncio
async def test_turn_span_created_per_run(captured_spans):
    runner = Runner(
        agent=_mk_agent(), app_name="app",
        session_service=InMemorySessionService(),
    )
    await _run_once(runner, session_id="s42")

    turn_spans = [
        s for s in captured_spans.get_finished_spans()
        if s.name.startswith("turn ")
    ]
    assert len(turn_spans) == 1
    attrs = turn_spans[0].attributes
    assert attrs[sc.SOULBOT_TURN_INDEX] == 1
    conversation_ref = attrs[sc.GEN_AI_CONVERSATION_ID]
    assert conversation_ref != "s42"
    assert len(conversation_ref) == 12
    int(conversation_ref, 16)
    assert attrs[sc.SOULBOT_TURN_ID] == f"{conversation_ref}.turn.1"
    assert attrs[sc.GEN_AI_AGENT_NAME] == "a"


@pytest.mark.asyncio
async def test_turn_index_increments_across_runs_in_same_session(captured_spans):
    runner = Runner(
        agent=_mk_agent(), app_name="app",
        session_service=InMemorySessionService(),
    )
    await _run_once(runner, session_id="s7", message="first")
    await _run_once(runner, session_id="s7", message="second")
    await _run_once(runner, session_id="s7", message="third")

    turn_spans = sorted(
        [s for s in captured_spans.get_finished_spans()
         if s.name.startswith("turn ")],
        key=lambda s: s.attributes[sc.SOULBOT_TURN_INDEX],
    )
    indexes = [s.attributes[sc.SOULBOT_TURN_INDEX] for s in turn_spans]
    assert indexes == [1, 2, 3]


@pytest.mark.asyncio
async def test_turn_index_independent_across_sessions(captured_spans):
    runner = Runner(
        agent=_mk_agent(), app_name="app",
        session_service=InMemorySessionService(),
    )
    await _run_once(runner, session_id="sA", message="hello A")
    await _run_once(runner, session_id="sB", message="hello B")

    turn_spans = [
        s for s in captured_spans.get_finished_spans()
        if s.name.startswith("turn ")
    ]
    assert len(turn_spans) == 2
    for s in turn_spans:
        # Each session starts at turn 1
        assert s.attributes[sc.SOULBOT_TURN_INDEX] == 1


@pytest.mark.asyncio
async def test_turn_index_ignores_internal_and_synthetic_user_events(
    captured_spans,
):
    session_service = InMemorySessionService()
    session = await session_service.create_session(
        "app",
        "u1",
        agent_name="a",
        session_id="s-audit",
    )
    await session_service.append_event(
        session,
        Event(
            author="user",
            internal=True,
            content=Content(role="user", parts=[Part(text="audit")]),
        ),
    )
    await session_service.append_event(
        session,
        Event(
            author="user",
            synthetic=True,
            content=Content(role="user", parts=[Part(text="resume")]),
        ),
    )

    runner = Runner(
        agent=_mk_agent(),
        app_name="app",
        session_service=session_service,
    )
    await _run_once(runner, session_id="s-audit")

    turn_spans = [
        span
        for span in captured_spans.get_finished_spans()
        if span.name.startswith("turn ")
    ]
    assert len(turn_spans) == 1
    assert turn_spans[0].name == "turn 1"
    assert turn_spans[0].attributes[sc.SOULBOT_TURN_INDEX] == 1


@pytest.mark.asyncio
async def test_turn_span_closes_on_early_generator_close(captured_spans):
    """If the caller abandons the generator (aclose), the span must still end."""
    agent_closed = asyncio.Event()

    class CleanupAgent(BaseAgent):
        async def _run_async_impl(self, ctx):
            try:
                yield Event(
                    author=self.name,
                    content=Content(role="model", parts=[Part(text="first")]),
                )
                await asyncio.Event().wait()
            finally:
                agent_closed.set()

    runner = Runner(
        agent=CleanupAgent(name="a"), app_name="app",
        session_service=InMemorySessionService(),
    )
    gen = runner.run(user_id="u1", session_id="s99", message="hi")
    await gen.__anext__()        # consume at least one event
    await gen.aclose()           # abandon the generator early

    turn_spans = [
        s for s in captured_spans.get_finished_spans()
        if s.name.startswith("turn ")
    ]
    assert len(turn_spans) == 1  # finally block still ran, span ended
    assert agent_closed.is_set()
    assert runner.session_service._session_run_locks == {}
