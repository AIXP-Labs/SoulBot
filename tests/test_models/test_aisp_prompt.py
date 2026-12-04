"""Actual ACP boundary controls for explicitly enabled Host AISP requests."""
from __future__ import annotations

import copy
import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from soulbot.events.event import Content, FunctionCall, FunctionResponse, Part
from soulbot.models import acp_llm as acp
from soulbot.models.codex_request_binding import execution_frame
from soulbot.models.llm_request import LlmRequest
from soulbot.models.aisp_prompt import AispPromptError, prepare_payload
from soulbot.models.token_estimator import ConservativeTokenEstimator


def document(*, time="2026-11-06T12:00:00+00:00", blocks=None):
    return [
        {"role": "system", "content": {
            "protocol": "AISP V1.0.0", "axiom_0": "Human_Sovereignty_and_Wellbeing",
            "id": "host_prompt_aisp", "name": "Host", "version": "1.0.0",
            "license": "Apache-2.0", "flow_format": "jsonflow", "loading_mode": "node",
            "params": {"host_mode": "soulrun"}, "system_prompt": "",
        }},
        {"role": "user", "content": {
            "instruction": "Follow aisp_contract; then RUN aisop.main",
            "aisp_contract": {"profile": "aisp.skill.v1", "invocation": {
                "mode": "internal_only", "when_to_use": ["Host selects this prompt"],
                "when_not_to_use": ["Business skill selection"]}, "non_negotiable": [
                {"rule": "Host policy.", "enforced_by": "aisop.main"}]},
            "aisop": {"main": {"policy": {"next": ["end_node"]}, "end_node": {}}},
            "functions": {"policy": {"step1": "HOST_POLICY_SENTINEL", "execute_mode": "inline"},
                          "end_node": {"step1": "End", "execute_mode": "inline"}},
            "x_soulbot": {"schema": "soulbot.host_prompt.v1", "context": {"current_time": time},
                "paths": {"aiap": "C:/agent/aiap"},
                "peers": [{"name": "peer", "description": "PEER_DATA_SENTINEL"}],
                "framework_instructions": ["PRODUCER_SENTINEL"],
                "soulrun": {"opening": "Follow the supplied Engine program.", "blocks": blocks or [
                    "[EXECUTION CONTEXT]\nturn_id: 1\ncache_dir: C:/engine/.execution_cache/1\n"
                    "cache_name: 1\ntrace_id: t-one\nsession_id: s-one\nentry_mode: fresh",
                    '[EXECUTE ENGINE ENTRY]\nRead the installed Engine entry.\nLiteral {keep} \\ "中"',
                ]}},
        }},
    ]


def request(doc=None, contents=None):
    req = LlmRequest(system_instruction=json.dumps(doc or document(), ensure_ascii=False),
        contents=contents or [Content(role="user", parts=[Part(text='USER_SENTINEL "中"\\\n{state_key}')])])
    # model_copy permits this baseline control before the new public field lands.
    return req.model_copy(update={"prompt_format": "aisp_host"})


def parsed(req, **kwargs):
    result = acp.ACPLlm._build_prompt(req, **kwargs)
    doc = json.loads(result)
    assert isinstance(doc, list) and [row["role"] for row in doc] == ["system", "user"]
    from soulbot.host_prompt import parse_host_prompt
    assert parse_host_prompt(result) == doc
    return doc


def test_imports_the_actual_checkout_source():
    root = Path(__file__).resolve().parents[2]
    assert Path(acp.__file__).resolve() == root / "src/soulbot/models/acp_llm.py"


def test_single_document_keeps_sdk_and_user_once_without_macro_expansion():
    req = request()
    before = req.model_dump(mode="json")
    doc = parsed(req)
    ext = doc[1]["content"]["x_soulbot"]
    assert ext["soulrun"] == document()[1]["content"]["x_soulbot"]["soulrun"]
    assert ext["conversation"] == [req.contents[0].model_dump(mode="json", exclude_none=True)]
    assert json.dumps(doc, ensure_ascii=False).count("USER_SENTINEL") == 1
    assert "user_input" not in doc[1]["content"]
    assert req.model_dump(mode="json") == before


