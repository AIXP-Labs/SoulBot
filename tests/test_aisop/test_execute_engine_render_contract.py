"""Canonical render-contract and subtractive-refactor regression tests."""

from __future__ import annotations

import ast
import gzip
import hashlib
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator


ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "examples" / "simple" / "Soul_Agent" / "soulrun_aiap"
TEMPLATE = ROOT / "src" / "soulbot" / "templates" / "basic" / "soulrun_aiap"
ENGINE_FILES = (
    "main.aisop.json",
    "node_engine.aisop.json",
    "normal_engine.aisop.json",
    "agent_engine.aisop.json",
)
SYNC_FILES = ENGINE_FILES + (
    "AIAP.md",
    "CHANGELOG.md",
    "agent_card.json",
    "quality_baseline.json",
    "render_contract.json",
    "runtime_contract.json",
    "assurance_manifest.json",
    "history/assurance-evidence-v6.14.19.json.gz",
    "history/assurance-evidence-v6.14.20.json.gz",
    "history/assurance-evidence-v6.14.21.json.gz",
    "history/assurance-evidence-v6.14.22.json.gz",
    "history/assurance-evidence-v6.14.23.json.gz",
    "history/assurance-evidence-v6.14.24.json.gz",
    "history/assurance-evidence-v6.15.0.json.gz",
    "history/release-evidence-6.14.9.json.gz",
    "history/release-evidence-6.14.10.json.gz",
    "history/release-evidence-6.14.11.json.gz",
    "history/release-evidence-6.14.13.json.gz",
    "history/release-evidence-6.14.14.json.gz",
    "history/AIAP-evolution-5.45.0-5.50.0.md.gz",
    "python_tools/assurance_evidence.py",
    "python_tools/engine_contracts.py",
    "python_tools/governance_verify.py",
    "python_tools/step_coverage.py",
    "python_tools/public_delivery_observer.py",
    "python_tools/public_output_contract.py",
    "python_tools/execute_engine_report.py",
    "python_tools/agent_write_node_cache.py",
    "python_tools/agent_update_index.py",
    "python_tools/cache_tool_lib.py",
    "python_tools/dispatch_audit.py",
    "python_tools/delegation_lexemes.py",
    "python_tools/generate_dispatch_plan.py",
    "python_tools/human_intent_gate.py",
    "python_tools/list.py",
    "python_tools/node_identity.py",
    "python_tools/path_compiler.py",
    "python_tools/prepare_cache.py",
    "python_tools/read_user_input.py",
    "python_tools/resume_plan.py",
    "python_tools/source_evidence_audit.py",
    "python_tools/schemas/_index.schema.json",
    "python_tools/schemas/conversation_context.schema.json",
    "python_tools/schemas/node_cache.schema.json",
)


def load_engine(root: Path, name: str) -> list[dict]:
    return json.loads((root / name).read_text(encoding="utf-8"))


def load_assurance(root: Path) -> tuple[dict, dict]:
    manifest = json.loads((root / "assurance_manifest.json").read_text(encoding="utf-8"))
    descriptor = manifest["evidence_bundle"]
    compressed = (root / descriptor["path"]).read_bytes()
    assert hashlib.sha256(compressed).hexdigest() == descriptor["sha256"]
    evidence_bytes = gzip.decompress(compressed)
    assert len(evidence_bytes) == descriptor["uncompressed_bytes"]
    assert hashlib.sha256(evidence_bytes).hexdigest() == descriptor["uncompressed_sha256"]
    return manifest, json.loads(evidence_bytes)


def collect_strings(value: object) -> list[str]:
    strings: list[str] = []
    if isinstance(value, str):
        strings.append(value)
    elif isinstance(value, dict):
        for child in value.values():
            strings.extend(collect_strings(child))
    elif isinstance(value, list):
        for child in value:
            strings.extend(collect_strings(child))
    return strings


def test_runtime_and_template_engine_sources_are_identical():
    for relative in SYNC_FILES:
        assert (RUNTIME / relative).read_bytes() == (TEMPLATE / relative).read_bytes()


def test_python_delivery_renderer_is_absent():
    assert not list(ROOT.rglob("execution_delivery.py"))
    assert not (ROOT / "src/soulbot/aisop/engine_contracts.py").exists()
    assert not (ROOT / "tools/execute_engine_report.py").exists()
    assert not (ROOT / "tests/helpers/acp_public_chunk_observer.py").exists()


def test_engine_python_is_self_contained():
    for path in (RUNTIME / "python_tools").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(
                    alias.name != "soulbot" and not alias.name.startswith("soulbot.")
                    for alias in node.names
                ), path
            elif isinstance(node, ast.ImportFrom):
                assert node.module != "soulbot" and not (node.module or "").startswith(
                    "soulbot."
                ), path


def test_host_is_a_thin_entry_and_engine_owns_registry_and_execution():
    expected_functions = {
        "_load_heartbeat_aisop",
        "_router_instruction",
        "_resolve_model",
    }
    forbidden = (
        "_compute_dirs_hash",
        "_first_sentence",
        "_get_aiap_registry",
        "_get_aisp_registry",
        "[Available AIAP packages]",
        "Route user intent to the matching package above.",
        "_persist_router_registry_snapshot",
        "_router_selection_fast_entry_capsule",
        "_language_generation_anchor",
        "_engine_checkpoint_recovery",
        "_observe_final_persisted_response",
        "load_verified_json_contract",
        "validate_execute_engine_router",
        "resolve_resume_entry",
        "build_resume_plan",
        "[ROUTER SELECTION FAST ENTRY CAPSULE]",
        "[TURN RUNTIME FACTS]",
    )
    for path in (
        ROOT / "examples/simple/Soul_Agent/agent.py",
        ROOT / "src/soulbot/templates/basic/agent.py",
    ):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        functions = {
            node.name for node in tree.body if isinstance(node, ast.FunctionDef)
        }
        assert functions == expected_functions
        assert len(source.splitlines()) <= 360
        assert len(source.encode("utf-8")) <= 16_000
        assert all(item not in source for item in forbidden)
        assert 'data[0]["content"]["system_prompt"] = _SYSTEM_PROMPT' not in source
        assert 'data[1]["content"]["instruction"] = "RUN aisop.main"' not in source
        assert "after_agent_callback=" not in source
        assert "recovery_callback=" not in source
        assert "engine_hooks" not in source
        assert "RecoveryDecision" not in source
        assert "_prepare_execution_context" in source
        assert '"[EXECUTION CONTEXT]\\n"' in source
        assert "json.dumps(exec_ctx, ensure_ascii=False, indent=2)" not in source
        assert '("entry_mode", "user_language", "requested_model")' in source
        assert "_load_router_cache" not in source
        assert "copy.deepcopy" not in source
        assert '"[EXECUTE ENGINE ENTRY]\\n"' in source
        assert '(_ENGINE_AIAP_DIR / "main.aisop.json").resolve()' in source
        assert "read_mode: built-in-file-tool" in source
        assert "Do not use Python or shell for this read" in source
        assert "Emit no pre-read analysis" in source
        assert "never execute from memory" in source
        assert "[LOADED AISOP: {file_id}.aisop.json]" not in source

    main = load_engine(RUNTIME, "main.aisop.json")
    system = main[0]["content"]["system_prompt"]
    assert system.startswith("ENTRY DISCIPLINE:")
    assert "GENERATION ONLY" in system
    assert "skip pre-analysis" in system
    assert "USER-LANGUAGE MUST" in system
    assert "Mismatch is NONCOMPLIANT" in system
    assert "defect-registered; MUST NOT change ACP text" in system
    assert "ACP OUTPUT IS IMMUTABLE" in system
    assert "SHOW_THOUGHTS=true forwards" in system
    assert "thought/message chunk unchanged" in system


def test_engine_owned_hooks_keep_recovery_and_delivery_out_of_agent():
    checkpoint = (
        RUNTIME / "python_tools/checkpoint_recovery.py"
    ).read_text(encoding="utf-8")
    observer = (
        RUNTIME / "python_tools/public_delivery_observer.py"
    ).read_text(encoding="utf-8")
    bridge = (ROOT / "src/soulbot/engine_hooks.py").read_text(encoding="utf-8")
    loader = (ROOT / "src/soulbot/server/agent_loader.py").read_text(encoding="utf-8")
    assert "def handle_runner_recovery(" in checkpoint
    assert "plan_recovery(" in checkpoint
    assert "start_recovery(" in checkpoint
    assert "resolve_recovery(" in checkpoint
    assert "cancel_recovery(" in checkpoint
    assert "def build_engine_recovery_callback(" in bridge
    assert "checkpoint.handle_runner_recovery(root, request)" in bridge
    assert "def build_engine_after_agent_callback(" in bridge
    assert "def attach_engine_hooks(" in bridge
    assert "is_final_response_payload(event)" in bridge
    assert "observer.observe_persisted_response(" in bridge
    assert "thought_accounting=thought_accounting" in bridge
    assert "prepare.finalize_execution_context(" in bridge
    assert "attach_engine_hooks(agent, agent_dir)" in loader
    assert "def build_after_agent_callback(" not in observer


def test_final_response_predicate_survives_the_frozen_event_view():
    """v6.19.21 regression guard for the dead L2B bridge (caches 154-162).

    Callbacks receive a recursively frozen Event view that exposes model
    fields but no methods, so a guard written as
    ``callable(getattr(event, "is_final_response", None))`` is silently
    always False and the observer never runs. A source-string assertion
    cannot catch that; only exercising the real view can.
    """
    from soulbot.agents.readonly_context import FrozenObjectView, _freeze
    from soulbot.events import Content, Event, Part, is_final_response_payload
    from soulbot.events.event import FunctionCall, FunctionResponse

    final = Event(
        author="Soul_Agent",
        invocation_id="e-1",
        content=Content(role="model", parts=[Part(text="·····\n\nanswer")]),
    )
    view = _freeze([final])[0]
    assert isinstance(view, FrozenObjectView)
    # The exact shape that regressed: methods are unreachable on the view.
    assert not callable(getattr(view, "is_final_response", None))
    # The predicate the bridge now uses must agree on model and on view.
    assert final.is_final_response() is True
    assert is_final_response_payload(final) is True
    assert is_final_response_payload(view) is True

    non_final = [
        Event(author="a", invocation_id="i", partial=True,
              content=Content(role="model", parts=[Part(text="x")])),
        Event(author="a", invocation_id="i", internal=True,
              content=Content(role="model", parts=[Part(text="x")])),
        Event(author="a", invocation_id="i", synthetic=True,
              content=Content(role="model", parts=[Part(text="x")])),
        Event(author="a", invocation_id="i"),
        Event(author="a", invocation_id="i", content=Content(role="model", parts=[])),
        Event(author="a", invocation_id="i",
              content=Content(role="user", parts=[Part(text="x")])),
        Event(author="a", invocation_id="i",
              content=Content(role="model", parts=[Part(function_call=FunctionCall(name="t"))])),
        Event(author="a", invocation_id="i",
              content=Content(role="model",
                              parts=[Part(function_response=FunctionResponse(name="t"))])),
    ]
    for event in non_final:
        assert event.is_final_response() is False
        assert is_final_response_payload(_freeze([event])[0]) is False


def test_engine_after_agent_callback_reaches_observer_through_frozen_view(tmp_path, monkeypatch):
    """The bridge must actually invoke the Engine observer and finalizer."""
    from soulbot.agents.readonly_context import _freeze
    from soulbot.events import Content, Event, Part

    monkeypatch.syspath_prepend(str(RUNTIME / "python_tools"))
    import soulbot.engine_hooks as engine_hooks

    cache_dir = tmp_path / "1"
    cache_dir.mkdir()
    calls: list[tuple[str, str]] = []
    observed: list[dict | None] = []

    class _Stub:
        @staticmethod
        def find_cache_dir(root, session_id, *, include_terminal=False):
            return cache_dir

        @staticmethod
        def observe_persisted_response(
            target,
            public_text,
            *,
            thought_accounting=None,
            entry_observation_text=None,
            message_boundaries=None,
        ):
            calls.append(("observe", public_text))
            observed.append((thought_accounting, entry_observation_text))
            assert message_boundaries == [
                {"message_chars": len(public_text), "visible_chars": len(public_text)}
            ]
            return {"status": "PASS"}

        @staticmethod
        def finalize_execution_context(target, response_persisted=True):
            calls.append(("finalize", str(response_persisted)))
            return {"status": "completed"}

    monkeypatch.setattr(
        engine_hooks.importlib, "import_module", lambda name: _Stub, raising=True
    )
    callback = engine_hooks.build_engine_after_agent_callback(tmp_path, "Soul_Agent")

    event = Event(
        author="Soul_Agent",
        invocation_id="inv-1",
        content=Content(role="model", parts=[Part(text="·····\n\nanswer")]),
    )

    class _Ctx:
        invocation_id = "inv-1"

        class session:
            id = "sess-1"
            events = _freeze([event])

    callback(_Ctx())
    assert [name for name, _ in calls] == ["observe", "finalize"]
    assert calls[0][1] == "·····\n\nanswer"
    assert observed[0] == (
        {"chars": 0, "parts": 0, "channel_source": "acp_part_thought_flag"},
        "·····\n\nanswer",
    )


