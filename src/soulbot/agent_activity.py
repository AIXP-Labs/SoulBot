"""Runtime-owned background admission and Agent resource deletion fences."""
from __future__ import annotations

from contextlib import aclosing, contextmanager
import threading


class AgentBackgroundActiveError(RuntimeError):
    code = "AGENT_RUN_ACTIVE"

    def __init__(self):
        super().__init__("Agent background execution is active")


class AgentDeletionInProgressError(RuntimeError):
    code = "AGENT_DELETION_IN_PROGRESS"

    def __init__(self):
        super().__init__("Agent resources are being deleted")


class AgentActivityRegistry:
    """One explicit Agent registry's short admission state, shared across loops.

    This coordinates this runtime's own factories, not other processes or
    arbitrary external workers. No lock is held during receiver execution.
    """

    def __init__(self, agents):
        self._agents = agents
        self._lock = threading.RLock()
        self._active: dict[str, int] = {}
        self._deleting: set[str] = set()

    def owns(self, agents) -> bool:
        return self._agents is agents

    def active_count(self, name: str) -> int:
        with self._lock:
            return self._active.get(name, 0)

    @contextmanager
    def claim(self, name: str):
        with self._lock:
            if name in self._deleting:
                raise AgentDeletionInProgressError()
            accepted = name in self._agents
            if accepted:
                self._active[name] = self._active.get(name, 0) + 1
        try:
            yield accepted
        finally:
            if accepted:
                with self._lock:
                    remaining = self._active[name] - 1
                    if remaining:
                        self._active[name] = remaining
                    else:
                        self._active.pop(name)

    @contextmanager
    def deletion(self, name: str):
        with self._lock:
            if self._active.get(name, 0) or name in self._deleting:
                raise AgentBackgroundActiveError()
            self._deleting.add(name)
        try:
            yield
        finally:
            with self._lock:
                self._deleting.remove(name)


class BackgroundRunnerFactory:
    """Keep activity until the original iterator and its close have settled."""

    def __init__(self, factory, activity: AgentActivityRegistry, *, on_missing=None):
        self._factory = factory
        self.agent_activity = activity
        self._on_missing = on_missing

    async def __call__(self, name, message, context):
        with self.agent_activity.claim(name) as accepted:
            if not accepted:
                if self._on_missing is not None:
                    self._on_missing(name)
                return
            async with aclosing(self._factory(name, message, context)) as events:
                async for event in events:
                    yield event


def resolve_agent_activity(agents, explicit=None, *providers) -> AgentActivityRegistry:
    """Join known framework factories without guessing by Agent name globally."""
    candidates = []
    if explicit is not None:
        if not isinstance(explicit, AgentActivityRegistry):
            raise TypeError("Expected AgentActivityRegistry")
        candidates.append(explicit)
    for provider in providers:
        value = getattr(provider, "agent_activity", None)
        if isinstance(value, AgentActivityRegistry):
            candidates.append(value)
    if not candidates:
        return AgentActivityRegistry(agents)
    first = candidates[0]
    if any(value is not first or not value.owns(agents) for value in candidates):
        raise ValueError("Background factories must share the actual Agent registry and activity owner")
    return first
