"""Integration tests for LlmAgent and Runner using a mock model."""

import asyncio
import json
import tracemalloc
import threading

import pytest

from soulbot.agents import (
    HistoryTokenBudgetExceededError,
    InvocationBudgetExceededError,
    InvocationContext,
    LlmAgent,
    ReadonlyContext,
    RunConfig,
)
from soulbot.events.event import (
    Content,
    Event,
    ExecutionActivity,
    FunctionCall,
    FunctionResponse,
    Part,
    ProviderReasoningDelta,
)
from soulbot.models.base_llm import BaseLlm
from soulbot.models.llm_request import (
    GenerateContentConfig,
    LlmRequest,
    LlmResponse,
)
from soulbot.models.registry import ModelRegistry
from soulbot.runners import Runner
from soulbot.sessions import InMemorySessionService, Session, State
from soulbot.tools import FunctionTool


# ---------------------------------------------------------------------------
# Mock LLM
# ---------------------------------------------------------------------------


class MockLlm(BaseLlm):
    """A mock LLM that returns pre-configured responses."""

    # Class-level response queue (shared across instances with same model name)
    _responses: list[LlmResponse] = []

    @classmethod
    def set_responses(cls, responses: list[LlmResponse]):
        cls._responses = list(responses)

    @classmethod
    def supported_models(cls) -> list[str]:
        return [r"mock-.*"]

    async def generate_content_async(self, llm_request, *, stream=False):
        if self._responses:
            resp = self._responses.pop(0)
        else:
            resp = LlmResponse(
                content=Content(role="model", parts=[Part(text="default mock response")])
            )
        yield resp


@pytest.fixture(autouse=True)
def setup_mock_registry():
    """Register mock LLM before each test, reset after."""
    ModelRegistry.reset()
    ModelRegistry.register(r"mock-.*", MockLlm)
    yield
    ModelRegistry.reset()


@pytest.fixture
def session_service():
    return InMemorySessionService()


# ---------------------------------------------------------------------------
# LlmAgent basic text response
# ---------------------------------------------------------------------------


class TestLlmAgentTextResponse:
    @pytest.mark.asyncio
    async def test_simple_text_response(self, session_service):
        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[Part(text="Hello!")]))
        ])

        agent = LlmAgent(name="greeter", model="mock-v1", instruction="Say hello")
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = []
        async for event in runner.run(user_id="u1", session_id="s1", message="Hi"):
            events.append(event)

        # Should have exactly one non-partial event
        non_partial = [e for e in events if not e.partial]
        assert len(non_partial) == 1
        assert non_partial[0].content.parts[0].text == "Hello!"
        assert non_partial[0].author == "greeter"

    @pytest.mark.asyncio
    async def test_session_has_events(self, session_service):
        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[Part(text="World")]))
        ])

        agent = LlmAgent(name="bot", model="mock-v1")
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        async for _ in runner.run(user_id="u1", session_id="s1", message="Hello"):
            pass

        session = await session_service.get_session("test", "u1", "s1")
        assert session is not None
        # user event + agent event (partial events are skipped by session service)
        assert len(session.events) >= 2
        assert session.events[0].author == "user"

    def test_unknown_include_contents_mode_is_rejected(self):
        with pytest.raises(ValueError, match="include_contents"):
            LlmAgent(
                name="bot",
                model="mock-v1",
                include_contents="defualt",
            )

    def test_response_event_owns_detached_payload(self):
        agent = LlmAgent(name="bot", model="mock-v1")
        ctx = InvocationContext(
            session=Session(app_name="test", user_id="u1"),
            agent=agent,
        )
        response = LlmResponse(
            content=Content(
                role="model",
                parts=[
                    Part(
                        function_call=FunctionCall(
                            name="lookup",
                            args={"filters": {"tags": ["original"]}},
                        )
                    )
                ],
            ),
            error_details={"retry": {"reasons": ["original"]}},
        )

        event = agent._response_to_event(ctx, response)
        response.content.parts[0].function_call.args["filters"]["tags"].append(
            "rewritten"
        )
        response.error_details["retry"]["reasons"].append("rewritten")

        assert event.content.parts[0].function_call.args == {
            "filters": {"tags": ["original"]},
        }
        assert event.error_details == {"retry": {"reasons": ["original"]}}


# ---------------------------------------------------------------------------
# Instruction rendering
# ---------------------------------------------------------------------------


class TestInstructionRendering:
    @pytest.mark.asyncio
    async def test_state_variable_substitution(self, session_service):
        """Verify {var} in instructions is replaced from session state."""
        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[Part(text="OK")]))
        ])

        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            instruction="User language is {lang}. Reply in {lang}.",
        )

        # Create session with pre-set state
        await session_service.create_session(
            "test", "u1", agent_name="bot", session_id="s1", state={"lang": "Japanese"}
        )

        runner = Runner(agent=agent, app_name="test", session_service=session_service)
        async for _ in runner.run(user_id="u1", session_id="s1", message="Hi"):
            pass

    @pytest.mark.asyncio
    async def test_callable_instruction(self, session_service):
        """Verify callable instructions work."""
        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[Part(text="OK")]))
        ])

        def dynamic_instruction(ctx):
            return f"You are agent for app {ctx.session.app_name}"

        agent = LlmAgent(
            name="bot", model="mock-v1", instruction=dynamic_instruction
        )
        runner = Runner(agent=agent, app_name="myapp", session_service=session_service)
        async for _ in runner.run(user_id="u1", session_id="s1", message="Hi"):
            pass

    @pytest.mark.asyncio
    async def test_async_instruction_uses_detached_readonly_context(self):
        observed = {}

        async def dynamic_instruction(readonly_ctx):
            await asyncio.sleep(0)
            observed["ctx"] = readonly_ctx
            assert isinstance(readonly_ctx, ReadonlyContext)
            assert readonly_ctx.state["profile"] == {"name": "Ada"}
            with pytest.raises(TypeError):
                readonly_ctx.state["forbidden"] = True
            with pytest.raises(TypeError):
                readonly_ctx.session.state["leak"] = True
            with pytest.raises(AttributeError):
                readonly_ctx.session.events[0].author = "rewritten"
            with pytest.raises(TypeError):
                readonly_ctx.run_config.context["nested"]["value"] = "rewritten"
            with pytest.raises(AttributeError):
                readonly_ctx.invocation_context.branch = "rewritten.branch"
            with pytest.raises(AttributeError):
                readonly_ctx.invocation_context.agent.name = "rewritten-agent"
            with pytest.raises(AttributeError):
                readonly_ctx.invocation_context.llm_call_count = 99
            return f"Assist {readonly_ctx.state['profile']['name']}"

        history_event = Event(
            author="user",
            content=Content(role="user", parts=[Part(text="original")]),
        )
        session = Session(
            app_name="test",
            user_id="u1",
            state=State({"profile": {"name": "Ada"}}),
            events=[history_event],
        )
        run_config = RunConfig(
            context={"nested": {"value": "original"}},
        )
        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            instruction=dynamic_instruction,
        )
        ctx = InvocationContext(
            session=session,
            agent=agent,
            branch="root.branch",
            run_config=run_config,
            llm_call_count=2,
        )

        request = await agent._build_request(ctx)

        assert request.system_instruction == "Assist Ada"
        assert observed["ctx"].invocation_context is observed["ctx"]
        assert "leak" not in session.state
        assert session.events[0].author == "user"
        assert run_config.context == {"nested": {"value": "original"}}
        assert ctx.branch == "root.branch"
        assert agent.name == "bot"
        assert ctx.llm_call_count == 2

    @pytest.mark.asyncio
    async def test_instruction_provider_rejects_non_string_result(self):
        async def invalid_instruction(ctx):
            return {"not": "text"}

        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            instruction=invalid_instruction,
        )
        ctx = InvocationContext(
            session=Session(app_name="test", user_id="u1"),
            agent=agent,
        )

        with pytest.raises(
            TypeError,
            match="instruction provider must return str, got dict",
        ):
            await agent._build_request(ctx)

    @pytest.mark.asyncio
    async def test_sync_private_instruction_override_remains_supported(self):
        class LegacyInstructionAgent(LlmAgent):
            def _render_instruction(self, ctx):
                return f"legacy:{ctx.session.user_id}"

        agent = LegacyInstructionAgent(name="bot", model="mock-v1")
        ctx = InvocationContext(
            session=Session(app_name="test", user_id="u1"),
            agent=agent,
        )

        request = await agent._build_request(ctx)

        assert request.system_instruction == "legacy:u1"

    @pytest.mark.asyncio
    async def test_sync_private_request_override_remains_supported(
        self,
        session_service,
    ):
        class LegacyRequestAgent(LlmAgent):
            def _build_request(self, ctx):
                return LlmRequest(model=self.model, system_instruction="legacy")

        MockLlm.set_responses([
            LlmResponse(
                content=Content(role="model", parts=[Part(text="compatible")])
            )
        ])
        agent = LegacyRequestAgent(name="bot", model="mock-v1")
        runner = Runner(
            agent=agent,
            app_name="test",
            session_service=session_service,
        )

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="legacy-request",
                message="run",
            )
        ]

        assert events[-1].content.parts[0].text == "compatible"

    @pytest.mark.asyncio
    async def test_request_deep_copies_nested_function_payloads(self):
        call = FunctionCall(
            name="lookup",
            args={"filters": {"tags": ["original"]}},
            id="call-1",
        )
        history_event = Event(
            author="model",
            content=Content(
                role="model",
                parts=[Part(function_call=call)],
            ),
        )
        session = Session(
            app_name="test",
            user_id="u1",
            events=[history_event],
        )
        agent = LlmAgent(name="bot", model="mock-v1")
        ctx = InvocationContext(session=session, agent=agent)

        request = await agent._build_request(ctx)
        request.contents[0].parts[0].function_call.args["filters"]["tags"].append(
            "rewritten"
        )

        assert session.events[0].content.parts[0].function_call.args == {
            "filters": {"tags": ["original"]},
        }


# ---------------------------------------------------------------------------
# Output key
# ---------------------------------------------------------------------------