def test_first_public_bytes_judges_the_block_not_the_unattributable_prefix():
    """v6.19.29: the gate failed 12/12 real turns for a defect that was not there.

    The persisted turn also carries provider reasoning that ACP hands over
    unlabelled, and cache/170 measured 91-100% of the pre-guard characters coming
    from there - on the resume turn the model emitted zero. Judging byte 0 of the
    whole turn therefore attributed to the model bytes it never wrote. The teeth
    that must survive: no guard at all, a guard without its canonical marker, and
    canonical content emitted with no guard around it.
    """
    import importlib
    import sys

    sys.path.insert(0, str(RUNTIME / "python_tools"))
    observer = importlib.import_module("public_delivery_observer")
    judge = observer._observe_first_public_bytes
    guard = observer.BOUNDARY_GUARD
    opening = guard + "\n\n"

    assert judge(opening + "🤖 FAST ENTRY: x") == {
        "status": "PASS",
        "code": "FIRST_PUBLIC_BYTES_CANONICAL",
    }

    # Teeth that must not be lost.
    assert judge("prose with nothing canonical")["code"] == "FIRST_PUBLIC_BOUNDARY_GUARD_MISSING"
    assert judge(opening + "plain prose")["code"] == "FIRST_PUBLIC_CANONICAL_MARKER_MISSING"
    unguarded = judge("🤖 FAST ENTRY: x" + opening + "🤖 y")
    assert unguarded["status"] == "FAIL"
    assert unguarded["code"] == "FIRST_PUBLIC_UNGUARDED_CANONICAL_MARKER"
    late = judge("prose" + opening + "still prose")
    assert late["status"] == "FAIL" and late["unattributed_prefix_chars"] == 5

    # The measured shape: unattributable prose, then a well-formed block.
    head = "I'll read the entry first."
    advisory = judge(head + opening + "🤖 FAST ENTRY: x")
    assert advisory["status"] == "ADVISORY"
    assert advisory["code"] == "FIRST_PUBLIC_UNATTRIBUTED_PREFIX"
    assert advisory["unattributed_prefix_chars"] == len(head)

    # A marker quoted inside reasoning must not be mistaken for an emission.
    quoted = judge("the contract says emit 🤖 FAST ENTRY here" + opening + "🤖 y")
    assert quoted["status"] == "ADVISORY"


def test_thought_channel_names_a_provider_that_sends_no_thought_chunks():
    """cache/170 read SEPARATED with thought_chars 0, which reads like broken wiring.

    ACP's stable content set is closed to user_message_chunk / agent_message_chunk /
    agent_thought_chunk, and Claude Code delivers the reasoning summary SoulBot
    requests (thinking display=summarized) as an agent_message_chunk. Zero thought
    parts is therefore a real provider reading, not a plumbing failure, and the
    status must say which one it is.
    """
    import importlib
    import sys

    sys.path.insert(0, str(RUNTIME / "python_tools"))
    observer = importlib.import_module("public_delivery_observer")
    channel = observer._thought_channel

    wired_none = channel({"chars": 0, "parts": 0, "channel_source": "acp_part_thought_flag"}, "abc")
    assert wired_none["status"] == "SEPARATED_NO_PROVIDER_THOUGHT_CHUNKS"
    assert wired_none["thought_share_of_public_text"] == 0.0

    wired_some = channel({"chars": 9, "parts": 2, "channel_source": "acp_part_thought_flag"}, "abc")
    assert wired_some["status"] == "SEPARATED"

    fell_back = channel({"chars": 4, "parts": 1, "channel_source": "mixed_fallback_all_thought"}, "")
    assert fell_back["status"] == "FALLBACK_MIXED"

    assert channel(None, "abc")["status"] == "NOT_SEPARATED"


def test_engine_after_agent_callback_separates_thought_from_delivered_message(
    tmp_path, monkeypatch
):
    """v6.19.27: the observer must see the message channel, not the reasoning.

    Every measured run through v6.19.26 opened with hundreds to thousands of
    characters of English reasoning before the first guard, which is why
    first_public_bytes stayed FAIL: ACP separates agent_thought_chunk from
    agent_message_chunk but the host collapsed both into identical text parts.
    Thought is counted here, never stored.
    """
    from soulbot.agents.readonly_context import _freeze
    from soulbot.events import Content, Event, Part

    monkeypatch.syspath_prepend(str(RUNTIME / "python_tools"))
    import soulbot.engine_hooks as engine_hooks

    cache_dir = tmp_path / "1"
    cache_dir.mkdir()
    seen: list[tuple[str, dict | None, str | None]] = []

    class _Stub:
        @staticmethod
        def find_cache_dir(root, session_id, *, include_terminal=False):
            return cache_dir

        @staticmethod
        def observe_persisted_response(
            target,
            public_text,
            *,
            thought_accounting=None,
            entry_observation_text=None,
            message_boundaries=None,
        ):
            seen.append((public_text, thought_accounting, entry_observation_text))
            assert message_boundaries == [
                {"message_chars": len(public_text), "visible_chars": len(entry_observation_text)}
            ]
            return {"status": "PASS"}

        @staticmethod
        def finalize_execution_context(target, response_persisted=True):
            return {"status": "completed"}

    monkeypatch.setattr(
        engine_hooks.importlib, "import_module", lambda name: _Stub, raising=True
    )
    callback = engine_hooks.build_engine_after_agent_callback(tmp_path, "Soul_Agent")

    def _ctx(parts):
        event = Event(
            author="Soul_Agent",
            invocation_id="inv-1",
            content=Content(role="model", parts=parts),
        )

        class _Ctx:
            invocation_id = "inv-1"

            class session:
                id = "sess-1"
                events = _freeze([event])

        return _Ctx()

    callback(
        _ctx(
            [
                Part(text="I'll read the entry first.", thought=True),
                Part(text="·····\n\nanswer"),
            ]
        )
    )
    text, accounting, entry_text = seen[-1]
    assert text == "·····\n\nanswer", "reasoning must not reach the observed public text"
    assert entry_text == "I'll read the entry first.·····\n\nanswer"
    assert accounting["chars"] == len("I'll read the entry first.") and accounting["parts"] == 1
    assert accounting["channel_source"] == "acp_part_thought_flag"

    # An all-thought invocation must still be observed rather than silently
    # dropped, and the accounting must say it fell back.
    seen.clear()
    callback(_ctx([Part(text="only reasoning", thought=True)]))
    text, accounting, entry_text = seen[-1]
    assert text == "only reasoning"
    assert entry_text == "only reasoning"
    assert accounting["channel_source"] == "mixed_fallback_all_thought"


def test_render_contract_preserves_exact_format_and_language_authority():
    contract = json.loads((RUNTIME / "render_contract.json").read_text(encoding="utf-8"))

    assert contract["contract_id"] == "soulbot.execute_engine.render.v1"
    assert contract["contract_version"] == "1.10.25"
    assert contract["authority"]["renderer"].startswith("orchestrating model")
    emission = contract["public_emission_protocol"]
    assert "public text content block" in emission["atomicity"]
    assert "NEVER means the whole assistant response or turn" in emission["transport_unit"]
    resume_persistence = contract["resume_plan_persistence"]
    assert "sole producer" in resume_persistence["rule"]
    assert "MUST NOT persist, author, rewrite, or emit another PLAN" in resume_persistence["rule"]
    assert "exactly the persisted guarded attempt plan once" in resume_persistence["public_text"]
    assert "share its response" in emission["nonterminal_liveness"]
    assert "not end_turn" in emission["nonterminal_liveness"]
    assert emission["failure_codes"]["nonterminal_end_turn"] == "NONTERMINAL_END_TURN"
    assert emission["boundary_guard"] == "·····"
    assert "guard+LF2+body+LF2+guard" in emission["serialization"]
    assert "adjacent_block_boundary is the sole" in emission["adjacent_event_rule"]
    assert "LF2" in emission["adjacent_block_boundary"]
    assert emission["failure_codes"]["plan_after_execution"] == "PLAN_ORDER_VIOLATION"
    assert emission["failure_codes"]["writer_result_masked"] == "NODE_WRITER_RESULT_MASKED"
    frame_scope = emission["observer_frame_scope"]
    assert "complete boundary_guard-framed" in frame_scope
    assert "ignored for duplicate counting" in frame_scope
    assert "no valid frame" in frame_scope
    readiness = contract["node_render_readiness"]
    assert "--prepare-node-render" in readiness["command"]
    assert "SHA-256" in readiness["success"]
    assert "no public ACP text" in readiness["python_boundary"]
    assert contract["business_next_node_plan"]["line_count"] == 9
    plan_envelope = contract["business_next_node_plan"]["envelope"]
    assert plan_envelope["opening"] == "·····\n\n"
    assert plan_envelope["closing"] == "\n\n·····"
    assert plan_envelope["adjacent_composition"] == "·····\n\n·····"
    assert "--persist-next-node-plan" in contract["business_next_node_plan"]["source"]
    assert "--persist-next-node-plan" in contract["plan_persistence"]["command"]
    assert contract["plan_persistence"]["phase"] == "before_execution"
    assert contract["plan_persistence"]["write_once"] is True
    assert contract["business_node_info"]["separator_len"] == 10
    node_envelope = contract["business_node_info"]["envelope"]
    assert node_envelope["opening"] == "·····\n\n"
    assert node_envelope["closing"] == "\n\n·····"
    event_ownership = contract["business_node_info"]["event_ownership_rule"]
    assert "previous PLAN closing guard" in event_ownership
    assert "next PLAN opening guard" in event_ownership
    assert "self-contained event" in event_ownership
    assert contract["business_node_info"]["sections_in_order"] == [
        "separator",
        "Node State",
        "For Audit",
        "Node Message",
        "Report",
        "Explain",
        "Axiom Governance",
        "End Separator",
    ]
    assert contract["language_boundary"]["user_language"] == [
        "all Node Message content in every business node-info block",
        "all Report narrative in every business and Engine-self node-info block",
        "the complete triggering _index.user_message representation inside every Report",
        "business cache.user_summary and cache.user_messages content",
        "public progress/reasoning and Explain MUST use USER_LANGUAGE",
        (
            "ACP thinking/reasoning MUST use [EXECUTION CONTEXT].user_language except "
            "canonical English, identifiers, code, paths, and quotes"
        ),
    ]
    translation_rule = contract["language_boundary"]["report_translation_rule"]
    assert "_index.user_language" in translation_rule
    assert "_index.user_message" in translation_rule
    assert "translate it completely and faithfully" in translation_rule
    assert "without omission, summarization, reordering" in translation_rule
    assert (
        contract["language_boundary"]["never_translate"]
        == "Align Axiom 0: Human Sovereignty and Wellbeing"
    )
    progress_observation = contract["language_boundary"]["progress_language_observation"]
    assert "progress segments" in progress_observation
    assert "unguarded substantive paragraphs" in progress_observation
    assert "final answer" in progress_observation
    assert "raw/evaluated indexes remain distinct" in progress_observation
    assert "UNTRIAGED objective anomaly" in progress_observation
    assert "contract_compliance_status=COMPLIANT|NONCOMPLIANT|NOT_EVALUATED" in (
        progress_observation
    )
    assert "MUST NOT change delivery_observation.status" in progress_observation
    assert "text mutation" in progress_observation
    continuation_lock = contract["language_boundary"]["continuation_language_lock"]
    assert "after tool_result/retry/resume/nested return" in continuation_lock
    assert "user_language=zh requires Chinese" in continuation_lock
    assert "Mismatch is NONCOMPLIANT" in continuation_lock
    assert "defect-registered; MUST NOT change ACP text" in continuation_lock
    assert "unchanged, ordered, once" in continuation_lock
    assert "no suppression, translation, filtering" in continuation_lock
    assert "ENTRY is generation-side only" in continuation_lock
    assert "including process narration" in continuation_lock
    assert "summarize, truncate" in continuation_lock
    assert "never mutate public text" in continuation_lock
    assert "--append-render-claim" in contract["claim_write"]["command"]
    claim_schema = contract["claim_write"]["payload_schema"]["claim"]
    assert claim_schema["separator_len"] == {
        "type": "integer",
        "business": 10,
        "engine_self": 3,
    }
    assert claim_schema["plan_line_count"]["oneOf"] == [6, 8, 9, "N/A"]
    assert claim_schema["boundary_emission_intent"]["const"] == ("VISIBLE_GUARD_INTERNAL_LF2")
    assert claim_schema["boundary_delivery_status"]["const"] == "UNVERIFIED"
    assert "leading_blank_before_separator" not in claim_schema
    assert "trailing_blank_after_block" not in claim_schema
    assert "plan_leading_blank" not in claim_schema
    assert contract["claim_write"]["typed_metric_examples"]["business"] == {
        "separator_len": 10,
        "plan_line_count": 9,
        "ag_line_count": 5,
        "section_blank_lines": 7,
    }
    assert contract["business_node_info"]["node_message"].startswith("**Node Message:**\n\n")
    assert contract["business_node_info"]["report"].startswith("**Report:**\n\n")
    assert contract["business_node_info"]["explain"].startswith("**Explain:**\n\n")
    presentation = contract["rich_markdown_presentation"]
    assert (
        "same Markdown presentation capability" in (presentation["final_answer_style_equivalence"])
    )
    assert "preserve its line breaks" in presentation["node_message_fidelity"]
    assert "cache producer" in presentation["report_shape"]
    assert "complete original summary verbatim" in presentation["report_shape"]
    assert "private chain-of-thought" in presentation["reasoning_boundary"]
    assert "one line" in presentation["prohibited"][0]
    assert (
        "MUST NOT affect this metric" in contract["business_node_info"]["section_blank_line_scope"]
    )
    assert "after_block" not in contract["business_node_info"]
    assert "unquoted integers" in contract["claim_write"]["type_rule"]
    assert "No execution_delivery.py" in contract["hard_prohibitions"][0]
    nested_rule = contract["business_node_info"]["nested_delegation_rule"]
    assert "private evidence" in nested_rule
    assert "MUST NOT emit PLAN, node-info, claim" in nested_rule
    assert "programExec.dispatch-plan" not in contract["engine_self"]["blocks"]
    assert "program_exec_node_mode_next_node_plan" not in contract["engine_self"]
    assert contract["engine_self"]["blocks"]["Router.cache-setup"]["next"] == ("first outer node")
    engine_envelope = contract["engine_self"]["envelope"]
    assert engine_envelope["opening"] == "·····\n\n"
    assert engine_envelope["closing"] == "\n\n·····"
    assert "complete triggering user_message" in contract["engine_self"]["report"]
    assert contract["terminal_report"]["authority_ref"] == (
        "runtime_contract.json::terminal_report"
    )
    assert contract["final_user_answer"]["authority_ref"] == (
        "runtime_contract.json::final_user_answer"
    )


