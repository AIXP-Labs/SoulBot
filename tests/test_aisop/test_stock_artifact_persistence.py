from __future__ import annotations

import importlib.util
import gzip
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.public_programs import public_program_path


TOOL_PATH = (
    public_program_path("examples/simple/Soul_Agent/aiap/soulbot_stock_analyzer_aiap")
    / "python_tools/persist_stock_artifact.py"
)
RUNTIME_PACKAGE = TOOL_PATH.parents[1]
STORE_PACKAGE = (
    Path(__file__).parents[2]
    / "examples/simple/aiap_store/soulbot_stock_analyzer_aiap"
)


def _load_tool():
    spec = importlib.util.spec_from_file_location("stock_artifact_persistence", TOOL_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _payload(package_dir: Path, name: str, value: dict) -> Path:
    path = package_dir / name
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return path


def _text_payload(package_dir: Path, name: str, value: str) -> Path:
    path = package_dir / name
    path.write_text(value, encoding="utf-8")
    return path


def test_history_uses_trusted_time_atomic_replace_and_consumes_payload(tmp_path):
    tool = _load_tool()
    now = datetime(2026, 7, 27, 12, 34, 56, tzinfo=timezone.utc)
    payload = _payload(
        tmp_path,
        "_tmp_history.json",
        {"symbol": "WRONG", "timestamp": "2099-01-01T00:00:00Z", "rating": "ok"},
    )

    result = tool.persist(tmp_path, "history", "ma", payload, now=now)
    target = Path(result["path"])
    persisted = json.loads(target.read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert result["server_timestamp"] == now.isoformat()
    assert persisted["symbol"] == "MA"
    assert persisted["timestamp"] == now.isoformat()
    assert target.name == "MA_2026-07-27_12-34-56.json"
    assert result["artifact_mutation"] == {
        "operation": "created",
        "prior_exists": False,
        "previous_entry_count": 0,
        "current_entry_count": 1,
        "safe_to_delete_without_data_loss": False,
    }
    assert not payload.exists()
    assert not list(target.parent.glob(".*.tmp"))


def test_history_retains_only_ten_records_per_symbol_per_utc_day(tmp_path):
    tool = _load_tool()
    start = datetime(2026, 7, 27, 0, 0, 0, tzinfo=timezone.utc)

    removed = []
    for offset in range(11):
        payload = _payload(tmp_path, f"_tmp_history_{offset}.json", {"value": offset})
        result = tool.persist(
            tmp_path,
            "history",
            "MA",
            payload,
            now=start + timedelta(seconds=offset),
        )
        removed.extend(result["removed_history"])

    files = sorted((tmp_path / "stock_history").glob("MA_2026-07-27_*.json"))
    assert len(files) == 10
    assert len(removed) == 1
    assert not (tmp_path / "stock_history/MA_2026-07-27_00-00-00.json").exists()


def test_calibration_preserves_existing_times_and_stamps_new_prediction(tmp_path):
    tool = _load_tool()
    directory = tmp_path / "calibration_history"
    directory.mkdir()
    existing_time = "2026-07-01T00:00:00+00:00"
    (directory / "MA.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "symbol": "MA",
                "updated_at": existing_time,
                "predictions": [{"timestamp": existing_time, "correct": None}],
                "rolling_accuracy": {"sample_count": 0},
            }
        ),
        encoding="utf-8",
    )
    now = datetime(2026, 7, 27, 13, 0, tzinfo=timezone.utc)
    payload = _payload(
        tmp_path,
        "_tmp_calibration.json",
        {
            "schema_version": "wrong",
            "symbol": "WRONG",
            "updated_at": "2099-01-01T00:00:00Z",
            "predictions": [
                {"timestamp": "2099-01-01T00:00:00Z", "correct": True},
                {"timestamp": "2099-01-01T00:00:00Z", "correct": None},
            ],
            "rolling_accuracy": {"sample_count": 1},
        },
    )

    result = tool.persist(tmp_path, "calibration", "MA", payload, now=now)
    persisted = json.loads((directory / "MA.json").read_text(encoding="utf-8"))

    assert persisted["schema_version"] == "1.0"
    assert persisted["symbol"] == "MA"
    assert persisted["updated_at"] == now.isoformat()
    assert persisted["predictions"][0]["timestamp"] == existing_time
    assert persisted["predictions"][1]["timestamp"] == now.isoformat()
    assert result["artifact_mutation"] == {
        "operation": "updated",
        "prior_exists": True,
        "previous_entry_count": 1,
        "current_entry_count": 2,
        "safe_to_delete_without_data_loss": False,
    }
    assert result["calibration_capacity"]["active_limit_bytes"] == 64 * 1024


