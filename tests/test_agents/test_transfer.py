"""Tests for Agent Transfer and AgentTool."""

import asyncio

import pytest

from soulbot.artifacts import InMemoryArtifactService
from soulbot.agents import Context, InvocationContext, LlmAgent, ParallelAgent, RunConfig
from soulbot.agents.base_agent import BaseAgent
from soulbot.events.event import Content, Event, FunctionCall, Part
from soulbot.models.base_llm import BaseLlm
from soulbot.models.llm_request import LlmResponse
from soulbot.models.registry import ModelRegistry
from soulbot.runners import Runner
from soulbot.sessions import InMemorySessionService, Session
from soulbot.tools import AgentTool, TransferToAgentTool


# ---------------------------------------------------------------------------
# Mock LLM
# ---------------------------------------------------------------------------


class MockLlm(BaseLlm):
    _responses: list[LlmResponse] = []
    _requests: list = []

    @classmethod
    def set_responses(cls, responses):
        cls._responses = list(responses)
        cls._requests = []

    @classmethod
    def supported_models(cls):
        return [r"mock-.*"]

    async def generate_content_async(self, llm_request, *, stream=False):
        type(self)._requests.append(llm_request)
        if self._responses:
            yield self._responses.pop(0)
        else:
            yield LlmResponse(content=Content(role="model", parts=[Part(text="default")]))


@pytest.fixture(autouse=True)
def setup_mock():
    ModelRegistry.reset()
    ModelRegistry.register(r"mock-.*", MockLlm)
    yield
    ModelRegistry.reset()


@pytest.fixture
def service():
    return InMemorySessionService()


# ---------------------------------------------------------------------------
# TransferToAgentTool
# ---------------------------------------------------------------------------


class TestTransferToAgentTool:
    def test_declaration(self):
        tool = TransferToAgentTool(
            [
                {"name": "billing", "description": "Handle billing"},
                {"name": "tech", "description": "Technical support"},
            ]
        )
        decl = tool.get_declaration()
        assert decl["name"] == "transfer_to_agent"
        assert "billing" in decl["parameters"]["properties"]["agent_name"]["enum"]
        assert "tech" in decl["parameters"]["properties"]["agent_name"]["enum"]
        assert tool.parallel_safe is False

    @pytest.mark.asyncio
    async def test_run_valid_transfer(self):
        from soulbot.agents.context import Context
        from soulbot.agents.invocation_context import InvocationContext
        from soulbot.agents.base_agent import BaseAgent

        class Stub(BaseAgent):
            async def _run_async_impl(self, ctx):
                yield Event(author=self.name)

        session = Session(app_name="test", user_id="u1")
        inv_ctx = InvocationContext(session=session, agent=Stub(name="root"))
        tool_ctx = Context(invocation_context=inv_ctx, agent_name="root")

        tool = TransferToAgentTool([{"name": "billing", "description": "billing"}])
        result = await tool.run_async(args={"agent_name": "billing"}, tool_context=tool_ctx)

        assert result["status"] == "transferring"
        assert tool_ctx.actions.transfer_to_agent == "billing"

    @pytest.mark.asyncio
    async def test_run_invalid_agent(self):
        from soulbot.agents.context import Context
        from soulbot.agents.invocation_context import InvocationContext
        from soulbot.agents.base_agent import BaseAgent

        class Stub(BaseAgent):
            async def _run_async_impl(self, ctx):
                yield Event(author=self.name)

        session = Session(app_name="test", user_id="u1")
        inv_ctx = InvocationContext(session=session, agent=Stub(name="root"))
        tool_ctx = Context(invocation_context=inv_ctx, agent_name="root")

        tool = TransferToAgentTool([{"name": "billing", "description": "billing"}])
        result = await tool.run_async(args={"agent_name": "unknown"}, tool_context=tool_ctx)

        assert "error" in result


# ---------------------------------------------------------------------------
# Agent Transfer end-to-end via LlmAgent
# ---------------------------------------------------------------------------


