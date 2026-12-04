"""Tests for cancellation-safe synchronous callable execution."""

import asyncio
import gc
import logging
import threading

import pytest

from soulbot import _async_worker


async def test_completion_keyword_remains_an_application_argument():
    def work(*, completion_callback):
        return completion_callback

    assert await _async_worker.run_sync_callable(
        work, operation_name="compatibility", completion_callback="application-owned"
    ) == "application-owned"


async def test_cancel_before_worker_start_does_not_enter_callable(monkeypatch):
    gate = asyncio.Event()
    called = False

    async def delayed_to_thread(func, *args, **kwargs):
        await gate.wait()
        return func(*args, **kwargs)

    def target():
        nonlocal called
        called = True

    monkeypatch.setattr(_async_worker.asyncio, "to_thread", delayed_to_thread)
    task = asyncio.create_task(
        _async_worker.run_sync_callable(target, operation_name="test target")
    )
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    gate.set()
    await asyncio.sleep(0)

    assert called is False


async def test_cancelled_worker_closes_late_coroutine(recwarn, caplog):
    started = threading.Event()
    release = threading.Event()
    returned = threading.Event()

    async def late_result():
        return "unused"

    def target():
        started.set()
        release.wait(2)
        result = late_result()
        returned.set()
        return result

    caplog.set_level(logging.WARNING, logger="soulbot._async_worker")
    task = asyncio.create_task(
        _async_worker.run_sync_callable(target, operation_name="test target")
    )
    assert await asyncio.to_thread(started.wait, 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    release.set()
    assert await asyncio.to_thread(returned.wait, 2)
    await asyncio.sleep(0.05)
    gc.collect()

    assert "awaitable was not executed" in caplog.text
    assert not [
        warning
        for warning in recwarn
        if issubclass(warning.category, RuntimeWarning)
        and "was never awaited" in str(warning.message)
    ]


async def test_cancelled_worker_late_failure_is_observed_privately(caplog):
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    secret = "private-worker-message"

    def target():
        started.set()
        release.wait(2)
        finished.set()
        raise RuntimeError(secret)

    caplog.set_level(logging.WARNING, logger="soulbot._async_worker")
    task = asyncio.create_task(
        _async_worker.run_sync_callable(target, operation_name="test target")
    )
    assert await asyncio.to_thread(started.wait, 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    release.set()
    assert await asyncio.to_thread(finished.wait, 2)
    await asyncio.sleep(0.05)

    assert "later failed: RuntimeError" in caplog.text
    assert secret not in caplog.text
