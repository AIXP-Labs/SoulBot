"""Standards-compliant JSON decoding for executable and durable inputs."""

from __future__ import annotations

import json
from typing import Any


def _reject_constant(_value: str) -> None:
    raise ValueError("Non-standard JSON constants are not allowed")


def _reject_duplicate_keys(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object keys are not allowed")
        result[key] = value
    return result


def loads_strict(value: str | bytes | bytearray) -> Any:
    """Decode JSON while rejecting non-finite constants and duplicate keys."""
    return json.loads(
        value,
        parse_constant=_reject_constant,
        object_pairs_hook=_reject_duplicate_keys,
    )


def raw_decode_strict(value: str, index: int = 0) -> tuple[Any, int]:
    """Decode one strict JSON value from a larger text buffer."""
    decoder = json.JSONDecoder(
        parse_constant=_reject_constant,
        object_pairs_hook=_reject_duplicate_keys,
    )
    return decoder.raw_decode(value, index)
