"""Read-only Report fidelity, independent of observer wiring and L0 claims."""

from __future__ import annotations

import copy
import hashlib
import json
import sys
from pathlib import Path

import pytest

ENGINE_TOOLS = (
    Path(__file__).resolve().parents[2]
    / "examples/simple/Soul_Agent/soulrun_aiap/python_tools"
)
sys.path.insert(0, str(ENGINE_TOOLS))

import public_delivery_observer as observer  # noqa: E402


ZH_SUMMARY = "本节点已完成全部输入校验。执行结果包含三项有效记录。"
EN_SUMMARY = "The node has validated every input. The result contains three valid records."


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _ready_cache(tmp_path, summary=ZH_SUMMARY, language="zh", *, node="Review"):
    raw = json.dumps(
        {"user_summary": summary, "output": {"records": 3}, "status": "PASS", "completed": True},
        ensure_ascii=False,
    ).encode("utf-8")
    path = tmp_path / f"fixture.{node}.json"
    path.write_bytes(raw)
    index = {
        "aiap_name": "fixture",
        "engine_version": "6.21.3",
        "user_language": language,
        "user_message": "请完整核对所有输入，并保留全部记录。",
        "nodes_in_path": [node],
        "nodes_status": {
            node: {
                "status": "PASS",
                "node_render_readiness": {
                    "status": "READY",
                    "provenance_owner": "agent_update_index",
                    "node_cache_sha256": _sha(raw),
                },
            },
        },
    }
    return index, path


def _block(report, *, node="Review", message="N/A", explain="The review is complete."):
    return (
        f"·····\n\n━━━━━━━━━━ [1/1] {node} ━━━━━━━━━━\n\n"
        f"**Node State:** [1/1] {node} PASS\n\n"
        "**For Audit:** tc=2\n\n"
        f"**Node Message:**\n\n{message}\n\n"
        f"**Report:**\n\n{report}\n\n"
        f"**Explain:**\n\n{explain}\n\n"
        "**Axiom Governance:**\n"
        "- Next: end\n- Assert: complete\n- Output: observed\n"
        "- Governance: human audit\n- Align Axiom 0: Human Sovereignty and Wellbeing\n\n"
        f"━━━━━━━━━━ end [1/1] {node} ━━━━━━━━━━\n\n·····"
    )


@pytest.mark.parametrize(("summary", "language"), [(ZH_SUMMARY, "zh"), (EN_SUMMARY, "en")])
@pytest.mark.parametrize("prefix", [False, True])
def test_verbatim_summary_in_report_with_optional_complete_request(tmp_path, summary, language, prefix):
    index, path = _ready_cache(tmp_path, summary, language)
    report = (index["user_message"] + "\n\n" if prefix else "") + summary
    block = _block(report)
    original_index, original_raw = copy.deepcopy(index), path.read_bytes()
    offset = 137

    result = observer._report_fidelity(tmp_path, index, "Review", block, block_offset=offset)

    assert result["status"] == "PASS"
    assert result["code"] == "REPORT_SUMMARY_VERBATIM_INCLUDED"
    assert result["comparison_performed"] is True
    assert result["cache_integrity_status"] == "MATCH"
    assert block[result["summary_start"] - offset:result["summary_end"] - offset] == summary
    observed = block[result["report_start"] - offset:result["report_end"] - offset]
    assert result["report_sha256"] == _sha(observed.encode("utf-8"))
    assert result["summary_sha256"] == _sha(summary.encode("utf-8"))
    assert result["mutates_public_text"] is False
    assert path.read_bytes() == original_raw and index == original_index
    assert block == _block(report)
    assert list(tmp_path.iterdir()) == [path]
    evidence = json.dumps(result, ensure_ascii=False)
    assert summary not in evidence and report not in evidence and index["user_message"] not in evidence


