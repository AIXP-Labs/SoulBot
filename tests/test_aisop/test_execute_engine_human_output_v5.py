from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "examples/simple/Soul_Agent/soulrun_aiap/python_tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import human_intent_gate as gate  # noqa: E402
import agent_update_index as update  # noqa: E402
from public_delivery_observer import (  # noqa: E402
    _observe_final_user_answer_delivery,
    _observe_first_public_bytes,
    _robot_boundary_violations,
)
from public_output_contract import (  # noqa: E402
    AXIOM_LINE,
    disclosure_for_language,
    entry_envelope_errors,
    human_output_envelope_errors,
    human_output_version_for_engine,
)

V5 = "human_output_v5"


def block(body="结果第一行。\n第二行。", language="zh"):
    disclosure, _ = disclosure_for_language(language)
    return f"·····\n\n🤖 {body}\n\n·····\n⚠️ {disclosure}  ⚓ {AXIOM_LINE}\n"


@pytest.mark.parametrize("language", [
    "zh", "zh-Hant", "en", "ja", "ko", "fr", "de", "es", "pt", "it", "ru", "ar", "hi",
])
def test_localized_footer_is_after_closing_guard_and_never_mutates_text(language):
    text = block(language=language)
    before = text.encode()
    assert human_output_envelope_errors(text, language, V5) == []
    assert _robot_boundary_violations(text, user_language=language, human_output_version=V5) == []
    assert _observe_first_public_bytes(text, strict_v2=True, human_output_version=V5)["status"] == "PASS"
    assert text.encode() == before


@pytest.mark.parametrize("old,new", [
    ("🤖 ", "[AI生成内容]🤖 "),
    ("🤖 ", "🤖\n"),
    ("🤖 ", "🤖  "),
    ("⚠️ AI生成内容", "⚠️ AI-generated content"),
    ("⚠️ ", "⚠ "),
    ("  ⚓ ", " ⚓ "),
    ("⚓ Align", "⚓Align"),
    ("\n⚠️", " ⚠️"),
    ("\n⚠️", "\n\n⚠️"),
    ("\n", "\r\n"),
])
def test_incorrect_prefix_footer_language_or_spacing_is_rejected(old, new):
    text = block().replace(old, new)
    assert human_output_envelope_errors(text, "zh", V5)


@pytest.mark.parametrize("body", ["", "\n正文", "正文 ", "正文\n·····\n正文", AXIOM_LINE])
def test_empty_padded_or_nested_body_rejected(body):
    assert human_output_envelope_errors(block(body), "zh", V5)


def test_observer_keeps_footer_and_detects_missing_or_wrong_footer():
    text = block()
    assert _robot_boundary_violations(text.rstrip("\n"), user_language="zh", human_output_version=V5) == []
    assert _robot_boundary_violations(text + block("另一个独立结果。"), user_language="zh", human_output_version=V5) == []
    for invalid in [text[:text.index("⚠️")], text.replace("⚠️", "")]:
        assert _robot_boundary_violations(invalid, user_language="zh", human_output_version=V5)
    assert _robot_boundary_violations(text.replace("🤖 ", "[AI生成内容]🤖 "), user_language="zh", human_output_version=V5)


def test_final_answer_digest_includes_disclosure_and_standalone_footer():
    text = block()
    index = {"user_language": "zh", "final_user_answer_validation": {
        "sha256": hashlib.sha256(text.encode()).hexdigest(), "bytes": len(text.encode()),
        "output_envelope_version": V5,
    }}
    before = text.encode()
    assert _observe_final_user_answer_delivery(index, text)["status"] == "PASS"
    assert _observe_final_user_answer_delivery(index, text.rstrip("\n"))["status"] == "PASS"
    assert _observe_final_user_answer_delivery(index, text.replace("AI生成内容", "假标签"))["status"] == "FAIL"
    assert _observe_final_user_answer_delivery(index, text.replace("结果", "不同结果"))["code"] == "FINAL_USER_ANSWER_DIGEST_MISMATCH"
    assert text.encode() == before


@pytest.mark.parametrize("engine,version", [
    ("6.21.0", "human_output_v2"), ("6.21.1", "human_output_v3"),
    ("6.21.2", "human_output_v4"), ("6.21.4", "human_output_v4"), ("6.21.5", V5),
])
def test_old_cache_version_selection_is_not_reinterpreted(engine, version):
    assert human_output_version_for_engine(engine) == version


def test_old_v4_still_validates_and_new_engine_rejects_it():
    old = f"·····\n\n[AI生成内容]🤖 结果。\n⚓ {AXIOM_LINE}\n\n·····\n"
    assert human_output_envelope_errors(old, "zh", "human_output_v4") == []
    assert human_output_envelope_errors(old, "zh", V5)
    assert _robot_boundary_violations(old, user_language="zh", human_output_version="human_output_v4") == []


