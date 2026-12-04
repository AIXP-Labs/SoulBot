"""Tests for Context and InvocationContext."""

import pytest

from soulbot.agents import (
    CallbackContext,
    Context,
    InvocationBudgetExceededError,
    InvocationContext,
    NestedEventLimitExceededError,
    ReadonlyContext,
    RunConfig,
    ToolContext,
)
from soulbot.sessions import Session, State


class TestRunConfig:
    def test_defaults(self):
        rc = RunConfig()
        assert rc.max_llm_calls == 50
        assert rc.max_tool_calls == 200
        assert rc.max_tool_calls_per_response == 32
        assert rc.max_parallel_branches == 32
        assert rc.streaming is False
        assert rc.response_modality == "text"

    def test_custom(self):
        rc = RunConfig(max_llm_calls=10, streaming=True)
        assert rc.max_llm_calls == 10
        assert rc.streaming is True

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("max_llm_calls", 0),
            ("max_llm_calls", True),
            ("max_parallel_tool_calls", 0),
            ("max_parallel_tool_calls", "8"),
            ("max_tool_calls", 0),
            ("max_tool_calls", True),
            ("max_tool_calls_per_response", "32"),
            ("max_parallel_branches", 0),
            ("max_history_events", -1),
            ("max_history_events", "10"),
            ("max_history_tokens", -1),
            ("max_history_tokens", True),
            ("max_history_tokens", "32000"),
            ("max_message_length", 0),
            ("max_message_length", False),
            ("tool_timeout", 0),
            ("cmd_timeout", float("inf")),
            ("llm_timeout", float("nan")),
            ("llm_timeout", "5"),
            ("tool_timeout", 10**400),
            ("max_tool_result_chars", True),
            ("max_tool_result_chars", 255),
            ("max_nested_events", -1),
            ("max_nested_events", True),
            ("max_nested_event_bytes", -1),
            ("max_nested_event_bytes", "1024"),
        ],
    )
    def test_invalid_runtime_limits_are_rejected(self, field, value):
        with pytest.raises(ValueError):
            RunConfig(**{field: value})

    def test_zero_history_window_remains_an_explicit_disable_value(self):
        assert RunConfig(max_history_events=0).max_history_events == 0

    def test_history_token_budget_has_a_finite_disableable_default(self):
        assert RunConfig().max_history_tokens == 256_000
        assert RunConfig(max_history_tokens=0).max_history_tokens == 0
        assert RunConfig(max_history_tokens=None).max_history_tokens is None

    def test_tool_result_limit_defaults_to_gemini_cli_compatible_boundary(self):
        assert RunConfig().max_tool_result_chars == 40_000
        assert RunConfig(max_tool_result_chars=0).max_tool_result_chars == 0

    def test_parallel_tool_limit_has_a_finite_default(self):
        assert RunConfig().max_parallel_tool_calls == 8

    def test_nested_event_budgets_have_finite_disableable_defaults(self):
        defaults = RunConfig()
        assert defaults.max_nested_events == 1_000
        assert defaults.max_nested_event_bytes == 16 * 1024 * 1024
        disabled = RunConfig(max_nested_events=0, max_nested_event_bytes=None)
        assert disabled.max_nested_events == 0
        assert disabled.max_nested_event_bytes is None

    def test_unknown_runtime_option_is_rejected(self):
        with pytest.raises(ValueError, match="extra_forbidden"):
            RunConfig(max_llm_call=10)


