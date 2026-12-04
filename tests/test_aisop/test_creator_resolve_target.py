"""Pins for the creator's resolve_target two-layer fix (DEF-A058F2472894A2F3).

doc 333: (1) the POSIX absolute-path regex must not misread ~/home paths in
requirement prose as explicit target operands; (2) a nonexistent tier-1
candidate has no terminal authority - the deterministic tier-2 aiap_store
exact-name search still runs, and NONEXISTENT_TARGET is the answer only when
no tier resolves.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

from tests.public_programs import public_program_path

TOOL = (
    public_program_path("examples/simple/Soul_Agent/aiap/soulbot_aiap_creator_evolution_aiap")
    / "tool_dirs/resolve_target.py"
)


def _load():
    spec = importlib.util.spec_from_file_location("creator_resolve_target", TOOL)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _workspace(tmp_path: Path) -> Path:
    store = tmp_path / "aiap_store" / "soulbot_demo_aiap"
    store.mkdir(parents=True)
    (store / "main.aisop.json").write_text("[]", encoding="utf-8")
    return tmp_path


def test_home_path_in_prose_is_not_an_operand(tmp_path):
    # cache/261 shape: the requirement names a key drop location under ~/ and
    # the bare package name; the home path must not shadow the name scan.
    rt = _load()
    ws = _workspace(tmp_path)
    message = "进化 soulbot_demo_aiap：签名私钥落 ~/.soulbot/stock_signing_ed25519.key（首签自动生成）"

    resolved, source = rt.extract_target_from_message(message, str(ws))

    assert source == "name_scan"
    assert resolved and resolved.endswith("soulbot_demo_aiap")


def test_nonexistent_tier1_candidate_falls_through_to_name_scan(tmp_path):
    rt = _load()
    ws = _workspace(tmp_path)
    missing = tmp_path / "missing-target"
    assert missing.is_absolute() and not missing.exists()
    message = f"参考 {missing} 里的旧方案，进化 soulbot_demo_aiap"

    resolved, source = rt.extract_target_from_message(message, str(ws))

    assert source == "name_scan"
    assert resolved and resolved.endswith("soulbot_demo_aiap")


def test_all_tiers_failing_stays_abs_nonexistent(tmp_path):
    rt = _load()
    ws = _workspace(tmp_path)
    missing = tmp_path / "missing-target"
    assert missing.is_absolute() and not missing.exists()
    message = f"看看 {missing} 就好"

    resolved, source = rt.extract_target_from_message(message, str(ws))

    assert resolved is None
    assert source == "abs_nonexistent"


def test_existing_absolute_dir_still_wins_tier1(tmp_path):
    rt = _load()
    ws = _workspace(tmp_path)
    explicit = tmp_path / "elsewhere" / "soulbot_other_aiap"
    explicit.mkdir(parents=True)
    (explicit / "main.aisop.json").write_text("[]", encoding="utf-8")
    message = f"进化 {explicit} 这个包"

    resolved, source = rt.extract_target_from_message(message, str(ws))

    assert source == "explicit_abs_path"
    assert Path(resolved) == explicit.resolve()