@pytest.mark.parametrize(("summary", "language", "report"), [
    (ZH_SUMMARY, "zh", "本节点已完成全部输入校验。"),
    (ZH_SUMMARY, "zh", "执行结果包含三项有效记录。本节点已完成全部输入校验。"),
    (ZH_SUMMARY, "zh", "所有校验成功，得到三个结果。"),
    (EN_SUMMARY, "en", "The node has validated every input."),
    (EN_SUMMARY, "en", "The result contains three valid records. The node has validated every input."),
    (EN_SUMMARY, "en", "All inputs passed validation and produced three records."),
    (ZH_SUMMARY, "zh", ""),
])
def test_missing_reordered_or_rewritten_same_language_summary_is_mismatch(tmp_path, summary, language, report):
    index, _ = _ready_cache(tmp_path, summary, language)
    result = observer._report_fidelity(tmp_path, index, "Review", _block(report))
    assert result["status"] == "MISMATCH"
    assert result["code"] == "REPORT_SUMMARY_VERBATIM_MISSING"
    assert result["comparison_performed"] is True
    assert "summary_start" not in result


def test_summary_in_node_message_or_explain_does_not_satisfy_report(tmp_path):
    index, _ = _ready_cache(tmp_path)
    block = _block("完成。", message=ZH_SUMMARY, explain=ZH_SUMMARY)
    assert observer._report_fidelity(tmp_path, index, "Review", block)["status"] == "MISMATCH"


@pytest.mark.parametrize("summary", ["", " \r\n\t", "本节点已完成全部输入校验。"])
def test_empty_or_single_sentence_summary_allows_unverified_reconstruction(tmp_path, summary):
    index, _ = _ready_cache(tmp_path, summary)
    result = observer._report_fidelity(tmp_path, index, "Review", _block("重建后的详细结果。"))
    assert result["status"] == "NOT_APPLICABLE"
    assert result["code"] == "REPORT_SUMMARY_RECONSTRUCTION_REQUIRED"
    assert result["comparison_performed"] is False


@pytest.mark.parametrize("summary", ["本节点已完成全部输入校验。", "完成。通过。"])
def test_exact_inclusion_precedes_sentence_count_uncertainty(tmp_path, summary):
    index, _ = _ready_cache(tmp_path, summary)
    assert observer._report_fidelity(tmp_path, index, "Review", _block(summary))["status"] == "PASS"


@pytest.mark.parametrize(("summary", "language", "report"), [
    (EN_SUMMARY, "zh", ZH_SUMMARY),
    (ZH_SUMMARY, "en", EN_SUMMARY),
    (EN_SUMMARY, "zh", EN_SUMMARY),
])
def test_cross_language_never_claims_verbatim_verification(tmp_path, summary, language, report):
    index, _ = _ready_cache(tmp_path, summary, language)
    result = observer._report_fidelity(tmp_path, index, "Review", _block(report))
    assert result["status"] == "NOT_APPLICABLE"
    assert result["code"] == "REPORT_SUMMARY_TRANSLATION_UNVERIFIED"
    assert result["comparison_performed"] is False


@pytest.mark.parametrize(("summary", "language"), [
    ("El informe contiene resultados. Los registros permanecen intactos.", "en"),
    ("Le rapport est complet. Les donnees restent disponibles.", "en"),
    ("入力を検証しました。結果は三件です。", "zh"),
    ("Результат проверки готов. Все записи сохранены.", "en"),
    ("本节点已经完成校验。The result contains three valid records.", "zh"),
    (ZH_SUMMARY * 3 + " The result is ready.", "zh"),
    (ZH_SUMMARY, "unknown"),
    (EN_SUMMARY, None),
    (EN_SUMMARY, []),
])
def test_unknown_or_mixed_language_is_not_guessed_even_when_included(tmp_path, summary, language):
    index, _ = _ready_cache(tmp_path, summary, language)
    result = observer._report_fidelity(tmp_path, index, "Review", _block(summary))
    assert result["status"] == "UNVERIFIED"
    assert result["code"] == "REPORT_SUMMARY_LANGUAGE_UNVERIFIED"
    assert result["comparison_performed"] is False


def test_uncertain_substantive_sentence_count_is_not_a_pass_or_mismatch(tmp_path):
    index, _ = _ready_cache(tmp_path, "完成。通过。")
    result = observer._report_fidelity(tmp_path, index, "Review", _block("已处理。"))
    assert result["status"] == "UNVERIFIED"
    assert result["code"] == "REPORT_SUMMARY_APPLICABILITY_UNVERIFIED"


