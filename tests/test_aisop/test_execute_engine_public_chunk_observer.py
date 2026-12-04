"""Tests for the provider-neutral, test-only L2a public chunk observer."""

from __future__ import annotations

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

from human_intent_gate import matches_persisted_public_prompt  # noqa: E402
from public_delivery_observer import (  # noqa: E402
    BOUNDARY_GUARD,
    ENGINE_SELF_BLOCKS_BY_MODE,
    ENGINE_SELF_PLAN_BLOCKS_BY_MODE,
    PublicChunkObserver,
    _claim_delivery_mismatches,
    _observe_final_user_answer_delivery,
    _observe_invocation_first_public_bytes,
    _observe_public_progress_language,
    _split_final_answer,
    _state_transition_allowances,
    observe_public_chunks,
    observe_persisted_response,
)


def test_final_user_answer_delivery_matches_write_before_claim_digest() -> None:
    text = (
        "·····\n\n[AI生成内容]🤖 最终结果。    ·····  "
        "Align Axiom 0: Human Sovereignty and Wellbeing\n\n·····\n"
    )
    index = {
        "user_language": "zh",
        "final_user_answer_validation": {
            "output_envelope_version": "human_output_v3",
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "bytes": len(text.encode("utf-8")),
        },
    }

    assert _observe_final_user_answer_delivery(index, text)["status"] == "PASS"
    without_terminal_lf = _observe_final_user_answer_delivery(index, text[:-1])
    assert without_terminal_lf["status"] == "PASS"
    assert without_terminal_lf["terminal_lf_normalized"] is True
    mismatch = _observe_final_user_answer_delivery(
        index,
        text.replace("最终结果", "错误结果"),
    )
    assert mismatch["status"] == "FAIL"
    assert mismatch["code"] == "FINAL_USER_ANSWER_DIGEST_MISMATCH"


def test_final_answer_digest_matches_an_earlier_message_before_hard_fail_disclosure() -> None:
    answer = (
        "·····\n\n[AI生成内容]🤖 业务答案。    ·····  "
        "Align Axiom 0: Human Sovereignty and Wellbeing\n\n·····\n"
    )
    disclosure = (
        "·····\n\n[AI生成内容]🤖 本轮随后进入 HARD_FAIL。    ·····  "
        "Align Axiom 0: Human Sovereignty and Wellbeing\n\n·····\n"
    )
    combined = answer + disclosure
    index = {
        "user_language": "zh",
        "final_user_answer_validation": {
            "output_envelope_version": "human_output_v3",
            "sha256": hashlib.sha256(answer.encode("utf-8")).hexdigest(),
            "bytes": len(answer.encode("utf-8")),
        },
    }
    boundaries = [
        {"message_chars": len(answer)},
        {"message_chars": len(disclosure)},
    ]

    result = _observe_final_user_answer_delivery(index, combined, boundaries)

    assert result["status"] == "PASS"
    assert result["code"] == "FINAL_USER_ANSWER_DIGEST_MATCH"
    assert result["matched_message_ordinal"] == 1
    assert result["candidate_count"] == 2


FIXTURE_DIR = (
    Path(__file__).resolve().parents[1] / "fixtures" / "execute_engine" / "render_delivery"
)


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


def test_l2b_records_a_claim_that_public_bytes_disprove():
    sections = [
        "separator",
        "Node State",
        "For Audit",
        "Node Message",
        "Report",
        "Explain",
        "Axiom Governance",
        "End Separator",
    ]
    index = {
        "render_claim_events": {
            "business": [
                {
                    "node": "NLU",
                    "sequence": 2,
                    "claim": {"sections_rendered": sections},
                }
            ]
        }
    }
    observation = {
        "missing_nodes": [],
        "duplicate_nodes": [],
        "partial_nodes": ["NLU"],
        "missing_sections": {"NLU": ["Axiom Governance"]},
        "format_violations": {},
    }

    assert _claim_delivery_mismatches(index, observation) == [
        {
            "entity_kind": "business",
            "node": "NLU",
            "claim_sequence": 2,
            "claimed_sections": sections,
            "observed_failures": ["PARTIAL"],
            "missing_sections": ["Axiom Governance"],
            "format_violations": [],
        }
    ]


@pytest.mark.parametrize(
    ("fixture_name", "expected_status", "observed"),
    (
        ("cache13_positive.json", "PASS", 7),
        ("cache15_false_positive.json", "FAIL", 0),
        ("cache5_partial_stream.json", "PARTIAL", 1),
        ("cache8_skipped_missing.json", "FAIL", 0),
    ),
)
def test_sanitized_evidence_cases(fixture_name: str, expected_status: str, observed: int):
    fixture = load_fixture(fixture_name)
    capture = fixture["l2a_capture"]

    result = observe_public_chunks(
        fixture["business_nodes"],
        capture["chunks"],
        skipped_nodes=fixture["skipped_nodes"],
        terminal=capture["terminal"],
        strict_format=False,
        require_node_message=False,
    )

    assert result["status"] == expected_status
    assert result["observed_node_blocks"] == observed
    assert result["skipped_nodes"] == fixture["skipped_nodes"]


def test_chunk_boundaries_are_observed_without_changing_chunks():
    fixture = load_fixture("cache5_partial_stream.json")
    original = fixture["l2a_capture"]["chunks"]
    forwarded: list[str] = []
    observer = PublicChunkObserver(
        fixture["business_nodes"],
        strict_format=False,
        require_node_message=False,
    )

    for chunk in original:
        observer.feed(chunk)
        forwarded.append(chunk)
    result = observer.finish("transport_failure")

    assert forwarded == original
    assert "".join(forwarded) == "".join(original)
    assert result["observed_nodes"] == ["Start"]
    assert "NLU" in result["partial_nodes"]


def test_missing_end_separator_fails_a_complete_capture():
    text = (
        "▶ NEXT-NODE PLAN — [1/1] Start\n\n"
        "━━━━━━━━━━ [1/1] Start ━━━━━━━━━━\n\n"
        "**Node State**: PASS\n\n**For Audit**: fixture\n\n"
        "**Report**: 中文原文\n\n**Explain**: 中文原文\n\n"
        "**Axiom Governance**: fixture\n"
    )

    result = observe_public_chunks(["Start"], [text], terminal="complete", strict_format=False)

    assert result["status"] == "FAIL"
    assert result["partial_nodes"] == ["Start"]


def test_duplicate_node_block_never_silently_passes():
    fixture = load_fixture("cache13_positive.json")
    start = fixture["l2a_capture"]["chunks"][0]

    result = observe_public_chunks(
        ["Start"],
        [start, start],
        terminal="complete",
        strict_format=False,
        require_node_message=False,
    )

    assert result["status"] == "FAIL"
    assert result["duplicate_nodes"] == ["Start"]


def test_resumed_node_owes_a_second_plan_and_is_not_a_duplicate():
    """cache/172: whole-run observation called a mandated resume PLAN a duplicate.

    render_contract resume_plan_persistence mandates "exactly one machine-bound
    nine-line resume-attempt PLAN", so a node that paused and resumed legitimately
    carries two guarded PLANs — the original in one turn and the resume attempt in
    the next. Until whole-run coverage landed only one turn was observed, so the
    second PLAN was invisible and the rule was never exercised. The allowance comes
    from _index.resume_plan_events, never from reading the plan text.
    """
    from public_delivery_observer import _resume_attempts_by_node

    assert _resume_attempts_by_node(
        {"resume_plan_events": [{"node": "Cast"}, {"node": "Cast"}, {"node": "Start"}]}
    ) == {"Cast": 2, "Start": 1}
    assert _resume_attempts_by_node({}) == {}
    assert _resume_attempts_by_node({"resume_plan_events": "not-a-list"}) == {}

    fixture = load_fixture("cache13_positive.json")
    start = fixture["l2a_capture"]["chunks"][0]
    # A guarded block carrying the PLAN alone, i.e. the shape a resume attempt adds.
    plan_body = start[: start.find("━" * 10)].strip().strip(BOUNDARY_GUARD).strip()
    plan_only = f"{BOUNDARY_GUARD}\n\n{plan_body}\n\n{BOUNDARY_GUARD}"
    assert "NEXT-NODE PLAN" in plan_only and "━" * 10 not in plan_only

    def observe(chunks, attempts=None):
        return observe_public_chunks(
            ["Start"],
            chunks,
            terminal="complete",
            strict_format=False,
            require_node_message=False,
            resume_attempts=attempts,
        )

    # One resume attempt on record buys exactly one extra PLAN, no more.
    no_authority = observe([plan_only, start])
    legal_resume = observe([plan_only, start], {"Start": 1})
    extra_resume_plan = observe([plan_only, plan_only, start], {"Start": 1})
    assert no_authority["duplicate_plan_nodes"] == ["Start"]
    assert no_authority["duplicate_info_nodes"] == []
    assert legal_resume["duplicate_nodes"] == []
    assert extra_resume_plan["duplicate_nodes"] == ["Start"]
    assert extra_resume_plan["duplicate_plan_nodes"] == ["Start"]
    assert extra_resume_plan["duplicate_info_nodes"] == []
    assert extra_resume_plan["duplicate_details"]["Start"] == {
        "count_source": "legacy_unwrapped",
        "plan_observed": 3,
        "plan_allowed": 2,
        "info_observed": 1,
        "info_allowed": 1,
    }

    # The allowance covers PLANs only: two node-info blocks stay a duplicate
    # however often the node resumed.
    duplicated_info = observe([start, start], {"Start": 5})
    assert duplicated_info["duplicate_nodes"] == ["Start"]
    assert duplicated_info["duplicate_plan_nodes"] == []
    assert duplicated_info["duplicate_info_nodes"] == ["Start"]


def _node_state_block(state: str) -> str:
    return guarded_block().replace("**Node State**: PASS", f"**Node State**: {state}")


def _answered_gate_index() -> dict:
    return {
        "resume_plan_events": [
            {
                "event_id": "resume-plan-1",
                "source_id": "ticket-1",
                "node": "Start",
                "status": "RETIRED",
                "provenance_owner": "resume_plan",
            }
        ],
        "user_gates_presented": {
            "Start": {
                "node": "Start",
                "question_id": "choice-1",
                "answered_at": "2026-08-28T16:00:00+00:00",
                "resolution_kind": "machine_backed_choice",
                "provenance_owner": "human_intent_gate",
            }
        },
    }


def test_waiting_user_to_terminal_is_not_a_duplicate_with_two_machine_ledgers():
    index = _answered_gate_index()
    allowances = _state_transition_allowances(index)

    result = observe_public_chunks(
        ["Start"],
        [_node_state_block("WAITING_USER"), _node_state_block("PASS")],
        terminal="complete",
        strict_format=False,
        require_node_message=False,
        resume_attempts={"Start": 1},
        state_transition_allowances=allowances,
    )

    assert allowances == {"Start": 1}
    assert result["status"] == "PASS"
    assert result["duplicate_nodes"] == []
    assert result["duplicate_plan_nodes"] == []
    assert result["duplicate_info_nodes"] == []
    assert result["illegal_duplicate_nodes"] == []
    assert result["legal_state_transition_nodes"] == ["Start"]
    assert result["observed_mid_state_node_blocks"] == 1
    assert result["observed_mid_state_nodes"] == ["Start"]
    assert result["observed_terminal_node_blocks"] == 1
    assert result["observed_terminal_nodes"] == ["Start"]


def test_resume_event_alone_cannot_excuse_waiting_to_terminal_node_info():
    result = observe_public_chunks(
        ["Start"],
        [_node_state_block("WAITING_USER"), _node_state_block("PASS")],
        terminal="complete",
        strict_format=False,
        require_node_message=False,
        resume_attempts={"Start": 1},
        state_transition_allowances={},
    )

    assert result["status"] == "FAIL"
    assert result["duplicate_nodes"] == ["Start"]
    assert result["legal_state_transition_nodes"] == []


def test_resume_authority_never_excuses_duplicate_terminal_node_info():
    result = observe_public_chunks(
        ["Start"],
        [_node_state_block("PASS"), _node_state_block("PASS")],
        terminal="complete",
        strict_format=False,
        require_node_message=False,
        resume_attempts={"Start": 1},
        state_transition_allowances={"Start": 1},
    )

    assert result["status"] == "FAIL"
    assert result["duplicate_nodes"] == ["Start"]
    assert result["illegal_duplicate_nodes"] == ["Start"]


def test_complete_capture_cannot_end_on_waiting_node_state():
    result = observe_public_chunks(
        ["Start"],
        [_node_state_block("WAITING_USER")],
        terminal="complete",
        strict_format=False,
        require_node_message=False,
    )

    assert result["status"] == "FAIL"
    assert result["partial_nodes"] == ["Start"]
    assert result["format_violations"]["Start"] == ["TERMINAL_NODE_STATE_MISSING"]


def test_public_node_state_must_match_authoritative_terminal_status():
    matched = observe_public_chunks(
        ["Start"],
        [_node_state_block("PARTIAL")],
        terminal="complete",
        strict_format=False,
        require_node_message=False,
        expected_node_statuses={"Start": "PARTIAL"},
    )
    assert matched["status"] == "PASS"

    mismatched = observe_public_chunks(
        ["Start"],
        [_node_state_block("DEGRADED")],
        terminal="complete",
        strict_format=False,
        require_node_message=False,
        expected_node_statuses={"Start": "PARTIAL"},
    )
    assert mismatched["status"] == "FAIL"
    assert mismatched["partial_nodes"] == ["Start"]
    assert mismatched["format_violations"]["Start"] == [
        "NODE_STATE_AUTHORITY_MISMATCH:expected=PARTIAL,observed=DEGRADED"
    ]


