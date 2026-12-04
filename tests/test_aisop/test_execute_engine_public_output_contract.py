from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "examples/simple/Soul_Agent/soulrun_aiap/python_tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import human_intent_gate as gate  # noqa: E402
from public_delivery_observer import (  # noqa: E402
    _observe_invocation_first_public_bytes,
    validate_engine_block_text,
)
from public_output_contract import (  # noqa: E402
    AXIOM_LINE,
    INLINE_HUMAN_OUTPUT_ENVELOPE_VERSION as HUMAN_OUTPUT_ENVELOPE_VERSION,
    LEGACY_HUMAN_OUTPUT_ENVELOPE_VERSION,
    disclosure_for_language,
    entry_envelope_errors,
    human_output_envelope_errors,
)


def human_block(body: str, disclosure: str = "AI生成内容") -> str:
    return f"·····\n\n🤖\n{body}\n\n{disclosure}\n{AXIOM_LINE}\n\n·····\n"


def human_block_v3(body: str, disclosure: str = "AI生成内容") -> str:
    return (
        f"·····\n\n[{disclosure}]🤖 {body}    ·····  {AXIOM_LINE}"
        "\n\n·····\n"
    )


def entry_block(label: str, body: str = "立即按引擎入口执行。") -> str:
    return f"·····\n\n{label}\n{body}\n\n·····\n"


def choice_payload() -> dict:
    question = "🤖\n请选择执行方式。"
    return {
        "question": question,
        "public_prompt": human_block(
            "请选择执行方式。\n1. 继续执行\n2. 取消任务\n"
            "你也可以输入准确的具体要求。"
        ),
        "output_envelope_version": "human_output_v2",
        "options": [
            {
                "index": 1,
                "kind": "resume",
                "label": "继续执行",
                "intent": "resume",
                "aliases": [],
            },
            {
                "index": 2,
                "kind": "cancel",
                "label": "取消任务",
                "intent": "cancel",
                "aliases": [],
            },
        ],
        "allow_free_text": True,
        "numeric_reply_enabled": True,
        "recommendation": None,
    }


def test_disclosure_mapping_is_deterministic_and_fallback_is_explicit() -> None:
    expected = {
        "zh-Hans-CN": "AI生成内容",
        "zh-Hant-HK": "AI生成內容",
        "en-US": "AI-generated content",
        "ja-JP": "AI生成コンテンツ",
        "ko-KR": "AI 생성 콘텐츠",
        "fr-CA": "Contenu généré par l'IA",
        "de-DE": "KI-generierter Inhalt",
        "es-MX": "Contenido generado por IA",
        "pt-BR": "Conteúdo gerado por IA",
        "it-IT": "Contenuto generato dall'IA",
        "ru-RU": "Контент, созданный ИИ",
        "ar-EG": "محتوى مولّد بالذكاء الاصطناعي",
        "hi-IN": "एआई-जनित सामग्री",
    }
    for language, disclosure in expected.items():
        assert disclosure_for_language(language) == (disclosure, False)
    assert disclosure_for_language("xx-unknown") == ("AI-generated content", True)


def test_human_output_requires_independent_robot_line_and_language_footer() -> None:
    assert human_output_envelope_errors(
        human_block("结果。"), "zh", LEGACY_HUMAN_OUTPUT_ENVELOPE_VERSION
    ) == []
    assert "HUMAN_OUTPUT_PREFIX_INVALID" in human_output_envelope_errors(
        human_block("结果。").replace("🤖\n", "🤖 ", 1),
        "zh",
        LEGACY_HUMAN_OUTPUT_ENVELOPE_VERSION,
    )
    assert "HUMAN_OUTPUT_FOOTER_INVALID" in human_output_envelope_errors(
        human_block("结果。", "AI-generated content"),
        "zh",
        LEGACY_HUMAN_OUTPUT_ENVELOPE_VERSION,
    )


