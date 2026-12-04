from __future__ import annotations

import copy
from pathlib import Path

import pytest

from tests.test_aisop.test_execute_engine_defect_triage import (
    candidate,
    contracts,
    critical_hard_fail,
    critical_menu,
    gate,
    read_index,
    update,
    write_index,
)


CONTROL_CODE = "DEFECT_AFFECTED_FILE_CONTROL_CHAR"
CONTROL_CHARS = [
    pytest.param(chr(code), id=f"U+{code:04X}")
    for code in (*range(0x20), 0x7F)
]
WRITERS = ("record", "pause", "hard_fail")


def persist(cache: Path, writer: str, affected_files: list[str]) -> dict:
    if writer == "pause":
        payload = critical_menu()
        payload["defect"]["affected_files"] = affected_files
        return gate.pause_with_choice(cache, payload)
    if writer == "hard_fail":
        payload = critical_hard_fail()
        payload["affected_files"] = affected_files
        return gate.hard_fail_defect(cache, payload)
    assert writer == "record"
    payload = candidate()
    payload["affected_files"] = affected_files
    return update.persist_defect_event(cache, payload)


@pytest.mark.parametrize("char", CONTROL_CHARS)
@pytest.mark.parametrize(
    "pattern", ["{}file.py", "bad{}file.py", "file.py{}", "{}"],
    ids=["leading", "embedded", "trailing", "only"],
)
def test_candidate_rejects_c0_and_del_without_sanitizing(char: str, pattern: str) -> None:
    value = candidate()
    value["affected_files"] = ["valid.py", pattern.format(char)]
    before = copy.deepcopy(value)

    errors = contracts.defect_candidate_errors(value)

    assert any(
        error.startswith(CONTROL_CODE + ":") and "affected_files[1]" in error
        for error in errors
    )
    assert all(char not in error for error in errors)
    assert value == before


@pytest.mark.parametrize("char", CONTROL_CHARS)
@pytest.mark.parametrize("existing", [False, True], ids=["new-ledger", "existing-ledger"])
def test_append_rejects_controls_before_mutating_ledgers(char: str, existing: bool) -> None:
    index = {"pipeline_state": "RUNNING"}
    if existing:
        contracts.append_defect_discovery(
            index, candidate("critical"), provenance_owner="human_intent_gate"
        )
    before = copy.deepcopy(index)
    value = candidate()
    value["affected_files"] = [f"bad{char}file.py"]

    with pytest.raises(ValueError, match=CONTROL_CODE):
        contracts.append_defect_discovery(index, value, provenance_owner="agent_update_index")

    assert index == before
    assert contracts.defect_register_errors(index) == []
    assert contracts.sovereignty_log_errors(index) == []


@pytest.mark.parametrize("char", CONTROL_CHARS)
@pytest.mark.parametrize("writer", WRITERS)
def test_writers_reject_controls_without_changing_cache_bytes(
    tmp_path: Path, char: str, writer: str,
) -> None:
    cache = write_index(tmp_path)
    assert update.persist_defect_event(cache, candidate())["status"] == "ok"
    index_path = cache / "_index.json"
    before = index_path.read_bytes()

    result = persist(cache, writer, ["valid.py", f"bad{char}file.py"])

    assert result["status"] == "error"
    assert any(error.startswith(CONTROL_CODE + ":") for error in result["errors"])
    assert index_path.read_bytes() == before


@pytest.mark.parametrize("writer", WRITERS)
def test_writers_preserve_windows_posix_and_unicode_paths(tmp_path: Path, writer: str) -> None:
    cache = write_index(tmp_path)
    missing = tmp_path / "missing" / "\u7f3a\u5931\u6587\u4ef6.py"
    assert not missing.exists()
    paths = [
        "relative/file.py",
        "./folder with spaces/file.py",
        "../missing/file.py",
        "/var/tmp/missing/file.py",
        r"C:\newworkspace\SoulBot\agent.py",
        "D:/newworkspace/SoulBot/missing.py",
        r"\\server\share\folder with spaces\missing.py",
        r"\\?\C:\newworkspace\missing.py",
        r"\\?\UNC\server\share\missing.py",
        "\u76ee\u5f55/\u6587\u4ef6.py",
        "caf\u00e9/cafe\u0301-\U0001f4c4.txt",
        "space and ~tilde.txt",
        str(missing),
    ]

    result = persist(cache, writer, paths)
    stored = read_index(cache)

    assert result["status"] == "ok", result
    event = stored["defect_register"][0]
    assert event["affected_files"] == paths
    assert event["severity"] == ("medium" if writer == "record" else "critical")
    assert contracts.defect_register_errors(stored) == []
    assert contracts.sovereignty_log_errors(stored) == []
    assert not missing.exists()


@pytest.mark.parametrize("writer", WRITERS)
def test_empty_affected_files_remains_allowed(tmp_path: Path, writer: str) -> None:
    cache = write_index(tmp_path)

    result = persist(cache, writer, [])

    assert result["status"] == "ok", result
    assert read_index(cache)["defect_register"][0]["affected_files"] == []


@pytest.mark.parametrize("affected_files", [None, "file.py", [None], [123], [""], [" "]])
def test_existing_list_shape_validation_remains_intact(affected_files: object) -> None:
    value = candidate()
    value["affected_files"] = affected_files

    errors = contracts.defect_candidate_errors(value)

    assert "affected_files must be a string list" in errors
    assert not any(error.startswith(CONTROL_CODE) for error in errors)
