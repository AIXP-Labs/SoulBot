"""InvocationContext — per-invocation state shared across agents."""

from __future__ import annotations

import copy
import math
import uuid
from collections.abc import Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal, Optional

from pydantic import BaseModel, Field, PrivateAttr, computed_field, field_validator

from ..artifacts.base_artifact_service import BaseArtifactService
from ..observability.invocation_budget_metrics import (
    record_invocation_budget_decision,
)
from ..input_origin import InputOrigin
from ..sessions.base_session_service import BaseSessionService
from ..sessions.session import Session
from ..sessions.state import State
from .base_agent import BaseAgent

if TYPE_CHECKING:
    from ..events.event import Event


class LlmCallsLimitExceededError(RuntimeError):
    """Raised when one invocation exceeds its configured LLM call budget."""


class InvocationBudgetExceededError(RuntimeError):
    """Raised before work allocation would exceed an invocation budget."""

    def __init__(
        self,
        resource: str,
        *,
        requested: int,
        consumed: int,
        limit: int,
    ) -> None:
        self.resource = resource
        self.requested = requested
        self.consumed = consumed
        self.limit = limit
        super().__init__(
            f"Invocation {resource} budget exceeded "
            f"(requested={requested}, consumed={consumed}, limit={limit})"
        )


class HistoryTokenBudgetExceededError(InvocationBudgetExceededError):
    """Raised when mandatory prompt components exceed the history budget."""

    def __init__(
        self,
        component: str,
        *,
        requested: int,
        consumed: int,
        limit: int,
    ) -> None:
        self.component = component
        super().__init__(
            "history_tokens",
            requested=requested,
            consumed=consumed,
            limit=limit,
        )


class NestedEventLimitExceededError(RuntimeError):
    """Raised when delegated audit events exceed an invocation budget."""

    def __init__(self, limit_name: str, limit: int) -> None:
        self.limit_name = limit_name
        self.limit = limit
        super().__init__(f"Nested event {limit_name} limit ({limit}) exceeded")


class _InvocationCostManager:
    """Mutable invocation-wide counters shared by shallow context copies."""

    def __init__(
        self,
        llm_call_count: int = 0,
        tool_call_count: int = 0,
    ) -> None:
        self._llm_call_count = llm_call_count
        self._tool_call_count = tool_call_count

    @property
    def llm_call_count(self) -> int:
        return self._llm_call_count

    @llm_call_count.setter
    def llm_call_count(self, value: int) -> None:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("llm_call_count must be a non-negative integer")
        self._llm_call_count = value

    def increment_and_enforce(self, max_llm_calls: int) -> None:
        self._llm_call_count += 1
        if self._llm_call_count > max_llm_calls:
            raise LlmCallsLimitExceededError(
                f"Exceeded max LLM calls ({max_llm_calls}). Possible infinite loop."
            )

    @property
    def tool_call_count(self) -> int:
        return self._tool_call_count

    def reserve_tool_calls(
        self,
        count: int,
        *,
        max_total: int,
        max_per_response: int,
    ) -> None:
        """Atomically consume one response's calls before scheduling work."""
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError("tool call reservation must be a non-negative integer")
        if count > max_per_response:
            record_invocation_budget_decision(
                resource="tool_calls_per_response",
                outcome="rejected",
                requested=count,
                consumed=self._tool_call_count,
                limit=max_per_response,
            )
            raise InvocationBudgetExceededError(
                "tool_calls_per_response",
                requested=count,
                consumed=self._tool_call_count,
                limit=max_per_response,
            )

        next_total = self._tool_call_count + count
        if next_total > max_total:
            record_invocation_budget_decision(
                resource="tool_calls",
                outcome="rejected",
                requested=count,
                consumed=self._tool_call_count,
                limit=max_total,
            )
            raise InvocationBudgetExceededError(
                "tool_calls",
                requested=count,
                consumed=self._tool_call_count,
                limit=max_total,
            )

        self._tool_call_count = next_total
        record_invocation_budget_decision(
            resource="tool_calls",
            outcome="accepted",
            requested=count,
            consumed=next_total,
            limit=max_total,
        )


class _InvocationNestedEventBudget:
    """Mutable delegated-event counters shared by invocation context copies."""

    def __init__(self) -> None:
        self.event_count = 0
        self.total_bytes = 0

    def reserve(
        self,
        event_bytes: int,
        *,
        max_events: int | None,
        max_bytes: int | None,
    ) -> None:
        next_count = self.event_count + 1
        next_bytes = self.total_bytes + event_bytes
        if max_events not in (None, 0) and next_count > max_events:
            raise NestedEventLimitExceededError("count", max_events)
        if max_bytes not in (None, 0) and next_bytes > max_bytes:
            raise NestedEventLimitExceededError("bytes", max_bytes)
        self.event_count = next_count
        self.total_bytes = next_bytes