def test_each_invocation_entry_records_its_own_unguarded_prefix():
    def entry(label: str) -> str:
        return f"{BOUNDARY_GUARD}\n\n🤖 {label}：执行。\n\n{BOUNDARY_GUARD}"

    text = (
        "first preamble"
        + entry("FAST ENTRY")
        + "second preamble"
        + entry("RESUME FAST ENTRY")
        + "third preamble"
        + entry("CANCEL FAST ENTRY")
    )

    result = _observe_invocation_first_public_bytes(text)

    assert [item["entry_mode"] for item in result] == ["fresh", "resume", "cancel"]
    assert [item["status"] for item in result] == ["FAIL", "FAIL", "FAIL"]
    assert [item["unattributed_prefix_chars"] for item in result] == [
        len("first preamble"),
        len("second preamble"),
        len("third preamble"),
    ]


def test_each_invocation_entry_passes_when_guard_is_its_first_public_byte():
    entries = "".join(
        f"{BOUNDARY_GUARD}\n\n🤖 {label}：执行。\n\n{BOUNDARY_GUARD}"
        for label in ("FAST ENTRY", "RESUME FAST ENTRY", "CANCEL FAST ENTRY")
    )

    result = _observe_invocation_first_public_bytes(entries)

    assert len(result) == 3
    assert all(item["status"] == "PASS" for item in result)
    assert all(item["unattributed_prefix_chars"] == 0 for item in result)


@pytest.mark.parametrize(
    "prefix",
    [
        "I'll read the execute engine entry first, as required.",
        "I'll read the execution engine entry first.",
        "I'll start by reading the execution engine entry point.",
        "I'll start by reading the Execute Engine entry.",
        "I'll start by reading the execution engine entry as required.",
    ],
)
def test_v62116_known_fresh_message_only_bootstrap_is_advisory(prefix):
    entry = f"{BOUNDARY_GUARD}\n\n⚙ FAST ENTRY\n立即执行。\n\n{BOUNDARY_GUARD}"
    text = prefix + entry

    result = _observe_invocation_first_public_bytes(
        text,
        strict_v2=True,
        engine_version="6.21.16",
        message_boundaries=[{"message_chars": len(text), "visible_chars": len(text)}],
    )[0]

    assert result["status"] == "ADVISORY"
    assert result["code"] == "INVOCATION_FRESH_BOOTSTRAP_PREFIX_ADVISORY"
    assert result["strict_status"] == "FAIL"
    assert result["strict_code"] == "INVOCATION_PUBLIC_PREFIX_BEFORE_ENTRY"
    assert result["prefix_sha256"] == hashlib.sha256(prefix.encode()).hexdigest()
    assert result["channel_scope"] == "MESSAGE_ONLY_EVENT"


def test_v62116_unknown_short_fresh_prefix_remains_fail_closed():
    prefix = "QQQ is a buy."
    entry = f"{BOUNDARY_GUARD}\n\n⚙ FAST ENTRY\n立即执行。\n\n{BOUNDARY_GUARD}"
    text = prefix + entry

    result = _observe_invocation_first_public_bytes(
        text,
        strict_v2=True,
        engine_version="6.21.16",
        message_boundaries=[{"message_chars": len(text), "visible_chars": len(text)}],
    )[0]

    assert result["status"] == "FAIL"
    assert result["code"] == "INVOCATION_PUBLIC_PREFIX_BEFORE_ENTRY"


def test_v62116_known_fresh_phrase_with_thought_channel_remains_fail_closed():
    prefix = "I'll read the execution engine entry first."
    entry = f"{BOUNDARY_GUARD}\n\n⚙ FAST ENTRY\n立即执行。\n\n{BOUNDARY_GUARD}"
    text = prefix + entry

    result = _observe_invocation_first_public_bytes(
        text,
        strict_v2=True,
        engine_version="6.21.16",
        message_boundaries=[
            {"message_chars": len(text) - len(prefix), "visible_chars": len(text)}
        ],
    )[0]

    assert result["status"] == "FAIL"
    assert result["channel_scope"] == "MIXED_EVENT"


def test_v62117_post_entry_thought_does_not_pollute_fresh_prefix_provenance():
    prefix = "I'll read the Execute Engine entry first."
    entry = f"{BOUNDARY_GUARD}\n\n⚙ FAST ENTRY\n立即执行。\n\n{BOUNDARY_GUARD}"
    thought = "Now the guarded entry has already been emitted."
    message = prefix + entry
    text = message + thought

    result = _observe_invocation_first_public_bytes(
        text,
        strict_v2=True,
        engine_version="6.21.17",
        message_boundaries=[{
            "message_chars": len(message),
            "visible_chars": len(text),
            "visible_part_spans": [
                {"channel": "message", "start": 0, "end": len(message)},
                {"channel": "thought", "start": len(message), "end": len(text)},
            ],
        }],
    )[0]

    assert result["status"] == "ADVISORY"
    assert result["strict_status"] == "FAIL"
    assert result["channel_scope"] == "PRE_ENTRY_MESSAGE_ONLY"
    assert result["prefix_sha256"] == hashlib.sha256(prefix.encode()).hexdigest()


def test_v62116_ignores_new_part_spans_and_keeps_historical_event_scope():
    prefix = "I'll read the Execute Engine entry first."
    entry = f"{BOUNDARY_GUARD}\n\n⚙ FAST ENTRY\n立即执行。\n\n{BOUNDARY_GUARD}"
    thought = "Thought emitted only after the guarded entry."
    message = prefix + entry
    text = message + thought

    result = _observe_invocation_first_public_bytes(
        text,
        strict_v2=True,
        engine_version="6.21.16",
        message_boundaries=[{
            "message_chars": len(message),
            "visible_chars": len(text),
            "visible_part_spans": [
                {"channel": "message", "start": 0, "end": len(message)},
                {"channel": "thought", "start": len(message), "end": len(text)},
            ],
        }],
    )[0]

    assert result["status"] == "FAIL"
    assert result["channel_scope"] == "MIXED_EVENT"


@pytest.mark.parametrize("thought_first", [False, True])
def test_v62117_pre_entry_thought_keeps_known_fresh_prefix_fail_closed(thought_first):
    prefix = "I'll read the Execute Engine entry first."
    thought = "I need to inspect the engine before emitting its entry."
    entry = f"{BOUNDARY_GUARD}\n\n⚙ FAST ENTRY\n立即执行。\n\n{BOUNDARY_GUARD}"
    if thought_first:
        text = thought + prefix + entry
        spans = [
            {"channel": "thought", "start": 0, "end": len(thought)},
            {"channel": "message", "start": len(thought), "end": len(text)},
        ]
    else:
        text = prefix + thought + entry
        spans = [
            {"channel": "message", "start": 0, "end": len(prefix)},
            {"channel": "thought", "start": len(prefix), "end": len(prefix + thought)},
            {"channel": "message", "start": len(prefix + thought), "end": len(text)},
        ]

    result = _observe_invocation_first_public_bytes(
        text,
        strict_v2=True,
        engine_version="6.21.17",
        message_boundaries=[{
            "message_chars": len(prefix + entry),
            "visible_chars": len(text),
            "visible_part_spans": spans,
        }],
    )[0]

    assert result["status"] == "FAIL"
    assert result["channel_scope"] == "PRE_ENTRY_MIXED"


def test_v62117_malformed_part_spans_fail_closed_without_losing_strict_evidence():
    prefix = "I'll read the Execute Engine entry first."
    entry = f"{BOUNDARY_GUARD}\n\n⚙ FAST ENTRY\n立即执行。\n\n{BOUNDARY_GUARD}"
    text = prefix + entry

    result = _observe_invocation_first_public_bytes(
        text,
        strict_v2=True,
        engine_version="6.21.17",
        message_boundaries=[{
            "message_chars": len(text),
            "visible_chars": len(text),
            "visible_part_spans": [
                {"channel": "message", "start": 1, "end": len(text)}
            ],
        }],
    )[0]

    assert result["status"] == "FAIL"
    assert result["channel_scope"] == "UNVERIFIED"
    assert result["strict_code"] == "INVOCATION_PUBLIC_PREFIX_BEFORE_ENTRY"


def test_v62116_resume_prefix_is_partial_not_fresh_advisory():
    prefix = "I'll read the execution engine entry first. Then I will inspect the ticket."
    entry = f"{BOUNDARY_GUARD}\n\n⚙ RESUME ENTRY\n继续。\n\n{BOUNDARY_GUARD}"
    text = prefix + entry

    result = _observe_invocation_first_public_bytes(
        text,
        strict_v2=True,
        engine_version="6.21.16",
        message_boundaries=[{"message_chars": 45, "visible_chars": len(text)}],
    )[0]

    assert result["entry_mode"] == "resume"
    assert result["status"] == "PARTIAL"
    assert result["code"] == "INVOCATION_RESUME_PREFIX_DEGRADED"
    assert result["strict_status"] == "FAIL"


def test_v62116_cancel_prefix_remains_fail_closed():
    prefix = "I'll read the execution engine entry first."
    entry = f"{BOUNDARY_GUARD}\n\n⚙ CANCEL ENTRY\n取消。\n\n{BOUNDARY_GUARD}"
    text = prefix + entry

    result = _observe_invocation_first_public_bytes(
        text,
        strict_v2=True,
        engine_version="6.21.16",
        message_boundaries=[{"message_chars": len(text), "visible_chars": len(text)}],
    )[0]

    assert result["entry_mode"] == "cancel"
    assert result["status"] == "FAIL"


def test_pre_v62116_known_fresh_bootstrap_keeps_legacy_fail_semantics():
    prefix = "I'll read the execution engine entry first."
    text = prefix + f"{BOUNDARY_GUARD}\n\n⚙ FAST ENTRY\n立即执行。\n\n{BOUNDARY_GUARD}"

    result = _observe_invocation_first_public_bytes(
        text,
        strict_v2=True,
        engine_version="6.21.15",
        message_boundaries=[{"message_chars": len(text), "visible_chars": len(text)}],
    )[0]

    assert result["status"] == "FAIL"
    assert "strict_status" not in result


def test_quoted_entry_label_is_not_counted_as_a_new_invocation() -> None:
    text = (
        f"{BOUNDARY_GUARD}\n\n⚙ FAST ENTRY\n立即执行。\n\n{BOUNDARY_GUARD}\n"
        "后续报告逐字引用 `⚙ FAST ENTRY`，但这不是新的入口块。"
    )

    result = _observe_invocation_first_public_bytes(text, strict_v2=True)

    assert len(result) == 1
    assert result[0]["status"] == "PASS"


def test_pre_resume_engine_block_is_not_unexpected_on_whole_run_text():
    """cache/172 and cache/173 both flagged Router.match as an unexpected block.

    The expected engine-block set is scoped to the resume segment, so on a resumed
    run only Router.execution-summary is expected. That was right while the L2B
    observer saw a single invocation; since whole-run coverage landed the text also
    carries the fresh turn, whose Router.match every fresh entry is required to
    emit. Same class as the resume-PLAN duplicate fixed in v6.19.32: a rule scoped
    to one turn receiving the whole run.
    """
    from public_delivery_observer import (
        ENGINE_SELF_BLOCKS_BY_MODE,
        ENGINE_SELF_RESUME_BLOCKS_BY_MODE,
        ENGINE_SELF_RESUME_PLAN_BLOCKS_BY_MODE,
        _observe_engine_self,
    )

    mode = "normal"
    expected = ENGINE_SELF_RESUME_BLOCKS_BY_MODE[mode]
    pre_resume = tuple(b for b in ENGINE_SELF_BLOCKS_BY_MODE[mode] if b not in expected)
    assert "Router.match" in pre_resume

    lf = chr(10)

    def block(name: str) -> str:
        head = "═══ [engine] " + name + " ═══"
        tail = "═══ end [engine] " + name + " ═══"
        body = lf.join([head, "body", tail])
        return BOUNDARY_GUARD + lf + lf + body + lf + lf + BOUNDARY_GUARD

    def observe(text: str, allowed: tuple) -> dict:
        return _observe_engine_self(
            text,
            mode,
            strict_format=False,
            expected_blocks=expected,
            expected_plan_blocks=ENGINE_SELF_RESUME_PLAN_BLOCKS_BY_MODE[mode],
            expected_plan_line_count=9,
            out_of_scope_blocks=allowed,
        )

    whole_run = block("Router.match") + lf + block("Router.execution-summary")

    # Without the allowance the legitimate fresh-turn block reads as unexpected.
    assert observe(whole_run, ())["unexpected_engine_blocks"] == ["Router.match"]

    # With it, the fresh-turn block no longer counts against the observation.
    # engine_observation_failed is not asserted here: these synthetic blocks carry
    # no six-section body, so it stays True for an unrelated reason. The real
    # caches replay to engine_observation_failed False, which is what v6.19.33
    # recorded.
    cleaned = observe(whole_run, pre_resume)
    assert cleaned["unexpected_engine_blocks"] == []

    # Teeth: a block that is neither expected nor pre-resume is still unexpected.
    intruder = observe(block("Router.cache-setup"), ("Router.match",))
    assert intruder["unexpected_engine_blocks"] == ["Router.cache-setup"]
    assert intruder["engine_observation_failed"] is True


def test_inherited_index_violation_does_not_destroy_the_observation(tmp_path):
    """cache/177: 57,692 delivered characters produced no observation at all.

    Three model-authored gate options were written without the schema-required
    'aliases'. The observer validates the WHOLE index before persisting, so it
    refused to write its own valid finding over a violation it neither owns nor
    wrote, and engine_hooks logged that failure open - the entire L2B record
    vanished. A violation the observation itself causes must still fail loud.
    """
    _write_l2b_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    # Exactly the shape cache/177 carried: options minus the required key.
    index["pending_human_choice"] = {
        "question_id": "choice_test",
        "status": "WAITING_USER",
        "question": "🤖 需要您裁决",
        "options": [
            {"index": 1, "kind": "execute", "label": "go", "intent": "go"},
            {"index": 2, "kind": "cancel", "label": "stop", "intent": "cancel"},
        ],
    }
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")

    public_text = engine_capture("normal") + guarded_block()
    result = observe_persisted_response(tmp_path, public_text)

    # The finding survives and reaches disk.
    assert result["observer"] == "soulrun_aiap.public_delivery_observer"
    assert result["observed_text_chars"] == len(public_text)
    persisted = json.loads(index_path.read_text(encoding="utf-8"))["delivery_observation"]
    assert persisted["observer"] == result["observer"]

    # The inherited violation is recorded rather than silently swallowed.
    violations = result["index_schema_violations"]
    assert violations["status"] == "PRE_EXISTING"
    assert violations["count"] >= 2
    # Every recorded path names the block that was already invalid, and the two
    # options are among them; nothing points at delivery_observation itself.
    assert all(path.startswith("$.pending_human_choice") for path in violations["paths"])
    assert {"$.pending_human_choice.options[0]", "$.pending_human_choice.options[1]"} <= set(
        violations["paths"]
    )
    assert not any("delivery_observation" in path for path in violations["paths"])


