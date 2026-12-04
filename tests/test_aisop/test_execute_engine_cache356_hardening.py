"""Regression coverage for cache/352-356 Web findings."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[2] / "examples/simple/Soul_Agent/soulrun_aiap"
sys.path.insert(0, str(ENGINE / "python_tools"))

import public_delivery_observer as observer  # noqa: E402
from tests.test_aisop.test_execute_engine_observer_v6213 import (  # noqa: E402
    menu,
    pause_text,
    pending_index,
    persisted,
)
from tests.test_aisop.test_execute_engine_outer_jit import (  # noqa: E402
    _internal_step,
    _prepare_private_subflow_parent,
    load_tool,
)
from tests.test_aisop.test_execute_engine_human_output_v5 import block  # noqa: E402

VERSION = "6.21.11"


def test_substep_writer_returns_verbatim_evidence_anchored_public_block(tmp_path: Path) -> None:
    writer = load_tool("v62111_receipt_writer", "agent_write_node_cache.py")
    _prepare_private_subflow_parent(tmp_path)
    result = writer.write_sub_node_step(
        tmp_path,
        ["Parent"],
        _internal_step(
            "analysis.SynthesisCheck",
            tool_calls=0,
            user_summary="信号分歧检查通过。其余细节不进入短回执。",
        ),
    )

    receipt = result["receipt"]
    expected_sha = writer.evidence_digest(
        json.loads((tmp_path / result["path"]).read_text(encoding="utf-8"))
    )[:8]
    assert receipt["sha8"] == expected_sha
    assert receipt["sha8"] != result["sha256"][:8]
    assert receipt["public_block"] == (
        "·····\n\n"
        "┈┈┈ [sub 1] Parent/analysis.SynthesisCheck ┈┈┈\n\n"
        "信号分歧检查通过。\n\n"
        f"tc=0 | PASS | sha={expected_sha}\n\n"
        "·····\n"
    )
    seen = observer.observe_substep_receipts(receipt["public_block"], 1, {expected_sha})
    assert seen["substep_receipt_status"] == "PASS", seen


def test_menu_receipt_survives_unrelated_router_structure_failure(tmp_path: Path) -> None:
    index = pending_index()
    index["engine_version"] = VERSION
    prompt = block()
    index["pending_human_choice"]["public_prompt"] = prompt
    first = persisted(tmp_path, index, pause_text().replace(menu(), prompt))
    assert first["human_choice_delivery"]["status"] == "OBSERVED"

    landed = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    landed["pending_human_choice"]["delivery_status"] = "PENDING"
    landed["delivery_observation"]["router_execution"]["status"] = "FAIL"
    landed["delivery_observation"]["router_execution"]["code"] = (
        "INVOCATION_PUBLIC_PREFIX_BEFORE_ENTRY"
    )
    before = copy.deepcopy(landed)

    result = persisted(tmp_path, landed, prompt)
    assert result["router_execution"]["status"] == "PASS", result
    assert result["router_execution"]["representation"] is True
    assert result["expected_engine_blocks"] == result["observed_engine_blocks"] == 0
    assert before["pending_human_choice"]["question_id"] == (
        result["human_choice_delivery"]["question_id"]
    )


def test_pause_receipt_separates_menu_delivery_from_whole_invocation_structure(tmp_path: Path) -> None:
    index = pending_index()
    index["engine_version"] = VERSION
    prompt = block()
    index["pending_human_choice"]["public_prompt"] = prompt
    text = "Visible preface.\n" + pause_text().replace(menu(), prompt)
    result = persisted(tmp_path, index, text)

    receipt = result["pause_receipts"][-1]
    assert result["status"] == "FAIL"
    assert result["human_choice_delivery"]["status"] == "OBSERVED"
    assert receipt["choice_delivery_status"] == "OBSERVED"
    assert receipt["structural_status"] == "FAIL"


def test_engine_still_refuses_to_invent_physical_tool_truth() -> None:
    runtime = json.loads((ENGINE / "runtime_contract.json").read_text(encoding="utf-8"))
    truth = runtime["router_completion"]["execution_metrics"]
    assert truth["tool_count_truth"].endswith(
        "physical_provider_tool_calls stays null unless independently observed."
    )
