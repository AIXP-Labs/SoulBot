"""Capability-bounded context facades for trusted in-process extensions."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

if TYPE_CHECKING:
    from ..sessions.session import Session
    from .invocation_context import InvocationContext, RunConfig

_BLOCKED_RAW_CAPABILITIES = frozenset({
    "artifact_service",
    "bus",
    "cmd_executor",
    "session_service",
})


class CapabilityUnavailableError(RuntimeError):
    """Raised when an extension requests a capability outside its contract."""

    def __init__(self, capability: str) -> None:
        self.capability = capability
        super().__init__(
            f"Extension capability `{capability}` is not available in this context"
        )


class FrozenObjectView:
    """Attribute-compatible, recursively frozen snapshot of a Pydantic model."""

    __slots__ = ("_type_name", "_values")

    def __init__(self, value: BaseModel) -> None:
        values = {
            field_name: _freeze(getattr(value, field_name))
            for field_name in type(value).model_fields
        }
        object.__setattr__(self, "_type_name", type(value).__name__)
        object.__setattr__(self, "_values", MappingProxyType(values))

    def __getattr__(self, name: str) -> Any:
        try:
            return self._values[name]
        except KeyError:
            raise AttributeError(name) from None

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(f"{self._type_name} extension view is read-only")


def _freeze(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return FrozenObjectView(value)
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, set):
        return frozenset(_freeze(item) for item in value)
    if isinstance(value, tuple):
        return tuple(_freeze(item) for item in value)
    try:
        return deepcopy(value)
    except Exception:
        return value


@dataclass(frozen=True, slots=True)
class AgentIdentityView:
    """Immutable identity exposed instead of a live Agent object."""

    name: str
    description: str
    path: str
    model: str | None = None


class RunConfigView:
    """Recursively frozen view of public RunConfig fields."""

    __slots__ = ("_values",)

    def __init__(self, run_config: "RunConfig") -> None:
        values = {
            field_name: _freeze(getattr(run_config, field_name))
            for field_name in type(run_config).model_fields
        }
        object.__setattr__(self, "_values", MappingProxyType(values))

    def __getattr__(self, name: str) -> Any:
        try:
            return self._values[name]
        except KeyError:
            raise AttributeError(name) from None

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("RunConfigView is read-only")


class SessionView:
    """Identity/history facade whose state capability is supplied by its owner."""

    __slots__ = (
        "_app_name",
        "_events",
        "_id",
        "_state",
        "_title",
        "_user_id",
    )

    def __init__(self, session: "Session", *, state: Any) -> None:
        object.__setattr__(self, "_app_name", session.app_name)
        object.__setattr__(self, "_user_id", session.user_id)
        object.__setattr__(self, "_id", session.id)
        object.__setattr__(self, "_title", session.title)
        object.__setattr__(self, "_state", state)
        object.__setattr__(self, "_events", _freeze(session.events))

    @property
    def app_name(self) -> str:
        return self._app_name

    @property
    def user_id(self) -> str:
        return self._user_id

    @property
    def id(self) -> str:
        return self._id

    @property
    def title(self) -> str | None:
        return self._title

    @property
    def state(self) -> Any:
        return self._state

    @property
    def events(self) -> tuple[Any, ...]:
        return self._events

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("SessionView is read-only except through state")


class ReadonlyContext:
    """Minimum read-only extension API backed by a detached runtime snapshot."""

    __slots__ = ("_agent_name", "_invocation_context")
    capabilities = frozenset({
        "config.read",
        "history.read",
        "identity.read",
        "state.read",
    })

    def __init__(
        self,
        invocation_context: "InvocationContext",
        agent_name: str = "",
    ) -> None:
        object.__setattr__(self, "_invocation_context", invocation_context)
        object.__setattr__(self, "_agent_name", agent_name)

    def require_capability(self, capability: str) -> None:
        if capability not in self.capabilities:
            raise CapabilityUnavailableError(capability)

    @property
    def agent_name(self) -> str:
        return self._agent_name

    @property
    def invocation_context(self) -> "ReadonlyContext":
        """Compatibility facade; never returns the raw InvocationContext."""
        return self

    @property
    def agent(self) -> AgentIdentityView:
        agent = self._invocation_context.agent
        return AgentIdentityView(
            name=agent.name,
            description=agent.description,
            path=agent.agent_path,
            model=getattr(agent, "model", None),
        )

    @property
    def _session_for_framework(self) -> "Session":
        return self._invocation_context.session

    @property
    def session(self) -> SessionView:
        return SessionView(self._session_for_framework, state=self.state)

    @property
    def invocation_id(self) -> str:
        return self._invocation_context.invocation_id

    @property
    def human_turn(self) -> bool:
        return self._invocation_context.human_turn

    @property
    def engine_reentry_source(self) -> str | None:
        return self._invocation_context.engine_reentry_source

    @property
    def user_id(self) -> str:
        return self._session_for_framework.user_id

    @property
    def branch(self) -> str | None:
        return self._invocation_context.branch

    @property
    def run_config(self) -> RunConfigView:
        return RunConfigView(self._invocation_context.run_config)

    @property
    def state(self) -> MappingProxyType[str, Any]:
        return _freeze(self._session_for_framework.state.to_dict())

    def __getattr__(self, name: str) -> Any:
        if name in _BLOCKED_RAW_CAPABILITIES:
            raise CapabilityUnavailableError(name)
        raise AttributeError(name)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("ReadonlyContext is read-only")


__all__ = [
    "AgentIdentityView",
    "CapabilityUnavailableError",
    "FrozenObjectView",
    "ReadonlyContext",
    "RunConfigView",
    "SessionView",
]
