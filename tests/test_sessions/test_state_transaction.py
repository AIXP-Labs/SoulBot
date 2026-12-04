"""Tests for isolated State-to-Event transaction semantics."""

import math

from soulbot.sessions._state_transaction import _StateTransaction
from soulbot.sessions.state import State


def test_direct_writes_merge_with_explicit_delta_using_event_precedence():
    state = State({"existing": 1})
    transaction = _StateTransaction(state)
    state["direct"] = "local"
    state["winner"] = "direct"

    delta = transaction.commit({"winner": "event", "explicit": True})

    assert delta == {
        "direct": "local",
        "winner": "event",
        "explicit": True,
    }
    assert state.to_dict() == {
        "existing": 1,
        "direct": "local",
        "winner": "event",
        "explicit": True,
    }
    assert not transaction.has_changes


def test_deletion_uses_state_none_marker():
    state = State({"keep": 1, "remove": 2})
    transaction = _StateTransaction(state)

    del state["remove"]

    assert transaction.commit({}) == {"remove": None}
    assert state.to_dict() == {"keep": 1}


def test_nested_mutation_is_detected_without_reassignment():
    state = State({"nested": {"items": []}})
    transaction = _StateTransaction(state)

    state["nested"]["items"].append("value")

    assert transaction.commit({}) == {"nested": {"items": ["value"]}}


def test_unchanged_nan_does_not_create_spurious_delta():
    state = State({"score": float("nan")})
    transaction = _StateTransaction(state)

    assert not transaction.has_changes
    assert transaction.commit({}) == {}
    assert math.isnan(state["score"])


def test_explicit_delta_is_detached_from_local_state():
    state = State()
    transaction = _StateTransaction(state)
    explicit = {"nested": {"items": ["original"]}}

    committed = transaction.commit(explicit)
    committed["nested"]["items"].append("event-only")

    assert state["nested"] == {"items": ["original"]}
