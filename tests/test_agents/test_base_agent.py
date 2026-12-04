"""Tests for BaseAgent."""

import asyncio

import pytest

from soulbot.agents import AmbiguousAgentNameError, BaseAgent
from soulbot.bus import EventBus
from soulbot.events import Content, Event, Part


class DummyAgent(BaseAgent):
    """Concrete agent for testing."""

    async def _run_async_impl(self, ctx):
        yield Event(
            author=self.name,
            content=Content(role="model", parts=[Part(text=f"Hello from {self.name}")]),
        )


class TestBaseAgent:
    def test_create_agent(self):
        agent = DummyAgent(name="test_agent", description="A test agent")
        assert agent.name == "test_agent"
        assert agent.description == "A test agent"
        assert agent.parent_agent is None
        assert agent.sub_agents == []

    def test_unknown_agent_option_is_rejected(self):
        with pytest.raises(ValueError, match="extra_forbidden"):
            DummyAgent(name="test_agent", descripton="misspelled")

    @pytest.mark.parametrize(
        "name",
        ["user", "a.b", "bad name", "agent@1", "_private", "1agent", "A" * 57],
    )
    def test_invalid_agent_name_is_rejected_at_construction(self, name):
        with pytest.raises(ValueError, match="Invalid agent name"):
            DummyAgent(name=name)

    def test_runtime_agent_name_retains_hyphen_compatibility(self):
        assert DummyAgent(name="test-agent").name == "test-agent"

    def test_sub_agents_wired(self):
        child1 = DummyAgent(name="child1")
        child2 = DummyAgent(name="child2")
        parent = DummyAgent(name="parent", sub_agents=[child1, child2])

        assert child1.parent_agent is parent
        assert child2.parent_agent is parent
        assert len(parent.sub_agents) == 2

    def test_tree_edges_are_read_only_after_construction(self):
        child = DummyAgent(name="child")
        parent = DummyAgent(name="parent", sub_agents=[child])

        with pytest.raises(TypeError, match="immutable"):
            parent.sub_agents.append(DummyAgent(name="late"))
        with pytest.raises(TypeError, match="immutable"):
            parent.sub_agents[:] = []
        with pytest.raises(AttributeError, match="managed"):
            parent.sub_agents = []
        with pytest.raises(AttributeError, match="managed"):
            child.parent_agent = None

        assert parent.sub_agents == [child]
        assert child.parent_agent is parent

    def test_child_instance_cannot_be_reparented(self):
        child = DummyAgent(name="child")
        original_parent = DummyAgent(name="original", sub_agents=[child])

        with pytest.raises(ValueError, match="already belongs to a parent Agent"):
            DummyAgent(name="replacement", sub_agents=[child])

        assert child.parent_agent is original_parent
        assert original_parent.sub_agents == [child]

    def test_failed_ownership_validation_has_no_partial_attachment(self):
        free_child = DummyAgent(name="free")
        owned_child = DummyAgent(name="owned")
        owner = DummyAgent(name="owner", sub_agents=[owned_child])

        with pytest.raises(ValueError, match="already belongs to a parent Agent"):
            DummyAgent(
                name="invalid",
                sub_agents=[free_child, owned_child],
            )

        assert free_child.parent_agent is None
        assert owned_child.parent_agent is owner

    def test_same_child_instance_cannot_occupy_multiple_positions(self):
        child = DummyAgent(name="child")

        with pytest.raises(ValueError, match="may appear only once"):
            DummyAgent(name="parent", sub_agents=[child, child])

        assert child.parent_agent is None

    def test_parent_agent_cannot_be_supplied_by_caller(self):
        parent = DummyAgent(name="parent")

        with pytest.raises(ValueError, match="parent_agent is managed automatically"):
            DummyAgent(name="child", parent_agent=parent)

    def test_root_agent_no_parent(self):
        agent = DummyAgent(name="root")
        assert agent.root_agent is agent

    def test_root_agent_with_parent(self):
        child = DummyAgent(name="child")
        parent = DummyAgent(name="parent", sub_agents=[child])
        grandparent = DummyAgent(name="gp", sub_agents=[parent])

        assert child.root_agent is grandparent
        assert parent.root_agent is grandparent
        assert grandparent.root_agent is grandparent

    def test_find_agent(self):
        c1 = DummyAgent(name="c1")
        c2 = DummyAgent(name="c2")
        mid = DummyAgent(name="mid", sub_agents=[c1, c2])
        root = DummyAgent(name="root", sub_agents=[mid])

        assert root.find_agent("c1") is c1
        assert root.find_agent("c2") is c2
        assert root.find_agent("mid") is mid
        assert root.find_agent("root") is root
        assert root.find_agent("nonexistent") is None

    def test_find_agent_from_child(self):
        c1 = DummyAgent(name="c1")
        root = DummyAgent(name="root", sub_agents=[c1])
        # find_agent searches from root
        assert c1.find_agent("root") is root

    def test_duplicate_names_have_stable_paths_and_strict_resolution(self):
        first = DummyAgent(name="worker")
        second = DummyAgent(name="worker")
        team = DummyAgent(name="team", sub_agents=[first, second])
        root = DummyAgent(name="root", sub_agents=[team])

        assert first.agent_path == "root/team/worker@1"
        assert second.agent_path == "root/team/worker@2"
        assert root.find_agent_by_path(first.agent_path) is first
        assert root.find_agent_by_path(second.agent_path) is second
        assert root.find_agents("worker") == (first, second)
        with pytest.raises(AmbiguousAgentNameError) as exc_info:
            root.resolve_agent("worker")
        assert exc_info.value.paths == (
            "root/team/worker@1",
            "root/team/worker@2",
        )
        with pytest.warns(FutureWarning, match="find_agent_by_path"):
            assert root.find_agent("worker") is first

    def test_find_sub_agent(self):
        c1 = DummyAgent(name="c1")
        c2 = DummyAgent(name="c2")
        parent = DummyAgent(name="parent", sub_agents=[c1, c2])

        assert parent.find_sub_agent("c1") is c1
        assert parent.find_sub_agent("c2") is c2
        assert parent.find_sub_agent("parent") is None
        assert parent.find_sub_agent("nonexistent") is None

    def test_find_sub_agent_nested(self):
        deep = DummyAgent(name="deep")
        mid = DummyAgent(name="mid", sub_agents=[deep])
        root = DummyAgent(name="root", sub_agents=[mid])

        assert root.find_sub_agent("deep") is deep

    def test_root_agent_rejects_post_construction_parent_cycle(self):
        left = DummyAgent(name="left")
        right = DummyAgent(name="right")
        left._set_parent_agent_internal(right)
        right._set_parent_agent_internal(left)

        with pytest.raises(RuntimeError, match="parent chain contains a cycle"):
            _ = left.root_agent

    def test_find_sub_agent_rejects_post_construction_child_cycle(self):
        left = DummyAgent(name="left")
        right = DummyAgent(name="right")
        list.append(left.sub_agents, right)
        list.append(right.sub_agents, left)

        with pytest.raises(RuntimeError, match="cycle or shared Agent instance"):
            left.find_sub_agent("missing")

    @pytest.mark.asyncio
    async def test_run_rejects_post_construction_unowned_child(self):
        child = DummyAgent(name="late_child")
        parent = DummyAgent(name="parent")
        list.append(parent.sub_agents, child)

        from soulbot.agents.invocation_context import InvocationContext
        from soulbot.sessions import Session

        ctx = InvocationContext(
            session=Session(app_name="test", user_id="u1"),
            agent=parent,
        )

        with pytest.raises(RuntimeError, match="inconsistent parent ownership"):
            async for _ in parent.run_async(ctx):
                pass

        assert child.parent_agent is None

    @pytest.mark.asyncio
    async def test_run_async_basic(self):
        agent = DummyAgent(name="greeter")
        # InvocationContext is needed — create a minimal one
        from soulbot.agents.invocation_context import InvocationContext
        from soulbot.sessions import Session

        session = Session(app_name="test", user_id="u1")
        ctx = InvocationContext(session=session, agent=agent)

        events = []
        async for event in agent.run_async(ctx):
            events.append(event)

        assert len(events) == 1
        assert events[0].author == "greeter"
        assert events[0].content.parts[0].text == "Hello from greeter"

    @pytest.mark.asyncio
    async def test_before_callback_skips(self):
        callback_content = Content(
            role="model",
            parts=[Part(text="blocked")],
        )

        def before_cb(ctx):
            return callback_content

        agent = DummyAgent(name="agent", before_agent_callback=before_cb)

        from soulbot.agents.invocation_context import InvocationContext
        from soulbot.sessions import Session

        session = Session(app_name="test", user_id="u1")
        ctx = InvocationContext(session=session, agent=agent, branch="parent.branch")

        events = []
        async for event in agent.run_async(ctx):
            events.append(event)

        assert len(events) == 1
        assert events[0].content.parts[0].text == "blocked"
        assert events[0].content is not callback_content
        assert events[0].invocation_id == ctx.invocation_id
        assert events[0].branch == "parent.branch"

        callback_content.parts[0].text = "rewritten later"
        assert events[0].content.parts[0].text == "blocked"

    @pytest.mark.asyncio
    async def test_before_callback_none_continues(self):
        def before_cb(ctx):
            return None  # Don't skip

        agent = DummyAgent(name="agent", before_agent_callback=before_cb)

        from soulbot.agents.invocation_context import InvocationContext
        from soulbot.sessions import Session

        session = Session(app_name="test", user_id="u1")
        ctx = InvocationContext(session=session, agent=agent)

        events = []
        async for event in agent.run_async(ctx):
            events.append(event)

        assert len(events) == 1
        assert events[0].content.parts[0].text == "Hello from agent"

    @pytest.mark.asyncio
    async def test_after_callback_appends(self):
        def after_cb(ctx):
            return Content(role="model", parts=[Part(text="epilogue")])

        agent = DummyAgent(name="agent", after_agent_callback=after_cb)

        from soulbot.agents.invocation_context import InvocationContext
        from soulbot.sessions import Session

        session = Session(app_name="test", user_id="u1")
        ctx = InvocationContext(session=session, agent=agent)

        events = []
        async for event in agent.run_async(ctx):
            events.append(event)

        assert len(events) == 2
        assert events[0].content.parts[0].text == "Hello from agent"
        assert events[1].content.parts[0].text == "epilogue"

    @pytest.mark.asyncio
    async def test_async_before_and_after_callbacks_are_awaited(self):
        calls = []

        async def before_cb(ctx):
            calls.append(("before", ctx.agent.name))
            return None

        async def after_cb(ctx):
            calls.append(("after", ctx.agent.name))
            return Content(role="model", parts=[Part(text="async epilogue")])

        agent = DummyAgent(
            name="agent",
            before_agent_callback=before_cb,
            after_agent_callback=after_cb,
        )

        from soulbot.agents.invocation_context import InvocationContext
        from soulbot.sessions import Session

        ctx = InvocationContext(
            session=Session(app_name="test", user_id="u1"),
            agent=agent,
        )
        events = [event async for event in agent.run_async(ctx)]

        assert calls == [("before", "agent"), ("after", "agent")]
        assert events[-1].content.parts[0].text == "async epilogue"

    @pytest.mark.asyncio
    async def test_current_agent_is_scoped_and_restored(self):
        seen = []

        def before_cb(ctx):
            seen.append(ctx.agent.name)

        root = DummyAgent(name="root")
        child = DummyAgent(name="child", before_agent_callback=before_cb)

        from soulbot.agents.invocation_context import InvocationContext
        from soulbot.sessions import Session

        ctx = InvocationContext(
            session=Session(app_name="test", user_id="u1"),
            agent=root,
        )
        events = [event async for event in child.run_async(ctx)]

        assert [event.author for event in events] == ["child"]
        assert seen == ["child"]
        assert ctx.agent is root

    @pytest.mark.asyncio
    async def test_end_invocation_from_before_callback_skips_core(self):
        core_calls = []

        class TrackingAgent(BaseAgent):
            async def _run_async_impl(self, ctx):
                core_calls.append(self.name)
                yield Event(author=self.name)

        def before_cb(ctx):
            ctx.end_invocation = True

        agent = TrackingAgent(name="agent", before_agent_callback=before_cb)

        from soulbot.agents.invocation_context import InvocationContext
        from soulbot.sessions import Session

        ctx = InvocationContext(
            session=Session(app_name="test", user_id="u1"),
            agent=agent,
        )

        assert [event async for event in agent.run_async(ctx)] == []
        assert core_calls == []

    @pytest.mark.asyncio
    async def test_callback_only_propagates_state_and_end_invocation(self):
        observed = {}

        class ConfiguredAgent(DummyAgent):
            policy: dict[str, object]

        def before_cb(callback_ctx):
            observed["ctx"] = callback_ctx
            callback_ctx.session.state["accepted"] = True
            callback_ctx.end_invocation = True
            with pytest.raises(AttributeError):
                callback_ctx.branch = "callback.branch"
            with pytest.raises(AttributeError):
                callback_ctx.session.title = "callback title"
            with pytest.raises(AttributeError):
                callback_ctx.session.events[0].author = "rewritten"
            with pytest.raises(AttributeError):
                callback_ctx.run_config.max_llm_calls = 1
            with pytest.raises(TypeError):
                callback_ctx.run_config.context["nested"]["value"] = "rewritten"
            with pytest.raises(AttributeError):
                callback_ctx.agent.name = "rewritten-agent"
            with pytest.raises(AttributeError):
                _ = callback_ctx.agent.policy
            with pytest.raises(AttributeError):
                callback_ctx.llm_call_count = 99

        child = DummyAgent(name="child")
        agent = ConfiguredAgent(
            name="agent",
            policy={"nested": {"value": "original"}},
            sub_agents=[child],
            before_agent_callback=before_cb,
        )

        from soulbot.agents.invocation_context import InvocationContext, RunConfig
        from soulbot.sessions import Session

        history_event = Event(
            author="user",
            content=Content(role="user", parts=[Part(text="original")]),
        )
        session = Session(
            app_name="test",
            user_id="u1",
            title="original title",
            events=[history_event],
        )
        run_config = RunConfig(
            max_llm_calls=7,
            context={"nested": {"value": "original"}},
        )
        ctx = InvocationContext(
            session=session,
            agent=agent,
            branch="root.branch",
            run_config=run_config,
            llm_call_count=2,
        )

        events = [event async for event in agent.run_async(ctx)]

        assert observed["ctx"] is not ctx
        assert observed["ctx"].session is not session
        assert observed["ctx"].session.state is session.state
        assert events[0].branch == "root.branch"
        assert events[0].actions.state_delta == {"accepted": True}
        assert ctx.end_invocation is True
        assert ctx.branch == "root.branch"
        assert session.title == "original title"
        assert session.events[0].author == "user"
        assert run_config.max_llm_calls == 7
        assert run_config.context == {"nested": {"value": "original"}}
        assert agent.name == "agent"
        assert agent.policy == {"nested": {"value": "original"}}
        assert child.name == "child"
        assert ctx.llm_call_count == 2

    @pytest.mark.asyncio
    async def test_before_callback_state_is_persisted_when_invocation_ends(self):
        def before_cb(ctx):
            ctx.session.state["decision"] = "stop"
            ctx.end_invocation = True

        agent = DummyAgent(name="agent", before_agent_callback=before_cb)

        from soulbot.runners import Runner
        from soulbot.sessions import InMemorySessionService

        service = InMemorySessionService()
        runner = Runner(agent=agent, app_name="test", session_service=service)
        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="s1",
                message="stop",
            )
        ]

        assert len(events) == 1
        assert events[0].content is None
        assert events[0].actions.state_delta == {"decision": "stop"}
        session = await service.get_session("test", "u1", "s1")
        assert session.state["decision"] == "stop"
        assert not session.state.has_delta

    @pytest.mark.asyncio
    async def test_callback_event_owns_state_without_session_service(self):
        def before_cb(ctx):
            ctx.session.state["decision"] = "direct"
            ctx.end_invocation = True

        agent = DummyAgent(name="agent", before_agent_callback=before_cb)

        from soulbot.agents.invocation_context import InvocationContext
        from soulbot.sessions import Session

        session = Session(app_name="test", user_id="u1")
        ctx = InvocationContext(session=session, agent=agent)

        events = [event async for event in agent.run_async(ctx)]

        assert len(events) == 1
        assert events[0].actions.state_delta == {"decision": "direct"}
        assert session.state["decision"] == "direct"
        assert not session.state.has_delta

    @pytest.mark.asyncio
    async def test_callback_event_owns_nested_state_mutation(self):
        def before_cb(ctx):
            ctx.session.state["profile"]["tags"].append("reviewed")
            ctx.end_invocation = True

        agent = DummyAgent(name="agent", before_agent_callback=before_cb)

        from soulbot.agents.invocation_context import InvocationContext
        from soulbot.sessions import Session, State

        session = Session(
            app_name="test",
            user_id="u1",
            state=State({"profile": {"tags": []}}),
        )
        ctx = InvocationContext(session=session, agent=agent)

        events = [event async for event in agent.run_async(ctx)]

        assert events[0].actions.state_delta == {
            "profile": {"tags": ["reviewed"]},
        }
        assert not session.state.has_delta

    @pytest.mark.asyncio
    async def test_after_callback_state_gets_its_own_persisted_event(self):
        def after_cb(ctx):
            ctx.session.state["reviewed"] = True

        agent = DummyAgent(name="agent", after_agent_callback=after_cb)

        from soulbot.runners import Runner
        from soulbot.sessions import InMemorySessionService

        service = InMemorySessionService()
        runner = Runner(agent=agent, app_name="test", session_service=service)
        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="s1",
                message="run",
            )
        ]

        assert len(events) == 2
        assert events[-1].content is None
        assert events[-1].actions.state_delta == {"reviewed": True}
        session = await service.get_session("test", "u1", "s1")
        assert session.state["reviewed"] is True

    @pytest.mark.asyncio
    async def test_early_close_closes_core_generator(self):
        closed = asyncio.Event()

        class CleanupAgent(BaseAgent):
            async def _run_async_impl(self, ctx):
                try:
                    yield Event(author=self.name)
                    await asyncio.Event().wait()
                finally:
                    closed.set()

        agent = CleanupAgent(name="agent")

        from soulbot.agents.invocation_context import InvocationContext
        from soulbot.sessions import Session

        ctx = InvocationContext(
            session=Session(app_name="test", user_id="u1"),
            agent=agent,
        )
        run = agent.run_async(ctx)
        await anext(run)
        await run.aclose()

        assert closed.is_set()

    @pytest.mark.asyncio
    async def test_uncaught_error_publishes_privacy_safe_notification(self):
        class FailingAgent(BaseAgent):
            async def _run_async_impl(self, ctx):
                raise RuntimeError("secret-token-value")
                yield  # pragma: no cover

        bus = EventBus()
        observed = []

        async def capture(event):
            observed.append(event)

        bus.subscribe("agent.error", capture)
        agent = FailingAgent(name="failing")

        from soulbot.agents.invocation_context import InvocationContext
        from soulbot.sessions import Session

        ctx = InvocationContext(
            session=Session(app_name="test", user_id="u1"),
            agent=agent,
            bus=bus,
            branch="workflow.branch",
        )

        with pytest.raises(RuntimeError, match="secret-token-value"):
            async for _ in agent.run_async(ctx):
                pass

        assert len(observed) == 1
        assert observed[0].data == {
            "agent": "failing",
            "branch": "workflow.branch",
            "error_kind": "RuntimeError",
            "invocation_id": ctx.invocation_id,
        }
        assert "secret-token-value" not in observed[0].model_dump_json()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stage", ["before", "after"])
    async def test_failed_agent_callback_rolls_back_state(self, stage):
        def callback(ctx):
            ctx.session.state["transient"] = stage
            ctx.end_invocation = True
            with pytest.raises(AttributeError):
                ctx.branch = "callback.branch"
            with pytest.raises(AttributeError):
                ctx.session.title = "callback title"
            with pytest.raises(AttributeError):
                ctx.session.events[0].author = "rewritten"
            with pytest.raises(TypeError):
                ctx.run_config.context["nested"]["value"] = "rewritten"
            with pytest.raises(AttributeError):
                ctx.agent.name = "rewritten-agent"
            with pytest.raises(AttributeError):
                ctx.llm_call_count = 99
            raise RuntimeError(f"{stage} failed")

        kwargs = (
            {"before_agent_callback": callback}
            if stage == "before"
            else {"after_agent_callback": callback}
        )
        agent = DummyAgent(name="agent", **kwargs)

        from soulbot.agents.invocation_context import InvocationContext, RunConfig
        from soulbot.sessions import Session

        session = Session(
            app_name="test",
            user_id="u1",
            title="original title",
            events=[Event(author="user")],
        )
        session.state["existing"] = "pending"
        ctx = InvocationContext(
            session=session,
            agent=agent,
            branch="root.branch",
            run_config=RunConfig(context={"nested": {"value": "original"}}),
            llm_call_count=2,
        )

        with pytest.raises(RuntimeError, match=f"{stage} failed"):
            async for _ in agent.run_async(ctx):
                pass

        assert "transient" not in session.state
        assert session.state["existing"] == "pending"
        assert session.state.commit_delta() == {"existing": "pending"}
        assert ctx.end_invocation is False
        assert ctx.branch == "root.branch"
        assert session.title == "original title"
        assert session.events[0].author == "user"
        assert ctx.run_config.context == {"nested": {"value": "original"}}
        assert agent.name == "agent"
        assert ctx.llm_call_count == 2

    @pytest.mark.asyncio
    async def test_invalid_agent_callback_result_rolls_back_state(self):
        def callback(ctx):
            ctx.session.state["transient"] = True
            return {"role": "model", "parts": []}

        agent = DummyAgent(name="agent", before_agent_callback=callback)

        from soulbot.agents.invocation_context import InvocationContext
        from soulbot.sessions import Session

        session = Session(app_name="test", user_id="u1")
        ctx = InvocationContext(session=session, agent=agent)

        with pytest.raises(
            TypeError,
            match="before_agent_callback must return Content or None",
        ):
            async for _ in agent.run_async(ctx):
                pass

        assert "transient" not in session.state
        assert not session.state.has_delta

    @pytest.mark.asyncio
    async def test_cancelled_agent_callback_rolls_back_state(self):
        started = asyncio.Event()

        async def before_cb(ctx):
            ctx.session.state["transient"] = "cancelled"
            started.set()
            await asyncio.Event().wait()

        agent = DummyAgent(name="agent", before_agent_callback=before_cb)

        from soulbot.agents.invocation_context import InvocationContext
        from soulbot.sessions import Session

        session = Session(app_name="test", user_id="u1")
        session.state.apply_delta({"stable": True})
        ctx = InvocationContext(session=session, agent=agent)

        async def consume():
            return [event async for event in agent.run_async(ctx)]

        task = asyncio.create_task(consume())
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert session.state.to_dict() == {"stable": True}
        assert not session.state.has_delta