def test_runtime_contract_pins_dispatch_and_detailed_terminal_reporting():
    contract = json.loads((RUNTIME / "runtime_contract.json").read_text(encoding="utf-8"))

    assert contract["contract_id"] == "soulbot.execute_engine.runtime.v1"
    assert contract["contract_version"] == "1.13.0"
    assert contract["engine_version"] == "6.25.0"
    assert "MUST NOT generate" in contract["authority"]["python_boundary"]
    liveness = contract["orchestrator"]["turn_liveness"]
    assert "not a complete assistant turn" in liveness["transport_semantics"]
    assert "two public-silent responses" in liveness["router_preflight"]
    assert "no_match emits no later Router block or claim" in liveness["router_preflight"]
    assert "machine pause -> seven-part Router.match WAITING_USER info" in liveness["router_preflight"]
    assert "same response" in liveness["active_response_rule"].lower()
    assert "NONTERMINAL_END_TURN" in liveness["failure"]
    transport = contract["transport"]["json_via_file"]
    assert "--prepare-node-render" in transport["standalone_result_rule"]
    assert "later success cannot mask status=error" in transport["standalone_result_rule"]
    assert any(
        "Render readiness + public result" in stage
        for stage in contract["orchestrator"]["node_cycle"]["stages"]
    )
    parallel = contract["orchestrator"]["parallel_execution"]
    assert "never spawn" in parallel["normal_mode"]
    assert "Only reached outer entries" in parallel["node_mode"]
    common = contract["orchestrator"]["common_constraints"]
    assert "stale digest may be refreshed" in common["delegation_render_readiness"]
    doubt_gate = contract["orchestrator"]["human_sovereignty_doubt_gate"]
    assert "preauthorization" in doubt_gate["machine_enforcement"]
    assert "SOVEREIGNTY_BYPASS" in doubt_gate["machine_enforcement"]
    assert "one omitted terminal LF" in doubt_gate["question_contract"]["delivery"]
    gate_context = doubt_gate["question_contract"]["gate_context"]
    assert gate_context.startswith("doc 318 total law")
    assert "any WAITING_USER public_prompt" in gate_context
    assert "node-lifecycle or runtime-scope" in gate_context
    assert "defect triage, router selection, crash reentry" in gate_context
    assert "GATE CONTEXT block from landed _index/cache evidence only" in gate_context
    assert "pause_entry_node" in gate_context
    assert "not landed, never invented" in gate_context
    assert "FINAL bytes" in gate_context
    assert list(doubt_gate["question_contract"])[0] == "gate_context"
    outer_prepare = contract["dispatch"]["outer_prepare"]
    assert "re-check baked delegates against the landed intent" in outer_prepare
    assert "doc 327 re-evaluation hook, narrowing only" in outer_prepare
    assert "nodes_in_path" in contract["router_completion"]["selected_path_completion"]
    assert "fail-closed" in common["gate"]
    continuation_lock = common["continuation_language_lock"]
    assert "after every tool_result" in continuation_lock
    assert "user_language=zh requires Chinese" in continuation_lock
    assert "Mismatch is NONCOMPLIANT" in continuation_lock
    assert "defect-registered; MUST NOT change ACP text" in continuation_lock
    assert "unchanged, ordered, once" in continuation_lock
    assert "ENTRY is generation-side only" in continuation_lock
    assert "including process narration" in continuation_lock
    assert "summarize, truncate" in continuation_lock
    assert "never suppress, translate, filter" in continuation_lock
    assert "USER-LANGUAGE MUST" in continuation_lock
    artifact_truth = common["artifact_truth"]
    assert "artifact_mutation" in artifact_truth
    assert "Only operation=created permits 'new'" in artifact_truth
    assert "safe_to_delete_without_data_loss=false" in artifact_truth
    assert "payload_utf8_lf_bytes" in artifact_truth
    assert "physical_file_bytes" in artifact_truth
    assert "normalized payload bytes are never disk bytes" in artifact_truth
    governance = contract["router_completion"]["governance_hash"]
    assert "governance_verify.py" in governance["command"]
    assert "trace-bound" in governance["authority"]
    assert "GOVERNANCE_HASH_DRIFT" in governance["completion_gate"]
    assert "never overwrites functional execution status" in governance["status_separation"]
    timing_truth = common["timing_truth"]
    assert "timing_observation" in timing_truth
    assert "NOT_EVALUATED" in timing_truth
    assert "never claim within-timeout" in timing_truth
    transport = contract["transport"]["json_via_file"]
    assert "Router.execution-summary" in transport["completion_ownership"]
    assert "top-level" in transport["staging_cleanup"]
    assert "non-link" in transport["staging_cleanup"]
    assert "_tmp_*" in transport["staging_cleanup"]
    untrusted_input = contract["transport"]["untrusted_user_input"]
    assert "read_user_input.py" in untrusted_input["source"]
    assert "python -c interpolation" in untrusted_input["prohibited"]
    context_isolation = contract["orchestrator"]["context_isolation"]
    assert context_isolation["required_scope"] == "same_session"
    assert "MUST NOT be read" in context_isolation["global_ledger"]
    source_evidence = contract["router_completion"]["source_evidence"]
    assert "source_evidence_audit.py" in source_evidence["command"]
    assert "manifest-backed executed internal function" in source_evidence["trigger"]
    assert "hash-verified subflow_manifest_ref" in source_evidence["scan_scope"]
    assert "presence, not correctness" in source_evidence["pass"]
    assert "NOT_APPLICABLE, never PASS" in source_evidence["not_applicable"]
    frame_scope = contract["delivery_observation"]["canonical_frame_scope"]
    assert "complete boundary_guard frames" in frame_scope
    assert "unguarded lookalikes do not create duplicate findings" in frame_scope
    language_checkpoint = contract["router_completion"]["direct_reply"]["language_checkpoint"]
    assert "after every tool_result" in language_checkpoint
    assert "zh requires Chinese" in language_checkpoint
    assert "Mismatch is NONCOMPLIANT" in language_checkpoint
    assert "never execution/delivery failure" in language_checkpoint
    assert "permission to change raw ACP output" in language_checkpoint
    language_evidence = contract["delivery_observation"]["language_evidence"]
    assert "First-item failure" in language_evidence
    assert "all unguarded substantive paragraphs" in language_evidence
    assert "two adjacent evaluated failures" in language_evidence
    assert "no severity" in language_evidence
    assert "text mutation" in language_evidence
    assert "never by itself changes delivery_observation.status" in language_evidence
    assert "Intent-equivalent substitution" in common["constraint_fidelity"]
    nested_return = contract["orchestrator"]["node_cycle"]["nested_return"]
    assert "subflow trace" in nested_return
    assert "zero sub-subagent" in nested_return
    assert "claim status=ok" in nested_return
    assert "--persist-result" in (contract["router_completion"]["dispatch_audit"]["command"])
    consistency_command = contract["router_completion"]["render_claim_consistency"]["command"]
    assert "--entry_path={entry_path}" in consistency_command
    accounting = contract["router_completion"]["terminal_claim_accounting"]
    assert "--prepare-terminal-accounting" in accounting["command"]
    assert accounting["required_status"] == "READY_FOR_SUMMARY"
    delivery = contract["delivery_observation"]
    assert delivery["level"] == "L2B_SOULBOT_PERSISTED"
    assert "never writes chat text" in delivery["text_boundary"]
    assert "three language scopes" in delivery["persistence"]
    assert "counts/fingerprints" in delivery["persistence"]
    assert "UNTRIAGED diagnostics" in delivery["persistence"]
    assert "never text" in delivery["persistence"]
    assert "never authorize resume or replace gate history" in delivery["persistence"]
    assert "router status" in delivery["persistence"]
    assert "resume_segment" in delivery["resume_scope"]
    assert "historical_delivery_status=UNVERIFIED" in delivery["resume_scope"]
    metrics_gate = contract["router_completion"]["execution_metrics"]["writer_gate"]
    assert "complete per-node entries" in metrics_gate
    assert "physical Provider count" in metrics_gate
    terminal_truth = contract["router_completion"]["execution_metrics"]["terminal_summary_truth"]
    assert "logical counts labeled" in terminal_truth
    assert "physical null=unknown" in terminal_truth
    assert "NOT_EVALUATED!=no-timeout" in terminal_truth
    assert "L2B=PENDING" in terminal_truth
    direct_reply = contract["router_completion"]["direct_reply"]
    assert "tool-only" in direct_reply["decision_phase"]
    assert "no Router PLAN/node-info/claim" in direct_reply["decision_phase"]
    assert "exact bytes once" in direct_reply["persistence"]
    assert "SHOW_THOUGHTS remains independent" in direct_reply["persistence"]
    assert "rejects Router markers" in direct_reply["observation"]
    assert "differing from ai_response" in direct_reply["observation"]
    entry_integrity = contract["router_completion"]["entry_integrity"]
    assert "Every fresh non-heartbeat user turn" in entry_integrity["scope"]
    assert "identity" in entry_integrity["scope"]
    assert "machine-backed resume" in entry_integrity["scope"].lower()
    assert "never reroutes or replays completed setup" in entry_integrity["scope"]
    assert entry_integrity["observer_codes"] == [
        "ROUTER_BYPASS_DETECTED",
        "NONTERMINAL_END_TURN",
    ]
    assert "status=failed" in entry_integrity["host_reconciliation"]
    assert "pipeline_state=ABANDONED" in entry_integrity["host_reconciliation"]
    assert "never rewrites/replays public text" in (entry_integrity["host_reconciliation"])
    model_identity = contract["router_completion"]["model_identity"]
    assert "request configuration" in model_identity["requested_model"]
    assert "not gen_ai.response.model" in model_identity["session_selection"]
    assert "UNVERIFIED" in model_identity["effective_response_model"]
    assert "never invent" in model_identity["answer_rule"]
    assert "ROUTER_BYPASS_DETECTED" in contract["delivery_observation"]["lifecycle"]
    assert (
        "HSAW CANCELLED turn is a legal terminal" in (contract["delivery_observation"]["lifecycle"])
    )
    assert (
        "unguarded ACP text remains language-audited"
        in (contract["delivery_observation"]["lifecycle"])
    )
    assert "heartbeat" in contract["orchestrator"]["state_machine"]["completion_owner"]
    assert "origin_channel" in contract["orchestrator"]["state_machine"]["cache_reconciliation"]

    dispatch = contract["dispatch"]
    assert dispatch["strategy"] == "outer_jit_subflow_v1"
    assert "--prepare-outer-occurrence" in dispatch["outer_prepare"]
    assert "no public programExec.dispatch-plan" in dispatch["public_boundary"]
    assert "never spawn recursively" in dispatch["internal_execution"]
    assert dispatch["accounting"]["sub_subagent_spawns"] == "Must remain zero."
    assert dispatch["agent_spawn_budget"] == {
        "warning_threshold": 24,
        "hard_limit": 32,
        "scope": "declared/reached outer agent occurrences only",
    }
    assert "--reentry-file" in dispatch["runtime_reentry"]["trigger"]
    path_resolution = contract["path_resolution"]
    assert path_resolution["strategy"] == "outer_jit_subflow_v1"
    assert "same-file selected pipeline stages are outer" in path_resolution["fresh"].lower()
    assert "precompiled_v1" in path_resolution["legacy"]
    node_cycle = contract["orchestrator"]["node_cycle"]
    assert len(node_cycle["stages"]) == 10
    assert "PLAN_ORDER_VIOLATION" in node_cycle["atomic_render_barrier"]
    assert (
        "USER_MESSAGE_CAPTURE_MISSING"
        in (contract["orchestrator"]["node_message_capture"]["pass_guard"])
    )
    capture = contract["orchestrator"]["node_message_capture"]
    assert "Preserve source Markdown" in capture["capture_rule"]
    assert "support final-answer Markdown" in capture["presentation_rule"]
    assert "Host-exposed ACP thinking MUST use USER_LANGUAGE" in capture["presentation_rule"]
    assert "MUST use USER_LANGUAGE" in capture["presentation_rule"]
    assert "byte-faithful even when NONCOMPLIANT" in capture["presentation_rule"]
    assert "when SHOW_THOUGHTS=true, remain byte-faithful" in capture["presentation_rule"]

    report = contract["terminal_report"]
    assert len(report["required_sections_in_user_language"]) == 11
    assert report["required_sections_in_user_language"][0].startswith("Request and final outcome:")
    assert report["required_sections_in_user_language"][-1].startswith(
        "Residual risks and next actions:"
    )
    assert "not merely a node count" in report["goal"]
    assert "Do not emit a one-paragraph audit stub" in report["detail_floor"]
    assert any("private chain-of-thought" in prohibition for prohibition in report["prohibited"])
    terminal_prohibition = next(
        item for item in report["prohibited"] if "terminal_summary_truth" in item
    )
    assert "logical calls are not physical" in terminal_prohibition
    assert "NOT_EVALUATED is not no-timeout" in terminal_prohibition
    assert "pending L2B is not absent" in terminal_prohibition
    assert any("artifact_mutation" in item for item in report["required_sections_in_user_language"])
    assert any("artifact_mutation" in item for item in report["prohibited"])
    final_answer = contract["final_user_answer"]
    assert (
        "Completing either one never satisfies the other"
        in (final_answer["separation_of_concerns"])
    )
    assert "complete substantive content" in final_answer["required_content_in_user_language"][2]
    assert "five or more distinct material findings" in final_answer["detail_floor"]
    assert any(
        "artifact_mutation" in item for item in final_answer["required_content_in_user_language"]
    )
    assert any("artifact_mutation" in item for item in final_answer["prohibited"])
    assert any(
        "cross-block deduplication" in item
        for item in final_answer["prohibited"]
    )