def test_cache59_fixture_preserves_path_and_delivery_root_cause():
    fixture = load_fixture("cache59_partial_language_duplicate_node.json")

    assert fixture["path_accounting"]["total_nodes"] == 13
    assert fixture["path_accounting"]["stock_path_comparison"] == 15
    assert fixture["functional_execution"]["status"] == "PASS"
    assert fixture["render_claims"]["total"] == 17
    assert fixture["delivery_observation"]["duplicate_nodes"] == ["ParseSymbol"]
    assert fixture["public_progress_language"]["strict_segment_status"] == "PARTIAL"
    assert fixture["root_cause"]["writer_error"] == "USER_MESSAGE_CAPTURE_MISSING"


def test_no_independent_capture_is_unverified_not_failed():
    result = observe_public_chunks(
        ["Start"],
        [],
        terminal="not_captured",
        strict_format=False,
        require_node_message=False,
    )

    assert result["status"] == "UNVERIFIED"
    assert result["missing_nodes"] == ["Start"]


def test_private_thinking_is_outside_observer_input():
    private_thinking = "▶ NEXT-NODE PLAN — [1/1] Start"

    result = observe_public_chunks(
        ["Start"],
        ["public answer without node markers"],
        terminal="complete",
        strict_format=False,
        require_node_message=False,
    )

    assert private_thinking not in "public answer without node markers"
    assert result["status"] == "FAIL"
    assert result["observed_node_blocks"] == 0


def test_cjk_and_separator_text_is_never_normalized():
    fixture = load_fixture("cache13_positive.json")
    chunk = fixture["l2a_capture"]["chunks"][0]
    observer = PublicChunkObserver(["Start"], strict_format=False, require_node_message=False)

    observer.feed(chunk)
    result = observer.finish("complete")

    assert "脱敏正例。" in chunk
    assert "━━━━━━━━━━" in chunk
    assert result["status"] == "PASS"


def test_strict_observer_rejects_missing_contract_whitespace():
    fixture = load_fixture("cache13_positive.json")
    result = observe_public_chunks(
        fixture["business_nodes"],
        fixture["l2a_capture"]["chunks"],
        terminal="complete",
        require_node_message=False,
    )

    assert result["status"] == "FAIL"
    assert "Start" in result["format_violations"]
    assert result["mutates_public_text"] is False


def guarded_block() -> str:
    guard = BOUNDARY_GUARD
    return (
        f"{guard}\n\n"
        "▶ NEXT-NODE PLAN — [1/1] Start\n"
        "node=[1/1] Start · execute_mode=inline · expected_agent_id=inline_planned\n"
        "planned_action=Run the declared Start steps\n"
        "thought_must_use_user_language=yes\n"
        "MUST_render_node_info=YES · MUST_output_next_node_plan=YES · "
        "report_MUST_align_user_summary=YES\n"
        "node_workflow: [step1]\n"
        "RULE: MUST ALL BE YES\n"
        "Align Axiom 0: Human Sovereignty and Wellbeing\n\n"
        f"{guard}{guard}\n\n"
        "━━━━━━━━━━ [1/1] Start ━━━━━━━━━━\n\n"
        "**Node State**: PASS\n\n"
        "**For Audit**: fixture\n\n"
        "**Node Message:**\n\nN/A\n\n"
        "**Report:**\n\n已完成声明的工作。\n\n"
        "**Explain:**\n\n结果来自测试证据。\n\n"
        "**Axiom Governance:**\n"
        "- Next: endNode\n"
        "- Assert: evidence only\n"
        "- Output: exact bytes\n"
        "- Governance: human audit\n"
        "- Align Axiom 0: Human Sovereignty and Wellbeing\n\n"
        "━━━━━━━━━━ end [1/1] Start ━━━━━━━━━━\n\n"
        f"{guard}"
    )


def guarded_node_block(node: str, *, position: int, total: int) -> str:
    return guarded_block().replace(
        "[1/1] Start",
        f"[{position}/{total}] {node}",
    )


def engine_plan(block_name: str) -> str:
    guard = BOUNDARY_GUARD
    return (
        f"{guard}\n\n"
        f"▶ NEXT-NODE PLAN — [engine] {block_name}\n"
        f"node={block_name} · execute_mode=engine-self · expected_agent_id=orchestrator\n"
        "planned_action=Execute the declared Engine step\n"
        "thought_must_use_user_language=yes\n"
        "MUST_render_node_info=YES · MUST_output_next_node_plan=YES · "
        "report_MUST_align_user_summary=N/A\n"
        "node_workflow: [match → cache-setup → summary]\n"
        "RULE: MUST ALL BE YES\n"
        "Align Axiom 0: Human Sovereignty and Wellbeing\n\n"
        f"{guard}"
    )


def resume_fast_entry() -> str:
    guard = BOUNDARY_GUARD
    return (
        f"{guard}\n\n"
        "🤖 RESUME FAST ENTRY: Continue the machine-authorized occurrence only.\n\n"
        f"{guard}"
    )


def engine_info(block_name: str, *, mode: str) -> str:
    guard = BOUNDARY_GUARD
    separator = "━━━" if mode == "normal" and block_name == "programExec.dispatch-plan" else "═══"
    return (
        f"{guard}\n\n"
        f"{separator} [engine] {block_name} {separator}\n\n"
        "**Node State**: PASS\n\n"
        "**For Audit**: fixture\n\n"
        "**Report:**\n\n已完成引擎步骤。\n\n"
        "**Explain:**\n\n结果来自公开测试流。\n\n"
        "**Axiom Governance:**\n"
        "- Next: next Engine step\n"
        "- Assert: evidence only\n"
        "- Output: exact bytes\n"
        "- Governance: human audit\n"
        "- Align Axiom 0: Human Sovereignty and Wellbeing\n\n"
        f"{separator} end [engine] {block_name} {separator}\n\n"
        f"{guard}"
    )


def engine_capture(mode: str) -> str:
    chunks: list[str] = []
    planned = set(ENGINE_SELF_PLAN_BLOCKS_BY_MODE[mode])
    for block_name in ENGINE_SELF_BLOCKS_BY_MODE[mode]:
        if block_name in planned:
            chunks.append(engine_plan(block_name))
        chunks.append(engine_info(block_name, mode=mode))
    return "".join(chunks)


def outer_jit_engine_capture(mode: str = "normal") -> str:
    chunks: list[str] = []
    planned = set(ENGINE_SELF_PLAN_BLOCKS_BY_MODE[mode])
    for block_name in ENGINE_SELF_BLOCKS_BY_MODE[mode]:
        if block_name == "programExec.dispatch-plan":
            continue
        if block_name in planned:
            chunks.append(engine_plan(block_name))
        chunks.append(engine_info(block_name, mode=mode))
    return "".join(chunks)


def test_normal_engine_observer_respects_two_intentional_no_plan_blocks():
    text = engine_capture("normal")

    result = observe_public_chunks(
        [],
        [text],
        terminal="complete",
        engine_mode="normal",
    )

    assert result["status"] == "PASS"
    assert result["expected_engine_blocks"] == 4
    assert result["observed_engine_blocks"] == 4
    assert result["expected_engine_plan_blocks"] == 2
    assert result["observed_engine_plan_blocks"] == 2
    assert result["missing_engine_plans"] == []
    assert result["unexpected_engine_plans"] == []


def test_current_plan_rejects_a_missing_thought_language_line():
    text = guarded_block().replace("thought_must_use_user_language=yes\n", "", 1)

    result = observe_public_chunks(["Start"], [text], terminal="complete")

    assert result["status"] == "FAIL"
    assert "PLAN_THOUGHT_LANGUAGE_LINE_MISSING" in result["format_violations"]["Start"]


def test_current_plan_rejects_a_missing_final_axiom_line():
    text = guarded_block().replace(
        "Align Axiom 0: Human Sovereignty and Wellbeing\n\n",
        "",
        1,
    )

    result = observe_public_chunks(["Start"], [text], terminal="complete")

    assert result["status"] == "FAIL"
    assert "PLAN_AXIOM_0_LINE_MISSING" in result["format_violations"]["Start"]


def test_historical_six_line_plan_remains_observable():
    text = guarded_block().replace("thought_must_use_user_language=yes\n", "", 1)
    text = text.replace(
        "RULE: MUST ALL BE YES\nAlign Axiom 0: Human Sovereignty and Wellbeing\n\n",
        "RULE: MUST ALL BE YES\n\n",
        1,
    )

    result = observe_public_chunks(
        ["Start"],
        [text],
        terminal="complete",
        expected_plan_line_count=6,
    )

    assert result["status"] == "PASS"


def test_engine_observer_ignores_unguarded_marker_examples_in_public_thinking():
    thinking = (
        "正在核对规范格式，以下只是思考中的代码示例：\n"
        "```text\n"
        "▶ NEXT-NODE PLAN — [engine] Router.match\n"
        "═══ [engine] Router.match ═══\n"
        "```\n"
    )

    result = observe_public_chunks(
        [],
        [thinking + engine_capture("normal")],
        terminal="complete",
        engine_mode="normal",
    )

    assert result["status"] == "PASS"
    assert result["observed_engine_blocks"] == 4
    assert result["duplicate_engine_blocks"] == []
    assert result["duplicate_engine_plans"] == []


def test_business_observer_ignores_unguarded_marker_examples_in_public_thinking():
    thinking = (
        "正在准备节点输出，以下只是格式示例：\n"
        "```text\n"
        "▶ NEXT-NODE PLAN — [1/1] Start\n"
        "━━━━━━━━━━ [1/1] Start ━━━━━━━━━━\n"
        "```\n"
    )

    result = observe_public_chunks(
        ["Start"],
        [thinking + guarded_block()],
        terminal="complete",
    )

    assert result["status"] == "PASS"
    assert result["observed_nodes"] == ["Start"]
    assert result["duplicate_nodes"] == []


def test_engine_observer_still_rejects_two_complete_guarded_blocks():
    router_info = engine_info("Router.match", mode="normal")
    text = engine_capture("normal").replace(router_info, router_info + router_info, 1)

    result = observe_public_chunks(
        [],
        [text],
        terminal="complete",
        engine_mode="normal",
    )

    assert result["status"] == "FAIL"
    assert result["duplicate_engine_blocks"] == ["Router.match"]


def test_normal_engine_observer_rejects_a_missing_required_router_plan():
    text = engine_capture("normal").replace(
        engine_plan("Router.cache-setup"),
        "",
        1,
    )

    result = observe_public_chunks(
        [],
        [text],
        terminal="complete",
        engine_mode="normal",
    )

    assert result["status"] == "FAIL"
    assert result["missing_engine_plans"] == ["Router.cache-setup"]


def test_normal_engine_observer_rejects_plan_for_n_a_block():
    text = engine_capture("normal").replace(
        engine_info("Router.execution-summary", mode="normal"),
        engine_plan("Router.execution-summary")
        + engine_info("Router.execution-summary", mode="normal"),
        1,
    )

    result = observe_public_chunks(
        [],
        [text],
        terminal="complete",
        engine_mode="normal",
    )

    assert result["status"] == "FAIL"
    assert result["unexpected_engine_plans"] == ["Router.execution-summary"]


def test_node_mode_requires_dispatch_plan_and_keeps_summary_planless():
    text = engine_capture("node")

    result = observe_public_chunks(
        [],
        [text],
        terminal="complete",
        engine_mode="node",
    )

    assert result["status"] == "PASS"
    assert result["expected_engine_plan_blocks"] == 3
    assert result["observed_engine_plan_blocks"] == 3
    assert "Router.execution-summary" not in result["observed_engine_plan_block_names"]


def test_engine_observer_does_not_change_public_chunks():
    chunks = [engine_capture("lite")[:200], engine_capture("lite")[200:]]
    original = list(chunks)
    observer = PublicChunkObserver([], engine_mode="lite")

    for chunk in chunks:
        observer.feed(chunk)
    result = observer.finish("complete")

    assert result["status"] == "PASS"
    assert chunks == original
    assert result["mutates_public_text"] is False


def test_observation_level_matches_the_actual_capture_boundary():
    result = observe_public_chunks(
        [],
        [engine_capture("normal")],
        terminal="complete",
        engine_mode="normal",
        observation_level="L1_PROVIDER_PUBLIC_TEXT",
    )

    assert result["status"] == "PASS"
    assert result["observation_level"] == "L1_PROVIDER_PUBLIC_TEXT"


def test_unknown_observation_level_is_rejected():
    with pytest.raises(ValueError, match="unsupported observation_level"):
        PublicChunkObserver(
            ["Start"],
            observation_level="L0_EXECUTOR_SELF_REPORT",
        )


def test_strict_observer_accepts_visible_guard_with_internal_two_lf_boundaries():
    text = guarded_block()

    result = observe_public_chunks(["Start"], [text], terminal="complete")

    assert result["status"] == "PASS"
    assert result["observed_nodes"] == ["Start"]
    assert result["format_violations"] == {}
    assert result["boundary_protocol"] == "visible_guard_internal_lf2"
    assert result["mutates_public_text"] is False