class TestOutputKey:
    @pytest.mark.asyncio
    async def test_output_key_saves_to_state(self, session_service):
        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[Part(text="The answer is 42")]))
        ])

        agent = LlmAgent(
            name="bot", model="mock-v1", output_key="result"
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = [
            event
            async for event in runner.run(
                user_id="u1", session_id="s1", message="What?"
            )
        ]

        session = await session_service.get_session("test", "u1", "s1")
        assert session.state["result"] == "The answer is 42"
        assert events[-1].actions.state_delta == {"result": "The answer is 42"}

    @pytest.mark.asyncio
    async def test_output_key_is_applied_before_final_event_is_consumed(
        self, session_service,
    ):
        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[Part(text="early")]))
        ])
        agent = LlmAgent(name="bot", model="mock-v1", output_key="result")
        runner = Runner(agent=agent, app_name="test", session_service=session_service)
        stream = runner.run(user_id="u1", session_id="s1", message="What?")

        event = await anext(stream)
        session = await session_service.get_session("test", "u1", "s1")

        assert event.actions.state_delta == {"result": "early"}
        assert session.state["result"] == "early"
        await stream.aclose()

    @pytest.mark.asyncio
    async def test_before_agent_short_circuit_sets_output_key(
        self,
        session_service,
    ):
        def before_agent(ctx):
            return Content(
                role="model",
                parts=[Part(text="cached answer")],
            )

        MockLlm.set_responses([
            LlmResponse(
                content=Content(
                    role="model",
                    parts=[Part(text="provider answer")],
                )
            )
        ])
        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            output_key="result",
            before_agent_callback=before_agent,
        )
        runner = Runner(
            agent=agent,
            app_name="test",
            session_service=session_service,
        )

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="before-agent-output",
                message="run",
            )
        ]

        assert events[-1].content.parts[0].text == "cached answer"
        assert events[-1].actions.state_delta == {"result": "cached answer"}
        session = await session_service.get_session(
            "test",
            "u1",
            "before-agent-output",
        )
        assert session.state["result"] == "cached answer"
        assert len(MockLlm._responses) == 1

    @pytest.mark.asyncio
    async def test_after_agent_content_does_not_overwrite_output_key(
        self,
        session_service,
    ):
        def after_agent(ctx):
            return Content(role="model", parts=[Part(text="postscript")])

        MockLlm.set_responses([
            LlmResponse(
                content=Content(
                    role="model",
                    parts=[Part(text="model answer")],
                )
            )
        ])
        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            output_key="result",
            after_agent_callback=after_agent,
        )
        runner = Runner(
            agent=agent,
            app_name="test",
            session_service=session_service,
        )

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="after-agent-output",
                message="run",
            )
        ]

        assert events[-1].content.parts[0].text == "postscript"
        session = await session_service.get_session(
            "test",
            "u1",
            "after-agent-output",
        )
        assert session.state["result"] == "model answer"


# ---------------------------------------------------------------------------
# Tool calling
# ---------------------------------------------------------------------------