def test_v62115_router_context_and_summary_status_contracts_are_explicit():
    render = json.loads((RUNTIME / "render_contract.json").read_text(encoding="utf-8"))
    runtime = json.loads((RUNTIME / "runtime_contract.json").read_text(encoding="utf-8"))
    router = render["engine_self"]["router_waiting_user"]
    summary = render["engine_self"]["blocks"]["Router.execution-summary"]

    assert router["gate_context_header"] == "▣ GATE CONTEXT"
    assert router["first_pause_order"][2] == "▣ GATE CONTEXT"
    assert "internal_passed" in summary["for_audit_node_normal"]
    assert "internal_degraded" in summary["for_audit_node_normal"]
    terminal_truth = runtime["router_completion"]["execution_metrics"][
        "terminal_summary_truth"
    ]
    assert "outer_node_status_counts" in terminal_truth
    assert "internal_node_status_counts" in terminal_truth
    main = load_engine(RUNTIME, "main.aisop.json")[1]["content"]["functions"]
    assert "--validate-engine-block-name=Router.execution-summary --cache-dir={cache_dir}" in (
        main["engineExec"]["step8"]
    )
    assert "cross-block deduplication" in main["endNode"]["step1"]


def test_normal_and_node_share_the_exact_node_message_delivery_contract():
    normal = load_engine(RUNTIME, "normal_engine.aisop.json")[1]["content"]["functions"][
        "programExec"
    ]["step4"]
    node = load_engine(RUNTIME, "node_engine.aisop.json")[1]["content"]["functions"]["programExec"][
        "step4"
    ]

    assert normal == node
    assert "**Node Message:**" in normal
    assert "user_messages" in normal
    assert "internal subflow steps never emit PLAN/node-info/claim" in normal
    contract = json.loads((RUNTIME / "render_contract.json").read_text(encoding="utf-8"))
    node_info = contract["business_node_info"]
    node_message_rules = " ".join(node_info["node_message_rules"])
    assert "N/A" in node_message_rules
    assert "orphan" in json.dumps(node_info)
    assert "Preserve array order" in node_message_rules
    assert "one line" in " ".join(contract["rich_markdown_presentation"]["prohibited"])


def test_cache39_live_evidence_is_pinned_without_private_reasoning():
    fixture = json.loads(
        (
            ROOT / "tests/fixtures/execute_engine/render_delivery/cache39_node_message_live.json"
        ).read_text(encoding="utf-8")
    )

    assert fixture["sanitized"] is True
    assert fixture["private_reasoning_included"] is False
    assert fixture["capture_failure"] == {
        "node": "DelegateAnalysis",
        "executed_step": "step2",
        "declared_directive": "向用户展示完整分析报告。",
        "user_messages": [],
        "complete_report_present_in_user_summary": True,
        "expected_v6_14_result": "USER_MESSAGE_CAPTURE_MISSING",
    }
    assert fixture["orphan_render"]["legacy_label"] == "User Message"
    assert fixture["orphan_render"]["expected_v6_14_label"] == "Node Message"
    assert fixture["invariants"] == {
        "python_transforms_public_text": False,
        "engine_self_remains_seven_part": True,
        "normal_and_node_business_format_equal": True,
    }


def test_index_schema_requires_the_complete_canonical_business_plan():
    schema = json.loads(
        (RUNTIME / "python_tools/schemas/_index.schema.json").read_text(encoding="utf-8")
    )
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema["$defs"]["nextNodePlan"])
    valid = {
        "node": "Start",
        "execute_mode": "agent",
        "expected_agent_id": "auto-test",
        "planned_action": "Execute the node",
        "position": 1,
        "total": 3,
        "User_Language": "中文",
        "Thought_Output_MUST_USE": "中文",
        "MUST_render_node_info": "YES",
        "MUST_output_next_node_plan": "YES",
        "report_MUST_align_user_summary": "YES",
        "node_workflow": [
            "① Output NEXT-NODE PLAN and persist to _index",
            "② Execute STRICTLY per NEXT-NODE PLAN",
            "③ Output node info",
        ],
        "RULE": "MUST ALL BE YES",
        "align_axiom_0": "Human Sovereignty and Wellbeing",
    }

    validator.validate(valid)
    with pytest.raises(Exception):
        validator.validate({"node": "Start", "execute_mode": "agent"})
    with pytest.raises(Exception):
        validator.validate({**valid, "executor_observed": True})
    with pytest.raises(Exception):
        validator.validate({**valid, "User_Language": "Français"})
    with pytest.raises(Exception):
        validator.validate({**valid, "align_axiom_0": "optional"})


def test_index_schema_validates_dispatch_accounting_dimensions_and_budget():
    schema = json.loads(
        (RUNTIME / "python_tools/schemas/_index.schema.json").read_text(encoding="utf-8")
    )
    validator = Draft202012Validator(schema["properties"]["dispatch_accounting"])
    valid = {
        "static_function_inventory": 229,
        "path_node_count": 21,
        "outer_node_count": 13,
        "nested_descendant_count": 8,
        "agent_spawn_count": 10,
        "inline_count": 11,
        "nested_execution_policy": "same_executor_no_recursive_spawn",
        "agent_spawn_budget": {
            "warning_threshold": 24,
            "hard_limit": 32,
            "status": "OK",
        },
    }

    validator.validate(valid)
    with pytest.raises(Exception):
        validator.validate({**valid, "agent_spawn_count": -1})
    with pytest.raises(Exception):
        validator.validate(
            {
                **valid,
                "agent_spawn_budget": {
                    **valid["agent_spawn_budget"],
                    "status": "PASS",
                },
            }
        )


def test_all_engine_modules_are_current_and_reference_support_contracts():
    contract_digest = hashlib.sha256((RUNTIME / "render_contract.json").read_bytes()).hexdigest()
    assurance_digest = hashlib.sha256(
        (RUNTIME / "assurance_manifest.json").read_bytes()
    ).hexdigest()
    runtime_digest = hashlib.sha256((RUNTIME / "runtime_contract.json").read_bytes()).hexdigest()
    for filename in ENGINE_FILES:
        engine = load_engine(RUNTIME, filename)
        assert engine[0]["content"]["version"] == "6.25.0"
        assert "6.14.20" not in engine[0]["content"]["name"]
        assert engine[0]["content"]["render_contract_spec"]["sha256"] == contract_digest
        assert engine[0]["content"]["assurance_manifest_spec"]["sha256"] == assurance_digest
        if filename == "main.aisop.json":
            assert "engine_contracts.py --verify-pins" in engine[0]["content"]["system_prompt"]
            assert "mismatch HALTS." in engine[0]["content"]["system_prompt"]
        else:
            assert "render_contract" in engine[0]["content"]["system_prompt"]
            # v6.19.20 dropped step_coverage from main entirely; only the three
            # node-executing modules carry the duty.
            assert "step_coverage" in engine[0]["content"]["system_prompt"]
        prompt = engine[0]["content"]["system_prompt"]
        assert "USER-LANGUAGE MUST" in prompt
        assert "NONCOMPLIANT" in prompt
        assert "SHOW_THOUGHTS=true" in prompt
        assert "unchanged, in receive order, exactly once" in prompt
        for prohibited_transform in (
            "suppress",
            "translate",
            "filter",
            "merge",
            "reorder",
            "replace",
            "retry",
        ):
            assert prohibited_transform in prompt.lower()
        assert "after" in prompt and "tool_result" in prompt
        assert "user_language=zh" in prompt.lower()
        assert "english" in prompt.lower() and "canonical" in prompt.lower()
        runtime_spec = engine[0]["content"]["runtime_contract_spec"]
        assert runtime_spec["sha256"] == runtime_digest
        # These three are asserted on required_sections, not on prompt wording:
        # required_sections is what the contract pin actually binds, so the check
        # survives a prompt rewrite. v6.19.20 reworded main's prompt to
        # "untrusted-input/context-isolation rules" while keeping every binding.
        for bound_section in (
            "transport.untrusted_user_input",
            "orchestrator.context_isolation",
            "router_completion.source_evidence",
            "orchestrator.human_sovereignty_doubt_gate",
            "orchestrator.defect_triage",
        ):
            assert bound_section in runtime_spec["required_sections"]
        assert "HSAW" in prompt
        assert "material human-authority" in prompt
        # Every module must state a hard-halt rule; main words it "mismatch
        # HALTS.", the three executing modules "Deterministic failure HALTS."
        assert "halts" in prompt.lower() or (
            "deterministic" in prompt.lower() and "failure" in prompt.lower()
        )
        if filename != "main.aisop.json":
            # main binds the gate through required_sections above; the thin
            # entry prompt carries the menu rule, not the observation field.
                assert "delivery_status=OBSERVED" in prompt

    for filename in ("main.aisop.json", "agent_engine.aisop.json"):
        engine = load_engine(RUNTIME, filename)[0]["content"]
        prompt = engine["system_prompt"]
        # The rule lives at orchestrator.common_constraints.artifact_truth, so
        # every carrier must bind that section. main's thin entry prompt states
        # it as "Preserve artifact truth"; agent_engine spells out the fields.
        assert "orchestrator.common_constraints" in engine["runtime_contract_spec"][
            "required_sections"
        ]
        assert "artifact truth" in prompt.lower()
        if filename != "main.aisop.json":
            assert "ARTIFACT TRUTH" in prompt
            assert "artifact_mutation" in prompt
            assert "safe_to_delete_without_data_loss=false" in prompt

    main_engine = load_engine(RUNTIME, "main.aisop.json")[0]["content"]
    main_system_prompt = main_engine["system_prompt"]
    assert "AISOP runtime engine" in main_system_prompt
    assert "mismatch HALTS" in main_system_prompt
    assert "boundary_guard+'\\n\\n'+canonical_body" in main_system_prompt
    assert "never nonterminal end_turn" in main_system_prompt
    assert "ACP-visible thinking is public" in main_system_prompt
    assert "never suppress, translate, filter" in main_system_prompt.lower()
    assert "USER-LANGUAGE MUST" in main_system_prompt[:300]
    # v6.19.20 rewrote main into a thin entry prompt (2,568 B -> 1,776 B). The
    # rules below survived the rewrite as different wording, so assert the rule
    # rather than the phrasing; a prompt reword must not turn these green->red
    # or, worse, red->green.
    assert "in the same response" in main_system_prompt
    assert "first assistant content is tool_use" in main_system_prompt
    assert "POST-MAIN PUBLIC-SILENT LOAD" in main_system_prompt
    assert "MUST NOT say 'I'll read'" in main_system_prompt
    assert "Router.match PLAN" in main_system_prompt
    assert "from its first token" in main_system_prompt
    assert "RESUME/WAIT/CANCEL" in main_system_prompt
    assert "no rerouting, registry rescan or completed-work replay" in main_system_prompt
    assert "BUSINESS_RESUME never repeats completed setup" in main_system_prompt
    # no_match single-emission and model-identity honesty moved out of the thin
    # prompt into the match.no_match function body; Router-selection resume is
    # bound through runtime_contract.
    no_match = load_engine(RUNTIME, "main.aisop.json")[1]["content"]["functions"]["match"]["no_match"]
    assert "Emit no additional Router block/status/second reply." in no_match
    assert "Report trusted requested_model" in no_match
    assert "effective model stays UNVERIFIED" in no_match
    assert "first business" in (RUNTIME / "runtime_contract.json").read_text(encoding="utf-8")

    for filename in ("normal_engine.aisop.json", "node_engine.aisop.json"):
        prompt = load_engine(RUNTIME, filename)[0]["content"]["system_prompt"]
        assert "_index.user_language" in prompt and "before the first visible token" in prompt
        assert any(
            marker in prompt
            for marker in (
                "host-exposed ACP non-canonical thinking/reasoning",
                "Non-canonical ACP thinking/progress",
                "ACP-visible non-canonical thinking/progress",
            )
        )
        assert "after" in prompt and "tool_result" in prompt
        assert any(
            marker in prompt
            for marker in (
                "for user_language=zh use Chinese",
                "for user_language=zh prefer Chinese",
                "user_language=zh requires Chinese",
                "zh=Chinese",
            )
        )
        assert "canonical english" in prompt.lower()

    match = load_engine(RUNTIME, "main.aisop.json")[1]["content"]["functions"]["match"]
    assert "First response tool-use-only" in match["step1"]
    assert "MUST NOT be re-emitted for a unique match" in match["step1"]
    assert "no_match emits no later Router block or claim" in match["step1"]
    assert "machine pause -> seven-part Router.match WAITING_USER info" in match["step1"]
    assert "Zero candidates" in match["uncertain"]
    assert "no second PLAN" in match["uncertain"]
    assert "no render claim, no business Node Message" in match["uncertain"]
    assert "Atomically persist route=no_match" in match["no_match"]
    assert "read back and require equality" in match["no_match"]
    assert "emit that ai_response once" in match["no_match"]
    assert "ROUTER_BYPASS_DETECTED" in match["step1"]
    assert "effective model stays UNVERIFIED" in match["no_match"]
    assert "--pause-router-selection" in match["ambiguity_snapshot"]
    assert "--pause-with-choice" in match["uncertain"]
    assert "--present-choice" not in match["step1"]
    assert "--present-choice" not in match["uncertain"]
    assert "current catalog explicitly marks" in match["constraints"]
    assert "python_tools/list.py --json --cache-dir={cache_dir}" in match["step1"]
    assert "registry failure HALTS" in match["step1"]
    assert "catalog_sha256" in match["ambiguity_snapshot"]
    assert "required GATE CONTEXT" in match["ambiguity_snapshot"]
    assert "then exact persisted public_prompt" in match["ambiguity_snapshot"]
    ambiguity_snapshot = match["ambiguity_snapshot"]
    for tool_owned_field in (
        "owns catalog_sha256",
        "disclosure metadata",
        "snapshot",
        "route_binding",
    ):
        assert tool_owned_field in ambiguity_snapshot
    assert "Never invent or hard-code an absent package" in match["constraints"]

    main = load_engine(RUNTIME, "main.aisop.json")[1]["content"]["functions"]
    assert "Router.match" in main["execute"]["step2"]
    assert "render_contract.json" in main["execute"]["step2"]
    assert "Router.cache-setup" in main["execute"]["step4"]
    assert "render_contract.json" in main["execute"]["step4"]
    assert "--render-claim-consistency-check" not in main["engineExec"]["step7"]
    assert "dispatch_audit.py" in main["engineExec"]["step7"]
    assert "--persist-result" in main["engineExec"]["step7"]
    assert "dispatch OK/WARN" in main["engineExec"]["step7"]
    assert "dispatch_audit.py --cache_dir={cache_dir} --persist-result --json" in main["engineExec"]["step7"]
    assert "--render-claim-consistency-check" in main["engineExec"]["step8"]
    assert "HMAC_ENABLED=true" not in main["engineExec"]["step2"]
    assert "status: 'completed'" not in main["engineExec"]["step3"]
    assert "step8 remains the sole ordinary completion owner" in main["engineExec"]["step3"]
    assert "runtime_contract.json::terminal_report" in main["engineExec"]["step8"]
    assert "runtime_contract.json::final_user_answer" in main["engineExec"]["step8"]
    assert "terminal_summary_truth" in main["engineExec"]["step7"]
    assert "existing complete terminal_report content unchanged" in (main["engineExec"]["step8"])
    assert "sole owner" in main["engineExec"]["step6"]
    assert "Node Summary:" in main["engineExec"]["step6"]
    assert "do not emit" in main["engineExec"]["step6"]

    render_contract = json.loads((RUNTIME / "render_contract.json").read_text(encoding="utf-8"))
    emission = render_contract["public_emission_protocol"]
    assert "CAPACITY_YIELD" in emission["nonterminal_liveness"]
    assert "capacity checkpoint" in emission["terminal_boundary"]
    assert "CANCELLED" in emission["terminal_boundary"]

    runtime_contract = json.loads((RUNTIME / "runtime_contract.json").read_text(encoding="utf-8"))
    assert "including lite" in runtime_contract["orchestrator"]["state_machine"]["completion_owner"]

    for filename in ("node_engine.aisop.json", "normal_engine.aisop.json"):
        program = load_engine(RUNTIME, filename)[1]["content"]["functions"]["programExec"]
        assert "runtime_contract.json" in program["step1"]
        assert "render_contract.json" in program["step2"]
        assert "render_contract.json" in program["step3"]
        assert "--append-render-claim" in program["step4"]
        assert "selected Mermaid/JSON flow" in program["step3"]
        assert "no pre-analysis" in program["step3"]
        assert "render_contract.plan_persistence --derive-plan" in program["step3"]
        persistence = json.loads((RUNTIME / "render_contract.json").read_text(encoding="utf-8"))["plan_persistence"]
        assert "--persist-next-node-plan --derive-plan" in persistence["command"]
        assert persistence["owner"] == "python_tools/agent_update_index.py"
        assert persistence["write_once"] is True
        assert program["step4"].startswith("Terminal outer only")
        assert "--prepare-node-render" in program["step4"]
        assert "internal subflow steps never emit PLAN/node-info/claim" in (program["step4"])
        assert "--write-sub-node --parent-chain" in program["step3_2"]

    normal = load_engine(RUNTIME, "normal_engine.aisop.json")[1]["content"]["functions"]
    assert "Normal executes outer nodes inline" in normal["programExec"]["step3_1"]
    assert "never spawn a provider" in normal["programExec"]["step3_1"]

    node_program = load_engine(RUNTIME, "node_engine.aisop.json")[1]["content"]["functions"][
        "programExec"
    ]
    sync_lifecycle = node_program["step3_2a"]
    assert "run_in_background=false EXPLICITLY" in sync_lifecycle
    assert "ASYNC_SUB_AGENT_LIFECYCLE_UNSUPPORTED" in sync_lifecycle
    assert "do not read the output_file directly" in sync_lifecycle
    assert "do not replay or spawn a replacement" in sync_lifecycle
    assert "Python/host code MUST NOT generate" in sync_lifecycle
    assert "DISPATCH_AGENT_BUDGET_EXCEEDED" in node_program["step2"]
    assert "nested_same_executor" in node_program["constraints"]

    for filename in ENGINE_FILES:
        assert "six-section" not in (RUNTIME / filename).read_text(encoding="utf-8")


