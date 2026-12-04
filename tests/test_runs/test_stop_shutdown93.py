"""Already admitted Stop calls participate in the existing shutdown protocol."""
import asyncio
import sqlite3
import threading
from typing import Any

import pytest

from soulbot.agents import BaseAgent, RunConfig
from soulbot.events import Content, Event, Part
from soulbot.runners import Runner
from soulbot.runs import RunStatus, SQLiteRunStore, SessionKey, SessionRunManager
from soulbot.sessions import DatabaseSessionService


KEY = SessionKey("app", "user", "same")


class SyntheticAgent(BaseAgent):
    calls: int = 0
    ready: Any = None
    release: Any = None

    async def _run_async_impl(self, ctx):
        self.calls += 1
        yield Event(author=self.name, invocation_id=ctx.invocation_id, partial=True,
                    content=Content(parts=[Part(text="synthetic partial")]))
        self.ready.set()
        await self.release.wait()
        yield Event(author=self.name, invocation_id=ctx.invocation_id,
                    content=Content(parts=[Part(text="synthetic final")]))


class ReadAckStore(SQLiteRunStore):
    def __init__(self, path):
        super().__init__(path)
        self.read_entered, self.read_release = asyncio.Event(), asyncio.Event()
        self.cleanup_entered = asyncio.Event()
        self.producer = None
        self.stop_reads = 0
        self.hold_current_read = False
        self.current_entered, self.current_release = asyncio.Event(), asyncio.Event()

    async def get_run(self, *args, **kwargs):
        result = await super().get_run(*args, **kwargs)
        if asyncio.current_task().get_name() == "stop93":
            self.stop_reads += 1
            if not self.read_entered.is_set():
                self.read_entered.set()
                await self.read_release.wait()
            elif self.hold_current_read:
                self.current_entered.set()
                await self.current_release.wait()
        return result

    async def prune_own_deletion_receipts(self, *args, **kwargs):
        self.producer = asyncio.current_task()
        self.cleanup_entered.set()
        return await super().prune_own_deletion_receipts(*args, **kwargs)


@pytest.fixture
async def subject(tmp_path):
    store = ReadAckStore(tmp_path / "runs.db")
    manager = SessionRunManager(store, enable_heartbeat=False)
    sessions = DatabaseSessionService(str(tmp_path / "sessions.db"))
    agent = SyntheticAgent(name="Synthetic", engine_backend=None,
                           ready=asyncio.Event(), release=asyncio.Event())
    runner = Runner(agent=agent, app_name=KEY.app_name, session_service=sessions)
    tasks = []
    yield manager, store, sessions, agent, runner, tasks
    agent.release.set()
    store.read_release.set()
    store.current_release.set()
    await asyncio.gather(*tasks, return_exceptions=True)
    if store.producer is not None:
        await asyncio.gather(store.producer, return_exceptions=True)
    if not store._closed:
        await manager.shutdown(timeout=2)


async def launch(subject):
    manager, _, _, agent, runner, _ = subject
    record = await manager.start_run(runner=runner, key=KEY, message="synthetic input",
                                     source_channel="isolated93", run_config=RunConfig())
    await asyncio.wait_for(agent.ready.wait(), 5)
    return record


async def finish(subject):
    _, store, _, agent, _, _ = subject
    agent.release.set()
    await asyncio.wait_for(store.cleanup_entered.wait(), 5)
    await store.producer


