"""Regression evidence for cache/316-320 and the doc-380 human envelope."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[2] / "examples/simple/Soul_Agent/soulrun_aiap/python_tools"
sys.path.insert(0, str(TOOLS))

import agent_update_index as update  # noqa: E402
from public_delivery_observer import (  # noqa: E402
    _message_slices, _observe_router_execution, _robot_boundary_violations,
    observe_persisted_response,
)
from public_output_contract import (  # noqa: E402
    AXIOM_LINE, disclosure_for_language, human_output_envelope_errors,
    human_output_version_for_engine,
)


def block(version="human_output_v4", language="zh", body="Result."):
    disclosure = disclosure_for_language(language)[0]
    if version == "human_output_v2":
        return f"·····\n\n🤖\n{body}\n\n{disclosure}\n{AXIOM_LINE}\n\n·····\n"
    footer = f"\n⚓ {AXIOM_LINE}" if version == "human_output_v4" else f"    ·····  {AXIOM_LINE}"
    return f"·····\n\n[{disclosure}]🤖 {body}{footer}\n\n·····\n"


@pytest.mark.parametrize("engine,version", [("6.21.0", "human_output_v2"), ("6.21.1", "human_output_v3"), ("6.21.2", "human_output_v4")])
@pytest.mark.parametrize("language", ["zh", "en", "ja"])
def test_direct_disclosure_uses_versioned_validator(engine, version, language):
    text = block(version, language)
    index = {"engine_version": engine, "user_language": language, "status": "completed",
             "route": "no_match", "execution_mode": "direct_reply", "ai_response": text}
    assert human_output_version_for_engine(engine) == version
    assert _observe_router_execution(index, text)["code"] == "LEGAL_ROUTER_DIRECT_REPLY"
    index["ai_response"] = text.replace("🤖", "", 1)
    assert _observe_router_execution(index, text)["status"] == "FAIL"


@pytest.mark.parametrize("replacement", ["⚓Align", "⚓  Align", "⚓\u00a0Align", " ⚓ Align", "····· Align", "⚓️ Align"])
def test_v4_anchor_is_exact(replacement):
    text = block()
    assert human_output_envelope_errors(text, "zh", "human_output_v4") == []
    assert human_output_envelope_errors(text.replace("⚓ Align", replacement), "zh", "human_output_v4")


@pytest.mark.parametrize("bad", [
    lambda t: t.replace("\n⚓", " ⚓"),
    lambda t: t.replace("Wellbeing\n", "Wellbeing \n"),
    lambda t: t.replace("]🤖 ", "]🤖\n"),
    lambda t: t[:-8],
    lambda t: t + "extra",
])
def test_v4_rejects_inline_footer_missing_guard_and_extra_output(bad):
    assert human_output_envelope_errors(bad(block()), "zh", "human_output_v4")


def test_event_boundaries_fix_false_footer_without_changing_hash(tmp_path):
    first, second = block("human_output_v3")[:-1], "A prelude." + block("human_output_v3")[:-1]
    text = first + second
    bounds = [{"message_chars": len(t), "visible_chars": len(t)} for t in [first, second]]
    before = hashlib.sha256(text.encode()).hexdigest()
    assert _robot_boundary_violations(text, user_language="zh", human_output_version="human_output_v3")
    for part in _message_slices(text, bounds, "message_chars"):
        assert not _robot_boundary_violations(part, user_language="zh", human_output_version="human_output_v3")
    index = {"engine_version": "6.21.1", "user_language": "zh", "status": "abandoned",
             "cache_schema_version": "1.0", "trace_id": "boundary-test",
             "terminal_reason": "human_cancelled_from_hsaw_choice"}
    (tmp_path / "_index.json").write_text(json.dumps(index), encoding="utf-8")
    result = observe_persisted_response(tmp_path, text, message_boundaries=bounds)
    assert "__robot_block_boundary__" not in result.get("format_violations", {})
    assert result["observed_text_sha256"] == before
    assert hashlib.sha256(text.encode()).hexdigest() == before
    bad = second.replace("Wellbeing", "wrong")
    assert _robot_boundary_violations(bad, user_language="zh", human_output_version="human_output_v3")


def test_boundaries_cannot_hide_missing_closing_guard_or_thought_prefix(tmp_path):
    entry = "·····\n\n⚙ FAST ENTRY\nExecute.\n\n·····\n"
    thought, message = "I will read first.", entry + block()
    index = {"engine_version": "6.21.2", "user_language": "zh", "status": "abandoned",
             "cache_schema_version": "1.0", "trace_id": "negative-boundaries",
             "terminal_reason": "human_cancelled_from_hsaw_choice"}
    (tmp_path / "_index.json").write_text(json.dumps(index), encoding="utf-8")
    result = observe_persisted_response(
        tmp_path, message, entry_observation_text=thought + message,
        message_boundaries=[{"message_chars": 0, "visible_chars": len(thought)},
                            {"message_chars": len(message), "visible_chars": len(message)}],
    )
    assert result["invocation_first_public_bytes"][0]["code"] == "INVOCATION_PUBLIC_PREFIX_BEFORE_ENTRY"
    first, second = block()[:-6], block()
    result = observe_persisted_response(
        tmp_path, first + second,
        message_boundaries=[{"message_chars": len(t), "visible_chars": len(t)} for t in (first, second)],
    )
    assert result["format_violations"]["__robot_block_boundary__"]


@pytest.mark.parametrize("boundaries", [[], [{"message_chars": -1}], [{"message_chars": True}], [{"message_chars": 2}], [None]])
def test_boundary_metadata_must_account_for_exact_text(boundaries):
    with pytest.raises(ValueError):
        _message_slices("abc", boundaries, "message_chars")


def test_host_forwards_two_message_boundaries_without_altering_events(tmp_path, monkeypatch):
    from soulbot.agents.readonly_context import _freeze
    from soulbot.events import Content, Event, Part
    import soulbot.engine_hooks as hooks

    messages = [block()[:-1], block(body="Second.")[:-1]]
    events = [Event(author="Soul_Agent", invocation_id=f"inv-{i}", timestamp=i + 1,
                    content=Content(role="model", parts=[Part(text="Thought.", thought=True), Part(text=t)]))
              for i, t in enumerate(messages)]
    before = [e.model_dump_json() for e in events]
    received = {}

    class Stub:
        @staticmethod
        def find_cache_dir(*args, **kwargs):
            return tmp_path

        @staticmethod
        def observe_persisted_response(target, text, **kwargs):
            received.update(text=text, **kwargs)

        @staticmethod
        def finalize_execution_context(*args, **kwargs):
            return {}

    monkeypatch.setattr(hooks.importlib, "import_module", lambda _: Stub)
    monkeypatch.setattr(hooks, "_run_started_at", lambda _: 0)

    class Context:
        invocation_id = "inv-1"
        state = {}
        session = type("Session", (), {"id": "boundary-test", "events": _freeze(events)})()

    hooks.build_engine_after_agent_callback(tmp_path, "Soul_Agent")(Context())
    assert received["text"] == "".join(messages)
    assert received["entry_observation_text"] == "".join("Thought." + t for t in messages)
    assert received["message_boundaries"] == [
        {
            "message_chars": len(t),
            "visible_chars": len(t) + len("Thought."),
            "visible_part_spans": [
                {"channel": "thought", "start": 0, "end": len("Thought.")},
                {
                    "channel": "message",
                    "start": len("Thought."),
                    "end": len("Thought.") + len(t),
                },
            ],
        }
        for t in messages
    ]
    assert [e.model_dump_json() for e in events] == before


@pytest.mark.parametrize("existing,failure,expected", [(None, None, "PASS"), ("FAIL", None, "FAIL"), ("DEGRADED", None, "DEGRADED"), ("PASS", "KNOWN_FAILURE", "FAIL")])
def test_direct_completion_has_functional_truth_and_preserves_failure(tmp_path, existing, failure, expected):
    index = {"engine_version": "6.21.2", "user_language": "zh", "user_message": "hello",
             "status": "in_progress", "started_at": "2026-09-02T00:00:00+00:00",
             "cache_schema_version": "1.0", "trace_id": "direct-test"}
    if existing:
        index["functional_execution_status"] = existing
    if failure:
        index["failure_code"] = failure
    (tmp_path / "_index.json").write_text(json.dumps(index), encoding="utf-8")
    result = update.update_index(tmp_path, {"status": "completed", "route": "no_match",
                                          "execution_mode": "direct_reply", "ai_response": block()})
    assert result["status"] == "ok", result
    stored = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    assert stored["functional_execution_status"] == expected
    assert stored["ai_response"] == block()


@pytest.mark.parametrize("output,mode,budget", [
    ("stock_symbol = 'QQQ'. analysis_type = 'etf' (from NLU per step3 clause (h)). timeframe = '1M'.", "etf", 900),
    ('analysis_type = "full".', "full", 1200),
    ({"analysis_type": "full"}, "full", 1200),
    ('{"analysis_type":"etf"}', "etf", 900),
    ("symbol=QQQ | analysis_type=etf | timeframe=1M", "etf", 900),
    ("analysis_type='full' | analysis_type='etf'", None, None),
    ("analysis_type='etf\"", None, None),
    ("This narrative says analysis_type='etf'", None, None),
    ("analysis_type='unknown'", "unknown", None),
])
def test_timeout_modes_are_explicit_and_ambiguity_is_not_guessed(tmp_path, monkeypatch, output, mode, budget):
    entry = tmp_path / "main.aisop.json"
    authority = {"schema_version": "1.0", "scope": "plan_persisted_to_render_ready",
                 "mode_source_node": "ParseSymbol", "mode_output_key": "analysis_type",
                 "mode_budgets_seconds": {"etf": 900, "full": 1200}}
    monkeypatch.setattr(update, "resolve_node_definition", lambda *_: (entry, "DelegateAnalysis", {"timing_observation_authority": authority}))
    index = {"aiap_name": "fixture", "nodes_in_path": ["ParseSymbol", "DelegateAnalysis"]}
    (tmp_path / "fixture.ParseSymbol.json").write_text(json.dumps({"output": output}), encoding="utf-8")
    observed = update._declared_timeout_observation(tmp_path, index, "DelegateAnalysis", 823279)
    assert observed["timeout_mode"] == mode
    assert observed["timeout_budget_seconds"] == budget
    assert observed["timeout_status"] == ("PASS" if budget else "NOT_EVALUATED")
    if budget:
        assert update._declared_timeout_observation(tmp_path, index, "DelegateAnalysis", budget * 1000 + 1)["timeout_status"] == "FAIL"


def test_terminal_truth_names_unavailable_mode_not_no_budget():
    index = {"engine_version": "6.21.2", "nodes_in_path": ["N"], "nodes_status": {
        "N": {"status": "PASS", "node_render_readiness": {"timing_observation": {
            "timeout_status": "NOT_EVALUATED", "timeout_evaluation_reason": "MODE_EVIDENCE_UNAVAILABLE"}}}}}
    assert update._build_terminal_summary_truth(index)["timeout_evaluation_reason_counts"] == {"MODE_EVIDENCE_UNAVAILABLE": 1}


def test_v4_final_answer_digest_is_write_once_and_schema_valid(tmp_path):
    index = {"engine_version": "6.21.2", "user_language": "zh", "status": "in_progress",
             "cache_schema_version": "1.0", "trace_id": "final-v4",
             "started_at": "2026-09-02T00:00:00+00:00"}
    path = tmp_path / "_index.json"
    path.write_text(json.dumps(index), encoding="utf-8")
    candidate = tmp_path / "_tmp_final.txt"
    candidate.write_bytes(block().encode())
    result = update.prepare_final_user_answer(tmp_path, candidate)
    assert result["status"] == "ok", result
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["final_user_answer_validation"]["output_envelope_version"] == "human_output_v4"
    assert update._final_user_answer_validation_errors(tmp_path, stored) == []
    candidate.write_bytes(block(body="Changed.").encode())
    assert update._final_user_answer_validation_errors(tmp_path, stored) == ["FINAL_USER_ANSWER_VALIDATION_CANDIDATE_CHANGED"]
    assert update.prepare_final_user_answer(tmp_path, candidate)["errors"] == ["FINAL_USER_ANSWER_VALIDATION_WRITE_ONCE"]
