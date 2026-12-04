"""Tests for SequentialAgent, ParallelAgent, and LoopAgent."""

import asyncio

import pytest

from soulbot.agents import (
    BaseAgent,
    InvocationBudgetExceededError,
    InvocationContext,
    LoopAgent,
    ParallelAgent,
    RunConfig,
    SequentialAgent,
)
from soulbot.events.event import Content, Event, Part
from soulbot.events.event_actions import EventActions
from soulbot.runners import Runner
from soulbot.sessions import InMemorySessionService, Session


# ---------------------------------------------------------------------------
# Helper: a simple agent that yields one event with its name
# ---------------------------------------------------------------------------


class StubAgent(BaseAgent):
    """Agent that yields a single event containing its name."""

    async def _run_async_impl(self, ctx):
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            branch=ctx.branch,
            content=Content(role="model", parts=[Part(text=f"[{self.name}]")]),
        )


class EscalatingAgent(BaseAgent):
    """Agent that yields one event then escalates."""

    async def _run_async_impl(self, ctx):
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            branch=ctx.branch,
            content=Content(role="model", parts=[Part(text=f"[{self.name}]")]),
            actions=EventActions(escalate=True),
        )


class CountingAgent(BaseAgent):
    """Agent that increments a counter in session state each time it runs."""

    async def _run_async_impl(self, ctx):
        count = ctx.session.state.get("count", 0)
        count += 1
        ctx.session.state["count"] = count
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            branch=ctx.branch,
            content=Content(role="model", parts=[Part(text=f"count={count}")]),
        )


class ConditionalEscalateAgent(BaseAgent):
    """Escalates when count >= threshold."""

    threshold: int = 3

    async def _run_async_impl(self, ctx):
        count = ctx.session.state.get("count", 0)
        should_stop = count >= self.threshold
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            branch=ctx.branch,
            content=Content(
                role="model",
                parts=[Part(text=f"check: count={count}, stop={should_stop}")],
            ),
            actions=EventActions(escalate=True) if should_stop else EventActions(),
        )


@pytest.fixture
def session():
    return Session(app_name="test", user_id="u1")


def make_ctx(session, agent):
    return InvocationContext(session=session, agent=agent)


# ---------------------------------------------------------------------------
# SequentialAgent
# ---------------------------------------------------------------------------


class TestSequentialAgent:
    @pytest.mark.asyncio
    async def test_basic_sequence(self, session):
        a1 = StubAgent(name="step1")
        a2 = StubAgent(name="step2")
        a3 = StubAgent(name="step3")
        seq = SequentialAgent(name="pipeline", sub_agents=[a1, a2, a3])
        ctx = make_ctx(session, seq)

        events = []
        async for event in seq.run_async(ctx):
            events.append(event)

        texts = [e.content.parts[0].text for e in events]
        assert texts == ["[step1]", "[step2]", "[step3]"]

    @pytest.mark.asyncio
    async def test_empty_sequence(self, session):
        seq = SequentialAgent(name="empty", sub_agents=[])
        ctx = make_ctx(session, seq)

        events = []
        async for event in seq.run_async(ctx):
            events.append(event)

        assert events == []

    @pytest.mark.asyncio
    async def test_escalate_stops_pipeline(self, session):
        a1 = StubAgent(name="step1")
        a2 = EscalatingAgent(name="stopper")
        a3 = StubAgent(name="step3")
        seq = SequentialAgent(name="pipeline", sub_agents=[a1, a2, a3])
        ctx = make_ctx(session, seq)

        events = []
        async for event in seq.run_async(ctx):
            events.append(event)

        # step3 should NOT have run
        authors = [e.author for e in events]
        assert "step1" in authors
        assert "stopper" in authors
        assert "step3" not in authors

    @pytest.mark.asyncio
    async def test_shared_state(self, session):
        """Sub-agents share session state."""
        counters = [CountingAgent(name="counter") for _ in range(3)]
        seq = SequentialAgent(name="seq", sub_agents=counters)
        ctx = make_ctx(session, seq)

        events = []
        async for event in seq.run_async(ctx):
            events.append(event)

        texts = [e.content.parts[0].text for e in events]
        assert texts == ["count=1", "count=2", "count=3"]
        assert session.state["count"] == 3


# ---------------------------------------------------------------------------
# ParallelAgent
# ---------------------------------------------------------------------------


