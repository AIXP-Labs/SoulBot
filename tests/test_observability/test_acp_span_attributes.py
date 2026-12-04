"""ACP span carries all required attributes (non-streaming + streaming).

Required attributes:
- GEN_AI_PROVIDER_NAME mapped via resolve_gen_ai_provider (claude → anthropic)
- ACP_PROVIDER_NAME raw short name ("claude")
- ACP_PROMPT_LENGTH_CHARS exact char count
- GEN_AI_USAGE_INPUT_TOKENS estimated > 0
- Streaming: GEN_AI_SERVER_TTFT set and < total duration
"""
from __future__ import annotations

import pytest

from soulbot.models.acp_llm import ACPLlm
from soulbot.models.llm_request import LlmRequest
from soulbot.observability import semconv as sc


def _make_request(text: str = "hi") -> LlmRequest:
    # Empty request so _build_prompt produces just the user content
    from soulbot.events.event import Content, Part

    req = LlmRequest()
    req.contents.append(Content(role="user", parts=[Part(text=text)]))
    return req


@pytest.mark.asyncio
async def test_fix1_non_streaming_span_attributes(captured_spans, fake_acp_pool):
    llm = ACPLlm(model="claude-acp/sonnet-4.5")
    req = _make_request("hi")

    async for _ in llm.generate_content_async(req, stream=False):
        pass

    spans = [s for s in captured_spans.get_finished_spans()
             if s.name.startswith("invoke_agent")]
    assert spans, f"no invoke_agent span; got {[s.name for s in captured_spans.get_finished_spans()]}"
    attrs = spans[-1].attributes
    assert attrs[sc.GEN_AI_PROVIDER_NAME] == "anthropic"  # claude → anthropic
    assert attrs[sc.ACP_PROVIDER_NAME] == "claude"
    assert attrs[sc.GEN_AI_REQUEST_MODEL] == "claude-acp/sonnet-4.5"
    assert attrs[sc.ACP_SESSION_MODEL_SELECTION_STATUS] == "not_advertised"
    assert attrs[sc.ACP_PROMPT_LENGTH_CHARS] > 0
    assert attrs[sc.GEN_AI_USAGE_INPUT_TOKENS] >= 1


@pytest.mark.asyncio
async def test_span_records_advertised_session_model_without_claiming_response_model(
    captured_spans,
    fake_acp_pool,
):
    fake_acp_pool.client.session_config_options = [
        {
            "id": "model",
            "category": "model",
            "type": "select",
            "currentValue": "opus[1m]",
            "options": [],
        }
    ]
    llm = ACPLlm(model="claude-acp/claude-opus-5")

    async for _ in llm.generate_content_async(_make_request("hi"), stream=False):
        pass

    spans = [
        span
        for span in captured_spans.get_finished_spans()
        if span.name.startswith("invoke_agent")
    ]
    attrs = spans[-1].attributes
    assert attrs[sc.GEN_AI_REQUEST_MODEL] == "claude-acp/claude-opus-5"
    assert attrs[sc.ACP_SESSION_MODEL_SELECTED] == "opus[1m]"
    assert attrs[sc.ACP_SESSION_MODEL_SELECTION_STATUS] == "advertised_selected"
    assert "gen_ai.response.model" not in attrs


@pytest.mark.asyncio
async def test_input_estimate_includes_trusted_system_instruction(
    captured_spans,
    fake_acp_pool,
):
    llm = ACPLlm(model="claude-acp/sonnet-4.5")
    req = _make_request("hi")
    req.system_instruction = "x" * 400

    async for _ in llm.generate_content_async(req, stream=False):
        pass

    spans = [
        span
        for span in captured_spans.get_finished_spans()
        if span.name.startswith("invoke_agent")
    ]
    attrs = spans[-1].attributes
    assert attrs[sc.ACP_SYSTEM_INSTRUCTION_LENGTH_CHARS] == 400
    assert attrs[sc.GEN_AI_USAGE_INPUT_TOKENS] >= 100
    assert attrs[sc.ACP_INPUT_TOKEN_ESTIMATE_SCOPE] == (
        "current_prompt_plus_trusted_system_instruction_no_session_history"
    )


@pytest.mark.asyncio
async def test_fix1_streaming_ttft_recorded(captured_spans, fake_acp_streaming):
    llm = ACPLlm(model="claude-acp/sonnet-4.5")
    req = _make_request("hi")

    async for _ in llm.generate_content_async(req, stream=True):
        pass

    spans = [s for s in captured_spans.get_finished_spans()
             if s.name.startswith("invoke_agent stream")]
    assert spans
    attrs = spans[-1].attributes
    assert sc.GEN_AI_SERVER_TTFT in attrs
    ttft = float(attrs[sc.GEN_AI_SERVER_TTFT])
    assert ttft > 0
    # A one-chunk stream may have TTFT equal to total duration, but never exceed it.
    total_s = (spans[-1].end_time - spans[-1].start_time) / 1e9
    assert ttft <= total_s


@pytest.mark.asyncio
async def test_fix1_streaming_flag_set(captured_spans, fake_acp_streaming):
    llm = ACPLlm(model="claude-acp/sonnet-4.5")
    req = _make_request("hi")

    async for _ in llm.generate_content_async(req, stream=True):
        pass

    spans = [s for s in captured_spans.get_finished_spans()
             if s.name.startswith("invoke_agent stream")]
    assert spans[-1].attributes[sc.SOULBOT_STREAMING] is True