class TestInvocationContext:
    def _make_ctx(self, **kwargs):
        from soulbot.agents.base_agent import BaseAgent
        from soulbot.events import Event

        class Stub(BaseAgent):
            async def _run_async_impl(self, ctx):
                yield Event(author=self.name)

        agent = kwargs.pop("agent", Stub(name="test"))
        session = kwargs.pop("session", Session(app_name="app", user_id="u1"))
        return InvocationContext(session=session, agent=agent, **kwargs)

    def test_defaults(self):
        ctx = self._make_ctx()
        assert ctx.invocation_id.startswith("e-")
        assert ctx.branch is None
        assert ctx.end_invocation is False
        assert ctx.llm_call_count == 0
        assert ctx.run_config.max_llm_calls == 50

    def test_increment_llm_call_count(self):
        ctx = self._make_ctx()
        ctx.run_config = RunConfig(max_llm_calls=3)
        ctx.increment_llm_call_count()  # 1
        ctx.increment_llm_call_count()  # 2
        ctx.increment_llm_call_count()  # 3
        with pytest.raises(RuntimeError, match="Exceeded max LLM calls"):
            ctx.increment_llm_call_count()  # 4 -> exceeds 3

    def test_model_copies_share_one_invocation_llm_budget(self):
        ctx = self._make_ctx(run_config=RunConfig(max_llm_calls=1))
        branch_ctx = ctx.model_copy(update={"branch": "parallel.worker"})

        branch_ctx.increment_llm_call_count()
        assert ctx.llm_call_count == branch_ctx.llm_call_count == 1

        with pytest.raises(RuntimeError, match="Exceeded max LLM calls"):
            ctx.increment_llm_call_count()
        assert ctx.llm_call_count == branch_ctx.llm_call_count == 2

    def test_model_copies_share_one_atomic_tool_budget(self):
        ctx = self._make_ctx(
            run_config=RunConfig(
                max_tool_calls=3,
                max_tool_calls_per_response=2,
            )
        )
        branch_ctx = ctx.model_copy(update={"branch": "parallel.worker"})

        ctx.reserve_tool_calls(2)
        assert ctx.tool_call_count == branch_ctx.tool_call_count == 2

        with pytest.raises(InvocationBudgetExceededError) as exc_info:
            branch_ctx.reserve_tool_calls(2)
        assert exc_info.value.resource == "tool_calls"
        assert ctx.tool_call_count == branch_ctx.tool_call_count == 2

    def test_per_response_tool_budget_rejects_without_consuming(self):
        ctx = self._make_ctx(
            run_config=RunConfig(
                max_tool_calls=100,
                max_tool_calls_per_response=2,
            )
        )

        with pytest.raises(InvocationBudgetExceededError) as exc_info:
            ctx.reserve_tool_calls(3)

        assert exc_info.value.resource == "tool_calls_per_response"
        assert ctx.tool_call_count == 0
        assert "tool_calls_per_response" in str(exc_info.value)

    def test_model_copies_share_one_nested_event_budget(self):
        from soulbot.events import Content, Event, Part

        ctx = self._make_ctx(
            run_config=RunConfig(
                max_nested_events=1,
                max_nested_event_bytes=0,
            )
        )
        branch_ctx = ctx.model_copy(update={"branch": "parallel.worker"})
        first = branch_ctx.new_nested_event_collector()
        second = ctx.new_nested_event_collector()

        first.append(
            Event(
                author="child",
                content=Content(role="model", parts=[Part(text="accepted")]),
            )
        )
        assert ctx.nested_event_count == branch_ctx.nested_event_count == 1
        assert ctx.nested_event_bytes > len("accepted")

        with pytest.raises(NestedEventLimitExceededError, match="count"):
            second.append(Event(author="child"))
        assert second.limit_exceeded is True
        assert ctx.nested_event_count == 1

    def test_nested_event_byte_budget_counts_utf8_serialization(self):
        from soulbot.events import Content, Event, Part

        ctx = self._make_ctx(
            run_config=RunConfig(
                max_nested_events=0,
                max_nested_event_bytes=1,
            )
        )
        collector = ctx.new_nested_event_collector()

        with pytest.raises(NestedEventLimitExceededError, match="bytes"):
            collector.append(
                Event(
                    author="child",
                    content=Content(role="model", parts=[Part(text="中文")]),
                )
            )
        assert collector.events == []
        assert ctx.nested_event_bytes == 0

    def test_nested_event_budget_rejects_non_serializable_values(self):
        from soulbot.events import Event, EventActions

        ctx = self._make_ctx()
        collector = ctx.new_nested_event_collector()

        with pytest.raises(ValueError, match="JSON serializable"):
            collector.append(
                Event(
                    author="child",
                    actions=EventActions(state_delta={"bad": object()}),
                )
            )
        assert collector.events == []
        assert ctx.nested_event_count == 0

    def test_legacy_llm_call_count_input_and_dump_remain_supported(self):
        ctx = self._make_ctx(llm_call_count=2)

        assert ctx.llm_call_count == 2
        assert ctx.model_dump()["llm_call_count"] == 2

        ctx.llm_call_count = 3
        assert ctx.llm_call_count == 3

    def test_branch(self):
        ctx = self._make_ctx(branch="parallel.sub1")
        assert ctx.branch == "parallel.sub1"

    def test_unknown_context_field_is_rejected(self):
        with pytest.raises(ValueError, match="extra_forbidden"):
            self._make_ctx(invocation="misspelled")