class RunConfig(BaseModel):
    """Configuration for a single invocation run."""

    model_config = {"extra": "forbid"}

    max_llm_calls: int = Field(default=50, ge=1)
    max_parallel_tool_calls: int = Field(default=8, ge=1)
    max_tool_calls: int = Field(default=200, ge=1)
    max_tool_calls_per_response: int = Field(default=32, ge=1)
    max_parallel_branches: int = Field(default=32, ge=1)
    streaming: bool = False
    response_modality: str = "text"
    context: dict = Field(default_factory=dict)
    # Set only by the Host typed-context bridge; absent from model/JSON config.
    _input_origin: InputOrigin | None = PrivateAttr(default=None)
    _human_reply_scope: tuple[str, str, str, str] | None = PrivateAttr(default=None)
    _engine_reentry_source: Literal["supply_probe", "engine_recovery"] | None = PrivateAttr(default=None)

    # Timeout settings (seconds). None = no timeout.
    tool_timeout: Optional[float] = Field(default=None, gt=0)
    cmd_timeout: Optional[float] = Field(default=None, gt=0)
    llm_timeout: Optional[float] = Field(default=None, gt=0)

    # Conversation history sliding-window target. Complete user turns are
    # retained so tool call/response transactions are never split; one long
    # current turn can therefore exceed this target.
    # Set to 0 or None to disable (include all events — not recommended for
    # long-running sessions).
    max_history_events: Optional[int] = Field(default=100, ge=0)

    # Conservative input-token target for system instruction, tool schema,
    # and selected model-visible history. 0 or None disables this dimension.
    max_history_tokens: Optional[int] = Field(default=256_000, ge=0)

    # Runner entry-point soft limit on user message length (characters).
    # Messages exceeding this are rejected with a suggestion to save as file.
    # None = no limit.
    max_message_length: Optional[int] = Field(default=None, ge=1)

    # Maximum compact-JSON characters persisted and returned to the model for
    # one tool or SOULBOT_CMD result. 0 or None disables truncation.
    max_tool_result_chars: Optional[int] = Field(default=40_000, ge=0)

    # Invocation-wide cap for non-partial events buffered by delegated tools.
    # These limits bound both transient collector memory and audit-log growth.
    # 0 or None disables the corresponding limit.
    max_nested_events: Optional[int] = Field(default=1_000, ge=0)
    max_nested_event_bytes: Optional[int] = Field(
        default=16 * 1024 * 1024,
        ge=0,
    )

    @field_validator(
        "max_llm_calls",
        "max_parallel_tool_calls",
        "max_tool_calls",
        "max_tool_calls_per_response",
        "max_parallel_branches",
        "max_history_events",
        "max_history_tokens",
        "max_message_length",
        "max_tool_result_chars",
        "max_nested_events",
        "max_nested_event_bytes",
        mode="before",
    )
    @classmethod
    def _validate_integer_limits(cls, value):
        if value is None:
            return value
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("runtime limits must be integers")
        return value

    @field_validator("max_tool_result_chars")
    @classmethod
    def _validate_tool_result_limit(cls, value):
        if value not in (None, 0) and value < 256:
            raise ValueError("max_tool_result_chars must be 0 or at least 256")
        return value

    @field_validator("tool_timeout", "cmd_timeout", "llm_timeout", mode="before")
    @classmethod
    def _validate_timeouts(cls, value):
        if value is None:
            return value
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("timeouts must be finite numbers")
        try:
            timeout = float(value)
        except (OverflowError, TypeError, ValueError):
            raise ValueError("timeouts must be finite numbers") from None
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeouts must be finite and greater than zero")
        return timeout

    def _detached_copy(self) -> "RunConfig":
        """Copy mutable extension values without cloning runtime handles."""
        context: dict[str, object] = {}
        for key, value in self.context.items():
            if key == "agents_registry" and isinstance(value, Mapping):
                context[key] = MappingProxyType(dict(value))
                continue
            try:
                context[key] = copy.deepcopy(value)
            except Exception:
                # Opaque handles are shared by identity and must be read-only.
                context[key] = value
        return self.model_copy(update={"context": context})


