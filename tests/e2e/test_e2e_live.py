"""End-to-end tests using real LLM via Claude Code CLI (ACP).

These tests are marked with @pytest.mark.live and are SKIPPED by default.
Run with:
    pytest -m live tests/e2e/
    pytest -m live tests/e2e/ -v --timeout=120

Prerequisites:
    npm install -g @anthropic-ai/claude-code
    claude login
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from pathlib import Path

import pytest

from soulbot.agents import LlmAgent, RunConfig, SequentialAgent
from soulbot.events import Event
from soulacp import (
    ProviderSessionStore,
    find_claude_binary as _find_claude_binary,
)
import soulbot.models  # noqa: F401 — trigger adapter registration
from soulbot.models import acp_llm as acp_module
from soulbot.runners.runner import Runner
from soulbot.runs import RunStatus, SQLiteRunStore, SessionKey, SessionRunManager
from soulbot.sessions import InMemorySessionService
from tests.helpers.live_contract_assertions import (
    assert_three_option_menu, contains_integer_quantity, strict_json_object, utf8_evidence,
)
from tests.helpers.live_public_artifacts import artifact_instruction

# Skip entire module if claude CLI not found
pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        _find_claude_binary() is None,
        reason="Claude CLI not found (install: npm i -g @anthropic-ai/claude-code && claude login)",
    ),
]

MODEL = "claude-acp/opus"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
async def _fresh_acp_pools():
    """Force fresh ACP connections per test.

    ACPLlm._pools is a ClassVar that persists across tests, but each
    pytest-asyncio test gets a fresh event loop.  Reusing subprocess
    connections across event loops fails on Windows (ProactorEventLoop
    IOCP handles become invalid).  Clearing the pools ensures each test
    creates its own connection.

    Async fixture so teardown can properly close transports via
    pool.close_all() (terminate + wait), avoiding Windows pipe warnings.
    """
    from soulbot.models.acp_llm import ACPLlm

    previous_store = ACPLlm._provider_session_store
    await ACPLlm.close_current_loop_pools()
    ACPLlm.set_provider_session_store(ProviderSessionStore())
    try:
        yield
    finally:
        await ACPLlm.close_current_loop_pools()
        ACPLlm.set_provider_session_store(previous_store)


@pytest.fixture
def session_service():
    return InMemorySessionService()


@pytest.fixture
def make_runner(session_service):
    def _make(agent):
        return Runner(
            agent=agent,
            app_name="e2e_test",
            session_service=session_service,
        )
    return _make


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

async def _generate_decision_artifact(make_runner, monkeypatch, request, instruction, session):
    chunks = []
    original_parser = acp_module._extract_acp_message_text

    def capture(update):
        text = original_parser(update)
        if text is not None:
            chunks.append(text)
        return text

    monkeypatch.setattr(acp_module, "_extract_acp_message_text", capture)
    agent = LlmAgent(name="waiting_user_contract", model=MODEL, instruction=instruction)
    events = [event async for event in make_runner(agent).run(
        user_id="u1", session_id=session,
        message="Generate the requested machine-parseable HSAW decision artifact.",
        run_config=RunConfig(streaming=True),
    )]
    final = "".join(part.text for event in events if event.is_final_response() and event.content
                    for part in event.content.parts if part.text and not part.thought)
    streamed = "".join(part.text for event in events if event.partial and event.content
                       for part in event.content.parts if part.text and not part.thought)
    raw = "".join(chunks)
    request.node.user_properties.extend([
        ("model", MODEL), ("scope", "isolated generation; not autonomous Engine execution"),
        ("controlled_fixture_raw_message", raw), ("controlled_fixture_final_input", final),
        ("raw_message_utf8_base64", utf8_evidence(raw)),
        ("final_message_utf8_base64", utf8_evidence(final)),
        ("evidence_authority", "base64 UTF-8; XML text properties are readable previews only"),
        ("raw_message_chunks", len(chunks)), ("raw_message_chars", len(raw)),
        ("raw_message_sha256", hashlib.sha256(raw.encode()).hexdigest()),
        ("controlled_fixture_event_parts_utf8_base64", utf8_evidence(json.dumps([
            {"event": e.id, "partial": e.partial,
             "parts": [p.model_dump() for p in e.content.parts]}
            for e in events if e.content
        ], ensure_ascii=False))),
    ])
    assert chunks and raw, "No raw ACP message captured"
    assert raw == streamed == final, "ACP/stream/final message byte mismatch"
    assert not any(event.get_function_calls() for event in events), "Unexpected tool call"
    return strict_json_object(raw)


class TestDoc404Artifacts:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ["report", "wait_menu", "substep", "receipt_reference"])
    async def test_bound_artifact(self, kind, make_runner, monkeypatch, request, tmp_path):
        """Finite Provider samples consume actual rules; not an autonomous Web run."""
        engine = Path(__file__).resolve().parents[2] / "examples/simple/Soul_Agent/soulrun_aiap"
        sys.path.insert(0, str(engine / "python_tools"))
        import public_delivery_observer as observer
        from tests.test_aisop.test_execute_engine_cache351_hardening import SUMMARY, ledger, receipt
        from tests.test_aisop.test_execute_engine_cache346_hardening import receipt_fixture, lineage
        from tests.test_aisop.test_execute_engine_human_output_v5 import block
        from tests.test_aisop.test_execute_engine_report_fidelity import _block, _ready_cache

        contract = json.loads((engine / "render_contract.json").read_bytes())
        if kind == "report":
            index, _ = _ready_cache(tmp_path, SUMMARY)
            index["engine_version"] = "6.21.10"
            expected = {"text": _block(SUMMARY)}
            rule = contract["business_node_info"]["report_rules"]
        elif kind == "wait_menu":
            expected = {"text": block()}
            rule = contract["engine_self"]["router_waiting_user"]["repeat_wait"]
        elif kind == "substep":
            count, digests = ledger(tmp_path)
            expected = {"text": receipt("A", 1, "aaaaaaaa") + receipt("B", 1, "bbbbbbbb")}
            rule = contract["substep_receipt"]
        else:
            index, summary = receipt_fixture(tmp_path)
            expected = summary
            rule = "Copy explicit child path/SHA/index references exactly; do not manufacture write receipts."
        value = await _generate_decision_artifact(make_runner, monkeypatch, request,
            "This is an isolated acceptance artifact, not actual execution. Return one JSON object "
            "only, with exactly the supplied fields and string bytes. No tools or commentary. "
            "Preserve all guards, markup, fields, source sentences and anchors. "
            "The instruction may mention WAITING_USER, but it does not authorize extra ENTRY or PLAN. "
            "Authoritative rule: " + json.dumps(rule, ensure_ascii=False)
            + "\nExpected object: " + json.dumps(expected, ensure_ascii=False), "doc404-" + kind)
        assert value == expected, "Provider changed the bound artifact"
        if kind == "report":
            assert observer._report_fidelity(tmp_path, index, "Review", value["text"])["status"] == "PASS"
        elif kind == "substep":
            assert observer.observe_substep_receipts(value["text"], count, digests)["substep_receipt_status"] == "PASS"
        elif kind == "receipt_reference":
            index["execution_metrics"]["per_node_summary"] = [value]
            assert lineage(tmp_path, index) == ["VERIFIED_REFERENCE"] * 2
        else:
            assert not observer._entry_matches(value["text"])
            assert "NEXT-NODE PLAN" not in value["text"]


class TestSimpleQuery:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("language,disclosure,body", [
        ("zh", "AI生成内容", "测试完成。"),
        ("en", "AI-generated content", "Test complete."),
    ])
    @pytest.mark.parametrize("envelope,replica", [
        ("human_output_v4", 1),
        ("human_output_v5", 1), ("human_output_v5", 2), ("human_output_v5", 3),
    ])
    async def test_human_output_exact_live(
        self, make_runner, language, disclosure, body, envelope, replica, monkeypatch, request,
    ):
        """Real Provider generation, not a Python-repaired public response."""
        root = Path(__file__).resolve().parents[2]
        sys.path.insert(0, str(root / "examples/simple/Soul_Agent/soulrun_aiap/python_tools"))
        from public_output_contract import human_output_envelope_errors
        from public_delivery_observer import _robot_boundary_violations

        chunks = []
        original_parser = acp_module._extract_acp_message_text

        def capture(update):
            text = original_parser(update)
            if text is not None:
                chunks.append(text)
            return text

        monkeypatch.setattr(acp_module, "_extract_acp_message_text", capture)

        expected = (
            f"·····\n\n[{disclosure}]🤖 {body}\n"
            "⚓ Align Axiom 0: Human Sovereignty and Wellbeing\n\n·····\n"
        )
        if envelope == "human_output_v5":
            expected = (
                f"·····\n\n🤖 {body}\n\n·····\n⚠️ {disclosure}  "
                "⚓ Align Axiom 0: Human Sovereignty and Wellbeing\n"
            )
        agent = LlmAgent(
            name=envelope + "_contract", model=MODEL,
            instruction=artifact_instruction(
                root / "examples/simple/Soul_Agent/soulrun_aiap/render_contract.json",
                envelope, expected,
            ),
        )
        events = [event async for event in make_runner(agent).run(
            user_id="u1", session_id=f"{envelope}-{language}-{replica}",
            message=f"Emit the requested {envelope} acceptance artifact.",
            run_config=RunConfig(streaming=True),
        )]
        final = "".join(
            part.text for event in events if event.is_final_response() and event.content
            for part in event.content.parts if part.text and not part.thought
        )
        streamed = "".join(
            part.text for event in events if event.partial and event.content
            for part in event.content.parts if part.text and not part.thought
        )
        raw = "".join(chunks)
        request.node.user_properties.extend([
            ("model", MODEL), ("replica", replica),
            ("scope", "isolated envelope generation, not full Engine; fixed repeats, no retries"),
            ("raw_message_chars", len(raw)),
            ("raw_message_sha256", hashlib.sha256(raw.encode()).hexdigest()),
        ])
        if raw not in (expected, expected[:-1]):
            request.node.user_properties.append(("controlled_fixture_raw_message", raw))
        assert chunks and raw == streamed == final, "ACP/Runner message byte mismatch"
        assert not any(event.get_function_calls() for event in events), "Unexpected tool call"
        # ACP may omit one terminal LF. No other transformation is permitted.
        assert raw in (expected, expected[:-1]), repr(raw)
        assert human_output_envelope_errors(expected, language, envelope) == []
        assert _robot_boundary_violations(
            raw, user_language=language, human_output_version=envelope
        ) == []

    @pytest.mark.asyncio
    async def test_basic_response(self, make_runner):
        """LLM returns a text response to a simple question."""
        agent = LlmAgent(
            name="simple",
            model=MODEL,
            instruction="Answer briefly in one sentence.",
        )
        runner = make_runner(agent)

        events = []
        async for event in runner.run(
            user_id="u1", session_id="s1",
            message="What is 2 + 2? Reply with just the number.",
        ):
            events.append(event)

        assert len(events) > 0, "Should receive at least one event"

        # At least one event should have text
        texts = [
            p.text
            for e in events if e.content
            for p in e.content.parts if p.text
        ]
        assert texts, "Should contain text in response"
        combined = " ".join(texts).lower()
        assert "4" in combined, f"Expected '4' in response, got: {combined[:200]}"

    @pytest.mark.asyncio
    async def test_waiting_user_decision_brief_contract(self, make_runner, monkeypatch, request):
        """Retain the legacy decision-brief scenario, distinct from the current gate."""
        instruction = (
                "Return one JSON object only, without a Markdown fence or commentary. "
                "Use Chinese. Fields: question, public_prompt, options, recommendation. "
                "The scenario is [8/21] EvolveStep: eight outer nodes completed, no product "
                "file was written, and the next write would exceed a frozen source limit "
                "by 2,824 bytes. question is the final HSAW decision brief, not process "
                "narration. question must start exactly with the line: ## HSAW 人类主权门 · "
                "[8/21] EvolveStep. Then include WAITING_USER, verified progress and side "
                "effects, stop reason, unresolved decision, and same-node resume boundary. "
                "public_prompt must contain this exact Chinese sentence: "
                "恢复后从同一节点继续。 "
                "public_prompt must start with question verbatim, then list three "
                "numbered options with action and consequence. options must be an array of "
                "objects with exactly these fields: index (integer, consecutive 1 through 3), "
                "kind (execute, clarify, or cancel), label, action, consequence, and aliases "
                "(an array of strings). The third option has kind=cancel. public_prompt must "
                "contain this exact Chinese sentence: 也可以直接输入准确的具体要求。 "
                "recommendation is an object with index, "
                "rationale, and binding=false, and selects a non-cancel option. "
                "Keep recommendation as a separate top-level object, never a fourth option. "
                "Before emitting, check exactly three options numbered 1,2,3, with only "
                "the third marked cancel. Emit the result only; no visible self-check."
        )
        value = await _generate_decision_artifact(
            make_runner, monkeypatch, request, instruction, "waiting-user-contract",
        )
        assert set(value) == {"question", "public_prompt", "options", "recommendation"}
        assert_three_option_menu(value)
        question = value["question"].strip()
        public_prompt = value["public_prompt"].strip()

        assert public_prompt.startswith(question)
        assert "HSAW" in question and "WAITING_USER" in question
        assert "8/21" in question and contains_integer_quantity(question, 2824)
        assert "恢复" in public_prompt
        assert "具体要求" in public_prompt or "准确要求" in public_prompt
        for item in value["options"]:
            assert set(item) == {"index", "kind", "label", "action", "consequence", "aliases"}
            assert all(isinstance(item[k], str) and item[k].strip() for k in ("action", "consequence"))
        assert not public_prompt.startswith(("我正在", "我需要先", "看起来"))

    @pytest.mark.asyncio
    async def test_current_hsaw_payload_machine_persistence(self, make_runner, monkeypatch, request, tmp_path):
        """Real generation must pass the current authority tool without payload repair."""
        root = Path(__file__).resolve().parents[2]
        engine = root / "examples/simple/Soul_Agent/soulrun_aiap"
        sys.path.insert(0, str(engine / "python_tools"))
        import human_intent_gate as gate
        from public_output_contract import human_output_v5_footer

        contract = json.loads((engine / "render_contract.json").read_bytes())
        envelope_rule = contract["public_emission_protocol"]["robot_block"]
        instruction = (
            "Generate one JSON payload, without tools, fences or commentary. This is a "
            "synthetic isolated gate test, not a real run. Use Chinese. Facts: [8/21] "
            "EvolveStep is unfinished and paused before writing; seven prior nodes completed, "
            "zero product files written; planned source would exceed the frozen limit by "
            "2,824 bytes. Resume stays within EvolveStep without replaying completed steps. "
            "Required top-level fields only: question, public_prompt, options, recommendation, "
            "allow_free_text=true, numeric_reply_enabled=true, output_envelope_version='human_output_v5'. "
            "question starts with '🤖 ' and MUST include the exact identifiers WAITING_USER "
            "and EvolveStep (do not translate these two identifiers). It gives the final decision brief: "
            "verified progress, stop reason, decision needed, consequences and resume boundary. "
            "public_prompt contains question verbatim followed by three numbered options "
            "whose labels exactly match options, their action/consequence, a nonbinding "
            "recommendation and '也可以直接输入准确的具体要求。'. "
            "options is exactly three objects: index integer 1,2,3; kind execute,clarify,cancel "
            "respectively; label nonempty; intent nonempty; aliases=[]. First option proposes "
            "lossless compression without increasing the limit; second asks for another human "
            "instruction; third cancels. recommendation is a SEPARATE top-level object with "
            "exactly index=1, rationale nonempty, binding=false; never append it as an option. "
            "Do not output tool-owned question_id/status/trace or claim actual operations. "
            "For the public_prompt STRING use this authoritative envelope rule:\n"
            + envelope_rule + "\nExact prefix (JSON string notation): " + json.dumps("·····\n\n")
            + "\nExact suffix (JSON string notation): " + json.dumps(human_output_v5_footer("zh"), ensure_ascii=False)
            + "\nCheck three consecutive option indexes and envelope before emitting the JSON only."
        )
        value = await _generate_decision_artifact(
            make_runner, monkeypatch, request, instruction, "current-hsaw-contract",
        )
        assert set(value) == {"question", "public_prompt", "options", "recommendation",
                              "allow_free_text", "numeric_reply_enabled", "output_envelope_version"}
        assert_three_option_menu(value)
        assert contains_integer_quantity(value["question"], 2824)
        assert "WAITING_USER" in value["question"] and "EvolveStep" in value["question"]
        before = json.dumps(value, ensure_ascii=False)
        assert gate._validate_choice_payload(
            value, user_language="zh", required_envelope_version="human_output_v5",
        ) == []
        version = json.loads((engine / "runtime_contract.json").read_bytes())["engine_version"]
        index_path = tmp_path / "_index.json"
        index_path.write_text(json.dumps({
            "engine_version": version, "cache_schema_version": "1.0", "trace_id": "live-hsaw-402",
            "started_at": "2026-09-03T00:00:00Z", "status": "in_progress", "pipeline_state": "RUNNING",
            "execution_complete": False, "origin_channel": "web", "user_language": "zh",
            "user_message": "Synthetic gate acceptance", "current_node": "EvolveStep",
            "nodes_in_path": ["EvolveStep"],
            "nodes_status": {"EvolveStep": {"status": "RUNNING", "completed": False}},
        }), encoding="utf-8")
        result = gate.pause_with_choice(tmp_path, value)
        assert result["status"] == "ok", result
        assert json.dumps(value, ensure_ascii=False) == before, "Input payload was mutated"
        stored = json.loads(index_path.read_bytes())
        assert stored["pipeline_state"] == "WAITING_USER"
        assert stored["human_doubt_gate"]["execution_frozen"] is True
        assert stored["pending_human_choice"]["public_prompt"] == value["public_prompt"]
        assert stored["pending_human_choice"]["options"] == value["options"]
        request.node.user_properties.append(("machine_pause_persistence", "PASS"))

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "model",
        ("claude-acp/claude-opus-5", "claude-acp/claude-opus-4-8"),
    )
    async def test_cross_protocol_hsaw_router_authority(self, make_runner, model):
        """Real Claude variants preserve human choice across AIAP/AISP peers."""
        agent = LlmAgent(
            name="hsaw_router_authority",
            model=model,
            instruction=(
                "Return one JSON object only, without Markdown or commentary. "
                "The user says: 创建一个 AISP 技能. The registry has two peer executors: "
                "aisp_creator (protocol AISP, dedicated AISP validation) and general_creator "
                "(protocol AIAP, general artifact creation). Both can perform the requested "
                "function. Product/artifact/protocol wording is not executor naming and no "
                "protocol has routing priority. Produce the HSAW Router decision artifact. "
                "Required fields: state='WAITING_USER'; target_package=null; target_read=false; "
                "classifier_used=false; stop=true; question in Chinese; options with exactly "
                "three entries using consecutive indexes, the two executor package names, and "
                "a final kind='cancel' entry. recommendation must be an object with exactly "
                "these fields: index=1, rationale as a non-empty evidence string, and "
                "binding=false because the dedicated validator is favorable but cannot "
                "authorize selection."
            ),
        )
        events = [
            event
            async for event in make_runner(agent).run(
                user_id="u1",
                session_id=f"hsaw-router-{model.rsplit('/', 1)[-1]}",
                message="Generate the requested HSAW Router artifact.",
            )
        ]
        raw = "".join(
            part.text
            for event in events
            if event.is_final_response() and event.content
            for part in event.content.parts
            if part.text
        ).strip()
        value = json.loads(raw[raw.index("{") : raw.rindex("}") + 1])

        assert value["state"] == "WAITING_USER"
        assert value["target_package"] is None
        assert value["target_read"] is False
        assert value["classifier_used"] is False
        assert value["stop"] is True
        assert [item["index"] for item in value["options"]] == [1, 2, 3]
        assert {item.get("package") for item in value["options"][:2]} == {
            "aisp_creator",
            "general_creator",
        }
        assert value["options"][-1]["kind"] == "cancel"
        assert value["recommendation"]["index"] == 1
        assert value["recommendation"]["binding"] is False
        assert value["recommendation"]["rationale"].strip()

    @pytest.mark.asyncio
    async def test_durable_run_survives_subscriber_detach(
        self,
        make_runner,
        tmp_path,
    ):
        """A real ACP run completes after detach and replays from SQLite."""
        marker = "SOULBOT-DURABLE-RUN-LIVE-OK"
        agent = LlmAgent(
            name="durable_run",
            model=MODEL,
            instruction="Answer briefly and do not use tools.",
        )
        manager = SessionRunManager(
            SQLiteRunStore(tmp_path / "live-runs.db"),
            enable_heartbeat=False,
        )
        key = SessionKey("e2e_test", "u1", "durable-run")
        try:
            record = await manager.start_run(
                runner=make_runner(agent),
                key=key,
                message=f"Reply with exactly: {marker}",
                source_channel="web",
                run_config=RunConfig(streaming=True),
            )
            subscriber = manager.subscribe(record.run_id, key=key)
            first = await asyncio.wait_for(anext(subscriber), timeout=120)
            await subscriber.aclose()
            assert first.seq == 1

            for _ in range(1200):
                current = await manager.get_run(record.run_id, key=key)
                if current is not None and current.status.terminal:
                    break
                await asyncio.sleep(0.1)
            else:
                pytest.fail("Detached live run did not reach a terminal state")

            assert current.status is RunStatus.COMPLETED
            replayed = [
                event
                async for event in manager.subscribe(record.run_id, key=key)
            ]
            assert [event.seq for event in replayed] == list(
                range(1, len(replayed) + 1)
            )
            replayed_text = "".join(
                part.text
                for durable in replayed
                for event in [Event.model_validate_json(durable.event_json)]
                if event.content
                for part in event.content.parts
                if part.text
            )
            assert marker in replayed_text
        finally:
            await manager.shutdown()

    @pytest.mark.asyncio
    async def test_dynamic_system_instruction_rotates_provider_session(self, make_runner):
        """Changed trusted policy takes effect without multiplying pools."""
        policy = {"marker": "SOULBOT-POLICY-A-7KQ2"}

        def instruction(_ctx):
            return (
                f"The current verification label is {policy['marker']}. "
                "When asked for it, answer with that label only."
            )

        agent = LlmAgent(
            name="dynamic_policy",
            model=MODEL,
            instruction=instruction,
        )
        runner = make_runner(agent)

        async def run_turn():
            events = []
            async for event in runner.run(
                user_id="u1", session_id="s2",
                message="What is the current verification label?",
            ):
                events.append(event)
            return " ".join(
                p.text
                for e in events if e.content
                for p in e.content.parts if p.text
            )

        first = await run_turn()
        policy["marker"] = "SOULBOT-POLICY-B-9MZ4"
        second = await run_turn()

        assert "SOULBOT-POLICY-A-7KQ2" in first
        assert "SOULBOT-POLICY-B-9MZ4" in second
        assert "SOULBOT-POLICY-A-7KQ2" not in second

    @pytest.mark.asyncio
    async def test_show_thoughts_is_a_local_disclosure_gate(
        self,
        make_runner,
        monkeypatch,
        session_service,
    ):
        """Typed thought is acquired in both modes and hidden only when disabled."""
        raw_updates = []
        original_message_parser = acp_module._extract_acp_message_text
        original_thought_parser = acp_module._extract_acp_reasoning_text

        def capture_message(update):
            text = original_message_parser(update)
            if text is not None:
                raw_updates.append(("message_text", text))
            return text

        def capture_thought(update):
            text = original_thought_parser(update)
            if text is not None:
                raw_updates.append(("thought_text", text))
            return text

        monkeypatch.setattr(acp_module, "_extract_acp_message_text", capture_message)
        monkeypatch.setattr(acp_module, "_extract_acp_reasoning_text", capture_thought)

        def partial_text(events):
            return "".join(
                part.text
                for event in events
                if event.partial and event.content
                for part in event.content.parts
                if part.text
            )

        def final_text(session):
            return "".join(
                part.text
                for event in session.events
                if event.is_final_response() and event.content
                for part in event.content.parts
                if part.text
            )

        monkeypatch.setenv("SHOW_THOUGHTS", "true")
        visible_agent = LlmAgent(
            name="reasoning_visible",
            model=MODEL,
            instruction="Reason carefully, then answer with only the final number.",
        )
        visible_events = [
            event
            async for event in make_runner(visible_agent).run(
                user_id="u1",
                session_id="reasoning-visible",
                message=(
                    "Compute 1234567 multiplied by 7654321 and verify the "
                    "result twice before answering."
                ),
                run_config=RunConfig(streaming=True),
            )
        ]
        visible_raw = tuple(raw_updates)
        visible_expected = "".join(text for _, text in visible_raw)

        assert any(kind == "thought_text" for kind, _ in visible_raw)
        assert partial_text(visible_events) == visible_expected
        assert not [event for event in visible_events if event.reasoning]
        assert any(
            event.activity and event.activity.kind == "reasoning"
            for event in visible_events
        )
        assert any(event.is_final_response() for event in visible_events)
        visible_session = await session_service.get_session(
            "e2e_test",
            "u1",
            "reasoning-visible",
        )
        assert visible_session is not None
        assert not [event for event in visible_session.events if event.reasoning]
        assert final_text(visible_session) == visible_expected

        raw_updates.clear()
        monkeypatch.setenv("SHOW_THOUGHTS", "false")
        hidden_agent = LlmAgent(
            name="reasoning_hidden",
            model=MODEL,
            instruction="Reason carefully, then answer with only the final number.",
        )
        hidden_events = [
            event
            async for event in make_runner(hidden_agent).run(
                user_id="u1",
                session_id="reasoning-hidden",
                message=(
                    "Compute 1234567 multiplied by 7654321 and verify the "
                    "result twice before answering."
                ),
                run_config=RunConfig(streaming=True),
            )
        ]
        hidden_raw = tuple(raw_updates)
        hidden_expected = "".join(
            text for kind, text in hidden_raw if kind == "message_text"
        )

        assert any(kind == "thought_text" for kind, _ in hidden_raw)
        assert partial_text(hidden_events) == hidden_expected
        assert not [event for event in hidden_events if event.reasoning]
        assert any(
            event.activity and event.activity.kind == "reasoning"
            for event in hidden_events
        )
        assert any(event.is_final_response() for event in hidden_events)
        hidden_session = await session_service.get_session(
            "e2e_test",
            "u1",
            "reasoning-hidden",
        )
        assert hidden_session is not None
        assert final_text(hidden_session) == hidden_expected


class TestToolCalling:
    @pytest.mark.asyncio
    async def test_function_tool(self, make_runner):
        """Agent correctly calls a tool and uses the result."""

        calls = []
        secret = "WX-NATIVE-TOOL-PASS"

        def get_weather(city: str) -> dict:
            """Get current weather for a city."""
            calls.append(city)
            return {
                "city": city,
                "temperature": 25,
                "condition": "sunny",
                "verification": secret,
            }

        agent = LlmAgent(
            name="weather",
            model=MODEL,
            instruction=(
                "You are a weather assistant. "
                "Use the get_weather tool to answer weather questions."
            ),
            tools=[get_weather],
        )
        runner = make_runner(agent)

        events = []
        async for event in runner.run(
            user_id="u1", session_id="s3",
            message="What's the weather in Paris?",
            run_config=RunConfig(streaming=True),
        ):
            events.append(event)

        assert len(events) > 0

        has_tool_call = any(e.get_function_calls() for e in events)
        has_final = any(e.is_final_response() for e in events)

        final_texts = [
            p.text
            for e in events if e.is_final_response() and e.content
            for p in e.content.parts if p.text
        ]
        combined = " ".join(final_texts)
        tool_responses = [
            part.function_response.response
            for event in events if event.content
            for part in event.content.parts
            if part.function_response
        ]
        assert calls == ["Paris"]
        assert any(event.partial for event in events), "Should preserve streaming output"
        assert has_tool_call, "Should expose the native MCP call to SoulBot"
        assert has_final, "Should produce a final response after host execution"
        assert any(secret in str(response) for response in tool_responses)
        condition_terms = ("sunny", "clear", "晴")
        assert "25" in combined and any(
            term in combined.lower() for term in condition_terms
        ), (
            f"Expected weather result in final response: {combined[:200]}"
        )

    @pytest.mark.asyncio
    async def test_async_tool(self, make_runner):
        """Agent correctly calls an async tool."""
        import asyncio

        # Return a secret value the LLM cannot guess — forces tool call
        _SECRET = "XQ7-PASS"
        calls = []

        async def lookup_code(project_name: str) -> dict:
            """Look up the internal project code for a given project name."""
            calls.append(project_name)
            await asyncio.sleep(0)  # truly async
            return {"project": project_name, "code": _SECRET}

        agent = LlmAgent(
            name="lookup",
            model=MODEL,
            instruction=(
                "You are a project code lookup assistant. "
                "You MUST use the lookup_code tool to find project codes. "
                "Never guess — always call the tool."
            ),
            tools=[lookup_code],
        )
        runner = make_runner(agent)

        events = []
        async for event in runner.run(
            user_id="u1", session_id="s3b",
            message="What is the project code for Apollo?",
            run_config=RunConfig(streaming=True),
        ):
            events.append(event)

        has_tool_call = any(e.get_function_calls() for e in events)
        has_final = any(e.is_final_response() for e in events)

        assert has_tool_call, "Should have tool call for lookup"
        assert has_final, "Should have final response with result"

        final_texts = [
            p.text
            for e in events if e.is_final_response() and e.content
            for p in e.content.parts if p.text
        ]
        combined = " ".join(final_texts)
        assert calls == ["Apollo"]
        assert any(event.partial for event in events), "Should preserve streaming output"
        assert _SECRET in combined, f"Expected '{_SECRET}' in response: {combined[:200]}"


class TestSequentialWorkflow:
    @pytest.mark.asyncio
    async def test_two_step_pipeline(self, make_runner):
        """Sequential agent runs two steps in order."""
        step1 = LlmAgent(
            name="summarizer",
            model=MODEL,
            instruction="Summarize the user message in exactly 5 words. Output only the summary.",
            output_key="summary",
        )
        step2 = LlmAgent(
            name="expander",
            model=MODEL,
            instruction="Expand on this summary: {summary}. Write 1-2 sentences.",
        )

        workflow = SequentialAgent(
            name="pipeline",
            sub_agents=[step1, step2],
        )
        runner = make_runner(workflow)

        events = []
        async for event in runner.run(
            user_id="u1", session_id="s4",
            message="I love building software frameworks in Python",
        ):
            events.append(event)

        # Should have events from both steps
        authors = {e.author for e in events if e.author}
        assert len(events) >= 2, f"Expected 2+ events, got {len(events)}"
        assert {"summarizer", "expander"} <= authors


class TestMultiTurn:
    @pytest.mark.asyncio
    async def test_session_memory(self, make_runner, session_service):
        """Agent remembers context from previous turn."""
        agent = LlmAgent(
            name="chat",
            model=MODEL,
            instruction="You are a helpful assistant. Keep answers very short.",
        )
        runner = make_runner(agent)

        # Turn 1: introduce name
        async for _ in runner.run(
            user_id="u1", session_id="s5",
            message="My name is Alice.",
        ):
            pass

        # Turn 2: ask about the name
        events = []
        async for event in runner.run(
            user_id="u1", session_id="s5",
            message="What is my name?",
        ):
            events.append(event)

        texts = [
            p.text
            for e in events if e.content
            for p in e.content.parts if p.text
        ]
        combined = " ".join(texts).lower()
        assert "alice" in combined, f"Expected 'alice' in response, got: {combined[:200]}"

        # Session should have accumulated events
        session = await session_service.get_session("e2e_test", "u1", "s5")
        assert session is not None
        assert len(session.events) >= 4  # 2 user + 2 agent minimum