@pytest.mark.parametrize(("opening", "closing"), [("「", "」"), ("『", "』"), ("“", "”"), ("‘", "’"), ('"', '"')])
def test_quoted_request_does_not_make_one_outer_sentence_substantive_twice(tmp_path, opening, closing):
    summary = (
        f"本节点已经校验用户请求{opening}分析股票 QQQ，使用 ETF 模式。{closing}"
        "并保留原始输入，未执行业务操作。"
    )
    assert observer._report_fidelity_source_profile(summary) == ("zh", 1)
    index, _ = _ready_cache(tmp_path, summary)
    result = observer._report_fidelity(tmp_path, index, "Review", _block("重建后的完整结果。"))
    assert result["status"] == "NOT_APPLICABLE"
    assert result["code"] == "REPORT_SUMMARY_RECONSTRUCTION_REQUIRED"
    assert result["comparison_performed"] is False
    included = observer._report_fidelity(tmp_path, index, "Review", _block(summary))
    assert included["status"] == "PASS"
    assert included["summary_sha256"] == _sha(summary.encode("utf-8"))


def test_cache325_start_quoted_request_is_a_single_outer_sentence(tmp_path):
    summary = (
        "会话首次交互的 EU AI Act Art.50(1) 披露已完成（机读层 ai_interaction_disclosure + 散文层告知），"
        "用户请求「分析股票 QQQ，使用 ETF 模式。」通过五项输入校验"
        "（类型 string / 长度 39 字节 / 注入字符 / 路径 / NFC 编码），请求明确因此不展示功能菜单；"
        "会话进入提醒评估读取包内 stock_alerts/ 目录不存在，按 step2(a) 静默跳过、"
        "不创建目录、不向用户提示，且全程只读未触碰任何提醒字节。"
    )
    assert observer._report_fidelity_source_profile(summary) == ("zh", 1)
    index, _ = _ready_cache(tmp_path, summary)
    result = observer._report_fidelity(tmp_path, index, "Review", _block("重建后的完整结果。"))
    assert result["code"] == "REPORT_SUMMARY_RECONSTRUCTION_REQUIRED"
    assert result["status"] == "NOT_APPLICABLE"


@pytest.mark.parametrize("quoted", ["「用户明确要求。『保留全部记录。』」", "“用户明确要求。‘保留全部记录。’”"])
def test_nested_quotes_cannot_inflate_the_outer_sentence_count(tmp_path, quoted):
    summary = f"本节点已经记录请求{quoted}并完成全部输入校验。"
    assert observer._report_fidelity_source_profile(summary) == ("zh", 1)
    index, _ = _ready_cache(tmp_path, summary)
    assert observer._report_fidelity(tmp_path, index, "Review", _block("重建结果。"))["status"] == "NOT_APPLICABLE"


@pytest.mark.parametrize("quoted", ["「用户明确要求。", "用户明确要求。」", "「用户明确要求。”"])
def test_unbalanced_quotes_do_not_prove_multiple_outer_sentences(tmp_path, quoted):
    summary = f"本节点已经记录请求{quoted}并完成全部输入校验。"
    assert observer._report_fidelity_source_profile(summary) == ("zh", None)
    index, _ = _ready_cache(tmp_path, summary)
    result = observer._report_fidelity(tmp_path, index, "Review", _block("重建结果。"))
    assert result["code"] == "REPORT_SUMMARY_APPLICABILITY_UNVERIFIED"
    assert result["status"] == "UNVERIFIED"
    assert observer._report_fidelity(tmp_path, index, "Review", _block(summary))["status"] == "PASS"


@pytest.mark.parametrize(("summary", "language"), [
    ("本节点已记录用户请求「保留全部记录。」。所有输入都已经通过校验。", "zh"),
    ("本节点确认‘输入校验’已完成。所有记录已经原样保存。", "zh"),
    ('The node has recorded the request "Preserve every record.". All inputs are valid.', "en"),
    ("The node’s input is valid. The result is ready for review.", "en"),
])
def test_real_outer_sentences_remain_mismatch_when_source_is_missing(tmp_path, summary, language):
    assert observer._report_fidelity_source_profile(summary) == (language, 2)
    index, _ = _ready_cache(tmp_path, summary, language)
    result = observer._report_fidelity(tmp_path, index, "Review", _block("Rewritten result."))
    assert result["status"] == "MISMATCH"
    assert result["code"] == "REPORT_SUMMARY_VERBATIM_MISSING"


