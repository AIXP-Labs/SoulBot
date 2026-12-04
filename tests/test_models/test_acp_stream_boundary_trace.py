"""Pins for the ACP stream-boundary instrument (doc 292).

cache/215 lost the line breaks around two node-info separators while the executor's
render claim for those blocks was byte-identical to the four that arrived intact. The
received text is ``"".join`` of the message chunks, so the break was already absent on
arrival; what the joined text cannot say is whether it was absent inside one chunk or
between two of them. Only the first case is the executor's doing.
"""

from __future__ import annotations

import json
from pathlib import Path

from soulbot.models.acp_llm import _StreamBoundaryTrace


def _read(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_the_trace_records_boundaries_and_never_content(tmp_path, monkeypatch):
    target = tmp_path / "trace.jsonl"
    monkeypatch.setenv("SOULBOT_ACP_STREAM_TRACE", str(target))
    secret = "the user asked about their private thing"
    trace = _StreamBoundaryTrace()

    trace.note("message_text", secret)
    trace.note("thought_text", "reasoning nobody may store")
    trace.flush()

    payload = _read(target)[0]
    assert payload["schema"] == "acp_stream_boundary.v1"
    assert payload["kinds"] == {"message_text": 1, "thought_text": 1}
    assert payload["text_chars"] == len(secret) + len("reasoning nobody may store")
    body = json.dumps(payload, ensure_ascii=False)
    assert "private thing" not in body, "chunk content must never reach the trace"
    assert "reasoning nobody" not in body
    for record in payload["records"]:
        assert set(record) == {"k", "n", "l", "t", "s"}


def test_glue_inside_one_chunk_is_distinguishable_from_glue_between_two(tmp_path, monkeypatch):
    # This is the whole point of the instrument. Same joined text, two origins:
    # one chunk that already lacked the break, versus two chunks whose edges are
    # both bare. Only the first is the executor emitting a glued separator.
    separator = "━" * 10 + " [1/6] Start " + "━" * 10

    inside = tmp_path / "inside.jsonl"
    monkeypatch.setenv("SOULBOT_ACP_STREAM_TRACE", str(inside))
    one = _StreamBoundaryTrace()
    one.note("message_text", f"so I'll execute it now.{separator}\n")
    one.flush()

    between = tmp_path / "between.jsonl"
    monkeypatch.setenv("SOULBOT_ACP_STREAM_TRACE", str(between))
    two = _StreamBoundaryTrace()
    two.note("message_text", "so I'll execute it now.")
    two.note("message_text", f"{separator}\n")
    two.flush()

    glued_in_one = _read(inside)[0]["records"]
    split_in_two = _read(between)[0]["records"]

    # one chunk carrying both the prose and the separator, no leading break
    assert len(glued_in_one) == 1
    assert glued_in_one[0]["s"] is True and glued_in_one[0]["l"] == 0
    # two chunks: the separator arrived on its own, the break was never sent
    assert len(split_in_two) == 2
    assert split_in_two[0]["s"] is False and split_in_two[0]["t"] == 0
    assert split_in_two[1]["s"] is True and split_in_two[1]["l"] == 0


def test_a_well_formed_boundary_shows_its_line_feeds(tmp_path, monkeypatch):
    target = tmp_path / "clean.jsonl"
    monkeypatch.setenv("SOULBOT_ACP_STREAM_TRACE", str(target))
    trace = _StreamBoundaryTrace()

    trace.note("message_text", "\n\n" + "━" * 10 + " [3/6] CastHexagram " + "━" * 10 + "\n")
    trace.flush()

    record = _read(target)[0]["records"][0]
    assert record["s"] is True
    assert record["l"] == 2 and record["t"] == 1


def test_the_trace_can_be_switched_off(tmp_path, monkeypatch):
    target = tmp_path / "off.jsonl"
    monkeypatch.setenv("SOULBOT_ACP_STREAM_TRACE", "0")
    trace = _StreamBoundaryTrace()

    trace.note("message_text", "anything at all")
    trace.flush()

    assert not target.exists()
    assert list(tmp_path.iterdir()) == []


def test_a_long_stream_caps_its_records_but_keeps_counting(tmp_path, monkeypatch):
    # A run is tens of thousands of chunks; the file must stay bounded while the
    # kind counts - the half that answers the thought-channel question - stay true.
    from soulbot.models import acp_llm

    target = tmp_path / "capped.jsonl"
    monkeypatch.setenv("SOULBOT_ACP_STREAM_TRACE", str(target))
    monkeypatch.setattr(acp_llm, "_STREAM_TRACE_MAX_CHUNKS", 3)
    trace = _StreamBoundaryTrace()

    for _ in range(10):
        trace.note("message_text", "x")
    trace.flush()

    payload = _read(target)[0]
    assert payload["chunks_recorded"] == 3
    assert payload["chunks_dropped"] == 7
    assert payload["kinds"] == {"message_text": 10}


def test_flushing_an_empty_stream_writes_nothing(tmp_path, monkeypatch):
    target = tmp_path / "empty.jsonl"
    monkeypatch.setenv("SOULBOT_ACP_STREAM_TRACE", str(target))

    _StreamBoundaryTrace().flush()

    assert not target.exists()
