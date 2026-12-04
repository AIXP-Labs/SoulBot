"""Linear accumulation and real-connector byte/order controls; no live CLI."""

from __future__ import annotations

import hashlib

import pytest

from soulbot.models.acp_llm import ACPLlm, _ChannelRuns

from .conftest import errors, make_request
from .test_acp_typed_stream_budget import Connector, install


class NoPrefixConcatenation(str):
    """Detect repeated prefix copying without a platform timing threshold."""

    def __add__(self, other):
        raise AssertionError("ACCUMULATED_PREFIX_MUST_NOT_BE_CONCATENATED_PER_CHUNK")

    def __iadd__(self, other):
        raise AssertionError("ACCUMULATED_PREFIX_MUST_NOT_BE_CONCATENATED_PER_CHUNK")


@pytest.mark.parametrize("kind", ["message_text", "thought_text"])
def test_same_channel_does_not_copy_accumulated_prefix_on_add(kind):
    chunk = NoPrefixConcatenation("x" * 128)
    runs = _ChannelRuns()
    for _ in range(65536):
        runs.add(kind, chunk)
    expected = "".join([chunk] * 65536)
    assert runs.runs == [(kind, expected)]
    assert runs.text == expected
    assert runs.message_text == (expected if kind == "message_text" else "")


def test_snapshot_reads_do_not_change_later_channel_order_or_bytes():
    runs = _ChannelRuns()
    for kind, chunk in [("message_text", "甲\r\n"), ("message_text", ""),
                        ("message_text", "乙"), ("thought_text", "思"),
                        ("thought_text", "考\n"), ("message_text", "答")]:
        runs.add(kind, chunk)
    first = runs.runs
    assert first == [("message_text", "甲\r\n乙"), ("thought_text", "思考\n"),
                     ("message_text", "答")]
    assert runs.message_text == "甲\r\n乙答"
    assert runs.text == "甲\r\n乙思考\n答"
    runs.add("message_text", "案")
    runs.add("thought_text", "后")
    assert first[-1] == ("message_text", "答")
    assert runs.runs == first[:-1] + [("message_text", "答案"), ("thought_text", "后")]


def test_set_message_replaces_previous_runs_and_empty_state():
    runs = _ChannelRuns()
    runs.add("thought_text", "old thought")
    runs.add("message_text", "old message")
    runs.set_message("new\r\n正文")
    assert runs.runs == [("message_text", "new\r\n正文")]
    assert runs.text == runs.message_text == "new\r\n正文"
    runs.set_message("")
    runs.add("message_text", "")
    assert runs.runs == [] and runs.text == runs.message_text == ""


@pytest.mark.asyncio
async def test_actual_connector_default_limit_many_chunks_keeps_exact_final(monkeypatch, tmp_path):
    monkeypatch.setenv("SOULBOT_ACP_STREAM_TRACE", "off")
    text = "x" * 128
    client = Connector(tmp_path, [("agent_message_chunk", text)] * 65536)
    # The small lifecycle fixture's 2s prompt deadline is not a performance
    # threshold for a full default-size workload on every test platform.
    client.config.timeout_prompt = client.config.timeout_stream = 60
    llm, pool, fallback = install(monkeypatch, client)
    partial_chunks, final = 0, None
    digest = hashlib.sha256()
    async for response in llm.generate_content_async(make_request(), stream=True):
        assert not response.error_code
        if response.partial and response.content:
            for part in response.content.parts:
                assert not part.thought
                digest.update(part.text.encode("utf-8"))
                partial_chunks += 1
        elif response.content:
            assert final is None
            final = response
    assert partial_chunks == 65536
    assert final is not None and len(final.content.parts) == 1
    assert len(final.content.parts[0].text.encode("utf-8")) == 8388608
    assert hashlib.sha256(final.content.parts[0].text.encode("utf-8")).hexdigest() == digest.hexdigest()
    assert client.calls == pool.acquisitions == 1 and not fallback
    assert client._update_callback is None


@pytest.mark.asyncio
@pytest.mark.parametrize("show_thoughts", [True, False])
async def test_actual_connector_large_mixed_channels_partial_final_unchanged(monkeypatch, tmp_path, show_thoughts):
    monkeypatch.setenv("SOULBOT_ACP_STREAM_TRACE", "off")
    updates = []
    expected_runs = []
    for run in range(64):
        thought = run % 2 == 0
        channel = "agent_thought_chunk" if thought else "agent_message_chunk"
        chunk = "想\r\n" if thought else "答\n"
        updates.extend([(channel, chunk)] * 64)
        if not thought or show_thoughts:
            expected_runs.append((thought, chunk * 64))
    client = Connector(tmp_path, updates)
    llm, pool, fallback = install(monkeypatch, client, show_thoughts=show_thoughts)
    responses = [response async for response in llm.generate_content_async(make_request(), stream=True)]
    assert not errors(responses)
    final = next(response for response in responses if not response.partial and response.content)
    actual = [(bool(part.thought), part.text) for part in final.content.parts]
    if not show_thoughts:
        # Hidden thoughts do not create a visible channel boundary.
        expected_runs = [(False, "".join(text for _, text in expected_runs))]
    assert actual == expected_runs
    public_partial = "".join(part.text for response in responses if response.partial and response.content
                             for part in response.content.parts if not part.thought)
    assert public_partial == "".join(text for thought, text in expected_runs if not thought)
    assert client.calls == pool.acquisitions == 1 and not fallback
    assert client._update_callback is None


def test_thought_function_call_still_is_not_dispatched():
    runs = _ChannelRuns()
    runs.add("thought_text", '{"function_call":{"name":"must_not_execute","arguments":{}}}')
    runs.add("message_text", "保留原文")
    response = ACPLlm._parse_channel_response(runs)
    assert all(part.function_call is None for part in response.content.parts)
    assert [(bool(part.thought), part.text) for part in response.content.parts] == runs_as_parts(runs)


def runs_as_parts(runs):
    return [(kind == "thought_text", text) for kind, text in runs.runs]
