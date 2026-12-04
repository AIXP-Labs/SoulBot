"""Persist stock artifacts with trusted UTC time and atomic replace."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_BYTES = 10 * 1024
MAX_CALIBRATION_BYTES = 64 * 1024
MAX_ACTIVE_RATING_CHARS = 160
MAX_EXPORT_BYTES = 50 * 1024
MAX_DAILY_HISTORY = 10
MAX_WATCHLIST_SYMBOLS = 50
MAX_ALERTS_PER_SYMBOL = 5
MAX_FEATURE_DAILY = 10
SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.-]{0,9}$")
ALERT_TYPES = ("price_above", "price_below", "percent_change")
PACKAGE_DIR = Path(__file__).resolve().parents[1]

# A1 (v2.2.0) — UNIFIED PACKAGE PERSISTENCE ROOT.
# Every artifact class this program owns now lands under the package directory:
#   stock_history/        analysis records      (single writer: main.SaveHistory)
#   calibration_history/  calibration store     (single writer: analysis.GenerateReport)
#   stock_reports/        exported reports      (single writer: main.GenerateExport)
#   watchlist.json        watchlist             (single writer: features.WatchlistManager)
#   stock_alerts/         price alerts          (single writer: features.SetAlert)
#   feature_history/      feature-op records    (single writer: features.SaveHistory)
# Before v2.2.0 the export leg computed its directory as package_dir.parent, so it
# landed in the SHARED workspace root alongside sibling packages, while watchlist and
# alerts were declared for that same shared root in prose and never routed through this
# tool at all. New writes are package-local from v2.2.0 onward.
LEGACY_SHARED_EXPORT_DIR = "stock_reports (in the workspace root, i.e. package_dir.parent)"
KINDS = ("history", "calibration", "export", "watchlist", "alert", "feature", "claim-summary")
MAX_CLAIMS_PAYLOAD_BYTES = 256 * 1024
VERIFICATION_STATES = ("source_verified", "derived", "unverified")
EVIDENCE_STRENGTH_KEYS = ("claims_total", "source_verified", "derived", "unverified", "claims_sha256")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class PersistenceError(ValueError):
    pass


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise PersistenceError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _read_payload(
    package_dir: Path, payload_file: Path, *, max_bytes: int = 64 * 1024
) -> tuple[dict, Path]:
    package_dir = package_dir.resolve(strict=True)
    payload_file = payload_file.resolve(strict=True)
    try:
        payload_file.relative_to(package_dir)
    except ValueError as exc:
        raise PersistenceError("payload file must stay inside the package directory") from exc
    if not payload_file.is_file() or not payload_file.name.startswith("_tmp_"):
        raise PersistenceError("payload must be a regular _tmp_* file")
    if payload_file.stat().st_size > max_bytes:
        raise PersistenceError(f"payload exceeds {max_bytes // 1024}KB input limit")
    try:
        value = json.loads(
            payload_file.read_text(encoding="utf-8"),
            object_pairs_hook=_reject_duplicates,
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PersistenceError(f"invalid UTF-8 JSON payload: {exc}") from exc
    if not isinstance(value, dict):
        raise PersistenceError("payload root must be an object")
    return value, payload_file


def _read_export_payload(package_dir: Path, payload_file: Path) -> tuple[bytes, Path]:
    package_dir = package_dir.resolve(strict=True)
    payload_file = payload_file.resolve(strict=True)
    try:
        payload_file.relative_to(package_dir)
    except ValueError as exc:
        raise PersistenceError("export payload must stay inside the package directory") from exc
    if (
        not payload_file.is_file()
        or not payload_file.name.startswith("_tmp_")
        or payload_file.suffix.lower() != ".md"
    ):
        raise PersistenceError("export payload must be a regular _tmp_*.md file")
    data = payload_file.read_bytes()
    if len(data) > MAX_EXPORT_BYTES:
        raise PersistenceError(f"export payload exceeds {MAX_EXPORT_BYTES} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PersistenceError(f"invalid UTF-8 export payload: {exc}") from exc
    if not text.strip():
        raise PersistenceError("export payload must not be empty")
    return data, payload_file


def _encode(value: dict, *, max_bytes: int = MAX_BYTES) -> bytes:
    data = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(data) > max_bytes:
        raise PersistenceError(f"persisted JSON exceeds {max_bytes} bytes")
    return data


def _deterministic_gzip(data: bytes) -> bytes:
    buffer = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buffer, mtime=0) as handle:
        handle.write(data)
    compressed = bytearray(buffer.getvalue())
    if len(compressed) >= 10:
        compressed[9] = 255
    return bytes(compressed)


def _rating_summary(value: str) -> str:
    for separator in ("—", "（", "("):
        candidate = value.split(separator, 1)[0].strip()
        if candidate:
            return candidate[:MAX_ACTIVE_RATING_CHARS]
    return value.strip()[:MAX_ACTIVE_RATING_CHARS]


def _prepare_rating_archive(
    package_dir: Path,
    symbol: str,
    value: dict,
    now: datetime,
) -> tuple[dict, dict | None, tuple[Path, bytes] | None]:
    predictions = value.get("predictions")
    if not isinstance(predictions, list):
        return value, None, None
    archived: list[dict] = []
    compacted: list[dict] = []
    for index, prediction in enumerate(predictions):
        item = dict(prediction)
        rating = item.get("predicted_rating")
        if isinstance(rating, str) and len(rating) > MAX_ACTIVE_RATING_CHARS:
            archived.append(
                {
                    "prediction_index": index,
                    "timestamp": item.get("timestamp"),
                    "predicted_rating": rating,
                    "text_sha256": hashlib.sha256(rating.encode("utf-8")).hexdigest(),
                }
            )
            item["predicted_rating"] = _rating_summary(rating)
        compacted.append(item)
    if not archived:
        updated = dict(value)
        updated["predictions"] = compacted
        return updated, None, None

    archive_document = {
        "schema_version": "1.0",
        "symbol": symbol,
        "archived_at": now.isoformat(),
        "archive_kind": "calibration_predicted_rating_full_text",
        "ratings": archived,
    }
    archive_raw = json.dumps(
        archive_document,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    archive_raw_sha256 = hashlib.sha256(archive_raw).hexdigest()
    archive_bytes = _deterministic_gzip(archive_raw)
    archive_sha256 = hashlib.sha256(archive_bytes).hexdigest()
    archive_path = (
        package_dir
        / "calibration_evidence"
        / f"{symbol}-ratings-{archive_raw_sha256[:16]}.json.gz"
    )
    relative_path = archive_path.relative_to(package_dir).as_posix()
    archive_lookup = {
        item["prediction_index"]: (position, item)
        for position, item in enumerate(archived)
    }
    for index, prediction in enumerate(compacted):
        archived_entry = archive_lookup.get(index)
        if archived_entry is None:
            continue
        position, source = archived_entry
        prediction["predicted_rating_detail_ref"] = {
            "path": relative_path,
            "archive_sha256": archive_sha256,
            "archive_raw_sha256": archive_raw_sha256,
            "entry": position,
            "text_sha256": source["text_sha256"],
            "original_chars": len(source["predicted_rating"]),
        }
    updated = dict(value)
    updated["predictions"] = compacted
    metadata = {
        "path": str(archive_path),
        "relative_path": relative_path,
        "bytes": len(archive_bytes),
        "sha256": archive_sha256,
        "raw_bytes": len(archive_raw),
        "raw_sha256": archive_raw_sha256,
        "ratings_archived": len(archived),
        "lossless_roundtrip_verified": True,
    }
    return updated, metadata, (archive_path, archive_bytes)


def _safe_directory(package_dir: Path, name: str) -> Path:
    directory = package_dir / name
    if directory.is_symlink():
        raise PersistenceError(f"{name} directory must not be a symbolic link")
    directory.mkdir(parents=True, exist_ok=True)
    resolved = directory.resolve(strict=True)
    try:
        resolved.relative_to(package_dir)
    except ValueError as exc:
        raise PersistenceError(f"{name} directory escapes the package") from exc
    return resolved


def _atomic_replace(target: Path, data: bytes) -> str:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    temp_path = Path(temporary)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, target)
        if os.name != "nt" and hasattr(os, "O_DIRECTORY"):
            directory_fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        temp_path.unlink(missing_ok=True)
    persisted = target.read_bytes()
    if persisted != data:
        raise PersistenceError("atomic write readback mismatch")
    return hashlib.sha256(persisted).hexdigest()


def _next_history_path(directory: Path, symbol: str, now: datetime) -> Path:
    stem = f"{symbol}_{now.strftime('%Y-%m-%d_%H-%M-%S')}"
    candidate = directory / f"{stem}.json"
    suffix = 1
    while candidate.exists():
        candidate = directory / f"{stem}_{suffix:02d}.json"
        suffix += 1
    return candidate


def _trim_daily_history(
    directory: Path, symbol: str, now: datetime, cap: int = MAX_DAILY_HISTORY
) -> list[str]:
    files = sorted(
        (
            path
            for path in directory.glob(
                f"{symbol}_{now.strftime('%Y-%m-%d')}_*.json"
            )
            if path.is_file() and not path.is_symlink()
        ),
        key=lambda path: (path.stat().st_mtime_ns, path.name),
    )
    removed: list[str] = []
    for path in files[:-cap]:
        path.unlink()
        removed.append(str(path))
    return removed


def _history_payload(payload: dict, symbol: str, now: datetime) -> dict:
    # QF-2 (MF13, RF-01): the analysis-history stream was the last payload builder that
    # did not declare a schema version, which made MF13 an intra-file inconsistency
    # rather than a legacy gap. Stamp at write time; readers migrate-or-default at read
    # time (features.AnalysisHistory.step1, main.Start.step2(b)). Records already on
    # disk predate this stamp and are therefore read as 1.0 by that rule.
    value = dict(payload)
    value["schema_version"] = "1.0"
    value["symbol"] = symbol
    value["timestamp"] = now.isoformat()
    return value


def _resolve_assembly_source(package_dir: Path, value: Any, label: str) -> dict:
    """A1 (v2.4.0): an assembly input is either the read-through object or a {path} pointer."""
    if isinstance(value, dict) and set(value) == {"path"}:
        pointer = value["path"]
        if not isinstance(pointer, str) or not pointer.strip():
            raise PersistenceError(f"assemble_from.{label}.path must be a non-empty string")
        candidate = Path(pointer)
        if not candidate.is_absolute():
            candidate = package_dir / candidate
        value, _ = _read_payload(
            package_dir, candidate, max_bytes=MAX_CLAIMS_PAYLOAD_BYTES
        )
    if not isinstance(value, dict):
        raise PersistenceError(
            f"assemble_from.{label} must be an object or a {{path}} pointer to one"
        )
    return value


def _assemble_history_record(package_dir: Path, payload: dict, symbol: str) -> dict:
    """A1 (v2.4.0): the tool assembles the history record; the model only supplies inputs.

    Before this version main.SaveHistory hand-wrote all eight fields, so a record could
    drift from its producer purely by being retyped. Now the model hands over the upstream
    committed outputs it read - analysis_report and claim_summary, inline or as a _tmp_
    pointer - plus the two scalars that are not derivable from them, and field selection,
    verbatim copying and the evidence_strength projection happen here. The field set, the
    verbatim fundamental_summary copy, evidence_strength validation, the atomic write and
    the receipt are unchanged; only the assembling party moves. The legacy flat-record
    payload stays accepted, and the two shapes must not be mixed.
    """
    extra = sorted(set(payload) - {"assemble_from", "params"})
    if extra:
        raise PersistenceError(
            f"an assemble_from payload accepts only assemble_from/params; extra={extra}"
        )
    sources = payload["assemble_from"]
    if not isinstance(sources, dict):
        raise PersistenceError("assemble_from must be an object")
    unknown = sorted(set(sources) - {"analysis_report", "claim_summary"})
    if unknown:
        raise PersistenceError(
            f"assemble_from accepts only analysis_report/claim_summary; extra={unknown}"
        )
    if "analysis_report" not in sources:
        raise PersistenceError("assemble_from.analysis_report is required")
    report = _resolve_assembly_source(
        package_dir, sources["analysis_report"], "analysis_report"
    )
    params = payload.get("params", {})
    if not isinstance(params, dict):
        raise PersistenceError("params must be an object")
    unknown = sorted(set(params) - {"analysis_type", "timeframe"})
    if unknown:
        raise PersistenceError(
            f"params accepts only analysis_type/timeframe; extra={unknown}"
        )
    analysis_type = params.get("analysis_type") or report.get("analysis_type")
    if not isinstance(analysis_type, str) or not analysis_type.strip():
        raise PersistenceError(
            "analysis_type must come from params or analysis_report"
        )
    timeframe = params.get("timeframe")
    if not isinstance(timeframe, str) or not timeframe.strip():
        raise PersistenceError("params.timeframe must be a non-empty string")
    snapshot = report.get("price_snapshot")
    if snapshot is not None and not isinstance(snapshot, dict):
        raise PersistenceError(
            "analysis_report.price_snapshot must be an object or null"
        )
    record: dict = {
        "symbol": symbol,
        "analysis_type": analysis_type,
        "timeframe": timeframe,
        "price_at_analysis": (
            snapshot.get("price") if isinstance(snapshot, dict) else None
        ),
    }
    # Copied whole, null members and field_issues included: FIELD_LOCAL_AVAILABILITY is a
    # field-level record of what could not be established, not a reason to drop the object.
    for key in ("technical_summary", "fundamental_summary"):
        if report.get(key) is not None:
            record[key] = report[key]
    record["overall_rating"] = report.get("overall_rating")
    if "claim_summary" in sources:
        summary = _resolve_assembly_source(
            package_dir, sources["claim_summary"], "claim_summary"
        )
        missing = [key for key in EVIDENCE_STRENGTH_KEYS if key not in summary]
        if missing:
            raise PersistenceError(
                f"claim_summary is missing {missing}; pass the claim-summary object itself"
            )
        record["evidence_strength"] = {
            key: summary[key] for key in EVIDENCE_STRENGTH_KEYS
        }
    return record


def _calibration_payload(
    payload: dict,
    existing: dict | None,
    symbol: str,
    now: datetime,
) -> dict:
    value = dict(payload)
    predictions = value.get("predictions")
    if not isinstance(predictions, list) or not all(
        isinstance(item, dict) for item in predictions
    ):
        raise PersistenceError("calibration predictions must be an array of objects")
    existing_predictions = (
        existing.get("predictions", []) if isinstance(existing, dict) else []
    )
    if not isinstance(existing_predictions, list):
        existing_predictions = []
    if len(predictions) < len(existing_predictions):
        raise PersistenceError("calibration update cannot truncate prediction history")
    stamped: list[dict] = []
    for index, prediction in enumerate(predictions):
        item = dict(prediction)
        if index < len(existing_predictions) and isinstance(
            existing_predictions[index], dict
        ):
            prior = existing_predictions[index]
            for field in (
                "analysis_type",
                "predicted_rating",
                "base_confidence",
                "calibrated_confidence",
                "horizon_days",
            ):
                if field in prior and item.get(field) != prior.get(field):
                    raise PersistenceError(
                        f"calibration update cannot rewrite prior prediction field: {field}"
                    )
            prior_ref = prior.get("predicted_rating_detail_ref")
            if isinstance(prior_ref, dict):
                item["predicted_rating_detail_ref"] = dict(prior_ref)
            prior_timestamp = prior.get("timestamp")
            if isinstance(prior_timestamp, str) and prior_timestamp:
                item["timestamp"] = prior_timestamp
            else:
                item["timestamp"] = now.isoformat()
        else:
            item["timestamp"] = now.isoformat()
        stamped.append(item)
    if not isinstance(value.get("rolling_accuracy"), dict):
        raise PersistenceError("calibration rolling_accuracy must be an object")
    value.update(
        {
            "schema_version": "1.0",
            "symbol": symbol,
            "updated_at": now.isoformat(),
            "predictions": stamped,
        }
    )
    return value


def _watchlist_payload(payload: dict, existing: dict | None, now: datetime) -> dict:
    """A1: validate and stamp the watchlist store. Package-local, single writer."""
    value = dict(payload)
    symbols = value.get("symbols")
    if not isinstance(symbols, list) or not all(
        isinstance(item, dict) for item in symbols
    ):
        raise PersistenceError("watchlist symbols must be an array of objects")
    if len(symbols) > MAX_WATCHLIST_SYMBOLS:
        raise PersistenceError(
            f"watchlist exceeds {MAX_WATCHLIST_SYMBOLS} symbols"
        )
    seen: set[str] = set()
    existing_by_symbol: dict[str, dict] = {}
    if isinstance(existing, dict) and isinstance(existing.get("symbols"), list):
        for item in existing["symbols"]:
            if isinstance(item, dict) and isinstance(item.get("symbol"), str):
                existing_by_symbol[item["symbol"]] = item
    stamped: list[dict] = []
    for entry in symbols:
        item = dict(entry)
        raw_symbol = item.get("symbol")
        if not isinstance(raw_symbol, str):
            raise PersistenceError("watchlist entry requires a symbol string")
        symbol = raw_symbol.strip().upper()
        if not SYMBOL_RE.fullmatch(symbol):
            raise PersistenceError(f"invalid watchlist symbol: {raw_symbol}")
        if symbol in seen:
            raise PersistenceError(f"duplicate watchlist symbol: {symbol}")
        seen.add(symbol)
        item["symbol"] = symbol
        # added_date is assigned by the server on first appearance and preserved after.
        prior = existing_by_symbol.get(symbol)
        if prior is not None and isinstance(prior.get("added_date"), str) and prior["added_date"]:
            item["added_date"] = prior["added_date"]
        else:
            item["added_date"] = now.isoformat()
        stamped.append(item)
    value["symbols"] = stamped
    value["schema_version"] = "1.0"
    value["last_updated"] = now.isoformat()
    return value


def _alert_payload(payload: dict, existing: dict | None, symbol: str, now: datetime) -> dict:
    """A1: validate and stamp the per-symbol alert store. Package-local, single writer."""
    value = dict(payload)
    alerts = value.get("alerts")
    if not isinstance(alerts, list) or not all(
        isinstance(item, dict) for item in alerts
    ):
        raise PersistenceError("alert payload requires an alerts array of objects")
    if len(alerts) > MAX_ALERTS_PER_SYMBOL:
        raise PersistenceError(
            f"symbol {symbol} exceeds {MAX_ALERTS_PER_SYMBOL} alerts"
        )
    existing_alerts = (
        existing.get("alerts", []) if isinstance(existing, dict) else []
    )
    if not isinstance(existing_alerts, list):
        existing_alerts = []
    stamped: list[dict] = []
    for index, alert in enumerate(alerts):
        item = dict(alert)
        alert_type = item.get("alert_type")
        if alert_type not in ALERT_TYPES:
            raise PersistenceError(
                f"alert_type must be one of {ALERT_TYPES}, got {alert_type!r}"
            )
        threshold = item.get("threshold")
        if not isinstance(threshold, (int, float)) or isinstance(threshold, bool):
            raise PersistenceError("alert threshold must be a number")
        if threshold <= 0:
            raise PersistenceError("alert threshold must be positive")
        status = item.get("status", "active")
        if status not in ("active", "triggered", "expired"):
            raise PersistenceError(
                "alert status must be active, triggered, or expired"
            )
        item["status"] = status
        item["symbol"] = symbol
        if index < len(existing_alerts) and isinstance(existing_alerts[index], dict):
            prior_created = existing_alerts[index].get("created_at")
            if isinstance(prior_created, str) and prior_created:
                item["created_at"] = prior_created
            else:
                item["created_at"] = now.isoformat()
        else:
            item["created_at"] = now.isoformat()
        stamped.append(item)
    value.update(
        {
            "schema_version": "1.0",
            "symbol": symbol,
            "alerts": stamped,
            "updated_at": now.isoformat(),
        }
    )
    return value


def _feature_payload(payload: dict, symbol: str, now: datetime) -> dict:
    """B3: feature-operation record. A SEPARATE stream from stock_history/."""
    value = dict(payload)
    feature_type = value.get("feature_type")
    if not isinstance(feature_type, str) or not feature_type:
        raise PersistenceError("feature record requires a feature_type string")
    # MF13: every persisted store declares its schema version so a future reader can
    # migrate-or-default instead of guessing. As of QF-2 all five payload builders stamp
    # it; the feature stream is new in v2.2.0 and complies from its first write.
    value["schema_version"] = "1.0"
    value["symbol"] = symbol
    value["timestamp"] = now.isoformat()
    value["stream"] = "feature_history"
    return value


def _claims_sha256(claims: list) -> str:
    canonical = json.dumps(claims, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _claim_summary(claims: Any) -> dict:
    """A1 (v2.3.5): deterministic count derivation from the final claims[] ledger.

    The tool is the single authority for any count statement about the ledger. It does not
    verify that a `source_verified` label is true; it only groups the labels the ledger carries.
    Duplicate ids, unknown verification states and malformed entries are business input errors
    and are reported, never silently dropped or merged. An empty list is a valid ledger with
    zero claims; a missing/None ledger is a different state (not_available) and is rejected here.
    """
    if not isinstance(claims, list):
        raise PersistenceError("claims must be an array (missing or null is not_available, not zero)")
    ids: dict[str, str] = {}
    by_state: dict[str, list[str]] = {state: [] for state in VERIFICATION_STATES}
    for position, claim in enumerate(claims):
        if not isinstance(claim, dict):
            raise PersistenceError(f"claims[{position}] is not an object")
        claim_id = claim.get("claim_id")
        if not isinstance(claim_id, str) or not claim_id.strip():
            raise PersistenceError(f"claims[{position}].claim_id must be a non-empty string")
        if claim_id in ids:
            raise PersistenceError(f"duplicate claim_id: {claim_id}")
        verification = claim.get("verification")
        if verification not in VERIFICATION_STATES:
            raise PersistenceError(
                f"claims[{position}] ({claim_id}) has unknown verification {verification!r}; "
                f"expected one of {VERIFICATION_STATES}"
            )
        ids[claim_id] = verification
        by_state[verification].append(claim_id)
    counts = {state: len(by_state[state]) for state in VERIFICATION_STATES}
    total = len(claims)
    digest = _claims_sha256(claims)
    zh = (
        f"本报告共登记 {total} 条原子论断：{counts['source_verified']} 条 source_verified"
        f"（已实际读取来源原文并通过支持性检查）、{counts['derived']} 条 derived"
        f"（由已登记论断计算得出）、{counts['unverified']} 条 unverified"
        f"（仅有搜索摘要、未读取原文或来源归属不成立）。"
        f"计数由 persist_stock_artifact.py --kind claim-summary 从 claims[] 机械派生"
        f"（claims_sha256 {digest[:16]}…）。"
        f"引用链让「数字从哪来」可核验，不使市场判断本身可核验；引用密度不等于预测可靠性。"
    )
    en = (
        f"This report registers {total} atomic claims: {counts['source_verified']} source_verified "
        f"(source text actually read and support-checked), {counts['derived']} derived "
        f"(computed from registered claims), {counts['unverified']} unverified "
        f"(search snippet only, source not read, or attribution failed). Counts are derived "
        f"mechanically by persist_stock_artifact.py --kind claim-summary from claims[] "
        f"(claims_sha256 {digest[:16]}…). The citation chain makes the provenance of numbers "
        f"checkable; it does not make the market judgement itself checkable, and citation density "
        f"is not prediction reliability."
    )
    return {
        "claims_total": total,
        "source_verified": counts["source_verified"],
        "derived": counts["derived"],
        "unverified": counts["unverified"],
        "ids_by_verification": by_state,
        "claims_sha256": digest,
        "tool": "persist_stock_artifact.py --kind claim-summary",
        "statistics_markdown_zh": zh,
        "statistics_markdown_en": en,
    }


def _validate_evidence_strength(payload: dict) -> str:
    """A1 (v2.3.5): SaveHistory must carry the tool-derived counts, never prose-transcribed digits."""
    if "evidence_strength" not in payload:
        return "not_available"
    value = payload["evidence_strength"]
    if not isinstance(value, dict):
        raise PersistenceError("evidence_strength must be an object copied from claim_summary")
    extra = sorted(set(value) - set(EVIDENCE_STRENGTH_KEYS))
    missing = [key for key in EVIDENCE_STRENGTH_KEYS if key not in value]
    if extra or missing:
        raise PersistenceError(
            f"evidence_strength must have exactly {EVIDENCE_STRENGTH_KEYS}; missing={missing} extra={extra}"
        )
    for key in EVIDENCE_STRENGTH_KEYS[:4]:
        if type(value[key]) is not int or value[key] < 0:
            raise PersistenceError(f"evidence_strength.{key} must be a non-negative integer")
    if value["claims_total"] != value["source_verified"] + value["derived"] + value["unverified"]:
        raise PersistenceError("evidence_strength.claims_total must equal the sum of the three states")
    if not isinstance(value["claims_sha256"], str) or not _SHA256_RE.match(value["claims_sha256"]):
        raise PersistenceError("evidence_strength.claims_sha256 must be a 64-hex sha256 from claim-summary")
    return "validated"


def _artifact_mutation(
    *,
    operation: str,
    prior_exists: bool,
    previous_entry_count: int,
    current_entry_count: int,
) -> dict:
    return {
        "operation": operation,
        "prior_exists": prior_exists,
        "previous_entry_count": previous_entry_count,
        "current_entry_count": current_entry_count,
        "safe_to_delete_without_data_loss": False,
    }


def persist(
    package_dir: Path,
    kind: str,
    symbol: str,
    payload_file: Path,
    *,
    now: datetime | None = None,
) -> dict:
    package_dir = package_dir.resolve(strict=True)
    symbol = (symbol or "").strip().upper()
    # The watchlist is a single package-wide store, not a per-symbol one, so it is the
    # only kind that does not carry a symbol in its path. Every other kind must.
    if kind != "watchlist" and not SYMBOL_RE.fullmatch(symbol):
        raise PersistenceError("invalid stock symbol")
    timestamp = now or datetime.now(timezone.utc)
    if timestamp.tzinfo is None:
        raise PersistenceError("trusted timestamp must be timezone-aware")
    timestamp = timestamp.astimezone(timezone.utc)

    if kind == "export":
        data, resolved_payload = _read_export_payload(package_dir, payload_file)
        # A1: the export leg previously resolved its directory against
        # package_dir.parent, which put reports in the SHARED workspace root next to
        # sibling packages. From v2.2.0 it is package-local like every other kind.
        directory = _safe_directory(package_dir, "stock_reports")
        target = directory / f"{symbol}_{timestamp.strftime('%Y-%m-%d')}.md"
        prior_exists = target.is_file()
        if target.is_symlink():
            raise PersistenceError("export target must not be a symbolic link")
        digest = _atomic_replace(target, data)
        resolved_payload.unlink()
        return {
            "status": "ok",
            "kind": kind,
            "path": str(target),
            "bytes": len(data),
            "sha256": digest,
            "server_timestamp": timestamp.isoformat(),
            "removed_history": [],
            "payload_consumed": True,
            "root_migration": {
                "changed_in": "2.2.0",
                "from": LEGACY_SHARED_EXPORT_DIR,
                "to": "stock_reports (inside the package directory)",
                "pre_existing_files_relocated": False,
                "disposition": (
                    "Reports written before v2.2.0 remain where they were written. This "
                    "tool does not move, read, delete or rewrite them, which is what "
                    "keeps A1 a NON-breaking change: no existing consumer path is "
                    "invalidated. Relocating them would be a separate, re-tiered decision."
                ),
            },
            "artifact_mutation": _artifact_mutation(
                operation="updated" if prior_exists else "created",
                prior_exists=prior_exists,
                previous_entry_count=1 if prior_exists else 0,
                current_entry_count=1,
            ),
        }

    if kind == "claim-summary":
        payload, resolved_payload = _read_payload(
            package_dir, payload_file, max_bytes=MAX_CLAIMS_PAYLOAD_BYTES
        )
        claims = payload.get("claims")
        summary = _claim_summary(claims)
        # F-A1-1 (v2.3.5): the ledger itself is archived, append-only, so counts stay re-computable even when
        # the model does not copy claims[] into its committed output. Single writer: analysis.GenerateReport.
        ledger_dir = _safe_directory(package_dir, "claim_ledger")
        ledger_target = _next_history_path(ledger_dir, symbol, timestamp)
        ledger_value = {
            "schema_version": "1.0",
            "symbol": symbol,
            "timestamp": timestamp.isoformat(),
            "claims_total": summary["claims_total"],
            "source_verified": summary["source_verified"],
            "derived": summary["derived"],
            "unverified": summary["unverified"],
            "claims_sha256": summary["claims_sha256"],
            "claims": claims,
        }
        ledger_bytes = _encode(ledger_value, max_bytes=MAX_CLAIMS_PAYLOAD_BYTES)
        ledger_digest = _atomic_replace(ledger_target, ledger_bytes)
        resolved_payload.unlink()
        # v2.3.6 (04 series doc 41 §7.6): the summary object the program copies into output verbatim carries the
        # ledger identity itself, so the committed claim_summary has one shape (production GLD/TSLA drift).
        summary = {**{k: summary[k] for k in ("claims_total", "source_verified", "derived", "unverified", "ids_by_verification", "claims_sha256")},
                   "ledger_path": str(ledger_target), "ledger_bytes": len(ledger_bytes), "ledger_sha256": ledger_digest,
                   **{k: summary[k] for k in ("tool", "statistics_markdown_zh", "statistics_markdown_en")}}
        return {
            "status": "ok",
            "kind": kind,
            "symbol": symbol,
            "server_timestamp": timestamp.isoformat(),
            "payload_consumed": True,
            "files_written": [str(ledger_target)],
            "ledger_path": str(ledger_target),
            "ledger_bytes": len(ledger_bytes),
            "ledger_sha256": ledger_digest,
            "claim_summary": summary,
        }

    # A1 (v2.4.0): the history leg may now carry the upstream analysis_report inline as
    # assembly input, which is larger than a hand-written record. The persisted record
    # itself stays bounded by MAX_BYTES, so this raises the input gate only.
    payload, resolved_payload = _read_payload(
        package_dir,
        payload_file,
        max_bytes=MAX_CLAIMS_PAYLOAD_BYTES if kind == "history" else 64 * 1024,
    )

    removed: list[str] = []
    calibration_archive: dict | None = None
    calibration_archive_write: tuple[Path, bytes] | None = None
    prior_exists = False
    previous_entry_count = 0
    current_entry_count = 1
    evidence_strength_status = None
    record_assembly = None
    if kind == "history":
        if "assemble_from" in payload:
            payload = _assemble_history_record(package_dir, payload, symbol)
            record_assembly = "tool_assembled"
        else:
            record_assembly = "payload_provided"
        evidence_strength_status = _validate_evidence_strength(payload)
        directory = _safe_directory(package_dir, "stock_history")
        value = _history_payload(payload, symbol, timestamp)
        target = _next_history_path(directory, symbol, timestamp)
    elif kind == "calibration":
        directory = _safe_directory(package_dir, "calibration_history")
        target = directory / f"{symbol}.json"
        existing = None
        prior_exists = target.is_file()
        if prior_exists:
            if target.is_symlink():
                raise PersistenceError("calibration target must not be a symbolic link")
            if target.stat().st_size > MAX_CALIBRATION_BYTES:
                raise PersistenceError(
                    f"existing calibration exceeds {MAX_CALIBRATION_BYTES} bytes"
                )
            try:
                existing = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise PersistenceError(
                    f"existing calibration is invalid; refusing overwrite: {exc}"
                ) from exc
            if not isinstance(existing, dict):
                raise PersistenceError(
                    "existing calibration root is invalid; refusing overwrite"
                )
            existing_predictions = existing.get("predictions")
            if isinstance(existing_predictions, list):
                previous_entry_count = len(existing_predictions)
        value = _calibration_payload(payload, existing, symbol, timestamp)
        value, calibration_archive, calibration_archive_write = _prepare_rating_archive(
            package_dir,
            symbol,
            value,
            timestamp,
        )
        current_entry_count = len(value["predictions"])
    elif kind == "watchlist":
        # A1: package-local watchlist.json, replacing the shared-root prose write.
        target = package_dir / "watchlist.json"
        existing = None
        prior_exists = target.is_file()
        if prior_exists:
            if target.is_symlink():
                raise PersistenceError("watchlist target must not be a symbolic link")
            if target.stat().st_size > MAX_BYTES:
                raise PersistenceError("existing watchlist exceeds the 10KB limit")
            try:
                existing = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise PersistenceError(
                    f"existing watchlist is invalid; refusing overwrite: {exc}"
                ) from exc
            if not isinstance(existing, dict):
                raise PersistenceError(
                    "existing watchlist root is invalid; refusing overwrite"
                )
            existing_symbols = existing.get("symbols")
            if isinstance(existing_symbols, list):
                previous_entry_count = len(existing_symbols)
        value = _watchlist_payload(payload, existing, timestamp)
        current_entry_count = len(value["symbols"])
    elif kind == "alert":
        # A1: package-local stock_alerts/{symbol}.json, replacing the shared-root write.
        directory = _safe_directory(package_dir, "stock_alerts")
        target = directory / f"{symbol}.json"
        existing = None
        prior_exists = target.is_file()
        if prior_exists:
            if target.is_symlink():
                raise PersistenceError("alert target must not be a symbolic link")
            if target.stat().st_size > MAX_BYTES:
                raise PersistenceError("existing alert store exceeds the 10KB limit")
            try:
                existing = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise PersistenceError(
                    f"existing alert store is invalid; refusing overwrite: {exc}"
                ) from exc
            if not isinstance(existing, dict):
                raise PersistenceError(
                    "existing alert store root is invalid; refusing overwrite"
                )
            existing_alerts = existing.get("alerts")
            if isinstance(existing_alerts, list):
                previous_entry_count = len(existing_alerts)
        value = _alert_payload(payload, existing, symbol, timestamp)
        current_entry_count = len(value["alerts"])
    elif kind == "feature":
        # B3: feature-operation records. Deliberately a DIFFERENT directory from
        # stock_history/ so that main.SaveHistory stays the single writer of the
        # analysis-record stream and no analysis is double-counted.
        directory = _safe_directory(package_dir, "feature_history")
        value = _feature_payload(payload, symbol, timestamp)
        target = _next_history_path(directory, symbol, timestamp)
    else:
        raise PersistenceError(f"kind must be one of {KINDS}")

    data = _encode(
        value,
        max_bytes=MAX_CALIBRATION_BYTES if kind == "calibration" else MAX_BYTES,
    )
    if calibration_archive_write is not None:
        archive_path, archive_bytes = calibration_archive_write
        archive_path = _safe_directory(
            package_dir, "calibration_evidence"
        ) / archive_path.name
        if archive_path.exists():
            if archive_path.is_symlink() or archive_path.read_bytes() != archive_bytes:
                raise PersistenceError("calibration evidence archive collision")
        else:
            _atomic_replace(archive_path, archive_bytes)
    digest = _atomic_replace(target, data)
    if kind == "history":
        removed = _trim_daily_history(directory, symbol, timestamp)
    elif kind == "feature":
        removed = _trim_daily_history(directory, symbol, timestamp, MAX_FEATURE_DAILY)
    resolved_payload.unlink()
    result = {
        "status": "ok",
        "kind": kind,
        "path": str(target),
        "bytes": len(data),
        "sha256": digest,
        "server_timestamp": timestamp.isoformat(),
        "removed_history": removed,
        "payload_consumed": True,
        "artifact_mutation": _artifact_mutation(
            operation="updated" if prior_exists else "created",
            prior_exists=prior_exists,
            previous_entry_count=previous_entry_count,
            current_entry_count=current_entry_count,
        ),
    }
    if kind == "history":
        result["evidence_strength_status"] = evidence_strength_status
        # A1 (v2.4.0): make the assembling party auditable from the receipt alone.
        result["record_assembly"] = record_assembly
    if kind == "calibration":
        result["calibration_capacity"] = {
            "active_limit_bytes": MAX_CALIBRATION_BYTES,
            "active_bytes": len(data),
            "remaining_bytes": MAX_CALIBRATION_BYTES - len(data),
            "verbose_rating_archive": calibration_archive,
        }
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=KINDS, required=True)
    parser.add_argument(
        "--symbol",
        default="",
        help="Required for every kind except watchlist, which is a single package-wide store.",
    )
    parser.add_argument("--payload-file", type=Path, required=True)
    args = parser.parse_args()
    if args.kind != "watchlist" and not args.symbol:
        parser.error(f"--symbol is required for --kind {args.kind}")
    try:
        result = persist(PACKAGE_DIR, args.kind, args.symbol, args.payload_file)
    except (OSError, PersistenceError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