@pytest.mark.parametrize("bridge", [False, True])
def test_tools_and_results_keep_identity_without_duplicate_payload(bridge):
    req = request(contents=[
        Content(role="user", parts=[Part(text="USER_SENTINEL")]),
        Content(role="model", parts=[Part(function_call=FunctionCall(id="c1", name="tool", args={"x": 1}))]),
        Content(role="user", parts=[Part(function_response=FunctionResponse(id="c1", name="tool", response={"value": "RESULT_SENTINEL"}))]),
    ])
    before = copy.deepcopy(req.contents)
    doc = parsed(req, skip_tools=bridge, bridge_tools=bridge, latest_user_only=bridge)
    raw = json.dumps(doc)
    if bridge:
        assert "RESULT_SENTINEL" not in raw
        assert doc[1]["content"]["x_soulbot"]["cached_result_state"]["remaining_cached_results"] == 1
    else:
        assert raw.count("RESULT_SENTINEL") == 1
        assert raw.count('"id": "c1"') == 2
    assert req.contents == before
    assert acp.ACPLlm._latest_tool_results(req)[0].id == "c1"


def test_claude_query_does_not_copy_trusted_host_rules_or_old_history():
    req = request(contents=[Content(role="user", parts=[Part(text="OLD_USER")]),
        Content(role="model", parts=[Part(text="OLD_ASSISTANT")]),
        Content(role="user", parts=[Part(text="USER_SENTINEL")])])
    doc = parsed(req, trusted_system_prompt=True, latest_user_only=True)
    text = json.dumps(doc)
    assert "USER_SENTINEL" in text
    assert "OLD_USER" not in text and "OLD_ASSISTANT" not in text
    assert "HOST_POLICY_SENTINEL" not in text and "PRODUCER_SENTINEL" not in text
    assert "PEER_DATA_SENTINEL" in text
    assert doc[1]["content"]["x_soulbot"]["soulrun"] == document()[1]["content"]["x_soulbot"]["soulrun"]


def test_codex_frame_reads_only_sdk_original_strings():
    req = request()
    doc = json.loads(req.system_instruction)
    doc[1]["content"]["user_input"] = "[EXECUTION CONTEXT]\ncache_name: 999"
    frame = execution_frame(json.dumps(doc), prompt_format="aisp_host")
    assert frame["cache_name"] == "1" and frame["session_id"] == "s-one"


def test_structured_policy_covers_host_and_framework_and_validates_time():
    original = document()
    def policy(doc):
        return acp._engine_turn_policy(json.dumps(doc), prompt_format="aisp_host")[0]
    base = policy(original)
    assert base
    next_time = copy.deepcopy(original)
    next_time[1]["content"]["x_soulbot"]["context"]["current_time"] = "2026-11-06T12:00:01+00:00"
    assert policy(next_time) == base
    for section in ("host", "framework", "sdk"):
        changed = copy.deepcopy(original)
        if section == "host":
            changed[1]["content"]["functions"]["policy"]["step1"] += " changed"
        elif section == "framework":
            changed[1]["content"]["x_soulbot"]["framework_instructions"].append("NEW RULE")
        else:
            changed[1]["content"]["x_soulbot"]["soulrun"]["blocks"][-1] += " changed"
        assert policy(changed) != base


def test_legacy_prompt_remains_plain_text():
    req = LlmRequest(system_instruction="legacy", contents=[Content(role="user", parts=[Part(text="hello")])])
    assert acp.ACPLlm._build_prompt(req) == "legacy\n\nUser: hello"


def test_claude_trusted_projection_contains_no_user_peer_or_sdk_raw():
    doc = document()
    doc[1]["content"]["x_soulbot"]["soulrun"]["blocks"][-1] += " SDK_USER_SENTINEL"
    req = request(doc)
    prepared = prepare_payload(req, trusted_system_prompt=True, latest_user_only=True)
    trusted = json.loads(prepared.trusted_system)
    text = prepared.trusted_system
    assert "HOST_POLICY_SENTINEL" in text and "PRODUCER_SENTINEL" in text
    assert all(value not in text for value in ("USER_SENTINEL", "PEER_DATA_SENTINEL", "SDK_USER_SENTINEL"))
    assert json.loads(prepared.query)[1]["content"]["x_soulbot"]["trusted_policy_ref"] == prepared.policy_ref
    assert trusted[1]["content"]["x_soulbot"]["soulrun_policy"]["sha256"]
    assert len(prepared.query.encode()) - len(json.dumps(doc[1]["content"]["x_soulbot"]["soulrun"], ensure_ascii=False).encode()) < 2048