class TestAgentTransfer:
    @pytest.mark.asyncio
    async def test_auto_inject_transfer_tool(self):
        """LlmAgent with sub_agents should auto-inject TransferToAgentTool."""
        child = LlmAgent(name="child", model="mock-v1", description="Child agent")
        parent = LlmAgent(name="parent", model="mock-v1", sub_agents=[child])

        tools = parent._resolve_tools()
        transfer_tools = [t for t in tools if isinstance(t, TransferToAgentTool)]
        assert len(transfer_tools) == 1
        assert transfer_tools[0].agent_names[0]["name"] == "child"

    @pytest.mark.asyncio
    async def test_no_transfer_tool_without_sub_agents(self):
        """LlmAgent without sub_agents should NOT inject TransferToAgentTool."""
        agent = LlmAgent(name="solo", model="mock-v1")
        tools = agent._resolve_tools()
        assert not any(isinstance(t, TransferToAgentTool) for t in tools)

    def test_direct_transfer_target_names_must_be_unique(self):
        first = LlmAgent(name="worker", model="mock-v1")
        second = LlmAgent(name="worker", model="mock-v1")

        with pytest.raises(ValueError, match="direct sub-agent names must be unique"):
            LlmAgent(
                name="router",
                model="mock-v1",
                sub_agents=[first, second],
            )

        assert first.parent_agent is None
        assert second.parent_agent is None

    def test_auto_transfer_tool_name_is_reserved(self):
        def transfer_to_agent():
            return {"unexpected": True}

        child = LlmAgent(name="child", model="mock-v1")

        with pytest.raises(ValueError, match="is reserved"):
            LlmAgent(
                name="router",
                model="mock-v1",
                tools=[transfer_to_agent],
                sub_agents=[child],
            )

        assert child.parent_agent is None

    def test_transfer_tool_name_remains_available_without_sub_agents(self):
        def transfer_to_agent():
            return {"standalone": True}

        agent = LlmAgent(
            name="solo",
            model="mock-v1",
            tools=[transfer_to_agent],
        )

        assert [tool.name for tool in agent.tools] == ["transfer_to_agent"]

    @pytest.mark.asyncio
    async def test_transfer_end_to_end(self, service):
        """Full transfer: parent delegates to child via TransferToAgentTool."""
        # Parent: first calls transfer_to_agent, then child responds
        MockLlm.set_responses(
            [
                # Parent's response: call transfer_to_agent
                LlmResponse(
                    content=Content(
                        role="model",
                        parts=[
                            Part(
                                function_call=FunctionCall(
                                    name="transfer_to_agent",
                                    args={"agent_name": "specialist"},
                                    id="tc-1",
                                )
                            )
                        ],
                    )
                ),
                # Specialist's response (after transfer)
                LlmResponse(
                    content=Content(
                        role="model",
                        parts=[Part(text="I'm the specialist, here to help!")],
                    )
                ),
            ]
        )

        specialist = LlmAgent(
            name="specialist",
            model="mock-v1",
            description="Handles specialized queries",
        )
        router = LlmAgent(
            name="router",
            model="mock-v1",
            instruction="Route queries to the right specialist",
            sub_agents=[specialist],
        )
        runner = Runner(agent=router, app_name="test", session_service=service)

        events = []
        async for event in runner.run(
            user_id="u1", session_id="s1", message="I need specialist help"
        ):
            events.append(event)

        # Should have: transfer call event, transfer response event, specialist text
        non_partial = [e for e in events if not e.partial]
        assert any(
            e.content
            and e.content.parts
            and any(p.text and "specialist" in p.text for p in e.content.parts)
            for e in non_partial
        )

    @pytest.mark.asyncio
    async def test_transfer_resolves_declared_direct_child_identity(self, service):
        class ReplyAgent(BaseAgent):
            reply: str

            async def _run_async_impl(self, ctx):
                yield Event(
                    author=self.name,
                    content=Content(role="model", parts=[Part(text=self.reply)]),
                )

        nested = ReplyAgent(name="target", reply="nested target")
        container = ReplyAgent(
            name="container",
            reply="container",
            sub_agents=[nested],
        )
        direct = ReplyAgent(name="target", reply="declared direct target")
        router = LlmAgent(
            name="router",
            model="mock-v1",
            sub_agents=[container, direct],
        )
        MockLlm.set_responses([
            LlmResponse(
                content=Content(
                    role="model",
                    parts=[Part(function_call=FunctionCall(
                        name="transfer_to_agent",
                        args={"agent_name": "target"},
                        id="direct-target",
                    ))],
                )
            )
        ])
        runner = Runner(agent=router, app_name="test", session_service=service)

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="direct-target",
                message="route",
            )
        ]
        texts = [
            part.text
            for event in events
            if event.content
            for part in event.content.parts
            if part.text
        ]

        assert "declared direct target" in texts
        assert "nested target" not in texts

    @pytest.mark.asyncio
    async def test_invalid_custom_transfer_is_cleared_and_reported(self, service):
        async def request_invalid_transfer(tool_context):
            tool_context.actions.transfer_to_agent = "private-invalid-target"
            return {"requested": True}

        child = LlmAgent(name="child", model="mock-v1")
        router = LlmAgent(
            name="router",
            model="mock-v1",
            tools=[request_invalid_transfer],
            sub_agents=[child],
        )
        MockLlm.set_responses([
            LlmResponse(
                content=Content(
                    role="model",
                    parts=[Part(function_call=FunctionCall(
                        name="request_invalid_transfer",
                        id="invalid-target",
                    ))],
                )
            )
        ])
        runner = Runner(agent=router, app_name="test", session_service=service)

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="invalid-target",
                message="route",
            )
        ]
        errors = [
            event for event in events
            if event.error_code == "INVALID_AGENT_TRANSFER"
        ]

        assert len(errors) == 1
        assert errors[0].error_details == {
            "reason": "target_is_not_a_unique_owned_direct_sub_agent",
            "target_type": "str",
        }
        assert all(event.actions.transfer_to_agent is None for event in events)
        assert "private-invalid-target" not in errors[0].model_dump_json()