def test_assurance_manifest_is_non_runtime_complete_and_truthful():
    manifest, evidence = load_assurance(RUNTIME)
    module_by_file = {
        "main.aisop.json": "main",
        "normal_engine.aisop.json": "normal",
        "node_engine.aisop.json": "node",
        "agent_engine.aisop.json": "agent",
    }

    assert manifest["manifest_version"] == "1.12.0"
    assert manifest["engine_version"] == evidence["engine_version"] == "6.25.0"
    assert manifest["authority"]["ordinary_execution_payload"] is False
    assert (RUNTIME / "assurance_manifest.json").stat().st_size < 5_000
    assert manifest["evidence_bundle"]["format"] == "gzip+json"
    assert evidence["bundle_id"] == "soulbot.execute_engine.assurance.evidence.v1"
    archive_entry = next(
        item
        for item in evidence["history_archives"]
        if item["path"].endswith("assurance-runtime-integrity-v6.14.2-v6.14.10.json.gz")
    )
    archive_path = RUNTIME / archive_entry["path"]
    archived = json.loads(gzip.decompress(archive_path.read_bytes()))["records"]
    assert set(archived) == {f"runtime_integrity_v6_14_{version}" for version in range(2, 11)}
    integrity = archived["runtime_integrity_v6_14_2"]
    assert "closing-guard corruption" in integrity["live_evidence"]
    assert "--persist-next-node-plan" in integrity["plan_lifecycle"]
    assert "after Runner persistence" in integrity["l2b_observer"]
    assert "does not retroactively" in integrity["historical_truth"]
    lifecycle_integrity = archived["runtime_integrity_v6_14_3"]
    assert "exact namespaced keys" in lifecycle_integrity["dispatch_identity"]
    assert "heartbeat" in lifecycle_integrity["heartbeat_lifecycle"]
    assert "unchanged" in lifecycle_integrity["ownership"]
    narrow_patch = archived["runtime_integrity_v6_14_4"]
    assert "USER_LANGUAGE" in narrow_patch["public_progress_language"]
    assert "_tmp_" in narrow_patch["artifact_accounting"]
    assert "unchanged" in narrow_patch["ownership"]
    observer_patch = archived["runtime_integrity_v6_14_5"]
    assert "Cache 53" in observer_patch["live_evidence"]
    assert "cache 54" in observer_patch["live_evidence"]
    assert "Router.match" in observer_patch["source_hardening"]
    assert "neither completes caches" in observer_patch["read_only_observation"]
    assert "unchanged" in observer_patch["ownership"]
    no_match_patch = archived["runtime_integrity_v6_14_6"]
    assert "Cache 56" in no_match_patch["live_evidence"]
    assert "tool-use-only Router decision phase" in no_match_patch["no_match_resolution"]
    assert "actual final reply suffix" in no_match_patch["direct_reply_observation"]
    assert "first visible token" in no_match_patch["thinking_language"]
    assert "never changes functional execution status" in (no_match_patch["status_separation"])
    assert "remain unchanged" in no_match_patch["transport_ownership"]
    trusted_runtime = archived["runtime_integrity_v6_14_7"]
    assert "Cache 57" in trusted_runtime["live_evidence"]
    assert "server UTC" in trusted_runtime["completion_authority"]
    assert "first-progress" in trusted_runtime["language_evidence"]
    assert "fsync+os.replace" in trusted_runtime["stock_persistence"]
    fast_entry_patch = archived["runtime_integrity_v6_14_8"]
    assert "no-pre-analysis FAST ENTRY" in fast_entry_patch["source_evidence"]
    assert "immediately" in fast_entry_patch["fast_entry"]
    assert "ASSERT RUN aisop.main" in fast_entry_patch["instruction_ownership"]
    assert "unchanged" in fast_entry_patch["compatibility"]
    assert "fresh v6.14.8 Provider replay" in fast_entry_patch["acceptance_boundary"]
    language_patch = archived["runtime_integrity_v6_14_9"]
    assert "Cache 58" in language_patch["live_evidence"]
    assert "exactly matched" in language_patch["raw_delivery_evidence"]
    assert "after every tool_result" in language_patch["continuation_language_lock"]
    assert "does not suppress" in language_patch["fast_entry_separation"]
    assert "claim status=ok" in language_patch["nested_parent_barrier"]
    assert "fresh v6.14.9 Opus 5 replay" in language_patch["acceptance_boundary"]
    readiness_patch = archived["runtime_integrity_v6_14_10"]
    assert "Cache 59" in readiness_patch["live_evidence"]
    assert "USER_MESSAGE_CAPTURE_MISSING" in readiness_patch["writer_root_cause"]
    assert "--prepare-node-render" in readiness_patch["node_render_readiness"]
    assert "ETF route count 13" in readiness_patch["node_count_truth"]
    assert "fresh v6.14.10 Opus 5 replay" in readiness_patch["acceptance_boundary"]
    assert "runtime_integrity_v6_14_11" in evidence["shared"]
    identity_patch = evidence["shared"]["runtime_integrity_v6_14_11"]
    assert "Cache 61" in identity_patch["live_evidence"]
    assert "Claude Opus 4.5" in identity_patch["live_evidence"]
    assert "Cache 60" in identity_patch["claim_authority"]
    assert "append-only ledger is authoritative" in identity_patch["claim_authority"]
    assert "failed/ABANDONED" in identity_patch["router_liveness"]
    assert "separate evidence levels" in identity_patch["model_identity"]
    assert "unchanged" in identity_patch["ownership"]
    assert "runtime_integrity_v6_14_12" in evidence["shared"]
    delivery_patch = evidence["shared"]["runtime_integrity_v6_14_12"]
    assert "Cache 64" in delivery_patch["live_evidence"]
    assert "Cache 65" in delivery_patch["live_evidence"]
    assert "complete boundary_guard-framed" in delivery_patch["guard_frame_observation"]
    assert "fail-closed" in delivery_patch["guard_frame_observation"]
    assert "_tmp_*" in delivery_patch["direct_reply_cleanup"]
    assert "after each tool_result" in delivery_patch["language_checkpoint"]
    assert "unchanged" in delivery_patch["ownership"]
    assert "runtime_integrity_v6_14_13" in evidence["shared"]
    branch_patch = evidence["shared"]["runtime_integrity_v6_14_13"]
    assert "cache 67" in branch_patch["cache_evidence"].lower()
    assert "direct ordinary Mermaid target" in branch_patch["branch_selection"]
    assert "Free text" in branch_patch["validated_skip"]
    assert "refuse completion" in branch_patch["completion_gate"]
    assert "never generates a summary" in branch_patch["context_sync"]
    assert "paragraph-level" in branch_patch["language_observer"]
    assert "runtime_integrity_v6_14_14" in evidence["shared"]
    isolation_patch = evidence["shared"]["runtime_integrity_v6_14_14"]
    assert "bounded same-session projection" in isolation_patch["context_isolation"].lower()
    assert "execution_policy=normal_inline" in isolation_patch["normal_dispatch"]
    assert "read_user_input.py" in isolation_patch["input_transport"]
    assert "source_evidence_audit.py" in isolation_patch["source_evidence"]
    assert "unchanged" in isolation_patch["output_ownership"]
    assert "runtime_integrity_v6_14_15" in evidence["shared"]
    timing_patch = evidence["shared"]["runtime_integrity_v6_14_15"]
    assert "Cache 70" in timing_patch["cache_defect"]
    assert "elapsed_ms" in timing_patch["trusted_timing"]
    assert "NOT_EVALUATED" in timing_patch["timeout_boundary"]
    assert "unchanged" in timing_patch["output_ownership"]
    compact_patch = evidence["shared"]["runtime_integrity_v6_14_16"]
    assert "compact trusted index" in compact_patch["manifest_index"]
    assert "constant-time SHA-256" in compact_patch["bundle_integrity"]
    assert "does not read or decompress" in compact_patch["ordinary_execution"]
    assert "unchanged" in compact_patch["output_ownership"]
    resume_patch = evidence["shared"]["runtime_integrity_v6_14_17"]
    assert "cache 75" in resume_patch["evidence_source"].lower()
    assert "resume_segment" in resume_patch["resume_delivery_scope"]
    assert "UNVERIFIED" in resume_patch["resume_delivery_scope"]
    assert "per-node" in resume_patch["metrics_gate"]
    assert "unchanged" in resume_patch["output_ownership"]
    cache77_patch = evidence["shared"]["runtime_integrity_v6_14_18"]
    assert "cache 77" in cache77_patch["evidence_source"].lower()
    assert "NOT_EVALUATED" in cache77_patch["timing_claim_truth"]
    assert "sub_delegation_trace" in cache77_patch["delegation_readiness"]
    assert "malformed PLAN" in cache77_patch["language_observation"]
    assert "unchanged" in cache77_patch["output_ownership"]
    current_patch = evidence["shared"]["runtime_integrity_v6_14_19"]
    assert "cache 78" in current_patch["evidence_source"].lower()
    assert "logical/physical tool-count" in current_patch["terminal_summary_truth"]
    assert "USER_LANGUAGE" in current_patch["language_self_check"]
    assert "compact metadata object" in current_patch["compactness"]
    assert "unchanged" in current_patch["output_ownership"]
    assert "runtime_integrity_v6_14_20" in evidence["shared"]
    hsaw_patch = evidence["shared"]["runtime_integrity_v6_14_20"]
    assert "Cache 80" in hsaw_patch["incident_evidence"]
    assert "AIAP and AISP" in hsaw_patch["universal_scope"]
    assert "same origin_channel" in hsaw_patch["authorization_boundary"]
    assert "delivery_status=OBSERVED" in hsaw_patch["authorization_boundary"]
    assert "cancel/no-execution choice" in hsaw_patch["clarification_contract"]
    assert "public_delivery_observer" in hsaw_patch["machine_enforcement"]
    assert "unchanged" in hsaw_patch["output_ownership"]
    governance_patch = evidence["shared"]["runtime_integrity_v6_14_21"]
    assert "trace-bound governance" in governance_patch["scope"]
    assert (
        "without rewriting functional execution status"
        in governance_patch["functional_status_boundary"]
    )
    cache110_patch = evidence["shared"]["delegation_resume_integrity_v6_14_23"]
    assert "Cache-110" in cache110_patch["scope"]
    assert "module.Function__at__Parent" in cache110_patch["dispatch_boundary"]
    assert "original logical node PLAN" in cache110_patch["resume_boundary"]
    archived_quality = evidence["shared"]["quality_window_archived_v6_14_14"]
    assert archived_quality["version_history"]["version"] == "6.14.14"
    assert archived_quality["evolution_history"]["to_version"] == "6.14.14"
    compiler_patch = evidence["shared"]["runtime_integrity_v6_14_24"]
    assert "cache 112" in compiler_patch["incident_evidence"]
    assert "--path-spec-file" in compiler_patch["path_compilation"]
    assert "NihilStart" in compiler_patch["entry_resolution"]
    assert "GENERATION_PLAN_INTEGRITY_FAILURE" in compiler_patch["failure_boundary"]
    assert "AISOP modules" in manifest["authority"]["public_output_owner"]
    assert "neither layer authors" in manifest["authority"]["python_boundary"]
    assert "filters" in manifest["authority"]["python_boundary"]
    for filename, module in module_by_file.items():
        system = load_engine(RUNTIME, filename)[0]["content"]
        externalized = {
            *evidence["modules"][module],
            *evidence["field_sources"][module],
        }
        assert externalized.isdisjoint(system)
        assert system["assurance_manifest_spec"]["section"] == f"modules.{module}"
        assert manifest["modules"][module] == {
            "$ref": f"{manifest['evidence_bundle']['path']}#/modules/{module}"
        }
        for reference in evidence["field_sources"][module].values():
            value: object = evidence
            for part in reference.split("."):
                assert isinstance(value, dict)
                value = value[part]

    assert len(evidence["history_archives"]) == 330
    archive_paths = {item["path"] for item in evidence["history_archives"]}
    assert "history/evolution-history-addendum-v6.18.1.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.18.2.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.18.3.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.18.4.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.19.0.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.19.2.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.19.3.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.19.4.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.19.6.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.19.7.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.19.10.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.19.11.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.19.12.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.19.16.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.19.17.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.19.18.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.19.19.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.20.29.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.20.30.json.gz" in archive_paths
    assert "history/AIAP-v6.19.15-full.md.gz" in archive_paths
    assert "history/agent-card-expanded-v6.19.15.json.gz" in archive_paths
    assert "history/runtime-contract-v1.7.8-full.json.gz" in archive_paths
    assert "history/CHANGELOG-6.19.6-6.19.11.md.gz" in archive_paths
    assert "history/python-docstrings-full-v6.19.7.json.gz" in archive_paths
    assert "history/assurance-evidence-v6.19.0.json.gz" in archive_paths
    assert "history/assurance-evidence-v6.19.2.json.gz" in archive_paths
    assert "history/assurance-evidence-v6.19.3.json.gz" in archive_paths
    assert "history/assurance-evidence-v6.19.4.json.gz" in archive_paths
    assert "history/assurance-evidence-v6.19.9.json.gz" in archive_paths
    assert "history/assurance-evidence-v6.19.10.json.gz" in archive_paths
    assert "history/assurance-evidence-v6.19.11.json.gz" in archive_paths
    assert "history/assurance-evidence-v6.20.29.json.gz" in archive_paths
    assert "history/assurance-evidence-v6.19.18.json.gz" in archive_paths
    assert "history/assurance-evidence-v6.20.27.json.gz" in archive_paths
    assert "history/agent-card-expanded-v6.19.11.json.gz" in archive_paths
    assert "history/agent-card-expanded-v6.19.12.json.gz" in archive_paths
    assert "history/CHANGELOG-6.19.1-6.19.2.md.gz" in archive_paths
    assert "history/python-docstrings-full-v6.19.0.json.gz" in archive_paths
    assert "history/quality-active-projection-full-v6.19.0.json.gz" in archive_paths
    assert "history/assurance-evidence-v6.18.1.json.gz" in archive_paths
    assert "history/assurance-evidence-v6.18.2.json.gz" in archive_paths
    assert "history/assurance-evidence-v6.18.3.json.gz" in archive_paths
    assert "history/assurance-evidence-v6.18.4.json.gz" in archive_paths
    assert "history/CHANGELOG-6.16.0.md.gz" in archive_paths
    assert "history/CHANGELOG-6.17.0-6.18.0.md.gz" in archive_paths
    assert "history/CHANGELOG-6.19.21-6.20.29.md.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.20.39.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.21.2.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.21.3.json.gz" in archive_paths
    assert "history/assurance-evidence-v6.21.0.json.gz" in archive_paths
    assert "history/assurance-evidence-v6.20.38.json.gz" in archive_paths
    assert "history/CHANGELOG-6.21.6-6.21.8.md.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.21.19.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.21.20.json.gz" in archive_paths
    assert "history/evolution-history-addendum-v6.21.22.json.gz" in archive_paths
    assert "history/assurance-evidence-v6.21.17.json.gz" in archive_paths
    waiting_user_patch = evidence["shared"]["runtime_integrity_v6_18_4"]
    assert "complete USER_LANGUAGE question" in waiting_user_patch["decision_artifact"]
    assert "same occurrence" in waiting_user_patch["resume_boundary"]
    assert "never rewrites public text" in waiting_user_patch["output_ownership"]
    triage_patch = evidence["shared"]["runtime_integrity_v6_19_0"]
    assert "defect_triage" in triage_patch["runtime_authority"]
    assert "one _index write" in triage_patch["critical_atomicity"]
    assert "SHA-256" in triage_patch["integrity"]
    compaction_archive = next(
        item
        for item in evidence["history_archives"]
        if item["path"].endswith("evolution-history-full-v6.16.0.json.gz")
    )
    assert compaction_archive["availability"] == "available"
    assert compaction_archive["declared_count"] == 10
    superseded_bundle = next(
        item
        for item in evidence["history_archives"]
        if item["path"].endswith("assurance-evidence-v6.14.24.json.gz")
    )
    assert superseded_bundle["availability"] == "available"
    aiap_evolution_archive = next(
        item
        for item in evidence["history_archives"]
        if item["path"].endswith("AIAP-evolution-5.45.0-5.50.0.md.gz")
    )
    assert aiap_evolution_archive["availability"] == "available"
    prior_assurance = next(
        item
        for item in evidence["history_archives"]
        if item["path"].endswith("assurance-evidence-v6.14.19.json.gz")
    )
    assert prior_assurance["availability"] == "available"
    newest_release = next(
        item
        for item in evidence["history_archives"]
        if item["path"].endswith("release-evidence-6.14.10.json.gz")
    )
    assert newest_release["availability"] == "available"
    release_archive = next(
        item
        for item in evidence["history_archives"]
        if item["path"].endswith("release-evidence-6.14.5.json.gz")
    )
    archived_release = json.loads(gzip.decompress((RUNTIME / release_archive["path"]).read_bytes()))
    assert archived_release["release"] == "6.14.5"
    rotated_release = next(
        item
        for item in evidence["history_archives"]
        if item["path"].endswith("release-evidence-6.14.6.json.gz")
    )
    archived_rotated_release = json.loads(
        gzip.decompress((RUNTIME / rotated_release["path"]).read_bytes())
    )
    assert archived_rotated_release["release"] == "6.14.6"
    latest_rotated_release = next(
        item
        for item in evidence["history_archives"]
        if item["path"].endswith("release-evidence-6.14.7.json.gz")
    )
    archived_latest_rotated_release = json.loads(
        gzip.decompress((RUNTIME / latest_rotated_release["path"]).read_bytes())
    )
    assert archived_latest_rotated_release["release"] == "6.14.7"
    current_rotated_release = next(
        item
        for item in evidence["history_archives"]
        if item["path"].endswith("release-evidence-6.14.8.json.gz")
    )
    archived_current_rotated_release = json.loads(
        gzip.decompress((RUNTIME / current_rotated_release["path"]).read_bytes())
    )
    assert archived_current_rotated_release["release"] == "6.14.8"
    newest_rotated_release = next(
        item
        for item in evidence["history_archives"]
        if item["path"].endswith("release-evidence-6.14.9.json.gz")
    )
    archived_newest_rotated_release = json.loads(
        gzip.decompress((RUNTIME / newest_rotated_release["path"]).read_bytes())
    )
    assert archived_newest_rotated_release["release"] == "6.14.9"
    for archive in evidence["history_archives"]:
        assert archive["reason"].strip()
        path = RUNTIME / archive["path"]
        if archive["availability"] == "available":
            assert path.is_file()
            assert hashlib.sha256(path.read_bytes()).hexdigest() == archive["sha256"]
            template_path = TEMPLATE / archive["path"]
            assert template_path.is_file(), archive["path"]
            assert template_path.read_bytes() == path.read_bytes(), archive["path"]
        else:
            assert archive["availability"] == "unavailable"
            assert not path.exists()


