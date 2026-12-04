"""Tests for input validation and self-healing."""

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from soulbot.server.self_healing import run_with_self_healing
from soulbot.server.api_server import (
    MAX_API_ID_CHARS,
    MAX_API_MESSAGE_BYTES,
    RunAgentRequest,
    _enqueue_session_stream_event,
    _extract_message,
    _matches_session_stream,
)


class TestInputLength:
    """Exercise the API's real message extraction boundary."""

    @staticmethod
    def _request(parts) -> RunAgentRequest:
        return RunAgentRequest(
            app_name="agent",
            user_id="user",
            session_id="session",
            new_message={"role": "user", "parts": parts},
        )

    def test_extracts_and_joins_text_parts(self):
        request = self._request([{"text": "hello"}, {"text": "world"}])

        assert _extract_message(request) == "hello world"

    @pytest.mark.parametrize(
        ("parts", "message"),
        [
            ("not-a-list", "must be a list"),
            (["not-an-object"], "must be an object"),
            ([{"text": 42}], "must be a string"),
        ],
    )
    def test_rejects_malformed_parts(self, parts, message):
        with pytest.raises(HTTPException, match=message) as exc_info:
            _extract_message(self._request(parts))

        assert exc_info.value.status_code == 422

    def test_rejects_too_many_parts(self):
        with pytest.raises(HTTPException, match="part limit") as exc_info:
            _extract_message(self._request([{"text": "x"}] * 101))

        assert exc_info.value.status_code == 413

    def test_enforces_utf8_byte_limit(self):
        exact = self._request([{"text": "x" * MAX_API_MESSAGE_BYTES}])
        oversized_unicode = self._request([{"text": "界" * 33_334}])

        assert len(_extract_message(exact).encode("utf-8")) == MAX_API_MESSAGE_BYTES
        with pytest.raises(HTTPException, match="byte limit") as exc_info:
            _extract_message(oversized_unicode)
        assert exc_info.value.status_code == 413

    def test_empty_message_is_supported(self):
        request = RunAgentRequest(app_name="agent", user_id="user", session_id="session")

        assert _extract_message(request) == ""

    @pytest.mark.parametrize("field", ["user_id", "session_id"])
    def test_rejects_oversized_identifiers(self, field):
        values = {
            "app_name": "agent",
            "user_id": "user",
            "session_id": "session",
        }
        values[field] = "x" * (MAX_API_ID_CHARS + 1)

        with pytest.raises(ValidationError):
            RunAgentRequest(**values)


def test_session_stream_queue_drops_oldest_with_bounded_memory():
    import asyncio

    queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=2)
    dropped = _enqueue_session_stream_event(queue, {"text": "one"}, 0)
    dropped = _enqueue_session_stream_event(queue, {"text": "two"}, dropped)
    dropped = _enqueue_session_stream_event(queue, {"text": "three"}, dropped)

    assert dropped == 1
    assert queue.qsize() == 2
    assert queue.get_nowait() == {"text": "two"}
    assert queue.get_nowait() == {"text": "three", "dropped_events": 1}


def test_session_stream_match_uses_complete_session_identity():
    event = {
        "app_name": "cli",
        "user_id": "alice",
        "session_id": "shared",
        "session_owner": "greeter",
    }

    assert _matches_session_stream(
        event,
        app_name="cli",
        user_id="alice",
        session_id="shared",
    )
    assert not _matches_session_stream(
        event,
        app_name="cli",
        user_id="bob",
        session_id="shared",
    )
    switched_agent_event = {**event, "session_owner": "echo"}
    assert _matches_session_stream(
        switched_agent_event,
        app_name="cli",
        user_id="alice",
        session_id="shared",
    )
    assert not _matches_session_stream(
        "malformed",
        app_name="cli",
        user_id="alice",
        session_id="shared",
    )


class TestSelfHealing:
    @pytest.mark.parametrize("max_restarts", [0, -1, True, 1.5, "3"])
    def test_rejects_invalid_restart_count(self, max_restarts):
        with pytest.raises(ValueError, match="positive integer"):
            run_with_self_healing(
                lambda: None,
                max_restarts=max_restarts,
                cooldown=0,
            )

    @pytest.mark.parametrize(
        "cooldown",
        [-1, True, "1", float("nan"), float("inf"), float("-inf")],
    )
    def test_rejects_invalid_cooldown(self, cooldown):
        with pytest.raises(ValueError, match="finite non-negative"):
            run_with_self_healing(
                lambda: None,
                max_restarts=1,
                cooldown=cooldown,
            )

    def test_rejects_non_callable_entry_point(self):
        with pytest.raises(TypeError, match="callable"):
            run_with_self_healing(None)

    def test_normal_exit(self):
        calls = []

        def good():
            calls.append(1)

        run_with_self_healing(good, max_restarts=3, cooldown=0)
        assert len(calls) == 1

    def test_keyboard_interrupt_exits(self):
        calls = []

        def interrupted():
            calls.append(1)
            raise KeyboardInterrupt()

        run_with_self_healing(interrupted, max_restarts=3, cooldown=0)
        assert len(calls) == 1

    def test_crash_and_recover(self):
        calls = []

        def crash_once():
            calls.append(1)
            if len(calls) < 2:
                raise RuntimeError("crash")

        run_with_self_healing(crash_once, max_restarts=3, cooldown=0)
        assert len(calls) == 2

    def test_max_restarts_exit(self):
        calls = []

        def always_crash():
            calls.append(1)
            raise RuntimeError("boom")

        with pytest.raises(SystemExit) as exc_info:
            run_with_self_healing(always_crash, max_restarts=3, cooldown=0)
        assert exc_info.value.code == 1
        assert len(calls) == 3
