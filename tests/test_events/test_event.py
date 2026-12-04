"""Tests for Event data models."""

import pytest
from pydantic import ValidationError

from soulbot.events import (
    Content,
    Event,
    EventActions,
    FunctionCall,
    FunctionResponse,
    Part,
    ProviderReasoningDelta,
    RecoveryProgress,
)


class TestPart:
    def test_text_part(self):
        p = Part(text="hello")
        assert p.text == "hello"
        assert p.function_call is None
        assert p.function_response is None

    def test_function_call_part(self):
        fc = FunctionCall(name="get_weather", args={"city": "Tokyo"})
        p = Part(function_call=fc)
        assert p.text is None
        assert p.function_call.name == "get_weather"
        assert p.function_call.args == {"city": "Tokyo"}
        assert p.function_call.id  # auto-generated

    def test_function_response_part(self):
        fr = FunctionResponse(name="get_weather", response={"temp": 20})
        p = Part(function_response=fr)
        assert p.function_response.name == "get_weather"
        assert p.function_response.response == {"temp": 20}


class TestContent:
    def test_defaults(self):
        c = Content()
        assert c.role == "model"
        assert c.parts == []

    def test_user_content(self):
        c = Content(role="user", parts=[Part(text="hi")])
        assert c.role == "user"
        assert len(c.parts) == 1
        assert c.parts[0].text == "hi"


class TestEventActions:
    def test_defaults(self):
        ea = EventActions()
        assert ea.state_delta == {}
        assert ea.artifact_delta == {}
        assert ea.transfer_to_agent is None
        assert ea.escalate is None
        assert ea.skip_summarization is None

    def test_state_delta(self):
        ea = EventActions(state_delta={"count": 5})
        assert ea.state_delta["count"] == 5

    def test_transfer(self):
        ea = EventActions(transfer_to_agent="billing_agent")
        assert ea.transfer_to_agent == "billing_agent"


class TestEvent:
    def test_defaults(self):
        e = Event()
        assert e.id  # auto-generated UUID
        assert e.author == ""
        assert e.content is None
        assert e.partial is False
        assert e.synthetic is False
        assert e.actions.state_delta == {}
        assert e.error_code is None

    def test_event_with_content(self):
        content = Content(role="model", parts=[Part(text="Hello!")])
        e = Event(author="greeter", content=content)
        assert e.author == "greeter"
        assert e.content.parts[0].text == "Hello!"

    def test_get_function_calls(self):
        fc1 = FunctionCall(name="tool_a", args={"x": 1})
        fc2 = FunctionCall(name="tool_b", args={"y": 2})
        content = Content(
            role="model",
            parts=[Part(function_call=fc1), Part(text="thinking"), Part(function_call=fc2)],
        )
        e = Event(author="agent", content=content)
        calls = e.get_function_calls()
        assert len(calls) == 2
        assert calls[0].name == "tool_a"
        assert calls[1].name == "tool_b"

    def test_get_function_calls_empty(self):
        e = Event(author="agent", content=Content(parts=[Part(text="done")]))
        assert e.get_function_calls() == []

    def test_get_function_calls_no_content(self):
        e = Event()
        assert e.get_function_calls() == []

    def test_get_function_responses(self):
        fr = FunctionResponse(name="tool_a", response={"result": 42})
        content = Content(role="user", parts=[Part(function_response=fr)])
        e = Event(author="user", content=content)
        responses = e.get_function_responses()
        assert len(responses) == 1
        assert responses[0].response == {"result": 42}

    def test_is_final_response_text(self):
        content = Content(role="model", parts=[Part(text="final answer")])
        e = Event(author="agent", content=content)
        assert e.is_final_response() is True

    def test_is_final_response_user_text(self):
        content = Content(role="user", parts=[Part(text="original request")])
        e = Event(author="user", content=content)
        assert e.is_final_response() is False

    def test_is_final_response_function_call(self):
        fc = FunctionCall(name="tool", args={})
        content = Content(role="model", parts=[Part(function_call=fc)])
        e = Event(author="agent", content=content)
        assert e.is_final_response() is False

    def test_is_final_response_partial(self):
        content = Content(role="model", parts=[Part(text="streaming...")])
        e = Event(author="agent", content=content, partial=True)
        assert e.is_final_response() is False

    def test_is_final_response_internal(self):
        content = Content(role="model", parts=[Part(text="delegated audit output")])
        e = Event(author="agent", content=content, internal=True)
        assert e.is_final_response() is False

    def test_is_final_response_synthetic_input(self):
        content = Content(role="user", parts=[Part(text="host resume")])
        event = Event(author="user", content=content, synthetic=True)

        assert event.is_final_response() is False
        assert Event.model_validate(event.model_dump()).synthetic is True

    def test_skip_summarization_makes_function_response_final(self):
        content = Content(
            role="user",
            parts=[
                Part(
                    function_response=FunctionResponse(
                        name="direct_result",
                        response={"result": "done"},
                    )
                )
            ],
        )
        e = Event(
            author="agent",
            content=content,
            actions=EventActions(skip_summarization=True),
        )
        assert e.is_final_response() is True

    def test_is_final_response_no_content(self):
        e = Event(author="agent")
        assert e.is_final_response() is False

    def test_serialization_roundtrip(self):
        fc = FunctionCall(name="test", args={"a": 1})
        content = Content(role="model", parts=[Part(function_call=fc)])
        e = Event(
            author="agent",
            content=content,
            internal=True,
            synthetic=True,
            actions=EventActions(state_delta={"key": "val"}),
        )
        data = e.model_dump()
        e2 = Event.model_validate(data)
        assert e2.author == "agent"
        assert e2.content.parts[0].function_call.name == "test"
        assert e2.internal is True
        assert e2.synthetic is True
        assert e2.actions.state_delta == {"key": "val"}

    def test_recovery_progress_roundtrip_is_content_free_and_nonterminal(self):
        event = Event(
            author="system",
            internal=True,
            recovery=RecoveryProgress(
                state="scheduled",
                attempt=1,
                max_attempts=3,
                delay_seconds=10,
                error_code="ACP_PROMPT_INTERRUPTED",
            ),
        )

        restored = Event.model_validate(event.model_dump())
        assert restored.recovery == event.recovery
        assert restored.content is None
        assert restored.is_final_response() is False

    def test_reasoning_event_is_partial_and_content_free(self):
        reasoning = ProviderReasoningDelta(
            update_type="agent_thought_chunk",
            sequence=0,
            text="provider reasoning",
        )
        event = Event(author="agent", partial=True, reasoning=reasoning)

        assert event.content is None
        assert event.reasoning.text == "provider reasoning"
        assert Event.model_validate(event.model_dump()) == event

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"partial": False},
            {
                "partial": True,
                "content": Content(role="model", parts=[Part(text="mixed")]),
            },
            {"partial": True, "internal": True},
            {"partial": True, "synthetic": True},
        ],
    )
    def test_reasoning_event_rejects_non_transient_shapes(self, kwargs):
        reasoning = ProviderReasoningDelta(
            update_type="agent_thought_chunk",
            sequence=0,
            text="provider reasoning",
        )

        with pytest.raises(ValidationError):
            Event(author="agent", reasoning=reasoning, **kwargs)

    def test_reasoning_delta_requires_text_or_truncation(self):
        with pytest.raises(ValidationError, match="text or mark truncation"):
            ProviderReasoningDelta(
                update_type="agent_thought_chunk",
                sequence=0,
            )

        marker = ProviderReasoningDelta(
            update_type="agent_thought_chunk",
            sequence=1,
            truncated=True,
        )
        assert marker.text == ""