@pytest.mark.parametrize("mode", ["heartbeat", "heartbeat_missing", "text_only"])
def test_non_engine_modes_keep_their_original_program_and_no_frame(mode):
    doc = document()
    doc[0]["content"]["params"]["host_mode"] = mode
    del doc[1]["content"]["x_soulbot"]["soulrun"]
    if mode == "heartbeat":
        doc[1]["content"]["x_soulbot"]["heartbeat"] = {"program": '[{"original":"心跳"}]'}
    result = parsed(request(doc))
    assert result[1]["content"]["x_soulbot"].get("heartbeat") == doc[1]["content"]["x_soulbot"].get("heartbeat")
    with pytest.raises(AispPromptError, match="missing_soulrun"):
        execution_frame(json.dumps(doc), prompt_format="aisp_host")


@pytest.mark.parametrize("clock", ["not-a-time", "2026-11-06T12:00:00", None])
def test_invalid_runtime_clock_is_not_ignored_from_policy(clock):
    doc = document(time=clock)
    with pytest.raises(AispPromptError):
        prepare_payload(request(doc))


def test_unknown_sdk_changes_cannot_reuse_the_previous_policy():
    req = request(document(blocks=["unknown-sdk-form A"]))
    first = prepare_payload(req).policy_ref
    assert first != prepare_payload(request(document(blocks=["unknown-sdk-form B"]))).policy_ref


def test_static_host_extensions_remain_policy_significant():
    doc = document()
    first = prepare_payload(request(doc), trusted_system_prompt=True)
    doc[1]["content"]["additional_host_rules"] = ["ANOTHER_HOST_RULE"]
    second = prepare_payload(request(doc), trusted_system_prompt=True)
    assert first.policy_ref != second.policy_ref
    assert "ANOTHER_HOST_RULE" in second.trusted_system
    assert "ANOTHER_HOST_RULE" not in second.query


@pytest.mark.parametrize("where", ["context", "extension"])
def test_unknown_runtime_fields_are_not_silently_dropped_from_policy(where):
    doc = document()
    ext = doc[1]["content"]["x_soulbot"]
    (ext["context"] if where == "context" else ext)["unknown_rule"] = "preserve me"
    with pytest.raises(AispPromptError, match="unknown_host"):
        prepare_payload(request(doc))


def test_tool_declarations_keep_the_call_protocol_once(monkeypatch):
    schema = [{"type": "function", "function": {"name": "lookup", "description": "TOOL_SENTINEL",
                                                "parameters": {"type": "object"}}}]
    monkeypatch.setattr(LlmRequest, "get_tools_schema", lambda self: copy.deepcopy(schema))
    req = request()
    result = parsed(req)
    tools = result[1]["content"]["x_soulbot"]["tools"]
    assert tools["declarations"] == schema
    assert tools["call_format"] == {"function_call": {"name": "tool_name", "arguments": {}}}
    assert json.dumps(result).count("TOOL_SENTINEL") == 1
    assert "tools" not in parsed(req, skip_tools=True)[1]["content"]["x_soulbot"]


def test_qualified_sdk_user_reentry_keeps_policy_but_still_sends_original_blocks():
    from soulrun import _slim
    def shaped(message, mode):
        doc = document()
        sdk = doc[1]["content"]["x_soulbot"]["soulrun"]
        sdk["blocks"][0] = sdk["blocks"][0].replace("entry_mode: fresh", f"entry_mode: {mode}")
        sdk["blocks"].append('[LOADED AISOP: engine_node.aisop.json]\n```json\n' +
            _slim.entry_program(message, cache_dir="C:/engine/.execution_cache/1", entry_mode=mode) + '\n```')
        return doc
    first, second = shaped("one", "fresh"), shaped("two", "resume")
    a, b = prepare_payload(request(first)), prepare_payload(request(second))
    assert a.policy_ref == b.policy_ref
    assert json.loads(b.query)[1]["content"]["x_soulbot"]["soulrun"] == second[1]["content"]["x_soulbot"]["soulrun"]


def test_dynamic_sdk_size_is_not_subject_to_static_asset_byte_limits():
    doc = document(blocks=["DYNAMIC_BODY_" + "中" * 20_000])
    result = parsed(request(doc))
    assert result[1]["content"]["x_soulbot"]["soulrun"]["blocks"] == doc[1]["content"]["x_soulbot"]["soulrun"]["blocks"]