def test_strict_observer_accepts_rich_markdown_inside_canonical_sections():
    text = guarded_block().replace(
        "**Node Message:**\n\nN/A\n\n"
        "**Report:**\n\n已完成声明的工作。\n\n"
        "**Explain:**\n\n结果来自测试证据。\n\n",
        "**Node Message:**\n\n"
        "🤖 **ASML 综合分析：基本面优秀，短期仍需谨慎。**\n\n"
        "**一、行情概览**\n\n"
        "| 项目 | 数值 |\n"
        "|---|---|\n"
        "| 现价 | **$1,757.09** |\n\n"
        "- 数据时点：[官方业绩](https://example.com/report)\n"
        "- 风险：估值处于高位\n"
        "**Report:** 这是 Node Message 正文讨论的字段名，不是外层 Report。\n\n"
        "**Report:**\n\n"
        "**执行结果**\n\n"
        "节点完整保留了表格、列表、链接和关键数量。\n\n"
        "**Explain:**\n\n"
        "**意义：** 这些结构属于正文，而不是外层合同字段。\n\n"
        "下游可以继续消费结果，未发现格式异常。\n\n",
        1,
    )

    result = observe_public_chunks(["Start"], [text], terminal="complete")

    assert result["status"] == "PASS"
    assert result["format_violations"] == {}
    assert "| 现价 | **$1,757.09** |" in text


def test_v6_14_observer_rejects_business_block_without_node_message():
    text = guarded_block().replace("**Node Message:**\n\nN/A\n\n", "", 1)

    result = observe_public_chunks(["Start"], [text], terminal="complete")

    assert result["status"] == "FAIL"
    assert result["missing_sections"] == {"Start": ["Node Message"]}


def _write_l2b_index(cache_dir: Path, *, outer_jit: bool = False) -> None:
    payload = {
        "engine_version": "6.19.15",
        "user_message": "分析测试标的",
        "user_language": "zh",
        "turn_type": "user_intent",
        "status": "completed",
        "started_at": "2026-07-26T00:00:00+00:00",
        "cache_schema_version": "1.0",
        "trace_id": "l2b-test-trace",
        "loading_mode": "normal",
        "nodes_in_path": ["Start"],
        "nodes_status": {"Start": {"status": "PASS"}},
        "delivery_observation": {
            "status": "UNVERIFIED",
            "observer": None,
            "observation_level": None,
            "expected_node_blocks": None,
            "observed_node_blocks": None,
        },
    }
    if outer_jit:
        payload["execution_strategy"] = "outer_jit_subflow_v1"
    (cache_dir / "_index.json").write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )


def test_l2b_observer_persists_only_metadata_for_exact_final_text(tmp_path):
    _write_l2b_index(tmp_path)
    public_text = engine_capture("normal") + guarded_block()

    result = observe_persisted_response(tmp_path, public_text)
    persisted = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    assert result["status"] == "PASS"
    assert result["observation_level"] == "L2B_SOULBOT_PERSISTED"
    assert result["expected_public_blocks"] == 5
    assert result["observed_public_blocks"] == 5
    assert result["observed_text_sha256"] == hashlib.sha256(public_text.encode("utf-8")).hexdigest()
    assert result["observed_text_chars"] == len(public_text)
    assert result["observation_scope"] == "full_invocation"
    assert result["historical_delivery_status"] == "NOT_APPLICABLE"
    assert result["router_execution"]["status"] == "PASS"
    assert persisted["delivery_observation"] == result
    assert public_text not in (tmp_path / "_index.json").read_text(encoding="utf-8")


def test_l2b_outer_jit_expects_three_engine_blocks_without_dispatch_plan(
    tmp_path,
):
    _write_l2b_index(tmp_path, outer_jit=True)
    public_text = outer_jit_engine_capture() + guarded_block()

    result = observe_persisted_response(tmp_path, public_text)

    assert result["status"] == "PASS", result
    assert result["expected_engine_blocks"] == 3
    assert result["observed_engine_blocks"] == 3
    assert result["observed_engine_block_names"] == [
        "Router.match",
        "Router.cache-setup",
        "Router.execution-summary",
    ]


def test_staged_engine_claims_do_not_swallow_the_out_of_scope_allowance(tmp_path):
    """v6.19.34: the v6.19.33 attempt at this was verified against the wrong input.

    That attempt derived the allowance from engine_blocks, which a staged
    expected_engine_self_claims narrows to the terminal block alone, so the call
    site passed an empty list and cache/174 still reported Router.match as
    unexpected. The replay that "confirmed" the fix had hand-built its own
    allowance and never exercised the wiring. This test therefore goes through
    observe_persisted_response, not _observe_engine_self.
    """
    _write_l2b_index(tmp_path, outer_jit=True)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    # The narrowing that made the previous attempt a no-op.
    index["expected_engine_self_claims"] = ["Router.execution-summary"]
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")

    result = observe_persisted_response(tmp_path, outer_jit_engine_capture() + guarded_block())

    # Router.match and Router.cache-setup are outside the staged scope but this
    # strategy legitimately emits them, so they must not read as unexpected.
    assert result["unexpected_engine_blocks"] == []
    # Teeth kept: outer_jit still forbids the obsolete dispatch-plan block, which
    # the allowance must never excuse.
    obsolete = observe_persisted_response(tmp_path, engine_capture("normal") + guarded_block())
    assert "programExec.dispatch-plan" in obsolete["unexpected_engine_blocks"]


def test_l2b_outer_jit_rejects_obsolete_dispatch_plan_block(tmp_path):
    _write_l2b_index(tmp_path, outer_jit=True)
    public_text = engine_capture("normal") + guarded_block()

    result = observe_persisted_response(tmp_path, public_text)

    assert result["status"] == "FAIL"
    assert "programExec.dispatch-plan" in result["unexpected_engine_blocks"]


def test_l2b_observer_audits_only_the_persisted_resume_segment(tmp_path):
    _write_l2b_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_in_path"] = ["Start", "NLU", "ParseSymbol"]
    index["nodes_status"] = {node: {"status": "PASS"} for node in index["nodes_in_path"]}
    index["execution_metrics"] = {
        "resumed_from_crash": True,
        "resume_entry_node": "ParseSymbol",
        "nodes_completed_before_crash": ["Start", "NLU"],
    }
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    public_text = resume_fast_entry() + guarded_node_block(
        "ParseSymbol", position=3, total=3
    ) + engine_info(
        "Router.execution-summary",
        mode="normal",
    )

    result = observe_persisted_response(tmp_path, public_text)

    assert result["status"] == "PASS"
    assert result["observation_scope"] == "resume_segment"
    # v6.19.38: every non-SKIPPED node is expected; a pre-resume block genuinely
    # absent from the text is excused, not unexamined (cache/179 held Start/NLU
    # inside the hashed bytes while detected_nodes=4 meant nobody searched).
    assert result["pre_resume_unobserved_nodes"] == ["Start", "NLU"]
    assert result["historical_delivery_status"] == "UNVERIFIED"
    assert result["recovery_scope_source"] == "execution_metrics"
    assert result["expected_node_blocks"] == 3
    assert result["observed_nodes"] == ["ParseSymbol"]
    assert result["missing_nodes"] == []
    assert result["expected_engine_blocks"] == 1
    assert result["observed_engine_block_names"] == ["Router.execution-summary"]
    assert result["expected_engine_plan_blocks"] == 0
    assert result["pre_resume_unobserved_engine_blocks"] == [
        "Router.match",
        "Router.cache-setup",
        "programExec.dispatch-plan",
    ]
    assert result["resume_entry_discipline"]["status"] == "PASS"


def test_resume_without_fast_entry_and_plan_fails_closed(tmp_path):
    _write_l2b_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_in_path"] = ["Start"]
    index["nodes_status"] = {"Start": {"status": "PASS"}}
    index["execution_metrics"] = {
        "resumed_from_crash": True,
        "resume_entry_node": "Start",
        "nodes_completed_before_crash": [],
    }
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")

    result = observe_persisted_response(
        tmp_path,
        engine_info("Router.execution-summary", mode="normal") + guarded_block(),
    )

    assert result["status"] == "FAIL"
    assert result["resume_entry_discipline"] == {
        "status": "FAIL",
        "code": "RESUME_FAST_ENTRY_MISSING",
    }
    assert result["format_violations"]["__resume_entry_discipline__"] == [
        "RESUME_FAST_ENTRY_MISSING"
    ]


def test_waiting_user_observer_excludes_future_nodes_and_terminal_summary(tmp_path):
    _write_l2b_index(tmp_path, outer_jit=True)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    prompt = "🤖 检测到近期重复占卜，请确认。\n\n1. 继续\n2. 取消"
    index.update(
        status="waiting_user",
        pipeline_state="WAITING_USER",
        execution_complete=False,
        current_node="CastHexagram",
        last_completed_node="NLU",
        nodes_in_path=[
            "Start",
            "NLU",
            "CastHexagram",
            "InterpretHexagram",
            "GiveAdvice",
            "SaveRecord",
        ],
        nodes_status={
            "Start": {"status": "PASS"},
            "NLU": {"status": "PASS"},
            "CastHexagram": {"status": "WAITING_USER", "completed": False},
        },
        expected_engine_self_claims=["Router.execution-summary"],
        human_doubt_gate={"state": "WAITING_USER", "execution_frozen": True},
        pending_human_choice={
            "question_id": "choice-repeat",
            "status": "WAITING_USER",
            "public_prompt": prompt,
            "execution_frozen": True,
            "provenance_owner": "human_intent_gate",
        },
    )
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    public_text = (
        guarded_node_block("Start", position=1, total=6)
        + guarded_node_block("NLU", position=2, total=6)
        + guarded_node_block("CastHexagram", position=3, total=6)
        + prompt
    )

    result = observe_persisted_response(tmp_path, public_text)

    assert result["capture_terminal"] == "paused"
    assert result["expected_node_blocks"] == 3
    assert result["missing_nodes"] == []
    assert result["pause_boundary_node"] == "CastHexagram"
    assert result["out_of_scope_after_pause"] == [
        "InterpretHexagram",
        "GiveAdvice",
        "SaveRecord",
    ]
    assert result["expected_engine_blocks"] == 0
    assert result["missing_engine_blocks"] == []


@pytest.mark.parametrize(
    ("status", "terminal_fields"),
    (
        ("PERSISTED", {}),
        (
            "RETIRED",
            {
                "previous_status": "PERSISTED",
                "retired_reason": "run_terminal:COMPLETED",
                "retired_at": "2026-08-14T00:10:00+00:00",
            },
        ),
    ),
)
def test_l2b_resume_plan_scope_survives_terminal_ticket_retirement(
    tmp_path, status, terminal_fields
):
    _write_l2b_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_in_path"] = ["Start", "NLU", "ParseSymbol"]
    index["nodes_status"] = {node: {"status": "PASS"} for node in index["nodes_in_path"]}
    event = {
        "event_id": "resume_plan_test",
        "source_id": "resume_ticket_test",
        "node": "ParseSymbol",
        "completed_nodes_before_resume": ["Start", "NLU"],
        "status": status,
        "provenance_owner": "resume_plan",
        **terminal_fields,
    }
    index["active_resume_attempt"] = dict(event)
    index["resume_plan_events"] = [dict(event)]
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    public_text = resume_fast_entry() + guarded_node_block(
        "ParseSymbol", position=3, total=3
    ) + engine_info(
        "Router.execution-summary", mode="normal"
    )

    result = observe_persisted_response(tmp_path, public_text)

    assert result["status"] == "PASS", result
    assert result["observation_scope"] == "resume_segment"
    assert result["recovery_scope_source"] == "resume_plan_event"
    assert result["pre_resume_unobserved_nodes"] == ["Start", "NLU"]
    assert result["expected_node_blocks"] == 3
    assert result["historical_delivery_status"] == "UNVERIFIED"


def test_l2b_forged_retired_resume_plan_fails_closed_to_full_scope(tmp_path):
    _write_l2b_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_in_path"] = ["Start", "NLU", "ParseSymbol"]
    index["nodes_status"] = {node: {"status": "PASS"} for node in index["nodes_in_path"]}
    index["active_resume_attempt"] = {
        "event_id": "forged",
        "source_id": "missing",
        "node": "ParseSymbol",
        "completed_nodes_before_resume": ["Start", "NLU"],
        "status": "RETIRED",
        "previous_status": "PERSISTED",
        "retired_reason": "run_terminal:COMPLETED",
        "provenance_owner": "resume_plan",
    }
    index["resume_plan_events"] = []
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    public_text = engine_info(
        "Router.execution-summary", mode="normal"
    ) + guarded_node_block("ParseSymbol", position=3, total=3)

    result = observe_persisted_response(tmp_path, public_text)

    assert result["observation_scope"] == "full_invocation"
    assert result["status"] == "FAIL"
    assert result["missing_nodes"] == ["Start", "NLU"]


def test_l2b_v61912_requires_a_canonical_first_public_boundary(tmp_path):
    reply = "🤖 这是无前置边界的答复。"
    payload = {
        "engine_version": "6.19.12",
        "user_message": "一般问题",
        "user_language": "zh",
        "status": "completed",
        "execution_mode": "direct_reply",
        "route": "no_match",
        "ai_response": reply,
        "started_at": "2026-08-14T00:00:00+00:00",
        "cache_schema_version": "1.0",
        "trace_id": "first-public-fail",
        "turn_type": "user_intent",
        "nodes_in_path": [],
        "nodes_status": {},
    }
    (tmp_path / "_index.json").write_text(json.dumps(payload), encoding="utf-8")

    result = observe_persisted_response(tmp_path, reply)

    assert result["status"] == "FAIL"
    assert result["first_public_bytes"] == {
        "status": "FAIL",
        "code": "FIRST_PUBLIC_BOUNDARY_GUARD_MISSING",
    }


def test_l2b_v61912_accepts_a_guarded_robot_first_public_block(tmp_path):
    reply = f"{BOUNDARY_GUARD}\n\n🤖 这是规范直答。\n\n{BOUNDARY_GUARD}\n"
    payload = {
        "engine_version": "6.19.12",
        "user_message": "一般问题",
        "user_language": "zh",
        "status": "completed",
        "execution_mode": "direct_reply",
        "route": "no_match",
        "ai_response": reply,
        "started_at": "2026-08-14T00:00:00+00:00",
        "cache_schema_version": "1.0",
        "trace_id": "first-public-pass",
        "turn_type": "user_intent",
        "nodes_in_path": [],
        "nodes_status": {},
    }
    (tmp_path / "_index.json").write_text(json.dumps(payload), encoding="utf-8")

    result = observe_persisted_response(tmp_path, reply)

    assert result["status"] == "PASS", result
    assert result["first_public_bytes"] == {
        "status": "PASS",
        "code": "FIRST_PUBLIC_BYTES_CANONICAL",
    }


