"""Deterministic ownership checks for synthetic MCP streams, not warning filters."""
from __future__ import annotations

import asyncio

import anyio
from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream
import httpx
from mcp.server import streamable_http
import pytest
from starlette.requests import Request

from soulbot.models.acp_tool_bridge import ACPToolBridge, normalize_acp_tool_specs


class StreamOwnership:
    def __init__(self):
        self.created = []

    def assert_closed(self):
        opened = [type(stream).__name__ for stream in self.created if not stream._closed]
        assert not opened, f"Unclosed owned streams: {opened}"


@pytest.fixture
def ownership(monkeypatch):
    tracker = StreamOwnership()
    for cls in (MemoryObjectSendStream, MemoryObjectReceiveStream):
        original = cls.__post_init__

        def record(self, _original=original):
            _original(self)
            tracker.created.append(self)

        monkeypatch.setattr(cls, "__post_init__", record)
    try:
        yield tracker
        tracker.assert_closed()
    finally:
        # A failed ownership assertion stays failed; release only the test's synthetic handles.
        for stream in tracker.created:
            if not stream._closed:
                stream.close()


def test_ownership_detector_rejects_an_unclosed_stream(ownership):
    send, receive = anyio.create_memory_object_stream(1)
    with pytest.raises(AssertionError, match="Unclosed owned streams"):
        ownership.assert_closed()
    send.close()
    with pytest.raises(AssertionError, match="MemoryObjectReceiveStream"):
        ownership.assert_closed()
    receive.close()
    ownership.assert_closed()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["return", "error", "cancel"])
async def test_sdk_sse_response_always_closes_both_channel_ends(monkeypatch, ownership, outcome):
    class Response:
        def __init__(self, content, **kwargs):
            self.content = content

        async def __call__(self, scope, receive, send):
            if outcome == "error":
                raise RuntimeError("synthetic response failure")
            if outcome == "cancel":
                raise asyncio.CancelledError()

    monkeypatch.setattr(streamable_http, "EventSourceResponse", Response)
    transport = streamable_http.StreamableHTTPServerTransport(None, is_json_response_enabled=True)
    writer, reader = anyio.create_memory_object_stream(1)
    async with writer, reader:
        transport._read_stream_writer = writer
        scope = dict(type="http", method="GET", path="/mcp", headers=[(b"accept", b"text/event-stream")])
        request = Request(scope)
        if outcome == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await transport._handle_get_request(request, None)
        else:
            await transport._handle_get_request(request, None)
    ownership.assert_closed()


class Client:
    session_id = "synthetic-session"


def registration(bridge):
    client = Client()
    specs = normalize_acp_tool_specs([{
        "type": "function", "function": {
            "name": "lookup_code", "description": "Synthetic local result",
            "parameters": {"type": "object", "properties": {"value": {"type": "integer"}}, "required": ["value"]},
        },
    }])
    return client, bridge.register_client(specs, client)


def headers(token, accept="text/event-stream"):
    return {"Authorization": "Bearer " + token, "Accept": accept, "MCP-Protocol-Version": "2025-06-18"}


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["disconnect", "cancel-consumer", "shutdown"])
async def test_real_loopback_sse_cleanup(mode, ownership):
    bridge = ACPToolBridge()
    client, token = registration(bridge)
    thread = None
    try:
        url = await bridge.ensure_started()
        thread = bridge._thread
        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as http:
            if mode == "cancel-consumer":
                opened = asyncio.Event()

                async def consume():
                    async with http.stream("GET", url, headers=headers(token)) as response:
                        assert response.status_code == 200
                        opened.set()
                        await asyncio.Event().wait()

                task = asyncio.create_task(consume())
                try:
                    await asyncio.wait_for(opened.wait(), 5)
                finally:
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
            else:
                stopping = None
                async with http.stream("GET", url, headers=headers(token)) as response:
                    assert response.status_code == 200
                    assert response.headers["content-type"].startswith("text/event-stream")
                    if mode == "shutdown":
                        # Graceful shutdown waits for connected SSE clients; disconnect
                        # the client after shutdown starts, before awaiting the join.
                        server = bridge._server
                        stopping = asyncio.create_task(asyncio.to_thread(bridge.shutdown))
                        async with asyncio.timeout(5):
                            while not server.should_exit:
                                await asyncio.sleep(0.01)
                if stopping is not None:
                    await stopping
    finally:
        await asyncio.to_thread(bridge.shutdown)
    assert client.session_id == "synthetic-session"
    assert thread is not None and not thread.is_alive()
    assert bridge._thread is None
    ownership.assert_closed()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["initialize", "tools-call", "unauthorized", "unacceptable"])
async def test_post_and_rejection_paths_preserve_contracts(kind, ownership):
    bridge = ACPToolBridge()
    client, token = registration(bridge)
    try:
        url = await bridge.ensure_started()
        thread = bridge._thread
        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as http:
            if kind == "unauthorized":
                response = await http.get(url, headers=headers("synthetic-unregistered"))
                assert response.status_code == 401
            elif kind == "unacceptable":
                response = await http.get(url, headers=headers(token, "application/json"))
                assert response.status_code == 406
            else:
                bridge.begin_capture(token)
                if kind == "initialize":
                    payload = dict(jsonrpc="2.0", id=1, method="initialize", params=dict(
                        protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "synthetic", "version": "1"}))
                else:
                    payload = dict(jsonrpc="2.0", id=1, method="tools/call", params={"name": "lookup_code", "arguments": {"value": 3}})
                response = await http.post(url, headers=headers(token, "application/json, text/event-stream"), json=payload)
                assert response.status_code == 200
                body = response.json()
                assert body["id"] == 1 and "result" in body and "error" not in body
                calls = bridge.finish_capture(token)
                if kind == "tools-call":
                    assert len(calls) == 1 and calls[0].name == "lookup_code" and calls[0].arguments == {"value": 3}
                else:
                    assert calls == [] and body["result"]["protocolVersion"] == "2025-06-18"
    finally:
        await asyncio.to_thread(bridge.shutdown)
    assert client.session_id == "synthetic-session"
    assert not thread.is_alive()
    ownership.assert_closed()


@pytest.mark.asyncio
async def test_bridge_restarts_without_reusing_old_registration_or_streams(ownership):
    bridge = ACPToolBridge()
    old_token = None
    for _ in range(2):
        client, token = registration(bridge)
        try:
            url = await bridge.ensure_started()
            thread = bridge._thread
            async with httpx.AsyncClient(timeout=5.0, trust_env=False) as http:
                if old_token is not None:
                    response = await http.get(url, headers=headers(old_token))
                    assert response.status_code == 401
                async with http.stream("GET", url, headers=headers(token)) as response:
                    assert response.status_code == 200
        finally:
            await asyncio.to_thread(bridge.shutdown)
        assert client.session_id == "synthetic-session" and not thread.is_alive()
        ownership.assert_closed()
        old_token = token
