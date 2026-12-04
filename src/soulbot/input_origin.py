"""Host-owned display provenance; never inferred from text or public context keys.

The typed carrier is an in-process framework handoff, not a capability against
arbitrary Python code. A third-party ``dict(context)`` wrapper intentionally
loses this optional evidence instead of guessing it back from ``type``.
"""
from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from .agents.invocation_context import RunConfig


class InputOrigin(BaseModel):
    """Bounded display metadata, separate from Event role, author and body."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    format: Literal["soulbot.input_origin.v1"]
    kind: Literal["scheduled"]
    entry_id: str | None = Field(default=None, strict=True, min_length=1, max_length=256,
                                 pattern=r"^[^\x00-\x1f\x7f]+$")


class _ScheduledInputContext(dict):
    __slots__ = ("__origin",)

    def __init__(self, context: Mapping[str, object], origin: InputOrigin):
        super().__init__(context)
        object.__setattr__(self, "_ScheduledInputContext__origin", origin)

    @property
    def input_origin(self) -> InputOrigin:
        return self.__origin

    def __setattr__(self, name, value):
        raise AttributeError("Host input provenance is read-only")

    def __copy__(self):
        return _ScheduledInputContext(self, self.__origin)

    def __deepcopy__(self, memo):
        return _ScheduledInputContext(copy.deepcopy(dict(self), memo), self.__origin)


def scheduled_input_context(context: Mapping[str, object], *, entry_id: str | None = None) -> dict:
    """Mark an accepted Host schedule without adding any public context keys."""
    # Existing schedule IDs can be longer than this optional display field.
    # Preserve execution compatibility and omit only an unrepresentable label.
    if not isinstance(entry_id, str) or not 1 <= len(entry_id) <= 256 or any(ord(c) < 32 or ord(c) == 127 for c in entry_id):
        entry_id = None
    return _ScheduledInputContext(context, InputOrigin(format="soulbot.input_origin.v1", kind="scheduled", entry_id=entry_id))


def run_config_from_host_context(context: Mapping[str, object] | None = None, **kwargs) -> RunConfig:
    """Consume only the real typed carrier; JSON lookalikes carry no evidence."""
    from .agents.invocation_context import RunConfig

    if "context" in kwargs or any(key.startswith("_") for key in kwargs):
        raise TypeError("RunConfig context/private overrides are not accepted")
    config = RunConfig(context=dict(context) if context is not None else {}, **kwargs)
    if type(context) is _ScheduledInputContext:
        config._input_origin = context.input_origin
    return config
