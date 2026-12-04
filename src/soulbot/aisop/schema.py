"""AISOP blueprint models for Mermaid and structured JSON flow programs."""

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


def ensure_aisop_identity(content: dict[str, Any]) -> None:
    """Reject retired protocol declarations without rewriting input or evidence."""
    legacy_key = any(key.casefold() == "aisip" for key in content if isinstance(key, str))
    declared = content.get("protocol")
    legacy_declaration = isinstance(declared, str) and re.match(
        r"aisip\b", declared.strip(), re.IGNORECASE
    )
    if legacy_key or legacy_declaration:
        raise ValueError(
            "AISIP inputs are retired; migrate to .aisop.json and "
            "user.content.aisop.main (Mermaid string or JSON flow object)"
        )


class AisopToolAnnotations(BaseModel):
    """Tool behavior annotations (AIAP v14 P2-1)."""

    read_only: bool = False
    destructive: bool = False
    idempotent: bool = False
    open_world: bool = False


class AisopTool(BaseModel):
    """A tool declaration within an AISOP blueprint."""

    name: str
    description: str = ""
    parameters: dict[str, Any] = Field(default_factory=dict)
    required: bool = True
    fallback: str | None = None
    annotations: AisopToolAnnotations | None = None
    mcp_server: dict[str, Any] | None = None


class AisopCapabilities(BaseModel):
    """Runtime capability declaration (AIAP v14 P2-3)."""

    offered: list[str] = Field(default_factory=list)
    required: list[str] = Field(default_factory=list)


class AisopBlueprint(BaseModel):
    """A blueprint defining agent behavior through AISOP.

    Attributes:
        name: Unique blueprint identifier.
        version: Semantic version string.
        description: Human-readable description.
        protocol: Canonical protocol identity, always "aisop".
        workflow: Mermaid flowchart string, or empty for structured flows.
        flow: Structured JSON flow graph for JSON-flow AISOP.
        functions: Mapping of node name to action description.
        tools: List of tool declarations available to the agent.
        system_directive: Additional system-level instructions.
        metadata: Arbitrary key-value metadata.
        registry_uri: Optional federated registry endpoint.
        capabilities: Runtime capability declaration.
        ui: UI component declarations.
        identity: Program identity verification.
    """

    name: str
    version: str = "1.0"
    description: str = ""
    protocol: Literal["aisop"] = "aisop"
    workflow: str = ""
    flow: dict[str, Any] = Field(default_factory=dict)
    functions: dict[str, Any] = Field(default_factory=dict)
    tools: list[AisopTool] = Field(default_factory=list)
    system_directive: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)
    registry_uri: str | None = None
    capabilities: AisopCapabilities | None = None
    ui: dict[str, Any] | None = None
    identity: dict[str, Any] | None = None

    @model_validator(mode="before")
    @classmethod
    def check_protocol_identity(cls, value: Any) -> Any:
        if isinstance(value, dict):
            ensure_aisop_identity(value)
        return value