class TestToolCalling:
    @pytest.mark.asyncio
    async def test_single_tool_call(self, session_service):
        """LLM calls a tool, gets the result, then returns final text."""
        # First response: tool call
        MockLlm.set_responses([
            LlmResponse(
                content=Content(
                    role="model",
                    parts=[
                        Part(
                            function_call=FunctionCall(
                                name="get_weather",
                                args={"city": "Tokyo"},
                                id="call-1",
                            )
                        )
                    ],
                )
            ),
            # Second response: final text after seeing tool result
            LlmResponse(
                content=Content(
                    role="model",
                    parts=[Part(text="The weather in Tokyo is sunny, 25°C")],
                )
            ),
        ])

        def get_weather(city: str) -> dict:
            """Get weather for a city."""
            return {"city": city, "weather": "sunny", "temp": 25}

        agent = LlmAgent(
            name="weather_bot",
            model="mock-v1",
            instruction="You help with weather queries",
            tools=[get_weather],
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = []
        async for event in runner.run(
            user_id="u1", session_id="s1", message="Weather in Tokyo?"
        ):
            events.append(event)

        # Events: tool_call event, tool_response event, final text event
        non_partial = [e for e in events if not e.partial]
        assert len(non_partial) == 3

        # First: the model's function call
        assert non_partial[0].get_function_calls()[0].name == "get_weather"

        # Second: tool response
        responses = non_partial[1].get_function_responses()
        assert len(responses) == 1
        assert responses[0].name == "get_weather"
        assert responses[0].response["city"] == "Tokyo"

        # Third: final text
        assert "Tokyo" in non_partial[2].content.parts[0].text

    @pytest.mark.asyncio
    async def test_parallel_tools_use_isolated_state_snapshots(self, session_service):
        first_written = asyncio.Event()
        second_observed = asyncio.Event()

        async def first_tool(tool_context) -> dict:
            """Write state while another tool is running."""
            tool_context.state["nested"]["items"].append("private")
            tool_context.state["first"] = 1
            first_written.set()
            await second_observed.wait()
            tool_context.state["winner"] = "first"
            return {"ok": True}

        async def second_tool(tool_context) -> dict:
            """Observe only the pre-call state snapshot."""
            await first_written.wait()
            saw_first = "first" in tool_context.state
            tool_context.state["second"] = 2
            tool_context.state["winner"] = "second"
            second_observed.set()
            return {"saw_first": saw_first}

        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[
                Part(function_call=FunctionCall(name="first_tool", id="first")),
                Part(function_call=FunctionCall(name="second_tool", id="second")),
            ])),
            LlmResponse(content=Content(role="model", parts=[Part(text="done")])),
        ])
        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            tools=[first_tool, second_tool],
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)
        await session_service.create_session(
            "test",
            "u1",
            agent_name="bot",
            session_id="s1",
            state={"nested": {"items": []}},
        )

        events = [
            event
            async for event in runner.run(
                user_id="u1", session_id="s1", message="run both",
            )
        ]

        tool_event = next(event for event in events if event.get_function_responses())
        responses = {
            response.name: response.response
            for response in tool_event.get_function_responses()
        }
        session = await session_service.get_session("test", "u1", "s1")
        assert responses["second_tool"]["saw_first"] is False
        assert session.state.to_dict() == {
            "nested": {"items": ["private"]},
            "first": 1,
            "winner": "second",
            "second": 2,
        }

    @pytest.mark.asyncio
    async def test_tool_run_config_is_isolated_from_parent(self, session_service):
        registry_was_read_only = False

        def mutate_config(tool_context) -> dict:
            nonlocal registry_was_read_only
            config = tool_context.run_config
            with pytest.raises(AttributeError):
                config.max_llm_calls = 1
            with pytest.raises(AttributeError):
                config.context["nested"]["items"].append("tool")
            try:
                config.context["agents_registry"]["injected"] = None
            except TypeError:
                registry_was_read_only = True
            assert set(config.context["agents_registry"]) == {"bot"}
            return {"ok": True}

        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[
                Part(function_call=FunctionCall(name="mutate_config", id="config")),
            ])),
            LlmResponse(content=Content(role="model", parts=[Part(text="done")])),
        ])
        run_config = RunConfig(
            max_llm_calls=5,
            context={"nested": {"items": []}},
        )
        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            tools=[mutate_config],
        )
        runner = Runner(
            agent=agent,
            app_name="test",
            session_service=session_service,
            agents_registry={"bot": agent},
        )

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="isolated-config",
                message="run",
                run_config=run_config,
            )
        ]

        assert events[-1].content.parts[0].text == "done"
        assert registry_was_read_only is True
        assert run_config.max_llm_calls == 5
        assert run_config.context == {"nested": {"items": []}}

    @pytest.mark.asyncio
    async def test_tool_cannot_mutate_live_event_history(self, session_service):
        def mutate_history(tool_context) -> dict:
            history = tool_context.session.events
            with pytest.raises(AttributeError):
                history[0].content.parts[0].text = "tampered"
            with pytest.raises(TypeError):
                history[0].actions.state_delta["injected"] = True
            with pytest.raises(AttributeError):
                history.append(Event(author="tool-only"))
            return {"ok": True}

        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[
                Part(function_call=FunctionCall(name="mutate_history", id="history")),
            ])),
            LlmResponse(content=Content(role="model", parts=[Part(text="done")])),
        ])
        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            tools=[mutate_history],
        )
        runner = Runner(
            agent=agent,
            app_name="test",
            session_service=session_service,
        )

        _ = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="isolated-history",
                message="original",
            )
        ]

        session = await session_service.get_session(
            "test",
            "u1",
            "isolated-history",
        )
        assert session.events[0].content.parts[0].text == "original"
        assert session.events[0].actions.state_delta == {}
        assert all(event.author != "tool-only" for event in session.events)

    @pytest.mark.asyncio
    async def test_wait_for_previous_creates_an_execution_barrier(
        self, session_service,
    ):
        log: list[str] = []
        first_started = asyncio.Event()
        second_started = asyncio.Event()

        async def first_tool() -> str:
            log.append("first:start")
            first_started.set()
            await second_started.wait()
            log.append("first:end")
            return "first"

        async def second_tool() -> str:
            log.append("second:start")
            second_started.set()
            await first_started.wait()
            log.append("second:end")
            return "second"

        async def dependent_tool() -> str:
            log.append("dependent:start")
            assert "first:end" in log
            assert "second:end" in log
            return "dependent"

        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[
                Part(function_call=FunctionCall(name="first_tool", id="first")),
                Part(function_call=FunctionCall(name="second_tool", id="second")),
                Part(function_call=FunctionCall(
                    name="dependent_tool",
                    args={"wait_for_previous": True},
                    id="dependent",
                )),
            ])),
            LlmResponse(content=Content(role="model", parts=[Part(text="done")])),
        ])
        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            tools=[first_tool, second_tool, dependent_tool],
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = [
            event
            async for event in runner.run(
                user_id="u1", session_id="s1", message="run in waves"
            )
        ]

        responses = next(event for event in events if event.get_function_responses())
        assert [item.name for item in responses.get_function_responses()] == [
            "first_tool",
            "second_tool",
            "dependent_tool",
        ]
        assert log.index("dependent:start") > log.index("first:end")
        assert log.index("dependent:start") > log.index("second:end")

    @pytest.mark.asyncio
    async def test_parallel_unsafe_tool_is_a_hard_barrier(self, session_service):
        log: list[str] = []

        async def mutator() -> str:
            log.append("mutator:start")
            await asyncio.sleep(0.01)
            log.append("mutator:end")
            return "changed"

        async def reader() -> str:
            log.append("reader:start")
            return "read"

        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[
                Part(function_call=FunctionCall(name="mutator", id="m1")),
                Part(function_call=FunctionCall(name="reader", id="r1")),
            ])),
            LlmResponse(content=Content(role="model", parts=[Part(text="done")])),
        ])
        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            tools=[FunctionTool(mutator, parallel_safe=False), reader],
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        async for _ in runner.run(user_id="u1", session_id="s1", message="run"):
            pass

        assert log == ["mutator:start", "mutator:end", "reader:start"]

    @pytest.mark.asyncio
    async def test_sync_timeout_stops_later_calls_and_model_loop(self, session_service):
        release = threading.Event()
        started = threading.Event()
        calls = []

        def mutator():
            calls.append("mutator")
            started.set()
            assert release.wait(3)
            return "changed"

        async def reader():
            calls.append("reader")
            return "read"

        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[
                Part(function_call=FunctionCall(name="mutator", id="m1")),
                Part(function_call=FunctionCall(name="reader", id="r1")),
            ])),
            LlmResponse(content=Content(role="model", parts=[Part(text="must not run")])),
        ])
        tool = FunctionTool(mutator, parallel_safe=False, timeout=0.1)
        agent = LlmAgent(name="bot", model="mock-v1", tools=[tool, reader])
        runner = Runner(agent=agent, app_name="test", session_service=session_service)
        try:
            events = [event async for event in runner.run(
                user_id="u1", session_id="s1", message="run"
            )]
            assert started.is_set()
            assert calls == ["mutator"]
            responses = next(e.get_function_responses() for e in events if e.get_function_responses())
            assert [r.id for r in responses] == ["m1", "r1"]
            assert responses[0].response["outcome_unknown"] is True
            assert responses[1].response["not_executed"] is True
            assert len(MockLlm._responses) == 1
            retry = [event async for event in runner.run(
                user_id="u1", session_id="s1", message="try again"
            )]
            assert any(e.error_code == "TOOL_EXECUTION_PENDING" for e in retry)
            assert len(MockLlm._responses) == 1
        finally:
            release.set()
            for _ in range(100):
                if not tool.has_pending_sync_work:
                    break
                await asyncio.sleep(0.01)

    @pytest.mark.asyncio
    async def test_direct_tool_path_cannot_bypass_pending_unsafe_worker(self):
        release = threading.Event()
        entered = threading.Event()
        reader_calls = []

        def mutator():
            entered.set()
            assert release.wait(3)
            return "done"

        def reader():
            reader_calls.append(1)
            return "read"

        tool = FunctionTool(mutator, parallel_safe=False)
        reader_tool = FunctionTool(reader)
        agent = LlmAgent(name="bot", model="mock-v1", tools=[tool, reader_tool])
        ctx = InvocationContext(session=Session(app_name="test", user_id="u"), agent=agent)
        request = LlmRequest(tools_dict={tool.name: tool, reader_tool.name: reader_tool})
        task = asyncio.create_task(tool.run_async(args={}, tool_context=None))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            entry_ctx = InvocationContext(session=Session(app_name="test", user_id="u"), agent=agent)
            entry_events = [event async for event in agent._run_async_impl(entry_ctx)]
            assert entry_ctx.end_invocation is True
            assert len(entry_events) == 1
            assert entry_events[0].error_code == "TOOL_EXECUTION_PENDING"
            result = await agent._run_single_tool(ctx, request, FunctionCall(name="reader", id="read"))
            assert result.response["not_executed"] is True
            assert reader_calls == []
            assert ctx.end_invocation is True
        finally:
            release.set()
            for _ in range(100):
                if not tool.has_pending_sync_work:
                    break
                await asyncio.sleep(0.01)

    @pytest.mark.asyncio
    async def test_parallel_tool_wave_respects_run_concurrency_limit(
        self, session_service,
    ):
        active = 0
        peak = 0

        async def lookup() -> str:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1
            return "ok"

        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[
                Part(function_call=FunctionCall(name="lookup", id=f"call-{index}"))
                for index in range(5)
            ])),
            LlmResponse(content=Content(role="model", parts=[Part(text="done")])),
        ])
        agent = LlmAgent(name="bot", model="mock-v1", tools=[lookup])
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        async for _ in runner.run(
            user_id="u1",
            session_id="s1",
            message="fan out",
            run_config=RunConfig(max_parallel_tool_calls=2),
        ):
            pass

        assert peak == 2

    @pytest.mark.asyncio
    async def test_tool_wave_budget_fails_before_coroutine_allocation(
        self,
        monkeypatch,
    ):
        agent = LlmAgent(name="bot", model="mock-v1")
        ctx = InvocationContext(
            session=Session(app_name="test", user_id="u1"),
            agent=agent,
            run_config=RunConfig(max_tool_calls_per_response=2),
        )
        calls = [
            FunctionCall(
                name="sensitive_tool",
                args={"secret": "must-not-leak"},
                id=f"call-{index}",
            )
            for index in range(1_000)
        ]

        async def unexpected_gather(*args, **kwargs):
            raise AssertionError("gather must not run after budget rejection")

        monkeypatch.setattr(asyncio, "gather", unexpected_gather)
        with pytest.raises(InvocationBudgetExceededError) as exc_info:
            await agent._handle_function_calls(ctx, LlmRequest(model="mock-v1"), calls)

        assert exc_info.value.resource == "tool_calls_per_response"
        assert ctx.tool_call_count == 0
        assert "must-not-leak" not in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_invalid_wait_control_does_not_execute_tool(self, session_service):
        called = False

        async def guarded() -> str:
            nonlocal called
            called = True
            return "unexpected"

        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[
                Part(function_call=FunctionCall(
                    name="guarded",
                    args={"wait_for_previous": "yes"},
                    id="g1",
                )),
            ])),
            LlmResponse(content=Content(role="model", parts=[Part(text="done")])),
        ])
        agent = LlmAgent(name="bot", model="mock-v1", tools=[guarded])
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = [
            event
            async for event in runner.run(
                user_id="u1", session_id="s1", message="run"
            )
        ]

        response = next(event for event in events if event.get_function_responses())
        assert response.get_function_responses()[0].response == {
            "error": "wait_for_previous must be a boolean"
        }
        assert called is False

    @pytest.mark.asyncio
    async def test_native_wait_for_previous_argument_remains_tool_owned(
        self, session_service,
    ):
        def native(wait_for_previous: bool) -> bool:
            return wait_for_previous

        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[
                Part(function_call=FunctionCall(
                    name="native",
                    args={"wait_for_previous": True},
                    id="native-1",
                )),
            ])),
            LlmResponse(content=Content(role="model", parts=[Part(text="done")])),
        ])
        agent = LlmAgent(name="bot", model="mock-v1", tools=[native])
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = [
            event
            async for event in runner.run(
                user_id="u1", session_id="s1", message="run"
            )
        ]

        response = next(event for event in events if event.get_function_responses())
        assert response.get_function_responses()[0].response == {"result": True}

    @pytest.mark.asyncio
    async def test_tool_result_is_bounded_before_persistence(self, session_service):
        def large_result() -> dict:
            return {"output": "HEAD" + ("x" * 2_000) + "TAIL"}

        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[
                Part(function_call=FunctionCall(name="large_result", id="large")),
            ])),
            LlmResponse(content=Content(role="model", parts=[Part(text="done")])),
        ])
        agent = LlmAgent(name="bot", model="mock-v1", tools=[large_result])
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="s1",
                message="run",
                run_config=RunConfig(max_tool_result_chars=512),
            )
        ]

        event = next(item for item in events if item.get_function_responses())
        response = event.get_function_responses()[0].response
        rendered = json.dumps(response, ensure_ascii=False, separators=(",", ":"))
        assert len(rendered) <= 512
        assert response["soulbot_result"]["truncated"] is True

    @pytest.mark.asyncio
    async def test_tool_exception_message_is_not_persisted(self, session_service):
        secret = "ZZ-TOOL-SECRET-77"
        MockLlm.set_responses([
            LlmResponse(
                content=Content(
                    role="model",
                    parts=[Part(function_call=FunctionCall(name="fail_tool", id="c1"))],
                )
            ),
            LlmResponse(content=Content(role="model", parts=[Part(text="handled")])),
        ])

        def fail_tool() -> None:
            """Fail for privacy-boundary testing."""
            raise RuntimeError(secret)

        agent = LlmAgent(name="bot", model="mock-v1", tools=[fail_tool])
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = [
            event
            async for event in runner.run(
                user_id="u1", session_id="s1", message="run tool"
            )
        ]

        tool_events = [event for event in events if event.get_function_responses()]
        response = tool_events[0].get_function_responses()[0].response
        assert response == {"error": "RuntimeError"}
        assert secret not in " ".join(event.model_dump_json() for event in events)

    @pytest.mark.asyncio
    async def test_tool_cancellation_propagates(self, session_service):
        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[
                Part(function_call=FunctionCall(name="cancel_tool", id="c1")),
            ])),
        ])

        async def cancel_tool() -> None:
            raise asyncio.CancelledError

        agent = LlmAgent(name="bot", model="mock-v1", tools=[cancel_tool])
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        with pytest.raises(asyncio.CancelledError):
            async for _ in runner.run(
                user_id="u1",
                session_id="s1",
                message="cancel",
            ):
                pass

    @pytest.mark.asyncio
    async def test_tool_cancellation_prevents_later_execution_wave(
        self, session_service,
    ):
        later_called = False

        async def cancel_tool() -> None:
            raise asyncio.CancelledError

        async def later_tool() -> None:
            nonlocal later_called
            later_called = True

        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[
                Part(function_call=FunctionCall(name="cancel_tool", id="c1")),
                Part(function_call=FunctionCall(
                    name="later_tool",
                    args={"wait_for_previous": True},
                    id="later",
                )),
            ])),
        ])
        agent = LlmAgent(
            name="bot", model="mock-v1", tools=[cancel_tool, later_tool]
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        with pytest.raises(asyncio.CancelledError):
            async for _ in runner.run(
                user_id="u1", session_id="s1", message="cancel"
            ):
                pass

        assert later_called is False

    @pytest.mark.asyncio
    async def test_auto_wrap_function_as_tool(self, session_service):
        """Verify plain functions are auto-wrapped as FunctionTool."""
        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[Part(text="done")]))
        ])

        def my_tool(x: int) -> int:
            """Double a number."""
            return x * 2

        agent = LlmAgent(name="bot", model="mock-v1", tools=[my_tool])
        # Verify the tool was wrapped
        assert len(agent.tools) == 1
        from soulbot.tools import FunctionTool

        assert isinstance(agent.tools[0], FunctionTool)
        assert agent.tools[0].name == "my_tool"


