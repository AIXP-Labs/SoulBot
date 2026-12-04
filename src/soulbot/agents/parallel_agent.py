"""ParallelAgent — executes sub-agents concurrently with branch isolation."""

from __future__ import annotations

import asyncio
import copy
import logging
import math
from collections import Counter
from contextlib import aclosing
from typing import AsyncGenerator, ClassVar

from ..events.event import Event
from ..privacy import public_exception_summary
from ..sessions._state_transaction import _StateTransaction
from ..sessions.state import State
from .base_agent import BaseAgent
from .invocation_context import InvocationContext

_BRANCH_DONE = object()
_BRANCH_CANCELLED = object()
_BRANCH_END_INVOCATION = object()
DEFAULT_BRANCH_SHUTDOWN_TIMEOUT: float = 5.0

logger = logging.getLogger(__name__)
_detached_branch_tasks: set[asyncio.Task[None]] = set()


def _observe_detached_branch(task: asyncio.Task[None]) -> None:
    """Release and observe a branch that exceeded its shutdown budget."""
    _detached_branch_tasks.discard(task)
    if task.cancelled():
        return
    try:
        task.result()
    except BaseException as exc:
        logger.warning(
            "Detached parallel branch %s later failed: %s",
            task.get_name(),
            public_exception_summary(exc),
        )


