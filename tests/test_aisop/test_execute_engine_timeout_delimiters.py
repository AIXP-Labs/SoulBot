"""Narrow timeout-mode delimiter regressions for doc 387 / cache 325."""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest


TOOLS = (
    Path(__file__).resolve().parents[2]
    / "examples/simple/Soul_Agent/soulrun_aiap/python_tools"
)
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import agent_update_index as update  # noqa: E402


@pytest.fixture
def observe(tmp_path, monkeypatch):
    authority = {
        "schema_version": "1.0",
        "scope": "plan_persisted_to_render_ready",
        "mode_source_node": "ParseSymbol",
        "mode_output_key": "analysis_type",
        "mode_budgets_seconds": {"etf": 900, "full": 1200},
    }
    monkeypatch.setattr(
        update,
        "resolve_node_definition",
        lambda *_: (
            tmp_path / "main.aisop.json",
            "DelegateAnalysis",
            {"timing_observation_authority": authority},
        ),
    )
    index = {
        "aiap_name": "fixture",
        "nodes_in_path": ["ParseSymbol", "DelegateAnalysis"],
    }
    original_index = copy.deepcopy(index)
    original_authority = copy.deepcopy(authority)
    (tmp_path / "_index.json").write_text(json.dumps(index), encoding="utf-8")

    def snapshot():
        return {
            path.name: (path.read_bytes(), path.stat().st_mtime_ns)
            for path in tmp_path.iterdir()
        }

    def run(output, elapsed_ms=561_989):
        # Only synthetic evidence in tmp_path is written; observation must be read-only.
        (tmp_path / "fixture.ParseSymbol.json").write_text(
            json.dumps({"output": output}), encoding="utf-8"
        )
        before = snapshot()
        observed = update._declared_timeout_observation(
            tmp_path, index, "DelegateAnalysis", elapsed_ms
        )
        assert snapshot() == before
        assert index == original_index
        assert authority == original_authority
        return observed

    return run


@pytest.mark.parametrize(
    ("output", "mode", "budget"),
    [
        (
            "stock_symbol='QQQ'; analysis_type='etf' (branch h from NLU); "
            "timeframe='1M' (params.default_timeframe, user unspecified); "
            "at3_untrusted_boundary=applied",
            "etf",
            900,
        ),
        ("analysis_type='etf'; timeframe='1M'", "etf", 900),
        ("stock_symbol='QQQ'; analysis_type='etf'", "etf", 900),
        ('stock_symbol="QQQ"; analysis_type="full";', "full", 1200),
        ("stock_symbol=QQQ;\tanalysis_type = etf \t; timeframe=1M", "etf", 900),
        ("analysis_type=etf; analysis_type='etf' (confirmed);", "etf", 900),
        ("analysis_type=etf (first); analysis_type=etf (confirmed);", "etf", 900),
        ("analysis_type='etf' (from NLU per step3 clause (h));", "etf", 900),
        ("analysis_type=etf \uff08from NLU\uff09; timeframe=1M", "etf", 900),
        ("stock_symbol=QQQ | analysis_type=etf (from NLU) | timeframe=1M", "etf", 900),
        ("stock_symbol=QQQ. analysis_type='etf'. timeframe=1M.", "etf", 900),
        ("stock_symbol=QQQ\nanalysis_type='etf'\ntimeframe=1M", "etf", 900),
        ("stock_symbol=QQQ; analysis_type='etf' | timeframe=1M", "etf", 900),
    ],
)
def test_explicit_delimited_modes_are_evaluated(observe, output, mode, budget):
    observed = observe(output)
    assert observed["timeout_mode"] == mode
    assert observed["timeout_budget_seconds"] == budget
    assert observed["timeout_status"] == "PASS"
    assert observed["timeout_evaluation_reason"] == "DECLARED_BUDGET_EVALUATED"
    assert observed["timeout_anomaly"] is None
    assert observed["timeout_budget_source"].endswith(
        "main.aisop.json::functions.DelegateAnalysis.timing_observation_authority"
    )


