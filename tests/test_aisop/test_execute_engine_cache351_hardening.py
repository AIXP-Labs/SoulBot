"""Doc404: exact Report bytes, machine wait mode, scoped receipts and footer."""
import copy
import hashlib
import json
import sys
from pathlib import Path

import pytest

ENGINE = Path(__file__).resolve().parents[2] / "examples/simple/Soul_Agent/soulrun_aiap"
sys.path.insert(0, str(ENGINE / "python_tools"))

import human_intent_gate as gate  # noqa: E402
import public_delivery_observer as observer  # noqa: E402
from public_output_contract import human_output_v5_footer  # noqa: E402
from tests.test_aisop.test_execute_engine_cache342_hardening import boundaries  # noqa: E402
from tests.test_aisop.test_execute_engine_human_output_v5 import block  # noqa: E402
from tests.test_aisop.test_execute_engine_report_fidelity import _block, _ready_cache  # noqa: E402

VERSION = "6.21.10"
SUMMARY = (
    "已完成 analysis_report，保留 timing_observation_authority 与 mode_source_node。"
    "AnalysisGate、TechnicalAnalysis、SynthesisCheck、FundamentalAnalysis 已执行。"
    "实际耗时由机器观测记录，不作「60 秒内完成」一类的失真承诺。"
)


def test_technical_chinese_report_replacement_is_not_unverified(tmp_path):
    index, cache = _ready_cache(tmp_path, SUMMARY)
    index["engine_version"] = VERSION
    report = SUMMARY.replace("实际耗时由机器观测记录", "实测耗时为961163ms")
    result = observer._report_fidelity(tmp_path, index, "Review", _block(report))
    assert result["status"] == "MISMATCH", result
    assert cache.read_text("utf-8")
    assert observer._report_fidelity(tmp_path, index, "Review", _block(SUMMARY))["status"] == "PASS"


@pytest.mark.parametrize("summary", ["中文结论已经完成。The result is ready.", "结果如下。", "résultat disponible."])
def test_technical_profile_does_not_invent_mixed_short_or_foreign_applicability(tmp_path, summary):
    index, _ = _ready_cache(tmp_path, summary)
    index["engine_version"] = VERSION
    result = observer._report_fidelity(tmp_path, index, "Review", _block("另一种表述。"))
    assert result["status"] in {"UNVERIFIED", "NOT_APPLICABLE"}


@pytest.mark.parametrize("language", ["zh", "zh-Hant", "en", "ja", "fr", "ar"])
def test_exact_footer_is_non_narrative_and_bytes_stay_original(language):
    text = human_output_v5_footer(language)
    before = text.encode()
    items = observer._paragraph_items(text, "final_answer")
    assert len(items) == 1 and items[0]["kind"] == "canonical_guarded"
    assert text.encode() == before
    assert items[0]["text"].strip() == text.strip()


@pytest.mark.parametrize("suffix", [" Extra English narration is still evaluated.", "\nExtra English narration is still evaluated."])
def test_similar_or_extended_footer_never_hides_prose(suffix):
    text = human_output_v5_footer("zh").rstrip() + suffix
    assert observer._paragraph_items(text, "final_answer")[0]["kind"] == "final_answer"


def test_wait_projection_and_repeat_observer_share_machine_mode():
    prompt = block()
    index = {"engine_version": VERSION, "status": "waiting_user", "pipeline_state": "WAITING_USER",
        "pending_human_choice": {"status": "WAITING_USER", "public_prompt": prompt,
            "question_id": "q", "pause_scope": "router_selection", "execution_frozen": True,
            "provenance_owner": "human_intent_gate", "delivery_status": "OBSERVED"},
        "human_doubt_gate": {"question_id": "q", "state": "WAITING_USER",
            "execution_frozen": True, "provenance_owner": "human_intent_gate"}}
    before = copy.deepcopy(index)
    projection = gate.build_resume_projection(index)
    assert projection["entry_disposition"] == "WAITING_USER_MENU_ONLY"
    assert projection["public_output_contract"] == "engine_self.router_waiting_user.repeat_wait"
    assert observer._observe_router_selection_pause(index, prompt)["status"] == "PASS"
    wrong = "·····\n\n⚙ FAST ENTRY\nFresh.\n\n·····\n\n" + prompt
    result = observer._observe_router_selection_pause(index, wrong)
    assert result["code"] == "WAITING_USER_REPRESENTATION_ENTRY_FORBIDDEN", result
    assert index == before


def receipt(parent, order, sha, occurrence="analysis.SynthesisCheck"):
    return f"·····\n\n┈┈┈ [sub {order}] {parent}/{occurrence} ┈┈┈\n\n分支已判定。\n\ntc=0 | PASS | sha={sha}\n\n·····\n"


def ledger(tmp_path):
    for parent, digest in [("A", "a"), ("B", "b")]:
        folder = tmp_path / f"_{parent}"
        folder.mkdir()
        (folder / "_manifest.json").write_text(json.dumps({"internal_step_count": 1,
            "entries": [{"order": 0, "occurrence_id": "analysis.SynthesisCheck", "evidence_sha256": digest * 64}]}), encoding="utf-8")
    return observer.substep_receipt_ledger(tmp_path)


def test_zero_call_decision_receipts_bind_parent_order_and_occurrence(tmp_path):
    expected, digests = ledger(tmp_path)
    good = receipt("A", 1, "a" * 8) + receipt("B", 1, "b" * 8)
    assert observer.observe_substep_receipts(good, expected, digests)["substep_receipt_status"] == "PASS"
    for changed in [good.replace("sha=aaaaaaaa", "sha=bbbbbbbb"),
                    good.replace("A/analysis.SynthesisCheck", "A/analysis.Other")]:
        assert observer.observe_substep_receipts(changed, expected, digests)["substep_receipt_status"] != "PASS"
    assert observer.observe_substep_receipts(good.replace("sha=aaaaaaaa", ""), expected, digests)["substep_receipt_status"] == "NO_ANCHOR"
    collector = observer.PublicChunkObserver(expected_nodes=["A", "B"], expected_substep_receipts=expected, substep_digests=digests)
    assert getattr(collector.substep_digests, "by_step", None)


def test_one_receipt_cannot_borrow_next_block_anchor():
    text = receipt("A", 1, "a" * 8).replace("sha=aaaaaaaa", "") + "\n**For Audit:** sha=aaaaaaaa"
    assert observer.observe_substep_receipts(text, 1, {"aaaaaaaa"})["substep_receipt_status"] == "NO_ANCHOR"


def test_same_event_parts_are_not_output_repaired():
    chunks = ["·····", "·····\n"]
    raw = "".join(chunks)
    before = hashlib.sha256(raw.encode()).hexdigest()
    observed = observer._message_slices(raw, boundaries([raw]), "message_chars")
    assert observer._guard_line_violations(observed[0]) == ["ADJACENT_GUARDS_SAME_LINE"]
    assert hashlib.sha256(raw.encode()).hexdigest() == before