@pytest.mark.parametrize("shutdown_before_ack", [False, True])
async def test_original92_read_handoff_is_completed_or_controlled_cancel(subject, shutdown_before_ack):
    manager, store, sessions, agent, _, tasks = subject
    record = await launch(subject)
    stop = asyncio.create_task(manager.cancel_run(record.run_id, key=KEY), name="stop93")
    tasks.append(stop)
    await asyncio.wait_for(store.read_entered.wait(), 5)
    await finish(subject)
    before = await store.get_run(record.run_id, key=KEY)
    before_events = await store.list_events(record.run_id, key=KEY)
    assert before.status is RunStatus.COMPLETED
    if shutdown_before_ack:
        await manager.shutdown(timeout=2)
    store.read_release.set()
    if shutdown_before_ack:
        # Shutdown may win. An accepted Stop must not resume into a closed DB.
        with pytest.raises(asyncio.CancelledError):
            await stop
    else:
        assert await stop == before
        await manager.shutdown(timeout=2)
    reader = SQLiteRunStore(store.db_path)
    try:
        await reader.initialize()
        assert await reader.get_run(record.run_id, key=KEY) == before
        assert await reader.list_events(record.run_id, key=KEY) == before_events
    finally:
        await reader.close()
    saved = await sessions.get_session(KEY.app_name, KEY.user_id, KEY.session_id)
    assert len(saved.events) == len(before_events) == 2 and agent.calls == 1
    assert not manager._terminal_intents and not manager._lifecycle_operations
    assert manager._shutdown_complete and store._closed


async def test_shutdown_during_post_absence_current_read_is_controlled(subject):
    manager, store, _, agent, _, tasks = subject
    store.hold_current_read = True
    record = await launch(subject)
    stop = asyncio.create_task(manager.cancel_run(record.run_id, key=KEY), name="stop93")
    tasks.append(stop)
    await asyncio.wait_for(store.read_entered.wait(), 5)
    await finish(subject)
    before = await store.get_run(record.run_id, key=KEY)
    store.read_release.set()
    await asyncio.wait_for(store.current_entered.wait(), 5)
    await manager.shutdown(timeout=2)
    with pytest.raises(asyncio.CancelledError):
        await stop
    assert store.stop_reads == 2 and agent.calls == 1
    reader = SQLiteRunStore(store.db_path)
    try:
        await reader.initialize()
        assert await reader.get_run(record.run_id, key=KEY) == before
    finally:
        await reader.close()