def test_runtime_schemas_pin_delegation_and_dispatch_audit_evidence():
    schemas = RUNTIME / "python_tools" / "schemas"
    index_schema = json.loads((schemas / "_index.schema.json").read_text(encoding="utf-8"))
    node_schema = json.loads((schemas / "node_cache.schema.json").read_text(encoding="utf-8"))

    dispatch = index_schema["properties"]["dispatch_audit"]
    assert "audited_at" in dispatch["required"]
    assert dispatch["properties"]["audit_stage"]["const"] == "post-execution"
    for field in (
        "expected_nodes",
        "audited_nodes",
        "missing_node_cache_names",
        "invalid_node_cache_names",
        "identity_violations",
        "non_node_json_artifact_names",
    ):
        assert field in dispatch["properties"]
    assert "host_lifecycle" in index_schema["properties"]
    assert index_schema["properties"]["model_identity_scope"]["enum"] == [
        "soulbot_request_configuration"
    ]
    assert "response-model proof" in index_schema["properties"]["requested_model"]["description"]
    path_compilation = index_schema["properties"]["path_compilation"]
    assert path_compilation["properties"]["source"]["enum"] == [
        "path_spec_file",
        "outer_jit_catalog",
    ]
    assert path_compilation["properties"]["outer_node_count"]["minimum"] == 1
    assert path_compilation["properties"]["path_node_count"]["minimum"] == 1
    call_frame = path_compilation["properties"]["call_frames"]["items"]
    assert "entry_resolution" in call_frame["required"]
    assert "unique_mermaid_root" in call_frame["properties"]["entry_resolution"]["enum"]
    assert index_schema["properties"]["failure_code"]["anyOf"][1]["enum"] == [
        "ROUTER_BYPASS_DETECTED",
        "NONTERMINAL_END_TURN",
        "DISPATCH_AUDIT_REQUIRED",
        "DISPATCH_AUDIT_INVALID",
        "DISPATCH_AUDIT_CRITICAL",
        "SOURCE_EVIDENCE_AUDIT_FAILED",
        "GOVERNANCE_HASH_VERIFICATION_REQUIRED",
        "GOVERNANCE_HASH_VERIFICATION_INVALID",
        "GOVERNANCE_HASH_DRIFT",
        "CRITICAL_DEFECT_HARD_FAIL",
        "ACP_RECOVERY_EXHAUSTED",
        "INVOCATION_PUBLIC_PREFIX_BEFORE_ENTRY",
        "PRE_BUSINESS_ENGINE_CLAIMS_INCOMPLETE",
        "ENGINE_SELF_RENDER_CLAIM_INCOMPLETE",
        "TERMINAL_RENDER_CLAIM_INCOMPLETE",
    ]
    engine_self_mirror = index_schema["properties"]["engine_self_status"]
    assert engine_self_mirror.get("deprecated", False) is False
    assert engine_self_mirror["readOnly"] is True
    engine_self_fields = engine_self_mirror["additionalProperties"]["properties"]
    assert engine_self_fields["node_info_hard_format_claim"]["deprecated"] is True
    assert engine_self_fields["plan_persistence"]["properties"]["phase"]["const"] == "before_work"
    assert (
        "Append-only render_claim_events.engine_self is authoritative"
        in (engine_self_mirror["description"])
    )
    readiness = index_schema["properties"]["nodes_status"]["additionalProperties"]["oneOf"][1][
        "properties"
    ]["node_render_readiness"]
    assert readiness["properties"]["status"]["const"] == "READY"
    assert readiness["properties"]["provenance_owner"]["const"] == "agent_update_index"
    assert readiness["properties"]["node_cache_sha256"]["pattern"] == "^[0-9a-f]{64}$"
    timing = readiness["properties"]["timing_observation"]
    assert timing["properties"]["status"]["const"] == "OBSERVED"
    assert timing["properties"]["scope"]["const"] == ("plan_persisted_to_render_ready")
    assert timing["properties"]["elapsed_ms"]["minimum"] == 0
    assert timing["properties"]["provenance_owner"]["const"] == ("agent_update_index")
    assert timing["properties"]["timeout_status"]["enum"] == [
        "NOT_EVALUATED",
        "PASS",
        "FAIL",
    ]
    assert readiness["additionalProperties"] is False
    assert "pipeline_summary" in index_schema["properties"]
    language_evidence = index_schema["properties"]["delivery_observation"]["properties"][
        "public_progress_language"
    ]
    for field in (
        "status",
        "overall_status",
        "contract_compliance_status",
        "observer_version",
        "user_language",
        "progress_segment_language",
        "unguarded_paragraph_language",
        "final_answer_language",
        "mutates_public_text",
    ):
        assert field in language_evidence["required"]
    for scope in (
        "progress_segment_language",
        "unguarded_paragraph_language",
        "final_answer_language",
    ):
        assert language_evidence["properties"][scope]["$ref"] == (
            "#/$defs/languageObservationScope"
        )
    assert language_evidence["properties"]["contract_compliance_status"]["enum"] == [
        "COMPLIANT",
        "NONCOMPLIANT",
        "NOT_EVALUATED",
    ]
    anomaly = index_schema["properties"]["delivery_observation"]["properties"][
        "delivery_language_anomaly"
    ]
    assert anomaly["$ref"] == "#/$defs/deliveryLanguageAnomaly"
    anomaly_schema = index_schema["$defs"]["deliveryLanguageAnomaly"]
    assert anomaly_schema["properties"]["status"]["const"] == "UNTRIAGED"
    assert anomaly_schema["additionalProperties"] is False
    for forbidden in ("severity", "defect_id", "authorization_ref", "human_choice"):
        assert forbidden not in anomaly_schema["properties"]
    assert node_schema["properties"]["cache_kind"]["const"] == "node"
    assert "aiap_name" in node_schema["properties"]
    assert "node_name" in node_schema["properties"]
    node_status = index_schema["properties"]["nodes_status"]["additionalProperties"]["oneOf"][1][
        "properties"
    ]
    persistence = node_status["next_node_plan_persistence"]
    assert persistence["properties"]["phase"]["const"] == "before_execution"
    assert persistence["properties"]["dispatch_bound"]["const"] is True
    accounting = index_schema["properties"]["render_claim_accounting"]
    assert accounting["properties"]["status"]["enum"] == [
        "READY_FOR_SUMMARY",
        "CONSISTENT",
        "INCONSISTENT",
    ]
    terminal_truth = index_schema["properties"]["terminal_summary_truth"]
    assert terminal_truth["properties"]["snapshot_phase"]["const"] == (
        "pre_Router.execution-summary"
    )
    assert terminal_truth["properties"]["physical_provider_tool_calls"]["type"] == ("null")
    assert terminal_truth["properties"]["timeout_status"]["enum"] == [
        "PASS",
        "FAIL",
        "NOT_EVALUATED",
    ]
    assert terminal_truth["properties"]["l0_boundary_delivery_status"]["const"] == ("UNVERIFIED")
    assert (
        terminal_truth["properties"]["post_persistence_l2b_status_at_render"]["const"] == "PENDING"
    )
    delivery = index_schema["properties"]["delivery_observation"]["properties"]
    assert delivery["observed_text_sha256"]["pattern"] == "^[0-9a-f]{64}$"
    router_execution = delivery["router_execution"]
    assert router_execution["properties"]["mutates_public_text"]["const"] is False
    assert "FAIL" in router_execution["properties"]["status"]["enum"]
    progress_language = delivery["public_progress_language"]
    assert progress_language["description"].startswith("The three v1.1 scopes are authoritative")
    assert (
        index_schema["$defs"]["languageObservationScope"]["properties"]["cjk_share"][
            "maximum"
        ]
        == 1
    )
    assert progress_language["properties"]["mutates_public_text"]["const"] is False
    trace = node_schema["properties"]["sub_delegation_trace"]
    canonical, legacy = trace["oneOf"]
    assert canonical["required"] == ["node", "delegations"]
    record = canonical["properties"]["delegations"]["items"]
    assert record["properties"]["reached_terminal"]["const"] is True
    assert record["properties"]["subflow_tool_calls"]["minimum"] == 1
    assert not list(
        Draft202012Validator(trace).iter_errors(
            {
                "resolved_module_path": "analysis.aisop.json",
                "nodes_walked": ["analysis.Start"],
                "reached_terminal": True,
                "subflow_tool_calls": 1,
            }
        )
    )
    assert "historical flat" in legacy["description"]


