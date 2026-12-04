from __future__ import annotations

import json
from pathlib import Path

from tests.public_programs import public_program_path


ROOT = Path(__file__).resolve().parents[2]
RUNTIME = public_program_path("examples/simple/Soul_Agent/aiap/soulbot_stock_analyzer_aiap")
STORE = ROOT / "examples/simple/aiap_store/soulbot_stock_analyzer_aiap"


def _functions(package: Path, filename: str) -> dict:
    document = json.loads((package / filename).read_text(encoding="utf-8"))
    return document[1]["content"]["functions"]


def test_delegation_timing_uses_mode_aware_observation_without_false_claims() -> None:
    delegate = _functions(RUNTIME, "main.aisop.json")["DelegateAnalysis"]
    authority = delegate["timing_observation_authority"]

    assert authority["mode_budgets_seconds"] == {
        "full": 1200,
        "etf": 900,
        "trend": 900,
        "default": 600,
    }
    assert authority["scope"] == "plan_persisted_to_render_ready"
    assert authority["not_evaluated_policy"] == (
        "forbid_within_timeout_or_zero_timeout_claims"
    )
    assert "委托超时 60 秒" not in delegate["constraints"]


def test_price_and_fund_flow_fail_closed_on_missing_or_conflicting_evidence() -> None:
    functions = _functions(RUNTIME, "analysis.aisop.json")
    price = functions["FetchData"]["price_evidence_authority"]
    fund_flow = functions["ETFAnalysis"]["fund_flow_authority"]
    report = functions["GenerateReport"]["evidence_adjudication_authority"]

    assert "source_id" in price and "retrieved_at" in price
    assert "最新来源值（时间戳不可核验）" in price
    assert "UNRESOLVED_SOURCE_CONFLICT" in fund_flow
    assert "exclude fund flow from step5 rating" in fund_flow
    assert "excluded from overall_rating" in report
    assert "verification='unverified'" in report


def test_runtime_and_store_stock_contracts_remain_byte_identical() -> None:
    for filename in ("main.aisop.json", "analysis.aisop.json", "features.aisop.json"):
        assert (RUNTIME / filename).read_bytes() == (STORE / filename).read_bytes()


def test_html_threat_examples_are_code_without_weakening_security_rules() -> None:
    for filename, node in (
        ("main.aisop.json", "Start"),
        ("analysis.aisop.json", "Start"),
        ("features.aisop.json", "FeatureEntry"),
    ):
        text = _functions(RUNTIME, filename)[node]["constraints"]
        samples = [part for i, part in enumerate(text.split("`")) if i % 2]
        for marker in ("<script>", "<iframe>", "javascript:", "onclick=", "onerror="):
            assert any(marker in part for part in samples), (filename, marker)
        for required in ("AT3", "WARNING", "fail-closed", "200KB", "不可信", "数据", "指令"):
            assert required in text, (filename, required)


def test_latest_patch_history_preserves_the_numeric_change_count() -> None:
    quality = json.loads((RUNTIME / "quality_baseline.json").read_text(encoding="utf-8"))
    entry = quality["evolution_history"][f"v{quality['version']}"]
    assert type(entry["changes"]) is int
    assert isinstance(entry["level_c"], list)
    assert entry["changes"] == len(entry.get("level_a") or []) + len(entry.get("level_b") or []) + len(entry["level_c"])   # every level counts: v1.22.0, v1.27.0, v2.0.0, v2.2.0 and v2.3.0 carry LEVEL_A items and record A + B + C (docs/05SoulRun 88 §2.2)