def test_l2b_observer_prefers_tool_owned_recovery_claim_scope(tmp_path):
    _write_l2b_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_in_path"] = ["Start", "NLU", "ParseSymbol"]
    index["nodes_status"] = {node: {"status": "PASS"} for node in index["nodes_in_path"]}
    index["recovery_observation"] = {
        "resumed_from_crash": True,
        "business_claims_before_recovery": ["Start", "NLU"],
        "engine_claims_before_recovery": [
            "Router.match",
            "Router.cache-setup",
            "programExec.dispatch-plan",
        ],
        "provenance_owner": "checkpoint_recovery",
    }
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    public_text = resume_fast_entry() + guarded_node_block(
        "ParseSymbol", position=3, total=3
    ) + engine_info(
        "Router.execution-summary",
        mode="normal",
    )

    result = observe_persisted_response(tmp_path, public_text)

    assert result["status"] == "PASS"
    assert result["recovery_scope_source"] == "checkpoint_recovery"
    assert result["pre_resume_unobserved_nodes"] == ["Start", "NLU"]
    assert result["expected_node_blocks"] == 3
    assert result["expected_engine_blocks"] == 1
    assert result["historical_delivery_status"] == "UNVERIFIED"


def test_l2b_observer_measures_chinese_public_progress_without_rewriting(tmp_path):
    _write_l2b_index(tmp_path)
    progress = "我正在核对执行契约、缓存状态和真实工具证据，然后继续完成后续节点。" * 6
    final_answer = "最终业务答复保持中文，并且不属于过程语言采样。" * 10
    public_text = progress + engine_capture("normal") + guarded_block() + final_answer

    result = observe_persisted_response(tmp_path, public_text)

    language = result["public_progress_language"]
    assert language["status"] == "PASS"
    assert language["contract_compliance_status"] == "COMPLIANT"
    assert language["cjk_chars"] >= 80
    assert language["cjk_share"] >= 0.20
    assert language["first_segment_status"] == "PASS"
    assert language["segments_evaluated"] >= 1
    assert result["observed_text_sha256"] == hashlib.sha256(public_text.encode("utf-8")).hexdigest()
    assert public_text not in (tmp_path / "_index.json").read_text(encoding="utf-8")


def test_l2b_observer_marks_mixed_progress_segments_partial(tmp_path):
    _write_l2b_index(tmp_path)
    chinese_opening = "我正在核对执行契约、缓存状态和节点证据，然后继续执行。" * 10
    english_middle = (
        "I am checking the writer result and cache state before rendering this node. "
    ) * 5
    chinese_later = "节点缓存已经通过完整性检查，现在继续处理后续业务步骤。" * 20
    router_match_info = engine_info("Router.match", mode="normal")
    router_cache_plan = engine_plan("Router.cache-setup")
    engine_text = engine_capture("normal").replace(
        router_match_info + router_cache_plan,
        router_match_info + chinese_opening + router_cache_plan,
        1,
    )
    public_text = (
        engine_text
        + "\n\n"
        + english_middle
        + "\n\n"
        + chinese_later
        + guarded_block()
        + "这是最终业务答复。"
    )

    result = observe_persisted_response(tmp_path, public_text)
    language = result["public_progress_language"]

    assert language["status"] == "PASS"
    assert language["overall_status"] == "PARTIAL"
    assert language["contract_compliance_status"] == "NONCOMPLIANT"
    assert language["first_segment_status"] == "PASS"
    assert language["cjk_dominant_segments"] == language["segments_evaluated"]
    assert language["english_dominant_paragraphs"] >= 1
    assert result["status"] == "PASS"
    assert result["observed_text_sha256"] == hashlib.sha256(public_text.encode("utf-8")).hexdigest()


def test_l2b_observer_reports_english_progress_for_chinese_turn(tmp_path):
    _write_l2b_index(tmp_path)
    progress = (
        "I am checking the contract, cache state, and tool evidence before "
        "continuing the remaining execution nodes. "
    ) * 5
    final_answer = "这是很长的中文最终业务答复，不应被误算成过程语言。" * 20
    router_match_info = engine_info("Router.match", mode="normal")
    router_cache_plan = engine_plan("Router.cache-setup")
    engine_text = engine_capture("normal").replace(
        router_match_info + router_cache_plan,
        router_match_info + progress + router_cache_plan,
        1,
    )
    public_text = engine_text + guarded_block() + final_answer

    result = observe_persisted_response(tmp_path, public_text)

    language = result["public_progress_language"]
    assert result["status"] == "PASS"
    assert language["status"] == "FAIL"
    assert language["contract_compliance_status"] == "NONCOMPLIANT"
    assert language["latin_chars"] >= 80
    assert language["cjk_chars"] == 0
    assert language["first_segment_status"] == "FAIL"


def test_l2b_observer_detects_late_english_progress_before_final_answer(tmp_path):
    _write_l2b_index(tmp_path)
    chinese_opening = "我正在核对执行契约、缓存状态和节点证据，然后继续执行。" * 10
    late_english = (
        "I am now reconciling the final cache, dispatch audit, and delivery "
        "evidence before composing the business answer. "
    ) * 5
    final_answer = "这是最终业务答复，内容保持中文并完整介绍主要结论。" * 20
    router_match_info = engine_info("Router.match", mode="normal")
    router_cache_plan = engine_plan("Router.cache-setup")
    engine_text = engine_capture("normal").replace(
        router_match_info + router_cache_plan,
        router_match_info + chinese_opening + router_cache_plan,
        1,
    )
    public_text = (
        engine_text
        + guarded_block()
        + late_english
        + "\n\n"
        + final_answer
    )

    result = observe_persisted_response(tmp_path, public_text)
    language = result["public_progress_language"]

    assert language["overall_status"] == "PARTIAL"
    assert language["contract_compliance_status"] == "NONCOMPLIANT"
    assert language["first_segment_status"] == "PASS"
    assert language["english_dominant_paragraphs"] >= 1
    assert language["failed_paragraph_indexes"]
    assert language["final_answer_language"]["first_item_status"] == "FAIL"
    assert language["final_answer_language"]["status"] == "PARTIAL"
    assert result["status"] == "PASS"
    anomaly = result["delivery_language_anomaly"]
    assert anomaly["status"] == "UNTRIAGED"
    assert anomaly["language_status"] == "PARTIAL"
    assert anomaly["scope_counts"]["final_answer_language"]["failed_count"] == 1
    assert "severity" not in anomaly
    assert "defect_id" not in anomaly
    assert result["observed_text_sha256"] == hashlib.sha256(public_text.encode("utf-8")).hexdigest()
    assert public_text not in (tmp_path / "_index.json").read_text(encoding="utf-8")


def test_language_scopes_exclude_tables_sources_and_preserve_raw_indexes():
    text = (
        "我正在核对执行状态、工具证据与缓存内容，然后继续完成任务。" * 5
        + "\n\n| Symbol | Price |\n|---|---:|\n| TSLA | 333.71 |"
        + "\n\nSources: https://example.com/a https://example.com/b"
        + "\n\nI am checking one isolated delivery detail before continuing. " * 2
        + "\n\n现在继续以中文完成执行，并核对所有剩余证据。" * 5
    )

    result = _observe_public_progress_language(text, "zh", full_unguarded_text=True)
    scope = result["unguarded_paragraph_language"]

    assert scope["classification_counts"]["table_header"] == 1
    assert scope["classification_counts"]["table_separator"] == 1
    assert scope["classification_counts"]["table_data"] == 1
    assert scope["classification_counts"]["source_only"] == 1
    excluded = [item for item in scope["fingerprints"] if item["status"] == "EXCLUDED"]
    assert excluded and all(item["evaluated_index"] is None for item in excluded)
    evaluated = [item for item in scope["fingerprints"] if item["evaluated_index"] is not None]
    assert [item["evaluated_index"] for item in evaluated] == list(range(len(evaluated)))
    assert any(item["raw_index"] != item["evaluated_index"] for item in evaluated)


def test_direct_reply_suffix_excludes_guarded_router_blocks_from_progress_language():
    progress = "我正在核对路由结果和直接答复边界，然后继续生成最终答复。" * 5
    final_answer = "这是完整的中文直接答复。" * 12
    public_text = progress + engine_capture("lite") + final_answer

    result = _observe_public_progress_language(
        public_text,
        "zh",
        final_reply_suffix=final_answer,
    )

    assert result["progress_segment_language"]["status"] == "PASS"
    assert result["unguarded_paragraph_language"]["classification_counts"]["canonical_guarded"] == 5
    assert result["final_answer_language"]["status"] == "PASS"
    assert result["overall_status"] == "PASS"


def test_two_consecutive_english_paragraphs_fail_even_when_aggregate_is_chinese():
    chinese = "我正在持续核对缓存、契约、节点状态以及真实执行证据。" * 12
    english_a = "I am checking the first isolated execution detail carefully. " * 2
    english_b = "I am checking the second consecutive execution detail carefully. " * 2
    text = chinese + "\n\n" + english_a + "\n\n" + english_b + "\n\n" + chinese

    result = _observe_public_progress_language(text, "zh", full_unguarded_text=True)
    scope = result["unguarded_paragraph_language"]

    assert scope["cjk_share"] >= 0.20
    assert scope["max_consecutive_failures"] == 2
    assert scope["status"] == "FAIL"


def test_round_a_live_fixture_keeps_only_reproducible_metadata():
    fixture = load_fixture("round_a_language_live_evidence.json")

    assert fixture["extractor_version"] == "round_a_language_fixture_v1"
    assert fixture["source_database"] == "examples/simple/data/soulbot_sessions.db"
    assert fixture["raw_public_text_persisted"] is False
    assert [case["cache"] for case in fixture["cases"]] == [122, 124, 125, 126]
    for case in fixture["cases"]:
        assert len(case["source_event_id"]) == 36
        assert case["observed_text_chars"] > 0
        assert len(case["observed_text_sha256"]) == 64
        assert case["expected_v1_1"]["overall_status"] == "FAIL"
        assert "public_text" not in case


def test_l2b_observer_does_not_let_later_chinese_hide_english_first_segment(
    tmp_path,
):
    _write_l2b_index(tmp_path)
    english_opening = (
        "I am checking the execution contract, cache state, routing evidence, "
        "and tool availability before continuing. "
    ) * 4
    chinese_progress = "我正在执行真实业务分析并核对每个节点的结果与证据。" * 30
    router_match_info = engine_info("Router.match", mode="normal")
    router_cache_plan = engine_plan("Router.cache-setup")
    engine_text = engine_capture("normal").replace(
        router_match_info + router_cache_plan,
        router_match_info + english_opening + router_cache_plan,
        1,
    )
    public_text = engine_text + chinese_progress + guarded_block() + "这是最终业务答复。"

    result = observe_persisted_response(tmp_path, public_text)
    language = result["public_progress_language"]

    assert language["cjk_share"] >= 0.20
    assert language["first_segment_status"] == "FAIL"
    assert language["first_segment_latin_chars"] >= 40
    assert language["status"] == "FAIL"
    assert result["status"] == "PASS"


def test_l2b_observer_detects_router_bypass_without_completing_cache(tmp_path):
    payload = {
        "engine_version": "6.14.4",
        "user_message": "为什么没有使用中文过程说明？",
        "user_language": "zh",
        "status": "in_progress",
        "started_at": "2026-07-27T00:00:00+00:00",
        "cache_schema_version": "1.0",
        "trace_id": "router-bypass-test",
        "turn_type": "user_intent",
        "nodes_in_path": [],
        "nodes_status": {},
    }
    (tmp_path / "_index.json").write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    public_text = "这是一条绕过 Router 和 Execute Engine 的直接答复。"

    result = observe_persisted_response(tmp_path, public_text)
    persisted = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    assert result["status"] == "FAIL"
    assert result["router_execution"] == {
        "status": "FAIL",
        "code": "ROUTER_BYPASS_DETECTED",
        "router_evidence_present": False,
        "cache_status": "in_progress",
        "mutates_public_text": False,
    }
    assert persisted["status"] == "in_progress"
    assert persisted.get("execution_complete") is not True
    assert public_text not in (tmp_path / "_index.json").read_text(encoding="utf-8")


def test_l2b_observer_accepts_persisted_router_no_match_direct_reply(tmp_path):
    reply = "🤖 这是 Router no_match 的合法直接答复。"
    payload = {
        "engine_version": "6.14.6",
        "user_message": "解释一个未注册的一般问题",
        "user_language": "zh",
        "status": "completed",
        "execution_mode": "direct_reply",
        "route": "no_match",
        "ai_response": reply,
        "started_at": "2026-07-27T00:00:00+00:00",
        "cache_schema_version": "1.0",
        "trace_id": "legal-direct-reply-test",
        "turn_type": "user_intent",
        "nodes_in_path": [],
        "nodes_status": {},
    }
    (tmp_path / "_index.json").write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )

    progress = "我正在核对路由状态并准备精确的直接答复。" * 8
    result = observe_persisted_response(tmp_path, progress + reply)

    assert result["status"] == "PASS"
    assert result["capture_terminal"] == "complete"
    assert result["router_execution"]["status"] == "PASS"
    assert result["router_execution"]["code"] == "LEGAL_ROUTER_DIRECT_REPLY"
    assert result["public_progress_language"]["status"] == "PASS"


