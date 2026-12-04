"""Tests for cross-event-loop one-time initialization."""

from __future__ import annotations

import asyncio

import pytest

from soulbot._async_once import CrossLoopAsyncOnce


async def test_cancelled_waiter_does_not_cancel_shared_initialization():
    once = CrossLoopAsyncOnce()
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def initialize() -> None:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()

    owner = asyncio.create_task(once.run(initialize))
    await started.wait()
    waiter = asyncio.create_task(once.run(initialize))
    await asyncio.sleep(0)

    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    release.set()
    await owner
    await once.run(initialize)

    assert calls == 1


async def test_failed_initialization_can_be_retried():
    once = CrossLoopAsyncOnce()
    calls = 0

    async def initialize() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("controlled failure")

    with pytest.raises(RuntimeError, match="controlled failure"):
        await once.run(initialize)
    await once.run(initialize)

    assert calls == 2
