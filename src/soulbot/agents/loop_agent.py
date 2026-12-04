"""LoopAgent — repeatedly executes sub-agents until a stop condition is met."""

from __future__ import annotations

from contextlib import aclosing
from typing import AsyncGenerator

from pydantic import Field, field_validator

from ..events.event import Event
from .base_agent import BaseAgent
from .invocation_context import InvocationContext


class LoopAgent(BaseAgent):
    """Execute sub-agents in a loop.

    The loop continues until one of:
    - ``max_iterations`` is reached.
    - A sub-agent produces an event with ``actions.escalate = True``.

    Example::

        loop = LoopAgent(
            name="refine",
            sub_agents=[drafter, critic],
            max_iterations=3,
        )
    """

    max_iterations: int = Field(default=10, ge=1)

    @field_validator("max_iterations", mode="before")
    @classmethod
    def _validate_max_iterations(cls, value):
        return cls._require_positive_max_iterations(value)

    @staticmethod
    def _require_positive_max_iterations(value) -> int:
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or value <= 0
        ):
            raise ValueError("max_iterations must be a positive integer")
        return value

    async def _run_async_impl(
        self, ctx: InvocationContext
    ) -> AsyncGenerator[Event, None]:
        max_iterations = self._require_positive_max_iterations(
            self.max_iterations
        )
        for _iteration in range(max_iterations):
            escalated = False
            for agent in self.sub_agents:
                async with aclosing(agent.run_async(ctx)) as agent_run:
                    async for event in agent_run:
                        yield event
                        if event.actions and event.actions.escalate:
                            escalated = True
                if ctx.end_invocation:
                    return
                if escalated:
                    return