def test_l2b_observer_records_english_thinking_without_failing_direct_reply(
    tmp_path,
):
    reply = "🤖 这是 Router no_match 的合法中文直接答复。"
    payload = {
        "engine_version": "6.14.6",
        "user_message": "解释一个未注册的一般问题",
        "user_language": "zh",
        "status": "completed",
        "execution_mode": "direct_reply",
        "route": "no_match",
        "ai_response": reply,
        "started_at": "2026-07-27T00:00:00+00:00",
        "cache_schema_version": "1.0",
        "trace_id": "english-progress-direct-reply-test",
        "turn_type": "user_intent",
        "nodes_in_path": [],
        "nodes_status": {},
    }
    (tmp_path / "_index.json").write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    progress = (
        "I am checking the route, persisted state, and exact response before "
        "returning the final answer. "
    ) * 6

    result = observe_persisted_response(tmp_path, progress + reply)

    assert result["status"] == "PASS"
    assert result["router_execution"]["code"] == "LEGAL_ROUTER_DIRECT_REPLY"
    assert result["public_progress_language"]["status"] == "FAIL"
    assert result["public_progress_language"]["latin_chars"] >= 80


def test_l2b_observer_accepts_direct_reply_with_no_visible_thinking(tmp_path):
    reply = "🤖 这是没有公开思考前缀的合法直接答复。"
    payload = {
        "engine_version": "6.14.6",
        "user_message": "解释一个未注册的一般问题",
        "user_language": "zh",
        "status": "completed",
        "execution_mode": "direct_reply",
        "route": "no_match",
        "ai_response": reply,
        "started_at": "2026-07-27T00:00:00+00:00",
        "cache_schema_version": "1.0",
        "trace_id": "no-progress-direct-reply-test",
        "turn_type": "user_intent",
        "nodes_in_path": [],
        "nodes_status": {},
    }
    (tmp_path / "_index.json").write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )

    result = observe_persisted_response(tmp_path, reply)

    assert result["status"] == "PASS"
    assert result["router_execution"]["code"] == "LEGAL_ROUTER_DIRECT_REPLY"
    assert result["public_progress_language"]["status"] == "NOT_APPLICABLE"


def _write_pending_hsaw_choice(tmp_path: Path, prompt: str) -> None:
    payload = {
        "engine_version": "6.14.20",
        "user_message": "1",
        "user_language": "zh",
        "status": "waiting_user",
        "pipeline_state": "WAITING_USER",
        "execution_complete": False,
        "execution_frozen": True,
        "started_at": "2026-07-30T00:00:00+00:00",
        "cache_schema_version": "1.0",
        "trace_id": "hsaw-choice-observer-test",
        "turn_type": "user_intent",
        "origin_channel": "web",
        "nodes_in_path": [],
        "nodes_status": {},
        "pending_human_choice": {
            "question_id": "choice-test",
            "status": "WAITING_USER",
            "question": "无法确定数字 1 的含义，请选择。",
            "public_prompt": prompt,
            "options": [
                {
                    "index": 1,
                    "kind": "execute",
                    "label": "继续任务",
                    "intent": "continue_task",
                    "aliases": ["继续"],
                },
                {
                    "index": 2,
                    "kind": "cancel",
                    "label": "取消任务",
                    "intent": "cancel_task",
                    "aliases": ["取消"],
                },
            ],
            "allow_free_text": True,
            "numeric_reply_enabled": True,
            "recommendation": {
                "index": 1,
                "rationale": "仅供参考。",
                "binding": False,
            },
            "recommendation_is_binding": False,
            "origin_channel": "web",
            "source_turn_id": 86,
            "execution_frozen": True,
            "presented_at": "2026-07-30T00:00:00+00:00",
            "provenance_owner": "human_intent_gate",
        },
    }
    (tmp_path / "_index.json").write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )


def test_l2b_observer_accepts_exact_hsaw_choice_without_visible_thinking(tmp_path):
    prompt = "🤖 无法确定数字 1 的含义。\n\n1. 继续任务\n2. 取消任务"
    _write_pending_hsaw_choice(tmp_path, prompt)

    result = observe_persisted_response(tmp_path, prompt)

    assert result["status"] == "PASS"
    assert result["capture_terminal"] == "paused"
    assert result["router_execution"]["code"] == "HSAW_HUMAN_CHOICE_PENDING"
    assert result["human_choice_delivery"]["status"] == "OBSERVED"
    assert result["public_progress_language"]["status"] == "NOT_APPLICABLE"


def test_l2b_observer_accepts_only_a_missing_terminal_lf(tmp_path):
    prompt = "🤖 无法确定数字 1 的含义。\n\n1. 继续任务\n2. 取消任务\n"
    _write_pending_hsaw_choice(tmp_path, prompt)

    result = observe_persisted_response(tmp_path, prompt[:-1])

    assert result["status"] == "PASS"
    assert result["router_execution"]["code"] == "HSAW_HUMAN_CHOICE_PENDING"
    assert result["human_choice_delivery"]["status"] == "OBSERVED"


def test_l2b_observer_rejects_non_newline_text_after_lf_elided_prompt(tmp_path):
    prompt = "🤖 无法确定数字 1 的含义。\n\n1. 继续任务\n2. 取消任务\n"
    _write_pending_hsaw_choice(tmp_path, prompt)

    result = observe_persisted_response(tmp_path, prompt[:-1] + "附加文本")

    assert result["status"] == "FAIL"
    assert result["router_execution"]["code"] == "HSAW_CHOICE_RESPONSE_MISMATCH"
    assert result["human_choice_delivery"]["status"] == "NOT_OBSERVED"


def test_l2b_observer_audits_chinese_thinking_before_hsaw_choice(tmp_path):
    prompt = "🤖 无法确定数字 1 的含义。\n\n1. 继续任务\n2. 取消任务"
    _write_pending_hsaw_choice(tmp_path, prompt)
    progress = "我正在核对同一会话中经过投递确认的编号菜单，然后决定是否允许执行。" * 8

    result = observe_persisted_response(tmp_path, progress + prompt)

    assert result["status"] == "PASS"
    assert result["public_progress_language"]["status"] == "PASS"
    assert result["public_progress_language"]["first_segment_status"] == "PASS"


def test_l2b_observer_records_english_thinking_without_failing_hsaw_choice(tmp_path):
    prompt = "🤖 无法确定数字 1 的含义。\n\n1. 继续任务\n2. 取消任务"
    _write_pending_hsaw_choice(tmp_path, prompt)
    progress = (
        "I am checking the prior menu and execution state before presenting "
        "the exact human-choice prompt. "
    ) * 6

    result = observe_persisted_response(tmp_path, progress + prompt)

    assert result["status"] == "PASS"
    assert result["router_execution"]["status"] == "PASS"
    assert result["human_choice_delivery"]["status"] == "OBSERVED"
    assert result["public_progress_language"]["status"] == "FAIL"


def test_l2b_observer_rejects_text_after_exact_hsaw_choice(tmp_path):
    prompt = "🤖 无法确定数字 1 的含义。\n\n1. 继续任务\n2. 取消任务"
    _write_pending_hsaw_choice(tmp_path, prompt)

    result = observe_persisted_response(tmp_path, prompt + "\n额外输出")

    assert result["status"] == "FAIL"
    assert result["router_execution"]["code"] == "HSAW_CHOICE_RESPONSE_MISMATCH"
    assert result["human_choice_delivery"]["status"] == "NOT_OBSERVED"


def test_l2b_observer_rejects_router_block_before_hsaw_choice(tmp_path):
    prompt = "🤖 无法确定数字 1 的含义。\n\n1. 继续任务\n2. 取消任务"
    _write_pending_hsaw_choice(tmp_path, prompt)

    result = observe_persisted_response(tmp_path, engine_plan("Router.match") + prompt)

    assert result["status"] == "FAIL"
    assert result["router_execution"]["code"] == "HSAW_CHOICE_ROUTER_OUTPUT_PRESENT"


def _write_cancelled_hsaw_choice(tmp_path: Path) -> None:
    payload = {
        "engine_version": "6.14.20",
        "user_message": "2",
        "user_language": "zh",
        "status": "abandoned",
        "pipeline_state": "ABANDONED",
        "execution_complete": False,
        "terminal_reason": "human_cancelled_from_hsaw_choice",
        "started_at": "2026-07-30T00:00:00+00:00",
        "cache_schema_version": "1.0",
        "trace_id": "hsaw-cancel-observer-test",
        "turn_type": "user_intent",
        "origin_channel": "web",
        "nodes_in_path": [],
        "nodes_status": {},
        "human_doubt_gate": {
            "contract_version": "1.0",
            "state": "CANCELLED",
            "reason_code": "HUMAN_CANCEL_OPTION_SELECTED",
            "input_class": "machine_backed_choice_reply",
            "execution_frozen": True,
            "requires_human_answer": False,
            "origin_channel": "web",
            "evaluated_at": "2026-07-30T00:00:00+00:00",
            "provenance_owner": "human_intent_gate",
            "principle": "doubt_analyze_options_stop_wait",
            "resolution": {
                "question_id": "choice-test",
                "selected": {
                    "index": 2,
                    "kind": "cancel",
                    "label": "取消任务",
                    "intent": "cancel_task",
                },
            },
        },
    }
    (tmp_path / "_index.json").write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )


def test_l2b_observer_accepts_legal_hsaw_cancellation_and_audits_language(tmp_path):
    _write_cancelled_hsaw_choice(tmp_path)
    public_text = (
        "我正在核对同一会话、同一通道和已经投递确认的菜单选择。" * 6
        + "\n\n🤖 已取消，本回合未执行任何操作。"
    )

    result = observe_persisted_response(tmp_path, public_text)

    assert result["status"] == "PASS"
    assert result["capture_terminal"] == "complete"
    assert result["router_execution"]["code"] == "HSAW_HUMAN_CHOICE_CANCELLED"
    assert result["public_progress_language"]["status"] == "PASS"


def test_l2b_observer_records_english_progress_without_failing_hsaw_cancellation(
    tmp_path,
):
    _write_cancelled_hsaw_choice(tmp_path)
    public_text = (
        "I am checking the prior menu, channel, and cancellation state before "
        "returning the final response. "
    ) * 6 + "\n\n🤖 已取消，本回合未执行任何操作。"

    result = observe_persisted_response(tmp_path, public_text)

    assert result["status"] == "PASS"
    assert result["router_execution"]["code"] == "HSAW_HUMAN_CHOICE_CANCELLED"
    assert result["public_progress_language"]["status"] == "FAIL"


def test_l2b_observer_rejects_router_blocks_in_no_match_direct_reply(tmp_path):
    reply = "🤖 这是最终直接答复。"
    payload = {
        "engine_version": "6.14.6",
        "user_message": "解释一个未注册的一般问题",
        "user_language": "zh",
        "status": "completed",
        "execution_mode": "direct_reply",
        "route": "no_match",
        "ai_response": reply,
        "started_at": "2026-07-27T00:00:00+00:00",
        "cache_schema_version": "1.0",
        "trace_id": "contaminated-direct-reply-test",
        "turn_type": "user_intent",
        "nodes_in_path": [],
        "nodes_status": {},
    }
    (tmp_path / "_index.json").write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )

    result = observe_persisted_response(tmp_path, engine_plan("Router.match") + reply)

    assert result["status"] == "FAIL"
    assert result["router_execution"]["status"] == "FAIL"
    assert result["router_execution"]["code"] == "DIRECT_REPLY_ROUTER_OUTPUT_PRESENT"


def test_l2b_observer_rejects_unguarded_router_marker_in_direct_reply(tmp_path):
    reply = "🤖 这是最终直接答复。"
    payload = {
        "engine_version": "6.14.6",
        "user_message": "解释一个未注册的一般问题",
        "user_language": "zh",
        "status": "completed",
        "execution_mode": "direct_reply",
        "route": "no_match",
        "ai_response": reply,
        "started_at": "2026-07-27T00:00:00+00:00",
        "cache_schema_version": "1.0",
        "trace_id": "unguarded-router-direct-reply-test",
        "turn_type": "user_intent",
        "nodes_in_path": [],
        "nodes_status": {},
    }
    (tmp_path / "_index.json").write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    public_text = "▶ NEXT-NODE PLAN — [engine] Router.match\n" + reply

    result = observe_persisted_response(tmp_path, public_text)

    assert result["status"] == "FAIL"
    assert result["router_execution"]["code"] == "DIRECT_REPLY_ROUTER_OUTPUT_PRESENT"


def test_l2b_observer_rejects_direct_reply_that_differs_from_cache(tmp_path):
    payload = {
        "engine_version": "6.14.6",
        "user_message": "解释一个未注册的一般问题",
        "user_language": "zh",
        "status": "completed",
        "execution_mode": "direct_reply",
        "route": "no_match",
        "ai_response": "🤖 缓存中的草稿答复。",
        "started_at": "2026-07-27T00:00:00+00:00",
        "cache_schema_version": "1.0",
        "trace_id": "mismatched-direct-reply-test",
        "turn_type": "user_intent",
        "nodes_in_path": [],
        "nodes_status": {},
    }
    (tmp_path / "_index.json").write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )

    result = observe_persisted_response(tmp_path, "🤖 实际输出的最终答复不同。")

    assert result["status"] == "FAIL"
    assert result["router_execution"]["status"] == "FAIL"
    assert result["router_execution"]["code"] == "DIRECT_REPLY_RESPONSE_MISMATCH"


def test_l2b_observer_exposes_guard_corruption_that_l0_cannot_prove(tmp_path):
    _write_l2b_index(tmp_path)
    public_text = (engine_capture("normal") + guarded_block()).replace(
        f"{BOUNDARY_GUARD}{BOUNDARY_GUARD}\n\n━━━━━━━━━━",
        f"broken{BOUNDARY_GUARD}\n\n━━━━━━━━━━",
        1,
    )

    result = observe_persisted_response(tmp_path, public_text)

    assert result["status"] == "FAIL"