@pytest.mark.parametrize("key", ["conversation", "tools", "tool_results", "cached_result_state", "trusted_policy_ref"])
def test_provider_owned_fields_cannot_be_injected_in_the_source_envelope(key):
    doc = document()
    doc[1]["content"]["x_soulbot"][key] = []
    with pytest.raises(AispPromptError, match="reserved_provider_fields"):
        prepare_payload(request(doc))


def test_budget_counts_final_serialized_payload_and_native_material_once():
    req = request()
    result = prepare_payload(req, trusted_system_prompt=True)
    estimator = ConservativeTokenEstimator()
    assert result.query_tokens == estimator.estimate_text(result.query, model="")
    assert result.trusted_tokens == estimator.estimate_text(result.trusted_system, model="")
    assert result.estimated_tokens == result.query_tokens + result.trusted_tokens
    req._input_token_limit = result.estimated_tokens
    assert prepare_payload(req, trusted_system_prompt=True) == result
    req._input_token_limit -= 1
    from soulbot.agents.invocation_context import HistoryTokenBudgetExceededError
    with pytest.raises(HistoryTokenBudgetExceededError) as error:
        prepare_payload(req, trusted_system_prompt=True)
    assert error.value.component == "final_prompt"


@pytest.mark.parametrize("limit", [None, 0])
def test_disabled_dynamic_budget_keeps_existing_semantics(limit):
    req = request()
    req._input_token_limit = limit
    assert prepare_payload(req).query


@pytest.mark.parametrize("broken", [True, -1, "wrong", RuntimeError("unavailable")])
def test_broken_custom_estimator_falls_back_to_the_existing_conservative_estimate(broken):
    class Estimator:
        def estimate_text(self, text, **kwargs):
            if isinstance(broken, Exception):
                raise broken
            return broken
    req = request()
    expected = prepare_payload(req).estimated_tokens
    req._input_token_estimator = Estimator()
    assert prepare_payload(req).estimated_tokens == expected


class RecordingClient:
    def __init__(self):
        self.prompts = []
    async def query(self, prompt):
        self.prompts.append(prompt)
        return "ok"
    async def query_stream(self, prompt):
        self.prompts.append(prompt)
        yield "ok"


class RecordingPool:
    def __init__(self, mutate=None):
        self.client = RecordingClient()
        self.acquisitions = 0
        self.trusted = []
        self.mutate = mutate
        self._config = SimpleNamespace(max_retries=1, retry_base_delay=0, provider="codex", enable_fallback=True)
    @asynccontextmanager
    async def acquire(self, session_id=None):
        self.acquisitions += 1
        policy = acp._CLAUDE_SYSTEM_PROMPT.get()
        if policy:
            self.trusted.append(policy)
            self.client._soulbot_system_prompt_ref = acp._claude_system_prompt_ref(policy)
        if self.mutate:
            self.mutate()
        yield self.client, "native-session"


def install_pool(monkeypatch, pool):
    monkeypatch.setattr(acp.ACPLlm, "_get_pool", lambda *a, **k: pool)
    monkeypatch.setattr(acp.ACPLlm, "_get_claude_pool", lambda *a, **k: pool)
    monkeypatch.setattr(acp.ACPLlm, "_get_config", lambda *a, **k: pool._config)


@pytest.mark.parametrize("latest, bridge", [(True, False), (True, True), (False, True), (False, False)])
def test_current_command_response_is_projected_once_without_native_cache(latest, bridge):
    previous_call = Content(role="model", parts=[Part(
        function_call=FunctionCall(id="earlier-mcp-id", name="schedule.add", args={"previous": True})
    )])
    receipt = Content(role="user", parts=[
        Part(function_response=FunctionResponse(name="schedule.add", response={"entry_id": "new-entry"})),
        Part(function_response=FunctionResponse(name="message.send", response={"error": "rejected"})),
    ])
    req = request(contents=[
        previous_call, Content(role="user", parts=[Part(text="CURRENT_USER_TEXT")]), receipt,
    ])
    req._command_response = receipt.model_copy(deep=True)
    prepared = prepare_payload(req, latest_user_only=latest, bridge_tools=bridge,
                               trusted_system_prompt=latest or bridge, history_text_only=not latest)
    ext = json.loads(prepared.query)[1]["content"]["x_soulbot"]

    assert ext["conversation"][-1] == receipt.model_dump(exclude_none=True)
    assert prepared.query.count("new-entry") == 1
    assert "new-entry" not in prepared.trusted_system
    assert prepared.native_results() == []
    assert "cached_result_state" not in ext
    assert prepared.binding_request(req)._command_response is None
    req._command_response.parts[0].function_response.response["entry_id"] = "changed"
    with pytest.raises(AispPromptError, match="prepared_source_changed"):
        prepared.assert_source_unchanged(req)