def test_calibration_archives_verbose_ratings_losslessly(tmp_path):
    tool = _load_tool()
    directory = tmp_path / "calibration_history"
    directory.mkdir()
    existing_time = "2026-07-01T00:00:00+00:00"
    old_rating = "需要谨慎 — " + ("完整旧证据" * 300)
    existing = {
        "schema_version": "1.0",
        "symbol": "TSLA",
        "updated_at": existing_time,
        "predictions": [
            {
                "analysis_type": "full",
                "predicted_rating": old_rating,
                "base_confidence": 0.6,
                "calibrated_confidence": 0.6,
                "horizon_days": 30,
                "realized_outcome": None,
                "correct": None,
                "timestamp": existing_time,
            }
        ],
        "rolling_accuracy": {"sample_count": 0},
    }
    (directory / "TSLA.json").write_text(
        json.dumps(existing, ensure_ascii=False), encoding="utf-8"
    )
    new_rating = "中性偏谨慎 — " + ("完整新增证据" * 300)
    proposed = json.loads(json.dumps(existing, ensure_ascii=False))
    proposed["predictions"].append(
        {
            "analysis_type": "full",
            "predicted_rating": new_rating,
            "base_confidence": 0.7,
            "calibrated_confidence": 0.7,
            "horizon_days": 30,
            "realized_outcome": None,
            "correct": None,
        }
    )
    payload = _payload(tmp_path, "_tmp_calibration.json", proposed)

    result = tool.persist(
        tmp_path,
        "calibration",
        "TSLA",
        payload,
        now=datetime(2026, 9, 1, tzinfo=timezone.utc),
    )
    persisted = json.loads((directory / "TSLA.json").read_text(encoding="utf-8"))
    archive_meta = result["calibration_capacity"]["verbose_rating_archive"]
    archive_path = tmp_path / archive_meta["relative_path"]
    archive_bytes = archive_path.read_bytes()
    archive = json.loads(gzip.decompress(archive_bytes).decode("utf-8"))

    assert archive_meta["ratings_archived"] == 2
    assert archive_meta["lossless_roundtrip_verified"] is True
    assert hashlib.sha256(archive_bytes).hexdigest() == archive_meta["sha256"]
    assert [entry["predicted_rating"] for entry in archive["ratings"]] == [
        old_rating,
        new_rating,
    ]
    assert [item["predicted_rating"] for item in persisted["predictions"]] == [
        "需要谨慎",
        "中性偏谨慎",
    ]
    assert all(
        len(item["predicted_rating_detail_ref"]["text_sha256"]) == 64
        for item in persisted["predictions"]
    )
    assert result["bytes"] < result["calibration_capacity"]["active_limit_bytes"]
    assert not payload.exists()


def test_calibration_rejects_rewrite_of_prior_prediction_evidence(tmp_path):
    tool = _load_tool()
    directory = tmp_path / "calibration_history"
    directory.mkdir()
    existing = {
        "predictions": [
            {
                "analysis_type": "full",
                "predicted_rating": "中性",
                "base_confidence": 0.6,
                "calibrated_confidence": 0.6,
                "horizon_days": 30,
                "timestamp": "2026-07-01T00:00:00+00:00",
            }
        ],
        "rolling_accuracy": {},
    }
    (directory / "TSLA.json").write_text(json.dumps(existing), encoding="utf-8")
    changed = json.loads(json.dumps(existing))
    changed["predictions"][0]["predicted_rating"] = "看涨"
    payload = _payload(tmp_path, "_tmp_calibration.json", changed)

    with pytest.raises(tool.PersistenceError, match="cannot rewrite prior prediction"):
        tool.persist(tmp_path, "calibration", "TSLA", payload)

    assert payload.exists()


def test_calibration_accepts_existing_store_above_legacy_10kb(tmp_path):
    tool = _load_tool()
    directory = tmp_path / "calibration_history"
    directory.mkdir()
    existing = {
        "predictions": [],
        "rolling_accuracy": {},
        "diagnostic_padding": "x" * 12_000,
    }
    target = directory / "TSLA.json"
    target.write_text(json.dumps(existing), encoding="utf-8")
    proposed = dict(existing)
    proposed["predictions"] = [{"predicted_rating": "中性"}]
    payload = _payload(tmp_path, "_tmp_calibration.json", proposed)

    result = tool.persist(tmp_path, "calibration", "TSLA", payload)

    assert result["status"] == "ok"
    assert result["bytes"] > 10 * 1024
    assert result["bytes"] < 64 * 1024


def test_calibration_capacity_failure_creates_no_archive_directory(
    tmp_path, monkeypatch
):
    tool = _load_tool()
    monkeypatch.setattr(tool, "MAX_CALIBRATION_BYTES", 1024)
    payload = _payload(
        tmp_path,
        "_tmp_calibration.json",
        {
            "predictions": [
                {"predicted_rating": "中性 — " + ("完整证据" * 100)}
            ],
            "rolling_accuracy": {},
            "diagnostic_padding": "x" * 2_000,
        },
    )

    with pytest.raises(tool.PersistenceError, match="persisted JSON exceeds"):
        tool.persist(tmp_path, "calibration", "TSLA", payload)

    assert payload.exists()
    assert not (tmp_path / "calibration_evidence").exists()