def test_language_observation_survives_one_malformed_plan_guard(tmp_path):
    _write_l2b_index(tmp_path)
    chinese_opening = "我正在核对执行契约、缓存状态和节点证据，然后继续执行。" * 10
    english_middle = "I am checking the writer result and cache state before continuing. " * 6
    broken = guarded_block().replace(
        f"Align Axiom 0: Human Sovereignty and Wellbeing\n\n{BOUNDARY_GUARD}",
        f"Align Axiom 0: Human Sovereignty and Wellbeing\n\n·====\n\n{english_middle}",
        1,
    )
    router_match_info = engine_info("Router.match", mode="normal")
    router_cache_plan = engine_plan("Router.cache-setup")
    engine_text = engine_capture("normal").replace(
        router_match_info + router_cache_plan,
        router_match_info + chinese_opening + router_cache_plan,
        1,
    )
    public_text = engine_text + broken + "这是最终业务答复。" * 20

    result = observe_persisted_response(tmp_path, public_text)
    language = result["public_progress_language"]

    assert result["status"] == "FAIL"
    assert "PLAN_CLOSE_GUARD_MISSING" in result["format_violations"]["Start"]
    assert language["status"] == "PARTIAL"
    assert language["english_dominant_paragraphs"] >= 1
    assert result["partial_nodes"] == ["Start"]
    assert result["format_violations"]["Start"] == ["PLAN_CLOSE_GUARD_MISSING"]


def test_legacy_observer_explicitly_accepts_seven_section_block():
    text = guarded_block().replace("**Node Message:**\n\nN/A\n\n", "", 1)

    result = observe_public_chunks(
        ["Start"],
        [text],
        terminal="complete",
        require_node_message=False,
    )

    assert result["status"] == "PASS"
    assert result["require_node_message"] is False


def test_visible_guard_protocol_reports_a_missing_plan_open_guard():
    text = guarded_block().replace(
        f"{BOUNDARY_GUARD}\n\n▶ NEXT-NODE PLAN",
        "▶ NEXT-NODE PLAN",
        1,
    )

    result = observe_public_chunks(["Start"], [text], terminal="complete")

    assert result["status"] == "FAIL"
    assert result["format_violations"]["Start"] == ["PLAN_OPEN_GUARD_MISSING"]


def test_cache35_concatenated_markers_are_detected_as_boundary_failures():
    fixture = load_fixture("cache35_boundary_false_positive.json")
    capture = fixture["l2a_capture"]

    result = observe_public_chunks(
        fixture["business_nodes"],
        capture["chunks"],
        terminal=capture["terminal"],
        require_node_message=False,
        expected_plan_line_count=6,
    )

    assert fixture["executor_claim"]["leading_blank_before_separator"] is True
    assert result["status"] == "FAIL"
    assert result["missing_nodes"] == []
    assert result["detected_nodes"] == ["Start"]
    assert result["structurally_complete_nodes"] == ["Start"]
    assert result["observed_nodes"] == []
    assert set(result["format_violations"]["Start"]) == set(
        fixture["expected"]["format_violations"]
    )


# ---------- doc 259 §3: the cancel branch honours the mandated fast-entry PLAN ----------


