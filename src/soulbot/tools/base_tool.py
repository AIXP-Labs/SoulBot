"""BaseTool — abstract base class for all tools."""

from __future__ import annotations

import copy
import math
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from ..agents.context import ToolContext


WAIT_FOR_PREVIOUS_ARGUMENT = "wait_for_previous"
WAIT_FOR_PREVIOUS_DESCRIPTION = (
    "Set to true when this call depends on an earlier tool call in the same "
    "model response. Independent calls run in parallel by default."
)


class BaseTool(ABC):
    """Base class for all tools.

    Subclasses must implement :meth:`get_declaration` and :meth:`run_async`.
    """

    def __init__(
        self,
        *,
        name: str,
        description: str = "",
        timeout: float | None = None,
        parallel_safe: bool = True,
    ) -> None:
        if timeout is not None:
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
                raise ValueError("tool timeout must be a finite number greater than zero")
            try:
                timeout = float(timeout)
            except (OverflowError, TypeError, ValueError):
                raise ValueError(
                    "tool timeout must be a finite number greater than zero"
                ) from None
            if not math.isfinite(timeout) or timeout <= 0:
                raise ValueError("tool timeout must be a finite number greater than zero")
        if not isinstance(parallel_safe, bool):
            raise TypeError("parallel_safe must be a boolean")

        self.name = name
        self.description = description
        self.timeout = timeout  # per-tool timeout (seconds), overrides RunConfig
        # True preserves SoulBot's historical same-response parallel execution.
        # Stateful tools can opt out to become an execution barrier.
        self.parallel_safe = parallel_safe

    @property
    def has_pending_sync_work(self) -> bool:
        """Whether an unsafe synchronous worker still owns the execution barrier."""
        return False

    # ------------------------------------------------------------------
    # Schema — returns OpenAI-compatible function schema
    # ------------------------------------------------------------------

    @abstractmethod
    def get_declaration(self) -> Optional[dict]:
        """Return an OpenAI-compatible function schema dict.

        Example return value::

            {
                "name": "get_weather",
                "description": "Get the weather for a city",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "city": {"type": "string", "description": "City name"}
                    },
                    "required": ["city"]
                }
            }

        Return ``None`` if this tool does not need a schema (e.g. built-in
        tools that only modify the request).
        """
        ...

    def declares_parameter(self, name: str) -> bool:
        """Return whether the tool owns *name* in its native declaration."""
        declaration = self.get_declaration()
        if not isinstance(declaration, dict):
            return False
        parameters = declaration.get("parameters")
        if not isinstance(parameters, dict):
            return False
        properties = parameters.get("properties")
        return isinstance(properties, dict) and name in properties

    def get_llm_declaration(self) -> Optional[dict]:
        """Return the model schema with SoulBot's scheduling control added.

        A native ``wait_for_previous`` parameter is left untouched and remains
        application-owned. This avoids stealing an existing function argument.
        """
        declaration = self.get_declaration()
        if not isinstance(declaration, dict):
            return declaration

        parameters = declaration.get("parameters")
        if not isinstance(parameters, dict) or parameters.get("type") != "object":
            return declaration
        properties = parameters.get("properties")
        if properties is not None and not isinstance(properties, dict):
            return declaration
        if isinstance(properties, dict) and WAIT_FOR_PREVIOUS_ARGUMENT in properties:
            return declaration

        enriched = copy.deepcopy(declaration)
        enriched_parameters = enriched.setdefault("parameters", {})
        enriched_properties = enriched_parameters.setdefault("properties", {})
        enriched_properties[WAIT_FOR_PREVIOUS_ARGUMENT] = {
            "type": "boolean",
            "description": WAIT_FOR_PREVIOUS_DESCRIPTION,
        }
        return enriched

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------

    @abstractmethod
    async def run_async(
        self, *, args: dict[str, Any], tool_context: "ToolContext"
    ) -> Any:
        """Execute the tool with the given arguments.

        Args:
            args: Arguments filled in by the LLM.
            tool_context: The current invocation context.

        Returns:
            The tool result (will be serialized to JSON for the LLM).
        """
        ...