class TestParallelAgent:
    @pytest.mark.asyncio
    async def test_branch_budget_fails_before_context_or_task_allocation(
        self,
        session,
        monkeypatch,
    ):
        par = ParallelAgent(
            name="parallel",
            sub_agents=[StubAgent(name=f"worker_{index}") for index in range(3)],
        )
        ctx = InvocationContext(
            session=session,
            agent=par,
            run_config=RunConfig(max_parallel_branches=2),
        )
        context_allocation_started = False

        def unexpected_context_allocation(self, parent_ctx):
            nonlocal context_allocation_started
            context_allocation_started = True
            raise AssertionError("branch contexts must not be allocated")

        monkeypatch.setattr(
            ParallelAgent,
            "_create_branch_contexts",
            unexpected_context_allocation,
        )

        with pytest.raises(InvocationBudgetExceededError) as exc_info:
            async for _ in par.run_async(ctx):
                pass

        assert exc_info.value.resource == "parallel_branches"
        assert context_allocation_started is False

    @pytest.mark.asyncio
    async def test_basic_parallel(self, session):
        a1 = StubAgent(name="worker1")
        a2 = StubAgent(name="worker2")
        a3 = StubAgent(name="worker3")
        par = ParallelAgent(name="parallel", sub_agents=[a1, a2, a3])
        ctx = make_ctx(session, par)

        events = []
        async for event in par.run_async(ctx):
            events.append(event)

        authors = {e.author for e in events}
        assert authors == {"worker1", "worker2", "worker3"}

    @pytest.mark.asyncio
    async def test_branch_isolation(self, session):
        """Each sub-agent should get a unique branch."""
        a1 = StubAgent(name="w1")
        a2 = StubAgent(name="w2")
        par = ParallelAgent(name="par", sub_agents=[a1, a2])
        ctx = make_ctx(session, par)

        events = []
        async for event in par.run_async(ctx):
            events.append(event)

        branches = {e.branch for e in events}
        assert "par.w1" in branches
        assert "par.w2" in branches

    @pytest.mark.asyncio
    async def test_branch_preserves_parent_hierarchy(self, session):
        par = ParallelAgent(
            name="par",
            sub_agents=[StubAgent(name="w1"), StubAgent(name="w2")],
        )
        ctx = make_ctx(session, par)
        ctx.branch = "outer.branch"

        events = [event async for event in par.run_async(ctx)]

        assert {event.branch for event in events} == {
            "outer.branch.par.w1",
            "outer.branch.par.w2",
        }

    @pytest.mark.asyncio
    async def test_duplicate_agent_names_get_unique_stable_branches(self, session):
        par = ParallelAgent(
            name="par",
            sub_agents=[StubAgent(name="worker"), StubAgent(name="worker")],
        )

        events = [event async for event in par.run_async(make_ctx(session, par))]

        assert {event.branch for event in events} == {
            "par.worker@1",
            "par.worker@2",
        }

    @pytest.mark.asyncio
    async def test_parallel_branches_share_one_llm_call_budget(self, session):
        admitted: list[str] = []

        class BudgetedAgent(BaseAgent):
            async def _run_async_impl(self, ctx):
                ctx.increment_llm_call_count()
                admitted.append(self.name)
                yield Event(author=self.name, branch=ctx.branch)

        par = ParallelAgent(
            name="par",
            sub_agents=[BudgetedAgent(name="one"), BudgetedAgent(name="two")],
        )
        ctx = InvocationContext(
            session=session,
            agent=par,
            run_config=RunConfig(max_llm_calls=1),
        )

        events = [event async for event in par.run_async(ctx)]

        assert len(admitted) == 1
        assert ctx.llm_call_count == 2
        assert sum(event.error_code == "PARALLEL_ERROR" for event in events) == 1

    @pytest.mark.asyncio
    async def test_parallel_branches_isolate_mutable_run_config(self, session):
        ready = asyncio.Event()
        observed: dict[str, object] = {}

        class ConfigMutator(BaseAgent):
            async def _run_async_impl(self, ctx):
                ctx.run_config.max_llm_calls = 999
                ctx.run_config.context["nested"]["value"] = "mutated"
                ready.set()
                yield Event(author=self.name, branch=ctx.branch)

        class ConfigObserver(BaseAgent):
            async def _run_async_impl(self, ctx):
                await ready.wait()
                observed["max_llm_calls"] = ctx.run_config.max_llm_calls
                observed["nested"] = ctx.run_config.context["nested"]["value"]
                yield Event(author=self.name, branch=ctx.branch)

        config = RunConfig(
            max_llm_calls=5,
            context={"nested": {"value": "original"}},
        )
        par = ParallelAgent(
            name="parallel",
            sub_agents=[
                ConfigMutator(name="mutator"),
                ConfigObserver(name="observer"),
            ],
        )
        ctx = InvocationContext(session=session, agent=par, run_config=config)

        events = [event async for event in par.run_async(ctx)]

        assert {event.author for event in events} == {"mutator", "observer"}
        assert observed == {"max_llm_calls": 5, "nested": "original"}
        assert config.max_llm_calls == 5
        assert config.context == {"nested": {"value": "original"}}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("control", ["end_invocation", "escalate"])
    async def test_parallel_control_stops_and_closes_siblings(
        self,
        session,
        control,
    ):
        blocker_started = asyncio.Event()
        release_blocker = asyncio.Event()
        blocker_closed = asyncio.Event()

        class Controller(BaseAgent):
            async def _run_async_impl(self, ctx):
                await blocker_started.wait()
                actions = EventActions()
                if control == "end_invocation":
                    ctx.end_invocation = True
                else:
                    actions.escalate = True
                yield Event(
                    author=self.name,
                    branch=ctx.branch,
                    actions=actions,
                )
                release_blocker.set()

        class Blocker(BaseAgent):
            async def _run_async_impl(self, ctx):
                blocker_started.set()
                try:
                    await release_blocker.wait()
                    yield Event(author=self.name, branch=ctx.branch)
                finally:
                    blocker_closed.set()

        par = ParallelAgent(
            name="parallel",
            sub_agents=[Controller(name="controller"), Blocker(name="blocker")],
        )
        ctx = make_ctx(session, par)

        events = [event async for event in par.run_async(ctx)]

        assert [event.author for event in events] == ["controller"]
        assert blocker_closed.is_set()
        assert not release_blocker.is_set()
        assert ctx.end_invocation is (control == "end_invocation")

    @pytest.mark.asyncio
    async def test_rejected_parallel_end_event_restores_parent_control(self, session):
        blocker_started = asyncio.Event()
        blocker_closed = asyncio.Event()

        class Ender(BaseAgent):
            async def _run_async_impl(self, ctx):
                await blocker_started.wait()
                ctx.end_invocation = True
                yield Event(author=self.name, branch=ctx.branch)

        class Blocker(BaseAgent):
            async def _run_async_impl(self, ctx):
                blocker_started.set()
                try:
                    await asyncio.Event().wait()
                    yield  # pragma: no cover
                finally:
                    blocker_closed.set()

        par = ParallelAgent(
            name="parallel",
            sub_agents=[Ender(name="ender"), Blocker(name="blocker")],
        )
        ctx = make_ctx(session, par)
        run = par.run_async(ctx)

        event = await anext(run)
        assert event.author == "ender"
        assert ctx.end_invocation is True

        await run.aclose()

        assert ctx.end_invocation is False
        assert blocker_closed.is_set()

    @pytest.mark.asyncio
    async def test_rejected_parallel_event_restores_direct_state(self, session):
        class Writer(BaseAgent):
            async def _run_async_impl(self, ctx):
                ctx.session.state["owned"] = "event"
                yield Event(author=self.name, branch=ctx.branch)

        par = ParallelAgent(
            name="parallel",
            sub_agents=[Writer(name="writer")],
        )
        ctx = make_ctx(session, par)
        run = par.run_async(ctx)

        event = await anext(run)
        assert event.actions.state_delta == {"owned": "event"}
        assert session.state["owned"] == "event"

        await run.aclose()

        assert "owned" not in session.state
        assert not session.state.has_delta

    @pytest.mark.asyncio
    async def test_parallel_state_is_snapshot_isolated(self, session):
        arrived: list[str] = []
        release = asyncio.Event()
        observations: dict[str, object] = {}

        class CoordinatedWriter(BaseAgent):
            key: str
            sibling_key: str

            async def _run_async_impl(self, ctx):
                ctx.session.state[self.key] = self.name
                arrived.append(self.name)
                if len(arrived) == 2:
                    release.set()
                await release.wait()
                observations[self.name] = ctx.session.state.get(self.sibling_key)
                yield Event(author=self.name, branch=ctx.branch)

        par = ParallelAgent(
            name="par",
            sub_agents=[
                CoordinatedWriter(name="left", key="left", sibling_key="right"),
                CoordinatedWriter(name="right", key="right", sibling_key="left"),
            ],
        )

        events = [event async for event in par.run_async(make_ctx(session, par))]

        assert observations == {"left": None, "right": None}
        assert session.state.to_dict() == {"left": "left", "right": "right"}
        assert {event.author: event.actions.state_delta for event in events} == {
            "left": {"left": "left"},
            "right": {"right": "right"},
        }

    @pytest.mark.asyncio
    async def test_parallel_state_conflicts_follow_event_commit_order(self, session):
        release_slow = asyncio.Event()

        class FastWriter(BaseAgent):
            async def _run_async_impl(self, ctx):
                ctx.session.state["result"] = "fast"
                yield Event(author=self.name, branch=ctx.branch)
                release_slow.set()

        class SlowWriter(BaseAgent):
            async def _run_async_impl(self, ctx):
                ctx.session.state["result"] = "slow"
                await release_slow.wait()
                yield Event(author=self.name, branch=ctx.branch)

        par = ParallelAgent(
            name="par",
            sub_agents=[SlowWriter(name="slow"), FastWriter(name="fast")],
        )

        events = [event async for event in par.run_async(make_ctx(session, par))]

        assert [event.author for event in events] == ["fast", "slow"]
        assert [event.actions.state_delta for event in events] == [
            {"result": "fast"},
            {"result": "slow"},
        ]
        assert session.state["result"] == "slow"

    @pytest.mark.asyncio
    async def test_parallel_state_is_persisted_and_replayable_by_runner(self):
        class Writer(BaseAgent):
            key: str

            async def _run_async_impl(self, ctx):
                ctx.session.state[self.key] = self.name
                yield Event(author=self.name, branch=ctx.branch)

        service = InMemorySessionService()
        par = ParallelAgent(
            name="par",
            sub_agents=[Writer(name="left", key="left"), Writer(name="right", key="right")],
        )
        runner = Runner(agent=par, app_name="test", session_service=service)

        events = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="parallel-state",
                message="run",
            )
        ]
        persisted = await service.get_session("test", "u1", "parallel-state")

        assert persisted is not None
        assert persisted.state.to_dict() == {"left": "left", "right": "right"}
        replayed: dict[str, object] = {}
        for event in persisted.events:
            for key, value in event.actions.state_delta.items():
                if value is None:
                    replayed.pop(key, None)
                else:
                    replayed[key] = value
        assert replayed == persisted.state.to_dict()
        assert {event.author for event in events} == {"left", "right"}

    @pytest.mark.asyncio
    async def test_parallel_flushes_state_written_after_final_yield(self, session):
        class TailWriter(BaseAgent):
            async def _run_async_impl(self, ctx):
                yield Event(author=self.name, branch=ctx.branch)
                ctx.session.state["tail"] = "committed"

        par = ParallelAgent(name="par", sub_agents=[TailWriter(name="writer")])

        events = [event async for event in par.run_async(make_ctx(session, par))]

        assert len(events) == 2
        assert events[1].content is None
        assert events[1].actions.state_delta == {"tail": "committed"}
        assert session.state["tail"] == "committed"

    @pytest.mark.asyncio
    async def test_nested_parallel_preserves_descendant_branch(self, session):
        inner = ParallelAgent(
            name="inner",
            sub_agents=[StubAgent(name="leaf")],
        )
        outer = ParallelAgent(name="outer", sub_agents=[inner])

        events = [event async for event in outer.run_async(make_ctx(session, outer))]

        assert [event.branch for event in events] == [
            "outer.inner.inner.leaf",
        ]

    @pytest.mark.asyncio
    async def test_parallel_branch_cannot_mutate_parent_event_history(self, session):
        seed = Event(
            author="user",
            content=Content(role="user", parts=[Part(text="original")]),
        )
        session.events.append(seed)

        class HistoryMutator(BaseAgent):
            async def _run_async_impl(self, ctx):
                ctx.session.events[0].content.parts[0].text = "branch"
                ctx.session.events[0].actions.state_delta["injected"] = True
                ctx.session.events.append(Event(author="branch-only"))
                yield Event(author=self.name, branch=ctx.branch)

        par = ParallelAgent(
            name="parallel",
            sub_agents=[HistoryMutator(name="mutator")],
        )

        events = [event async for event in par.run_async(make_ctx(session, par))]

        assert [event.author for event in events] == ["mutator"]
        assert len(session.events) == 1
        assert session.events[0].content.parts[0].text == "original"
        assert session.events[0].actions.state_delta == {}

    @pytest.mark.asyncio
    async def test_events_stream_before_all_branches_finish(self, session):
        release_slow = asyncio.Event()

        class SlowAgent(BaseAgent):
            async def _run_async_impl(self, ctx):
                await release_slow.wait()
                yield Event(author=self.name, branch=ctx.branch)

        par = ParallelAgent(
            name="par",
            sub_agents=[SlowAgent(name="slow"), StubAgent(name="fast")],
        )
        run = par.run_async(make_ctx(session, par))

        first = await asyncio.wait_for(anext(run), timeout=0.5)
        assert first.author == "fast"

        release_slow.set()
        remaining = [event async for event in run]
        assert [event.author for event in remaining] == ["slow"]

    @pytest.mark.asyncio
    async def test_early_close_cancels_and_closes_all_branches(self, session):
        release_first = asyncio.Event()
        closed = {"first": asyncio.Event(), "second": asyncio.Event()}

        class BlockingAgent(BaseAgent):
            async def _run_async_impl(self, ctx):
                try:
                    if self.name == "first":
                        yield Event(author=self.name, branch=ctx.branch)
                        await release_first.wait()
                    else:
                        await asyncio.Event().wait()
                finally:
                    closed[self.name].set()
                if False:  # pragma: no cover
                    yield

        par = ParallelAgent(
            name="par",
            sub_agents=[BlockingAgent(name="first"), BlockingAgent(name="second")],
        )
        run = par.run_async(make_ctx(session, par))

        assert (await asyncio.wait_for(anext(run), timeout=0.5)).author == "first"
        await asyncio.wait_for(run.aclose(), timeout=0.5)

        assert closed["first"].is_set()
        assert closed["second"].is_set()

    @pytest.mark.asyncio
    async def test_uncooperative_branch_cannot_block_parent_cancellation(
        self,
        session,
        monkeypatch,
        caplog,
    ):
        started = asyncio.Event()
        cancel_seen = asyncio.Event()
        release = asyncio.Event()
        closed = asyncio.Event()

        class SlowCleanupAgent(BaseAgent):
            async def _run_async_impl(self, ctx):
                started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancel_seen.set()
                    await release.wait()
                finally:
                    closed.set()
                if False:  # pragma: no cover
                    yield

        monkeypatch.setattr(ParallelAgent, "branch_shutdown_timeout", 0.01)
        par = ParallelAgent(
            name="par",
            sub_agents=[SlowCleanupAgent(name="slow")],
        )
        run = par.run_async(make_ctx(session, par))
        consumer = asyncio.create_task(anext(run))
        await started.wait()

        consumer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(consumer, timeout=0.5)

        assert cancel_seen.is_set()
        assert not closed.is_set()
        assert "branch task(s) are still stopping" in caplog.text

        release.set()
        await asyncio.wait_for(closed.wait(), timeout=0.5)
        await asyncio.sleep(0)
        assert not [
            task
            for task in asyncio.all_tasks()
            if task.get_name() == "par:slow" and not task.done()
        ]

    @pytest.mark.asyncio
    async def test_repeated_parent_cancellation_keeps_bounded_branch_cleanup(
        self,
        session,
        monkeypatch,
        caplog,
    ):
        started = asyncio.Event()
        cancel_seen = asyncio.Event()
        release = asyncio.Event()
        closed = asyncio.Event()

        class SlowCleanupAgent(BaseAgent):
            async def _run_async_impl(self, ctx):
                started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancel_seen.set()
                    await release.wait()
                finally:
                    closed.set()
                if False:  # pragma: no cover
                    yield

        monkeypatch.setattr(ParallelAgent, "branch_shutdown_timeout", 0.01)
        par = ParallelAgent(
            name="par",
            sub_agents=[SlowCleanupAgent(name="slow")],
        )
        run = par.run_async(make_ctx(session, par))
        consumer = asyncio.create_task(anext(run))
        await started.wait()

        consumer.cancel()
        await cancel_seen.wait()
        consumer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(consumer, timeout=0.5)

        assert "branch task(s) are still stopping" in caplog.text

        release.set()
        await asyncio.wait_for(closed.wait(), timeout=0.5)

    @pytest.mark.asyncio
    async def test_empty_parallel(self, session):
        par = ParallelAgent(name="empty", sub_agents=[])
        ctx = make_ctx(session, par)

        events = []
        async for event in par.run_async(ctx):
            events.append(event)

        assert events == []

    @pytest.mark.asyncio
    async def test_error_in_sub_agent(self, session):
        """If a sub-agent raises, other agents should still run."""

        class FailingAgent(BaseAgent):
            async def _run_async_impl(self, ctx):
                ctx.session.state["failed_write"] = "must not commit"
                raise RuntimeError("boom")
                yield  # pragma: no cover

        good = StubAgent(name="good")
        bad = FailingAgent(name="bad")
        par = ParallelAgent(name="par", sub_agents=[good, bad])
        ctx = make_ctx(session, par)

        events = []
        async for event in par.run_async(ctx):
            events.append(event)

        # Should have good agent's event + error event for bad agent
        assert any(e.author == "good" for e in events)
        failures = [e for e in events if e.error_code == "PARALLEL_ERROR"]
        assert failures
        assert "boom" not in (failures[0].error_message or "")
        assert failures[0].error_details == {
            "failed_agent": "bad",
            "error_kind": "RuntimeError",
        }
        assert failures[0].branch == "par.bad"
        assert failures[0].actions.state_delta == {}
        assert "failed_write" not in session.state

    @pytest.mark.asyncio
    async def test_cancelled_sub_agent_propagates_cancellation(self, session):
        class CancelledAgent(BaseAgent):
            async def _run_async_impl(self, ctx):
                raise asyncio.CancelledError
                yield  # pragma: no cover

        par = ParallelAgent(
            name="par",
            sub_agents=[StubAgent(name="good"), CancelledAgent(name="cancelled")],
        )

        with pytest.raises(asyncio.CancelledError):
            async for _ in par.run_async(make_ctx(session, par)):
                pass