def test_clean_cancel_with_mandated_fast_entry_plan_passes(tmp_path):
    # The real cache/182 shape: a fresh entry MUST open with the FAST ENTRY
    # discipline and one Router.match PLAN (v6.19.20+), and the host hands the
    # observer whole-run text. Before the fix this legal shape failed as
    # HSAW_CANCEL_ROUTER_OUTPUT_PRESENT and the cancel-PASS override was dead.
    _write_cancelled_hsaw_choice(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["engine_version"] = "6.19.43"
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    public_text = (
        BOUNDARY_GUARD + "\n\n"
        "🤖 FAST ENTRY：直接进入 Router 快速通道。\n\n"
        "▶ NEXT-NODE PLAN — [engine] Router.match\n\n"
        + "我正在核对同一会话、同一通道和已经投递确认的菜单选择。" * 4
        + "\n\n🤖 已取消，本回合未执行任何操作。"
    )

    result = observe_persisted_response(tmp_path, public_text)

    assert result["router_execution"]["code"] == "HSAW_HUMAN_CHOICE_CANCELLED"
    assert result["status"] == "PASS"
    assert result["capture_terminal"] == "complete"


def test_cancel_with_a_second_router_plan_still_fails(tmp_path):
    # cache/182's FAIL was accidentally deserved: its text carried a SECOND
    # Router.match PLAN. The exemption admits exactly the one mandated PLAN.
    _write_cancelled_hsaw_choice(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["engine_version"] = "6.19.43"
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    public_text = (
        BOUNDARY_GUARD + "\n\n"
        "🤖 FAST ENTRY：直接进入 Router 快速通道。\n\n"
        "▶ NEXT-NODE PLAN — [engine] Router.match\n\n"
        "中途状态说明。\n\n"
        "▶ NEXT-NODE PLAN — [engine] Router.match\n\n"
        + "\n\n🤖 已取消，本回合未执行任何操作。"
    )

    result = observe_persisted_response(tmp_path, public_text)

    assert result["router_execution"]["code"] == "HSAW_CANCEL_ROUTER_OUTPUT_PRESENT"
    assert result["status"] == "FAIL"


def test_cancel_with_router_info_block_still_fails(tmp_path):
    # Info blocks (opening/closing markers) are never exempt - only the PLAN is.
    _write_cancelled_hsaw_choice(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["engine_version"] = "6.19.43"
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    public_text = (
        BOUNDARY_GUARD + "\n\n"
        "🤖 FAST ENTRY：直接进入 Router 快速通道。\n\n"
        "═══ [engine] Router.match ═══\n内容\n═══ end [engine] Router.match ═══\n"
        + "\n\n🤖 已取消，本回合未执行任何操作。"
    )

    result = observe_persisted_response(tmp_path, public_text)

    assert result["router_execution"]["code"] == "HSAW_CANCEL_ROUTER_OUTPUT_PRESENT"
    assert result["status"] == "FAIL"


def test_heartbeat_turn_is_exempt_from_entry_discipline(tmp_path):
    # doc 260 §5: render_contract says heartbeat "owns no entry discipline", but
    # the first_public_bytes gate demanded the guard anyway - cache/186 was graded
    # FAIL for missing a block the contract never asked of it.
    (tmp_path / "_index.json").write_text(
        json.dumps(
            {
                "cache_schema_version": "1.0",
                "engine_version": "6.19.44",
                "status": "completed",
                "turn_type": "heartbeat",
                "started_at": "2026-08-18T04:00:00+00:00",
                "origin_channel": "web",
                "user_language": "zh",
                "user_message": "heartbeat wakeup",
                "trace_id": "hb-pin",
                "nodes_in_path": [],
                "nodes_status": {},
                "execution_complete": True,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    result = observe_persisted_response(tmp_path, "[heartbeat:skip] 无到期任务。")

    fpb = result["first_public_bytes"]
    assert fpb["status"] == "NOT_APPLICABLE"
    assert fpb["code"] == "HEARTBEAT_NO_ENTRY_DISCIPLINE"
    assert result["status"] != "FAIL"


def _direct_reply_index(tmp_path, reply, register):
    (tmp_path / "_index.json").write_text(
        json.dumps(
            {
                "engine_version": "6.14.6",  # pre-fpb era: isolate the advisory under test
                "user_message": "解释一个未注册的一般问题",
                "user_language": "zh",
                "status": "completed",
                "execution_mode": "direct_reply",
                "route": "no_match",
                "ai_response": reply,
                "started_at": "2026-08-18T00:00:00+00:00",
                "cache_schema_version": "1.0",
                "trace_id": "unreported-defect-pin",
                "turn_type": "user_intent",
                "nodes_in_path": [],
                "nodes_status": {},
                "defect_register": register,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _medium_discovered(defect_id, title, extra=None):
    event = {
        "event_type": "DISCOVERED",
        "defect_id": defect_id,
        "scope": "target_aiap",
        "severity": "medium",
        "impact_classes": ["behavior"],
        "disposition": "CONTINUE_REPORT",
        "status": "DETECTED",
        "title": title,
        "fix_assertion": "SUGGEST_FIX",
    }
    event.update(extra or {})
    return event


def test_unreported_continue_report_defects_are_named_at_completion(tmp_path):
    # doc 270: cache/135 registered two medium defects with no auditable trace
    # of the mandated report. The observer names the gap - advisory only.
    reply = "🤖 直接答复正文，未提及任何缺陷。"
    _direct_reply_index(
        tmp_path, reply, [_medium_discovered("defect_a1b2c3", "卦画表标注方向颠倒")]
    )

    result = observe_persisted_response(tmp_path, "进度叙述。" + reply)

    advisory = result["unreported_defects"]
    assert advisory["status"] == "ADVISORY"
    assert advisory["code"] == "UNREPORTED_DEFECTS_AT_COMPLETION"
    assert advisory["defect_ids"] == ["defect_a1b2c3"]
    assert result["status"] == "PASS"  # red line: advisory never downgrades


def test_reported_defect_title_clears_the_advisory(tmp_path):
    reply = "🤖 答复完成。另发现中等缺陷：卦画表标注方向颠倒，建议修复，等待授权。"
    _direct_reply_index(
        tmp_path, reply, [_medium_discovered("defect_a1b2c3", "卦画表标注方向颠倒")]
    )

    result = observe_persisted_response(tmp_path, "进度。" + reply)

    assert "unreported_defects" not in result
    assert result["status"] == "PASS"


def test_adjudicated_defect_is_not_renamed(tmp_path):
    reply = "🤖 直接答复正文。"
    register = [
        _medium_discovered("defect_d4e5f6", "命名不一致"),
        {
            "event_type": "STATUS_CHANGED",
            "defect_id": "defect_d4e5f6",
            "status": "DEFERRED",
        },
    ]
    _direct_reply_index(tmp_path, reply, register)

    result = observe_persisted_response(tmp_path, "进度。" + reply)

    assert "unreported_defects" not in result


def test_language_fail_routes_one_medium_defect_and_gets_named(tmp_path):
    # doc 275 (O4): FAIL-grade zh verdict -> medium execute_engine defect via
    # the tool-owned chain. doc 287 corrects what the witness may conclude: the
    # defect is created after the text was written, so the model cannot have
    # named it and this is a pending discovery, not a neglected duty. Delivery
    # status still stays untouched - wiring language into it was not ruled.
    english = ("This progress narration is entirely in English and long enough "
               "to clear the eighty-letter evaluation floor for the language "
               "observer, which should grade it FAIL for a zh run. ") * 3
    reply = "🤖 Final answer stays mostly English as well, with more prose here."
    _direct_reply_index(tmp_path, reply, [])

    result = observe_persisted_response(tmp_path, english + reply)

    assert result["public_progress_language"]["overall_status"] == "FAIL"
    persisted = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    register = persisted["defect_register"]
    assert len(register) == 1
    entry = register[0]
    assert entry["severity"] == "medium"
    assert entry["scope"] == "execute_engine"
    assert entry["fix_assertion"] == "SUGGEST_FIX"
    assert entry["provenance_owner"] == "public_delivery_observer"
    advisory = result["post_delivery_defects"]
    assert advisory["code"] == "DEFECTS_DISCOVERED_AFTER_DELIVERY"
    assert entry["defect_id"] in advisory["defect_ids"]
    # The turn that caused it could not have reported it, so the duty witness
    # must stay silent rather than raise a charge nothing can answer.
    assert "unreported_defects" not in result
    assert result["status"] == "PASS"  # never-fail: language cannot downgrade


def test_language_pass_routes_no_defect(tmp_path):
    reply = "🤖 这是一段完全使用中文书写的最终回答，叙述完整而且长度足够覆盖评估门槛，"             "用来证明合规运行不会产生任何语言缺陷登记。"
    _direct_reply_index(tmp_path, reply, [])

    result = observe_persisted_response(tmp_path, "中文进度叙述，同样保持中文。" + reply)

    persisted = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    assert persisted.get("defect_register") in (None, [])
    assert "unreported_defects" not in result


def test_language_defect_routing_is_idempotent(tmp_path):
    english = ("Entirely English narration long enough for the evaluation "
               "floor of the language observer to engage fully today. ") * 3
    reply = "🤖 English final answer prose continues here for the fixture."
    _direct_reply_index(tmp_path, reply, [])

    observe_persisted_response(tmp_path, english + reply)
    observe_persisted_response(tmp_path, english + reply)

    persisted = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    assert len(persisted["defect_register"]) == 1


def test_claim_delivery_mismatch_routes_one_structural_defect(tmp_path):
    _write_l2b_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["render_claim_events"] = {
        "business": [
            {
                "node": "Start",
                "sequence": 1,
                "claim": {
                    "sections_rendered": [
                        "separator",
                        "Node State",
                        "For Audit",
                        "Node Message",
                        "Report",
                        "Explain",
                        "Axiom Governance",
                        "End Separator",
                    ]
                },
            }
        ]
    }
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    # cache/287 shape: PLAN owns only its closing guard, while node-info borrows
    # that guard as its opening and has no closing guard of its own.
    broken = guarded_block().replace(
        f"{BOUNDARY_GUARD}{BOUNDARY_GUARD}\n\n━━━━━━━━━━",
        f"{BOUNDARY_GUARD}━━━━━━━━━━",
        1,
    )
    broken = broken[: -len(BOUNDARY_GUARD)]
    public_text = engine_capture("normal") + broken

    result = observe_persisted_response(tmp_path, public_text)
    observe_persisted_response(tmp_path, public_text)
    persisted = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "FAIL"
    assert result["render_claim_delivery_mismatches"][0]["node"] == "Start"
    assert set(result["format_violations"]["Start"]) == {
        "BLOCK_OPEN_GUARD_MISSING",
        "BLOCK_CLOSE_GUARD_MISSING",
    }
    structural = [
        item
        for item in persisted["defect_register"]
        if item.get("title") == "public delivery structural contract FAIL"
    ]
    assert len(structural) == 1
    assert structural[0]["provenance_owner"] == "public_delivery_observer"
    assert structural[0]["severity"] == "medium"
    assert structural[0]["defect_id"] in result["post_delivery_defects"]["defect_ids"]


def test_invocation_entry_failure_routes_structural_defect_without_claim(tmp_path):
    _write_l2b_index(tmp_path)
    entry = (
        f"{BOUNDARY_GUARD}\n\n🤖 FAST ENTRY：立即执行。\n\n{BOUNDARY_GUARD}"
    )
    public_text = "provider preamble" + entry + engine_capture("normal") + guarded_block()

    result = observe_persisted_response(tmp_path, public_text)
    persisted = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    assert result["invocation_entry_failures"] == 1
    assert result["status"] == "FAIL"
    structural = [
        item
        for item in persisted["defect_register"]
        if item.get("title") == "public delivery structural contract FAIL"
    ]
    assert len(structural) == 1
    assert structural[0]["defect_id"] in result["post_delivery_defects"]["defect_ids"]


def test_v62116_persisted_fresh_bootstrap_is_not_promoted_to_entry_failure(tmp_path):
    _write_l2b_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["engine_version"] = "6.21.16"
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    prefix = "I'll start by reading the Execute Engine entry as required."
    entry = f"{BOUNDARY_GUARD}\n\n⚙ FAST ENTRY\n立即执行。\n\n{BOUNDARY_GUARD}"
    public_text = prefix + entry + engine_capture("normal") + guarded_block()
    before = public_text.encode()

    result = observe_persisted_response(
        tmp_path,
        public_text,
        entry_observation_text=public_text,
        message_boundaries=[
            {"message_chars": len(public_text), "visible_chars": len(public_text)}
        ],
    )
    assert result["invocation_entry_failures"] == 0
    assert result["invocation_entry_advisories"] == 1
    assert result["invocation_entry_degraded"] == 0
    assert result["invocation_first_public_bytes"][0]["strict_status"] == "FAIL"
    assert "__invocation_public_prefix__" not in result.get("format_violations", {})
    assert public_text.encode() == before
    assert public_text not in index_path.read_text(encoding="utf-8")


def test_v62117_persisted_post_entry_thought_is_advisory_and_preserves_functional_pass(
    tmp_path,
):
    _write_l2b_index(tmp_path)
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(engine_version="6.21.17", functional_execution_status="PASS")
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    prefix = "I'll start by reading the Execute Engine entry as required."
    entry = f"{BOUNDARY_GUARD}\n\n⚙ FAST ENTRY\n立即执行。\n\n{BOUNDARY_GUARD}"
    message = prefix + entry + engine_capture("normal") + guarded_block()
    thought = "Post-entry reasoning remains visible and unchanged."
    visible = message + thought
    before = visible.encode()

    result = observe_persisted_response(
        tmp_path,
        message,
        entry_observation_text=visible,
        message_boundaries=[{
            "message_chars": len(message),
            "visible_chars": len(visible),
            "visible_part_spans": [
                {"channel": "message", "start": 0, "end": len(message)},
                {"channel": "thought", "start": len(message), "end": len(visible)},
            ],
        }],
    )
    persisted = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["invocation_entry_failures"] == 0
    assert result["invocation_entry_advisories"] == 1
    assert result["invocation_first_public_bytes"][0]["channel_scope"] == (
        "PRE_ENTRY_MESSAGE_ONLY"
    )
    assert persisted["functional_execution_status"] == "PASS"
    assert visible.encode() == before
    assert prefix not in index_path.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- doc 287
# The language anchor: making the ruling of doc 275 take effect. The verdict
# itself is not wired into delivery status - that was not ruled - but the three
# ways the ruling failed to reach anything are closed.


def test_a_language_defect_no_longer_violates_the_index_schema(tmp_path):
    # A1. The observer wrote provenance_owner "public_delivery_observer" into a
    # defect whose schema allowed only two other owners, so every complete zh
    # run persisted a schema-invalid _index.json - detected by the engine
    # itself, reported as PRE_EXISTING, and read by nobody.
    english = ("This progress narration is entirely in English and long enough "
               "to clear the eighty-letter evaluation floor for the language "
               "observer, which should grade it FAIL for a zh run. ") * 3
    reply = "🤖 Final answer stays mostly English as well, with more prose here."
    _direct_reply_index(tmp_path, reply, [])

    result = observe_persisted_response(tmp_path, english + reply)

    violations = result.get("index_schema_violations") or {}
    offending = [
        path for path in violations.get("paths", []) if "provenance_owner" in path
    ]
    assert offending == [], f"the observer's own defect is still schema-invalid: {offending}"


def test_a_run_that_did_not_end_complete_still_registers_its_language_defect(tmp_path):
    # A2. The gate required capture_terminal == "complete", which silently
    # dropped cache/207 - the worst-language run in the whole sample (final
    # answer 35.44% CJK) - because its transport ended badly. A bad ending does
    # not make the measured text less English, so the gate now admits every
    # terminal that carried text to judge. Pinned on "paused", the same class of
    # case and the one this file can build; 207's own shape is transport_failure.
    prompt = "🤖 Cannot tell what 1 refers to.\n\n1. Continue\n2. Cancel"
    _write_pending_hsaw_choice(tmp_path, prompt)
    english = ("This progress narration is entirely in English and long enough "
               "to clear the eighty-letter evaluation floor for the language "
               "observer, which should grade it FAIL for a zh run. ") * 3

    result = observe_persisted_response(tmp_path, english + prompt)

    assert result["capture_terminal"] == "paused"
    assert result["public_progress_language"]["overall_status"] == "FAIL"
    register = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))["defect_register"]
    assert [entry["scope"] for entry in register] == ["execute_engine"]
    # The doc-270 witness still speaks only at completion, which is its own
    # design and not widened here: a paused run is not finished, so the pending
    # defect waits for the observation that does see the end of the turn.
    assert "post_delivery_defects" not in result


def test_a_defect_that_predates_the_turn_is_still_an_unreported_duty(tmp_path):
    # A3, the other half. Narrowing the witness must not blind it: a defect that
    # already existed while the model was writing could have been named, so it
    # stays a duty. Only after-the-fact discoveries move to the pending bucket.
    reply = "🤖 这是一段完全使用中文书写的最终回答，长度足够覆盖评估门槛，语言合规。"
    _direct_reply_index(tmp_path, reply, [])
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["defect_register"] = [{
        "sequence": 1,
        "event_type": "DISCOVERED",
        "defect_id": "DEF-00000000000000AA",
        "fingerprint": "a" * 64,
        "scope": "execute_engine",
        "severity": "medium",
        "status": "DETECTED",
        "disposition": "CONTINUE_REPORT",
        "title": "an older finding nobody mentioned",
        "classification_uncertain": False,
        "escalated_from": None,
        "impact_classes": ["behavior"],
        "fix_assertion": "SUGGEST_FIX",
        "evidence_refs": ["trace://prior"],
        "provenance_owner": "agent_update_index",
        "detected_at": "2026-08-20T00:00:00Z",
    }]
    index_path.write_text(json.dumps(index), encoding="utf-8")

    result = observe_persisted_response(tmp_path, "中文进度叙述，同样保持中文。" + reply)

    assert result["unreported_defects"]["defect_ids"] == ["DEF-00000000000000AA"]
    assert "post_delivery_defects" not in result


def test_b_the_contract_no_longer_tells_the_executor_the_rule_is_free():
    # B. The rule was stated and disarmed in the same sentence, in five files
    # the executor reads every turn. Docs 201/202 put that there deliberately;
    # doc 287 withdraws the never-fail half on the owner's ruling and keeps the
    # transport half, which is principled - already-streamed chunks cannot be
    # retranslated. What replaces it is what is now true: it is registered.
    engine = Path(__file__).resolve().parents[2] / (
        "examples/simple/Soul_Agent/soulrun_aiap"
    )
    files = (
        "main.aisop.json", "normal_engine.aisop.json", "node_engine.aisop.json",
        "agent_engine.aisop.json", "render_contract.json", "runtime_contract.json",
    )
    for name in files:
        text = (engine / name).read_text(encoding="utf-8")
        assert "MUST NOT fail execution/delivery" not in text, name
        assert "MUST NOT fail or block execution/delivery" not in text, name
        assert "never fails delivery or permits" not in text, name
        assert "defect-registered" in text, name
        # the transport rule survives untouched
        assert "MUST NOT change ACP text" in text, name


# --------------------------------------------------------------------------- doc 289
# Two ways the instrument misread its own contract. Both had the same polarity error as
# the language rule: the shape the contract requires was the shape that failed.


def test_a_closing_guard_after_the_body_is_the_contract_shape_not_a_mismatch():
    # P1. render_contract robot_block: a 🤖 body is emitted as
    # guard + "\n\n" + body + "\n\n" + guard + "\n". What gets persisted is the body,
    # so a compliant public text carries the closing guard after it. A strict endswith
    # therefore failed the runs that obeyed the envelope (144, 145, 213) and passed the
    # ones that omitted it (129, 142).
    body = "🤖 这是一段直接答复的正文，长度足够作为判据样本。"

    assert matches_persisted_public_prompt(body, body)
    assert matches_persisted_public_prompt(f"{body}\n\n{BOUNDARY_GUARD}", body)
    assert matches_persisted_public_prompt(f"{body}\n\n{BOUNDARY_GUARD}\n", body)
    # tolerance is for the envelope only, not for trailing content
    assert not matches_persisted_public_prompt(f"{body}\n\n{BOUNDARY_GUARD}\n\n尾巴", body)
    assert not matches_persisted_public_prompt(f"{body}{BOUNDARY_GUARD}", body)
    assert not matches_persisted_public_prompt(f"{body} 多出来的字", body)


def test_a_direct_reply_that_closes_its_envelope_is_legal(tmp_path):
    # P1 end to end: the same run shape as cache/213, which was graded FAIL for being
    # correct. The progress text stays English so the language verdict is unchanged -
    # this pin is about the router judgement, not the language one.
    reply = "🤖 这是一段直接答复的正文，长度足够作为判据样本，用于验证信封收尾。"
    _direct_reply_index(tmp_path, reply, [])
    progress = "我正在核对路由状态并准备精确的直接答复。" * 8

    result = observe_persisted_response(
        tmp_path, f"{progress}{reply}\n\n{BOUNDARY_GUARD}"
    )

    assert result["router_execution"]["code"] == "LEGAL_ROUTER_DIRECT_REPLY"
    assert result["router_execution"]["status"] == "PASS"


def test_the_delivered_answer_is_the_last_robot_block_not_everything_after_it():
    # P2. With no persisted suffix to cut on, every character after the last canonical
    # block counted as the final answer. On a node run that region also carries the
    # narration emitted after the last node, so English reasoning was graded as
    # delivered text: replaying cache/207, 208, 212 and 213 through this split moves
    # their final-answer failures to 0 (7, 2, 4 and 15 before) and puts every recovered
    # run's delivered answer between 74% and 88% CJK.
    narration = "I'll register this defect first, then move on to the terminal report. "
    answer = f"{BOUNDARY_GUARD}\n\n🤖 这是交付给用户的中文终答。\n\n{BOUNDARY_GUARD}"

    head, final = _split_final_answer(narration + answer)

    assert head == narration
    assert final == answer


def test_a_tail_with_no_robot_block_is_still_treated_as_the_answer():
    # The split must not invent a boundary that is not there: a trailing region with no
    # 🤖 body keeps the previous behaviour rather than silently emptying the scope.
    tail = "只有叙述，没有任何交付块。"

    head, final = _split_final_answer(tail)

    assert head == ""
    assert final == tail


# --------------------------------------------------------------------------- doc 299
# cache/232 and 237 graded nodes partial with no recorded violation - the shape that
# took two forensic rounds to explain. The bail-out that produced it now attributes a
# reason. No verdict changes: these pins assert the same partial/missing outcomes with
# the reason written down.


def _observe_alpha(node_text: str):
    return observe_public_chunks(
        ["Alpha"], [node_text], terminal="complete",
        engine_mode="normal",
        observation_level="L2B_SOULBOT_PERSISTED",
        expected_plan_line_count=9,
    )


def test_a_degraded_plan_header_is_an_attributed_violation_not_a_silent_partial():
    # 237 turn 4: the model degraded the PLAN header to markdown bold - no arrow, no
    # position, no node name - so no canonical plan preceded the block pair and the
    # node fell through the silent path.
    text = (
        "**NEXT-NODE PLAN**\n1. node=Alpha\n\n"
        "prose\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501 [1/1] Alpha \u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n"
        "**Node State**: PASS\n"
        "\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501 end [1/1] Alpha \u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501prose"
    )

    result = _observe_alpha(text)

    assert result["partial_nodes"] == ["Alpha"]
    assert result["format_violations"]["Alpha"] == ["PLAN_HEADER_MISSING_OR_MALFORMED"]


def test_a_plan_with_no_rendered_block_names_both_missing_separators():
    text = (
        "\u00b7\u00b7\u00b7\u00b7\u00b7\n\n\u25b6 NEXT-NODE PLAN \u2014 [1/1] Alpha\n"
        "node=Alpha \u00b7 execute_mode=inline \u00b7 x\n"
        "planned_action=Do the thing.\nUser_Language=\u4e2d\u6587\nThought_Output_MUST_USE=\u4e2d\u6587\n"
        "MUST_render_node_info=YES \u00b7 MUST_output_next_node_plan=YES \u00b7 report_MUST_align_user_summary=YES\n"
        "node_workflow: [a]\nRULE: MUST ALL BE YES\n"
        "Align Axiom 0: Human Sovereignty and Wellbeing\n\n\u00b7\u00b7\u00b7\u00b7\u00b7\n\n"
        "narration only, no block"
    )

    result = _observe_alpha(text)

    assert result["partial_nodes"] == ["Alpha"]
    assert result["format_violations"]["Alpha"] == [
        "BLOCK_OPEN_SEPARATOR_MISSING",
        "BLOCK_CLOSE_SEPARATOR_MISSING",
    ]


def test_an_open_separator_with_no_close_names_the_missing_close():
    text = (
        "\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501 [1/1] Alpha \u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n"
        "**Node State**: RUNNING - the run stopped here"
    )

    result = _observe_alpha(text)

    assert result["partial_nodes"] == ["Alpha"]
    assert "BLOCK_CLOSE_SEPARATOR_MISSING" in result["format_violations"]["Alpha"]


def test_an_absent_node_is_still_missing_with_no_violation_entry():
    result = _observe_alpha("no trace of the node at all")

    assert result["missing_nodes"] == ["Alpha"]
    assert "Alpha" not in result["format_violations"]