# ---------------------------------------------------------------------------
# AgentTool
# ---------------------------------------------------------------------------


class TestAgentTool:
    def test_declaration(self):
        from soulbot.agents.base_agent import BaseAgent

        class Stub(BaseAgent):
            async def _run_async_impl(self, ctx):
                yield Event(author=self.name)

        agent = Stub(name="helper", description="Helps with things")
        tool = AgentTool(agent)

        decl = tool.get_declaration()
        assert decl["name"] == "helper"
        assert "request" in decl["parameters"]["properties"]

    def test_skip_summarization_requires_boolean(self):
        class Stub(BaseAgent):
            async def _run_async_impl(self, ctx):
                yield Event(author=self.name)

        with pytest.raises(TypeError, match="must be a boolean"):
            AgentTool(Stub(name="helper"), skip_summarization=1)

    @pytest.mark.asyncio
    async def test_agent_tool_execution(self, service):
        """AgentTool should run the wrapped agent and return its text."""
        MockLlm.set_responses(
            [
                # Parent calls agent_tool
                LlmResponse(
                    content=Content(
                        role="model",
                        parts=[
                            Part(
                                function_call=FunctionCall(
                                    name="sub_agent",
                                    args={"request": "What is 2+2?"},
                                    id="at-1",
                                )
                            )
                        ],
                    )
                ),
                # Sub-agent responds (through AgentTool)
                LlmResponse(
                    content=Content(
                        role="model",
                        parts=[Part(text="The answer is 4")],
                    )
                ),
                # Parent final response after seeing tool result
                LlmResponse(
                    content=Content(
                        role="model",
                        parts=[Part(text="According to sub_agent, the answer is 4")],
                    )
                ),
            ]
        )

        sub = LlmAgent(name="sub_agent", model="mock-v1", description="Math helper")
        tool = AgentTool(sub)

        parent = LlmAgent(
            name="parent",
            model="mock-v1",
            tools=[tool],
        )
        runner = Runner(agent=parent, app_name="test", session_service=service)

        events = []
        async for event in runner.run(user_id="u1", session_id="s1", message="What is 2+2?"):
            events.append(event)

        non_partial = [e for e in events if not e.partial]
        # Last event should be the parent's final answer
        final_texts = [p.text for e in non_partial if e.content for p in e.content.parts if p.text]
        assert any("4" in t for t in final_texts)

    @pytest.mark.asyncio
    async def test_agent_tool_nested_event_budget_fails_boundedly(self, service):
        class FloodingChild(BaseAgent):
            async def _run_async_impl(self, ctx):
                for index in range(5):
                    yield Event(
                        author=self.name,
                        content=Content(
                            role="model",
                            parts=[Part(text=f"child-{index}")],
                        ),
                    )

        MockLlm.set_responses(
            [
                LlmResponse(
                    content=Content(
                        role="model",
                        parts=[Part(function_call=FunctionCall(
                            name="worker",
                            args={"request": "bounded"},
                            id="bounded-events",
                        ))],
                    )
                ),
                LlmResponse(
                    content=Content(role="model", parts=[Part(text="handled")]),
                ),
            ]
        )
        parent = LlmAgent(
            name="parent",
            model="mock-v1",
            tools=[AgentTool(FloodingChild(name="worker"))],
        )
        runner = Runner(agent=parent, app_name="test", session_service=service)

        yielded = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="nested-budget",
                message="delegate",
                run_config=RunConfig(
                    max_nested_events=2,
                    max_nested_event_bytes=0,
                ),
            )
        ]
        session = await service.get_session("test", "u1", "nested-budget")
        internal = [event for event in session.events if event.internal]
        responses = [
            response
            for event in yielded
            for response in event.get_function_responses()
        ]

        # Request + first child event are accepted; the next event stops the
        # delegated call without exposing an unbounded list.
        assert len(internal) == 2
        assert len(responses) == 1
        assert "error" in responses[0].response
        assert "child-1" not in str(responses[0].response)
        assert yielded[-1].content.parts[0].text == "handled"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("use_timeout", [False, True])
    async def test_artifact_outcome_survives_later_tool_failure(
        self,
        service,
        use_timeout,
    ):
        artifacts = InMemoryArtifactService()

        async def save_then_fail(tool_context):
            await tool_context.save_artifact("report.txt", b"durable")
            tool_context.state["must_rollback"] = True
            if use_timeout:
                await asyncio.sleep(1)
            raise RuntimeError("private failure detail")

        MockLlm.set_responses(
            [
                LlmResponse(
                    content=Content(
                        role="model",
                        parts=[Part(function_call=FunctionCall(
                            name="save_then_fail",
                            id="artifact-failure",
                        ))],
                    )
                ),
                LlmResponse(
                    content=Content(role="model", parts=[Part(text="handled")]),
                ),
            ]
        )
        parent = LlmAgent(
            name="parent",
            model="mock-v1",
            tools=[save_then_fail],
        )
        runner = Runner(
            agent=parent,
            app_name="test",
            session_service=service,
            artifact_service=artifacts,
        )

        yielded = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id=f"artifact-failure-{use_timeout}",
                message="run",
                run_config=(
                    RunConfig(tool_timeout=0.01)
                    if use_timeout
                    else None
                ),
            )
        ]
        session_id = f"artifact-failure-{use_timeout}"
        session = await service.get_session("test", "u1", session_id)
        artifact_events = [
            event
            for event in session.events
            if event.actions.artifact_delta
        ]
        responses = [
            response
            for event in yielded
            for response in event.get_function_responses()
        ]

        assert await artifacts.get_artifact(
            "test", "u1", session_id, "report.txt", version=0
        ) == b"durable"
        assert [event.actions.artifact_delta for event in artifact_events] == [
            {"report.txt": 0},
        ]
        assert "must_rollback" not in session.state
        assert "error" in responses[0].response
        assert "private failure detail" not in str(responses[0].response)

    @pytest.mark.asyncio
    async def test_agent_tool_can_return_child_result_without_parent_summary(
        self,
        service,
    ):
        MockLlm.set_responses(
            [
                LlmResponse(
                    content=Content(
                        role="model",
                        parts=[
                            Part(
                                function_call=FunctionCall(
                                    name="worker",
                                    args={"request": "answer directly"},
                                    id="skip-summary",
                                )
                            )
                        ],
                    )
                ),
                LlmResponse(
                    content=Content(
                        role="model",
                        parts=[Part(text="direct child answer")],
                    )
                ),
            ]
        )
        child = LlmAgent(name="worker", model="mock-v1")
        parent = LlmAgent(
            name="parent",
            model="mock-v1",
            tools=[AgentTool(child, skip_summarization=True)],
            output_key="final",
        )
        runner = Runner(agent=parent, app_name="test", session_service=service)

        yielded = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="skip-summary",
                message="delegate",
            )
        ]
        final_event = yielded[-1]
        session = await service.get_session("test", "u1", "skip-summary")

        assert len(MockLlm._requests) == 2
        assert final_event.actions.skip_summarization is True
        assert final_event.is_final_response() is True
        assert [
            part.text for part in final_event.content.parts if part.text
        ] == ["direct child answer"]
        assert session.state["final"] == "direct child answer"

    @pytest.mark.asyncio
    async def test_managed_agent_tool_child_events_have_one_runner_owner(self, service):
        class StatefulChild(BaseAgent):
            async def _run_async_impl(self, ctx):
                ctx.session.state["child_result"] = "committed"
                yield Event(
                    author=self.name,
                    content=Content(role="model", parts=[Part(text="child audit")]),
                )

        MockLlm.set_responses(
            [
                LlmResponse(
                    content=Content(
                        role="model",
                        parts=[
                            Part(
                                function_call=FunctionCall(
                                    name="worker",
                                    args={"request": "work"},
                                    id="nested",
                                )
                            )
                        ],
                    )
                ),
                LlmResponse(content=Content(role="model", parts=[Part(text="done")])),
            ]
        )
        child = StatefulChild(name="worker")
        parent = LlmAgent(
            name="parent",
            model="mock-v1",
            tools=[AgentTool(child)],
        )
        root = ParallelAgent(name="parallel", sub_agents=[parent])
        runner = Runner(agent=root, app_name="test", session_service=service)

        yielded = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="managed-child",
                message="delegate",
            )
        ]
        session = await service.get_session("test", "u1", "managed-child")

        assert all(not event.internal for event in yielded)
        assert all(event.author != "worker" for event in yielded)
        internal_events = [event for event in session.events if event.internal]
        assert [event.author for event in internal_events] == ["user", "worker"]
        assert sum(
            "child_result" in event.actions.state_delta
            for event in session.events
        ) == 1
        assert session.state["child_result"] == "committed"
        parent_prompt_text = [
            part.text
            for content in MockLlm._requests[-1].contents
            for part in content.parts
            if part.text
        ]
        assert "child audit" not in parent_prompt_text
        assert "work" not in parent_prompt_text

    @pytest.mark.asyncio
    async def test_managed_agent_tool_single_owner_survives_database_reload(
        self,
        tmp_path,
    ):
        pytest.importorskip("aiosqlite")
        from soulbot.sessions import DatabaseSessionService

        class StatefulChild(BaseAgent):
            async def _run_async_impl(self, ctx):
                ctx.session.state["durable_child"] = "once"
                yield Event(
                    author=self.name,
                    content=Content(role="model", parts=[Part(text="durable audit")]),
                )

        MockLlm.set_responses(
            [
                LlmResponse(
                    content=Content(
                        role="model",
                        parts=[
                            Part(
                                function_call=FunctionCall(
                                    name="worker",
                                    args={"request": "persist"},
                                    id="database-child",
                                )
                            )
                        ],
                    )
                ),
                LlmResponse(content=Content(role="model", parts=[Part(text="done")])),
            ]
        )
        service = DatabaseSessionService(str(tmp_path / "agent-tool.db"))
        child = StatefulChild(name="worker")
        parent = LlmAgent(
            name="parent",
            model="mock-v1",
            tools=[AgentTool(child)],
        )
        root = ParallelAgent(name="parallel", sub_agents=[parent])
        runner = Runner(agent=root, app_name="test", session_service=service)

        async for _ in runner.run(
            user_id="u1",
            session_id="database-child",
            message="delegate",
        ):
            pass
        reloaded = await DatabaseSessionService(
            str(tmp_path / "agent-tool.db")
        ).get_session("test", "u1", "database-child")

        assert reloaded.state["durable_child"] == "once"
        assert sum(
            "durable_child" in event.actions.state_delta
            for event in reloaded.events
        ) == 1
        assert [
            event.author for event in reloaded.events if event.internal
        ] == ["user", "worker"]
        assert len({event.id for event in reloaded.events}) == len(reloaded.events)

    @pytest.mark.asyncio
    async def test_agent_tool_child_llm_retains_its_local_tool_history(self, service):
        def lookup() -> dict:
            return {"answer": 42}

        MockLlm.set_responses(
            [
                LlmResponse(
                    content=Content(
                        role="model",
                        parts=[
                            Part(
                                function_call=FunctionCall(
                                    name="worker",
                                    args={"request": "calculate"},
                                    id="delegate",
                                )
                            )
                        ],
                    )
                ),
                LlmResponse(
                    content=Content(
                        role="model",
                        parts=[
                            Part(
                                function_call=FunctionCall(
                                    name="lookup",
                                    id="nested-tool",
                                )
                            )
                        ],
                    )
                ),
                LlmResponse(
                    content=Content(
                        role="model",
                        parts=[Part(text="child answer is 42")],
                    )
                ),
                LlmResponse(
                    content=Content(role="model", parts=[Part(text="parent done")]),
                ),
            ]
        )
        child = LlmAgent(name="worker", model="mock-v1", tools=[lookup])
        parent = LlmAgent(
            name="parent",
            model="mock-v1",
            tools=[AgentTool(child)],
        )
        runner = Runner(agent=parent, app_name="test", session_service=service)

        async for _ in runner.run(
            user_id="u1",
            session_id="nested-history",
            message="delegate",
        ):
            pass

        child_followup = MockLlm._requests[2]
        nested_responses = [
            part.function_response
            for content in child_followup.contents
            for part in content.parts
            if part.function_response
        ]
        assert len(nested_responses) == 1
        assert nested_responses[0].name == "lookup"
        assert nested_responses[0].response == {"answer": 42}

        session = await service.get_session("test", "u1", "nested-history")
        internal_calls = [
            call.name
            for event in session.events
            if event.internal
            for call in event.get_function_calls()
        ]
        internal_responses = [
            response.name
            for event in session.events
            if event.internal
            for response in event.get_function_responses()
        ]
        assert internal_calls == ["lookup"]
        assert internal_responses == ["lookup"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("agent_first", [False, True])
    async def test_agent_tool_state_conflicts_follow_declared_call_order(
        self,
        service,
        agent_first,
    ):
        async def normal_writer(tool_context):
            tool_context.state["winner"] = "normal"
            return {"writer": "normal"}

        class ChildWriter(BaseAgent):
            async def _run_async_impl(self, ctx):
                ctx.session.state["winner"] = "child"
                yield Event(
                    author=self.name,
                    content=Content(role="model", parts=[Part(text="child")]),
                )

        calls = [
            FunctionCall(name="normal_writer", id="normal"),
            FunctionCall(
                name="worker",
                args={"request": "write"},
                id="agent-tool",
            ),
        ]
        if agent_first:
            calls.reverse()
        MockLlm.set_responses(
            [
                LlmResponse(
                    content=Content(
                        role="model",
                        parts=[Part(function_call=call) for call in calls],
                    )
                ),
                LlmResponse(content=Content(role="model", parts=[Part(text="done")])),
            ]
        )
        child = ChildWriter(name="worker")
        parent = LlmAgent(
            name="parent",
            model="mock-v1",
            tools=[normal_writer, AgentTool(child)],
        )
        runner = Runner(agent=parent, app_name="test", session_service=service)

        async for _ in runner.run(
            user_id="u1",
            session_id=f"ordered-{agent_first}",
            message="run",
        ):
            pass
        session = await service.get_session(
            "test",
            "u1",
            f"ordered-{agent_first}",
        )

        expected_order = ["child", "normal"] if agent_first else ["normal", "child"]
        actual_order = [
            event.actions.state_delta["winner"]
            for event in session.events
            if "winner" in event.actions.state_delta
        ]
        assert actual_order == expected_order
        assert session.state["winner"] == expected_order[-1]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("use_timeout", [False, True])
    async def test_managed_agent_tool_keeps_only_event_committed_state_on_failure(
        self,
        service,
        use_timeout,
    ):
        class InterruptedChild(BaseAgent):
            async def _run_async_impl(self, ctx):
                ctx.session.state["checkpoint"] = "kept"
                yield Event(
                    author=self.name,
                    content=Content(role="model", parts=[Part(text="checkpoint")]),
                )
                ctx.session.state["unfinished"] = "discarded"
                if use_timeout:
                    await asyncio.sleep(1)
                raise RuntimeError("child failed")

        MockLlm.set_responses(
            [
                LlmResponse(
                    content=Content(
                        role="model",
                        parts=[
                            Part(
                                function_call=FunctionCall(
                                    name="worker",
                                    args={"request": "work"},
                                    id="interrupt",
                                )
                            )
                        ],
                    )
                ),
                LlmResponse(content=Content(role="model", parts=[Part(text="handled")])),
            ]
        )
        child = InterruptedChild(name="worker")
        parent = LlmAgent(
            name="parent",
            model="mock-v1",
            tools=[AgentTool(child)],
        )
        runner = Runner(agent=parent, app_name="test", session_service=service)
        run_config = RunConfig(tool_timeout=0.01) if use_timeout else None

        yielded = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id=f"interrupted-{use_timeout}",
                message="run",
                run_config=run_config,
            )
        ]
        session = await service.get_session(
            "test",
            "u1",
            f"interrupted-{use_timeout}",
        )
        response = next(
            event.get_function_responses()[0].response
            for event in yielded
            if event.get_function_responses()
        )

        assert session.state["checkpoint"] == "kept"
        assert "unfinished" not in session.state
        assert sum(
            "checkpoint" in event.actions.state_delta
            for event in session.events
        ) == 1
        if use_timeout:
            assert response["outcome_unknown"] is True
        else:
            assert response == {"error": "RuntimeError"}

    @pytest.mark.asyncio
    async def test_managed_agent_tool_invocation_cancellation_rolls_back_wave(
        self,
        service,
    ):
        class CancelledChild(BaseAgent):
            async def _run_async_impl(self, ctx):
                ctx.session.state["checkpoint"] = "not-committed"
                yield Event(
                    author=self.name,
                    content=Content(role="model", parts=[Part(text="buffered")]),
                )
                raise asyncio.CancelledError

        MockLlm.set_responses(
            [
                LlmResponse(
                    content=Content(
                        role="model",
                        parts=[
                            Part(
                                function_call=FunctionCall(
                                    name="worker",
                                    args={"request": "cancel"},
                                    id="cancelled-child",
                                )
                            )
                        ],
                    )
                )
            ]
        )
        child = CancelledChild(name="worker")
        parent = LlmAgent(
            name="parent",
            model="mock-v1",
            tools=[AgentTool(child)],
        )
        runner = Runner(agent=parent, app_name="test", session_service=service)

        with pytest.raises(asyncio.CancelledError):
            async for _ in runner.run(
                user_id="u1",
                session_id="cancelled-child",
                message="run",
            ):
                pass
        session = await service.get_session("test", "u1", "cancelled-child")

        assert "checkpoint" not in session.state
        assert not any(event.internal for event in session.events)

    @pytest.mark.asyncio
    async def test_parallel_agent_tool_calls_use_distinct_child_branches(self, service):
        observed_branches: list[str] = []
        both_started = asyncio.Event()

        class RecordingAgent(BaseAgent):
            async def _run_async_impl(self, ctx):
                observed_branches.append(ctx.branch)
                if len(observed_branches) == 2:
                    both_started.set()
                await both_started.wait()
                yield Event(
                    author=self.name,
                    content=Content(role="model", parts=[Part(text=ctx.branch)]),
                )

        child = RecordingAgent(name="worker")
        session = await service.create_session("test", "u1", agent_name="parent", session_id="s1")
        invocation = InvocationContext(
            session=session,
            agent=child,
            session_service=service,
        )
        tool = AgentTool(child)
        first_context = Context(
            invocation_context=invocation,
            agent_name="parent",
            function_call_id="call-one",
        )
        second_context = Context(
            invocation_context=invocation,
            agent_name="parent",
            # Provider/model call IDs are not a uniqueness boundary.
            function_call_id="call-one",
        )

        await asyncio.gather(
            tool.run_async(args={"request": "one"}, tool_context=first_context),
            tool.run_async(args={"request": "two"}, tool_context=second_context),
        )

        assert len(set(observed_branches)) == 2
        assert all(branch.startswith("tool.worker.") for branch in observed_branches)
        branch_counts = {
            branch: sum(event.branch == branch for event in session.events)
            for branch in observed_branches
        }
        assert branch_counts == {branch: 2 for branch in observed_branches}

    @pytest.mark.asyncio
    async def test_failed_agent_tool_rolls_back_unyielded_state(self, service):
        class FailingAgent(BaseAgent):
            async def _run_async_impl(self, ctx):
                ctx.session.state["failed_write"] = "must not commit"
                raise RuntimeError("child failed")
                yield  # pragma: no cover

        child = FailingAgent(name="worker")
        session = await service.create_session(
            "test", "u1", agent_name="parent", session_id="failed-child"
        )
        invocation = InvocationContext(
            session=session,
            agent=child,
            session_service=service,
        )
        tool_context = Context(
            invocation_context=invocation,
            agent_name="parent",
            function_call_id="failed-call",
        )

        with pytest.raises(RuntimeError, match="child failed"):
            await AgentTool(child).run_async(
                args={"request": "fail"},
                tool_context=tool_context,
            )

        assert "failed_write" not in session.state
        assert [event.author for event in session.events] == ["user"]

    @pytest.mark.asyncio
    async def test_agent_tool_commits_state_written_after_final_yield(self, service):
        class TailWriterAgent(BaseAgent):
            async def _run_async_impl(self, ctx):
                yield Event(
                    author=self.name,
                    content=Content(role="model", parts=[Part(text="done")]),
                )
                ctx.session.state["tail"] = "committed"

        child = TailWriterAgent(name="worker")
        session = await service.create_session(
            "test", "u1", agent_name="parent", session_id="tail-child"
        )
        invocation = InvocationContext(
            session=session,
            agent=child,
            session_service=service,
        )
        tool_context = Context(
            invocation_context=invocation,
            agent_name="parent",
            function_call_id="tail-call",
        )

        result = await AgentTool(child).run_async(
            args={"request": "write after yield"},
            tool_context=tool_context,
        )

        assert result == {"response": "done"}
        assert session.state["tail"] == "committed"
        assert session.events[-1].content is None
        assert session.events[-1].actions.state_delta == {"tail": "committed"}

    @pytest.mark.asyncio
    async def test_agent_tool_child_cannot_mutate_parent_event_history(self, service):
        class HistoryMutator(BaseAgent):
            async def _run_async_impl(self, ctx):
                ctx.session.events[0].content.parts[0].text = "child"
                ctx.session.events[0].actions.state_delta["injected"] = True
                yield Event(
                    author=self.name,
                    content=Content(role="model", parts=[Part(text="done")]),
                )

        child = HistoryMutator(name="worker")
        session = await service.create_session(
            "test",
            "u1",
            agent_name="parent",
            session_id="history-child",
        )
        seed = Event(
            author="user",
            content=Content(role="user", parts=[Part(text="original")]),
        )
        await service.append_event(session, seed)
        invocation = InvocationContext(
            session=session,
            agent=child,
            session_service=service,
        )
        tool_context = Context(
            invocation_context=invocation,
            agent_name="parent",
            function_call_id="history-call",
        )

        result = await AgentTool(child).run_async(
            args={"request": "inspect history"},
            tool_context=tool_context,
        )

        assert result == {"response": "done"}
        assert session.events[0].content.parts[0].text == "original"
        assert session.events[0].actions.state_delta == {}