async def test_closed_manager_rejects_new_stop_before_store_access(subject, monkeypatch):
    manager, store, _, _, _, _ = subject
    await manager.start()
    await manager.shutdown()
    calls = []

    async def prohibited(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("Closed Stop must fail admission before querying the Store")

    monkeypatch.setattr(store, "get_run", prohibited)
    with pytest.raises(RuntimeError, match="Run manager is shut down"):
        await manager.cancel_run("missing", key=KEY)
    assert calls == []


async def test_closing_manager_rejects_new_stop_without_new_store_access(subject, monkeypatch):
    manager, store, _, _, _, tasks = subject
    await manager.start()
    entered, release = asyncio.Event(), asyncio.Event()
    original = store.close

    async def blocked():
        entered.set()
        await release.wait()
        await original()

    monkeypatch.setattr(store, "close", blocked)
    closing = asyncio.create_task(manager.shutdown())
    tasks.append(closing)
    try:
        await asyncio.wait_for(entered.wait(), 5)
        with pytest.raises(RuntimeError, match="Run manager is shut down"):
            await manager.cancel_run("missing", key=KEY)
        assert store.stop_reads == 0 and not store._closed
    finally:
        release.set()
    await closing


async def test_stop_same_task_reentrant_shutdown_rejects_before_changing_state(subject, monkeypatch):
    manager, store, _, _, _, _ = subject
    await manager.start()
    await store.create_run(run_id="orphan", key=KEY, source_channel="test", owner_instance_id=manager.instance_id)
    original = store.get_run

    async def reader(*args, **kwargs):
        await manager.shutdown()
        return await original(*args, **kwargs)

    monkeypatch.setattr(store, "get_run", reader)
    with pytest.raises(RuntimeError, match="lifecycle operation"):
        await manager.cancel_run("orphan", key=KEY)
    assert not manager._shutdown and not store._closed
    monkeypatch.setattr(store, "get_run", original)
    assert (await manager.cancel_run("orphan", key=KEY)).status is RunStatus.INTERRUPTED
    await manager.shutdown()


async def test_caller_repeat_cancel_during_initial_read_does_not_stop_producer(subject):
    manager, store, _, agent, _, tasks = subject
    record = await launch(subject)
    stop = asyncio.create_task(manager.cancel_run(record.run_id, key=KEY), name="stop93")
    tasks.append(stop)
    await asyncio.wait_for(store.read_entered.wait(), 5)
    stop.cancel()
    stop.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stop
    assert not manager._lifecycle_operations
    await finish(subject)
    assert (await manager.cancel_run(record.run_id, key=KEY)).status is RunStatus.COMPLETED
    assert agent.calls == 1
    await manager.shutdown()


@pytest.mark.parametrize("mode", ["before_commit", "after_commit", "late_failure"])
async def test_shutdown_and_cancelled_shutdown_owner_drain_stop_write_worker(subject, mode):
    manager, store, _, agent, _, tasks = subject
    await manager.start()
    await store.create_run(run_id="orphan", key=KEY, source_channel="test", owner_instance_id=manager.instance_id)
    await store.mark_running("orphan", owner_instance_id=manager.instance_id)
    original = store._finish_run_sync
    entered, release = threading.Event(), threading.Event()
    attempts = 0

    def worker(*args):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            result = original(*args) if mode == "after_commit" else None
            entered.set()
            assert release.wait(5)
            if mode == "late_failure":
                raise sqlite3.OperationalError("synthetic late write failure")
            if mode == "after_commit":
                return result
        return original(*args)

    store._finish_run_sync = worker
    stop = asyncio.create_task(manager.cancel_run("orphan", key=KEY))
    tasks.append(stop)
    closing = None
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        closing = asyncio.create_task(manager.shutdown(timeout=2))
        tasks.append(closing)
        await asyncio.sleep(0)
        closing.cancel()
        closing.cancel()
        stop.cancel()
        await asyncio.sleep(0)
        assert not store._closed and not stop.done() and not closing.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await stop
        with pytest.raises(asyncio.CancelledError):
            await closing
        assert manager._shutdown_complete and store._closed
        assert not manager._terminal_intents and not manager._lifecycle_operations
        assert agent.calls == 0
        reader = SQLiteRunStore(store.db_path)
        try:
            await reader.initialize()
            row = await reader.get_run("orphan", key=KEY)
            assert row.status is RunStatus.INTERRUPTED and row.error_code == "RUN_TASK_MISSING"
            assert await reader.list_events("orphan", key=KEY) == []
        finally:
            await reader.close()
    finally:
        release.set()
        store._finish_run_sync = original


async def test_foreign_loop_stop_owned_write_is_drained_before_shutdown(subject):
    manager, store, _, _, _, tasks = subject
    await manager.start()
    await store.create_run(run_id="orphan", key=KEY, source_channel="test", owner_instance_id=manager.instance_id)
    original = store._finish_run_sync
    entered, release = threading.Event(), threading.Event()
    outcome = []

    def worker(*args):
        entered.set()
        assert release.wait(5)
        return original(*args)

    def foreign():
        try:
            asyncio.run(manager.cancel_run("orphan", key=KEY))
            outcome.append("returned")
        except asyncio.CancelledError:
            outcome.append("cancelled")
        except BaseException as exc:
            outcome.append(type(exc).__name__)

    store._finish_run_sync = worker
    thread = threading.Thread(target=foreign)
    thread.start()
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        closing = asyncio.create_task(manager.shutdown(timeout=2))
        tasks.append(closing)
        await asyncio.sleep(0)
        assert not store._closed and not closing.done()
        release.set()
        await closing
        await asyncio.to_thread(thread.join, 5)
        assert not thread.is_alive() and outcome == ["cancelled"]
        assert manager._shutdown_complete and store._closed and not manager._lifecycle_operations
    finally:
        release.set()
        await asyncio.to_thread(thread.join, 5)
        store._finish_run_sync = original
