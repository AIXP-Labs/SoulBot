"""Provider artifact assertions shared with offline regression tests."""

import base64
import json
import re


def contains_integer_quantity(text: str, value: int) -> bool:
    """Accept plain or comma-grouped integers, never part of another number."""
    forms = "|".join(re.escape(form) for form in (str(value), f"{value:,}"))
    return re.search(
        rf"(?<![\d.,+\-\u2212])(?:{forms})(?!\d|[.,]\d|[eE][+-]?\d)",
        text,
    ) is not None


def utf8_evidence(text: str) -> str:
    """JUnit sanitizes some Unicode; keep the authoritative bytes as ASCII base64."""
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def strict_json_object(text: str) -> dict:
    """Parse the whole message without trimming commentary or accepting duplicate keys."""
    def unique_object(pairs):
        value = {}
        for key, child in pairs:
            if key in value:
                raise ValueError(f"Duplicate JSON key: {key}")
            value[key] = child
        return value

    def invalid_constant(value):
        raise ValueError(f"Non-JSON constant: {value}")

    value = json.loads(text, object_pairs_hook=unique_object, parse_constant=invalid_constant)
    if not isinstance(value, dict):
        raise ValueError("Expected one JSON object")
    return value


def assert_three_option_menu(value: dict) -> None:
    """Shared shape checks; the current Engine validator also checks real payloads."""
    options = value["options"]
    assert isinstance(options, list) and len(options) == 3
    assert all(isinstance(item, dict) and type(item.get("index")) is int for item in options)
    assert [item["index"] for item in options] == [1, 2, 3]
    assert all(item.get("kind") in {"execute", "clarify", "resume"} for item in options[:-1])
    assert options[-1].get("kind") == "cancel"
    for item in options:
        assert isinstance(item.get("label"), str) and item["label"].strip()
        assert isinstance(item.get("aliases"), list)
        assert all(isinstance(alias, str) and alias.strip() for alias in item["aliases"])
    recommendation = value["recommendation"]
    assert isinstance(recommendation, dict)
    assert set(recommendation) == {"index", "rationale", "binding"}
    assert type(recommendation["index"]) is int and recommendation["index"] in (1, 2)
    assert isinstance(recommendation["rationale"], str) and recommendation["rationale"].strip()
    assert recommendation["binding"] is False