class _NestedEventCollector:
    """Per-tool journal backed by one invocation-wide reservation budget."""

    def __init__(
        self,
        budget: _InvocationNestedEventBudget,
        run_config: RunConfig,
    ) -> None:
        self.events: list[Event] = []
        self.total_bytes = 0
        self.limit_exceeded = False
        self._budget = budget
        self._run_config = run_config

    def append(self, event: Event) -> None:
        try:
            serialized = event.model_dump_json(
                exclude_none=True,
                warnings="error",
            )
        except Exception as exc:
            raise ValueError("Nested events must be JSON serializable") from exc

        event_bytes = len(serialized.encode("utf-8"))
        try:
            self._budget.reserve(
                event_bytes,
                max_events=self._run_config.max_nested_events,
                max_bytes=self._run_config.max_nested_event_bytes,
            )
        except NestedEventLimitExceededError:
            self.limit_exceeded = True
            raise
        self.events.append(event)
        self.total_bytes += event_bytes


class InvocationContext(BaseModel):
    """Shared context for one ``Runner.run()`` invocation.

    Holds references to the session, the current agent, service
    dependencies, and runtime counters.
    """

    model_config = {"arbitrary_types_allowed": True, "extra": "forbid"}

    invocation_id: str = Field(default_factory=lambda: f"e-{uuid.uuid4().hex[:12]}")

    # Core references
    session: Session
    agent: "BaseAgent"

    # Branch isolation (used by ParallelAgent)
    branch: Optional[str] = None

    # Service injection
    session_service: Optional["BaseSessionService"] = Field(default=None, exclude=True)
    artifact_service: Optional["BaseArtifactService"] = Field(default=None, exclude=True)

    # EventBus (optional, injected by Runner)
    bus: Optional[Any] = Field(default=None, exclude=True)

    # CMD executor (optional, injected by Runner for system tool support)
    cmd_executor: Optional[Any] = Field(default=None, exclude=True)

    # Run configuration
    run_config: RunConfig = Field(default_factory=RunConfig)
    _human_reply_input: tuple[str, str] | None = PrivateAttr(default=None)
    _engine_reentry_input: tuple[str, str, str, str] | None = PrivateAttr(default=None)

    # Runtime state
    end_invocation: bool = False
    llm_call_count_initial: int = Field(
        default=0,
        validation_alias="llm_call_count",
        exclude=True,
        repr=False,
        ge=0,
    )
    _invocation_cost_manager: _InvocationCostManager = PrivateAttr(
        default_factory=_InvocationCostManager
    )
    _nested_event_budget: _InvocationNestedEventBudget = PrivateAttr(
        default_factory=_InvocationNestedEventBudget
    )

    def model_post_init(self, _context: Any) -> None:
        """Initialize the mutable budget accepted by the legacy input field."""
        self._invocation_cost_manager.llm_call_count = self.llm_call_count_initial

    def _current_host_input(self) -> Event | None:
        for event in reversed(self.session.events):
            if event.author == "user":
                if event.invocation_id == self.invocation_id and not (event.internal or event.partial):
                    return event
                break
        return None

    @property
    def human_turn(self) -> bool:
        """Only the current input of the matched, admitted Host invocation can answer."""
        scope = (self.session.app_name, self.session.user_id, self.session.id, self.agent.name)
        if (
            self.branch is not None
            or self.agent.parent_agent is not None
            or self.run_config._human_reply_scope != scope
            or self.run_config.context.get("type") not in (None, "", "user")
        ):
            return False
        event = self._current_host_input()
        return (
            event is not None and not event.synthetic
            and self._human_reply_input == (self.invocation_id, event.id)
            and event.content is not None
            and any(part.text and part.text.strip() for part in event.content.parts)
        )

    @property
    def engine_reentry_source(self) -> str | None:
        event = self._current_host_input()
        proof = self._engine_reentry_input
        if (event is not None and event.synthetic and proof is not None
                and self.branch is None and self.agent.parent_agent is None):
            invocation_id, event_id, agent_name, source = proof
            if (self.invocation_id, event.id, self.agent.name) == (invocation_id, event_id, agent_name):
                return source
        return None

    @property
    def soulrun_origin_type(self) -> str | None:
        """Legacy templates recognize concrete machine types, including 'message'."""
        reentry = self.engine_reentry_source
        if reentry is not None:
            return reentry
        source = self.run_config.context.get("type")
        if self.human_turn or source in ("scheduled", "message"):
            return source
        return "message"

    @computed_field(return_type=int)
    @property
    def llm_call_count(self) -> int:
        """Number of attempted LLM calls across this whole invocation."""
        return self._invocation_cost_manager.llm_call_count

    @llm_call_count.setter
    def llm_call_count(self, value: int) -> None:
        """Retain the pre-manager runtime assignment contract."""
        self._invocation_cost_manager.llm_call_count = value

    def increment_llm_call_count(self) -> None:
        """Increment and enforce one budget shared by every branch copy."""
        self._invocation_cost_manager.increment_and_enforce(self.run_config.max_llm_calls)

    @property
    def tool_call_count(self) -> int:
        """Number of tool calls reserved across this whole invocation."""
        return self._invocation_cost_manager.tool_call_count

    def reserve_tool_calls(self, count: int) -> None:
        """Reserve one model response's calls before creating coroutines."""
        self._invocation_cost_manager.reserve_tool_calls(
            count,
            max_total=self.run_config.max_tool_calls,
            max_per_response=self.run_config.max_tool_calls_per_response,
        )

    def enforce_parallel_branch_limit(self, count: int) -> None:
        """Reject an oversized ParallelAgent before contexts or tasks exist."""
        limit = self.run_config.max_parallel_branches
        if count > limit:
            record_invocation_budget_decision(
                resource="parallel_branches",
                outcome="rejected",
                requested=count,
                consumed=0,
                limit=limit,
            )
            raise InvocationBudgetExceededError(
                "parallel_branches",
                requested=count,
                consumed=0,
                limit=limit,
            )
        record_invocation_budget_decision(
            resource="parallel_branches",
            outcome="accepted",
            requested=count,
            consumed=count,
            limit=limit,
        )

    @property
    def nested_event_count(self) -> int:
        """Number of delegated audit events accepted in this invocation."""
        return self._nested_event_budget.event_count

    @property
    def nested_event_bytes(self) -> int:
        """Serialized UTF-8 bytes accepted for delegated audit events."""
        return self._nested_event_budget.total_bytes

    def new_nested_event_collector(self) -> _NestedEventCollector:
        """Create a per-tool collector sharing this invocation's hard budget."""
        return _NestedEventCollector(self._nested_event_budget, self.run_config)

    @staticmethod
    def _agent_tree_snapshot(active_agent: "BaseAgent") -> "BaseAgent":
        """Clone Agent tree structure while retaining opaque tool identities."""
        root = active_agent
        seen_parents = {id(root)}
        while (
            root.parent_agent is not None
            and id(root.parent_agent) not in seen_parents
        ):
            root = root.parent_agent
            seen_parents.add(id(root))

        snapshots: dict[int, BaseAgent] = {}

        def clone(agent: BaseAgent) -> BaseAgent:
            existing = snapshots.get(id(agent))
            if existing is not None:
                return existing

            updates: dict[str, object] = {
                "parent_agent": None,
                "sub_agents": [],
            }
            for field_name in type(agent).model_fields:
                if field_name in {"parent_agent", "sub_agents"}:
                    continue
                value = getattr(agent, field_name)
                if field_name == "tools" and isinstance(value, list):
                    # Tool objects may own clients, locks, or subprocesses.
                    updates[field_name] = list(value)
                    continue
                try:
                    updates[field_name] = copy.deepcopy(value)
                except Exception:
                    updates[field_name] = value

            snapshot = agent.model_copy(update=updates)
            snapshots[id(agent)] = snapshot
            snapshot._set_sub_agents_internal(
                clone(child) for child in agent.sub_agents
            )
            for original_child, snapshot_child in zip(
                agent.sub_agents,
                snapshot.sub_agents,
                strict=True,
            ):
                if original_child.parent_agent is agent:
                    snapshot_child._set_parent_agent_internal(snapshot)
            return snapshot

        clone(root)
        return snapshots.get(id(active_agent)) or clone(active_agent)

    def _isolated_for_extension(
        self,
        *,
        share_state: bool,
    ) -> "InvocationContext":
        """Return a detached context for callbacks or read-only providers.

        Callback State may deliberately remain shared so the existing
        transaction owner can capture its delta. Session history, RunConfig,
        Agent field bindings, and invocation counters are always detached.
        """
        extension_state = (
            self.session.state
            if share_state
            else State(self.session.state.to_dict())
        )
        extension_session = self.session.model_copy(
            update={
                "state": extension_state,
                "events": copy.deepcopy(self.session.events),
            }
        )

        extension_agent = self._agent_tree_snapshot(self.agent)

        extension = self.model_copy(
            update={
                "session": extension_session,
                "agent": extension_agent,
                "run_config": self.run_config._detached_copy(),
                "artifact_service": None,
                "bus": None,
                "cmd_executor": None,
                "session_service": None,
            }
        )
        extension._invocation_cost_manager = _InvocationCostManager(
            self.llm_call_count,
            self.tool_call_count,
        )
        extension_budget = _InvocationNestedEventBudget()
        extension_budget.event_count = self._nested_event_budget.event_count
        extension_budget.total_bytes = self._nested_event_budget.total_bytes
        extension._nested_event_budget = extension_budget
        return extension