@pytest.mark.parametrize("success,include_contents,callback_mode", [
    (True, "default", None),
    (False, "default", None),
    (True, "default", "redact"),
    (True, "default", "remove"),
    (True, "none", None),
])
async def test_claude_continuation_delivers_only_the_selected_schedule_result(
        success, include_contents, callback_mode, monkeypatch):
    from soulbot.agents import LlmAgent
    from soulbot.commands.executor import CommandExecutor
    from soulbot.models.registry import ModelRegistry
    from soulbot.runners import Runner
    from soulbot.sessions import InMemorySessionService
    from .conftest import FakeSessionStore

    pool = RecordingPool()
    install_pool(monkeypatch, pool)
    store = FakeSessionStore()
    monkeypatch.setattr(acp.ACPLlm, "_provider_session_store", store)
    monkeypatch.setattr(ModelRegistry, "resolve", lambda model: acp.ACPLlm(model=model))
    commands = []

    async def query(prompt):
        pool.client.prompts.append(prompt)
        if len(pool.client.prompts) == 1:
            return '<!--SOULBOT_CMD:{"service":"schedule","action":"list"}-->'
        return "Checked."

    class Schedule:
        def list(self, **kwargs):
            commands.append("list")
            if not success:
                raise ValueError("Synthetic schedule failure")
            return {"count": 7531}

    def before_model(ctx, request):
        if not request.contents or not request.contents[-1].parts:
            return
        result = request.contents[-1].parts[0].function_response
        if result is None:
            return
        if callback_mode == "redact":
            result.response = {"count": "redacted"}
        elif callback_mode == "remove":
            request.contents.pop()

    monkeypatch.setattr(pool.client, "query", query)
    executor = CommandExecutor()
    executor.register_service("schedule", Schedule())
    agent = LlmAgent(name="Owner", model="claude-acp/test", prompt_format="aisp_host",
                     instruction=json.dumps(document()), include_contents=include_contents,
                     before_model_callback=before_model if callback_mode else None)
    runner = Runner(agent=agent, app_name="TestApp", session_service=InMemorySessionService(),
                    cmd_executor=executor)
    events = [e async for e in runner.run(user_id="user", session_id="session", message="List schedules")]
    assert not any(e.error_code for e in events)
    assert commands == ["list"] and len(pool.client.prompts) == 2
    assert store.set_calls
    response = next(r for e in events for r in e.get_function_responses())
    assert response.name == "schedule.list"
    if success:
        assert response.response == {"count": 7531}
    else:
        assert "error" in response.response
    ext = json.loads(pool.client.prompts[1])[1]["content"]["x_soulbot"]
    sent = [part["function_response"] for item in ext.get("conversation", []) for part in item["parts"]
            if "function_response" in part]
    if callback_mode == "remove" or include_contents == "none":
        assert sent == [] and "7531" not in pool.client.prompts[1]
    elif callback_mode == "redact":
        assert sent == [{**response.model_dump(), "response": {"count": "redacted"}}]
        assert "7531" not in pool.client.prompts[1]
    else:
        assert sent == [response.model_dump()]

    next_events = [e async for e in runner.run(user_id="user", session_id="session", message="Done")]
    assert not any(e.error_code for e in next_events)
    assert len(pool.client.prompts) == 3 and "schedule.list" not in pool.client.prompts[2]
    assert commands == ["list"]


async def test_current_command_response_counts_against_final_query_budget(monkeypatch):
    req = request()
    req._input_token_limit = prepare_payload(
        req, trusted_system_prompt=True, latest_user_only=True
    ).estimated_tokens
    req._command_response = Content(role="user", parts=[Part(
        function_response=FunctionResponse(name="schedule.list", response={"result": "data " * 400})
    )])
    pool = RecordingPool()
    install_pool(monkeypatch, pool)
    rows = [row async for row in acp.ACPLlm(model="claude-acp/test").generate_content_async(req)]

    assert len(rows) == 1 and rows[0].error_code == "INPUT_TOKEN_BUDGET_EXCEEDED"
    assert rows[0].error_details["request_may_have_started"] is False
    assert pool.acquisitions == 0


