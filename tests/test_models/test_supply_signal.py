"""alpha.105 (04 series doc 259; interface_spec §2.9): the supply signal the host hands to the engine is reconstructed from the matches of a
provider error text, never the raw text - so a path, an id or a token in the provider's message can never reach a lifecycle record."""

from __future__ import annotations

import json

import pytest

supply_signal = pytest.importorskip("soulbot.models.supply_signal")

QUOTA = "You've hit your session limit · resets 2:50pm (America/New_York)"


def test_session_limit_with_a_reset_time():
    assert supply_signal.classify_supply(QUOTA, rpc_code=-32603) == {
        "supply_interruption": True, "supply_kind": "session_limit", "supply_text": "session limit; resets 2:50pm (America/New_York)",
        "supply_reset_text": "resets 2:50pm (America/New_York)"}


@pytest.mark.parametrize("message, kind, token", [
    ("rate limit exceeded", "rate_limit", "rate limit"),
    ("Too many requests (429)", "rate_limit", "429"),
    ("overloaded_error 529", "overloaded", "529"),
    ("upstream returned 503 service unavailable", "server_error", "503"),
    ("ECONNRESET", "network", "ECONNRESET"),
    ("TypeError: fetch failed", "network", "fetch failed"),
    ("You've hit your usage limit · resets in 2h 15m", "session_limit", "resets in 2h 15m"),
])
def test_other_kinds_are_named_by_their_matched_token(message, kind, token):
    signal = supply_signal.classify_supply(message)
    assert signal["supply_interruption"] is True and signal["supply_kind"] == kind and token in signal["supply_text"]
    assert signal["supply_text"].startswith(kind.replace("_", " ") + "; ") and len(signal["supply_text"]) <= 100
    reset = signal["supply_reset_text"]
    assert reset is None or (reset.lower().startswith("reset") and len(reset) <= 60)


@pytest.mark.parametrize("message", ["internal error", "", None, "the model replied normally"])
def test_nothing_recognised_is_none(message):
    assert supply_signal.classify_supply(message) is None
    assert supply_signal.classify_supply(message, rpc_code=-32603) is None


def test_no_provider_text_leaks_into_the_signal():
    secret = "sk-abcdef123456"
    path = r"C:\Users\x\secret.txt"
    message = f"You've hit your session limit · resets 2:50pm (America/New_York); see {path}; token {secret}; ECONNRESET at {path}"
    signal = supply_signal.classify_supply(message, rpc_code=-32603)
    assert signal is not None and signal["supply_kind"] == "session_limit"
    dumped = json.dumps(signal, ensure_ascii=False)
    assert secret not in dumped and path not in dumped and "secret" not in dumped and "Users" not in dumped
    for message in (f"rate limit exceeded while reading {path} with {secret}", f"overloaded 529 {secret}", f"ECONNRESET {path}"):
        dumped = json.dumps(supply_signal.classify_supply(message), ensure_ascii=False)
        assert secret not in dumped and path not in dumped
    assert supply_signal.SUPPLY_KINDS == ("session_limit", "rate_limit", "overloaded", "server_error", "network", "auth")