# ---------------------------------------------------------------------------
# Callbacks
# ---------------------------------------------------------------------------


class TestCallbacks:
    @pytest.mark.asyncio
    async def test_async_callbacks_are_awaited_and_override_sets_output_key(
        self,
        session_service,
    ):
        async def before_model(ctx, request):
            await asyncio.sleep(0)
            return LlmResponse(
                content=Content(role="model", parts=[Part(text="async override")])
            )

        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            output_key="result",
            before_model_callback=before_model,
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="s1",
                message="Hi",
            )
        ]
        session = await session_service.get_session("test", "u1", "s1")

        assert events[-1].content.parts[0].text == "async override"
        assert events[-1].actions.state_delta == {"result": "async override"}
        assert session.state["result"] == "async override"

    @pytest.mark.asyncio
    async def test_before_model_callback_override(self, session_service):
        """before_model_callback returning a response skips the model call."""
        # Set response that should NOT be used
        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[Part(text="from model")]))
        ])

        def before_model(ctx, request):
            return LlmResponse(
                content=Content(role="model", parts=[Part(text="intercepted")])
            )

        agent = LlmAgent(
            name="bot", model="mock-v1", before_model_callback=before_model
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = []
        async for event in runner.run(user_id="u1", session_id="s1", message="Hi"):
            events.append(event)

        non_partial = [e for e in events if not e.partial]
        assert non_partial[0].content.parts[0].text == "intercepted"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("include_contents", ["default", "current_turn"])
    async def test_model_request_and_callback_context_do_not_alias_runtime(
        self,
        session_service,
        include_contents,
    ):
        observed = {}

        def before_model(callback_ctx, request):
            observed["ctx"] = callback_ctx
            observed["request"] = request
            callback_ctx.session.state["accepted"] = include_contents
            with pytest.raises(AttributeError):
                callback_ctx.branch = "callback.branch"
            with pytest.raises(AttributeError):
                callback_ctx.session.title = "rewritten title"
            with pytest.raises(AttributeError):
                callback_ctx.session.events[0].author = "rewritten"
            with pytest.raises(TypeError):
                callback_ctx.run_config.context["nested"]["value"] = "rewritten"
            with pytest.raises(AttributeError):
                callback_ctx.agent.name = "rewritten-agent"

            request.contents[0].role = "rewritten-role"
            request.contents[0].parts[0].text = "rewritten text"
            request.config.temperature = 1.9
            request.config.stop_sequences.append("MUTATED")
            return LlmResponse(
                content=Content(role="model", parts=[Part(text="isolated")])
            )

        generate_config = GenerateContentConfig(
            temperature=0.2,
            stop_sequences=["END"],
        )
        run_config = RunConfig(
            context={"nested": {"value": "original"}},
        )
        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            include_contents=include_contents,
            generate_content_config=generate_config,
            before_model_callback=before_model,
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id=f"request-isolation-{include_contents}",
                message="original message",
                run_config=run_config,
            )
        ]

        session = await session_service.get_session(
            "test",
            "u1",
            f"request-isolation-{include_contents}",
        )
        assert observed["ctx"].session is not session
        assert events[-1].author == "bot"
        assert events[-1].branch is None
        assert events[-1].content.parts[0].text == "isolated"
        assert session.state["accepted"] == include_contents
        assert session.title == "original message"
        assert session.events[0].author == "user"
        assert session.events[0].content.role == "user"
        assert session.events[0].content.parts[0].text == "original message"
        assert run_config.context == {"nested": {"value": "original"}}
        assert agent.name == "bot"
        assert agent.generate_content_config.temperature == 0.2
        assert agent.generate_content_config.stop_sequences == ["END"]

    @pytest.mark.asyncio
    async def test_after_model_callback_modify(self, session_service):
        """after_model_callback can modify the model response."""
        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[Part(text="original")]))
        ])

        def after_model(ctx, response):
            return LlmResponse(
                content=Content(role="model", parts=[Part(text="modified")])
            )

        agent = LlmAgent(
            name="bot", model="mock-v1", after_model_callback=after_model
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = []
        async for event in runner.run(user_id="u1", session_id="s1", message="Hi"):
            events.append(event)

        non_partial = [e for e in events if not e.partial]
        assert non_partial[0].content.parts[0].text == "modified"

    @pytest.mark.asyncio
    async def test_before_model_callback_tool_call_uses_normal_tool_flow(
        self,
        session_service,
    ):
        callback_calls = 0

        def double(value: int) -> dict:
            return {"value": value * 2}

        def before_model(ctx, request):
            nonlocal callback_calls
            callback_calls += 1
            if callback_calls == 1:
                return LlmResponse(
                    content=Content(
                        role="model",
                        parts=[Part(function_call=FunctionCall(
                            name="double",
                            args={"value": 4},
                            id="before-call",
                        ))],
                    )
                )
            return None

        MockLlm.set_responses([
            LlmResponse(
                content=Content(role="model", parts=[Part(text="finished")])
            )
        ])
        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            tools=[double],
            before_model_callback=before_model,
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="before-tool",
                message="run",
            )
        ]

        tool_event = next(event for event in events if event.get_function_responses())
        assert tool_event.get_function_responses()[0].response == {"value": 8}
        assert events[-1].content.parts[0].text == "finished"
        assert callback_calls == 2
        assert MockLlm._responses == []

    @pytest.mark.asyncio
    async def test_after_model_callback_tool_call_uses_normal_tool_flow(
        self,
        session_service,
    ):
        callback_calls = 0

        def identify(value: str) -> dict:
            return {"value": value}

        def after_model(ctx, response):
            nonlocal callback_calls
            callback_calls += 1
            if callback_calls == 1:
                return LlmResponse(
                    content=Content(
                        role="model",
                        parts=[Part(function_call=FunctionCall(
                            name="identify",
                            args={"value": "callback"},
                            id="after-call",
                        ))],
                    )
                )
            return None

        MockLlm.set_responses([
            LlmResponse(
                content=Content(role="model", parts=[Part(text="replace me")])
            ),
            LlmResponse(
                content=Content(role="model", parts=[Part(text="finished")])
            ),
        ])
        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            tools=[identify],
            after_model_callback=after_model,
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="after-tool",
                message="run",
            )
        ]

        tool_event = next(event for event in events if event.get_function_responses())
        assert tool_event.get_function_responses()[0].response == {
            "value": "callback"
        }
        assert events[-1].content.parts[0].text == "finished"
        assert callback_calls == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("stage", "session_id"),
        [
            ("before", "before-error"),
            ("after", "after-error"),
        ],
    )
    async def test_model_callback_structured_error_is_preserved(
        self,
        session_service,
        stage,
        session_id,
    ):
        def callback(ctx, value):
            return LlmResponse(
                error_code="POLICY_BLOCK",
                error_message="Request rejected",
                error_details={"policy": "test"},
            )

        MockLlm.set_responses([
            LlmResponse(
                content=Content(role="model", parts=[Part(text="provider")])
            )
        ])
        kwargs = (
            {"before_model_callback": callback}
            if stage == "before"
            else {"after_model_callback": callback}
        )
        agent = LlmAgent(name="bot", model="mock-v1", **kwargs)
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id=session_id,
                message="run",
            )
        ]

        assert events[-1].error_code == "POLICY_BLOCK"
        assert events[-1].error_message == "Request rejected"
        assert events[-1].error_details == {"policy": "test"}
        expected_remaining = 1 if stage == "before" else 0
        assert len(MockLlm._responses) == expected_remaining

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("stage", "partial", "reason"),
        [
            ("before", True, "partial_response"),
            ("after", False, "empty_response"),
        ],
    )
    async def test_invalid_model_callback_response_is_explicit_error(
        self,
        session_service,
        stage,
        partial,
        reason,
    ):
        def callback(ctx, value):
            ctx.session.state["invalid_callback_write"] = stage
            return LlmResponse(
                partial=partial,
                content=(
                    Content(role="model", parts=[Part(text="partial")])
                    if partial
                    else None
                ),
            )

        MockLlm.set_responses([
            LlmResponse(
                content=Content(role="model", parts=[Part(text="provider")])
            )
        ])
        kwargs = (
            {"before_model_callback": callback}
            if stage == "before"
            else {"after_model_callback": callback}
        )
        agent = LlmAgent(name="bot", model="mock-v1", **kwargs)
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id=f"invalid-{stage}",
                message="run",
            )
        ]

        assert events[-1].error_code == "INVALID_CALLBACK_RESPONSE"
        assert events[-1].error_details == {
            "callback_stage": f"{stage}_model_callback",
            "reason": reason,
        }
        session = await session_service.get_session(
            "test",
            "u1",
            f"invalid-{stage}",
        )
        assert "invalid_callback_write" not in session.state

    @pytest.mark.asyncio
    async def test_before_model_short_circuit_does_not_run_after_callback(
        self,
        session_service,
    ):
        after_calls = 0

        def before_model(ctx, request):
            return LlmResponse(
                content=Content(role="model", parts=[Part(text="short")])
            )

        def after_model(ctx, response):
            nonlocal after_calls
            after_calls += 1
            return None

        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            before_model_callback=before_model,
            after_model_callback=after_model,
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="short-circuit",
                message="run",
            )
        ]

        assert events[-1].content.parts[0].text == "short"
        assert after_calls == 0

    @pytest.mark.asyncio
    async def test_model_callback_wrong_return_type_is_rejected(
        self,
        session_service,
    ):
        def before_model(ctx, request):
            ctx.session.state["invalid_callback_write"] = True
            return {"text": "not an LlmResponse"}

        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            before_model_callback=before_model,
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        with pytest.raises(
            TypeError,
            match="before_model_callback must return LlmResponse or None",
        ):
            async for _ in runner.run(
                user_id="u1",
                session_id="bad-callback-type",
                message="run",
            ):
                pass

        session = await session_service.get_session(
            "test",
            "u1",
            "bad-callback-type",
        )
        assert "invalid_callback_write" not in session.state
        assert not session.state.has_delta

    @pytest.mark.asyncio
    async def test_successful_model_callback_state_has_cancellation_boundary(
        self,
        session_service,
    ):
        provider_started = asyncio.Event()

        class BlockingLlm(BaseLlm):
            @classmethod
            def supported_models(cls):
                return [r"blocking-.*"]

            async def generate_content_async(self, llm_request, *, stream=False):
                provider_started.set()
                await asyncio.Event().wait()
                yield LlmResponse()  # pragma: no cover

        def before_model(ctx, request):
            ctx.session.state["callback_checkpoint"] = "committed"
            return None

        ModelRegistry.register(r"blocking-.*", BlockingLlm)
        agent = LlmAgent(
            name="bot",
            model="blocking-v1",
            before_model_callback=before_model,
        )
        runner = Runner(
            agent=agent,
            app_name="test",
            session_service=session_service,
        )

        async def consume():
            return [
                event
                async for event in runner.run(
                    user_id="u1",
                    session_id="callback-cancel-boundary",
                    message="run",
                )
            ]

        task = asyncio.create_task(consume())
        await asyncio.wait_for(provider_started.wait(), timeout=1)

        session = await session_service.get_session(
            "test",
            "u1",
            "callback-cancel-boundary",
        )
        state_events = [
            event
            for event in session.events
            if event.internal
            and event.actions.state_delta.get("callback_checkpoint")
            == "committed"
        ]
        assert len(state_events) == 1
        assert state_events[0].invocation_id
        assert not session.state.has_delta

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert session.state["callback_checkpoint"] == "committed"
        assert not session.state.has_delta

    @pytest.mark.asyncio
    async def test_model_error_callback_recovers_partial_stream_through_normal_flow(
        self,
        session_service,
    ):
        provider_calls = 0

        class FailingStreamLlm(BaseLlm):
            @classmethod
            def supported_models(cls):
                return [r"recovering-provider"]

            async def generate_content_async(self, llm_request, *, stream=False):
                nonlocal provider_calls
                provider_calls += 1
                assert stream is True
                yield LlmResponse(
                    content=Content(
                        role="model",
                        parts=[Part(text="partial")],
                    ),
                    partial=True,
                )
                raise RuntimeError("provider-token=must-not-enter-events")

        class RecordingBus:
            def __init__(self):
                self.events = []

            async def publish(self, event):
                self.events.append(event)

        callback_inputs = {}

        def on_model_error(ctx, request, error):
            callback_inputs.update({"request": request, "error": error})
            ctx.session.state["provider_recovered"] = True
            return LlmResponse(
                content=Content(role="model", parts=[Part(text="recovered")])
            )

        def after_model(ctx, response):
            assert response.content.parts[0].text == "recovered"
            return LlmResponse(
                content=Content(role="model", parts=[Part(text="postprocessed")])
            )

        ModelRegistry.register(r"recovering-provider", FailingStreamLlm)
        bus = RecordingBus()
        agent = LlmAgent(
            name="bot",
            model="recovering-provider",
            on_model_error_callback=on_model_error,
            after_model_callback=after_model,
        )
        runner = Runner(
            agent=agent,
            app_name="test",
            session_service=session_service,
            bus=bus,
        )

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="model-recovery",
                message="run",
                run_config=RunConfig(streaming=True),
            )
        ]

        assert [event.content.parts[0].text for event in events] == [
            "partial",
            "postprocessed",
        ]
        assert provider_calls == 1
        assert callback_inputs["request"].model == "recovering-provider"
        assert isinstance(callback_inputs["error"], RuntimeError)
        session = await session_service.get_session(
            "test",
            "u1",
            "model-recovery",
        )
        assert session.state["provider_recovered"] is True
        model_error = next(event for event in bus.events if event.type == "llm.error")
        assert model_error.data == {
            "error": "MODEL_EXCEPTION",
            "error_kind": "RuntimeError",
            "request_may_have_started": True,
        }
        assert "must-not-enter-events" not in json.dumps(model_error.data)

    @pytest.mark.asyncio
    async def test_noop_model_error_callback_reraises_and_rolls_back(
        self,
        session_service,
    ):
        provider_calls = 0

        class FailingLlm(BaseLlm):
            @classmethod
            def supported_models(cls):
                return [r"failing-provider"]

            async def generate_content_async(self, llm_request, *, stream=False):
                nonlocal provider_calls
                provider_calls += 1
                raise RuntimeError("original provider failure")
                yield  # pragma: no cover

        observed = {}

        def on_model_error(ctx, request, error):
            observed["ctx"] = ctx
            observed["error"] = error
            ctx.session.state["must_rollback"] = True
            ctx.end_invocation = True
            return None

        ModelRegistry.register(r"failing-provider", FailingLlm)
        agent = LlmAgent(
            name="bot",
            model="failing-provider",
            on_model_error_callback=on_model_error,
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        with pytest.raises(RuntimeError, match="original provider failure"):
            async for _ in runner.run(
                user_id="u1",
                session_id="model-noop",
                message="run",
            ):
                pass

        assert provider_calls == 1
        assert isinstance(observed["error"], RuntimeError)
        # The callback owns an isolated view; its local control write is
        # discarded when it declines recovery.
        assert observed["ctx"].end_invocation is True
        session = await session_service.get_session("test", "u1", "model-noop")
        assert "must_rollback" not in session.state
        assert not session.state.has_delta

    @pytest.mark.asyncio
    async def test_invalid_model_error_recovery_is_explicit_and_rolls_back(
        self,
        session_service,
    ):
        class FailingLlm(BaseLlm):
            @classmethod
            def supported_models(cls):
                return [r"invalid-recovery-provider"]

            async def generate_content_async(self, llm_request, *, stream=False):
                raise ValueError("provider failed")
                yield  # pragma: no cover

        def on_model_error(ctx, request, error):
            ctx.session.state["invalid_recovery_write"] = True
            return LlmResponse(
                content=Content(role="model", parts=[Part(text="partial")]),
                partial=True,
            )

        ModelRegistry.register(r"invalid-recovery-provider", FailingLlm)
        agent = LlmAgent(
            name="bot",
            model="invalid-recovery-provider",
            on_model_error_callback=on_model_error,
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="invalid-model-recovery",
                message="run",
            )
        ]

        assert events[-1].error_code == "INVALID_CALLBACK_RESPONSE"
        assert events[-1].error_details == {
            "callback_stage": "on_model_error_callback",
            "reason": "partial_response",
        }
        session = await session_service.get_session(
            "test",
            "u1",
            "invalid-model-recovery",
        )
        assert "invalid_recovery_write" not in session.state

    @pytest.mark.asyncio
    async def test_model_error_callback_does_not_intercept_cancellation(
        self,
        session_service,
    ):
        provider_started = asyncio.Event()
        callback_calls = 0

        class BlockingLlm(BaseLlm):
            @classmethod
            def supported_models(cls):
                return [r"cancelled-provider"]

            async def generate_content_async(self, llm_request, *, stream=False):
                provider_started.set()
                await asyncio.Event().wait()
                yield LlmResponse()  # pragma: no cover

        def on_model_error(ctx, request, error):
            nonlocal callback_calls
            callback_calls += 1
            return None

        ModelRegistry.register(r"cancelled-provider", BlockingLlm)
        agent = LlmAgent(
            name="bot",
            model="cancelled-provider",
            on_model_error_callback=on_model_error,
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        async def consume():
            return [
                event
                async for event in runner.run(
                    user_id="u1",
                    session_id="cancelled-model",
                    message="run",
                )
            ]

        task = asyncio.create_task(consume())
        await asyncio.wait_for(provider_started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert callback_calls == 0

    @pytest.mark.asyncio
    async def test_model_error_callback_does_not_override_framework_timeout(
        self,
        session_service,
    ):
        callback_calls = 0

        class BlockingLlm(BaseLlm):
            @classmethod
            def supported_models(cls):
                return [r"timeout-provider"]

            async def generate_content_async(self, llm_request, *, stream=False):
                await asyncio.Event().wait()
                yield LlmResponse()  # pragma: no cover

        def on_model_error(ctx, request, error):
            nonlocal callback_calls
            callback_calls += 1
            return LlmResponse(
                content=Content(role="model", parts=[Part(text="wrong recovery")])
            )

        ModelRegistry.register(r"timeout-provider", BlockingLlm)
        agent = LlmAgent(
            name="bot",
            model="timeout-provider",
            on_model_error_callback=on_model_error,
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="timed-out-model",
                message="run",
                run_config=RunConfig(llm_timeout=0.01),
            )
        ]

        assert events[-1].error_code == "TIMEOUT"
        assert callback_calls == 0

    @pytest.mark.asyncio
    async def test_before_tool_callback_skip(self, session_service):
        """before_tool_callback returning a dict skips tool execution."""
        MockLlm.set_responses([
            LlmResponse(
                content=Content(
                    role="model",
                    parts=[Part(function_call=FunctionCall(name="my_tool", args={"x": 1}, id="c1"))],
                )
            ),
            LlmResponse(content=Content(role="model", parts=[Part(text="done")])),
        ])

        call_count = 0
        after_results = []

        def my_tool(x: int) -> int:
            """A tool."""
            nonlocal call_count
            call_count += 1
            return x * 2

        def before_tool(ctx, name, args):
            ctx.session.state["cache_hit"] = True
            return {"result": "cached_value"}

        def after_tool(ctx, name, result):
            after_results.append(result)
            ctx.session.state["cache_audited"] = True
            return {**result, "audited": True}

        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            tools=[my_tool],
            before_tool_callback=before_tool,
            after_tool_callback=after_tool,
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="s1",
                message="Go",
            )
        ]

        assert call_count == 0  # Tool was NOT actually called
        assert after_results == [{"result": "cached_value"}]
        response_event = next(
            event for event in events if event.get_function_responses()
        )
        assert response_event.get_function_responses()[0].response == {
            "result": "cached_value",
            "audited": True,
        }
        session = await session_service.get_session("test", "u1", "s1")
        assert session.state["cache_hit"] is True
        assert session.state["cache_audited"] is True

    @pytest.mark.asyncio
    async def test_failed_after_tool_callback_rolls_back_tool_state(
        self,
        session_service,
    ):
        def stateful_tool(tool_context=None) -> dict:
            tool_context.state["tool_write"] = True
            tool_context.invocation_context.session.state["escape_write"] = True
            return {"ok": True}

        def after_tool(ctx, name, result):
            ctx.session.state["callback_write"] = True
            raise RuntimeError("after callback failed")

        MockLlm.set_responses([
            LlmResponse(
                content=Content(
                    role="model",
                    parts=[Part(function_call=FunctionCall(
                        name="stateful_tool",
                        args={},
                        id="stateful-call",
                    ))],
                )
            ),
            LlmResponse(
                content=Content(role="model", parts=[Part(text="finished")])
            ),
        ])
        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            tools=[stateful_tool],
            after_tool_callback=after_tool,
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="after-tool-failure",
                message="run",
            )
        ]

        response_event = next(
            event for event in events if event.get_function_responses()
        )
        response = response_event.get_function_responses()[0].response
        assert response["error"] == "RuntimeError"
        session = await session_service.get_session(
            "test",
            "u1",
            "after-tool-failure",
        )
        assert "tool_write" not in session.state
        assert "escape_write" not in session.state
        assert "callback_write" not in session.state

    @pytest.mark.asyncio
    async def test_parallel_tool_callbacks_cannot_mutate_live_session(
        self,
        session_service,
    ):
        callbacks_started = 0
        both_started = asyncio.Event()
        release_callbacks = asyncio.Event()

        def first_tool() -> dict:
            return {"tool": "first"}

        def second_tool() -> dict:
            return {"tool": "second"}

        async def before_tool(ctx, name, args):
            nonlocal callbacks_started
            ctx.session.state[f"callback:{name}"] = True
            callbacks_started += 1
            if callbacks_started == 2:
                both_started.set()
            await release_callbacks.wait()
            return None

        await session_service.create_session(
            "test",
            "u1",
            agent_name="bot",
            session_id="parallel-callbacks",
        )
        MockLlm.set_responses([
            LlmResponse(
                content=Content(
                    role="model",
                    parts=[
                        Part(function_call=FunctionCall(
                            name="first_tool",
                            args={},
                            id="first-call",
                        )),
                        Part(function_call=FunctionCall(
                            name="second_tool",
                            args={},
                            id="second-call",
                        )),
                    ],
                )
            ),
            LlmResponse(
                content=Content(role="model", parts=[Part(text="finished")])
            ),
        ])
        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            tools=[first_tool, second_tool],
            before_tool_callback=before_tool,
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        async def consume():
            return [
                event
                async for event in runner.run(
                    user_id="u1",
                    session_id="parallel-callbacks",
                    message="run",
                )
            ]

        task = asyncio.create_task(consume())
        await asyncio.wait_for(both_started.wait(), timeout=1)
        live_session = await session_service.get_session(
            "test",
            "u1",
            "parallel-callbacks",
        )
        assert "callback:first_tool" not in live_session.state
        assert "callback:second_tool" not in live_session.state

        release_callbacks.set()
        await task

        assert live_session.state["callback:first_tool"] is True
        assert live_session.state["callback:second_tool"] is True


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------