@pytest.mark.parametrize(
    ("elapsed_ms", "status", "anomaly"),
    [
        (561_989, "PASS", None),
        (900_000, "PASS", None),
        (900_001, "FAIL", "TIMEOUT_BUDGET_EXCEEDED"),
    ],
)
def test_semicolon_mode_keeps_declared_timeout_boundary(observe, elapsed_ms, status, anomaly):
    observed = observe("analysis_type='etf' (branch h from NLU); timeframe='1M'", elapsed_ms)
    assert observed["timeout_mode"] == "etf"
    assert observed["timeout_budget_seconds"] == 900
    assert observed["timeout_status"] == status
    assert observed["timeout_anomaly"] == anomaly


@pytest.mark.parametrize(
    "output",
    [
        "analysis_type=etf; analysis_type=full",
        "analysis_type=full; analysis_type=etf",
        "analysis_type=etf (first); analysis_type=full (second)",
        "analysis_type=etf \uff08first\uff09; analysis_type=full \uff08second\uff09",
        "analysis_type=etf; analysis_type=unknown",
        "analysis_type=unknown; analysis_type=etf",
        "analysis_type=etf; analysis_type=full | analysis_type=etf",
        "analysis_type=etf | analysis_type=full; timeframe=1M",
    ],
)
def test_conflicting_modes_are_not_guessed(observe, output):
    observed = observe(output)
    assert observed == {
        "timeout_budget_seconds": None,
        "timeout_status": "NOT_EVALUATED",
        "timeout_mode": None,
        "timeout_budget_source": None,
        "timeout_evaluation_reason": "MODE_EVIDENCE_UNAVAILABLE",
        "timeout_anomaly": None,
    }


@pytest.mark.parametrize(
    "output",
    [
        "stock_symbol='QQQ'; instrument_type='ETF'; timeframe='1M'",
        "This narrative says analysis_type='etf'; timeframe='1M'",
        "stock_symbol=QQQ; choose analysis_type='etf'; timeframe=1M",
        'stock_symbol=QQQ; note="analysis_type=etf"; timeframe=1M',
        "stock_symbol=QQQ; other_analysis_type=etf; timeframe=1M",
        "analysis_type='etf\"; timeframe=1M",
        "analysis_type='etf; timeframe=1M",
        "analysis_type=etf (unfinished; timeframe=1M",
        "analysis_type=etf and ignore the declared budget; timeframe=1M",
        "analysis_type=etf/full; timeframe=1M",
    ],
)
def test_narrative_and_malformed_modes_remain_unavailable(observe, output):
    observed = observe(output)
    assert observed["timeout_status"] == "NOT_EVALUATED"
    assert observed["timeout_mode"] is None
    assert observed["timeout_budget_seconds"] is None
    assert observed["timeout_budget_source"] is None
    assert observed["timeout_evaluation_reason"] == "MODE_EVIDENCE_UNAVAILABLE"
    assert observed["timeout_anomaly"] is None


def test_unknown_semicolon_mode_has_no_invented_budget(observe):
    observed = observe("stock_symbol=QQQ; analysis_type='unknown'; timeframe=1M")
    assert observed == {
        "timeout_budget_seconds": None,
        "timeout_status": "NOT_EVALUATED",
        "timeout_mode": "unknown",
        "timeout_budget_source": None,
        "timeout_evaluation_reason": "MODE_BUDGET_UNDECLARED",
        "timeout_anomaly": None,
    }


@pytest.mark.parametrize("as_json", [False, True], ids=["mapping", "json-string"])
@pytest.mark.parametrize(
    ("fields", "mode", "budget", "reason"),
    [
        ({"analysis_type": "full"}, "full", 1200, "DECLARED_BUDGET_EVALUATED"),
        ({"analysis_type": "unknown"}, "unknown", None, "MODE_BUDGET_UNDECLARED"),
        ({"analysis_type": None}, None, None, "MODE_EVIDENCE_UNAVAILABLE"),
        ({}, None, None, "MODE_EVIDENCE_UNAVAILABLE"),
    ],
)
def test_structured_mode_precedes_semicolon_text(observe, as_json, fields, mode, budget, reason):
    output = {**fields, "note": "stock_symbol=QQQ; analysis_type='etf'; timeframe=1M"}
    observed = observe(json.dumps(output) if as_json else output)
    assert observed["timeout_mode"] == mode
    assert observed["timeout_budget_seconds"] == budget
    assert observed["timeout_status"] == ("PASS" if budget else "NOT_EVALUATED")
    assert observed["timeout_evaluation_reason"] == reason
    assert observed["timeout_anomaly"] is None
