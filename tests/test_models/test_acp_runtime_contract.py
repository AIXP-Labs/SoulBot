"""SoulBot integration contract for soulacp lifecycle and pool diagnostics."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

import pytest
from soulacp import (
    ACPConfig,
    ACPConnectionPool,
    ACPPartialResponseError,
    ACPPoolAcquireTimeoutError,
    ACPPromptTimeoutError,
    ACPProtocolError,
    ACPRequestOutcomeUnknownError,
    ACPStreamTimeoutError,
    RPCError,
)

from soulbot.models import acp_llm as acp_module
from soulbot.models.acp_llm import ACPLlm, _provider_session_owner

from .conftest import (
    FakeACPConfig,
    FakeSessionStore,
    collect,
    errors,
    make_request,
    span_text_blob,
)

SECRET = "ZZ-ACP-RUNTIME-SECRET-41"


def _acp_message_chunk(text: str) -> dict:
    return {
        "sessionUpdate": "agent_message_chunk",
        "content": {"type": "text", "text": text},
    }


def _fail_before_prompt_acquire(pool, error):
    """Capacity controls must fail in acquire, before any connector query."""
    @asynccontextmanager
    async def acquire(session_id=None):
        pool.requested_sids.append(session_id)
        raise error
        yield  # pragma: no cover -- async context manager protocol only

    pool.acquire = acquire


def _llm() -> ACPLlm:
    return ACPLlm(model="claude-acp/sonnet-4.5")


def test_supported_models_include_codex_acp():
    assert r"codex-acp/.*" in ACPLlm.supported_models()


def test_function_call_parser_handles_braces_inside_json_strings():
    parsed = acp_module._extract_function_call(
        'prefix {"function_call":{"name":"echo","args":{"value":"}"}}} suffix'
    )

    assert parsed == {
        "function_call": {
            "name": "echo",
            "args": {"value": "}"},
        },
    }


@pytest.mark.parametrize(
    "payload",
    [
        '{"function_call":{"name":"first","name":"second"}}',
        '{"function_call":{"name":"echo","args":{"value":NaN}}}',
        '{"function_call":"echo"}',
        '{"function_call":{"name":"echo","arguments":[]}}',
        (
            '{"function_call":{"name":"echo","args":{"value":1},'
            '"arguments":{"value":2}}}'
        ),
    ],
)
def test_function_call_parser_rejects_ambiguous_or_invalid_shapes(payload):
    assert acp_module._extract_function_call(payload) is None


def test_function_call_parser_preserves_args_alias_for_response_conversion():
    response = ACPLlm._parse_response(
        '{"function_call":{"name":"echo","args":{"value":"ok"}}}'
    )

    calls = [
        part.function_call
        for part in response.content.parts
        if part.function_call is not None
    ]
    assert len(calls) == 1
    assert calls[0].name == "echo"
    assert calls[0].args == {"value": "ok"}


@pytest.mark.parametrize(
    ("exc", "expected_code", "timeout"),
    [
        (ACPPromptTimeoutError(12.5, partial_output=SECRET), "ACP_PROMPT_TIMEOUT", 12.5),
        (ACPStreamTimeoutError(8, partial_output=SECRET), "ACP_STREAM_TIMEOUT", 8.0),
        (
            ACPRequestOutcomeUnknownError(
                ConnectionError(SECRET), partial_output=SECRET
            ),
            "ACP_OUTCOME_UNKNOWN",
            None,
        ),
        (
            ACPPartialResponseError(ValueError(SECRET), partial_output=SECRET),
            "ACP_PARTIAL_RESPONSE",
            None,
        ),
        (
            ACPProtocolError(SECRET, partial_output=SECRET),
            "ACP_PROTOCOL_ERROR",
            None,
        ),
    ],
)
@pytest.mark.asyncio
async def test_response_lifecycle_errors_are_structured_private_and_not_retried(
    acp_env,
    otel_span_capture,
    caplog,
    exc,
    expected_code,
    timeout,
):
    caplog.set_level(logging.DEBUG, logger="soulbot.models.acp_llm")
    pool = acp_env(exc, fail_times=99)

    responses = await collect(_llm())

    failure = errors(responses)[-1]
    assert pool.client.calls == 1
    assert failure.error_code == expected_code
    assert failure.error_details["request_may_have_started"] is True
    assert failure.error_details["partial_output_chars"] == len(SECRET)
    if timeout is not None:
        assert failure.error_details["timeout_seconds"] == timeout
    assert SECRET not in (failure.error_message or "")
    assert SECRET not in str(failure.error_details)
    assert SECRET not in caplog.text
    assert SECRET not in span_text_blob(otel_span_capture.get_finished_spans())


@pytest.mark.asyncio
async def test_pool_acquire_timeout_exposes_only_capacity_metadata(acp_env):
    exc = ACPPoolAcquireTimeoutError(
        30,
        stats={
            "idle": 0,
            "active": 8,
            "total_reserved": 8,
            "waiting": 2,
            "max_connections": 8,
            "claimed_sessions": 8,
            "session_id": SECRET,
        },
    )
    pool = acp_env(exc, fail_times=99)
    _fail_before_prompt_acquire(pool, exc)

    failure = errors(await collect(_llm()))[-1]

    assert failure.error_code == "ACP_POOL_ACQUIRE_TIMEOUT"
    assert pool.client.calls == 0
    assert failure.error_details["request_may_have_started"] is False
    assert failure.error_details["max_connections"] == 8
    assert failure.error_details["available_capacity"] == 0
    assert failure.error_details["wait_reason"] == "physical_capacity"
    assert "capacity wait exceeded 30s" in (failure.error_message or "")
    assert "request was not sent" in (failure.error_message or "")
    assert "session_id" not in failure.error_details
    assert SECRET not in str(failure.error_details)


@pytest.mark.asyncio
async def test_pool_acquire_timeout_distinguishes_session_contention(acp_env):
    exc = ACPPoolAcquireTimeoutError(
        30,
        stats={
            "idle": 0,
            "active": 1,
            "total_reserved": 1,
            "waiting": 0,
            "max_connections": 8,
            "claimed_sessions": 1,
            "claimed_session_id": SECRET,
        },
    )
    pool = acp_env(exc, fail_times=99)
    _fail_before_prompt_acquire(pool, exc)

    failure = errors(await collect(_llm()))[-1]

    assert failure.error_code == "ACP_POOL_ACQUIRE_TIMEOUT"
    assert pool.client.calls == 0
    assert failure.error_details["request_may_have_started"] is False
    assert failure.error_details["available_capacity"] == 7
    assert failure.error_details["wait_reason"] == "session_contention"
    assert "Provider session remained busy for 30s" in (failure.error_message or "")
    assert "request was not sent" in (failure.error_message or "")
    assert "claimed_session_id" not in failure.error_details
    assert SECRET not in (failure.error_message or "")
    assert SECRET not in str(failure.error_details)


@pytest.mark.asyncio
async def test_outcome_unknown_never_invokes_provider_fallback(
    acp_env, monkeypatch
):
    monkeypatch.setattr(FakeACPConfig, "enable_fallback", True)
    monkeypatch.setitem(acp_module.FALLBACK_MAP, "claude", "gemini-acp/test")
    acp_env(
        ACPRequestOutcomeUnknownError(ConnectionError(SECRET)),
        fail_times=99,
    )
    fallback_calls = 0

    async def fake_fallback(self, prompt, fallback_model, stream):
        nonlocal fallback_calls
        fallback_calls += 1
        if False:
            yield None

    monkeypatch.setattr(ACPLlm, "_query_fallback", fake_fallback)

    failure = errors(await collect(_llm()))[-1]

    assert failure.error_code == "ACP_OUTCOME_UNKNOWN"
    assert failure.error_details["recovery_action"] == "continue_same_session"
    assert "same SoulBot session" in (failure.error_message or "")
    assert fallback_calls == 0


@pytest.mark.asyncio
async def test_stream_surfaces_sanitized_throttled_acp_activity(
    monkeypatch,
    otel_span_capture,
):
    lifecycle: list[str] = []

    class Client:
        callback = None

        def set_update_callback(self, callback):
            self.callback = callback
            lifecycle.append("callback_set" if callback else "callback_cleared")

        async def query_stream(self, prompt):
            try:
                for index in range(20):
                    update_type = (
                        "tool_call_update" if index % 2 == 0 else "plan_update"
                    )
                    self.callback({
                        "sessionUpdate": update_type,
                        "title": SECRET,
                        "command": SECRET,
                    })
                self.callback(_acp_message_chunk("completed"))
                yield "completed"
            finally:
                lifecycle.append("stream_closed")

    client = Client()

    class Pool:
        _config = FakeACPConfig()

        def acquire(self, session_id=None):
            @asynccontextmanager
            async def acquired():
                try:
                    yield client, "sid"
                finally:
                    lifecycle.append("pool_released")

            return acquired()

    pool = Pool()
    monkeypatch.setattr(ACPLlm, "_get_pool", lambda self, **kwargs: pool)
    monkeypatch.setattr(
        ACPLlm,
        "_get_claude_pool",
        classmethod(lambda cls, **kwargs: pool),
    )
    monkeypatch.setattr(
        ACPLlm,
        "_get_config",
        lambda self, **kwargs: FakeACPConfig(),
    )
    monkeypatch.setattr(ACPLlm, "_provider_session_store", None)

    responses = [
        response
        async for response in _llm().generate_content_async(
            make_request(), stream=True
        )
    ]
    activities = [response.activity for response in responses if response.activity]
    text = "".join(
        part.text
        for response in responses
        if response.content
        for part in response.content.parts
        if part.text
    )

    assert len(activities) == 2
    assert {activity.kind for activity in activities} == {"tool", "plan"}
    assert {activity.update_type for activity in activities} == {
        "tool_call_update",
        "plan_update",
    }
    assert text.endswith("completed")
    assert client.callback is None
    assert lifecycle == [
        "callback_set",
        "stream_closed",
        "callback_cleared",
        "pool_released",
    ]
    serialized = " ".join(response.model_dump_json() for response in responses)
    assert SECRET not in serialized
    assert SECRET not in span_text_blob(otel_span_capture.get_finished_spans())


def test_acp_activity_sanitizer_ignores_text_metadata_and_payloads():
    assert acp_module._sanitize_acp_activity({
        "sessionUpdate": "agent_message_chunk",
        "content": {"text": SECRET},
    }) is None
    assert acp_module._sanitize_acp_activity({
        "sessionUpdate": "config_option_update",
        "value": SECRET,
    }) is None
    activity = acp_module._sanitize_acp_activity({
        "sessionUpdate": "plan",
        "entries": [SECRET],
    })
    assert activity is not None
    assert activity.model_dump() == {"kind": "plan", "update_type": "plan", "label": None}   # doc 59 A4: tool activities may carry a content-free label
    assert SECRET not in activity.model_dump_json()


@pytest.mark.parametrize(
    "update",
    [
        {"sessionUpdate": "agent_thought_chunk"},
        {
            "sessionUpdate": "agent_thought_chunk",
            "content": {"type": "image", "text": SECRET},
        },
        {
            "sessionUpdate": "agent_thought_chunk",
            "content": {"type": "text", "text": 42},
        },
        {
            "sessionUpdate": "reasoning_update",
            "content": {"type": "text", "text": SECRET},
        },
    ],
)
def test_reasoning_parser_accepts_only_standard_text_chunks(update):
    assert acp_module._extract_acp_reasoning_text(update) is None


@pytest.mark.parametrize(
    ("update", "expected"),
    [
        (_acp_message_chunk("first\r\n"), "first\r\n"),
        (
            {"sessionUpdate": "text_message_content", "text": "second"},
            "second",
        ),
        (
            {
                "sessionUpdate": "content_block_delta",
                "content": {"text": "third"},
            },
            "third",
        ),
        (
            {"sessionUpdate": "agent_message_end", "content": "tail"},
            "tail",
        ),
        (
            {
                "sessionUpdate": "agent_thought_chunk",
                "content": {"type": "text", "text": "not answer text"},
            },
            None,
        ),
    ],
)
def test_message_parser_preserves_supported_acp_text_shapes(update, expected):
    assert acp_module._extract_acp_message_text(update) == expected


@pytest.mark.asyncio
async def test_acp_text_keeps_source_kind_and_verbatim_order():
    class Client:
        callback = None

        def set_update_callback(self, callback):
            self.callback = callback

        async def query_stream(self, prompt):
            self.callback({
                "sessionUpdate": "agent_thought_chunk",
                "content": {
                    "type": "text",
                    "text": "first thought\n",
                },
            })
            self.callback({
                "sessionUpdate": "agent_thought_chunk",
                "content": {
                    "type": "text",
                    "text": "second thought",
                },
            })
            self.callback(_acp_message_chunk("normal\r\n"))
            yield "normal\r\n"
            self.callback(_acp_message_chunk("answer"))
            yield "answer"

    updates = [
        item
        async for item in acp_module._query_stream_with_activity(
            Client(),
            "prompt",
        )
    ]
    text_updates = [
        (kind, value)
        for kind, value in updates
        if kind in {"message_text", "thought_text"}
    ]
    activities = [value for kind, value in updates if kind == "activity"]

    assert text_updates == [
        ("thought_text", "first thought\n"),
        ("thought_text", "second thought"),
        ("message_text", "normal\r\n"),
        ("message_text", "answer"),
    ]
    assert "".join(value for _, value in text_updates) == (
        "first thought\nsecond thoughtnormal\r\nanswer"
    )
    assert any(activity.kind == "reasoning" for activity in activities)


@pytest.mark.asyncio
async def test_acp_stream_preserves_large_provider_chunk_without_rewriting():
    original = "开始\r\n" + ("x" * (300 * 1024)) + "\n结束"

    class Client:
        callback = None

        def set_update_callback(self, callback):
            self.callback = callback

        async def query_stream(self, prompt):
            self.callback({
                "sessionUpdate": "agent_thought_chunk",
                "content": {"type": "text", "text": original},
            })
            self.callback(_acp_message_chunk("normal answer"))
            yield "normal answer"

    updates = [
        item
        async for item in acp_module._query_stream_with_activity(
            Client(),
            "prompt",
        )
    ]
    text_updates = [
        (kind, value)
        for kind, value in updates
        if kind in {"message_text", "thought_text"}
    ]

    assert text_updates == [
        ("thought_text", original),
        ("message_text", "normal answer"),
    ]
    assert "".join(value for _, value in text_updates) == original + "normal answer"


@pytest.mark.asyncio
async def test_mixed_acp_text_and_reasoning_preserves_receive_order():

    class Client:
        callback = None

        def set_update_callback(self, callback):
            self.callback = callback

        async def query_stream(self, prompt):
            self.callback(_acp_message_chunk("normal-1"))
            yield "normal-1"
            self.callback({
                "sessionUpdate": "agent_thought_chunk",
                "content": {"type": "text", "text": "reasoning"},
            })
            self.callback(_acp_message_chunk("normal-2"))
            yield "normal-2"

    async def collect_updates():
        return [
            item
            async for item in acp_module._query_stream_with_activity(
                Client(),
                "prompt",
            )
        ]

    updates = await asyncio.wait_for(collect_updates(), timeout=1)

    visible = [
        (kind, value)
        for kind, value in updates
        if kind in {"message_text", "thought_text"}
    ]
    assert visible == [
        ("message_text", "normal-1"),
        ("thought_text", "reasoning"),
        ("message_text", "normal-2"),
    ]


@pytest.mark.asyncio
async def test_reasoning_flushes_before_provider_error_and_cleans_callback():
    class Client:
        callback = None

        def set_update_callback(self, callback):
            self.callback = callback

        async def query_stream(self, prompt):
            self.callback({
                "sessionUpdate": "agent_thought_chunk",
                "content": {"type": "text", "text": "before failure"},
            })
            raise RuntimeError("provider failed")
            yield  # pragma: no cover

    client = Client()
    stream = acp_module._query_stream_with_activity(
        client,
        "prompt",
    )

    assert (await anext(stream))[0] == "activity"
    kind, text = await anext(stream)
    assert kind == "thought_text"
    assert text == "before failure"
    with pytest.raises(RuntimeError, match="provider failed"):
        await anext(stream)
    assert client.callback is None


@pytest.mark.asyncio
async def test_activity_stream_close_cannot_deadlock_with_many_text_updates():
    lifecycle: list[str] = []

    class Client:
        callback = None

        def set_update_callback(self, callback):
            self.callback = callback

        async def query_stream(self, prompt):
            try:
                for index in range(256):
                    chunk = str(index)
                    self.callback(_acp_message_chunk(chunk))
                    yield chunk
            finally:
                lifecycle.append("stream_closed")

    client = Client()
    stream = acp_module._query_stream_with_activity(client, "prompt")

    assert await anext(stream) == ("message_text", "0")
    await asyncio.sleep(0.01)
    await asyncio.wait_for(stream.aclose(), timeout=1)

    assert lifecycle == ["stream_closed"]
    assert client.callback is None


@pytest.mark.asyncio
async def test_activity_stream_preserves_acp_text_chunks_verbatim():
    class Client:
        callback = None

        def set_update_callback(self, callback):
            self.callback = callback

        async def query_stream(self, prompt):
            assert prompt == "原始 ACP prompt"
            chunks = (
                _acp_message_chunk("first\r\n"),
                {
                    "sessionUpdate": "text_message_content",
                    "text": "原样输出 | **markdown**\n",
                },
                {
                    "sessionUpdate": "turn_end",
                    "content": {"type": "text", "text": "final"},
                },
            )
            for update in chunks:
                self.callback(update)
                yield acp_module._extract_acp_message_text(update)

    client = Client()
    updates = [
        update
        async for update in acp_module._query_stream_with_activity(
            client,
            "原始 ACP prompt",
        )
    ]

    assert updates == [
        ("message_text", "first\r\n"),
        ("message_text", "原样输出 | **markdown**\n"),
        ("message_text", "final"),
    ]
    assert client.callback is None


@pytest.mark.asyncio
async def test_callbackless_stream_never_guesses_thoughts_from_text():
    class Client:
        async def query_stream(self, prompt):
            yield "Thinking: this is still untyped Provider message text"

    updates = [
        update
        async for update in acp_module._query_stream_with_activity(
            Client(),
            "prompt",
        )
    ]

    assert updates == [
        ("message_text", "Thinking: this is still untyped Provider message text")
    ]


@pytest.mark.parametrize(
    ("show_thoughts", "expected"),
    [
        (True, "first thought\npublic answer\nsecond thought"),
        (False, "public answer\n"),
    ],
)
@pytest.mark.asyncio
async def test_show_thoughts_true_forwards_every_typed_thought_unchanged(
    monkeypatch,
    otel_span_capture,
    show_thoughts,
    expected,
):
    class Client:
        callback = None

        def set_update_callback(self, callback):
            self.callback = callback

        async def query_stream(self, prompt):
            self.callback({
                "sessionUpdate": "agent_thought_chunk",
                "content": {"type": "text", "text": "first thought\n"},
            })
            self.callback(_acp_message_chunk("public answer\n"))
            yield "public answer\n"
            self.callback({
                "sessionUpdate": "agent_thought_chunk",
                "content": {"type": "text", "text": "second thought"},
            })

    client = Client()

    class Pool:
        _config = FakeACPConfig()

        def acquire(self, session_id=None):
            @asynccontextmanager
            async def acquired():
                yield client, "sid"

            return acquired()

    async def ignore_system_prompt(*args, **kwargs):
        return None

    pool = Pool()
    monkeypatch.setenv("SHOW_THOUGHTS", str(show_thoughts).lower())
    monkeypatch.setattr(ACPLlm, "_get_pool", lambda self, **kwargs: pool)
    monkeypatch.setattr(
        ACPLlm,
        "_get_claude_pool",
        classmethod(lambda cls, **kwargs: pool),
    )
    monkeypatch.setattr(ACPLlm, "_get_config", lambda self, **kwargs: FakeACPConfig())
    monkeypatch.setattr(ACPLlm, "_provider_session_store", None)
    monkeypatch.setattr(acp_module, "_ensure_claude_system_prompt", ignore_system_prompt)

    responses = [
        response
        async for response in ACPLlm(
            model="claude-acp/claude-opus-5"
        ).generate_content_async(make_request(), stream=True)
    ]
    partial_text = "".join(
        part.text
        for response in responses
        if response.partial and response.content
        for part in response.content.parts
        if part.text
    )
    final_text = "".join(
        part.text
        for part in responses[-1].content.parts
        if part.text
    )

    assert partial_text == expected
    assert final_text == expected
    assert any(
        response.activity and response.activity.kind == "reasoning"
        for response in responses
    )
    if not show_thoughts:
        serialized = "".join(response.model_dump_json() for response in responses)
        assert "first thought" not in serialized
        assert "second thought" not in serialized
    span_blob = span_text_blob(otel_span_capture.get_finished_spans())
    assert "first thought" not in span_blob
    assert "second thought" not in span_blob
    assert client.callback is None


@pytest.mark.parametrize(
    ("show_thoughts", "expected"),
    [
        (True, "fallback thoughtfallback answer"),
        (False, "fallback answer"),
    ],
)
@pytest.mark.asyncio
async def test_fallback_stream_uses_the_same_thought_visibility_gate(
    monkeypatch,
    show_thoughts,
    expected,
):
    class Client:
        callback = None

        def set_update_callback(self, callback):
            self.callback = callback

        async def query_stream(self, prompt):
            self.callback({
                "sessionUpdate": "agent_thought_chunk",
                "content": {"type": "text", "text": "fallback thought"},
            })
            self.callback(_acp_message_chunk("fallback answer"))
            yield "fallback answer"

    client = Client()

    class Pool:
        def acquire(self, session_id=None):
            @asynccontextmanager
            async def acquired():
                yield client, "fallback-sid"

            return acquired()

    monkeypatch.setenv("SHOW_THOUGHTS", str(show_thoughts).lower())
    monkeypatch.setattr(
        ACPLlm,
        "_get_pool_for",
        classmethod(lambda cls, *args, **kwargs: Pool()),
    )
    llm = ACPLlm(model="claude-acp/claude-opus-5")
    responses = [
        response
        async for response in llm._query_fallback(
            "prompt",
            "gemini-acp/test",
            True,
            settings_snapshot=llm._settings_snapshot,
        )
    ]
    partial_text = "".join(
        part.text
        for response in responses
        if response.partial and response.content
        for part in response.content.parts
        if part.text
    )
    final_text = "".join(
        part.text
        for part in responses[-1].content.parts
        if part.text
    )

    assert partial_text == expected
    assert final_text == expected
    assert client.callback is None


@pytest.mark.asyncio
async def test_native_tool_capture_never_filters_later_acp_text(monkeypatch):
    class Tool:
        name = "lookup"

        def get_llm_declaration(self):
            return {
                "name": self.name,
                "description": "lookup",
                "parameters": {"type": "object", "properties": {}},
            }

    class Bridge:
        captured = False

        async def ensure_started(self):
            return None

        def find_session_id(self, completed_results):
            return None

        def begin_capture(self, token):
            self.captured = False

        def prime_results(self, token, results):
            return None

        def has_captured_calls(self, token):
            return self.captured

        def finish_capture(self, token):
            return [
                acp_module.ACPToolCall(
                    id="call-1",
                    name="lookup",
                    arguments={"q": "value"},
                )
            ]

        def abort_capture(self, token):
            return None

    bridge = Bridge()

    class Client:
        callback = None
        _soulbot_mcp_token = "bridge-token"

        def set_update_callback(self, callback):
            self.callback = callback

        async def query_stream(self, prompt):
            self.callback({
                "sessionUpdate": "agent_thought_chunk",
                "content": {"type": "text", "text": "hidden bridge thought\n"},
            })
            self.callback(_acp_message_chunk("before tool\n"))
            yield "before tool\n"
            bridge.captured = True
            self.callback(_acp_message_chunk("after tool\n"))
            yield "after tool\n"

    client = Client()

    class Pool:
        _config = FakeACPConfig()

        def acquire(self, session_id=None):
            @asynccontextmanager
            async def acquired():
                yield client, "sid"

            return acquired()

    async def ignore_system_prompt(*args, **kwargs):
        return None

    pool = Pool()
    monkeypatch.setenv("SHOW_THOUGHTS", "false")
    monkeypatch.setattr(acp_module, "get_acp_tool_bridge", lambda: bridge)
    monkeypatch.setattr(acp_module, "normalize_acp_tool_specs", lambda *args: ())
    monkeypatch.setattr(acp_module, "_ensure_claude_system_prompt", ignore_system_prompt)
    monkeypatch.setattr(
        ACPLlm,
        "_get_claude_pool",
        classmethod(lambda cls, **kwargs: pool),
    )
    monkeypatch.setattr(
        ACPLlm,
        "_get_config",
        lambda self, **kwargs: FakeACPConfig(),
    )
    monkeypatch.setattr(ACPLlm, "_provider_session_store", None)
    request = make_request()
    request.tools_dict["lookup"] = Tool()

    responses = [
        response
        async for response in _llm().generate_content_async(request, stream=True)
    ]
    visible_text = "".join(
        part.text
        for response in responses
        if response.partial and response.content
        for part in response.content.parts
        if part.text
    )

    assert visible_text == "before tool\nafter tool\n"
    assert "hidden bridge thought" not in "".join(
        response.model_dump_json() for response in responses
    )
    assert responses[-1].content.parts[0].function_call.name == "lookup"
    assert client.callback is None


@pytest.mark.asyncio
async def test_trusted_system_instruction_never_loses_role_through_fallback(
    acp_env, monkeypatch
):
    monkeypatch.setattr(FakeACPConfig, "enable_fallback", True)
    monkeypatch.setitem(acp_module.FALLBACK_MAP, "claude", "gemini-acp/test")
    exc = ACPPoolAcquireTimeoutError(1, stats={})
    pool = acp_env(exc, fail_times=99)
    _fail_before_prompt_acquire(pool, exc)
    fallback_calls = 0

    async def fake_fallback(self, prompt, fallback_model, stream):
        nonlocal fallback_calls
        fallback_calls += 1
        if False:
            yield None

    monkeypatch.setattr(ACPLlm, "_query_fallback", fake_fallback)
    request = make_request()
    request.system_instruction = "This must remain a trusted system instruction"

    failure = errors(await collect(_llm(), request))[-1]

    assert failure.error_code == "ACP_POOL_ACQUIRE_TIMEOUT"
    assert pool.client.calls == 0
    assert fallback_calls == 0


@pytest.mark.asyncio
async def test_claude_never_serializes_old_roles_into_current_user_prompt(
    acp_env, monkeypatch
):
    from soulbot.events.event import Content, Part

    pool = acp_env(RuntimeError("unused"), fail_times=0)
    monkeypatch.setattr(ACPLlm, "_provider_session_store", None)
    request = make_request()
    request.system_instruction = "Trusted host policy"
    request.contents = [
        Content(role="user", parts=[Part(text="old user text")]),
        Content(role="model", parts=[Part(text="old assistant text")]),
        Content(role="user", parts=[Part(text="current real user text")]),
    ]

    await collect(_llm(), request)

    assert pool.client.prompts == ["User: current real user text"]


@pytest.mark.asyncio
async def test_request_agent_identity_scopes_provider_sessions(acp_env):
    store = FakeSessionStore({
        ("agent-a:u1", "claude"): "sid-a",
        ("agent-b:u1", "claude"): "sid-b",
    })
    pool = acp_env(RuntimeError("unused"), fail_times=0, store=store)
    llm = _llm()

    request_a = make_request(user_id="u1")
    request_a.metadata["agent_name"] = "agent-a"
    request_b = make_request(user_id="u1")
    request_b.metadata["agent_name"] = "agent-b"

    await collect(llm, request_a)
    await collect(llm, request_b)

    assert pool.requested_sids == ["sid-a", "sid-b"]
    assert "_crashed" not in llm.__dict__
    assert "_progress_chars" not in llm.__dict__


@pytest.mark.asyncio
async def test_soulbot_sessions_never_share_provider_session_mapping(acp_env):
    scope_a = _provider_session_owner("agent-a", "u1", "soulbot-session-a")
    scope_b = _provider_session_owner("agent-a", "u1", "soulbot-session-b")
    assert scope_a is not None
    assert scope_b is not None
    assert scope_a != scope_b
    assert "u1" not in scope_a
    assert "soulbot-session-a" not in scope_a

    store = FakeSessionStore({
        (scope_a, "claude"): "provider-session-a",
        (scope_b, "claude"): "provider-session-b",
    })
    pool = acp_env(RuntimeError("unused"), fail_times=0, store=store)
    llm = _llm()

    request_a = make_request(user_id="u1")
    request_a.metadata.update({
        "agent_name": "agent-a",
        "session_id": "soulbot-session-a",
    })
    request_b = make_request(user_id="u1")
    request_b.metadata.update({
        "agent_name": "agent-a",
        "session_id": "soulbot-session-b",
    })

    await collect(llm, request_a)
    await collect(llm, request_b)

    assert pool.requested_sids == ["provider-session-a", "provider-session-b"]


@pytest.mark.asyncio
async def test_conversation_scope_ignores_ambiguous_agent_user_mapping(acp_env):
    store = FakeSessionStore({
        ("agent-a:u1", "claude"): "provider-session-from-another-chat",
    })
    pool = acp_env(RuntimeError("unused"), fail_times=0, store=store)
    request = make_request(user_id="u1")
    request.metadata.update({
        "agent_name": "agent-a",
        "session_id": "soulbot-session-new",
    })

    await collect(_llm(), request)

    scoped_owner = _provider_session_owner(
        "agent-a",
        "u1",
        "soulbot-session-new",
    )
    assert scoped_owner is not None
    assert pool.requested_sids == [None]
    assert store.data[(scoped_owner, "claude")] == pool.sid


@pytest.mark.asyncio
async def test_distinct_soulbot_sessions_expand_real_pool_concurrently(monkeypatch):
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    second_completed = asyncio.Event()

    class Client:
        instances: list["Client"] = []

        def __init__(self, config):
            self.config = config
            self.index = len(type(self).instances) + 1
            self.session_id = None
            self.connected = False
            self.pool_reusable = True
            type(self).instances.append(self)

        @property
        def is_connected(self):
            return self.connected

        @property
        def is_pool_reusable(self):
            return self.pool_reusable

        async def connect(self):
            self.connected = True
            self.session_id = f"provider-session-{self.index}"

        async def disconnect(self):
            self.connected = False

        async def ping(self):
            return self.connected

        async def resume(self, session_id):
            self.session_id = session_id
            return True

        async def query(self, prompt):
            if self.index == 1:
                first_started.set()
                await release_first.wait()
                return "first complete"
            second_completed.set()
            return "second complete"

    config = ACPConfig(
        provider="claude",
        pool_size=2,
        pool_max_connections=2,
        pool_acquire_timeout=0.2,
        pool_keepalive_interval=0,
    )
    pool = ACPConnectionPool(config, Client)
    store = FakeSessionStore()
    monkeypatch.setattr(ACPLlm, "_get_pool", lambda self, **kwargs: pool)
    monkeypatch.setattr(
        ACPLlm,
        "_get_claude_pool",
        classmethod(lambda cls, **kwargs: pool),
    )
    monkeypatch.setattr(ACPLlm, "_get_config", lambda self, **kwargs: config)
    monkeypatch.setattr(ACPLlm, "_provider_session_store", store)
    llm = _llm()

    def request(session_id):
        value = make_request(user_id="u1")
        value.metadata.update({
            "agent_name": "agent-a",
            "session_id": session_id,
        })
        return value

    first = asyncio.create_task(collect(llm, request("soulbot-session-a")))
    try:
        await asyncio.wait_for(first_started.wait(), timeout=1)
        second = asyncio.create_task(collect(llm, request("soulbot-session-b")))
        await asyncio.wait_for(second_completed.wait(), timeout=1)
        await second
    finally:
        release_first.set()
        await first
        await pool.close_all()

    assert len(Client.instances) == 2
    assert pool.get_stats()["peak_total_open"] == 2


@pytest.mark.asyncio
async def test_early_stream_close_closes_query_before_releasing_pool(monkeypatch):
    lifecycle = []

    class Client:
        async def query_stream(self, prompt):
            try:
                yield "first"
                await asyncio.Event().wait()
            finally:
                lifecycle.append("stream_closed")

    class Pool:
        _config = FakeACPConfig()

        def acquire(self, session_id=None):
            @asynccontextmanager
            async def acquired():
                try:
                    yield Client(), "sid"
                finally:
                    lifecycle.append("pool_released")

            return acquired()

    pool = Pool()
    monkeypatch.setattr(ACPLlm, "_get_pool", lambda self, **kwargs: pool)
    monkeypatch.setattr(
        ACPLlm,
        "_get_claude_pool",
        classmethod(lambda cls, **kwargs: pool),
    )
    monkeypatch.setattr(
        ACPLlm,
        "_get_config",
        lambda self, **kwargs: FakeACPConfig(),
    )
    monkeypatch.setattr(ACPLlm, "_provider_session_store", None)
    stream = _llm().generate_content_async(make_request(), stream=True)

    first = await anext(stream)
    assert first.partial is True
    await stream.aclose()

    assert lifecycle == ["stream_closed", "pool_released"]


@pytest.mark.asyncio
async def test_fatal_subprocess_exit_is_terminal_private_zero_progress_crash(
    acp_env,
    otel_span_capture,
    caplog,
):
    caplog.set_level(logging.DEBUG, logger="soulbot.models.acp_llm")
    failure_secret = f"{SECRET}-fatal"
    pool = acp_env(
        RPCError(
            code=-32603,
            message="Internal error",
            method="session/prompt",
            data={
                "details": (
                    "Codex process exited with code 137; "
                    f"diagnostic={failure_secret}"
                )
            },
            stderr_tail=[failure_secret],
            session_id=failure_secret,
        ),
        fail_times=99,
    )

    failure = errors(await collect(_llm()))[-1]

    assert pool.client.calls == 1
    assert failure.error_code == "ACP_CRASH"
    assert failure.crash_zero_progress is True
    assert failure.error_details == {}
    assert failure_secret not in (failure.error_message or "")
    assert failure_secret not in caplog.text
    assert failure_secret not in span_text_blob(
        otel_span_capture.get_finished_spans()
    )


@pytest.mark.asyncio
async def test_partial_stream_disconnect_emits_prefix_once_then_terminal_error(
    monkeypatch,
    otel_span_capture,
    caplog,
):
    caplog.set_level(logging.DEBUG, logger="soulbot.models.acp_llm")
    prefix = "visible-prefix"
    failure_secret = f"{SECRET}-partial"
    lifecycle: list[str] = []

    class Client:
        calls = 0

        async def query_stream(self, prompt):
            self.calls += 1
            try:
                yield prefix
                raise ACPPartialResponseError(
                    ConnectionError(failure_secret),
                    partial_output=prefix + failure_secret,
                )
            finally:
                lifecycle.append("stream_closed")

    client = Client()

    class Pool:
        _config = FakeACPConfig()

        def acquire(self, session_id=None):
            @asynccontextmanager
            async def acquired():
                try:
                    yield client, "sid-partial"
                finally:
                    lifecycle.append("pool_released")

            return acquired()

    pool = Pool()
    monkeypatch.setattr(ACPLlm, "_get_pool", lambda self, **kwargs: pool)
    monkeypatch.setattr(
        ACPLlm,
        "_get_claude_pool",
        classmethod(lambda cls, **kwargs: pool),
    )
    monkeypatch.setattr(
        ACPLlm,
        "_get_config",
        lambda self, **kwargs: FakeACPConfig(),
    )
    monkeypatch.setattr(ACPLlm, "_provider_session_store", None)

    responses = [
        response
        async for response in _llm().generate_content_async(
            make_request(), stream=True
        )
    ]
    partial_text = "".join(
        part.text
        for response in responses
        if response.partial and response.content
        for part in response.content.parts
        if part.text
    )
    failure = errors(responses)[-1]

    assert client.calls == 1
    assert partial_text == prefix
    assert failure.error_code == "ACP_PARTIAL_RESPONSE"
    assert failure.error_details["partial_output_chars"] == len(
        prefix + failure_secret
    )
    assert lifecycle == ["stream_closed", "pool_released"]
    assert failure_secret not in (failure.error_message or "")
    assert failure_secret not in caplog.text
    assert failure_secret not in span_text_blob(
        otel_span_capture.get_finished_spans()
    )


@pytest.mark.asyncio
async def test_resume_failure_replaces_scoped_session_without_raw_ids(
    acp_env,
    otel_span_capture,
    caplog,
):
    old_sid = f"old-{SECRET}"
    new_sid = f"new-{SECRET}"
    scoped_owner = _provider_session_owner("agent-a", "u1", "soulbot-session-a")
    assert scoped_owner is not None
    store = FakeSessionStore({(scoped_owner, "claude"): old_sid})
    pool = acp_env(
        RuntimeError("unused"),
        fail_times=0,
        store=store,
        sid=new_sid,
    )
    caplog.set_level(logging.INFO, logger="soulbot.models.acp_llm")
    request = make_request(user_id="u1")
    request.metadata["agent_name"] = "agent-a"
    request.metadata["session_id"] = "soulbot-session-a"

    responses = await collect(_llm(), request)

    assert not errors(responses)
    assert pool.requested_sids == [old_sid]
    assert store.set_calls == [(scoped_owner, "claude", new_sid)]
    assert store.data[(scoped_owner, "claude")] == new_sid
    assert old_sid not in caplog.text
    assert new_sid not in caplog.text
    spans = otel_span_capture.get_finished_spans()
    span_blob = span_text_blob(spans)
    assert old_sid not in span_blob
    assert new_sid not in span_blob
    assert any(
        event.name == "acp.session.rotated"
        for span in spans
        for event in span.events
    )


@pytest.mark.asyncio
async def test_codex_text_tool_call_preserves_args_and_enforces_tool_timeout(
    monkeypatch,
):
    from soulbot.agents import LlmAgent, RunConfig
    from soulbot.models.registry import ModelRegistry
    from soulbot.runners import Runner
    from soulbot.sessions import InMemorySessionService

    class Client:
        def __init__(self):
            self.responses = [
                (
                    '{"function_call":{"name":"slow_lookup",'
                    '"args":{"key":"from-codex"}}}'
                ),
                "timeout handled",
            ]
            self.prompts: list[str] = []

        async def query(self, prompt):
            self.prompts.append(prompt)
            return self.responses.pop(0)

    client = Client()

    class Pool:
        _config = FakeACPConfig()

        def acquire(self, session_id=None):
            @asynccontextmanager
            async def acquired():
                yield client, "sid-codex-tool-timeout"

            return acquired()

    monkeypatch.setattr(ACPLlm, "_get_pool", lambda self, **kwargs: Pool())
    monkeypatch.setattr(
        ACPLlm,
        "_get_config",
        lambda self, **kwargs: FakeACPConfig(),
    )
    monkeypatch.setattr(ACPLlm, "_provider_session_store", None)
    codex_llm = ACPLlm(model="codex-acp/fault-tool-timeout")
    monkeypatch.setattr(
        ModelRegistry,
        "resolve",
        classmethod(lambda cls, model_name: codex_llm),
    )

    received_args: list[str] = []
    cancelled = asyncio.Event()

    async def slow_lookup(key: str) -> str:
        """Look up a key slowly."""
        received_args.append(key)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    runner = Runner(
        agent=LlmAgent(
            name="codex_timeout",
            model="codex-acp/fault-tool-timeout",
            instruction="Use the available tool.",
            tools=[slow_lookup],
        ),
        app_name="acp_fault_test",
        session_service=InMemorySessionService(),
    )
    events = [
        event
        async for event in runner.run(
            user_id="u1",
            session_id="s1",
            message="Look up the requested key.",
            run_config=RunConfig(tool_timeout=0.01),
        )
    ]
    tool_responses = [
        response.response
        for event in events
        for response in event.get_function_responses()
    ]

    assert received_args == ["from-codex"]
    assert cancelled.is_set()
    assert len(client.prompts) == 2
    assert len(tool_responses) == 1
    assert "timed out" in tool_responses[0]["error"]
    assert tool_responses[0]["outcome_unknown"] is True
    assert any(
        event.is_final_response()
        and event.content
        and any(part.text == "timeout handled" for part in event.content.parts)
        for event in events
    )


def test_pool_diagnostics_are_allowlisted(monkeypatch):
    class Config:
        timeout_connect = 30
        timeout_prompt = 21600
        timeout_stream = 1800
        max_retries = 3
        extra_env = {"TOKEN": SECRET}

    class Pool:
        _config = Config()

        def get_stats(self):
            return {
                "max_pool_size": 5,
                "active": 1,
                "created_total": 4,
                "session_id": SECRET,
                "extra_env": {"TOKEN": SECRET},
                "policy": {
                    "pool_max_connections": 8,
                    "pool_acquire_timeout": 30,
                    "pool_cross_session_reuse": False,
                    "credential": SECRET,
                },
            }

    monkeypatch.setattr(
        ACPLlm,
        "_pools",
        {"123456:claude:claude-acp/sonnet": Pool()},
    )

    diagnostics = ACPLlm.get_pool_diagnostics()
    blob = str(diagnostics)

    assert diagnostics[0]["policy"]["pool_size"] == 5
    assert diagnostics[0]["policy"]["pool_max_connections"] == 8
    assert diagnostics[0]["policy"]["timeout_prompt"] == 21600
    assert "123456" not in blob
    assert "session_id" not in blob
    assert "extra_env" not in blob
    assert "credential" not in blob
    assert SECRET not in blob


@pytest.mark.asyncio
async def test_close_current_loop_pools_preserves_foreign_loop(monkeypatch):
    class Pool:
        def __init__(self):
            self.close_calls = 0

        async def close_all(self):
            self.close_calls += 1

    current_loop = asyncio.get_running_loop()
    foreign_loop = asyncio.new_event_loop()
    current = Pool()
    foreign = Pool()
    current_key = f"{id(current_loop)}:claude:claude-acp/current"
    foreign_key = f"{id(foreign_loop)}:claude:claude-acp/foreign"
    monkeypatch.setattr(
        ACPLlm,
        "_pools",
        {current_key: current, foreign_key: foreign},
    )
    monkeypatch.setattr(
        ACPLlm,
        "_pool_loops",
        {current_key: current_loop, foreign_key: foreign_loop},
    )

    try:
        await ACPLlm.close_current_loop_pools()
    finally:
        foreign_loop.close()

    assert current.close_calls == 1
    assert foreign.close_calls == 0
    assert list(ACPLlm._pools) == [foreign_key]


@pytest.mark.asyncio
async def test_pool_close_survives_repeated_cancellation():
    class Pool:
        def __init__(self):
            self.started = asyncio.Event()
            self.release = asyncio.Event()
            self.cancelled = asyncio.Event()
            self.closed = asyncio.Event()

        async def close_all(self):
            self.started.set()
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
            self.closed.set()

    pool = Pool()
    closing = asyncio.create_task(
        ACPLlm._close_detached_pools([("current:claude:test", pool)])
    )
    await pool.started.wait()

    closing.cancel()
    await asyncio.sleep(0)
    closing.cancel()
    await asyncio.sleep(0)

    assert not pool.cancelled.is_set()
    pool.release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(closing, timeout=0.5)
    assert pool.closed.is_set()


@pytest.mark.asyncio
async def test_pool_close_failure_does_not_block_other_pools_or_leak_details(
    caplog,
):
    close_secret = f"{SECRET}-close"

    class Pool:
        def __init__(self, failure: Exception | None = None):
            self.failure = failure
            self.close_calls = 0

        async def close_all(self):
            self.close_calls += 1
            if self.failure is not None:
                raise self.failure

    failed = Pool(RuntimeError(close_secret))
    healthy = Pool()
    caplog.set_level(logging.WARNING, logger="soulbot.models.acp_llm")

    await ACPLlm._close_detached_pools(
        [
            (f"current:codex:{close_secret}", failed),
            ("current:claude:healthy", healthy),
        ]
    )

    assert failed.close_calls == 1
    assert healthy.close_calls == 1
    assert "ACP pool close failed" in caplog.text
    assert "RuntimeError" in caplog.text
    assert close_secret not in caplog.text