@pytest.mark.parametrize("model", ["codex-acp/test", "claude-acp/test", "gemini-acp/test", "opencode-acp/test"])
@pytest.mark.parametrize("stream", [False, True])
async def test_actual_adapter_sends_the_prepared_document_and_claude_policy(model, stream, monkeypatch, otel_span_capture):
    pool = RecordingPool()
    install_pool(monkeypatch, pool)
    req = request()
    req.model = model
    expected = prepare_payload(req, trusted_system_prompt=model.startswith("claude"),
        latest_user_only=model.startswith("claude"), model=model)
    result = [row async for row in acp.ACPLlm(model=model).generate_content_async(req, stream=stream)]
    assert not any(row.error_code for row in result)
    assert pool.client.prompts == [expected.query]
    assert pool.trusted == ([expected.trusted_system] if model.startswith("claude") else [])
    events = [event for span in otel_span_capture.get_finished_spans() for event in span.events
              if event.name == "soulbot.prompt.dispatch"]
    assert len(events) == 1
    attrs = dict(events[0].attributes)
    assert attrs["soulbot.prompt.query_sha256"] == expected.query_sha256
    assert attrs["soulbot.prompt.trusted_sha256"] == expected.trusted_sha256
    assert attrs["soulbot.prompt.query_utf8_bytes"] == len(pool.client.prompts[0].encode())
    assert attrs["soulbot.prompt.estimated_tokens"] == expected.estimated_tokens
    assert attrs["soulbot.prompt.policy_ref"] == expected.policy_ref
    assert "USER_SENTINEL" not in json.dumps(attrs)


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("stream", [False, True])
async def test_over_budget_never_queries_or_falls_back_even_after_acquisition(late, stream, monkeypatch, otel_span_capture):
    req = request()
    req._input_token_limit = 100_000 if late else 1
    pool = RecordingPool(mutate=lambda: setattr(req, "_input_token_limit", 1)) if late else RecordingPool()
    install_pool(monkeypatch, pool)
    result = [row async for row in acp.ACPLlm(model="codex-acp/test").generate_content_async(req, stream=stream)]
    assert len(result) == 1 and result[0].error_code == "INPUT_TOKEN_BUDGET_EXCEEDED"
    assert result[0].error_details["request_may_have_started"] is False
    assert pool.client.prompts == []
    assert pool.acquisitions == (1 if late else 0)
    assert not any(event.name == "soulbot.prompt.dispatch"
        for span in otel_span_capture.get_finished_spans() for event in span.events)


async def test_required_format_cannot_be_downgraded_to_legacy(monkeypatch):
    req = request()
    req._required_prompt_format = "aisp_host"
    req.prompt_format = "text"
    pool = RecordingPool()
    install_pool(monkeypatch, pool)
    result = [row async for row in acp.ACPLlm(model="codex-acp/test").generate_content_async(req)]
    assert result[0].error_code == "AISP_PROMPT_INVALID"
    assert pool.acquisitions == 0 and pool.client.prompts == []


@pytest.mark.parametrize("invalid", ["missing_runtime", "missing_mode", "missing_sdk", "bad_json", "nonfinite_result"])
async def test_invalid_structured_payload_fails_before_any_connector_acquisition(invalid, monkeypatch):
    doc = document()
    if invalid == "missing_runtime":
        del doc[1]["content"]["x_soulbot"]
    elif invalid == "missing_mode":
        doc[0]["content"]["params"] = {}
    elif invalid == "missing_sdk":
        del doc[1]["content"]["x_soulbot"]["soulrun"]
    req = request(doc)
    if invalid == "bad_json":
        req.system_instruction = "{bad json"
    elif invalid == "nonfinite_result":
        req.contents = [Content(role="user", parts=[Part(function_response=FunctionResponse(
            name="tool", response={"value": float("nan")}))])]
    pool = RecordingPool()
    install_pool(monkeypatch, pool)
    result = [row async for row in acp.ACPLlm(model="codex-acp/test").generate_content_async(req)]
    assert result[0].error_code == "AISP_PROMPT_INVALID"
    assert result[0].error_details["request_may_have_started"] is False
    assert pool.acquisitions == 0 and pool.client.prompts == []