class TestErrorHandling:
    @pytest.mark.asyncio
    async def test_activity_stream_is_public_but_not_persisted(
        self,
        session_service,
    ):
        class ActivityLlm(BaseLlm):
            @classmethod
            def supported_models(cls):
                return [r"activity-.*"]

            async def generate_content_async(self, llm_request, *, stream=False):
                yield LlmResponse(
                    partial=True,
                    activity=ExecutionActivity(
                        kind="tool",
                        update_type="tool_call_update",
                    ),
                )
                yield LlmResponse(
                    content=Content(role="model", parts=[Part(text="done")]),
                )

        ModelRegistry.register(r"activity-.*", ActivityLlm)
        runner = Runner(
            agent=LlmAgent(name="bot", model="activity-v1"),
            app_name="test",
            session_service=session_service,
        )

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="s1",
                message="Hi",
                run_config=RunConfig(streaming=True),
            )
        ]

        assert events[0].partial is True
        assert events[0].content is None
        assert events[0].activity is not None
        assert events[0].activity.kind == "tool"
        assert events[-1].content.parts[0].text == "done"
        session = await session_service.get_session("test", "u1", "s1")
        assert all(event.activity is None for event in session.events)

    @pytest.mark.asyncio
    async def test_reasoning_stream_is_persisted_but_not_replayed_to_model(
        self,
        session_service,
    ):
        secret_reasoning = "provider-private-reasoning"
        observed_prompts: list[str] = []

        class ReasoningLlm(BaseLlm):
            @classmethod
            def supported_models(cls):
                return [r"reasoning-.*"]

            async def generate_content_async(self, llm_request, *, stream=False):
                observed_prompts.append(
                    "\n".join(
                        part.text or ""
                        for content in llm_request.contents
                        for part in content.parts
                    )
                )
                yield LlmResponse(
                    partial=True,
                    reasoning=ProviderReasoningDelta(
                        update_type="agent_thought_chunk",
                        sequence=0,
                        text=secret_reasoning,
                    ),
                )
                yield LlmResponse(
                    content=Content(role="model", parts=[Part(text="done")]),
                )

        ModelRegistry.register(r"reasoning-.*", ReasoningLlm)
        runner = Runner(
            agent=LlmAgent(name="bot", model="reasoning-v1"),
            app_name="test",
            session_service=session_service,
        )

        first = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="reasoning-session",
                message="first",
                run_config=RunConfig(streaming=True),
            )
        ]
        async for _ in runner.run(
            user_id="u1",
            session_id="reasoning-session",
            message="second",
            run_config=RunConfig(streaming=True),
        ):
            pass

        reasoning_event = next(event for event in first if event.reasoning)
        assert reasoning_event.partial is True
        assert reasoning_event.content is None
        assert reasoning_event.reasoning.text == secret_reasoning
        session = await session_service.get_session(
            "test", "u1", "reasoning-session"
        )
        persisted_reasoning = [event for event in session.events if event.reasoning]
        assert len(persisted_reasoning) == 2
        assert all(event.content is None for event in persisted_reasoning)
        assert all(
            event.reasoning.text == secret_reasoning
            for event in persisted_reasoning
        )
        assert secret_reasoning not in observed_prompts[-1]

    @pytest.mark.asyncio
    async def test_early_close_closes_model_response_stream(
        self,
        session_service,
    ):
        stream_closed = asyncio.Event()

        class CleanupLlm(BaseLlm):
            @classmethod
            def supported_models(cls):
                return [r"cleanup-.*"]

            async def generate_content_async(self, llm_request, *, stream=False):
                try:
                    yield LlmResponse(
                        content=Content(
                            role="model",
                            parts=[Part(text="partial")],
                        ),
                        partial=True,
                    )
                    await asyncio.Event().wait()
                finally:
                    stream_closed.set()

        ModelRegistry.register(r"cleanup-.*", CleanupLlm)
        agent = LlmAgent(name="bot", model="cleanup-v1")
        runner = Runner(agent=agent, app_name="test", session_service=session_service)
        run = runner.run(
            user_id="u1",
            session_id="s1",
            message="Hi",
            run_config=RunConfig(streaming=True),
        )

        first = await anext(run)
        assert first.partial is True
        await run.aclose()

        assert stream_closed.is_set()

    @pytest.mark.asyncio
    async def test_partial_only_stream_ends_with_explicit_error(
        self,
        session_service,
    ):
        MockLlm.set_responses([
            LlmResponse(
                content=Content(role="model", parts=[Part(text="truncated")]),
                partial=True,
            )
        ])
        agent = LlmAgent(name="bot", model="mock-v1")
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="s1",
                message="Hi",
                run_config=RunConfig(streaming=True),
            )
        ]

        assert events[0].partial is True
        assert events[-1].partial is False
        assert events[-1].error_code == "INCOMPLETE_STREAM"
        session = await session_service.get_session("test", "u1", "s1")
        assert session.events[-1].error_code == "INCOMPLETE_STREAM"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("model", "streaming", "reason", "response_type"),
        [
            (
                "contract-multiple",
                True,
                "multiple_final_responses",
                None,
            ),
            (
                "contract-after-final",
                True,
                "partial_after_final",
                None,
            ),
            (
                "contract-non-stream-partial",
                False,
                "partial_in_non_streaming_mode",
                None,
            ),
            (
                "contract-wrong-type",
                False,
                "invalid_response_type",
                "dict",
            ),
        ],
    )
    async def test_invalid_provider_response_contract_is_persisted(
        self,
        session_service,
        model,
        streaming,
        reason,
        response_type,
    ):
        class ContractLlm(BaseLlm):
            @classmethod
            def supported_models(cls):
                return [r"contract-.*"]

            async def generate_content_async(self, llm_request, *, stream=False):
                final = LlmResponse(
                    content=Content(role="model", parts=[Part(text="final")]),
                )
                if self.model.endswith("multiple"):
                    yield final
                    yield final.model_copy(deep=True)
                elif self.model.endswith("after-final"):
                    yield final
                    yield LlmResponse(
                        content=Content(
                            role="model",
                            parts=[Part(text="late")],
                        ),
                        partial=True,
                    )
                elif self.model.endswith("non-stream-partial"):
                    yield LlmResponse(
                        content=Content(
                            role="model",
                            parts=[Part(text="unexpected")],
                        ),
                        partial=True,
                    )
                else:
                    yield {"not": "an LlmResponse"}

        ModelRegistry.register(r"contract-.*", ContractLlm)
        agent = LlmAgent(name="bot", model=model)
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id=model,
                message="run",
                run_config=RunConfig(streaming=streaming),
            )
        ]

        expected_details = {"reason": reason, "streaming": streaming}
        if response_type is not None:
            expected_details["response_type"] = response_type
        assert events[-1].error_code == "INVALID_MODEL_RESPONSE"
        assert events[-1].error_details == expected_details
        session = await session_service.get_session("test", "u1", model)
        assert session.events[-1].error_code == "INVALID_MODEL_RESPONSE"

    @pytest.mark.asyncio
    async def test_model_error_response(self, session_service):
        MockLlm.set_responses([
            LlmResponse(
                error_code="RATE_LIMIT",
                error_message="Too many requests",
                error_details={"retry_after_seconds": 30},
            )
        ])

        agent = LlmAgent(name="bot", model="mock-v1")
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = []
        async for event in runner.run(user_id="u1", session_id="s1", message="Hi"):
            events.append(event)

        error_events = [e for e in events if e.error_code]
        assert len(error_events) == 1
        assert error_events[0].error_code == "RATE_LIMIT"
        assert error_events[0].error_details == {"retry_after_seconds": 30}

        session = await session_service.get_session("test", "u1", "s1")
        persisted = [event for event in session.events if event.error_code]
        assert persisted[-1].error_details == {"retry_after_seconds": 30}

    @pytest.mark.asyncio
    async def test_request_carries_agent_identity(self, session_service):
        captured = {}

        def before_model(_ctx, request):
            captured.update(request.metadata)
            return LlmResponse(
                content=Content(role="model", parts=[Part(text="ok")])
            )

        agent = LlmAgent(
            name="agent-a",
            model="mock-v1",
            before_model_callback=before_model,
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        async for _ in runner.run(user_id="u1", session_id="s1", message="Hi"):
            pass

        assert captured["agent_name"] == "agent-a"
        assert captured["user_id"] == "u1"
        assert captured["session_id"] == "s1"

    @pytest.mark.asyncio
    async def test_max_llm_calls_exceeded(self, session_service):
        """Verify the agent stops after max_llm_calls."""
        # Keep returning tool calls to force loop
        def make_tool_response():
            return LlmResponse(
                content=Content(
                    role="model",
                    parts=[Part(function_call=FunctionCall(name="echo", args={"msg": "x"}, id="c"))],
                )
            )

        # Set more responses than max_llm_calls
        MockLlm.set_responses([make_tool_response() for _ in range(10)])

        def echo(msg: str) -> str:
            """Echo."""
            return msg

        agent = LlmAgent(name="bot", model="mock-v1", tools=[echo])
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = []
        with pytest.raises(RuntimeError, match="Exceeded max LLM calls"):
            async for event in runner.run(
                user_id="u1",
                session_id="s1",
                message="Go",
                run_config=RunConfig(max_llm_calls=3),
            ):
                events.append(event)

    @pytest.mark.asyncio
    async def test_before_callback_only_tool_loop_uses_shared_cycle_budget(
        self,
        session_service,
    ):
        tool_calls = 0

        def echo(msg: str) -> str:
            nonlocal tool_calls
            tool_calls += 1
            return msg

        def before_model(ctx, request):
            return LlmResponse(
                content=Content(
                    role="model",
                    parts=[Part(function_call=FunctionCall(
                        name="echo",
                        args={"msg": "again"},
                        id=f"callback-{tool_calls}",
                    ))],
                )
            )

        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            tools=[echo],
            before_model_callback=before_model,
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        with pytest.raises(RuntimeError, match="Exceeded max LLM calls"):
            async for _ in runner.run(
                user_id="u1",
                session_id="callback-loop",
                message="run",
                run_config=RunConfig(max_llm_calls=3),
            ):
                pass

        assert tool_calls == 3


# ---------------------------------------------------------------------------
# Sliding window — max_history_events
# ---------------------------------------------------------------------------


class TestSlidingWindow:
    """Verify the history target retains complete, visible user turns."""

    @pytest.mark.asyncio
    async def test_old_events_dropped(self, session_service):
        """Only the most recent max_history_events events appear in the prompt."""
        # Pre-populate a session with many events
        session = await session_service.create_session(
            "test", "u1", agent_name="bot", session_id="sw1",
        )
        for i in range(20):
            role = "user" if i % 2 == 0 else "model"
            session.events.append(Event(
                author="user" if role == "user" else "bot",
                invocation_id="inv",
                content=Content(role=role, parts=[Part(text=f"msg-{i}")]),
            ))

        assert len(session.events) == 20

        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[Part(text="ok")]))
        ])

        agent = LlmAgent(name="bot", model="mock-v1")
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        # Run with max_history_events=6: should only see last 6 of the 20
        # pre-existing events + 1 new user event = 7 total events in session,
        # but sliding window picks last 6 from the 21 total.
        async for _ in runner.run(
            user_id="u1", session_id="sw1", message="latest",
            run_config=RunConfig(max_history_events=6),
        ):
            pass

        # Session should have 21 events total (20 pre + 1 new user + 1 agent response = 22)
        session = await session_service.get_session("test", "u1", "sw1")
        assert len(session.events) == 22  # all events are preserved in session

    @pytest.mark.asyncio
    async def test_sliding_window_disabled(self, session_service):
        """max_history_events=0 means no limit."""
        session = await session_service.create_session(
            "test", "u1", agent_name="bot", session_id="sw2",
        )
        for i in range(10):
            session.events.append(Event(
                author="user",
                invocation_id="inv",
                content=Content(role="user", parts=[Part(text=f"msg-{i}")]),
            ))

        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[Part(text="ok")]))
        ])

        agent = LlmAgent(name="bot", model="mock-v1")
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        # max_history_events=0 disables the limit
        async for _ in runner.run(
            user_id="u1", session_id="sw2", message="go",
            run_config=RunConfig(max_history_events=0),
        ):
            pass

        # All events should be present (no truncation)
        session = await session_service.get_session("test", "u1", "sw2")
        assert len(session.events) == 12  # 10 pre + 1 user + 1 agent

    @pytest.mark.asyncio
    async def test_default_max_history(self):
        """Default max_history_events is 100."""
        config = RunConfig()
        assert config.max_history_events == 100

    def test_token_window_keeps_a_contiguous_suffix_of_complete_turns(self):
        events = [
            Event(
                author="user",
                content=Content(role="user", parts=[Part(text="old request")]),
            ),
            Event(
                author="bot",
                content=Content(role="model", parts=[Part(text="old response")]),
            ),
            Event(
                author="user",
                content=Content(role="user", parts=[Part(text="latest request")]),
            ),
            Event(
                author="bot",
                content=Content(role="model", parts=[Part(text="latest response")]),
            ),
        ]
        agent = LlmAgent(name="bot", model="mock-v1")
        latest_tokens = sum(agent._estimate_event_tokens(event) for event in events[2:])
        ctx = InvocationContext(
            session=Session(app_name="test", user_id="u1", events=events),
            agent=agent,
            run_config=RunConfig(
                max_history_events=0,
                max_history_tokens=latest_tokens,
            ),
        )
        projection: dict[str, int] = {}

        contents = agent._build_contents(ctx, projection_metadata=projection)

        assert [part.text for content in contents for part in content.parts] == [
            "latest request",
            "latest response",
        ]
        assert projection["omitted_events"] == 2
        assert projection["estimated_input_tokens"] <= latest_tokens
        assert len(ctx.session.events) == 4

    def test_oversized_current_tool_turn_raises_without_mutating_history(self):
        events = [
            Event(
                author="user",
                content=Content(role="user", parts=[Part(text="current")]),
            ),
            Event(
                author="bot",
                content=Content(
                    role="model",
                    parts=[Part(function_call=FunctionCall(name="lookup", id="call"))],
                ),
            ),
            Event(
                author="bot",
                content=Content(
                    role="user",
                    parts=[
                        Part(
                            function_response=FunctionResponse(
                                name="lookup",
                                response={"value": "x" * 2_000},
                                id="call",
                            )
                        )
                    ],
                ),
            ),
        ]
        agent = LlmAgent(name="bot", model="mock-v1")
        ctx = InvocationContext(
            session=Session(app_name="test", user_id="u1", events=events),
            agent=agent,
            run_config=RunConfig(max_history_tokens=100),
        )

        with pytest.raises(HistoryTokenBudgetExceededError) as exc_info:
            agent._build_contents(ctx)

        assert exc_info.value.component == "current_turn"
        assert len(ctx.session.events) == 3
        assert ctx.session.events[2].content.parts[0].function_response.response == {
            "value": "x" * 2_000
        }

    @pytest.mark.asyncio
    async def test_fixed_prompt_components_share_the_token_budget(self):
        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            instruction="x" * 300,
            include_contents="none",
        )
        ctx = InvocationContext(
            session=Session(app_name="test", user_id="u1"),
            agent=agent,
            run_config=RunConfig(max_history_tokens=10),
        )

        with pytest.raises(HistoryTokenBudgetExceededError) as exc_info:
            await agent._build_request(ctx)

        assert exc_info.value.component == "fixed_input"

    def test_broken_custom_estimator_falls_back_to_a_bounded_projection(self):
        class BrokenEstimator:
            def estimate_text(self, text, *, model):
                raise RuntimeError("unavailable")

            def estimate_json(self, value, *, model):
                raise RuntimeError("unavailable")

        events = [
            Event(
                author="user",
                content=Content(role="user", parts=[Part(text="old" * 100)]),
            ),
            Event(
                author="user",
                content=Content(role="user", parts=[Part(text="latest")]),
            ),
        ]
        agent = LlmAgent(name="bot", model="mock-v1")
        agent._history_token_estimator = BrokenEstimator()
        latest_tokens = agent._estimate_event_tokens(events[-1])
        ctx = InvocationContext(
            session=Session(app_name="test", user_id="u1", events=events),
            agent=agent,
            run_config=RunConfig(
                max_history_events=0,
                max_history_tokens=latest_tokens,
            ),
        )

        contents = agent._build_contents(ctx)

        assert [part.text for content in contents for part in content.parts] == [
            "latest"
        ]

    @pytest.mark.parametrize("event_count", [1_000, 10_000, 25_000])
    def test_large_history_projection_stays_within_configured_token_budget(
        self,
        event_count,
    ):
        event = Event(
            author="user",
            content=Content(role="user", parts=[Part(text="bounded history")]),
        )
        events = [event] * event_count
        agent = LlmAgent(name="bot", model="mock-v1")
        event_tokens = agent._estimate_event_tokens(event)
        ctx = InvocationContext(
            session=Session(app_name="test", user_id="u1", events=events),
            agent=agent,
            run_config=RunConfig(
                max_history_events=0,
                max_history_tokens=event_tokens * 4,
            ),
        )
        projection: dict[str, int] = {}

        contents = agent._build_contents(ctx, projection_metadata=projection)

        assert len(contents) == 4
        assert projection["visible_events"] == event_count
        assert projection["included_events"] == 4
        assert projection["estimated_input_tokens"] <= event_tokens * 4
        assert len(ctx.session.events) == event_count

    def test_history_projection_peak_memory_tracks_window_not_ledger_size(self):
        event = Event(
            author="user",
            content=Content(role="user", parts=[Part(text="bounded history")]),
        )
        agent = LlmAgent(name="bot", model="mock-v1")
        event_tokens = agent._estimate_event_tokens(event)

        def projection_peak(event_count: int) -> int:
            ctx = InvocationContext(
                session=Session(
                    app_name="test",
                    user_id="u1",
                    events=[event] * event_count,
                ),
                agent=agent,
                run_config=RunConfig(
                    max_history_events=0,
                    max_history_tokens=event_tokens * 4,
                ),
            )
            tracemalloc.start()
            try:
                contents = agent._build_contents(ctx)
                assert len(contents) == 4
                return tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()

        small_peak = projection_peak(1_000)
        large_peak = projection_peak(25_000)

        assert large_peak <= small_peak + 512_000

    def test_window_is_applied_after_visibility_filters(self):
        visible_old = Event(
            author="user",
            content=Content(role="user", parts=[Part(text="visible-old")]),
        )
        internal = [
            Event(
                author="child",
                internal=True,
                content=Content(role="model", parts=[Part(text=f"audit-{index}")]),
            )
            for index in range(10)
        ]
        empty = [
            Event(
                author="bot",
                content=Content(role="model", parts=[]),
            ),
            Event(
                author="bot",
                content=Content(role="model", parts=[Part(text="")]),
            ),
        ]
        other_branch = Event(
            author="other",
            branch="parallel.other",
            content=Content(role="model", parts=[Part(text="other-branch")]),
        )
        synthetic = Event(
            author="user",
            synthetic=True,
            content=Content(role="user", parts=[Part(text="host-resume")]),
        )
        session = Session(
            app_name="test",
            user_id="u1",
            events=[
                visible_old,
                *internal,
                *empty,
                other_branch,
                synthetic,
            ],
        )
        agent = LlmAgent(name="bot", model="mock-v1")
        ctx = InvocationContext(
            session=session,
            agent=agent,
            branch="parallel.active",
            run_config=RunConfig(max_history_events=2),
        )

        contents = agent._build_contents(ctx)

        assert [part.text for content in contents for part in content.parts] == [
            "visible-old",
            "host-resume",
        ]

    def test_window_drops_partial_older_tool_transaction(self):
        events = [
            Event(
                author="user",
                content=Content(role="user", parts=[Part(text="old request")]),
            ),
            Event(
                author="bot",
                content=Content(
                    role="model",
                    parts=[
                        Part(
                            function_call=FunctionCall(
                                name="lookup",
                                id="old-call",
                            )
                        )
                    ],
                ),
            ),
            Event(
                author="bot",
                content=Content(
                    role="user",
                    parts=[
                        Part(
                            function_response=FunctionResponse(
                                name="lookup",
                                response={"value": "old"},
                                id="old-call",
                            )
                        )
                    ],
                ),
            ),
            Event(
                author="user",
                content=Content(role="user", parts=[Part(text="latest")]),
            ),
        ]
        agent = LlmAgent(name="bot", model="mock-v1")
        ctx = InvocationContext(
            session=Session(app_name="test", user_id="u1", events=events),
            agent=agent,
            run_config=RunConfig(max_history_events=2),
        )

        contents = agent._build_contents(ctx)

        assert [part.text for content in contents for part in content.parts] == [
            "latest"
        ]
        assert not any(
            part.function_response
            for content in contents
            for part in content.parts
        )

    def test_window_expands_to_keep_complete_current_tool_turn(self):
        events = [
            Event(
                author="user",
                content=Content(role="user", parts=[Part(text="current")]),
            ),
        ]
        for call_id in ("call-1", "call-2"):
            events.extend([
                Event(
                    author="bot",
                    content=Content(
                        role="model",
                        parts=[
                            Part(
                                function_call=FunctionCall(
                                    name="lookup",
                                    id=call_id,
                                )
                            )
                        ],
                    ),
                ),
                Event(
                    author="bot",
                    content=Content(
                        role="user",
                        parts=[
                            Part(
                                function_response=FunctionResponse(
                                    name="lookup",
                                    response={"id": call_id},
                                    id=call_id,
                                )
                            )
                        ],
                    ),
                ),
            ])
        agent = LlmAgent(name="bot", model="mock-v1")
        ctx = InvocationContext(
            session=Session(app_name="test", user_id="u1", events=events),
            agent=agent,
            run_config=RunConfig(max_history_events=2),
        )

        contents = agent._build_contents(ctx)

        assert len(contents) == 5
        assert [
            part.function_call.id
            for content in contents
            for part in content.parts
            if part.function_call
        ] == ["call-1", "call-2"]
        assert [
            part.function_response.id
            for content in contents
            for part in content.parts
            if part.function_response
        ] == ["call-1", "call-2"]

    def test_nested_branch_sees_ancestors_but_not_siblings_or_descendants(self):
        def text_event(text, branch):
            return Event(
                author="bot",
                branch=branch,
                content=Content(role="model", parts=[Part(text=text)]),
            )

        events = [
            text_event("global", None),
            text_event("ancestor", "outer"),
            text_event("sibling", "outer.sibling"),
            text_event("current", "outer.inner"),
            text_event("descendant", "outer.inner.deep"),
        ]
        agent = LlmAgent(name="bot", model="mock-v1")
        ctx = InvocationContext(
            session=Session(app_name="test", user_id="u1", events=events),
            agent=agent,
            branch="outer.inner",
        )

        contents = agent._build_contents(ctx)

        assert [part.text for content in contents for part in content.parts] == [
            "global",
            "ancestor",
            "current",
        ]


