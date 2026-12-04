"""NEXT-NODE PLAN must be a concise projection of the selected flow."""

from __future__ import annotations

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
TEMPLATE = ROOT / "src/soulbot/templates/basic/soulrun_aiap"


def _load(root: Path, name: str):
    return json.loads((root / name).read_text(encoding="utf-8"))


def _program_step(root: Path, name: str, step: str) -> str:
    payload = _load(root, name)
    return payload[1]["content"]["functions"]["programExec"][step]


def test_plan_contract_uses_only_selected_flow_and_node_declaration() -> None:
    contract = _load(RUNTIME, "render_contract.json")["business_next_node_plan"]
    serialized = contract["serialized_event_template"]
    source = contract["source"]

    assert "selected Mermaid/JSON flow" in serialized
    assert "selected Mermaid/JSON flow" in source
    assert "node declaration" in source
    assert "no pre-analysis" in source
    assert "recommendations" in source
    assert "predicted result" in source
    assert contract["line_count"] == 9
    assert contract["lines"][3].startswith("User_Language=")
    assert contract["lines"][4].startswith("Thought_Output_MUST_USE=")
    assert contract["lines"][-1] == "Align Axiom 0: Human Sovereignty and Wellbeing"


def test_router_plan_uses_the_same_language_and_axiom_lines() -> None:
    contract = _load(RUNTIME, "render_contract.json")["engine_self"]
    plan = contract["router_next_node_plan"]

    assert plan["line_count"] == 9
    assert plan["lines"][3].startswith("User_Language=")
    assert plan["lines"][4].startswith("Thought_Output_MUST_USE=")
    assert plan["lines"][-1] == "Align Axiom 0: Human Sovereignty and Wellbeing"


def test_normal_and_node_modes_forbid_plan_stage_analysis() -> None:
    for module in ("normal_engine.aisop.json", "node_engine.aisop.json"):
        step = _program_step(RUNTIME, module, "step3")
        assert "PLAN CONTENT" in step
        assert "selected Mermaid/JSON flow" in step
        assert "no pre-analysis" in step
        assert "Execute AISOP only after the PLAN" in step
        assert "nine-line" in step
        assert "⚙ RESUME ENTRY" in step


def test_resume_entry_is_fast_and_bypasses_fresh_work() -> None:
    main = _load(RUNTIME, "main.aisop.json")
    resume = main[1]["content"]["functions"]["resumeExec"]

    assert resume["step1"].startswith("Reuse the entry precheck resume_projection;")
    assert "validate authority, emit ⚙ RESUME ENTRY once" in resume["step1"]
    for forbidden in ("Router", "registry scan", "dry-run", "dispatch rebuild"):
        assert forbidden in resume["step1"]
    assert "Immediately execute the first remaining AISOP action" in resume["step2"]


def test_plan_contract_runtime_and_template_are_byte_identical() -> None:
    for module in (
        "normal_engine.aisop.json",
        "node_engine.aisop.json",
        "render_contract.json",
    ):
        assert (RUNTIME / module).read_bytes() == (TEMPLATE / module).read_bytes()
