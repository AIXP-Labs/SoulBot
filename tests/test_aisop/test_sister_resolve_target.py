"""Pins for the sister creators' resolve_target two-layer transplant (doc 339).

Both variants (ainp: generalized --store-name, 3-arg; aisp: suffix variant,
2-arg) received the DEF-A058F2472894A2F3 fix pair: the POSIX lookbehind
excludes ~, and a nonexistent tier-1 candidate falls through to the tier-2
store exact-name search.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from tests.public_programs import public_program_path

AIAP_DIR = public_program_path("examples/simple/Soul_Agent/aiap")

VARIANTS = {
    "ainp": {
        "tool": AIAP_DIR / "soulbot_ainp_creator_evolution_aiap/tool_dirs/resolve_target.py",
        "store": "ainp_store",
        "pkg": "soulbot_demo_ainp",
        "args": lambda ws: (str(ws), "ainp_store"),
    },
    "aisp": {
        "tool": AIAP_DIR / "soulbot_aisp_creator_evolution_aiap/tool_dirs/resolve_target.py",
        "store": "aisp_store",
        "pkg": "soulbot_demo_aisp",
        "args": lambda ws: (str(ws),),
    },
}


def _load(tool: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, tool)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _workspace(tmp_path: Path, store: str, pkg: str) -> Path:
    d = tmp_path / store / pkg
    d.mkdir(parents=True)
    (d / "main.aisop.json").write_text("[]", encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_home_path_in_prose_is_not_an_operand(tmp_path, variant):
    v = VARIANTS[variant]
    rt = _load(v["tool"], f"sister_rt_{variant}_home")
    ws = _workspace(tmp_path, v["store"], v["pkg"])
    message = f"进化 {v['pkg']}：私钥落 ~/.soulbot/some_key.key（首签自动生成）"

    resolved, source = rt.extract_target_from_message(message, *v["args"](ws))

    assert source == "name_scan"
    assert resolved and resolved.endswith(v["pkg"])


@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_nonexistent_tier1_candidate_falls_through(tmp_path, variant):
    v = VARIANTS[variant]
    rt = _load(v["tool"], f"sister_rt_{variant}_fall")
    ws = _workspace(tmp_path, v["store"], v["pkg"])
    missing = tmp_path / "missing-target"
    assert missing.is_absolute() and not missing.exists()
    message = f"参考 {missing} 里的旧方案，进化 {v['pkg']}"

    resolved, source = rt.extract_target_from_message(message, *v["args"](ws))

    assert source == "name_scan"
    assert resolved and resolved.endswith(v["pkg"])


@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_all_tiers_failing_stays_abs_nonexistent(tmp_path, variant):
    v = VARIANTS[variant]
    rt = _load(v["tool"], f"sister_rt_{variant}_none")
    ws = _workspace(tmp_path, v["store"], v["pkg"])
    missing = tmp_path / "missing-target"
    assert missing.is_absolute() and not missing.exists()
    message = f"看看 {missing} 就好"

    resolved, source = rt.extract_target_from_message(message, *v["args"](ws))

    assert resolved is None
    assert source == "abs_nonexistent"


@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_write_index_targets_creates_context_and_names_the_creator(tmp_path, variant):
    # DEF-C369 + DEF-5630 port: absent pipeline_context is created, and
    # creator_directory names the tool's own package, never the target.
    v = VARIANTS[variant]
    rt = _load(v["tool"], f"sister_rt_{variant}_wit")
    index_path = tmp_path / "_index.json"
    index_path.write_text("{}", encoding="utf-8")

    rt.write_index_targets(str(index_path), {}, r"D:\some\target_dir")

    import json

    data = json.loads(index_path.read_text(encoding="utf-8"))
    pc = data["pipeline_context"]
    assert pc["target_aiap_dir"] == r"D:\some\target_dir"
    assert Path(pc["creator_directory"]).resolve() == v["tool"].parents[1].resolve()