def test_english_abbreviation_is_not_assumed_to_end_a_sentence(tmp_path):
    summary = "The node was reviewed by Dr. Smith with the team."
    index, _ = _ready_cache(tmp_path, summary, "en")
    result = observer._report_fidelity(tmp_path, index, "Review", _block("Reviewed."))
    assert result["code"] == "REPORT_SUMMARY_APPLICABILITY_UNVERIFIED"
    assert result["status"] == "UNVERIFIED"
    assert observer._report_fidelity(tmp_path, index, "Review", _block(summary))["status"] == "PASS"


def test_raw_markdown_and_crlf_are_preserved_and_never_normalized(tmp_path):
    summary = "## 核对结果\r\n\r\n" + ZH_SUMMARY + "\r\n\r\n- `Record_ID=3`\r\n- [来源](https://example.test/record)"
    index, _ = _ready_cache(tmp_path, summary)
    block = _block(summary)
    assert observer._report_fidelity(tmp_path, index, "Review", block)["status"] == "PASS"
    normalized = _block(summary.replace("\r\n", "\n"))
    assert observer._report_fidelity(tmp_path, index, "Review", normalized)["status"] == "MISMATCH"


@pytest.mark.parametrize(("old", "new"), [
    ("输入", "輸入"), ("。", "."), ("三项", "三 项"),
    ("\u00e9", "e\u0301"), ("记录", "记录\u200b"),
])
def test_unicode_punctuation_and_whitespace_rewrites_are_not_normalized(tmp_path, old, new):
    summary = ZH_SUMMARY + "\n\n`caf\u00e9`"
    index, _ = _ready_cache(tmp_path, summary)
    result = observer._report_fidelity(tmp_path, index, "Review", _block(summary.replace(old, new)))
    assert result["status"] == "MISMATCH"


def test_english_decimal_is_not_a_sentence_boundary(tmp_path):
    summary = "The node has verified version 1.2. The result is ready for review."
    index, _ = _ready_cache(tmp_path, summary, "en")
    result = observer._report_fidelity(tmp_path, index, "Review", _block("The node is ready."))
    assert result["status"] == "MISMATCH"


def test_code_only_sentences_cannot_establish_same_language_narrative(tmp_path):
    summary = "```text\nThe node is ready. The result is available.\n```"
    index, _ = _ready_cache(tmp_path, summary, "en")
    result = observer._report_fidelity(tmp_path, index, "Review", _block("Done."))
    assert result["status"] == "UNVERIFIED"
    assert result["code"] == "REPORT_SUMMARY_LANGUAGE_UNVERIFIED"


@pytest.mark.parametrize("replacement", [b"not JSON any longer", b'{"user_summary":"new source"}'])
def test_cache_drift_is_named_and_not_parsed_or_compared(tmp_path, monkeypatch, replacement):
    index, path = _ready_cache(tmp_path)
    path.write_bytes(replacement)

    def no_parse(_):
        pytest.fail("cache drift must be detected before parsing")

    monkeypatch.setattr(observer, "loads_strict", no_parse)
    result = observer._report_fidelity(tmp_path, index, "Review", _block(ZH_SUMMARY))
    assert result["status"] == "UNVERIFIED"
    assert result["code"] == "REPORT_CACHE_INTEGRITY_MISMATCH"
    assert result["cache_integrity_status"] == "MISMATCH"
    assert result["cache_sha256"] == _sha(replacement)
    assert result["comparison_performed"] is False
    assert "summary_sha256" not in result and "report_sha256" not in result


@pytest.mark.parametrize("ready", [None, {}, {"status": "NOT_READY"}, {
    "status": "READY", "node_cache_sha256": "0" * 64, "provenance_owner": "executor",
}, {"status": "READY", "node_cache_sha256": "bad", "provenance_owner": "agent_update_index"}])
def test_missing_or_untrusted_ready_does_not_read_cache(tmp_path, monkeypatch, ready):
    index, _ = _ready_cache(tmp_path)
    index["nodes_status"]["Review"]["node_render_readiness"] = ready

    def no_read(_):
        pytest.fail("READY must authorize cache comparison")

    monkeypatch.setattr(Path, "read_bytes", no_read)
    result = observer._report_fidelity(tmp_path, index, "Review", _block(ZH_SUMMARY))
    assert result["code"] == "REPORT_CACHE_READY_UNVERIFIED"
    assert result["status"] == "UNVERIFIED"


