"""Shutdown must not lose or replace an owned server that remains alive."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from soulbot.models.acp_tool_bridge import ACPToolBridge, normalize_acp_tool_specs


def test_incomplete_shutdown_keeps_owner_and_prevents_parallel_start():
    bridge = ACPToolBridge()

    class Thread:
        alive = True
        joins = []

        def is_alive(self):
            return self.alive

        def join(self, timeout):
            self.joins.append(timeout)

    thread = Thread()
    server = SimpleNamespace(should_exit=False)
    bridge._thread = thread
    bridge._server = server
    bridge._url = 'http://127.0.0.1:1/mcp'
    with pytest.raises(RuntimeError, match='shutdown is incomplete'):
        bridge.shutdown()
    assert server.should_exit is True
    assert bridge._stopping is True and bridge._thread is thread and bridge._server is server
    with pytest.raises(RuntimeError, match='shutdown is incomplete'):
        bridge._ensure_started_sync()
    assert thread.joins == [5.0]
    thread.alive = False
    bridge.shutdown()
    assert bridge._thread is None and bridge._server is None and bridge._url is None
    assert bridge._stopping is False
    bridge.shutdown()


@pytest.mark.asyncio
async def test_held_sse_shutdown_closes_owned_thread_before_returning():
    bridge = ACPToolBridge()
    client = SimpleNamespace(session_id='synthetic-session')
    specs = normalize_acp_tool_specs([{'type': 'function', 'function': {
        'name': 'synthetic', 'description': 'synthetic', 'parameters': {'type': 'object', 'properties': {}}}}])
    token = bridge.register_client(specs, client)
    thread = None
    try:
        url = await bridge.ensure_started()
        thread = bridge._thread
        async with httpx.AsyncClient(timeout=10, trust_env=False) as http:
            async with http.stream('GET', url, headers={'Authorization': 'Bearer ' + token,
                  'Accept': 'text/event-stream', 'MCP-Protocol-Version': '2025-06-18'}) as response:
                assert response.status_code == 200
                await asyncio.to_thread(bridge.shutdown)
                assert not thread.is_alive()
                assert await response.aread() == b""
                assert bridge._thread is None and bridge._stopping is False
    finally:
        if thread is not None:
            await asyncio.to_thread(thread.join, 3)
        await asyncio.to_thread(bridge.shutdown)
    assert bridge._thread is None and bridge._server is None and bridge._url is None
    assert bridge._stopping is False
    bridge.shutdown()


@pytest.mark.asyncio
async def test_sse_shutdown_does_not_close_another_owned_stream():
    first, second = ACPToolBridge(), ACPToolBridge()
    client = SimpleNamespace(session_id='synthetic-session')
    try:
        first_url, second_url = await asyncio.gather(first.ensure_started(), second.ensure_started())
        async with httpx.AsyncClient(timeout=10, trust_env=False) as http:
            def stream(url, bridge):
                token = bridge.register_client((), client)
                return http.stream('GET', url, headers={'Authorization': 'Bearer ' + token,
                                   'Accept': 'text/event-stream', 'MCP-Protocol-Version': '2025-06-18'})

            async with stream(first_url, first) as own, stream(second_url, second) as peer:
                assert own.status_code == peer.status_code == 200
                peer_body = asyncio.create_task(peer.aread())
                try:
                    await asyncio.to_thread(first.shutdown)
                    assert await own.aread() == b''
                    # The SSE library polls global exit every half second. The
                    # other stream must survive that interval and end on its own shutdown.
                    done, _ = await asyncio.wait({peer_body}, timeout=0.75)
                    assert not done
                    assert second._thread.is_alive()
                    await asyncio.to_thread(second.shutdown)
                    assert await peer_body == b''
                finally:
                    peer_body.cancel()
                    await asyncio.gather(peer_body, return_exceptions=True)
    finally:
        await asyncio.gather(asyncio.to_thread(first.shutdown), asyncio.to_thread(second.shutdown))
