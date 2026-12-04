"""Shared Host contracts align without copying an example's instance contents."""
from __future__ import annotations

import ast
import json
from pathlib import Path

from soulbot.templates import scaffold_agent


ROOT = Path(__file__).resolve().parents[2]
BASIC = ROOT / "src/soulbot/templates/basic"
EXAMPLE = ROOT / "examples/simple/Soul_Agent"
EXACT_SHARED = (
    "agent.py",
    "prompt.aisp.aisop.json",
    "heartbeat.aisp.aisop.json",
    "aiap/aiap_list.py",
    "aisp/aisp_list.py",
    "aisp/_shared/README.md",
)


def test_shared_host_resources_and_scanners_match_the_reference_bytes():
    for relative in EXACT_SHARED:
        assert (BASIC / relative).read_bytes() == (EXAMPLE / relative).read_bytes(), relative


def test_python_export_and_common_aiap_guide_allow_only_semantic_eol_differences():
    def entry(folder: Path) -> ast.Module:
        return ast.parse((folder / "__init__.py").read_text(encoding="utf-8"))

    assert ast.dump(entry(BASIC), include_attributes=False) == ast.dump(entry(EXAMPLE), include_attributes=False)
    for folder in (BASIC, EXAMPLE):
        tree = entry(folder)
        assert any(isinstance(node, ast.ImportFrom) and node.level == 1 and node.module == "agent"
                   and [alias.name for alias in node.names] == ["root_agent"] for node in tree.body)
        exports = [node.value for node in tree.body if isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Name) and target.id == "__all__" for target in node.targets)]
        assert len(exports) == 1 and ast.literal_eval(exports[0]) == ["root_agent"]
    assert (BASIC / "aiap/README.md").read_text(encoding="utf-8") == (
        EXAMPLE / "aiap/README.md"
    ).read_text(encoding="utf-8")


def test_fresh_scaffold_keeps_shared_contracts_and_generated_public_defaults(tmp_path):
    fresh = scaffold_agent("ReferenceAligned124", "basic", tmp_path)
    for relative in ("__init__.py", *EXACT_SHARED, "aiap/README.md", "aisp/README.md"):
        assert (fresh / relative).read_bytes() == (BASIC / relative).read_bytes(), relative
    canonical = (ROOT / "src/soulbot/templates/default.env.example").read_bytes()
    assert canonical == (EXAMPLE / ".env.example").read_bytes()
    assert (fresh / ".env").read_bytes() == (fresh / ".env.example").read_bytes() == canonical
    for folder, version, items in (("aiap", "aiap_list_version", "packages"),
                                   ("aisp", "aisp_list_version", "skills")):
        assert json.loads((fresh / folder / f"{folder}_list.json").read_bytes()) == {version: "1.0", items: []}
        assert not list((fresh / folder).glob("*_" + folder))
    assert not (fresh / ".soulrun_cache").exists()
