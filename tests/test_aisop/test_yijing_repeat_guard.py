from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from tests.public_programs import public_program_path


ROOT = Path(__file__).resolve().parents[2]
PACKAGE = public_program_path("examples/simple/Soul_Agent/aiap/soulbot_yijing_divination_aiap")
if os.environ.get('SOULBOT_STORAGE_STAGE'):
    PACKAGE = Path(os.environ['SOULBOT_STORAGE_STAGE']) / 'active'
TOOL = Path(os.environ['SOULBOT_STORAGE_STAGE']) / 'active/tool_dirs/repeat_guard.py' \
    if os.environ.get('SOULBOT_STORAGE_STAGE') else PACKAGE / 'tool_dirs/repeat_guard.py'


def load_tool():
    spec = importlib.util.spec_from_file_location("yijing_repeat_guard", TOOL)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


repeat_guard = load_tool()


def write_record(
    root: Path,
    name: str,
    *,
    question: str,
    timestamp: str,
    status: str | None = None,
) -> None:
    value = {
        "question": question,
        "timestamp": timestamp,
        "hexagram": {"name": name, "symbol": "䷀"},
        "interpretation_summary": f"{name} interpretation",
        "advice_summary": f"{name} advice",
    }
    if status is not None:
        value["record_status"] = status
    (root / f"{name}.json").write_text(
        json.dumps(value, ensure_ascii=False), encoding="utf-8"
    )


def test_repeat_guard_returns_all_exact_matches_newest_first(tmp_path: Path) -> None:
    question = "这个月能否完成 engine 开发和发布？"
    write_record(
        tmp_path,
        "old",
        question=question,
        timestamp="2026-08-31T12:24:00-04:00",
    )
    write_record(
        tmp_path,
        "new",
        question="这个月能否完成 engine 开发和发布?",
        timestamp="2026-08-31T20:57:44-04:00",
    )
    write_record(
        tmp_path,
        "other",
        question="另一个问题",
        timestamp="2026-08-31T21:00:00-04:00",
    )

    result = repeat_guard.inspect_history(
        tmp_path,
        question,
        now=datetime(2026, 9, 1, 5, 0, tzinfo=timezone.utc),
    )

    assert result["valid_record_count"] == 3
    assert result["business_file_count"] == 3
    assert result["exact_match_count"] == 2
    assert [item["hexagram_name"] for item in result["exact_matches"]] == [
        "new",
        "old",
    ]


def test_declared_invocation_prefixes_resolve_to_one_authoritative_question() -> None:
    expected = "这个月能否完成 engine 开发和发布？"
    values = (
        expected,
        f"请用易经占卜：{expected}",
        f"请使用易经占卜:{expected}",
        f"易经占卜： {expected}",
    )

    extracted = [repeat_guard.extract_divination_question(value) for value in values]

    assert {item["divination_question"] for item in extracted} == {expected}
    assert extracted[0]["prefix_stripped"] is False
    assert all(item["prefix_stripped"] for item in extracted[1:])


def test_repeat_guard_matches_prefixed_request_to_plain_history(tmp_path: Path) -> None:
    question = "这个月能否完成 engine 开发和发布？"
    write_record(
        tmp_path,
        "plain",
        question=question,
        timestamp="2026-08-31T23:30:00+00:00",
    )

    result = repeat_guard.inspect_history(
        tmp_path,
        f"请用易经占卜：{question}",
        now=datetime(2026, 9, 1, 0, 0, tzinfo=timezone.utc),
    )

    assert result["raw_user_message"].startswith("请用易经占卜")
    assert result["divination_question"] == question
    assert result["exact_match_count"] == 1


def test_extractor_does_not_strip_unlisted_colon_text() -> None:
    value = "项目主题：这个月能否完成 engine 开发和发布？"
    result = repeat_guard.extract_divination_question(value)

    assert result["divination_question"] == value
    assert result["prefix_stripped"] is False


