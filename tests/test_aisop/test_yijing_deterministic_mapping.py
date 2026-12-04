from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tests.public_programs import public_program_path


ROOT = Path(__file__).resolve().parents[2]
REAL_PACKAGE = ROOT / "examples/simple/Soul_Agent/aiap/soulbot_yijing_divination_aiap"
PACKAGE = Path(os.environ['SOULBOT_STORAGE_STAGE']) / 'active' if os.environ.get('SOULBOT_STORAGE_STAGE') else public_program_path("examples/simple/Soul_Agent/aiap/soulbot_yijing_divination_aiap")
TOOL = PACKAGE / "tool_dirs/cast_hexagram.py"
HISTORY_RECORD = re.compile(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\.json")
KNOWN_BAD_HISTORY = {
    "2026-08-13_16-42-56.json": "2026-08-13T20:42:56+00:00",
    "2026-08-13_22-41-06.json": "2026-08-14T02:41:06.875547+00:00",
}


def load_tool():
    spec = importlib.util.spec_from_file_location("yijing_cast_hexagram", TOOL)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cast = load_tool()


def test_complete_king_wen_table_is_bijective() -> None:
    assert len(cast.HEXAGRAM_SPECS) == 64
    assert len(cast.HEXAGRAMS) == 64
    assert {item["number"] for item in cast.HEXAGRAMS.values()} == set(range(1, 65))
    assert len({item["symbol"] for item in cast.HEXAGRAMS.values()}) == 64


def test_all_trigram_bits_use_bottom_to_top_order() -> None:
    expected = {
        (1, 1, 1): "乾",
        (1, 1, 0): "兑",
        (1, 0, 1): "离",
        (1, 0, 0): "震",
        (0, 1, 1): "巽",
        (0, 1, 0): "坎",
        (0, 0, 1): "艮",
        (0, 0, 0): "坤",
    }
    assert {bits: value["name"] for bits, value in cast.TRIGRAMS.items()} == expected


def test_dun_fixture_and_derived_hexagrams_are_deterministic() -> None:
    result = cast.from_lines([0, 0, 1, 1, 1, 1])
    assert result["primary_hexagram"]["number"] == 33
    assert result["primary_hexagram"]["name"] == "天山遁"
    assert result["primary_hexagram"]["lower_trigram"]["name"] == "艮"
    assert result["reverse_hexagram"]["number"] == 34
    assert result["mutual_hexagram"]["number"] == 44
    assert result["inverse_hexagram"]["number"] == 19
    assert result["changed_hexagram"] == result["primary_hexagram"]


def test_worked_pairs_distinguish_zhen_gen_xun_and_dui() -> None:
    fixtures = {
        (1, 1, 1, 1, 0, 0): (34, "雷天大壮"),
        (1, 1, 0, 0, 1, 1): (61, "风泽中孚"),
        (1, 1, 0, 1, 0, 0): (54, "雷泽归妹"),
        (0, 0, 1, 0, 1, 1): (53, "风山渐"),
    }
    for lines, expected in fixtures.items():
        primary = cast.from_lines(lines)["primary_hexagram"]
        assert (primary["number"], primary["name"]) == expected


def test_seeded_cast_is_reproducible_and_identified() -> None:
    first = cast.cast(seed=20260814)
    second = cast.cast(seed=20260814)
    assert first == second
    assert first["primary_hexagram"]["number"] in range(1, 65)
    assert first["changed_hexagram"]["number"] in range(1, 65)


def test_cli_accepts_fixed_lines_without_casting() -> None:
    completed = subprocess.run(
        [sys.executable, "-X", "utf8", str(TOOL), "--lines", "0", "0", "1", "1", "1", "1"],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    result = json.loads(completed.stdout)
    assert result["method"] == "provided_lines"
    assert result["rng"] == "not_applicable"
    assert result["primary_hexagram"]["name"] == "天山遁"


def test_aisop_uses_tool_identity_and_contains_no_reversed_table() -> None:
    text = (PACKAGE / "main.aisop.json").read_text(encoding="utf-8")
    assert "震☳=001" not in text
    assert "巽☴=110" not in text
    assert "艮☶=100" not in text
    assert "兑☱=011" not in text
    assert "--lines L1 L2 L3 L4 L5 L6" in text
    assert "工具内完整 King Wen 表是卦名、卦序" in text


def _episode_time(value: object) -> datetime:
    assert isinstance(value, str), "EPISODE_TIME_INVALID"
    try:
        result = datetime.fromisoformat(value)
    except ValueError as exc:
        raise AssertionError("EPISODE_TIME_INVALID") from exc
    assert result.tzinfo is not None, "EPISODE_TIME_INVALID"
    # History filenames have second resolution; memory may retain subseconds.
    return result.astimezone(timezone.utc).replace(microsecond=0)


def _memory_episodes(memory: object) -> list:
    """The episode window of a memory file. Two on-disk shapes exist: the v1.20-v1.22 envelope {recent_episodes | episodes: [...]}
    and, since save_record.py took over the write (v1.23.0), the bare array that tool writes (doc 165)."""
    if isinstance(memory, list):
        return memory
    assert isinstance(memory, dict), "MEMORY_ENVELOPE_INVALID"
    keys = [key for key in ("recent_episodes", "episodes") if key in memory]
    assert len(keys) == 1, "MEMORY_EPISODE_KEY_AMBIGUOUS_OR_MISSING"
    episodes = memory[keys[0]]
    assert isinstance(episodes, list), "MEMORY_EPISODES_NOT_ARRAY"
    return episodes


def _assert_memory_quarantine(memory: object) -> None:
    """Validate evidence that is present, not a permanent live-window count."""
    episodes = _memory_episodes(memory)
    bad_times = {_episode_time(value) for value in KNOWN_BAD_HISTORY.values()}
    for episode in episodes:
        assert isinstance(episode, dict), "MEMORY_EPISODE_NOT_OBJECT"
        timestamp = _episode_time(episode.get("date"))
        for field in ("hexagram_name", "topic_keyword", "advice_gist"):
            assert isinstance(episode.get(field), str) and episode[field].strip(), (
                f"MEMORY_EPISODE_FIELD_INVALID:{field}"
            )
        if timestamp in bad_times:
            assert episode.get("record_status") == "SUSPECT_MAPPING_V1", (
                "KNOWN_BAD_EPISODE_NOT_QUARANTINED"
            )
            assert isinstance(episode.get("suspect_reason"), str) and (
                episode["suspect_reason"].strip()
            ), "KNOWN_BAD_EPISODE_REASON_MISSING"


def _memory_fixture(key: str, *, include_suspects: bool) -> dict:
    episodes = [
        {
            "date": "2026-09-02T12:00:00+00:00",
            "hexagram_name": "synthetic current result",
            "topic_keyword": "test topic",
            "advice_gist": "test summary",
        }
    ]
    if include_suspects:
        for timestamp in KNOWN_BAD_HISTORY.values():
            episodes.append({
                "date": timestamp,
                "hexagram_name": "synthetic quarantined result",
                "topic_keyword": "test topic",
                "advice_gist": "test summary",
                "record_status": "SUSPECT_MAPPING_V1",
                "suspect_reason": "Synthetic fixture for known-bad evidence retention.",
            })
    return {key: episodes}


def _check_known_bad_history(history: Path) -> tuple[list[str], list[str]]:
    """A known-bad record stays quarantined for as long as it exists. It may leave only the way every record leaves - through the
    declared rolling window (save_record.py: 100 records / 365 days, oldest timestamp first): every retained record is then newer
    than it. Returns (checked, purged). The history is live data; a record name is not a permanent fixture (doc 165)."""
    retained = []
    for path in sorted(history.iterdir()):
        if HISTORY_RECORD.fullmatch(path.name):
            retained.append((path.name, _episode_time(json.loads(path.read_text(encoding="utf-8"))["timestamp"])))
    checked, purged = [], []
    for name, timestamp in KNOWN_BAD_HISTORY.items():
        path = history / name
        if not path.exists():
            not_newer = [other for other, stamp in retained if stamp <= _episode_time(timestamp)]
            assert not not_newer, f"KNOWN_BAD_RECORD_REMOVED_OUT_OF_ORDER:{name}:older records retained {not_newer[:3]}"
            purged.append(name)
            continue
        record = json.loads(path.read_text(encoding="utf-8"))
        assert record["record_status"] == "SUSPECT_MAPPING_V1", f"KNOWN_BAD_RECORD_NOT_QUARANTINED:{name}"
        assert "do not use" in record["suspect_reason"], f"KNOWN_BAD_RECORD_REASON_MISSING:{name}"
        assert _episode_time(record["timestamp"]) == _episode_time(timestamp), f"KNOWN_BAD_RECORD_TIME_CHANGED:{name}"
        checked.append(name)
    return checked, purged


def _history_fixture(root: Path, *, keep_bad: tuple[str, ...], extra: dict[str, str], rehabilitate: str | None = None) -> Path:
    history = root / "yijing_history"
    history.mkdir(parents=True)
    (history / ".audit_log.json").write_text("[]", encoding="utf-8")
    for name in keep_bad:
        record = {"timestamp": KNOWN_BAD_HISTORY[name], "record_status": "SUSPECT_MAPPING_V1",
                  "suspect_reason": "Synthetic fixture: reversed mapping, do not use."}
        if name == rehabilitate:
            record["record_status"] = "PASS"
        (history / name).write_text(json.dumps(record), encoding="utf-8")
    for name, timestamp in extra.items():
        (history / name).write_text(json.dumps({"timestamp": timestamp}), encoding="utf-8")
    return history


def test_known_bad_history_records_remain_quarantined() -> None:
    if not (REAL_PACKAGE / "yijing_history").is_dir():
        pytest.skip("No deployed history directory in this source checkout; no historical-data assertion made")
    checked, purged = _check_known_bad_history(REAL_PACKAGE / "yijing_history")
    if not checked:
        pytest.skip(f"every known-bad history record left the declared rolling window: {purged}")


def test_a_known_bad_record_may_leave_only_through_the_rolling_window(tmp_path: Path) -> None:
    first, second = KNOWN_BAD_HISTORY
    newer = {"2026-09-01_08-00-00.json": "2026-09-01T12:00:00+00:00"}
    history = _history_fixture(tmp_path / "a", keep_bad=(second,), extra=newer)
    assert _check_known_bad_history(history) == ([second], [first])
    assert _check_known_bad_history(_history_fixture(tmp_path / "b", keep_bad=(), extra=newer)) == ([], [first, second])
    older = {"2026-08-01_08-00-00.json": "2026-08-01T12:00:00+00:00"}   # an older record survived: the bad one was removed selectively
    with pytest.raises(AssertionError, match="REMOVED_OUT_OF_ORDER"):
        _check_known_bad_history(_history_fixture(tmp_path / "c", keep_bad=(second,), extra=older))
    with pytest.raises(AssertionError, match="NOT_QUARANTINED"):
        _check_known_bad_history(_history_fixture(tmp_path / "d", keep_bad=(first, second), extra=newer, rehabilitate=first))


def _memory_file_fixture(root: Path, shape: str) -> Path:
    memory = _memory_fixture("recent_episodes" if shape == "bare_array" else shape,
                             include_suspects=True)
    if shape == "bare_array":
        memory = memory["recent_episodes"]
    path = root / "program/yijing_memory/recent_episodes.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(memory, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.mark.parametrize("shape", ["bare_array", "recent_episodes", "episodes"])
def test_present_memory_does_not_rehabilitate_known_bad_records(tmp_path: Path, shape: str) -> None:
    path = _memory_file_fixture(tmp_path, shape)
    before = path.read_bytes()
    memory = json.loads(before)
    _assert_memory_quarantine(memory)
    assert path.read_bytes() == before
    assert len([episode for episode in _memory_episodes(memory)
                if episode.get("record_status") == "SUSPECT_MAPPING_V1"]) == len(KNOWN_BAD_HISTORY)


@pytest.mark.parametrize("shape", ["bare_array", "recent_episodes", "episodes"])
@pytest.mark.parametrize("field,value,error", [
    ("record_status", None, "NOT_QUARANTINED"),
    ("record_status", "PASS", "NOT_QUARANTINED"),
    ("suspect_reason", None, "REASON_MISSING"),
    ("suspect_reason", "", "REASON_MISSING"),
])
def test_present_memory_file_rejects_rehabilitated_or_erased_evidence(
    tmp_path: Path, shape: str, field: str, value: object, error: str
) -> None:
    path = _memory_file_fixture(tmp_path, shape)
    memory = json.loads(path.read_text(encoding="utf-8"))
    suspect = _memory_episodes(memory)[1]
    if value is None:
        suspect.pop(field)
    else:
        suspect[field] = value
    path.write_text(json.dumps(memory, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(AssertionError, match=error):
        _assert_memory_quarantine(json.loads(path.read_text(encoding="utf-8")))


def test_fresh_writer_memory_carries_the_declared_machine_readable_ai_flags(tmp_path: Path) -> None:
    program = tmp_path / "program"
    program.mkdir()
    payload = program / "_tmp_record_memory_flags.json"
    payload.write_text(json.dumps({
        "question": "Synthetic memory provenance check",
        "hexagram": {"name": "雷地豫", "symbol": "䷏", "upper": "震☳雷", "lower": "坤☷地"},
        "changed_hexagram": None, "changing_lines": [],
        "interpretation_summary": "Synthetic interpretation",
        "five_hexagram_synthesis": "Synthetic synthesis",
        "advice_summary": "Synthetic advice",
        "topic_keyword": "test topic", "advice_gist": "test summary",
    }, ensure_ascii=False), encoding="utf-8")
    completed = subprocess.run([
        sys.executable, "-X", "utf8", str(PACKAGE / "tool_dirs/save_record.py"),
        "--payload-file", str(payload), "--program-dir", str(program),
        "--now", "2026-09-02T12:00:00+00:00",
    ], capture_output=True, text=True, encoding="utf-8")
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["memory"]["written"] is True
    memory = json.loads((program / "yijing_memory/recent_episodes.json").read_text(encoding="utf-8"))
    assert isinstance(memory, list) and len(memory) == 1
    flags = {"ai_generated": True, "ai_provider": "soulbot"}
    carriers = [memory] if isinstance(memory, dict) else list(memory)
    assert carriers and all(isinstance(c, dict) and all(c.get(k) == v for k, v in flags.items()) for c in carriers)


@pytest.mark.parametrize("include_suspects", [False, True])
def test_memory_quarantine_reads_the_bare_array_the_package_tool_writes(include_suspects: bool) -> None:
    episodes = _memory_fixture("recent_episodes", include_suspects=include_suspects)["recent_episodes"]
    before = deepcopy(episodes)
    _assert_memory_quarantine(episodes)
    assert episodes == before
    _assert_memory_quarantine([])   # an empty window is what the tool starts from
    episodes[0]["date"] = KNOWN_BAD_HISTORY["2026-08-13_22-41-06.json"]
    with pytest.raises(AssertionError, match="NOT_QUARANTINED"):
        _assert_memory_quarantine(episodes)


@pytest.mark.parametrize("key", ["recent_episodes", "episodes"])
@pytest.mark.parametrize("include_suspects", [False, True])
def test_memory_quarantine_accepts_new_and_legacy_windows_without_mutation(
    key: str, include_suspects: bool
) -> None:
    memory = _memory_fixture(key, include_suspects=include_suspects)
    before = deepcopy(memory)
    _assert_memory_quarantine(memory)
    assert memory == before
    suspects = [item for item in memory[key] if item.get("record_status") == "SUSPECT_MAPPING_V1"]
    assert len(suspects) == (2 if include_suspects else 0)


@pytest.mark.parametrize("key", ["recent_episodes", "episodes"])
def test_explicit_empty_memory_is_not_required_to_resurrect_old_records(key: str) -> None:
    _assert_memory_quarantine({key: []})


@pytest.mark.parametrize("key", ["recent_episodes", "episodes"])
@pytest.mark.parametrize("field,value,error", [
    ("record_status", None, "NOT_QUARANTINED"),
    ("record_status", "PASS", "NOT_QUARANTINED"),
    ("suspect_reason", None, "REASON_MISSING"),
    ("suspect_reason", "", "REASON_MISSING"),
])
def test_memory_quarantine_rejects_missing_or_replaced_evidence(
    key: str, field: str, value: object, error: str
) -> None:
    memory = _memory_fixture(key, include_suspects=True)
    if value is None:
        memory[key][1].pop(field)
    else:
        memory[key][1][field] = value
    with pytest.raises(AssertionError, match=error):
        _assert_memory_quarantine(memory)


@pytest.mark.parametrize("timestamp", [
    "2026-08-13T22:41:06-04:00",
    "2026-08-14T02:41:06.875547Z",
])
def test_memory_quarantine_cannot_be_evaded_by_timezone_or_precision(timestamp: str) -> None:
    memory = _memory_fixture("recent_episodes", include_suspects=False)
    memory["recent_episodes"][0]["date"] = timestamp
    with pytest.raises(AssertionError, match="NOT_QUARANTINED"):
        _assert_memory_quarantine(memory)


@pytest.mark.parametrize("memory", [
    None, [None], "text", {}, {"unknown": []}, {"recent_episodes": [], "episodes": []},   # a bare [] is the tool's empty window (doc 165)
    {"recent_episodes": None}, {"episodes": {}}, {"episodes": [None]},
])
def test_malformed_memory_is_not_silently_treated_as_an_empty_window(memory: object) -> None:
    with pytest.raises(AssertionError, match="MEMORY_"):
        _assert_memory_quarantine(memory)


@pytest.mark.parametrize("timestamp", [None, "invalid", "2026-09-02", "2026-09-02T12:00:00"])
def test_memory_without_an_unambiguous_time_is_rejected(timestamp: object) -> None:
    memory = _memory_fixture("recent_episodes", include_suspects=False)
    memory["recent_episodes"][0]["date"] = timestamp
    with pytest.raises(AssertionError, match="EPISODE_TIME_INVALID"):
        _assert_memory_quarantine(memory)


@pytest.mark.parametrize("package", [
    Path(os.environ["SOULBOT_STORAGE_STAGE"]) / mode
    if os.environ.get("SOULBOT_STORAGE_STAGE") else path
    for mode, path in (
        ("active", PACKAGE),
        ("stock", ROOT / "examples/simple/aiap_store/soulbot_yijing_divination_aiap"),
    )
], ids=("active", "stock"))
def test_memory_test_boundary_matches_declared_rolling_and_user_clear_contract(package) -> None:
    main = json.loads((package / "main.aisop.json").read_text(encoding="utf-8"))
    functions = main[1]["content"]["functions"]
    write = functions["SaveRecord"]["step3"]
    assert "recent_episodes" in write and "100" in write and "365" in write
    # Retention is declared once in the shared contract; the step delegates
    # execution to the same writer transaction rather than repeating its prose.
    shared = main[0]["content"]["shared_constraints"]
    assert "lazy purge" in shared["memory_scopes"]
    assert "同一次工具事务" in write
    # The actual parser must recognize a required, separate confirmation node.
    # A textual mention embedded in ViewHistory was advisory and could be skipped.
    from soulrun import host
    from tests.test_aisop.test_inline_publication import installed_engine_namespace

    with installed_engine_namespace():
        parser = host.engine("lib.aisop_parse")
        read = parser.describe_function("ViewHistory", functions["ViewHistory"])
        confirm = parser.describe_function("ConfirmClearHistory", functions["ConfirmClearHistory"])
    assert read["gate_sources"] == []
    assert confirm["gate_sources"] == [{
        "source": "sys_io_call", "kind": "confirm", "required": True, "step": "step2",
        "prompt_text": "确定要清空所有占卜记录及已启用的情景记忆吗？此操作不可恢复。",
    }]
    assert functions["ConfirmClearHistory"]["on_error"] == {"confirm_rejected": "RecordClearDecision"}
    assert "memory_enabled" in functions["ConfirmClearHistory"]["output"]
    for node in ("ApplyClearHistory", "RecordClearDecision"):
        invocation = functions[node]["step2"].split("。", 1)[0]
        assert "tool_dirs/clear_history.py" in invocation
        assert all(flag in invocation for flag in (
            "--agents-dir", "--cache-dir", "--session-id", "--trace-id", "--question-id", "--memory-enabled",
        ))
        assert "--clear-history" not in invocation and "--confirmation-response" not in invocation
