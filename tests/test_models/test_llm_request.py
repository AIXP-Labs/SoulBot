"""Tests for LLM request tool registration and host scheduling schema."""

from __future__ import annotations

import logging

import pytest
from pydantic import ValidationError

from soulbot.events import Content, Part, ProviderReasoningDelta
from soulbot.models.llm_request import LlmRequest, LlmResponse
from soulbot.tools import FunctionTool


def test_model_schema_adds_wait_for_previous_without_mutating_native_schema():
    def lookup(query: str) -> str:
        return query

    tool = FunctionTool(lookup)
    request = LlmRequest()
    request.append_tools([tool])

    schema = request.get_tools_schema()[0]["function"]

    assert "wait_for_previous" in schema["parameters"]["properties"]
    assert "wait_for_previous" not in tool.get_declaration()["parameters"]["properties"]


def test_native_wait_for_previous_parameter_is_not_replaced():
    def lookup(wait_for_previous: bool) -> bool:
        return wait_for_previous

    tool = FunctionTool(lookup)
    request = LlmRequest()
    request.append_tools([tool])

    schema = request.get_tools_schema()[0]["function"]

    assert tool.declares_parameter("wait_for_previous") is True
    assert schema["parameters"]["properties"]["wait_for_previous"] == {
        "type": "boolean"
    }


def test_duplicate_tool_registration_warns_and_uses_later_tool(caplog):
    def first() -> str:
        return "first"

    def second() -> str:
        return "second"

    first.__name__ = second.__name__ = "same_name"
    first_tool = FunctionTool(first)
    second_tool = FunctionTool(second)
    request = LlmRequest()

    with caplog.at_level(logging.WARNING, logger="soulbot.models.llm_request"):
        request.append_tools([first_tool, second_tool])

    assert request.tools_dict["same_name"] is second_tool
    assert "Duplicate tool name 'same_name'" in caplog.text


def test_reasoning_response_is_partial_and_separate_from_content():
    reasoning = ProviderReasoningDelta(
        update_type="agent_thought_chunk",
        sequence=0,
        text="reasoning",
    )

    response = LlmResponse(partial=True, reasoning=reasoning)
    assert response.content is None

    with pytest.raises(ValidationError, match="must be partial"):
        LlmResponse(reasoning=reasoning)
    with pytest.raises(ValidationError, match="cannot contain model content"):
        LlmResponse(
            partial=True,
            reasoning=reasoning,
            content=Content(role="model", parts=[Part(text="mixed")]),
        )