def test_repeat_guard_excludes_audit_suspect_invalid_and_expired(tmp_path: Path) -> None:
    question = "same"
    write_record(
        tmp_path,
        "valid",
        question=question,
        timestamp="2026-08-31T23:30:00+00:00",
    )
    write_record(
        tmp_path,
        "suspect",
        question=question,
        timestamp="2026-08-31T23:40:00+00:00",
        status="SUSPECT_MAPPING_V1",
    )
    write_record(
        tmp_path,
        "expired",
        question=question,
        timestamp="2026-08-30T20:00:00+00:00",
    )
    (tmp_path / ".audit_log.json").write_text("[]", encoding="utf-8")
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")

    result = repeat_guard.inspect_history(
        tmp_path,
        question,
        now=datetime(2026, 9, 1, 0, 0, tzinfo=timezone.utc),
    )

    assert result["valid_record_count"] == 2
    assert result["business_file_count"] == 4
    assert result["exact_match_count"] == 1
    assert result["skipped"] == {"audit": 1, "suspect": 1, "invalid": 1}


def test_repeat_guard_cli_is_deterministic_and_read_only(tmp_path: Path) -> None:
    write_record(
        tmp_path,
        "one",
        question="same",
        timestamp="2026-08-31T23:30:00+00:00",
    )
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    completed = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            str(TOOL),
            "--history-dir",
            str(tmp_path),
            "--question",
            "same",
            "--now",
            "2026-09-01T00:00:00+00:00",
        ],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    result = json.loads(completed.stdout)

    assert result["exact_match_count"] == 1
    assert before == {path.name: path.read_bytes() for path in tmp_path.iterdir()
                      if path.name != '.save_record.lock'}
    coordination = tmp_path / '.save_record.lock'
    assert not coordination.exists() or coordination.read_bytes() == b'\0'


def test_both_known_bad_statuses_are_retained_but_never_used_for_repeat_counts(
    tmp_path: Path,
) -> None:
    for name, timestamp in (
        ("legacy_one", "2026-08-31T21:00:00+00:00"),
        ("legacy_two", "2026-08-31T22:00:00+00:00"),
    ):
        write_record(tmp_path, name, question="same", timestamp=timestamp,
                     status="SUSPECT_MAPPING_V1")
    write_record(tmp_path, "current", question="same", timestamp="2026-08-31T23:00:00+00:00")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}

    result = repeat_guard.inspect_history(
        tmp_path, "same", now=datetime(2026, 9, 1, 0, 0, tzinfo=timezone.utc)
    )

    assert result["business_file_count"] == 3
    assert result["skipped"] == {"audit": 0, "suspect": 2, "invalid": 0}
    assert result["valid_record_count"] == result["exact_match_count"] == 1
    assert [item["file"] for item in result["exact_matches"]] == ["current.json"]
    assert before == {path.name: path.read_bytes() for path in tmp_path.iterdir()
                      if path.name != '.save_record.lock'}
    coordination = tmp_path / '.save_record.lock'
    assert not coordination.exists() or coordination.read_bytes() == b'\0'


def test_main_contract_requires_deterministic_multi_match_inventory() -> None:
    main = json.loads((PACKAGE / "main.aisop.json").read_text(encoding="utf-8"))
    contract = main[1]["content"]["functions"]["CastHexagram"][
        "repeat_guard_authority"
    ]
    assert "repeat_guard.py" in contract
    assert "MUST list every exact match" in contract
    assert "MUST NOT truncate a multi-match result" in contract
    assert "--raw-user-message" in contract
    assert "divination_question" in contract

    start = main[1]["content"]["functions"]["Start"]
    cast = main[1]["content"]["functions"]["CastHexagram"]
    save = main[1]["content"]["functions"]["SaveRecord"]
    assert "raw_user_message" in start["output"]
    assert "divination_question" in cast["output"]
    assert "SaveRecord.question MUST equal" in save["question_authority"]
