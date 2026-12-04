"""BaseAgent — abstract base class for all agent types."""

from __future__ import annotations

import inspect
import logging
import warnings
from abc import abstractmethod
from copy import deepcopy
from contextlib import aclosing
from pathlib import Path
from typing import TYPE_CHECKING, Any, AsyncGenerator, Awaitable, Callable, Iterable, Literal, Optional

from pydantic import BaseModel, Field, PrivateAttr, field_validator, model_validator

from ..events.event import Content, Event
from ..naming import validate_runtime_agent_name
from .recovery import RecoveryCallback

if TYPE_CHECKING:
    from .invocation_context import InvocationContext

logger = logging.getLogger(__name__)
_UNSET = object()

# Callback type aliases
BeforeAgentCallback = Callable[
    ...,
    Optional[Content] | Awaitable[Optional[Content]],
]
AfterAgentCallback = BeforeAgentCallback
# Host -> Agent policy hook run after the host has recorded a human cancel of a run
# (keyword arguments: session_id, run_id, error_code; returns a small outcome dict).
CancelCallback = Callable[..., Any]


class AmbiguousAgentNameError(LookupError):
    """Raised when a name matches multiple immutable Agent-tree paths."""

    def __init__(self, name: str, paths: Iterable[str]) -> None:
        self.name = name
        self.paths = tuple(paths)
        super().__init__(
            f"Agent name `{name}` is ambiguous; use one of: "
            + ", ".join(self.paths)
        )


class _ReadOnlyAgentList(list["BaseAgent"]):
    """List-compatible construction result that rejects public tree mutation."""

    @staticmethod
    def _reject(*_args, **_kwargs):
        raise TypeError(
            "Agent sub_agents are immutable after construction; rebuild the tree"
        )

    __setitem__ = _reject
    __delitem__ = _reject
    __iadd__ = _reject
    __imul__ = _reject
    append = _reject
    clear = _reject
    extend = _reject
    insert = _reject
    pop = _reject
    remove = _reject
    reverse = _reject
    sort = _reject

    def __deepcopy__(self, memo):
        return type(self)(deepcopy(list(self), memo))


async def _maybe_await(value):
    """Await callback results without requiring every callback to be async."""
    if inspect.isawaitable(value):
        return await value
    return value


async def _invoke_callback(
    callback,
    *args,
    state,
    invocation_context=None,
    result_validator=None,
    state_checkpoint=None,
    previous_end_invocation=_UNSET,
):
    """Run a callback against an isolated runtime view.

    Session State remains transaction-owned by the live invocation, while
    structural context changes stay local. ``end_invocation`` is the only
    supported control value copied back after a valid callback result.
    """
    checkpoint = (
        state_checkpoint
        if state_checkpoint is not None
        else state._checkpoint()
    )
    previous_end = (
        previous_end_invocation
        if previous_end_invocation is not _UNSET
        else (
            invocation_context.end_invocation
            if invocation_context is not None
            else None
        )
    )
    callback_args = args
    callback_context = None
    if (
        invocation_context is not None
        and args
        and args[0] is invocation_context
    ):
        isolated_context = invocation_context._isolated_for_extension(
            share_state=True
        )
        from .context import CallbackContext

        callback_context = CallbackContext(
            isolated_context,
            agent_name=isolated_context.agent.name,
        )
        callback_args = (callback_context, *args[1:])
    try:
        result = await _maybe_await(callback(*callback_args))
        if result_validator is not None:
            result = result_validator(result)
        if callback_context is not None:
            invocation_context.end_invocation = callback_context.end_invocation
        return result
    except BaseException:
        state._restore_checkpoint(checkpoint)
        if invocation_context is not None:
            invocation_context.end_invocation = previous_end
        raise


def _require_callback_content(result, *, callback_name: str) -> Content | None:
    """Keep callback return validation inside the rollback boundary."""
    if result is not None and not isinstance(result, Content):
        raise TypeError(
            f"{callback_name} must return Content or None, "
            f"got {type(result).__name__}"
        )
    return result