# ---------------------------------------------------------------------------
# LoopAgent
# ---------------------------------------------------------------------------


class TestLoopAgent:
    @pytest.mark.parametrize(
        "value",
        [True, False, "3", 3.0, None, 0, -1],
    )
    def test_max_iterations_requires_positive_integer(self, value):
        with pytest.raises(ValueError, match="positive integer"):
            LoopAgent(name="loop", max_iterations=value)

    @pytest.mark.asyncio
    async def test_post_construction_invalid_max_iterations_fails_before_work(
        self,
        session,
    ):
        calls: list[str] = []

        class TrackingAgent(BaseAgent):
            async def _run_async_impl(self, ctx):
                calls.append(self.name)
                yield Event(author=self.name)

        child = TrackingAgent(name="child")
        loop = LoopAgent(name="loop", sub_agents=[child], max_iterations=1)
        loop.max_iterations = 0

        with pytest.raises(ValueError, match="positive integer"):
            async for _ in loop.run_async(make_ctx(session, loop)):
                pass

        assert calls == []

    @pytest.mark.asyncio
    async def test_basic_loop(self, session):
        counter = CountingAgent(name="counter")
        checker = ConditionalEscalateAgent(name="checker", threshold=3)
        loop = LoopAgent(name="loop", sub_agents=[counter, checker], max_iterations=10)
        ctx = make_ctx(session, loop)

        events = []
        async for event in loop.run_async(ctx):
            events.append(event)

        # Should run 3 iterations: count goes 1→2→3, then checker escalates
        assert session.state["count"] == 3
        assert any(e.actions and e.actions.escalate for e in events)

    @pytest.mark.asyncio
    async def test_max_iterations(self, session):
        counter = CountingAgent(name="counter")
        loop = LoopAgent(name="loop", sub_agents=[counter], max_iterations=5)
        ctx = make_ctx(session, loop)

        events = []
        async for event in loop.run_async(ctx):
            events.append(event)

        assert session.state["count"] == 5
        assert len(events) == 5

    @pytest.mark.asyncio
    async def test_immediate_escalate(self, session):
        escalator = EscalatingAgent(name="stop")
        after = StubAgent(name="never")
        loop = LoopAgent(name="loop", sub_agents=[escalator, after], max_iterations=5)
        ctx = make_ctx(session, loop)

        events = []
        async for event in loop.run_async(ctx):
            events.append(event)

        # Should stop after first sub-agent escalates
        assert len(events) == 1
        assert events[0].author == "stop"

    @pytest.mark.asyncio
    async def test_empty_loop(self, session):
        loop = LoopAgent(name="loop", sub_agents=[], max_iterations=3)
        ctx = make_ctx(session, loop)

        events = []
        async for event in loop.run_async(ctx):
            events.append(event)

        assert events == []