def test_human_output_v3_enforces_exact_inline_disclosure_and_footer_spacing() -> None:
    current = human_block_v3("第一行。\n最后一行。")
    assert human_output_envelope_errors(current, "zh", HUMAN_OUTPUT_ENVELOPE_VERSION) == []
    assert "HUMAN_OUTPUT_PREFIX_INVALID" in human_output_envelope_errors(
        current.replace("]🤖 ", "] 🤖 ", 1), "zh", HUMAN_OUTPUT_ENVELOPE_VERSION
    )
    assert "HUMAN_OUTPUT_FOOTER_INVALID" in human_output_envelope_errors(
        current.replace("    ·····  Align", " ·····  Align", 1), "zh", HUMAN_OUTPUT_ENVELOPE_VERSION
    )
    assert "HUMAN_OUTPUT_FOOTER_INVALID" in human_output_envelope_errors(
        current.replace("·····  Align", "····· Align", 1), "zh", HUMAN_OUTPUT_ENVELOPE_VERSION
    )


def test_entry_contract_uses_plain_gear_and_never_robot() -> None:
    assert entry_envelope_errors(entry_block("⚙ FAST ENTRY"), "fresh") == []
    assert "ENTRY_VARIATION_SELECTOR_FORBIDDEN" in entry_envelope_errors(
        entry_block("⚙️ FAST ENTRY"), "fresh"
    )
    assert "ENTRY_ROBOT_MARKER_FORBIDDEN" in entry_envelope_errors(
        entry_block("🤖 FAST ENTRY"), "fresh"
    )


def test_envelope_validation_never_mutates_candidate_bytes() -> None:
    human = human_block("结果。")
    entry = entry_block("⚙ FAST ENTRY")
    before_human = human.encode("utf-8")
    before_entry = entry.encode("utf-8")

    assert human_output_envelope_errors(
        human, "zh-Hans", LEGACY_HUMAN_OUTPUT_ENVELOPE_VERSION
    ) == []
    assert entry_envelope_errors(entry, "fresh") == []
    assert human.encode("utf-8") == before_human
    assert entry.encode("utf-8") == before_entry


def test_new_hsaw_payload_is_strict_and_legacy_can_only_use_legacy_gate() -> None:
    payload = choice_payload()
    assert gate._validate_choice_payload(
        payload, user_language="zh", require_v2=True
    ) == []
    legacy = dict(payload)
    legacy.pop("output_envelope_version")
    legacy["question"] = "🤖 请选择执行方式。"
    legacy["public_prompt"] = (
        "·····\n\n🤖 请选择执行方式。\n1. 继续执行\n2. 取消任务\n"
        "你也可以输入准确的具体要求。\n\n·····\n"
    )
    assert any(
            "HSAW_OUTPUT_ENVELOPE_REQUIRED" in error
        for error in gate._validate_choice_payload(
            legacy, user_language="zh", require_v2=True
        )
    )
    assert gate._validate_choice_payload(legacy) == []


def test_v621_pause_persists_exact_localized_envelope(tmp_path: Path) -> None:
    cache = tmp_path / "1"
    cache.mkdir()
    index = {
        "engine_version": "6.21.0",
        "cache_schema_version": "1.0",
        "trace_id": "public-output-v2",
        "started_at": "2026-09-02T00:00:00+00:00",
        "status": "in_progress",
        "pipeline_state": "RUNNING",
        "execution_complete": False,
        "origin_channel": "web",
        "user_language": "zh-Hans",
        "user_message": "测试主权门",
        "current_node": "Start",
        "nodes_in_path": ["Start"],
        "nodes_status": {"Start": {"status": "RUNNING", "completed": False}},
    }
    (cache / "_index.json").write_text(
        json.dumps(index, ensure_ascii=False), encoding="utf-8"
    )
    payload = choice_payload()
    expected = payload["public_prompt"].encode("utf-8")

    result = gate.pause_with_choice(cache, payload)
    stored = json.loads((cache / "_index.json").read_text(encoding="utf-8"))
    pending = stored["pending_human_choice"]

    assert result["status"] == "ok", result
    assert result["public_prompt"].encode("utf-8") == expected
    assert pending["public_prompt"].encode("utf-8") == expected
    assert pending["output_envelope_version"] == "human_output_v2"
    assert pending["ai_disclosure"] == "AI生成内容"
    assert pending["ai_disclosure_fallback"] is False
    assert stored["human_doubt_gate"]["state"] == "WAITING_USER"
    assert stored["human_doubt_gate"]["execution_frozen"] is True