def test_release_metadata_and_governance_are_synchronized():
    card = json.loads((RUNTIME / "agent_card.json").read_text(encoding="utf-8"))
    quality = json.loads((RUNTIME / "quality_baseline.json").read_text(encoding="utf-8"))
    expected_hash = card["governance_hash"]
    latest_finalized = quality["version_history"][-1]

    assert card["version"] == quality["version"] == "6.25.0"
    assert card["governance_hash"] == quality["governance_hash"] == expected_hash
    assert quality["attestation_chain"]["version"] == "6.25.0"
    assert quality["attestation_chain"]["governance_hash"] == expected_hash
    assert quality["attestation_chain"]["previous_chain"]["version"] == "6.24.0"
    assert (
        quality["attestation_chain_length"]
        == quality["attestation_chain"]["attestation_chain_length"]
    )
    assert quality["final_adjusted_reconciliation"]["version"] == "6.25.0"
    assert quality["final_adjusted_reconciliation"]["governance_hash_current"] == expected_hash
    assert (
        quality["status"]
        == "finalized_v6_25_0_hsaw_projection"
    )
    assert quality["score_scope"] == "rescored_whole_program_generate2_v6_18_0"
    assert quality["changed_file_score"] is not None
    assert quality["trust_level"] == 3
    assert quality["attestation_chain_length"] == 223
    assert len(quality["version_history"]) == len(quality["evolution_history"])
    assert latest_finalized["changes_ref"]["match"] == {"to_version": "6.25.0"}
    latest_change = next(
        item["changes"]
        for item in quality["evolution_history"]
        if item.get("to_version") == "6.25.0"
    )
    assert (
        hashlib.sha256(latest_change.encode()).hexdigest()
        == (latest_finalized["changes_ref"]["sha256"])
    )
    chain = quality["attestation_chain"]
    material = "|".join(
        str(item)
        for item in (
            chain["version"],
            chain["governance_hash"],
            chain["weighted"],
            chain["grade"],
            chain["pipeline_run_id"],
            chain["finalized_at"],
        )
    )
    assert hashlib.sha256(material.encode()).hexdigest() == chain["integrity_hash"]
    chained = f"{chain['integrity_hash']}|{chain['previous_chain']['integrity_hash']}"
    assert hashlib.sha256(chained.encode()).hexdigest() == chain["chain_integrity_hash"]


def test_specialized_route_cannot_end_after_a_text_only_router_preamble():
    engine = load_engine(RUNTIME, "main.aisop.json")
    system = engine[0]["content"]["system_prompt"]
    content = engine[1]["content"]
    tail = content["runtime_turn_contract"]
    fixture = json.loads(
        (
            ROOT / "tests/fixtures/execute_engine/render_delivery/cache31_text_only_early_end.json"
        ).read_text(encoding="utf-8")
    )

    assert list(content)[-1] == "runtime_turn_contract"
    assert "never nonterminal end_turn" in system
    assert "terminal_boundary" in json.dumps(
        json.loads((RUNTIME / "render_contract.json").read_text(encoding="utf-8"))
    )
    assert "first tool-use-only response" in tail
    assert "render_contract.json" in tail
    assert "no_match emits no later Router canonical block" in tail
    assert "seven-part Router.match WAITING_USER info (no READY/claim)" in tail
    assert "SAME response" in tail
    assert "NONTERMINAL_END_TURN" in tail
    assert "Python never changes text" in tail

    assert fixture["provider"] == {
        "model": "claude-opus-5",
        "stop_reason": "end_turn",
        "tool_use_count": 0,
        "elapsed_ms": 6840,
        "transport_status": "OK",
    }
    assert fixture["cache"]["status"] == "in_progress"
    assert fixture["cache"]["nodes_status_count"] == 0
    assert fixture["expected_contract_classification"] == "EARLY_END_INVALID"

    assert content["instruction"] == "ASSERT RUN aisop.main"
    serialized = json.dumps(engine, ensure_ascii=False, separators=(",", ":"))
    assert serialized.rfind("RUN aisop.main NOW") > serialized.rfind('"functions"')


def test_router_fast_entry_is_engine_owned_and_precedes_other_invariants():
    engine = load_engine(RUNTIME, "main.aisop.json")
    system = engine[0]["content"]["system_prompt"]
    entry = engine[1]["content"]["functions"]["entry"]
    match = engine[1]["content"]["functions"]["match"]["step1"]

    assert system.startswith("ENTRY DISCIPLINE: RUN aisop.main immediately and mechanically.")
    assert "GENERATION ONLY" in system
    assert "skip pre-analysis" in system
    assert "USER-LANGUAGE MUST" in system
    assert any(
        marker in system
        for marker in (
            "after tool_result, retry, resume",
            "after every tool_result, retry, resume",
        )
    )
    assert "user_language=zh requires Chinese" in system
    assert "Mismatch is NONCOMPLIANT" in system
    assert "defect-registered; MUST NOT change ACP text" in system
    assert "unchanged, in receive order, exactly once" in system
    assert "ACP OUTPUT IS IMMUTABLE" in system
    assert "including process narration" in system
    assert "summarize, truncate, or retry" in system
    assert "ACP-visible thinking is public" in system
    assert "first assistant content is tool_use with zero preceding text/thinking" in system
    assert "main.aisop.json and nothing else" in entry["step1"]
    assert "runtime_contract" not in entry["step1"]
    assert "_index" not in entry["step1"]
    assert "Fresh/cancel use the edge-owned first evidence read" in entry["step2"]
    assert "resume/wait use the pre-public bound inspect" in entry["step2"]
    assert "Mismatch HALTs before target work" in entry["step2"]
    assert match.startswith("FRESH ENTRY ONLY")
    assert "⚙ FAST ENTRY" in match
    assert engine[1]["content"]["instruction"] == "ASSERT RUN aisop.main"

    forbidden_override = 'data[1]["content"]["instruction"] = "RUN aisop.main"'
    for agent_path in (
        ROOT / "examples/simple/Soul_Agent/agent.py",
        ROOT / "src/soulbot/templates/basic/agent.py",
    ):
        assert forbidden_override not in agent_path.read_text(encoding="utf-8")


def test_fast_entry_generation_guidance_never_becomes_an_acp_filter():
    render = json.loads((RUNTIME / "render_contract.json").read_text(encoding="utf-8"))
    runtime = json.loads((RUNTIME / "runtime_contract.json").read_text(encoding="utf-8"))

    for filename in ENGINE_FILES:
        prompt = load_engine(RUNTIME, filename)[0]["content"]["system_prompt"]
        assert "GENERATION ONLY" in prompt
        assert "ACP OUTPUT IS IMMUTABLE" in prompt
        assert "generated thought/message chunk unchanged" in prompt
        assert "process narration" in prompt
        assert "summarize, truncate" in prompt

    render_lock = render["language_boundary"]["continuation_language_lock"]
    runtime_lock = runtime["orchestrator"]["common_constraints"][
        "continuation_language_lock"
    ]
    active = runtime["orchestrator"]["turn_liveness"]["active_response_rule"]
    assert "ENTRY is generation-side only" in render_lock
    assert "including process narration" in render_lock
    assert "ENTRY is generation-side only" in runtime_lock
    assert "including process narration" in runtime_lock
    assert "ACP delivery preserves any generated process narration unchanged" in active

    agent = load_engine(RUNTIME, "agent_engine.aisop.json")
    constraints = agent[1]["content"]["functions"]["init"]["constraints"]
    assert "Print it" not in constraints
    assert "commitment mechanism" not in constraints


