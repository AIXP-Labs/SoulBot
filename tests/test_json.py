"""Shared strict JSON decoding contracts."""

import pytest

from soulbot._json import loads_strict, raw_decode_strict


def test_loads_strict_accepts_standard_json():
    assert loads_strict('{"value":[1,true,null]}') == {
        "value": [1, True, None],
    }


@pytest.mark.parametrize(
    "payload",
    [
        '{"value":NaN}',
        '{"value":Infinity}',
        '{"value":-Infinity}',
        '{"value":1,"value":2}',
        '{"outer":{"key":1,"key":2}}',
    ],
)
def test_loads_strict_rejects_ambiguous_json(payload):
    with pytest.raises(ValueError):
        loads_strict(payload)


def test_raw_decode_strict_handles_string_braces_and_trailing_text():
    value, end = raw_decode_strict(
        'prefix {"value":"}"} trailing',
        len("prefix "),
    )

    assert value == {"value": "}"}
    assert end == len('prefix {"value":"}"}')