@pytest.mark.parametrize("engine,version", [("6.21.1", "human_output_v3"), ("6.21.2", "human_output_v4")])
def test_current_pause_persists_versioned_envelope(tmp_path: Path, engine, version) -> None:
    cache = tmp_path / "2"
    cache.mkdir()
    index = {
        "engine_version": engine,
        "cache_schema_version": "1.0",
        "trace_id": "public-output-v3",
        "started_at": "2026-09-02T00:00:00+00:00",
        "status": "in_progress",
        "pipeline_state": "RUNNING",
        "execution_complete": False,
        "origin_channel": "web",
        "user_language": "zh-Hans",
        "user_message": "测试主权门",
        "current_node": "Start",
        "nodes_in_path": ["Start"],
        "nodes_status": {"Start": {"status": "RUNNING", "completed": False}},
    }
    (cache / "_index.json").write_text(
        json.dumps(index, ensure_ascii=False), encoding="utf-8"
    )
    question = "[AI生成内容]🤖 请选择执行方式。"
    payload = {
        **choice_payload(),
        "question": question,
        "public_prompt": human_block_v3(
            "请选择执行方式。\n1. 继续执行\n2. 取消任务\n"
            "你也可以输入准确的具体要求。"
        ),
        "output_envelope_version": version,
    }
    if version == "human_output_v4":
        payload["public_prompt"] = payload["public_prompt"].replace(
            "    ·····  Align", "\n⚓ Align"
        )

    result = gate.pause_with_choice(cache, payload)
    stored = json.loads((cache / "_index.json").read_text(encoding="utf-8"))

    assert result["status"] == "ok", result
    assert stored["pending_human_choice"]["question"] == question
    assert stored["pending_human_choice"]["output_envelope_version"] == version
    assert stored["pending_human_choice"]["public_prompt"] == payload["public_prompt"]


def test_v2_entry_observer_rejects_legacy_marker() -> None:
    current = entry_block("⚙ RESUME ENTRY")
    legacy = "·····\n\n🤖 RESUME FAST ENTRY：继续。\n\n·····\n"
    assert _observe_invocation_first_public_bytes(current, strict_v2=True)[0][
        "status"
    ] == "PASS"
    assert _observe_invocation_first_public_bytes(legacy, strict_v2=True)[0][
        "code"
    ] == "INVOCATION_LEGACY_ENTRY_MARKER_FORBIDDEN"


def test_router_summary_preflight_rejects_missing_axiom_before_emission() -> None:
    block = (
        "·····\n\n"
        "═══ [engine] Router.execution-summary ═══\n\n"
        "**Node State:** ✓ PASS\n\n"
        "**For Audit:** complete\n\n"
        "**Report:**\n完成。\n\n"
        "**Explain:**\n终局汇总。\n\n"
        "**Axiom Governance:**\n"
        "- Next: terminal\n"
        "- Assert: evidence bound\n"
        "- Output: complete\n"
        "- Governance: human audit\n"
        "- Align Axiom 0: Human Sovereignty and Wellbeing\n\n"
        "═══ end [engine] Router.execution-summary ═══\n\n"
        "·····\n"
    )
    assert validate_engine_block_text(
        block, "Router.execution-summary", mode="normal"
    )["status"] == "PASS"
    invalid = block.replace("**Axiom Governance:**", "**Governance:**", 1)
    result = validate_engine_block_text(
        invalid, "Router.execution-summary", mode="normal"
    )
    assert result["status"] == "FAIL"
    assert "ENGINE_BLOCK_SECTION_MISSING:Axiom Governance" in result["errors"]