class TestReadonlyContext:
    def test_properties(self):
        from soulbot.agents.base_agent import BaseAgent
        from soulbot.agents.readonly_context import CapabilityUnavailableError
        from soulbot.events import Event

        class Stub(BaseAgent):
            async def _run_async_impl(self, ctx):
                yield Event(author=self.name)

        session = Session(app_name="app", user_id="u1")
        agent = Stub(name="myagent")
        inv_ctx = InvocationContext(session=session, agent=agent)

        ro = ReadonlyContext(invocation_context=inv_ctx, agent_name="myagent")
        assert ro.agent_name == "myagent"
        assert ro.agent.model is None
        assert ro.session is not session
        assert ro.session.id == session.id
        assert ro.session.state == {}
        assert ro.invocation_context is ro
        assert ro.invocation_id == inv_ctx.invocation_id
        with pytest.raises(TypeError):
            ro.session.state["blocked"] = True
        with pytest.raises(
            CapabilityUnavailableError,
            match=r"capability `session_service` is not available",
        ):
            _ = ro.session_service

    def test_model_identity_is_read_only_and_detached(self):
        from dataclasses import FrozenInstanceError

        from soulbot.agents import LlmAgent

        agent = LlmAgent(name="model-agent", model="original-model")
        inv_ctx = InvocationContext(
            session=Session(app_name="app", user_id="u1"), agent=agent
        )
        ro = ReadonlyContext(inv_ctx._isolated_for_extension(share_state=False))

        assert ro.agent.model == "original-model"
        with pytest.raises(FrozenInstanceError):
            ro.agent.model = "tampered-model"
        agent.model = "next-model"
        assert ro.agent.model == "original-model"


