"""Shared initialization ownership and shutdown use real, isolated SQLite stores."""
from contextlib import closing

import asyncio
import queue
import sqlite3
import threading

import pytest

from soulbot.runs import SessionRunManager, SQLiteRunStore


def paused_initialization(store, monkeypatch):
    original = store._initialize_sync
    entered, release = threading.Event(), threading.Event()

    def initialize():
        original()
        entered.set()
        assert release.wait(5), "Initialization barrier timed out"

    monkeypatch.setattr(store, "_initialize_sync", initialize)
    return entered, release


async def cleanup(manager, release, *tasks):
    release.set()
    await asyncio.gather(*tasks, return_exceptions=True)
    await manager.shutdown()
    # Baseline red cases can falsely acknowledge shutdown. Do not leak test DBs.
    if not manager.store._closed:
        await manager.store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_first", [False, True])
async def test_cancelling_one_start_waiter_does_not_cancel_initialization(
    tmp_path, monkeypatch, cancel_first,
):
    store = SQLiteRunStore(tmp_path / "runs.db")
    manager = SessionRunManager(store, enable_heartbeat=False)
    entered, release = paused_initialization(store, monkeypatch)
    first = asyncio.create_task(manager.start())
    second = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        second = asyncio.create_task(manager.start())
        await asyncio.sleep(0.02)
        cancelled, survivor = (first, second) if cancel_first else (second, first)
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        assert not manager._start_future.cancelled()
        release.set()
        await asyncio.wait_for(survivor, 5)
        assert manager._started
        assert not manager._lease_lost
    finally:
        await cleanup(manager, release, first, *([second] if second else []))


@pytest.mark.asyncio
@pytest.mark.parametrize("enable_heartbeat", [False, True])
async def test_shutdown_waits_for_initialization_and_closes_its_late_lease(
    tmp_path, monkeypatch, enable_heartbeat,
):
    path = tmp_path / "runs.db"
    store = SQLiteRunStore(path)
    manager = SessionRunManager(store, enable_heartbeat=enable_heartbeat)
    entered, release = paused_initialization(store, monkeypatch)
    starting = asyncio.create_task(manager.start())
    stopping = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        stopping = asyncio.create_task(manager.shutdown(timeout=2))
        await asyncio.sleep(0.04)
        assert not stopping.done()
        release.set()
        await asyncio.wait_for(stopping, 5)
        await asyncio.gather(starting, return_exceptions=True)
        assert manager._shutdown_complete
        assert store._closed
        assert manager._heartbeat_thread is None
        with closing(sqlite3.connect(path)) as connection, connection:
            row = connection.execute(
                "SELECT stopped_at FROM runtime_instances WHERE instance_id=?", (manager.instance_id,),
            ).fetchone()
        assert row is None or row[0] is not None
        with pytest.raises(RuntimeError, match="shut down"):
            await manager.start()
    finally:
        await cleanup(manager, release, starting, *([stopping] if stopping else []))


@pytest.mark.asyncio
async def test_initialization_shutdown_timeout_can_be_retried(tmp_path, monkeypatch):
    store = SQLiteRunStore(tmp_path / "runs.db")
    manager = SessionRunManager(store, enable_heartbeat=False)
    entered, release = paused_initialization(store, monkeypatch)
    starting = asyncio.create_task(manager.start())
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        with pytest.raises(TimeoutError):
            await manager.shutdown(timeout=0.01)
        assert not manager._shutdown_complete
        assert not store._closed
        release.set()
        await asyncio.gather(starting, return_exceptions=True)
        await manager.shutdown()
        assert manager._shutdown_complete and store._closed
    finally:
        await cleanup(manager, release, starting)