# ---------------------------------------------------------------------------
# current_turn mode — ACP session memory optimization
# ---------------------------------------------------------------------------


class TestCurrentTurnMode:
    """Verify include_contents='current_turn' only sends the latest turn."""

    @pytest.mark.asyncio
    async def test_only_latest_user_message_sent(self, session_service):
        """Old conversation history is NOT included in the prompt."""
        # Pre-populate session with 10 old turns
        session = await session_service.create_session(
            "test", "u1", agent_name="bot", session_id="ct1",
        )
        for i in range(10):
            role = "user" if i % 2 == 0 else "model"
            session.events.append(Event(
                author="user" if role == "user" else "bot",
                invocation_id="old-inv",
                content=Content(role=role, parts=[Part(text=f"old-msg-{i}")]),
            ))

        # Capture what gets sent to the LLM
        captured_request: list[LlmRequest] = []
        orig_generate = MockLlm.generate_content_async

        async def spy_generate(self_llm, llm_request, *, stream=False):
            captured_request.append(llm_request)
            async for r in orig_generate(self_llm, llm_request, stream=stream):
                yield r

        MockLlm.generate_content_async = spy_generate

        try:
            MockLlm.set_responses([
                LlmResponse(content=Content(role="model", parts=[Part(text="ok")]))
            ])

            agent = LlmAgent(
                name="bot", model="mock-v1",
                include_contents="current_turn",
            )
            runner = Runner(agent=agent, app_name="test", session_service=session_service)

            async for _ in runner.run(
                user_id="u1", session_id="ct1", message="latest-only",
            ):
                pass

            # The LLM should have received only 1 content (the latest user message)
            assert len(captured_request) == 1
            contents = captured_request[0].contents
            assert len(contents) == 1
            assert contents[0].parts[0].text == "latest-only"

            # But session still has all events (10 old + 1 user + 1 agent = 12)
            session = await session_service.get_session("test", "u1", "ct1")
            assert len(session.events) == 12
        finally:
            MockLlm.generate_content_async = orig_generate

    @pytest.mark.asyncio
    async def test_current_turn_includes_tool_events(self, session_service):
        """Tool call/response events in the current turn ARE included."""
        # Pre-populate with old history
        session = await session_service.create_session(
            "test", "u1", agent_name="bot", session_id="ct2",
        )
        for i in range(4):
            session.events.append(Event(
                author="user",
                invocation_id="old",
                content=Content(role="user", parts=[Part(text=f"old-{i}")]),
            ))

        captured_requests: list[LlmRequest] = []
        orig_generate = MockLlm.generate_content_async

        async def spy_generate(self_llm, llm_request, *, stream=False):
            captured_requests.append(llm_request)
            async for r in orig_generate(self_llm, llm_request, stream=stream):
                yield r

        MockLlm.generate_content_async = spy_generate

        try:
            MockLlm.set_responses([
                # First: tool call
                LlmResponse(
                    content=Content(
                        role="model",
                        parts=[Part(function_call=FunctionCall(
                            name="echo", args={"msg": "hi"}, id="c1",
                        ))],
                    )
                ),
                # Second: final text (after tool result)
                LlmResponse(
                    content=Content(role="model", parts=[Part(text="done")])
                ),
            ])

            def echo(msg: str) -> str:
                """Echo."""
                return msg

            agent = LlmAgent(
                name="bot", model="mock-v1",
                include_contents="current_turn",
                tools=[echo],
            )
            runner = Runner(agent=agent, app_name="test", session_service=session_service)

            async for _ in runner.run(
                user_id="u1", session_id="ct2", message="call-tool",
            ):
                pass

            # First LLM call: only the user message
            assert len(captured_requests[0].contents) == 1
            assert captured_requests[0].contents[0].parts[0].text == "call-tool"

            # Second LLM call: user message + tool_call + tool_response
            # (all from the current turn, no old history)
            second_contents = captured_requests[1].contents
            assert len(second_contents) == 3  # user + tool_call + tool_response
            assert second_contents[0].parts[0].text == "call-tool"
            # No old messages should be present
            all_texts = []
            for c in second_contents:
                for p in c.parts:
                    if p.text:
                        all_texts.append(p.text)
            assert not any("old-" in t for t in all_texts)
        finally:
            MockLlm.generate_content_async = orig_generate

    def test_latest_user_event_is_selected_after_branch_filtering(self):
        events = [
            Event(
                author="user",
                branch="outer",
                content=Content(
                    role="user",
                    parts=[Part(text="ancestor request")],
                ),
            ),
            Event(
                author="bot",
                branch="outer",
                content=Content(
                    role="model",
                    parts=[Part(text="ancestor response")],
                ),
            ),
            Event(
                author="user",
                branch="outer.sibling",
                content=Content(
                    role="user",
                    parts=[Part(text="sibling request")],
                ),
            ),
        ]
        agent = LlmAgent(
            name="bot",
            model="mock-v1",
            include_contents="current_turn",
        )
        ctx = InvocationContext(
            session=Session(app_name="test", user_id="u1", events=events),
            agent=agent,
            branch="outer.inner",
        )

        contents = agent._build_current_turn_contents(ctx)

        assert [part.text for content in contents for part in content.parts] == [
            "ancestor request",
            "ancestor response",
        ]

    @pytest.mark.asyncio
    async def test_empty_session_current_turn(self, session_service):
        """current_turn mode works on a fresh session (no prior events)."""
        MockLlm.set_responses([
            LlmResponse(content=Content(role="model", parts=[Part(text="hi")]))
        ])

        agent = LlmAgent(
            name="bot", model="mock-v1",
            include_contents="current_turn",
        )
        runner = Runner(agent=agent, app_name="test", session_service=session_service)

        events = []
        async for event in runner.run(
            user_id="u1", session_id="ct3", message="hello",
        ):
            events.append(event)

        non_partial = [e for e in events if not e.partial]
        assert len(non_partial) == 1
        assert non_partial[0].content.parts[0].text == "hi"