class TestContext:
    def _make_context(self, *, state=None, artifact_service=None):
        from soulbot.agents.base_agent import BaseAgent
        from soulbot.events import Event

        class Stub(BaseAgent):
            async def _run_async_impl(self, ctx):
                yield Event(author=self.name)

        session = Session(app_name="app", user_id="u1")
        agent = Stub(name="agent")
        inv_ctx = InvocationContext(
            session=session,
            agent=agent,
            artifact_service=artifact_service,
        )
        return Context(
            invocation_context=inv_ctx,
            agent_name="agent",
            state=state,
        )

    def test_state_access(self):
        ctx = self._make_context()
        ctx.state["key"] = "value"
        assert ctx.state["key"] == "value"

    def test_optional_state_override_is_isolated(self):
        isolated = State({"base": "value"})
        ctx = self._make_context(state=isolated)

        ctx.state["tool"] = "local"

        assert ctx.state.to_dict() == {"base": "value", "tool": "local"}
        assert ctx.session.state is isolated
        assert "tool" not in ctx._invocation_context.session.state

    def test_state_override_has_read_only_detached_event_history(self):
        from soulbot.agents.base_agent import BaseAgent
        from soulbot.events import Content, Event, Part

        class Stub(BaseAgent):
            async def _run_async_impl(self, ctx):
                yield Event(author=self.name)

        original = Event(
            author="user",
            content=Content(role="user", parts=[Part(text="original")]),
        )
        session = Session(app_name="app", user_id="u1", events=[original])
        invocation = InvocationContext(session=session, agent=Stub(name="agent"))
        ctx = Context(
            invocation_context=invocation,
            agent_name="agent",
            state=State(),
        )

        history = ctx.session.events
        with pytest.raises(AttributeError):
            history[0].content.parts[0].text = "isolated"
        with pytest.raises(TypeError):
            history[0].actions.state_delta["injected"] = True
        with pytest.raises(AttributeError):
            history.append(Event(author="tool-only"))

        assert len(session.events) == 1
        assert session.events[0].content.parts[0].text == "original"
        assert session.events[0].actions.state_delta == {}

    def test_actions(self):
        ctx = self._make_context()
        assert ctx.actions.state_delta == {}
        ctx.actions.transfer_to_agent = "other"
        assert ctx.actions.transfer_to_agent == "other"

    def test_commit_state_delta(self):
        ctx = self._make_context()
        ctx.state["a"] = 1
        ctx.state["b"] = 2
        delta = ctx.commit_state_delta()
        assert delta == {"a": 1, "b": 2}
        assert ctx.actions.state_delta == {"a": 1, "b": 2}

    def test_commit_nested_delta_detaches_return_from_actions(self):
        ctx = self._make_context(
            state=State({"profile": {"tags": []}}),
        )
        ctx.state["profile"]["tags"].append("tool")

        delta = ctx.commit_state_delta()
        delta["profile"]["tags"].append("caller")

        assert ctx.actions.state_delta == {
            "profile": {"tags": ["tool"]},
        }
        assert ctx.state["profile"] == {"tags": ["tool"]}

    def test_function_call_id(self):
        from soulbot.agents.base_agent import BaseAgent
        from soulbot.events import Event

        class Stub(BaseAgent):
            async def _run_async_impl(self, ctx):
                yield Event(author=self.name)

        session = Session(app_name="app", user_id="u1")
        inv_ctx = InvocationContext(session=session, agent=Stub(name="a"))
        ctx = Context(
            invocation_context=inv_ctx,
            agent_name="a",
            function_call_id="fc-123",
        )
        assert ctx.function_call_id == "fc-123"

    @pytest.mark.asyncio
    async def test_artifact_helpers_record_versions_and_load_history(self):
        from soulbot.artifacts import InMemoryArtifactService

        artifacts = InMemoryArtifactService()
        ctx = self._make_context(artifact_service=artifacts)

        assert await ctx.save_artifact("report.txt", b"v0") == 0
        assert await ctx.save_artifact("report.txt", b"v1") == 1
        assert ctx.actions.artifact_delta == {"report.txt": 1}
        assert await ctx.load_artifact("report.txt") == b"v1"
        assert await ctx.load_artifact("report.txt", version=0) == b"v0"
        assert await ctx.list_artifact_versions("report.txt") == [0, 1]
        listed = await ctx.list_artifacts()
        assert [(item.name, item.version) for item in listed] == [
            ("report.txt", 1),
        ]

    @pytest.mark.asyncio
    async def test_artifact_helpers_require_an_injected_service(self):
        ctx = self._make_context()

        with pytest.raises(ValueError, match="not initialized"):
            await ctx.save_artifact("report.txt", b"data")

    def test_type_aliases(self):
        assert CallbackContext is not Context
        assert issubclass(Context, CallbackContext)
        assert ToolContext is Context

    def test_callback_and_tool_capabilities_are_distinct(self):
        from soulbot.agents.readonly_context import CapabilityUnavailableError

        tool_ctx = self._make_context()
        callback_ctx = CallbackContext(
            invocation_context=tool_ctx._invocation_context,
            agent_name="agent",
        )

        assert "state.write" in callback_ctx.capabilities
        assert "artifact.write" not in callback_ctx.capabilities
        assert "artifact.write" in tool_ctx.capabilities
        with pytest.raises(CapabilityUnavailableError):
            callback_ctx.require_capability("artifact.write")
