"""AgentTool — wraps an Agent so it can be called as a tool by another Agent."""

from __future__ import annotations

import copy
import uuid
from contextlib import aclosing
from typing import TYPE_CHECKING, Any, Optional

from ..sessions._state_transaction import _StateTransaction
from ..sessions.state import State
from .base_tool import BaseTool

if TYPE_CHECKING:
    from ..agents.base_agent import BaseAgent
    from ..agents.context import ToolContext


class AgentTool(BaseTool):
    """Expose an agent as a callable tool.

    When the parent LLM decides to call this tool, the wrapped agent is
    executed with the ``request`` text as a user message injected into the
    conversation. ``skip_summarization=True`` returns the bounded child result
    as the parent's final response without another parent-model call.
    """

    def __init__(
        self,
        agent: "BaseAgent",
        *,
        skip_summarization: bool = False,
    ) -> None:
        if not isinstance(skip_summarization, bool):
            raise TypeError("skip_summarization must be a boolean")
        super().__init__(name=agent.name, description=agent.description)
        self.agent = agent
        self.skip_summarization = skip_summarization

    def get_declaration(self) -> Optional[dict]:
        return {
            "name": self.name,
            "description": self.description or f"Delegate to the {self.name} agent.",
            "parameters": {
                "type": "object",
                "properties": {
                    "request": {
                        "type": "string",
                        "description": "The request or question to send to this agent.",
                    }
                },
                "required": ["request"],
            },
        }

    async def run_async(self, *, args: dict[str, Any], tool_context: "ToolContext") -> Any:
        from ..events.event import Content, Event, Part

        ctx = tool_context._invocation_context
        # Function-call IDs come from the model/provider and are not guaranteed
        # to be unique. Use a host-generated nonce so concurrent delegations can
        # never share history even when a provider repeats or omits an ID.
        branch_segment = f"tool.{self.name}.{uuid.uuid4().hex}"
        child_branch = f"{ctx.branch}.{branch_segment}" if ctx.branch else branch_segment
        # Respect LlmAgent's per-tool State/session snapshot. Reading
        # ``ctx.session`` here would bypass tool isolation inside ParallelAgent.
        parent_session = tool_context._session_for_framework

        # Child execution needs its own event journal. The child must see its
        # public function-call/response history, while the parent receives
        # separate ``internal`` audit copies through Runner.
        child_session = parent_session.model_copy(
            update={
                "state": State(copy.deepcopy(parent_session.state.to_dict())),
                "events": copy.deepcopy(parent_session.events),
            }
        )

        # Inject the request as a user message
        request_text = args.get("request", "")
        if request_text:
            user_event = Event(
                author="user",
                invocation_id=ctx.invocation_id,
                branch=child_branch,
                content=Content(role="user", parts=[Part(text=request_text)]),
            )
            await self._emit_event(
                tool_context,
                parent_session,
                child_session,
                user_event,
            )

        # A delegated agent owns an isolated state transaction. Successful
        # events commit to the parent in order; failed, unyielded writes vanish.
        child_ctx = ctx.model_copy(
            update={
                "agent": self.agent,
                "branch": child_branch,
                "session": child_session,
            }
        )
        state_transaction = _StateTransaction(child_session.state)

        # Run the wrapped agent and collect results
        result_parts: list[str] = []
        async with aclosing(self.agent.run_async(child_ctx)) as agent_run:
            async for event in agent_run:
                if not (
                    event.branch == child_branch
                    or (event.branch is not None and event.branch.startswith(f"{child_branch}."))
                ):
                    event.branch = child_branch
                if not event.partial:
                    event.actions.state_delta = state_transaction.commit(event.actions.state_delta)
                await self._emit_event(
                    tool_context,
                    parent_session,
                    child_session,
                    event,
                )

                if event.content and not event.partial:
                    for part in event.content.parts:
                        if part.text:
                            result_parts.append(part.text)

        if state_transaction.has_changes:
            state_event = Event(
                author=self.agent.name,
                invocation_id=ctx.invocation_id,
                branch=child_branch,
            )
            state_event.actions.state_delta = state_transaction.commit({})
            await self._emit_event(
                tool_context,
                parent_session,
                child_session,
                state_event,
            )

        if self.skip_summarization:
            tool_context.actions.skip_summarization = True
        return {"response": " ".join(result_parts)} if result_parts else {"response": ""}

    @classmethod
    async def _emit_event(
        cls,
        tool_context,
        parent_session,
        child_session,
        event,
    ) -> None:
        """Keep child-local history and route a detached parent audit copy."""
        if event.partial:
            return

        child_session.events.append(event)
        audit_event = event.model_copy(
            update={"internal": True},
            deep=True,
        )
        if tool_context._collect_event(audit_event):
            return

        ctx = tool_context._invocation_context
        await cls._append_event(ctx, parent_session, audit_event)

    @staticmethod
    async def _append_event(ctx, session, event) -> None:
        """Compatibility path for AgentTool calls outside LlmAgent."""
        if ctx.session_service:
            await ctx.session_service.append_event(session, event)
            return

        pending_delta = session.state.commit_delta()
        if pending_delta:
            pending_delta.update(event.actions.state_delta)
            event.actions.state_delta = pending_delta
        if event.actions.state_delta:
            session.state.apply_delta(copy.deepcopy(event.actions.state_delta))
        session.events.append(event)
