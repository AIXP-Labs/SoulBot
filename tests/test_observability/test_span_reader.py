"""Bounded and privacy-safe span reader tests."""

import io
import json
from pathlib import Path

import pytest

from soulbot.observability.span_reader import read_spans_jsonl, sanitize_span_for_api


def _line(index: int) -> str:
    return json.dumps({
        "name": f"span-{index}",
        "context": {"trace_id": f"trace-{index}", "span_id": f"span-{index}"},
    })


def test_bounded_reader_keeps_newest_records(tmp_path):
    path = tmp_path / "spans.jsonl"
    path.write_text("\n".join(_line(i) for i in range(20)) + "\n", encoding="utf-8")

    result = read_spans_jsonl(path, max_spans=3)

    assert [span["name"] for span in result.spans] == ["span-17", "span-18", "span-19"]
    assert result.truncated is True


def test_byte_window_starts_at_complete_line(tmp_path):
    path = tmp_path / "spans.jsonl"
    path.write_text("\n".join(_line(i) for i in range(20)) + "\n", encoding="utf-8")

    result = read_spans_jsonl(path, max_bytes=250)

    assert result.spans
    assert result.spans[-1]["name"] == "span-19"
    assert result.truncated is True


def test_malformed_and_non_object_lines_are_skipped(tmp_path):
    path = tmp_path / "spans.jsonl"
    path.write_text('{}\nnot-json\n["not", "an", "object"]\n', encoding="utf-8")

    result = read_spans_jsonl(path)

    assert result.spans == [{}]
    assert result.skipped_lines == 2


def test_integer_conversion_bomb_line_is_skipped(tmp_path):
    path = tmp_path / "spans.jsonl"
    path.write_text(
        '{"value":' + ("9" * 5000) + '}\n{"name":"valid"}\n',
        encoding="utf-8",
    )

    result = read_spans_jsonl(path)

    assert result.spans == [{"name": "valid"}]
    assert result.skipped_lines == 1


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_bytes": 0},
        {"max_bytes": True},
        {"max_bytes": 1.5},
        {"max_spans": -1},
        {"max_spans": True},
        {"max_spans": 1.5},
    ],
)
def test_invalid_limits_are_rejected(tmp_path, kwargs):
    path = tmp_path / "spans.jsonl"
    path.write_text("", encoding="utf-8")

    with pytest.raises(ValueError):
        read_spans_jsonl(path, **kwargs)


def test_reader_does_not_cross_file_size_snapshot(tmp_path, monkeypatch):
    path = tmp_path / "spans.jsonl"
    snapshot = (_line(1) + "\n").encode()
    appended = (_line(2) + "\n").encode()
    path.write_bytes(snapshot)
    original_open = Path.open

    def growing_open(self, *args, **kwargs):
        if self == path:
            return io.BytesIO(snapshot + appended)
        return original_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", growing_open)

    result = read_spans_jsonl(path, max_bytes=1024, max_spans=10)

    assert [span["name"] for span in result.spans] == ["span-1"]


def test_api_sanitizer_drops_resource_content_and_exception_details():
    secret = "secret-provider-output"
    span = {
        "name": "invoke_agent",
        "context": {"trace_id": "abc", "span_id": "def", "trace_state": secret},
        "status": {"status_code": "ERROR", "description": secret},
        "attributes": {
            "gen_ai.request.model": "claude-acp/sonnet",
            "gen_ai.output.messages": secret,
            "unknown.detail": secret,
        },
        "events": [{
            "name": "exception",
            "attributes": {"exception.message": secret, "error.type": "RuntimeError"},
        }],
        "resource": {"attributes": {"process.command_args": [secret]}},
    }

    public = sanitize_span_for_api(span)
    serialized = json.dumps(public)

    assert secret not in serialized
    assert public["attributes"] == {"gen_ai.request.model": "claude-acp/sonnet"}
    assert public["events"][0]["attributes"] == {"error.type": "RuntimeError"}
    assert "resource" not in public


def test_api_sanitizer_drops_unserializable_numeric_and_name_values():
    huge = 10**400
    public = sanitize_span_for_api({
        "name": huge,
        "start_time": huge,
        "end_time": huge,
        "attributes": {"gen_ai.usage.input_tokens": huge},
        "events": [{"name": huge, "timestamp": huge}],
    })

    assert public["name"] == ""
    assert public["start_time"] is None
    assert public["end_time"] is None
    assert public["attributes"] == {}
    assert public["events"] == [{"name": "", "attributes": {}}]
    json.dumps(public, allow_nan=False)
