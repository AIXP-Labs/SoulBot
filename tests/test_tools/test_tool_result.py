"""Tests for JSON-safe, bounded tool-result normalization."""

from __future__ import annotations

import json
import re
from pathlib import Path

from soulbot.tools._result import normalize_tool_result


def _serialized(response: dict) -> str:
    return json.dumps(
        response,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def test_non_mapping_result_is_wrapped_and_json_safe():
    result = normalize_tool_result(Path("report.txt"), max_chars=40_000)

    assert result.response == {"result": "report.txt"}
    assert result.truncated is False


def test_non_finite_numbers_are_normalized_for_strict_json():
    result = normalize_tool_result({"value": float("inf")}, max_chars=40_000)

    assert result.response == {"value": None}
    assert json.loads(_serialized(result.response)) == {"value": None}


def test_circular_result_becomes_structured_transport_error():
    circular: dict = {}
    circular["self"] = circular

    result = normalize_tool_result(circular, max_chars=40_000)

    assert result.serialization_error is True
    assert result.response["error_code"] == "INVALID_TOOL_RESULT"
    _serialized(result.response)


def test_oversized_result_keeps_head_and_tail_within_final_limit():
    text = "HEAD" + ("x" * 2_000) + "TAIL"

    result = normalize_tool_result({"output": text}, max_chars=512)
    rendered = _serialized(result.response)

    assert result.truncated is True
    assert len(rendered) <= 512
    assert "HEAD" in result.response["result_preview"]
    assert "TAIL" in result.response["result_preview"]
    assert result.response["soulbot_result"]["original_chars"] > 2_000
    preview = result.response["result_preview"]
    marker = re.search(r"\n\.\.\. \[(\d+) characters omitted\] \.\.\.\n", preview)
    assert marker is not None
    retained_chars = len(preview) - len(marker.group(0))
    assert int(marker.group(1)) == result.original_chars - retained_chars


def test_zero_limit_disables_truncation_but_not_json_normalization():
    result = normalize_tool_result({"output": "x" * 1_000}, max_chars=0)

    assert result.truncated is False
    assert len(_serialized(result.response)) > 512