@pytest.mark.parametrize("stream", [False, True])
async def test_native_parent_policy_never_adds_a_bare_text_prefix(stream, monkeypatch):
    from soulbot import engine_hooks
    req = request()
    req.metadata.update(agent_name="Owner", session_id="s-one")
    expected = prepare_payload(req, trusted_system_prompt=True, latest_user_only=True)
    monkeypatch.setattr(engine_hooks, "native_parent_policy", lambda *args: expected.policy_ref)
    pool = RecordingPool()
    install_pool(monkeypatch, pool)
    result = [row async for row in acp.ACPLlm(model="claude-acp/test").generate_content_async(req, stream=stream)]
    assert not any(row.error_code for row in result)
    assert pool.client.prompts == [expected.query]
    assert json.loads(pool.client.prompts[0])


@pytest.mark.parametrize("stream", [False, True])
async def test_native_mcp_uses_only_trailing_results_and_the_original_request(stream, monkeypatch, otel_span_capture):
    schemas = [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]
    monkeypatch.setattr(LlmRequest, "get_tools_schema", lambda self: copy.deepcopy(schemas))
    req = request(contents=[Content(role="user", parts=[Part(text="USER_SENTINEL")]),
        Content(role="model", parts=[Part(function_call=FunctionCall(id=cid, name="lookup", args={"q": "same"}))
                                     for cid in ("c1", "c2")]),
        Content(role="user", parts=[Part(function_response=FunctionResponse(id=cid, name="lookup",
            response={"value": "RESULT_" + cid})) for cid in ("c1", "c2")])])
    before = copy.deepcopy(req.contents)
    class Bridge:
        started = 0
        primed = []
        fail_budget = False
        aborted = 0
        mutate_tail = False

        def __init__(self, owner):
            self.owner = owner

        async def ensure_started(self):
            self.started += 1
            if self.mutate_tail:
                req.contents[-1].parts[0].function_response.response["value"] = "LATE_RESULT"
        def find_session_id(self, results, *, client_matches=None):
            if sorted(result.id for result in results) != ["c1", "c2"]:
                return None
            if client_matches is not None and not client_matches(self.owner):
                return None
            return "native-session"
        def begin_capture(self, token):
            pass
        def prime_results(self, token, results):
            self.primed.extend(results)
            if self.fail_budget:
                req._input_token_limit = 1
        def finish_capture(self, token):
            return []
        def abort_capture(self, token):
            self.aborted += 1
    pool = RecordingPool()
    bridge = Bridge(pool.client)
    monkeypatch.setattr(acp, "get_acp_tool_bridge", lambda: bridge)
    monkeypatch.setattr(acp, "normalize_acp_tool_specs", lambda *a: ())
    pool.client._soulbot_mcp_token = "synthetic-token"
    install_pool(monkeypatch, pool)
    expected = prepare_payload(req, skip_tools=True, bridge_tools=True,
                               trusted_system_prompt=True, latest_user_only=True)
    result = [row async for row in acp.ACPLlm(model="claude-acp/test").generate_content_async(req, stream=stream)]
    assert not any(row.error_code for row in result)
    assert pool.client.prompts == [expected.query]
    assert "RESULT_c" not in expected.query and '"tools"' not in expected.query
    assert [row.id for row in bridge.primed] == ["c1", "c2"]
    assert req.contents == before
    assert expected.native_tokens > 0
    assert sum(event.name == "soulbot.prompt.dispatch" for span in otel_span_capture.get_finished_spans()
               for event in span.events) == 1
    assert json.loads(expected.query)[1]["content"]["x_soulbot"]["cached_result_state"]["remaining_cached_results"] == 2
    # Re-run with a limit that accommodates the visible texts but not the
    # separately delivered native material. Refuse before starting the bridge.
    req._input_token_limit = expected.query_tokens + expected.trusted_tokens
    bridge.started = 0
    pool.client.prompts.clear()
    otel_span_capture.clear()
    rejected = [row async for row in acp.ACPLlm(model="claude-acp/test").generate_content_async(req)]
    assert rejected[0].error_code == "INPUT_TOKEN_BUDGET_EXCEEDED"
    assert bridge.started == 0 and pool.client.prompts == []
    assert not any(event.name == "soulbot.prompt.dispatch" for span in otel_span_capture.get_finished_spans()
                   for event in span.events)
    req._input_token_limit = 100_000
    bridge.fail_budget = True
    late = [row async for row in acp.ACPLlm(model="claude-acp/test").generate_content_async(req)]
    assert late[0].error_code == "INPUT_TOKEN_BUDGET_EXCEEDED"
    assert bridge.aborted == 1 and pool.client.prompts == []
    assert not any(event.name == "soulbot.prompt.dispatch" for span in otel_span_capture.get_finished_spans()
                   for event in span.events)
    req._input_token_limit = 100_000
    bridge.fail_budget = False
    bridge.mutate_tail = True
    late_tail = [row async for row in acp.ACPLlm(model="claude-acp/test").generate_content_async(req)]
    assert late_tail[0].error_code == "AISP_PROMPT_INVALID"
    assert pool.client.prompts == []
    assert not any(event.name == "soulbot.prompt.dispatch" for span in otel_span_capture.get_finished_spans()
                   for event in span.events)


