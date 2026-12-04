#!/usr/bin/env python3
"""Inventory recent exact-match records through the writer's locked committed snapshot."""
from __future__ import annotations

import argparse
import json
import re
import runpy
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path


_DECLARED_INVOCATION_PREFIX = re.compile(
    r"^\s*(?P<prefix>请用易经占卜|请使用易经占卜|易经占卜)\s*[:：]\s*"
)


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def extract_divination_question(value: str) -> dict:
    """Separate the preserved user message from a declared invocation prefix."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("raw_user_message must be a non-empty string")
    raw_user_message = value.strip()
    match = _DECLARED_INVOCATION_PREFIX.match(raw_user_message)
    divination_question = (
        raw_user_message[match.end() :].strip() if match else raw_user_message
    )
    if not divination_question:
        raise ValueError("divination_question is empty after prefix extraction")
    return {
        "raw_user_message": raw_user_message,
        "divination_question": divination_question,
        "prefix_stripped": match is not None,
        "matched_prefix": match.group("prefix") if match else None,
        "extraction_rule": "declared_invocation_prefix_v1",
    }


def normalize_question(value: str) -> str:
    question = extract_divination_question(value)["divination_question"]
    normalized = unicodedata.normalize("NFKC", question).casefold()
    return "".join(
        character
        for character in normalized
        if not unicodedata.category(character).startswith(("P", "Z"))
    )


def inspect_history(
    history_dir: Path | str,
    question: str,
    *,
    now: datetime | None = None,
    window_hours: float = 24.0,
) -> dict:
    extracted = extract_divination_question(question)
    if window_hours <= 0:
        raise ValueError("window_hours must be positive")
    root = Path(history_dir).resolve()
    as_of = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if not root.is_dir():
        return {
            "status": "degraded",
            "snapshot_status": "HISTORY_DIRECTORY_MISSING",
            "history_dir": str(root),
            "as_of": as_of.isoformat(),
            "window_hours": window_hours,
            **extracted,
            "business_file_count": None,
            "valid_record_count": None,
            "exact_match_count": None,
            "exact_matches": [],
            "skipped": {"audit": 0, "suspect": 0, "invalid": 0},
            "warnings": ["HISTORY_DIRECTORY_MISSING"],
        }
    try:
        # run_path compiles the trusted sibling source without creating package bytecode.
        namespace = runpy.run_path(str(Path(__file__).with_name("save_record.py")), run_name="_yijing_storage_snapshot")
        snapshot = namespace["read_snapshot"](root.parent, memory_enabled=False, history_dir=root)
    except Exception:  # noqa: BLE001 - unavailable storage authority must never permit an unlocked fallback
        snapshot = {"status": "degraded", "snapshot_status": "STORAGE_SNAPSHOT_UNAVAILABLE"}
    if snapshot.get("status") != "ok" or not snapshot.get("complete"):
        reason = snapshot.get("snapshot_status", "STORAGE_SNAPSHOT_UNAVAILABLE")
        return {"status": "degraded", "history_dir": str(root), "as_of": as_of.isoformat(),
                "window_hours": window_hours, **extracted, "snapshot_status": reason,
                "business_file_count": None, "valid_record_count": None, "exact_match_count": None,
                "exact_matches": [], "skipped": {"audit": 0, "suspect": 0, "invalid": 0},
                "warnings": [reason]}
    target = normalize_question(extracted["divination_question"])
    valid_count = 0
    business_file_count = snapshot["history_file_count"]
    matches: list[dict] = []
    skipped = {"audit": snapshot["excluded"]["audit"], "suspect": 0, "invalid": len(snapshot["invalid_files"])}
    warnings: list[str] = list(snapshot["warnings"])
    for item in snapshot["history"]:
        path = root / item["file"]
        record = item["record"]
        if not isinstance(record, dict):
            skipped["invalid"] += 1
            warnings.append(f"INVALID_RECORD:{path.name}")
            continue
        status = str(record.get("record_status") or "").upper()
        if status.startswith("SUSPECT"):
            skipped["suspect"] += 1
            continue
        record_question = record.get("question")
        timestamp = _parse_time(record.get("timestamp"))
        hexagram = record.get("hexagram")
        if (
            not isinstance(record_question, str)
            or not record_question.strip()
            or timestamp is None
            or not isinstance(hexagram, dict)
            or not isinstance(hexagram.get("name"), str)
        ):
            skipped["invalid"] += 1
            warnings.append(f"INVALID_RECORD:{path.name}")
            continue
        valid_count += 1
        age_seconds = (as_of - timestamp).total_seconds()
        if (
            0 <= age_seconds <= window_hours * 3600
            and normalize_question(record_question) == target
        ):
            matches.append(
                {
                    "file": path.name,
                    "question": record_question,
                    "timestamp": timestamp.isoformat(),
                    "age_seconds": int(age_seconds),
                    "hexagram_name": hexagram["name"],
                    "hexagram_symbol": hexagram.get("symbol"),
                    "interpretation_summary": record.get("interpretation_summary"),
                    "advice_summary": record.get("advice_summary"),
                }
            )

    matches.sort(key=lambda item: item["timestamp"], reverse=True)
    return {
        "status": "ok",
        "history_dir": str(root),
        "as_of": as_of.isoformat(),
        "window_hours": window_hours,
        **extracted,
        "question_normalized": target,
        "business_file_count": business_file_count,
        "valid_record_count": valid_count,
        "exact_match_count": len(matches),
        "exact_matches": matches,
        "skipped": skipped,
        "warnings": warnings,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history-dir", type=Path, required=True)
    input_group = parser.add_mutually_exclusive_group(required=True)
    input_group.add_argument(
        "--raw-user-message",
        help="Preserved user message; a declared invocation prefix is stripped deterministically",
    )
    input_group.add_argument(
        "--question",
        help="Backward-compatible alias; new callers should use --raw-user-message",
    )
    parser.add_argument("--window-hours", type=float, default=24.0)
    parser.add_argument("--now", help="ISO-8601 UTC/offset timestamp for deterministic tests")
    args = parser.parse_args()
    try:
        now = _parse_time(args.now) if args.now else None
        if args.now and now is None:
            raise ValueError("--now must be timezone-aware ISO-8601")
        result = inspect_history(
            args.history_dir,
            args.raw_user_message if args.raw_user_message is not None else args.question,
            now=now,
            window_hours=args.window_hours,
        )
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return 0 if result["status"] == "ok" else 2
    except (OSError, ValueError) as exc:
        json.dump(
            {"status": "error", "error": f"{type(exc).__name__}: {exc}"},
            sys.stdout,
            ensure_ascii=False,
        )
        sys.stdout.write("\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