@pytest.mark.asyncio
@pytest.mark.parametrize("after_registration", [False, True])
async def test_shutdown_closes_failed_initialization_without_losing_error(
    tmp_path, monkeypatch, after_registration,
):
    path = tmp_path / "runs.db"
    store = SQLiteRunStore(path)
    manager = SessionRunManager(store, enable_heartbeat=False)

    async def fail(*_args, **_kwargs):
        raise ValueError("synthetic initialization failure")

    monkeypatch.setattr(store, "recover_stale_runs" if after_registration else "initialize", fail)
    try:
        with pytest.raises(ValueError, match="synthetic initialization failure"):
            await manager.start()
        await manager.shutdown()
        assert store._closed
        if after_registration:
            with closing(sqlite3.connect(path)) as connection, connection:
                row = connection.execute(
                    "SELECT stopped_at FROM runtime_instances WHERE instance_id=?", (manager.instance_id,),
                ).fetchone()
            assert row is not None and row[0] is not None
    finally:
        if not store._closed:
            await store.close()


@pytest.mark.asyncio
async def test_cross_loop_cancelled_waiter_cannot_poison_start_owner(tmp_path, monkeypatch):
    manager = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    entered, release = paused_initialization(manager.store, monkeypatch)
    results = queue.Queue()

    def initialize_in_thread():
        try:
            asyncio.run(manager.start())
            results.put(None)
        except BaseException as exc:
            results.put(exc)

    thread = threading.Thread(target=initialize_in_thread)
    thread.start()
    waiter = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        waiter = asyncio.create_task(manager.start())
        await asyncio.sleep(0.02)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        release.set()
        await asyncio.to_thread(thread.join, 5)
        assert not thread.is_alive()
        assert results.get_nowait() is None
        assert manager._started
    finally:
        release.set()
        await asyncio.to_thread(thread.join, 5)
        if waiter is not None:
            await asyncio.gather(waiter, return_exceptions=True)
        await manager.shutdown()
        if not manager.store._closed:
            await manager.store.close()


@pytest.mark.asyncio
async def test_cancelled_shutdown_still_settles_initialization_and_closes_store(tmp_path, monkeypatch):
    manager = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    entered, release = paused_initialization(manager.store, monkeypatch)
    starting = asyncio.create_task(manager.start())
    stopping = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        stopping = asyncio.create_task(manager.shutdown())
        await asyncio.sleep(0.02)
        stopping.cancel()
        await asyncio.sleep(0.02)
        assert not stopping.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await stopping
        await asyncio.gather(starting, return_exceptions=True)
        assert manager._shutdown_complete and manager.store._closed
    finally:
        await cleanup(manager, release, starting, *([stopping] if stopping else []))


@pytest.mark.asyncio
async def test_rejected_initialization_task_closes_coroutine_and_allows_retry(tmp_path, monkeypatch):
    manager = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    loop = asyncio.get_running_loop()
    original = loop.create_task
    rejected = []

    def reject(coroutine, **kwargs):
        if coroutine.cr_code.co_name == "_initialize_owner":
            rejected.append(coroutine)
            raise RuntimeError("synthetic task factory refusal")
        return original(coroutine, **kwargs)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(loop, "create_task", reject)
            with pytest.raises(RuntimeError, match="synthetic task factory refusal"):
                await manager.start()
        assert len(rejected) == 1 and rejected[0].cr_frame is None
        assert manager._start_future is None
        assert not manager._started
        await manager.start()
        assert manager._started
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_initialization_callback_cannot_wait_on_its_own_shutdown(tmp_path, monkeypatch):
    manager = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    original = manager.store.initialize

    async def reentrant_initialize():
        await manager.shutdown()

    try:
        with monkeypatch.context() as patch:
            patch.setattr(manager.store, "initialize", reentrant_initialize)
            with pytest.raises(RuntimeError, match="Cannot shut down from initialization"):
                await asyncio.wait_for(manager.start(), 5)
        assert not manager._shutdown
        assert manager.store.initialize == original
        await manager.start()
        assert manager._started
    finally:
        await manager.shutdown()
