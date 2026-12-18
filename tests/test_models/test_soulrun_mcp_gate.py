"""Unfilled confirmation examples must not become live user choices."""

from copy import deepcopy

import pytest

from soulbot.models import soulrun_mcp as bridge


def make_run():
    run = bridge.Run.__new__(bridge.Run)
    run.index = lambda: "Confirm"
    run.package = None
    run._input = lambda: None
    run.visit = 1
    run.seen = ["next-node"]
    run.issued = set()
    run.more = None
    run.plan = {
        "node": {"name": "Confirm", "position": {"visit": 1}},
        "payload_skeleton": {
            "schema_version": 1,
            "node": "Confirm",
            "gate": {
                "question": "…?",
                "options": [
                    {"kind": "execute", "intent": "a", "label": "A"},
                    {"kind": "execute", "intent": "skip_b", "label": "Skip B"},
                ],
            },
        },
    }
    return run


@pytest.mark.parametrize("reason", [False, True])
def test_copied_gate_example_is_refused_before_approval(reason):
    run = make_run()
    original = deepcopy(run.plan)
    payload = deepcopy(run.plan["payload_skeleton"])
    payload["gate"] = dict(reversed(payload["gate"].items()))
    if reason:
        payload["gate_not_triggered_reason"] = "No action requested"
    before = deepcopy(payload)
    with pytest.raises(ValueError, match="^gate_example$"):
        run.validate({"op": "node-commit", "payload": payload})
    assert run.plan == original
    assert payload == before


@pytest.mark.parametrize("mode", ["filled", "prefilled", "omitted", "no_example"])
def test_validating_gate_does_not_choose_or_rewrite_it(mode):
    run = make_run()
    skeleton = run.plan["payload_skeleton"]
    if mode == "prefilled":
        skeleton["gate"]["question"] = "Run A or skip B?"
    payload = deepcopy(skeleton)
    if mode == "filled":
        payload["gate"]["question"] = "Run A or skip B?"
    elif mode == "omitted":
        del payload["gate"]
        payload["gate_not_triggered_reason"] = "Condition not met"
    elif mode == "no_example":
        del skeleton["gate"]
        del payload["gate"]
    before = deepcopy(payload)
    assert run.validate({"op": "node-commit", "payload": payload}) == "Confirm"
    assert payload == before