class BaseAgent(BaseModel):
    """Base class for all agents.

    Subclasses must implement :meth:`_run_async_impl` which contains
    the agent-specific execution logic.
    """

    model_config = {"arbitrary_types_allowed": True, "extra": "forbid"}

    name: str
    """Stable identifier within the agent tree."""

    description: str = ""
    """Human-readable summary, used by other agents for routing decisions."""

    engine_backend: Literal['soulrun'] | None = Field(default=None, exclude=True)
    """Explicit package integration; None retains directory-based engine discovery."""

    parent_agent: Optional["BaseAgent"] = Field(
        default=None,
        exclude=True,
        init=False,
    )
    """Set automatically when this agent is added as a sub-agent."""

    sub_agents: list["BaseAgent"] = Field(default_factory=list)
    """Child agents that this agent can delegate to."""

    before_agent_callback: Optional[BeforeAgentCallback] = Field(default=None, exclude=True)
    after_agent_callback: Optional[AfterAgentCallback] = Field(default=None, exclude=True)
    recovery_callback: Optional[RecoveryCallback] = Field(default=None, exclude=True)
    """Optional Agent-owned policy for checkpoint-safe transport recovery."""
    cancel_callback: Optional[CancelCallback] = Field(default=None, exclude=True)
    """Optional Agent-owned policy the host runs after it cancels a run (engine run reconciliation)."""
    _tree_sealed: bool = PrivateAttr(default=False)
    _engine_data_root: Path | None = PrivateAttr(default=None)

    def __setattr__(self, name: str, value) -> None:
        if name in {"sub_agents", "parent_agent"} and getattr(
            self,
            "_tree_sealed",
            False,
        ):
            raise AttributeError(
                f"{name} is managed by immutable Agent-tree construction"
            )
        super().__setattr__(name, value)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, name: str) -> str:
        """Keep routing identifiers unambiguous across every construction path."""
        return validate_runtime_agent_name(name)

    @model_validator(mode="before")
    @classmethod
    def _reject_parent_agent_input(cls, data):
        """Keep parent ownership internal to Agent-tree construction."""
        if isinstance(data, dict) and "parent_agent" in data:
            raise ValueError(
                "parent_agent is managed automatically through sub_agents"
            )
        return data

    def model_post_init(self, _context) -> None:
        """Validate the complete subtree, then attach direct children atomically."""
        self._validate_sub_agent_ownership()
        for sub in self.sub_agents:
            sub._set_parent_agent_internal(self)
        self._set_sub_agents_internal(self.sub_agents)
        self._tree_sealed = True

    def _set_parent_agent_internal(self, parent: Optional["BaseAgent"]) -> None:
        """Attach ownership during validated construction or snapshot cloning."""
        object.__setattr__(self, "parent_agent", parent)

    def _set_sub_agents_internal(self, children: Iterable["BaseAgent"]) -> None:
        """Install a read-only edge list after internal ownership validation."""
        object.__setattr__(self, "sub_agents", _ReadOnlyAgentList(children))

    def _validate_sub_agent_ownership(self) -> None:
        """Reject cycles, shared instances, and already-owned child roots."""
        seen = {id(self)}
        for direct_child in self.sub_agents:
            stack = [(direct_child, None)]
            while stack:
                agent, expected_parent = stack.pop()
                identity = id(agent)
                if identity in seen:
                    raise ValueError(
                        "An Agent instance may appear only once in an Agent tree"
                    )
                seen.add(identity)

                if agent.parent_agent is not expected_parent:
                    if expected_parent is None:
                        raise ValueError(
                            f"Agent `{agent.name}` already belongs to a parent Agent"
                        )
                    raise ValueError(
                        f"Agent `{agent.name}` has inconsistent parent ownership"
                    )

                stack.extend(
                    (child, agent) for child in reversed(agent.sub_agents)
                )

    # ------------------------------------------------------------------
    # Public entry point (final — do not override)
    # ------------------------------------------------------------------

    async def run_async(
        self, ctx: "InvocationContext"
    ) -> AsyncGenerator[Event, None]:
        """Run this agent within *ctx* and yield events.

        Handles before/after callbacks automatically.  Subclasses should
        only override :meth:`_run_async_impl`.
        """
        previous_agent = ctx.agent
        ctx.agent = self
        try:
            if ctx.end_invocation:
                return

            self._validate_direct_sub_agent_ownership()
            if previous_agent is self:
                self.root_agent._validate_attached_agent_tree()

            # Bind the native SID before callbacks/instructions can prepare or answer a gate.
            from ..engine_identity import claim_context
            await claim_context(ctx)

            # --- before_agent_callback ---
            if self.before_agent_callback:
                callback_checkpoint = ctx.session.state._checkpoint()
                previous_end_invocation = ctx.end_invocation
                result = await _invoke_callback(
                    self.before_agent_callback,
                    ctx,
                    state=ctx.session.state,
                    invocation_context=ctx,
                    result_validator=lambda value: _require_callback_content(
                        value,
                        callback_name="before_agent_callback",
                    ),
                    state_checkpoint=callback_checkpoint,
                    previous_end_invocation=previous_end_invocation,
                )
                if result is not None:
                    event = self._callback_event(ctx, result, stage="before")
                    async with aclosing(self._deliver_callback_event(
                        ctx,
                        event,
                        callback_checkpoint,
                        previous_end_invocation,
                    )) as delivery:
                        async for delivered_event in delivery:
                            yield delivered_event
                    return
                if self._has_pending_state(ctx):
                    event = self._callback_event(ctx, stage="before")
                    async with aclosing(self._deliver_callback_event(
                        ctx,
                        event,
                        callback_checkpoint,
                        previous_end_invocation,
                    )) as delivery:
                        async for delivered_event in delivery:
                            yield delivered_event
                if ctx.end_invocation:
                    return

            # --- core execution ---
            async with aclosing(self._run_core_transaction(ctx)) as core_run:
                async for event in core_run:
                    yield event

            if ctx.end_invocation:
                if self.after_agent_callback:
                    # cache/196: an abnormally-ended invocation silently skipped
                    # post-turn observation even when the final response had
                    # already been delivered. Keep the skip, name it loudly.
                    logger.warning(
                        "after_agent_callback skipped: invocation ended early "
                        "(agent %s)", getattr(self, "name", "?")
                    )
                return

            # --- after_agent_callback ---
            if self.after_agent_callback:
                callback_checkpoint = ctx.session.state._checkpoint()
                previous_end_invocation = ctx.end_invocation
                result = await _invoke_callback(
                    self.after_agent_callback,
                    ctx,
                    state=ctx.session.state,
                    invocation_context=ctx,
                    result_validator=lambda value: _require_callback_content(
                        value,
                        callback_name="after_agent_callback",
                    ),
                    state_checkpoint=callback_checkpoint,
                    previous_end_invocation=previous_end_invocation,
                )
                if result is not None:
                    event = self._callback_event(ctx, result, stage="after")
                    async with aclosing(self._deliver_callback_event(
                        ctx,
                        event,
                        callback_checkpoint,
                        previous_end_invocation,
                    )) as delivery:
                        async for delivered_event in delivery:
                            yield delivered_event
                elif self._has_pending_state(ctx):
                    event = self._callback_event(ctx, stage="after")
                    async with aclosing(self._deliver_callback_event(
                        ctx,
                        event,
                        callback_checkpoint,
                        previous_end_invocation,
                    )) as delivery:
                        async for delivered_event in delivery:
                            yield delivered_event
        except Exception as exc:
            await self._publish_agent_error(ctx, exc)
            raise
        finally:
            ctx.agent = previous_agent

    async def _run_core_transaction(
        self,
        ctx: "InvocationContext",
    ) -> AsyncGenerator[Event, None]:
        """Own uncommitted State until a full Event or normal completion."""
        state = ctx.session.state
        checkpoint = state._checkpoint()
        try:
            async with aclosing(self._run_async_impl(ctx)) as agent_run:
                async for event in agent_run:
                    yield event
                    # A SessionService clears pending State after accepting a
                    # non-partial Event. Capture that durable boundary before
                    # custom code resumes and can perform more writes.
                    if not state.has_delta:
                        checkpoint = state._checkpoint()

            if ctx.session_service is not None and state.has_delta:
                # Keep the delta pending while yielding. A failed durable
                # append can then restore it and this transaction can roll it
                # back; a direct consumer commits it when requesting the next
                # item from the generator.
                state_event = Event(
                    author=self.name,
                    invocation_id=ctx.invocation_id,
                    branch=ctx.branch,
                    internal=True,
                )
                state_event.actions.state_delta.update(state._peek_delta())
                yield state_event
                if state.has_delta:
                    state.commit_delta()
                checkpoint = state._checkpoint()
        except BaseException:
            # Closing a managed run after a successfully appended Event occurs
            # while this generator is suspended at ``yield``. In that case the
            # SessionService has already cleared the delta, so retain its live
            # committed state. Otherwise discard only unowned core writes.
            if not state.has_delta:
                checkpoint = state._checkpoint()
            state._restore_checkpoint(checkpoint)
            raise

    def _callback_event(
        self,
        ctx: "InvocationContext",
        content: Content | None = None,
        *,
        stage: str,
    ) -> Event:
        """Build a callback event with the active invocation metadata."""
        event = Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            branch=ctx.branch,
            content=(
                content.model_copy(deep=True)
                if content is not None
                else None
            ),
        )
        pending_delta = ctx.session.state._peek_delta()
        if pending_delta:
            event.actions.state_delta.update(pending_delta)
        return event

    @staticmethod
    async def _deliver_callback_event(
        ctx: "InvocationContext",
        event: Event,
        checkpoint,
        previous_end_invocation: bool,
    ) -> AsyncGenerator[Event, None]:
        """Transfer callback State ownership only after Event delivery."""
        state = ctx.session.state
        try:
            yield event
            # A direct consumer has no SessionService to clear the pending
            # delta. Completing the yield transfers ownership to the Event.
            if state.has_delta:
                state.commit_delta()
        except BaseException:
            # A managed SessionService clears the delta only after accepting
            # the Event. If it remains pending, delivery failed or the direct
            # consumer closed before accepting ownership.
            if state.has_delta:
                state._restore_checkpoint(checkpoint)
                ctx.end_invocation = previous_end_invocation
            raise

    @staticmethod
    def _has_pending_state(ctx: "InvocationContext") -> bool:
        """Whether callback state writes need an event-sourcing boundary."""
        return ctx.session.state.has_delta

    async def _publish_agent_error(
        self,
        ctx: "InvocationContext",
        error: Exception,
    ) -> None:
        """Notify EventBus observers without exposing or masking the error."""
        if ctx.bus is None:
            return
        from ..bus.events import AGENT_ERROR, BusEvent

        try:
            await ctx.bus.publish(BusEvent(
                type=AGENT_ERROR,
                data={
                    "agent": self.name,
                    "branch": ctx.branch,
                    "error_kind": type(error).__name__,
                    "invocation_id": ctx.invocation_id,
                },
                source=self.name,
            ))
        except Exception as publish_error:
            logger.warning(
                "Failed to publish agent.error for %s: %s",
                self.name,
                type(publish_error).__name__,
            )

    # ------------------------------------------------------------------
    # Abstract — subclasses implement this
    # ------------------------------------------------------------------

    @abstractmethod
    async def _run_async_impl(
        self, ctx: "InvocationContext"
    ) -> AsyncGenerator[Event, None]:
        """Core agent logic.  Yield :class:`Event` instances."""
        ...
        # Make this an async generator
        if False:  # pragma: no cover
            yield  # type: ignore[misc]

    # ------------------------------------------------------------------
    # Tree navigation helpers
    # ------------------------------------------------------------------

    def _validate_direct_sub_agent_ownership(self) -> None:
        """Fail closed if trusted code mutates direct tree edges after init."""
        seen = {id(self)}
        for child in self.sub_agents:
            identity = id(child)
            if identity in seen:
                raise RuntimeError(
                    "Agent tree contains a cycle or shared Agent instance"
                )
            seen.add(identity)
            if child.parent_agent is not self:
                raise RuntimeError(
                    "Agent tree contains inconsistent parent ownership"
                )

    def _validate_attached_agent_tree(self) -> None:
        """Validate all attached edges once at a top-level Agent entry."""
        seen: set[int] = set()
        stack = [(self, None)]
        while stack:
            agent, expected_parent = stack.pop()
            identity = id(agent)
            if identity in seen:
                raise RuntimeError(
                    "Agent tree contains a cycle or shared Agent instance"
                )
            seen.add(identity)
            if agent.parent_agent is not expected_parent:
                raise RuntimeError(
                    "Agent tree contains inconsistent parent ownership"
                )
            stack.extend(
                (child, agent) for child in reversed(agent.sub_agents)
            )

    @property
    def root_agent(self) -> "BaseAgent":
        """Walk up the parent chain to find the root."""
        agent = self
        seen: set[int] = set()
        while True:
            identity = id(agent)
            if identity in seen:
                raise RuntimeError("Agent parent chain contains a cycle")
            seen.add(identity)
            if agent.parent_agent is None:
                return agent
            agent = agent.parent_agent

    @property
    def agent_path(self) -> str:
        """Return a stable root-relative path with duplicate siblings indexed."""
        chain: list[BaseAgent] = []
        agent = self
        seen: set[int] = set()
        while True:
            identity = id(agent)
            if identity in seen:
                raise RuntimeError("Agent parent chain contains a cycle")
            seen.add(identity)
            chain.append(agent)
            if agent.parent_agent is None:
                break
            agent = agent.parent_agent
        chain.reverse()

        segments = [chain[0].name]
        for parent, child in zip(chain, chain[1:], strict=False):
            segments.append(parent._child_path_segment(child))
        return "/".join(segments)

    def _child_path_segment(self, child: "BaseAgent") -> str:
        matching = [agent for agent in self.sub_agents if agent.name == child.name]
        child_index = next(
            (index for index, agent in enumerate(matching) if agent is child),
            None,
        )
        if child_index is None:
            raise RuntimeError("Agent tree contains inconsistent parent ownership")
        if len(matching) == 1:
            return child.name
        return f"{child.name}@{child_index + 1}"

    def find_agents(self, name: str) -> tuple["BaseAgent", ...]:
        """Return every name match in deterministic depth-first path order."""
        matches: list[BaseAgent] = []
        seen: set[int] = set()
        stack = [self.root_agent]
        while stack:
            agent = stack.pop()
            identity = id(agent)
            if identity in seen:
                raise RuntimeError(
                    "Agent tree contains a cycle or shared Agent instance"
                )
            seen.add(identity)
            if agent.name == name:
                matches.append(agent)
            stack.extend(reversed(agent.sub_agents))
        return tuple(matches)

    def resolve_agent(self, name: str) -> Optional["BaseAgent"]:
        """Resolve one unique name or raise with stable disambiguation paths."""
        matches = self.find_agents(name)
        if len(matches) > 1:
            raise AmbiguousAgentNameError(
                name,
                (agent.agent_path for agent in matches),
            )
        return matches[0] if matches else None

    def find_agent_by_path(self, path: str) -> Optional["BaseAgent"]:
        """Resolve an absolute stable path such as ``root/team/worker@2``."""
        if not isinstance(path, str) or not path or path != path.strip("/"):
            return None
        segments = path.split("/")
        root = self.root_agent
        if not segments or segments[0] != root.name:
            return None
        current = root
        for segment in segments[1:]:
            matches = [
                child
                for child in current.sub_agents
                if current._child_path_segment(child) == segment
            ]
            if len(matches) != 1:
                return None
            current = matches[0]
        return current

    def find_agent(self, name: str) -> Optional["BaseAgent"]:
        """Compatibility name lookup; ambiguous names warn until v1.0."""
        matches = self.find_agents(name)
        if len(matches) > 1:
            warnings.warn(
                "find_agent(name) is ambiguous and will raise in SoulBot v1.0; "
                "use find_agent_by_path(path) or resolve_agent(name)",
                FutureWarning,
                stacklevel=2,
            )
        return matches[0] if matches else None

    def find_sub_agent(self, name: str) -> Optional["BaseAgent"]:
        """Search only within direct and indirect sub-agents."""
        seen = {id(self)}
        stack = list(reversed(self.sub_agents))
        while stack:
            agent = stack.pop()
            identity = id(agent)
            if identity in seen:
                raise RuntimeError(
                    "Agent tree contains a cycle or shared Agent instance"
                )
            seen.add(identity)
            if agent.name == name:
                return agent
            stack.extend(reversed(agent.sub_agents))
        return None

    def _find_in_subtree(self, name: str) -> Optional["BaseAgent"]:
        seen: set[int] = set()
        stack = [self]
        while stack:
            agent = stack.pop()
            identity = id(agent)
            if identity in seen:
                raise RuntimeError(
                    "Agent tree contains a cycle or shared Agent instance"
                )
            seen.add(identity)
            if agent.name == name:
                return agent
            stack.extend(reversed(agent.sub_agents))
        return None