@pytest.mark.parametrize("mode", ["fresh", "resume", "cancel"])
def test_control_entry_does_not_acquire_disclosure_footer(mode):
    label = {"fresh": "FAST", "resume": "RESUME", "cancel": "CANCEL"}[mode]
    text = f"·····\n\n⚙ {label} ENTRY\n严格执行。\n\n·····\n"
    assert entry_envelope_errors(text, mode) == []


@pytest.mark.parametrize("language", ["zh", "zh-Hant", "en", "ja", "ko", "fr", "de", "es", "pt", "it", "ru", "ar", "hi"])
def test_pause_persists_exact_menu_without_disclosure_in_question(tmp_path, language):
    cache = tmp_path / "1"
    cache.mkdir()
    index = {
        "engine_version": "6.21.5", "cache_schema_version": "1.0", "trace_id": "v5-menu",
        "started_at": "2026-09-03T00:00:00Z", "status": "in_progress", "pipeline_state": "RUNNING",
        "execution_complete": False, "origin_channel": "web", "user_language": language,
        "user_message": "测试主权门", "current_node": "Start", "nodes_in_path": ["Start"],
        "nodes_status": {"Start": {"status": "RUNNING", "completed": False}},
    }
    (cache / "_index.json").write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    question = "🤖 请选择执行方式。"
    payload = {
        "question": question, "public_prompt": block("请选择执行方式。\n1. 继续执行\n2. 取消任务\n你也可以输入准确的具体要求。", language),
        "output_envelope_version": V5, "options": [
            {"index": 1, "kind": "resume", "label": "继续执行", "intent": "resume", "aliases": []},
            {"index": 2, "kind": "cancel", "label": "取消任务", "intent": "cancel", "aliases": []},
        ], "allow_free_text": True, "numeric_reply_enabled": True, "recommendation": None,
    }
    assert gate._validate_choice_payload(payload) == []
    result = gate.pause_with_choice(cache, payload)
    assert result["status"] == "ok", result
    stored = json.loads((cache / "_index.json").read_bytes())
    assert stored["pending_human_choice"]["public_prompt"] == payload["public_prompt"]
    assert stored["pending_human_choice"]["question"] == question
    assert stored["pending_human_choice"]["ai_disclosure"] == disclosure_for_language(language)[0]
    assert stored["human_doubt_gate"]["execution_frozen"] is True
    assert gate._human_question("请选择。", "zh", V5) == "🤖 请选择。"
    assert gate._human_prompt("🤖 请选择。", "zh", V5) == block("请选择。")


@pytest.mark.parametrize("language", ["zh", "en"])
def test_direct_and_final_writers_bind_complete_new_envelope(tmp_path, language):
    path = tmp_path / "_index.json"
    index = {"engine_version": "6.21.5", "user_language": language, "status": "in_progress",
             "cache_schema_version": "1.0", "trace_id": "final-v5", "user_message": "hello",
             "started_at": "2026-09-03T00:00:00+00:00"}
    path.write_text(json.dumps(index), encoding="utf-8")
    text = block(language=language)
    candidate = tmp_path / "_tmp_final.txt"
    candidate.write_bytes(text.encode())
    result = update.prepare_final_user_answer(tmp_path, candidate)
    assert result["status"] == "ok", result
    stored = json.loads(path.read_bytes())
    assert stored["final_user_answer_validation"]["output_envelope_version"] == V5
    assert update._final_user_answer_validation_errors(tmp_path, stored) == []
    assert _observe_final_user_answer_delivery(stored, text)["status"] == "PASS"
    result = update.update_index(tmp_path, {"status": "completed", "route": "no_match",
                                          "execution_mode": "direct_reply", "ai_response": text})
    assert result["status"] == "ok", result
    assert json.loads(path.read_bytes())["ai_response"] == text
    candidate.write_bytes(text.replace("⚠️", "").encode())
    assert update._final_user_answer_validation_errors(tmp_path, stored) == ["FINAL_USER_ANSWER_VALIDATION_CANDIDATE_CHANGED"]


def test_cli_does_not_normalize_invalid_crlf_input(tmp_path):
    path = tmp_path / "prompt.txt"
    path.write_bytes(block().replace("\n", "\r\n").encode())
    result = subprocess.run([
        sys.executable, "-B", "-X", "utf8", str(TOOLS / "public_output_contract.py"),
        "--kind", "human", "--input-file", str(path), "--user-language", "zh", "--envelope-version", V5,
    ], capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 1
    assert "HUMAN_OUTPUT_MUST_USE_LF" in result.stdout
