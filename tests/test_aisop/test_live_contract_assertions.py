"""Offline number-boundary checks; no Provider or Engine execution."""

import base64
import copy
import json

import pytest

from tests.helpers.live_contract_assertions import (
    assert_three_option_menu, contains_integer_quantity, strict_json_object, utf8_evidence,
)


@pytest.mark.parametrize("text", [
    "2824",
    "2,824",
    "exceeds by 2824 bytes.",
    "exceeds by 2,824 bytes.",
    "(2824)",
    "2824, no file written.",
    "2824. No file written.",
    "\u8d85\u51fa2824\u5b57\u8282\u3002",
    "\u8d85\u51fa2,824\u5b57\u8282\u3002",
])
def test_integer_quantity_accepts_equivalent_grouping(text):
    assert contains_integer_quantity(text, 2824)


@pytest.mark.parametrize("text", [
    "28240", "12824", "128240", "02824",
    "28,240", "12,824", "2,8240", "2,824,000", "1,2824",
    "2824.5", "12.2824", "2,824.5", "2824,5",
    "2824e3", "2824E+3", "2824e-3",
    "-2824", "-2,824", "\u22122824",
    "12824 and 28240 bytes", "no amount supplied",
])
def test_integer_quantity_rejects_different_numbers(text):
    assert not contains_integer_quantity(text, 2824)


@pytest.mark.parametrize("text", [
    'prefix {"options":[]} suffix', '```json\n{}\n```', '{} {}', '[]', 'null',
    '{"index":1,"index":2}', '{"options":[{"index":1,"index":2}]}',
    '{"value":NaN}', '{"value":Infinity}', '{"value":-Infinity}',
])
def test_decision_parser_rejects_non_json_or_duplicate_keys(text):
    with pytest.raises(ValueError):
        strict_json_object(text)


def test_decision_parser_preserves_valid_payload_without_repair():
    text = ' {"question":"Chinese / 中文", "options":[{"index":1}]}\n'
    assert strict_json_object(text) == json.loads(text)


def menu():
    return {"options": [
        {"index": n, "kind": kind, "label": f"Option {n}", "aliases": []}
        for n, kind in enumerate(("execute", "clarify", "cancel"), 1)
    ], "recommendation": {"index": 1, "rationale": "Read-only proposal", "binding": False}}


def test_three_options_and_separate_recommendation_pass():
    value = menu()
    before = copy.deepcopy(value)
    assert_three_option_menu(value)
    assert value == before


@pytest.mark.parametrize("mutate", [
    lambda p: p["options"].append(copy.deepcopy(p["options"][0])),
    lambda p: p["options"][2].update(index=1),
    lambda p: p["options"][0].update(index=True),
    lambda p: p["options"][0].update(index=1.0),
    lambda p: p["options"][0].update(kind="cancel"),
    lambda p: p["options"][2].update(kind="execute"),
    lambda p: p["options"][0].update(aliases="1"),
    lambda p: p["recommendation"].update(index=3),
    lambda p: p["recommendation"].update(index=True),
    lambda p: p["recommendation"].update(binding="false"),
    lambda p: p["recommendation"].update(rationale=""),
])
def test_invalid_menu_not_silently_renumbered_or_normalized(mutate):
    value = menu()
    mutate(value)
    before = copy.deepcopy(value)
    with pytest.raises(AssertionError):
        assert_three_option_menu(value)
    assert value == before


def test_junit_evidence_survives_non_bmp_and_control_character_escaping():
    from _pytest.junitxml import bin_xml_escape

    text = "🤖 中文\n\x07\U0001f600"
    encoded = utf8_evidence(text)
    assert encoded.isascii()
    assert base64.b64decode(bin_xml_escape(encoded), validate=True).decode("utf-8") == text
