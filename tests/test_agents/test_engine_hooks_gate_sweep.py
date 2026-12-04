"""Host backstop for the user-gate audit (doc 271).

The executor's writeCache duty to run the audit had no host trigger; a skipped
audit left a bypassed gate invisible. These pins cover the wiring only — the
audit verdict logic itself is pinned by the engine suite.
"""

from __future__ import annotations

import json
import logging

from soulbot.engine_hooks import _sweep_user_gates


class _StubAudit:
    def __init__(self, status="PASS", reason=""):
        self.status = status
        self.reason = reason
        self.calls = []

    def audit(self, cache_dir, aiap, node, entry_path):
        self.calls.append((cache_dir, aiap, node, entry_path))
        return {"status": self.status, "node": node, "reason": self.reason}


def _write_index(tmp_path, *, gates, aiap="soulbot_yijing_divination",
                 entry_path="D:/fixture/main.aisop.json"):
    payload = {
        "cache_schema_version": "1.0",
        "status": "completed",
        "aiap_name": aiap,
        "entry_path": entry_path,
        "user_gates_presented": gates,
    }
    (tmp_path / "_index.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


def test_every_gate_bearing_node_is_audited(tmp_path, caplog):
    stub = _StubAudit(status="PASS")
    _write_index(tmp_path, gates={"CastHexagram": {"user_answer": "1"}, "Confirm": {}})

    with caplog.at_level(logging.WARNING, logger="soulbot.engine_hooks"):
        _sweep_user_gates(tmp_path, stub)

    assert sorted(call[2] for call in stub.calls) == ["CastHexagram", "Confirm"]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_bypass_verdict_is_named_at_error_level(tmp_path, caplog):
    stub = _StubAudit(status="SOVEREIGNTY_BYPASS", reason="answered around")
    _write_index(tmp_path, gates={"CastHexagram": {"user_answer": ""}})

    with caplog.at_level(logging.ERROR, logger="soulbot.engine_hooks"):
        _sweep_user_gates(tmp_path, stub)

    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "USER GATE SOVEREIGNTY_BYPASS" in errors[0].getMessage()
    assert "CastHexagram" in errors[0].getMessage()
    assert stub.reason not in errors[0].getMessage()


def test_gate_audit_error_omits_private_exception_text(tmp_path, caplog):
    def failed_audit(*args):
        raise RuntimeError("PRIVATE_SYNTHETIC_DETAILS")

    stub = _StubAudit()
    stub.audit = failed_audit
    _write_index(tmp_path, gates={"Confirm": {}})

    with caplog.at_level(logging.WARNING, logger="soulbot.engine_hooks"):
        _sweep_user_gates(tmp_path, stub)

    assert "RuntimeError" in caplog.text
    assert "PRIVATE_SYNTHETIC_DETAILS" not in caplog.text


def test_gateless_run_never_invokes_the_audit(tmp_path):
    stub = _StubAudit()
    _write_index(tmp_path, gates={})

    _sweep_user_gates(tmp_path, stub)

    assert stub.calls == []


def test_missing_binding_warns_instead_of_guessing(tmp_path, caplog):
    stub = _StubAudit()
    _write_index(tmp_path, gates={"CastHexagram": {}}, aiap="", entry_path="")

    with caplog.at_level(logging.WARNING, logger="soulbot.engine_hooks"):
        _sweep_user_gates(tmp_path, stub)

    assert stub.calls == []
    assert any("no aiap/entry binding" in r.getMessage() for r in caplog.records)
