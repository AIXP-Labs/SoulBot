"""Capability-bounded writable contexts for callbacks and tools."""

from __future__ import annotations

from copy import deepcopy
from typing import TYPE_CHECKING, Any, Optional

from ..events.event_actions import EventActions
from ..sessions.state import State
from .readonly_context import ReadonlyContext

if TYPE_CHECKING:
    from ..artifacts.base_artifact_service import Artifact
    from ..events.event import Event
    from .invocation_context import InvocationContext, _NestedEventCollector


class CallbackContext(ReadonlyContext):
    """Writable state/control facade for Agent, model, and tool callbacks."""

    __slots__ = ()
    capabilities = ReadonlyContext.capabilities | {
        "invocation.control",
        "state.write",
    }

    @property
    def state(self) -> State:
        return self._session_for_framework.state

    @property
    def end_invocation(self) -> bool:
        return self._invocation_context.end_invocation

    @end_invocation.setter
    def end_invocation(self, value: bool) -> None:
        if not isinstance(value, bool):
            raise TypeError("end_invocation must be a boolean")
        self._invocation_context.end_invocation = value

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "end_invocation":
            object.__setattr__(self, name, value)
            return
        raise AttributeError("CallbackContext is read-only except through state")


class Context(CallbackContext):
    """Tool context with state, actions, artifacts, and nested-event capability.

    Attributes:
        state: Delta-aware state object; writes are automatically tracked.
        actions: Accumulated side-effects for the current event.
    """

    __slots__ = (
        "_event_actions",
        "_event_collector",
        "_function_call_id",
        "_session_override",
        "_state_override",
    )
    capabilities = CallbackContext.capabilities | {
        "artifact.read",
        "artifact.write",
        "event.actions",
        "event.collect",
    }

    def __init__(
        self,
        invocation_context: "InvocationContext",
        agent_name: str = "",
        function_call_id: Optional[str] = None,
        state: State | None = None,
        event_collector: list["Event"] | "_NestedEventCollector" | None = None,
    ) -> None:
        super().__init__(invocation_context, agent_name)
        object.__setattr__(self, "_event_actions", EventActions())
        object.__setattr__(self, "_function_call_id", function_call_id)
        object.__setattr__(self, "_event_collector", event_collector)
        object.__setattr__(self, "_state_override", state)
        object.__setattr__(self, "_session_override", (
            invocation_context.session.model_copy(
                update={
                    "state": state,
                    # Tools can inspect history, but one concurrent tool must
                    # never mutate another tool's or the live Session's Event
                    # objects before Runner commits an Event.
                    "events": deepcopy(invocation_context.session.events),
                }
            )
            if state is not None
            else None
        ))

    # -- state ---------------------------------------------------------------

    @property
    def state(self) -> State:
        """Delta-aware state.  Writes are auto-tracked."""
        if self._state_override is not None:
            return self._state_override
        return self._invocation_context.session.state

    @property
    def _session_for_framework(self):
        if self._session_override is not None:
            return self._session_override
        return super()._session_for_framework

    # -- actions -------------------------------------------------------------

    @property
    def actions(self) -> EventActions:
        """Accumulated side-effects for the current step."""
        return self._event_actions

    # -- function call id (set when invoked from a tool) ---------------------

    @property
    def function_call_id(self) -> Optional[str]:
        return self._function_call_id

    # -- nested events ------------------------------------------------------

    def _collect_event(self, event: "Event") -> bool:
        """Hand one nested event back to the owning LLM execution path."""
        if self._event_collector is None:
            return False
        self._event_collector.append(event)
        return True

    # -- convenience helpers -------------------------------------------------

    def commit_state_delta(self) -> dict[str, object]:
        """Flush pending state changes into ``actions.state_delta`` and return them.

        The delta is cleared only **after** it has been successfully written
        into ``actions.state_delta``, preventing data loss if an exception
        occurs between the two steps.
        """
        if not self.state.has_delta:
            return {}
        checkpoint = self.state._checkpoint()
        try:
            delta = self.state.commit_delta()
            self._event_actions.state_delta.update(deepcopy(delta))
        except BaseException:
            self.state._restore_checkpoint(checkpoint)
            raise
        # A caller mutating the returned mapping must not rewrite EventActions.
        return deepcopy(delta)

    # -- artifacts ----------------------------------------------------------

    def _require_artifact_service(self):
        service = self._invocation_context.artifact_service
        if service is None:
            raise ValueError("Artifact service is not initialized")
        return service

    async def save_artifact(
        self,
        name: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        metadata: dict[str, Any] | None = None,
    ) -> int:
        """Save one immutable version and attach its version to this Event."""
        service = self._require_artifact_service()
        artifact = await service.save_artifact(
            self.session.app_name,
            self.session.user_id,
            self.session.id,
            name,
            data,
            content_type=content_type,
            metadata=metadata,
        )
        self.actions.artifact_delta[name] = artifact.version
        return artifact.version

    async def load_artifact(
        self,
        name: str,
        *,
        version: int | None = None,
    ) -> bytes | None:
        """Load the latest artifact bytes or one retained version."""
        service = self._require_artifact_service()
        args = (
            self.session.app_name,
            self.session.user_id,
            self.session.id,
            name,
        )
        if version is None:
            return await service.get_artifact(*args)
        return await service.get_artifact(*args, version=version)

    async def get_artifact_metadata(
        self,
        name: str,
        *,
        version: int | None = None,
    ) -> "Artifact | None":
        """Load detached metadata for the latest or requested version."""
        service = self._require_artifact_service()
        args = (
            self.session.app_name,
            self.session.user_id,
            self.session.id,
            name,
        )
        if version is None:
            return await service.get_artifact_metadata(*args)
        return await service.get_artifact_metadata(*args, version=version)

    async def list_artifacts(self) -> list["Artifact"]:
        """List detached metadata for the latest retained artifact versions."""
        service = self._require_artifact_service()
        return await service.list_artifacts(
            self.session.app_name,
            self.session.user_id,
            self.session.id,
        )

    async def list_artifact_versions(self, name: str) -> list[int]:
        """List retained versions for one artifact."""
        service = self._require_artifact_service()
        return await service.list_versions(
            self.session.app_name,
            self.session.user_id,
            self.session.id,
            name,
        )


# Compatibility alias for the tool-capable context.
ToolContext = Context
