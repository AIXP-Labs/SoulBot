"""Event — the basic unit of information flow in agent interactions."""

from __future__ import annotations

import time
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from ..input_origin import InputOrigin
from .event_actions import EventActions


# ---------------------------------------------------------------------------
# Content building blocks
# ---------------------------------------------------------------------------

class FunctionCall(BaseModel):
    """A request from the model to execute a tool."""

    name: str
    args: dict = Field(default_factory=dict)
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))


class FunctionResponse(BaseModel):
    """The result of a tool execution, sent back to the model."""

    name: str
    response: dict = Field(default_factory=dict)
    id: str = ""


class Part(BaseModel):
    """A single piece of content — text, function call, or function response."""

    text: str | None = None
    function_call: FunctionCall | None = None
    function_response: FunctionResponse | None = None
    # True when the provider labelled this text as model reasoning rather than
    # delivered message. ACP already separates agent_thought_chunk from
    # agent_message_chunk; carrying the flag here keeps the two distinguishable
    # downstream instead of collapsing both into identical text parts. The name
    # and meaning match google.genai.types.Part.thought.
    thought: bool | None = None


class Content(BaseModel):
    """A message consisting of one or more parts."""

    role: str = "model"  # "user" or "model"
    parts: list[Part] = Field(default_factory=list)


class ExecutionActivity(BaseModel):
    """Privacy-safe, transient progress from an active model request."""

    kind: Literal["tool", "plan", "reasoning", "other"]
    update_type: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")
    label: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_.\-]+$")
    """Content-free tool label (04 series doc 59 A4): the engine tool or business script named in the ACP title, else the ACP tool kind."""


class RecoveryProgress(BaseModel):
    """Durable, content-free progress for one automatic recovery attempt."""

    state: Literal["scheduled", "running"]
    attempt: int = Field(ge=1)
    max_attempts: int = Field(ge=1)
    delay_seconds: float = Field(default=0.0, ge=0.0)
    error_code: str = Field(default="", max_length=96)

    @model_validator(mode="after")
    def _validate_attempt(self) -> "RecoveryProgress":
        if self.attempt > self.max_attempts:
            raise ValueError("recovery attempt exceeds max_attempts")
        return self


class ProviderReasoningDelta(BaseModel):
    """Provider-supplied reasoning text for one ordered stream event."""

    source: Literal["provider"] = "provider"
    update_type: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-z0-9_]+$",
    )
    sequence: int = Field(ge=0)
    text: str = ""
    truncated: bool = False

    @model_validator(mode="after")
    def _require_text_or_truncation(self) -> "ProviderReasoningDelta":
        if not self.text and not self.truncated:
            raise ValueError("reasoning delta must contain text or mark truncation")
        return self


# ---------------------------------------------------------------------------
# Final-response predicate
# ---------------------------------------------------------------------------

def is_final_response_payload(event: Any) -> bool:
    """Whether an event payload represents the agent's final answer.

    Duck-typed on purpose: this is the single definition of the semantics,
    shared by :meth:`Event.is_final_response` and by in-process extensions
    that only ever see a read-only, recursively frozen Event view (which
    exposes model fields but no methods). Keeping one definition is what
    prevents a view-safe copy from drifting away from the model.
    """
    if (
        getattr(event, "partial", False)
        or getattr(event, "internal", False)
        or getattr(event, "synthetic", False)
        or getattr(event, "host_publication", None) is not None
    ):
        return False
    if getattr(getattr(event, "actions", None), "skip_summarization", False):
        return True
    content = getattr(event, "content", None)
    parts = getattr(content, "parts", None) or ()
    if not parts or getattr(content, "role", None) == "user":
        return False
    return not any(
        getattr(part, "function_call", None) or getattr(part, "function_response", None)
        for part in parts
    )


# ---------------------------------------------------------------------------
# Event
# ---------------------------------------------------------------------------

class EngineSource(BaseModel):
    """Host-owned display location, never human authority or a client filesystem path."""

    source_id: Literal['directory', 'predecessor', 'package']
    cache_name: str = Field(pattern=r'^\d{1,9}$')
    trace_id: str = Field(min_length=1, max_length=128)


class Event(BaseModel):
    """An immutable record representing a specific point in agent execution.

    Events capture user messages, agent replies, tool calls/results,
    state changes, and control signals.
    """

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    """Unique identifier (assigned by SessionService)."""

    author: str = ""
    """'user' or agent name."""

    invocation_id: str = ""
    """Correlates all events within a single user→agent interaction."""

    timestamp: float = Field(default_factory=time.time)
    """Unix timestamp of event creation."""

    branch: str | None = None
    """Hierarchical path for parallel agent isolation (e.g. 'parallel.sub_a')."""

    content: Content | None = None
    """The message payload."""

    partial: bool = False
    """True if this is an intermediate streaming chunk."""

    activity: ExecutionActivity | None = None
    """Sanitized live activity; partial activity events are never persisted."""

    recovery: RecoveryProgress | None = None
    """Durable recovery control state. It never contains or replaces ACP text."""

    reasoning: ProviderReasoningDelta | None = None
    """Opt-in Provider reasoning; partial, persistable, and content-isolated."""

    host_publication: dict[str, Any] | None = None
    """Separate canonical Engine presentation; never a model answer or authority."""

    engine_source: EngineSource | None = None
    """Assigned by the Host on new events; old stored events are not rewritten."""

    input_origin: InputOrigin | None = None
    """Optional Host input provenance, never a model or user authority claim."""

    internal: bool = False
    """Persisted audit/replay event excluded from user and parent-model output."""

    synthetic: bool = False
    """Host-generated model input that must not be rendered as a user message."""

    actions: EventActions = Field(default_factory=EventActions)
    """Side effects: state changes, transfers, escalation."""

    error_code: str | None = None
    error_message: str | None = None
    error_details: dict[str, Any] = Field(default_factory=dict)
    """Privacy-safe structured failure metadata persisted with the event."""

    crash_zero_progress: bool = False
    """True when error_code=="ACP_CRASH" and the subprocess died with zero
    output (instant death). Runner's auto-resume circuit breaker input."""

    @field_validator("input_origin", mode="before")
    @classmethod
    def _known_input_origin(cls, value):
        # Optional future/legacy metadata must not make the rest of a durable
        # Event unreadable. Only this version's complete evidence is displayed.
        if value is None:
            return None
        try:
            return InputOrigin.model_validate(value)
        except (ValidationError, TypeError):
            return None

    @model_validator(mode="after")
    def _validate_reasoning_event(self) -> "Event":
        if self.reasoning is None:
            return self
        if not self.partial:
            raise ValueError("reasoning events must be partial")
        if self.content is not None:
            raise ValueError("reasoning events cannot contain model content")
        if self.internal or self.synthetic:
            raise ValueError("reasoning events must be public stream events")
        return self

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def get_function_calls(self) -> list[FunctionCall]:
        """Extract all function call parts from this event."""
        if not self.content:
            return []
        return [p.function_call for p in self.content.parts if p.function_call]

    def get_function_responses(self) -> list[FunctionResponse]:
        """Extract all function response parts from this event."""
        if not self.content:
            return []
        return [p.function_response for p in self.content.parts if p.function_response]

    def is_final_response(self) -> bool:
        """Whether this event represents the agent's final answer.

        Returns True when the event contains no pending function calls,
        no function responses, and is not a partial streaming chunk.
        """
        return is_final_response_payload(self)