def test_export_reports_created_then_updated_without_losing_mutation_truth(tmp_path):
    tool = _load_tool()
    package_dir = tmp_path / "soulbot_stock_analyzer_aiap"
    package_dir.mkdir()
    now = datetime(2026, 7, 27, 13, 0, tzinfo=timezone.utc)

    first_payload = _text_payload(package_dir, "_tmp_export_MA.md", "# First\n")
    first = tool.persist(package_dir, "export", "MA", first_payload, now=now)
    target = Path(first["path"])

    # A1 (stock v2.2.0, doc 322): the persistence root moved INSIDE the package -
    # the old shared workspace root held six sibling packages.
    assert target == package_dir / "stock_reports" / "MA_2026-07-27.md"
    assert target.read_text(encoding="utf-8") == "# First\n"
    assert first["artifact_mutation"] == {
        "operation": "created",
        "prior_exists": False,
        "previous_entry_count": 0,
        "current_entry_count": 1,
        "safe_to_delete_without_data_loss": False,
    }
    assert not first_payload.exists()

    second_payload = _text_payload(package_dir, "_tmp_export_MA.md", "# Second\n")
    second = tool.persist(package_dir, "export", "MA", second_payload, now=now)

    assert Path(second["path"]) == target
    assert target.read_text(encoding="utf-8") == "# Second\n"
    assert second["artifact_mutation"] == {
        "operation": "updated",
        "prior_exists": True,
        "previous_entry_count": 1,
        "current_entry_count": 1,
        "safe_to_delete_without_data_loss": False,
    }
    assert not second_payload.exists()


def test_calibration_rejects_history_truncation_without_consuming_payload(tmp_path):
    tool = _load_tool()
    directory = tmp_path / "calibration_history"
    directory.mkdir()
    (directory / "MA.json").write_text(
        json.dumps(
            {
                "predictions": [{"timestamp": "a"}, {"timestamp": "b"}],
                "rolling_accuracy": {},
            }
        ),
        encoding="utf-8",
    )
    payload = _payload(
        tmp_path,
        "_tmp_calibration.json",
        {"predictions": [{"timestamp": "future"}], "rolling_accuracy": {}},
    )

    with pytest.raises(tool.PersistenceError, match="cannot truncate"):
        tool.persist(tmp_path, "calibration", "MA", payload)

    assert payload.exists()


def test_calibration_refuses_to_overwrite_invalid_existing_evidence(tmp_path):
    tool = _load_tool()
    directory = tmp_path / "calibration_history"
    directory.mkdir()
    target = directory / "MA.json"
    target.write_text("{not-json", encoding="utf-8")
    payload = _payload(
        tmp_path,
        "_tmp_calibration.json",
        {"predictions": [], "rolling_accuracy": {}},
    )

    with pytest.raises(tool.PersistenceError, match="refusing overwrite"):
        tool.persist(tmp_path, "calibration", "MA", payload)

    assert target.read_text(encoding="utf-8") == "{not-json"
    assert payload.exists()


def test_payload_must_be_inside_package_and_use_tmp_name(tmp_path):
    tool = _load_tool()
    outside = tmp_path.parent / "outside-stock-payload.json"
    outside.write_text("{}", encoding="utf-8")
    try:
        with pytest.raises(tool.PersistenceError, match="inside the package"):
            tool.persist(tmp_path, "history", "MA", outside)
    finally:
        outside.unlink(missing_ok=True)

    ordinary = _payload(tmp_path, "payload.json", {})
    with pytest.raises(tool.PersistenceError, match="_tmp_"):
        tool.persist(tmp_path, "history", "MA", ordinary)


def test_runtime_and_store_programs_require_tool_reported_mutation_truth():
    for filename in ("main.aisop.json", "analysis.aisop.json"):
        assert (RUNTIME_PACKAGE / filename).read_bytes() == (
            STORE_PACKAGE / filename
        ).read_bytes()

    main = json.loads((RUNTIME_PACKAGE / "main.aisop.json").read_text(encoding="utf-8"))
    analysis = json.loads(
        (RUNTIME_PACKAGE / "analysis.aisop.json").read_text(encoding="utf-8")
    )
    main_functions = main[1]["content"]["functions"]
    analysis_functions = analysis[1]["content"]["functions"]

    export_contract = " ".join(main_functions["GenerateExport"].values())
    assert "--kind export" in export_contract
    assert "artifact_mutation.operation" in export_contract
    assert "禁止直接写最终 stock_reports" in export_contract

    history_contract = " ".join(main_functions["SaveHistory"].values())
    assert "artifact_mutation" in history_contract
    assert "safe_to_delete_without_data_loss" in history_contract

    calibration_contract = " ".join(analysis_functions["GenerateReport"].values())
    assert "artifact_mutation" in calibration_contract
    assert "operation=created alone permits 'new'" in calibration_contract
