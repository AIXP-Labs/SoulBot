"""history_tool — search_history FunctionTool factory."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..history.base_history_service import BaseChatHistoryService


def inject_history_tool(agent: Any, history_service: BaseChatHistoryService) -> bool:
    """Attach the built-in ``search_history`` tool exactly once.

    User-defined tools keep precedence: an Agent that already declares a tool
    named ``search_history`` is left unchanged.
    """
    tools = getattr(agent, "tools", None)
    if not isinstance(tools, list):
        return False
    if any(
        (getattr(tool, "name", None) or getattr(tool, "__name__", None))
        == "search_history"
        for tool in tools
    ):
        return False

    from .function_tool import FunctionTool

    tools.append(
        FunctionTool(
            create_history_tool(history_service, default_agent=str(agent.name)),
        )
    )
    return True


def create_history_tool(
    history_service: BaseChatHistoryService,
    *,
    default_agent: str = "",
    user_id: str = "default",
):
    """Create a ``search_history`` async function bound to *history_service*.

    The returned function can be wrapped by :class:`FunctionTool` or passed
    directly to an agent's ``tools`` list (``LlmAgent._ensure_tool`` will
    auto-wrap it).

    Args:
        history_service: The chat history backend to query.
        default_agent: Agent name used when the caller omits *agent*.
        user_id: Fixed user id (single-user framework).
    """

    async def search_history(
        keyword: str = "",
        agent: str = "",
        limit: int = 10,
        tool_context: Any = None,
    ) -> str:
        """Search chat history.

        Args:
            keyword: Search keyword. Empty returns the most recent messages.
            agent: Agent name to search. Empty searches the current agent.
            limit: Maximum number of messages to return.

        Returns:
            Formatted history messages, one per line.
        """
        # FunctionTool injects this context and omits it from the model-visible
        # schema. Bind every lookup to the current Session owner instead of the
        # historical ``default`` identity used by process-wide tool setup.
        session = getattr(tool_context, "session", None)
        context_user_id = getattr(session, "user_id", None)
        effective_user_id = (
            context_user_id
            if isinstance(context_user_id, str) and context_user_id
            else user_id
        )
        target_agent = agent or default_agent
        if not target_agent:
            return "No agent specified."
        if isinstance(limit, bool) or not isinstance(limit, int):
            return "History limit must be an integer."
        limit = min(max(limit, 1), 100)
        if len(keyword) > 500:
            return "History keyword is too long."

        scoped = history_service
        if session is not None and hasattr(session, 'app_name'):
            from ..history import history_for_app
            scoped = history_for_app(history_service, session.app_name)

        if keyword:
            messages = await scoped.search(
                effective_user_id, target_agent, keyword, limit=limit,
            )
        else:
            messages = await scoped.get_agent_history(
                effective_user_id, target_agent, limit=limit,
            )

        if not messages:
            return "No history found."

        lines: list[str] = []
        for m in messages:
            dt = datetime.fromtimestamp(m.created_at).strftime("%m-%d %H:%M")
            role = "User" if m.role == "user" else "AI"
            agent_tag = f" [{m.agent}]" if not agent and not default_agent else ""
            content = m.content[:200]
            if len(m.content) > 200:
                content += "..."
            lines.append(f"[{dt}]{agent_tag} {role}: {content}")

        return "\n".join(lines)

    return search_history