class ParallelAgent(BaseAgent):
    """Execute sub-agents in parallel, each in an isolated branch.

    Each sub-agent receives a copy of the invocation context with a unique
    ``branch`` identifier plus isolated State, history, RunConfig, and mutable
    context values. State deltas are committed in yielded-event order, so a
    branch never observes a sibling's uncommitted writes.

    Events are yielded as branches produce them. Each branch may have at most
    one unconsumed event, providing bounded backpressure to fast producers.
    An accepted ``end_invocation`` or escalation event stops sibling branches.

    Example::

        parallel = ParallelAgent(
            name="research",
            sub_agents=[web_searcher, db_searcher, api_searcher],
        )
    """

    branch_shutdown_timeout: ClassVar[float] = DEFAULT_BRANCH_SHUTDOWN_TIMEOUT

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        if not self.sub_agents:
            return

        ctx.enforce_parallel_branch_limit(len(self.sub_agents))
        shutdown_timeout = self._validated_branch_shutdown_timeout()
        shutdown_signal = asyncio.Event()
        queue: asyncio.Queue[
            tuple[object, asyncio.Event | None, bool]
        ] = asyncio.Queue()
        branches = self._create_branch_contexts(ctx)

        tasks = [
            asyncio.create_task(
                self._run_branch(agent, branch_ctx, queue, shutdown_signal),
                name=f"{self.name}:{agent.name}",
            )
            for agent, branch_ctx in branches
        ]
        task_results: list[object] = []
        controlled_stop = False
        try:
            completed = 0
            while completed < len(branches):
                item, resume_signal, end_invocation = await queue.get()
                if item is _BRANCH_DONE:
                    completed += 1
                    continue
                if item is _BRANCH_CANCELLED:
                    # asyncio task groups treat a child-only cancellation as
                    # successful. Raise in the consumer so cancellation remains
                    # control flow and every sibling branch is stopped.
                    raise asyncio.CancelledError
                if item is _BRANCH_END_INVOCATION:
                    ctx.end_invocation = True
                    controlled_stop = True
                    break

                event = item
                assert isinstance(event, Event)
                assert resume_signal is not None
                state_checkpoint = None
                previous_end_invocation = ctx.end_invocation
                try:
                    if (
                        ctx.session_service is None
                        and not event.partial
                        and event.actions.state_delta
                    ):
                        # Direct Agent consumers have no Runner to apply actions.
                        # Keep the delta provisional until they accept the Event.
                        state_checkpoint = ctx.session.state._checkpoint()
                        ctx.session.state.apply_delta(
                            copy.deepcopy(event.actions.state_delta)
                        )
                    if end_invocation:
                        ctx.end_invocation = True
                    yield event
                except BaseException:
                    if state_checkpoint is not None:
                        ctx.session.state._restore_checkpoint(state_checkpoint)
                    if end_invocation:
                        ctx.end_invocation = previous_end_invocation
                    raise
                finally:
                    # Also release the producer when the caller closes this
                    # async generator while it is suspended at ``yield``.
                    resume_signal.set()
                if end_invocation or bool(event.actions.escalate):
                    controlled_stop = True
                    break
        finally:
            shutdown_signal.set()
            for task in tasks:
                if not task.done():
                    task.cancel()
            shutdown_waiter = asyncio.create_task(
                asyncio.wait(tasks, timeout=shutdown_timeout),
                name=f"{self.name}:branch-shutdown",
            )
            cleanup_cancellation: asyncio.CancelledError | None = None
            while not shutdown_waiter.done():
                try:
                    await asyncio.shield(shutdown_waiter)
                except asyncio.CancelledError as exc:
                    # Repeated parent cancellation must not bypass the bounded
                    # wait and orphan branches before they are observed.
                    if cleanup_cancellation is None:
                        cleanup_cancellation = exc
            done, pending = shutdown_waiter.result()
            for task in done:
                try:
                    task_results.append(task.result())
                except BaseException as exc:
                    task_results.append(exc)
            if pending:
                logger.warning(
                    "Parallel agent %s shutdown timed out after %.1fs; %d "
                    "branch task(s) are still stopping",
                    self.name,
                    shutdown_timeout,
                    len(pending),
                )
                for task in pending:
                    _detached_branch_tasks.add(task)
                    task.add_done_callback(_observe_detached_branch)
            if cleanup_cancellation is not None:
                raise cleanup_cancellation

        # Normal branch exceptions are converted to PARALLEL_ERROR events in
        # _run_branch. Preserve any BaseException raised by custom code rather
        # than silently treating an abnormal task exit as successful.
        for result in task_results:
            if isinstance(result, BaseException):
                if controlled_stop and isinstance(result, asyncio.CancelledError):
                    continue
                raise result

    def _create_branch_contexts(
        self,
        parent_ctx: InvocationContext,
    ) -> list[tuple[BaseAgent, InvocationContext]]:
        """Create stable, hierarchical, unique contexts for direct branches."""
        totals = Counter(agent.name for agent in self.sub_agents)
        occurrences: Counter[str] = Counter()
        branches: list[tuple[BaseAgent, InvocationContext]] = []

        for agent in self.sub_agents:
            occurrences[agent.name] += 1
            agent_segment = agent.name
            if totals[agent.name] > 1:
                agent_segment = f"{agent_segment}@{occurrences[agent.name]}"
            branch_suffix = f"{self.name}.{agent_segment}"
            branch = f"{parent_ctx.branch}.{branch_suffix}" if parent_ctx.branch else branch_suffix
            branch_session = parent_ctx.session.model_copy(
                update={
                    "state": State(copy.deepcopy(parent_ctx.session.state.to_dict())),
                    "events": copy.deepcopy(parent_ctx.session.events),
                }
            )
            branch_ctx = parent_ctx.model_copy(
                update={
                    "branch": branch,
                    "session": branch_session,
                    "run_config": parent_ctx.run_config._detached_copy(),
                }
            )
            branches.append((agent, branch_ctx))
        return branches

    async def _run_branch(
        self,
        agent: BaseAgent,
        branch_ctx: InvocationContext,
        queue: asyncio.Queue[tuple[object, asyncio.Event | None, bool]],
        shutdown_signal: asyncio.Event,
    ) -> None:
        """Stream one isolated branch into the merge queue."""
        state_transaction = _StateTransaction(branch_ctx.session.state)
        try:
            async with aclosing(agent.run_async(branch_ctx)) as agent_run:
                async for event in agent_run:
                    if shutdown_signal.is_set():
                        return
                    self._scope_event_branch(event, branch_ctx.branch)
                    if not event.partial:
                        event.actions.state_delta = state_transaction.commit(
                            event.actions.state_delta
                        )
                    await self._put_event(
                        queue,
                        event,
                        end_invocation=branch_ctx.end_invocation,
                    )
                    if branch_ctx.end_invocation or bool(event.actions.escalate):
                        return

            if shutdown_signal.is_set():
                return

            # Preserve state written after the branch's final yield. A
            # content-free event gives the Runner an event-sourcing boundary.
            state_event = Event(
                author=agent.name,
                invocation_id=branch_ctx.invocation_id,
                branch=branch_ctx.branch,
            )
            if state_transaction.has_changes:
                state_event.actions.state_delta = state_transaction.commit({})
                await self._put_event(
                    queue,
                    state_event,
                    end_invocation=branch_ctx.end_invocation,
                )
                return
            if branch_ctx.end_invocation:
                queue.put_nowait((_BRANCH_END_INVOCATION, None, True))
        except asyncio.CancelledError:
            if not shutdown_signal.is_set():
                queue.put_nowait((_BRANCH_CANCELLED, None, False))
            raise
        except Exception as exc:
            if shutdown_signal.is_set():
                return
            await self._put_event(
                queue,
                Event(
                    author=self.name,
                    invocation_id=branch_ctx.invocation_id,
                    branch=branch_ctx.branch,
                    error_code="PARALLEL_ERROR",
                    error_message=(
                        f"Sub-agent '{agent.name}' failed: {public_exception_summary(exc)}"
                    ),
                    error_details={
                        "failed_agent": agent.name,
                        "error_kind": type(exc).__name__,
                    },
                ),
            )
        finally:
            queue.put_nowait((_BRANCH_DONE, None, False))

    def _validated_branch_shutdown_timeout(self) -> float:
        try:
            timeout = float(self.branch_shutdown_timeout)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "Parallel branch shutdown timeout must be a positive finite number"
            ) from exc
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError(
                "Parallel branch shutdown timeout must be a positive finite number"
            )
        return timeout

    @staticmethod
    async def _put_event(
        queue: asyncio.Queue[tuple[object, asyncio.Event | None, bool]],
        event: Event,
        *,
        end_invocation: bool = False,
    ) -> None:
        resume_signal = asyncio.Event()
        await queue.put((event, resume_signal, end_invocation))
        await resume_signal.wait()

    @staticmethod
    def _scope_event_branch(event: Event, branch: str | None) -> None:
        """Keep nested descendants while rejecting an unrelated branch path."""
        if branch is None:
            return
        if event.branch == branch or (
            event.branch is not None and event.branch.startswith(f"{branch}.")
        ):
            return
        event.branch = branch
