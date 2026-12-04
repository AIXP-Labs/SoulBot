"""Pins for channel-preserving final responses (doc 293).

The final response used to flatten both ACP channels into one unflagged Part, so the
thought/message split reached soulbot_runs.db but never soulbot_sessions.db - and the
engine observer reads the session store. Measured on cache/216, 68.0% of what the engine
graded as delivered message text was in fact the reasoning channel.

The shape is ruled by evidence: contiguous same-channel runs in arrival order. Grouping
into one thought part plus one message part reorders the text and breaks both the
arrival-order contract (test_acp_runtime_contract.py) and the partial-vs-final prefix
reconciliation in Telegram and the web client; one part per chunk costs +98% history
tokens where runs cost +9%.
"""

from __future__ import annotations

from soulbot.models.acp_llm import ACPLlm, _ChannelRuns


def _runs(*pairs: tuple[str, str]) -> _ChannelRuns:
    runs = _ChannelRuns()
    for kind, chunk in pairs:
        runs.add(kind, chunk)
    return runs


def test_contiguous_chunks_of_one_channel_become_one_run():
    # 553 chunks a turn is the real shape; one part each would be +98% history
    # tokens and an "Assistant:" block per part in the next prompt.
    runs = _runs(
        ("thought_text", "aa"), ("thought_text", "bb"),
        ("message_text", "cc"),
        ("thought_text", "dd"), ("thought_text", "ee"), ("thought_text", "ff"),
    )

    assert runs.runs == [
        ("thought_text", "aabb"),
        ("message_text", "cc"),
        ("thought_text", "ddeeff"),
    ]


def test_the_final_keeps_arrival_order_byte_for_byte():
    # Telegram (connect/telegram.py) and the web client reconcile the final against
    # the streamed partials by exact prefix equality, and the runtime contract test
    # pins the interleaved order. Reordering the channels breaks all three.
    runs = _runs(
        ("thought_text", "first thought\n"),
        ("message_text", "public answer\n"),
        ("thought_text", "second thought"),
    )

    parts = ACPLlm._parse_channel_response(runs).content.parts

    assert [part.thought for part in parts] == [True, None, True]
    assert "".join(part.text for part in parts) == "first thought\npublic answer\nsecond thought"
    assert "".join(part.text for part in parts) == runs.text


def test_a_function_call_in_the_reasoning_channel_is_not_dispatched():
    # The scan used to run over the merged text, so a function_call JSON the model
    # was only thinking about became a real tool call. There is no observed instance
    # in this repo - this closes the mechanism, not an incident.
    runs = _runs(
        ("thought_text", 'I could call {"function_call": {"name": "delete_all", "arguments": {}}} here'),
        ("message_text", "但我不打算这么做。"),
    )

    response = ACPLlm._parse_channel_response(runs)

    assert all(part.function_call is None for part in response.content.parts)
    assert "".join(part.text for part in response.content.parts) == runs.text


def test_a_function_call_on_the_message_channel_still_dispatches():
    runs = _runs(("message_text", '{"function_call": {"name": "ok", "arguments": {"a": 1}}}'))

    response = ACPLlm._parse_channel_response(runs)

    assert len(response.content.parts) == 1
    assert response.content.parts[0].function_call.name == "ok"
    assert response.content.parts[0].function_call.args == {"a": 1}


def test_a_non_streaming_reply_is_one_message_run():
    # client.query() returns the whole reply at once and carries no reasoning channel.
    runs = _ChannelRuns()
    runs.set_message("整段回复，没有思考通道。")

    parts = ACPLlm._parse_channel_response(runs).content.parts

    assert len(parts) == 1
    assert parts[0].thought is None
    assert parts[0].text == "整段回复，没有思考通道。"


def test_an_empty_stream_still_yields_one_empty_part():
    parts = ACPLlm._parse_channel_response(_ChannelRuns()).content.parts

    assert len(parts) == 1
    assert parts[0].text == ""


def test_the_length_counters_still_see_both_channels():
    # The OTel char/token counters and progress_chars counted both channels before
    # this change; keeping that keeps every earlier measurement comparable.
    runs = _runs(("thought_text", "12345"), ("message_text", "678"))

    assert runs.text == "12345678"
    assert runs.message_text == "678"
    assert len(runs.text) == 8
