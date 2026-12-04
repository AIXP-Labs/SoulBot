"""LlmRequest / LlmResponse / GenerateContentConfig — LLM communication models."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

from ..events.event import Content, ExecutionActivity, ProviderReasoningDelta

if TYPE_CHECKING:
    from ..tools.base_tool import BaseTool


logger = logging.getLogger(__name__)


class GenerateContentConfig(BaseModel):
    """Configuration for a model generation call."""

    temperature: float = 0.7
    max_output_tokens: int = 4096
    top_p: float = 1.0
    stop_sequences: list[str] = Field(default_factory=list)


class LlmRequest(BaseModel):
    """A request to an LLM, built progressively by processors or the agent."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    model: Optional[str] = None
    """Model identifier (for example, ``"claude-acp/sonnet"``)."""

    contents: list[Content] = Field(default_factory=list)
    """Conversation history (user + model messages)."""

    system_instruction: Optional[str] = None
    """System-level instruction text."""

    prompt_format: Literal["text", "aisp_host"] = "text"
    """Host-selected transport format; content cannot opt itself into a format."""

    config: GenerateContentConfig = Field(default_factory=GenerateContentConfig)
    """Generation parameters."""

    tools_dict: dict[str, Any] = Field(default_factory=dict, exclude=True)
    """name → BaseTool mapping (used to look up tools for execution)."""

    metadata: dict[str, Any] = Field(default_factory=dict)
    """Arbitrary metadata carried through the pipeline (e.g. user_id)."""

    _runtime_model_settings: Any = PrivateAttr(default=None)
    _required_native_permission_binding: Any = PrivateAttr(default=None)
    _input_token_limit: Optional[int] = PrivateAttr(default=None)
    _input_token_estimator: Any = PrivateAttr(default=None)
    _required_prompt_format: Optional[str] = PrivateAttr(default=None)
    _command_response: Content | None = PrivateAttr(default=None)
    """Host CMD batch from this invocation. Empty when the request omits it."""

    def append_instructions(self, instructions: list[str]) -> None:
        """Append instruction text(s) to the system instruction."""
        if not instructions:
            return
        if self.prompt_format == "aisp_host":
            from ..host_prompt import merge_host_prompt

            self.system_instruction = merge_host_prompt(
                self.system_instruction or "", framework_instructions=instructions,
            )
            return
        new_text = "\n\n".join(instructions)
        if self.system_instruction:
            self.system_instruction += "\n\n" + new_text
        else:
            self.system_instruction = new_text

    def append_tools(self, tools: list["BaseTool"]) -> None:
        """Register tools into the request."""
        for tool in tools:
            previous = self.tools_dict.get(tool.name)
            if previous is not None and previous is not tool:
                logger.warning(
                    "Duplicate tool name '%s'; the later registration replaces %s",
                    tool.name,
                    type(previous).__name__,
                )
            self.tools_dict[tool.name] = tool

    def get_tools_schema(self) -> list[dict]:
        """Return OpenAI-compatible function schemas for all registered tools."""
        schemas = []
        for tool in self.tools_dict.values():
            decl = tool.get_llm_declaration()
            if decl:
                schemas.append({"type": "function", "function": decl})
        return schemas


class LlmResponse(BaseModel):
    """A response from an LLM."""

    content: Optional[Content] = None
    """The generated content."""

    partial: bool = False
    """True if this is a streaming chunk."""

    activity: Optional[ExecutionActivity] = None
    """Sanitized transient activity for long-running model requests."""

    reasoning: Optional[ProviderReasoningDelta] = None
    """Opt-in Provider reasoning delta kept separate from generated content."""

    error_code: Optional[str] = None
    error_message: Optional[str] = None
    error_details: dict[str, Any] = Field(default_factory=dict)
    """Privacy-safe structured failure metadata for control-plane handling."""

    crash_zero_progress: bool = False
    """True when an ACP_CRASH produced zero output (instant subprocess death).
    Runner uses consecutive zero-progress crashes as a circuit breaker
    (environment broken / user killing children — resuming would fight the
    user instead of recovering from a mid-run OOM)."""

    usage: Optional[dict[str, Any]] = None
    """Token usage info (model-dependent structure)."""

    @model_validator(mode="after")
    def _validate_reasoning_response(self) -> "LlmResponse":
        if self.reasoning is None:
            return self
        if not self.partial:
            raise ValueError("reasoning responses must be partial")
        if self.content is not None:
            raise ValueError("reasoning responses cannot contain model content")
        if self.error_code is not None:
            raise ValueError("reasoning responses cannot also be errors")
        return self