def test_historical_ready_cannot_authorize_current_cache(tmp_path):
    index, _ = _ready_cache(tmp_path)
    entry = index["nodes_status"]["Review"]
    entry["node_render_readiness_history"] = [copy.deepcopy(entry["node_render_readiness"])]
    entry["node_render_readiness"]["node_cache_sha256"] = "0" * 64
    assert observer._report_fidelity(tmp_path, index, "Review", _block(ZH_SUMMARY))["code"] == "REPORT_CACHE_INTEGRITY_MISMATCH"


def test_parser_uses_exactly_the_once_read_hash_verified_bytes(tmp_path, monkeypatch):
    index, path = _ready_cache(tmp_path)
    read_bytes = Path.read_bytes
    reads = []

    def read_then_drift(candidate):
        reads.append(candidate)
        raw = read_bytes(candidate)
        candidate.write_bytes(b'{"user_summary":"drift after snapshot"}')
        return raw

    monkeypatch.setattr(Path, "read_bytes", read_then_drift)
    result = observer._report_fidelity(tmp_path, index, "Review", _block(ZH_SUMMARY))
    assert result["status"] == "PASS"
    assert reads == [path]


@pytest.mark.parametrize("raw", [b"{}", b"[]", b'{"user_summary":null}', b'{"user_summary":42}',
    b'{"user_summary":"first","user_summary":"second"}', b'{"user_summary":NaN}', b"\xff"])
def test_hash_bound_but_invalid_source_never_passes(tmp_path, raw):
    index, path = _ready_cache(tmp_path)
    path.write_bytes(raw)
    index["nodes_status"]["Review"]["node_render_readiness"]["node_cache_sha256"] = _sha(raw)
    result = observer._report_fidelity(tmp_path, index, "Review", _block(ZH_SUMMARY))
    assert result["status"] == "UNVERIFIED"
    assert result["comparison_performed"] is False


@pytest.mark.parametrize("field", ["aiap_name", "node"])
@pytest.mark.parametrize("value", ["../outside", "..\\outside", "nested/Review", "nested\\Review", "C:\\outside", "Review:stream", "*", "Review..Other"])
def test_path_traversal_and_glob_names_are_rejected_without_reading(tmp_path, monkeypatch, field, value):
    index, _ = _ready_cache(tmp_path)
    node = "Review"
    if field == "node":
        node = value
    else:
        index[field] = value

    def no_read(_):
        pytest.fail("unsafe cache identity must not cause any read")

    monkeypatch.setattr(Path, "read_bytes", no_read)
    result = observer._report_fidelity(tmp_path, index, node, _block(ZH_SUMMARY))
    assert result["code"] == "REPORT_CACHE_IDENTITY_INVALID"


@pytest.mark.parametrize("link_target", ["cache", "root"])
def test_link_or_reparse_point_rejected_before_read(tmp_path, monkeypatch, link_target):
    index, path = _ready_cache(tmp_path)
    rejected = path if link_target == "cache" else tmp_path
    monkeypatch.setattr(observer, "_is_link_like", lambda candidate: candidate == rejected)

    def no_read(_):
        pytest.fail("link-like source must not be read")

    monkeypatch.setattr(Path, "read_bytes", no_read)
    result = observer._report_fidelity(tmp_path, index, "Review", _block(ZH_SUMMARY))
    assert result["code"] == "REPORT_CACHE_PATH_REJECTED"


def test_resolved_cache_path_must_remain_under_cache_root(tmp_path, monkeypatch):
    index, path = _ready_cache(tmp_path)
    resolve = Path.resolve

    def escaped(candidate, **kwargs):
        if candidate == path:
            return tmp_path.parent / "outside.json"
        return resolve(candidate, **kwargs)

    def no_read(_):
        pytest.fail("resolved outside path must not be read")

    monkeypatch.setattr(Path, "resolve", escaped)
    monkeypatch.setattr(Path, "read_bytes", no_read)
    result = observer._report_fidelity(tmp_path, index, "Review", _block(ZH_SUMMARY))
    assert result["status"] == "UNVERIFIED"
    assert result["comparison_performed"] is False