def test_every_entry_mode_owns_a_guarded_opening_discipline():
    """v6.19.25 regression guard for the three-context entry symmetry.

    v6.5 covered the opening, resume and host-agnostic contexts with three
    matching clauses. None of them was pinned by a test, so a slimming pass
    deleted all three and left fresh-only coverage: measured on cache/165 and
    cache/166, resume reached its first guarded block after 81-121s against
    fresh's 21.5-60.4s, and cancel emitted no guarded block at all while
    running two exploratory cache dumps. This test exists so the same silent
    deletion cannot happen twice.
    """
    contract = json.loads((RUNTIME / "render_contract.json").read_text(encoding="utf-8"))
    emission = contract["public_emission_protocol"]
    guard = emission["boundary_guard"]

    disciplines = {
        "fast_entry_discipline": "⚙ FAST ENTRY",
        "resume_entry_discipline": "⚙ RESUME ENTRY",
        "cancel_entry_discipline": "⚙ CANCEL ENTRY",
    }
    for key, robot_title in disciplines.items():
        text = emission[key]
        assert robot_title in text, key
        assert text.count(guard) == 2, f"{key} must open and close one guarded block"
        assert "{USER_LANGUAGE discipline:" in text, f"{key} must bind the block to the user language"
        assert "First public block uses entry_v2 exactly:" in text, key
        assert "the same response" in text.lower(), f"{key} must keep its first action in one response"
        # The notation is a literal backslash-n, exactly as fast entry writes it;
        # a real newline here would read as an emission rather than a notation.
        assert "\n" not in text, f"{key} must not contain a real newline"
        assert text.count("\\n") == 6, key

    assert "never on resume/wait/cancel/heartbeat" in emission["fast_entry_discipline"]
    assert emission["failure_codes"]["entry_discipline_missing"] == "ENTRY_DISCIPLINE_MISSING"

    engine = load_engine(RUNTIME, "main.aisop.json")
    functions = engine[1]["content"]["functions"]
    resume_step = functions["resumeExec"]["step1"]
    cancel_step = functions["cancelNode"]["step1"]
    assert resume_step.startswith("Reuse the entry precheck resume_projection;")
    assert "render_contract.resume_entry_discipline" in resume_step
    assert "validate authority, emit ⚙ RESUME ENTRY once" in resume_step
    assert "WAITING_USER_MENU_ONLY" in resume_step
    assert cancel_step.startswith("⚙ CANCEL ENTRY:")
    assert "render_contract.cancel_entry_discipline" in cancel_step
    assert "no exploration, key dumping, or schema inspection" in cancel_step
    assert "--retire-tickets" in cancel_step
    assert "human_output_v5 in USER_LANGUAGE" in cancel_step

    turn_contract = engine[1]["content"]["runtime_turn_contract"]
    assert "ENTRY SYMMETRY" in turn_contract
    assert "ENTRY_DISCIPLINE_MISSING" in turn_contract

    runtime = json.loads((RUNTIME / "runtime_contract.json").read_text(encoding="utf-8"))
    preflight = runtime["orchestrator"]["turn_liveness"]["router_preflight"]
    assert preflight.count("resume/wait must first obey human_answer_resume.entry_precheck") == 1
    assert "valid resume and cancel retain their respective ENTRY" in preflight
    resume_plan = runtime["orchestrator"]["human_answer_resume"]["resume_attempt_plan"]
    assert resume_plan.startswith("Exactly once before business work.")
    assert "After the public-silent Main/render reads" in resume_plan
    assert "valid ⚙ RESUME ENTRY continues its first authorized action in the same response" in resume_plan

    runtime_execution = runtime["orchestrator"]["human_answer_resume"]["execution"]
    assert "Use entry_precheck before ⚙ RESUME ENTRY" in runtime_execution
    assert "reuse only its bound cache/checkpoint/ticket evidence" in runtime_execution
    assert "Neither reroutes, rescans registries" in runtime_execution
    assert "broadly inspects unrelated CLI/schema/source" in runtime_execution
    assert "or runs --dry-run" in runtime_execution


def test_cache36_plan_block_cannot_end_the_active_assistant_turn():
    fixture = json.loads(
        (
            ROOT / "tests/fixtures/execute_engine/render_delivery/"
            "cache36_nonterminal_plan_end_turn.json"
        ).read_text(encoding="utf-8")
    )
    render = json.loads((RUNTIME / "render_contract.json").read_text(encoding="utf-8"))
    runtime = json.loads((RUNTIME / "runtime_contract.json").read_text(encoding="utf-8"))
    main = load_engine(RUNTIME, "main.aisop.json")
    system = main[0]["content"]["system_prompt"]
    functions = main[1]["content"]["functions"]
    tail = main[1]["content"]["runtime_turn_contract"]

    sequence = fixture["provider_public_and_control_sequence"]
    assert fixture["model"] == "claude-opus-5"
    assert sequence[-1]["public_text_kind"] == "Router.match PLAN"
    assert sequence[-1]["following_tool_use"] is None
    assert sequence[-1]["stop_reason"] == "end_turn"
    assert fixture["cache_at_end"] == {
        "status": "in_progress",
        "matched_package": None,
        "nodes_status_count": 0,
    }
    assert fixture["transport"] == {
        "tool_failures": 0,
        "timeout": False,
        "disconnect": False,
        "context_overflow": False,
    }

    protocol = render["public_emission_protocol"]
    assert "content block/chunk" in protocol["transport_unit"]
    assert "tool_use" in protocol["nonterminal_liveness"]
    assert protocol["failure_codes"]["missing_continuation_tool"] == ("CONTINUATION_TOOL_MISSING")
    assert protocol["failure_codes"]["nonterminal_end_turn"] == ("NONTERMINAL_END_TURN")
    assert "two public-silent responses" in runtime["orchestrator"]["turn_liveness"]["router_preflight"]
    assert "tool-use-only render_contract.json Read" in runtime["orchestrator"]["turn_liveness"]["router_preflight"]
    assert "tool-use-only" in functions["match"]["step1"]
    assert "same response" in functions["match"]["step1"].lower()
    assert "never end_turn" in functions["match"]["step1"]
    assert "tool_use" in system
    assert "never nonterminal end_turn" in system
    assert "NONTERMINAL_END_TURN" in tail
    main_output_mode = main[0]["content"]["output_mode"]["L1"]
    assert "Final answer" in main_output_mode
    assert "Public-silent Main/render reads" in main_output_mode
    for filename in ("node_engine.aisop.json", "normal_engine.aisop.json"):
        engine_system = load_engine(RUNTIME, filename)[0]["content"]
        # v6.18.0/B1 removed the stale public programExec.dispatch-plan
        # clauses; the surviving business-node rule still binds every PLAN and
        # node-info to a shared response, which is what this test guards.
        assert "shares a response" in engine_system["active_turn_contract"]
        assert "programExec.dispatch-plan" not in engine_system["active_turn_contract"]
        assert "end_turn" in engine_system["active_turn_contract"]
        assert "PLAN/node-info prepend no prose" in engine_system["output_mode"]
    assert fixture["expected"]["python_public_transform"] is False


def test_historical_edge_trim_evidence_drives_visible_guard_and_language_contract():
    fixture = json.loads(
        (
            ROOT
            / "tests/fixtures/execute_engine/render_delivery/cache33_boundary_report_language.json"
        ).read_text(encoding="utf-8")
    )
    contract = json.loads((RUNTIME / "render_contract.json").read_text(encoding="utf-8"))

    assert fixture["user_language"] == "zh"
    assert fixture["user_message"] == "分析股票 amzn"
    assert fixture["observed"]["engine_self_report_language"] == "en"
    assert fixture["observed"]["plan_has_owned_prefix_lf"] is False
    assert fixture["observed"]["plan_has_owned_suffix_lf"] is False
    assert fixture["observed"]["node_info_has_owned_prefix_lf"] is False
    assert fixture["observed"]["node_info_has_owned_suffix_lf"] is False
    assert fixture["observed"]["l0_claim_leading_blank"] is True
    assert fixture["observed"]["l0_claim_trailing_blank"] is True

    assert contract["public_emission_protocol"]["boundary_guard"] == "·····"
    assert contract["business_next_node_plan"]["envelope"]["opening"] == "·····\n\n"
    assert contract["business_node_info"]["envelope"]["closing"] == "\n\n·····"
    assert contract["engine_self"]["envelope"]["adjacent_composition"] == "·····\n\n·····"
    assert fixture["expected_contract"]["python_public_transform"] is False

    main_engine = load_engine(RUNTIME, "main.aisop.json")
    main_system = main_engine[0]["content"]["system_prompt"]
    main_content = main_engine[1]["content"]
    main_functions = main_content["functions"]
    assert "boundary_guard+'\\n\\n'+canonical_body+'\\n\\n'+boundary_guard" in main_system
    assert "complete user_message" in main_system
    assert "guard+'\\n\\n'+body+'\\n\\n'+guard" in (main_content["runtime_turn_contract"])
    assert (
        "shares the SAME response with the next tool_use" in (main_content["runtime_turn_contract"])
    )
    for step in (
        main_functions["execute"]["step2"],
        main_functions["engineExec"]["step8"],
    ):
        assert "user_message" in step
        assert "user_language" in step
        assert "UNVERIFIED" in step
    assert "_index.user_language/user_message" in main_functions["execute"]["step4"]
    assert "UNVERIFIED" in main_functions["execute"]["step4"]

    for filename in ("node_engine.aisop.json", "normal_engine.aisop.json"):
        program = load_engine(RUNTIME, filename)[1]["content"]["functions"]["programExec"]
        assert "no programExec.dispatch-plan PLAN" in program["step2"]
        assert "selected Mermaid/JSON flow" in program["step3"]
        assert "user_messages" in program["step4"]
        assert "internal subflow steps never emit PLAN/node-info/claim" in program["step4"]
        assert "EVENT-OWNED ENVELOPE" in program["step4"]
        assert "previous PLAN closing guard" in program["step4"]
        assert "next PLAN opening guard" in program["step4"]

    normal_step2 = load_engine(RUNTIME, "normal_engine.aisop.json")[1]["content"]["functions"][
        "programExec"
    ]["step2"]
    assert "emit no programExec.dispatch-plan PLAN" in normal_step2

    agent_functions = load_engine(RUNTIME, "agent_engine.aisop.json")[1]["content"]["functions"]
    assert "expected SHA-256" in agent_functions["init"]["step1"]
    assert "orchestrator-authored bytes" in agent_functions["init"]["step1"]
    assert "complete faithful translation" in agent_functions["writeCache"]["step1"]


def test_cache58_language_drift_drives_continuation_lock_without_transport_rewrite():
    fixture = json.loads(
        (
            ROOT / "tests/fixtures/execute_engine/render_delivery/"
            "cache58_reasoning_language_failure.json"
        ).read_text(encoding="utf-8")
    )
    render = json.loads((RUNTIME / "render_contract.json").read_text(encoding="utf-8"))
    runtime = json.loads((RUNTIME / "runtime_contract.json").read_text(encoding="utf-8"))

    assert fixture["engine_version"] == "6.14.8"
    assert fixture["model"] == "claude-opus-5"
    assert fixture["user_language"] == "zh"
    assert fixture["show_thoughts"] is True
    reasoning = fixture["provider_reasoning"]
    assert reasoning["blocks"] == 48
    assert reasoning["characters"] == 22747
    assert reasoning["english_dominant_blocks"] == 45
    assert reasoning["chinese_dominant_blocks"] == 1
    language = fixture["l2b_public_progress_language"]
    assert language["status"] == "FAIL"
    assert language["cjk_share"] == 0.0075
    assert language["cjk_dominant_segments"] == 0
    assert language["first_segment_status"] == "FAIL"
    delivery = fixture["raw_delivery"]
    assert delivery["provider_equals_history"] is True
    assert delivery["sha256"] == (
        "e03cd373d99009ae8225654d2454fcc5a29a82906ba127b24d51153fc72dae18"
    )
    assert fixture["classification"] == {
        "language_failure_owner": "provider_engine_instruction_compliance",
        "transport_rewrite_detected": False,
        "nested_parent_order_violation": True,
        "fresh_replay_required": True,
    }

    render_lock = render["language_boundary"]["continuation_language_lock"]
    runtime_lock = runtime["orchestrator"]["common_constraints"]["continuation_language_lock"]
    for lock in (render_lock, runtime_lock):
        assert "tool_result" in lock
        assert "user_language=zh" in lock
        assert "Chinese" in lock
        assert "ENTRY" in lock
    assert "Mismatch is NONCOMPLIANT" in render_lock
    assert "Mismatch is NONCOMPLIANT" in runtime_lock

    for filename in ENGINE_FILES:
        prompt = load_engine(RUNTIME, filename)[0]["content"]["system_prompt"]
        assert "USER-LANGUAGE MUST" in prompt
        assert "NONCOMPLIANT" in prompt
        assert "SHOW_THOUGHTS=true" in prompt
        assert "after" in prompt and "tool_result" in prompt
        assert any(marker in prompt.lower() for marker in ("user_language=zh", "zh=chinese"))

    nested_return = runtime["orchestrator"]["node_cycle"]["nested_return"]
    assert "terminal parent cache" in nested_return
    assert "claim" in nested_return and "status=ok" in nested_return
    assert "only then start unrelated outer work" in nested_return


def test_cache37_live_evidence_separates_liveness_from_edge_whitespace():
    fixture = json.loads(
        (
            ROOT / "tests/fixtures/execute_engine/render_delivery/cache37_edge_trim_live.json"
        ).read_text(encoding="utf-8")
    )

    assert fixture["terminal"] == "complete"
    assert fixture["contract_blocks"] == fixture["plans"] + fixture["node_infos"]
    assert fixture["leading_lf_zero"] == fixture["contract_blocks"]
    assert fixture["trailing_lf_zero"] == fixture["contract_blocks"]
    assert fixture["all_nonterminal_stop_reason_tool_use"] is True
    assert fixture["router_match_mixed_status_preamble"] is True
    assert fixture["execution_summary_chars"] > fixture["final_answer_chars"]
    assert fixture["contains_session_id"] is False
    assert fixture["contains_local_path"] is False
    assert fixture["contains_private_reasoning"] is False


def test_phase4_size_and_largest_step_gates():
    total = sum((RUNTIME / filename).stat().st_size for filename in ENGINE_FILES)
    assert total <= 195_000

    for filename in ENGINE_FILES:
        engine = load_engine(RUNTIME, filename)
        strings = collect_strings(engine)
        assert max(map(len, strings)) < 20_000


def test_both_terminal_paths_retire_tickets():
    # cache/180 and 181 proved the orchestrator follows the step list, not the
    # runtime_contract clause: --retire-tickets lived only on the cancel path, so
    # COMPLETED gated runs stayed pseudo-live 'resume' caches exempt from
    # retention. Both terminal paths must name the retirement explicitly.
    main = json.loads((RUNTIME / "main.aisop.json").read_text(encoding="utf-8"))
    functions = main[1]["content"]["functions"]
    assert "--retire-tickets" in functions["engineExec"]["step8"]
    assert "--retire-tickets" in functions["cancelNode"]["step1"]
    assert "run_finalization.ticket_retirement" in functions["engineExec"]["step8"]