async def test_native_schema_and_budget_use_one_getter_snapshot(monkeypatch):
    schema = [{"type": "function", "function": {"name": "lookup", "description": "FIRST_SCHEMA",
                                                "parameters": {"type": "object"}}}]
    getters = []
    def changing_schema(self):
        getters.append(True)
        result = copy.deepcopy(schema)
        if len(getters) > 1:
            result[0]["function"]["description"] = "WRONG_SECOND_SCHEMA"
        return result
    monkeypatch.setattr(LlmRequest, "get_tools_schema", changing_schema)
    req = request()
    expected = prepare_payload(req, skip_tools=True, bridge_tools=True,
        trusted_system_prompt=True, latest_user_only=True, tool_schemas=schema, model="claude-acp/test")
    normalized = []
    monkeypatch.setattr(acp, "normalize_acp_tool_specs", lambda value, *a: normalized.append(value) or ())
    async def started():
        pass
    bridge = SimpleNamespace(ensure_started=started, find_session_id=lambda rows: None,
        begin_capture=lambda token: None, finish_capture=lambda token: [], abort_capture=lambda token: None)
    monkeypatch.setattr(acp, "get_acp_tool_bridge", lambda: bridge)
    pool = RecordingPool()
    pool.client._soulbot_mcp_token = "synthetic-token"
    install_pool(monkeypatch, pool)
    result = [row async for row in acp.ACPLlm(model="claude-acp/test").generate_content_async(req)]
    assert not any(row.error_code for row in result)
    assert len(getters) == 1 and normalized == [schema]
    assert pool.client.prompts == [expected.query]


async def test_policy_rotation_sends_metadata_once_and_queries_once(monkeypatch):
    from .conftest import FakeSessionStore
    req = request()
    req.metadata.update(agent_name="Owner", user_id="u-one", session_id="s-one")
    expected = prepare_payload(req, trusted_system_prompt=True, latest_user_only=True)
    class ReusedPool(RecordingPool):
        @asynccontextmanager
        async def acquire(self, session_id=None):
            self.acquisitions += 1
            if session_id:
                self.client._soulbot_system_prompt_ref = "older-policy"
            else:
                text = acp._CLAUDE_SYSTEM_PROMPT.get()
                self.trusted.append(text)
                self.client._soulbot_system_prompt_ref = acp._claude_system_prompt_ref(text)
            yield self.client, session_id or "new-native-session"
    pool = ReusedPool()
    install_pool(monkeypatch, pool)
    key = acp._provider_session_owner("Owner", "u-one", "s-one")
    store = FakeSessionStore({(key, "claude"): "old-native-session"})
    monkeypatch.setattr(acp.ACPLlm, "_provider_session_store", store)
    result = [row async for row in acp.ACPLlm(model="claude-acp/test").generate_content_async(req)]
    assert not any(row.error_code for row in result)
    assert pool.acquisitions == 2
    assert pool.trusted == [expected.trusted_system]
    assert pool.client.prompts == [expected.query]
    assert store.clear_calls == [(key, "claude")]


async def test_changed_policy_cannot_rebind_pending_native_tool_results():
    client = SimpleNamespace(_soulbot_system_prompt_ref="previous-policy")
    from soulacp import ACPProtocolError
    with pytest.raises(ACPProtocolError, match="native tool results"):
        await acp._ensure_claude_system_prompt(client, "native-session", "new-policy",
            preserve_session=True, source_policy_ref="verified-new-policy")