def test_missing_exact_cache_does_not_fall_back_to_another_package(tmp_path):
    index, path = _ready_cache(tmp_path)
    path.rename(tmp_path / "other.Review.json")
    result = observer._report_fidelity(tmp_path, index, "Review", _block(ZH_SUMMARY))
    assert result["code"] == "REPORT_CACHE_UNAVAILABLE"
    assert result["comparison_performed"] is False


def test_io_failure_is_sanitized_without_exposing_exception_text(tmp_path, monkeypatch):
    index, _ = _ready_cache(tmp_path)

    def denied(_):
        raise PermissionError("sensitive content or path")

    monkeypatch.setattr(Path, "read_bytes", denied)
    result = observer._report_fidelity(tmp_path, index, "Review", _block(ZH_SUMMARY))
    assert result["code"] == "REPORT_CACHE_UNAVAILABLE"
    assert "sensitive" not in json.dumps(result)


def test_package_fallback_and_namespaced_occurrence_use_exact_filename(tmp_path):
    node = "review.Check__at__Start__visit__2"
    index, _ = _ready_cache(tmp_path, node=node)
    index["package_name"] = index.pop("aiap_name")
    assert observer._report_fidelity(tmp_path, index, node, _block(ZH_SUMMARY, node=node))["status"] == "PASS"


@pytest.mark.parametrize("section", ["Report", "Explain"])
def test_ambiguous_internal_section_headers_defer_without_false_verdict(tmp_path, section):
    index, _ = _ready_cache(tmp_path)
    block = _block(ZH_SUMMARY + f"\n\n**{section}:**\n\n附加内容。")
    result = observer._report_fidelity(tmp_path, index, "Review", block)
    assert result["status"] == "UNVERIFIED"
    assert result["code"] == "REPORT_SECTION_BOUNDARY_AMBIGUOUS"


def test_incomplete_or_wrong_node_block_is_not_compared(tmp_path):
    index, _ = _ready_cache(tmp_path)
    for block in (_block(ZH_SUMMARY, node="Other"), _block(ZH_SUMMARY).split("**Explain:**")[0]):
        result = observer._report_fidelity(tmp_path, index, "Review", block)
        assert result["code"] == "REPORT_CANONICAL_BLOCK_UNVERIFIED"
        assert result["comparison_performed"] is False


@pytest.mark.parametrize("status", ["WAITING_USER", "MESSAGE_PENDING", "SKIPPED", "PENDING"])
def test_nonterminal_or_skipped_nodes_are_outside_fidelity_scope(tmp_path, status):
    index, _ = _ready_cache(tmp_path)
    index["nodes_status"]["Review"]["status"] = status
    result = observer._report_fidelity(tmp_path, index, "Review", _block(ZH_SUMMARY))
    assert result["status"] == "NOT_APPLICABLE"
    assert result["comparison_performed"] is False


def test_node_outside_selected_path_is_not_compared(tmp_path):
    index, _ = _ready_cache(tmp_path)
    index["nodes_in_path"] = []
    result = observer._report_fidelity(tmp_path, index, "Review", _block(ZH_SUMMARY))
    assert result["code"] == "REPORT_NODE_OUTSIDE_SELECTED_PATH"
    assert result["comparison_performed"] is False


@pytest.mark.parametrize("offset", [-1, 1.5, True, "0"])
def test_invalid_capture_offset_is_rejected(tmp_path, offset):
    index, _ = _ready_cache(tmp_path)
    with pytest.raises(ValueError, match="nonnegative integer"):
        observer._report_fidelity(tmp_path, index, "Review", _block(ZH_SUMMARY), block_offset=offset)


def test_block_requires_original_text_not_bytes(tmp_path):
    index, _ = _ready_cache(tmp_path)
    with pytest.raises(TypeError, match="must be str"):
        observer._report_fidelity(tmp_path, index, "Review", _block(ZH_SUMMARY).encode("utf-8"))
