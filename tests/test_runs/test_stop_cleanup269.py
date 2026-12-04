"""Finite owner-close and Stop rotation cleanup regressions; no provider process."""

import asyncio
import math
import sqlite3
from types import SimpleNamespace

import aiosqlite
import pytest

from soulbot.runs import SessionRunManager, SQLiteRunStore
from soulbot.runs import run_manager as manager_module
from soulbot.runs.models import SessionKey
from soulbot.runners import runner as runner_module
from soulbot.sessions.database_session_service import DatabaseSessionService
from soulbot.sessions import database_session_service as database_module


KEY = SessionKey("synthetic", "synthetic", "synthetic")


def manager(tmp_path):
    return SessionRunManager(SQLiteRunStore(tmp_path / "runs.sqlite3"), enable_heartbeat=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("close_during_enqueue", [True, False])
async def test_shutdown_closed_owner_does_not_skip_later_owner_or_claim_drain(
    tmp_path, close_during_enqueue
):
    value = manager(tmp_path)
    loop = asyncio.new_event_loop()
    enqueue = loop.call_soon_threadsafe
    calls = []

    def close_then_enqueue(*args, **kwargs):
        loop.close()
        return enqueue(*args, **kwargs)

    if close_during_enqueue:
        loop.call_soon_threadsafe = close_then_enqueue
    else:
        loop.close()
    value._tasks = {
        "first": manager_module._OwnedTask(
            loop, SimpleNamespace(cancel=lambda: calls.append("first")), "synthetic"
        ),
        "second": manager_module._OwnedTask(
            asyncio.get_running_loop(),
            SimpleNamespace(cancel=lambda: calls.append("second")),
            "synthetic",
        ),
    }
    # Counter tasks deliberately never drain: no false shutdown/store closure.
    with pytest.raises(TimeoutError, match="did not drain"):
        await value._shutdown_impl(timeout=0)
    assert calls == ["second"]
    assert not value._shutdown_complete


@pytest.mark.asyncio
async def test_stop_metadata_real_exclusive_lock_expires_without_late_rotation(
    tmp_path, monkeypatch
):
    seconds = 0.15
    monkeypatch.setattr(manager_module, "_STOP_ROTATION_SECONDS", seconds, raising=False)
    path = tmp_path / "sessions.sqlite3"
    service = DatabaseSessionService(str(path))
    await service.create_session(
        KEY.app_name, KEY.user_id, agent_name="synthetic", session_id=KEY.session_id
    )
    rotations, closed, connections, timeouts, timeline = [], [], [], [], []
    clock = asyncio.get_running_loop().time
    observed_start = clock()
    old_connect, old_close = aiosqlite.connect, database_module._close_db

    def connect(*args, **kwargs):
        timeline.append(("connect", round(clock() - observed_start, 4)))
        timeouts.append(kwargs.get("timeout"))
        connection = old_connect(*args, **kwargs)
        connections.append(connection)
        return connection

    async def close(connection):
        timeline.append(("close_start", round(clock() - observed_start, 4)))
        try:
            await old_close(connection)
        finally:
            # Safe close drains first, then may re-raise caller cancellation.
            # Observe actual closure without swallowing that exception.
            if connection._connection is None:
                timeline.append(("close_done", round(clock() - observed_start, 4)))
                closed.append(connection)

    async def rotate(*args, **kwargs):
        rotations.append(kwargs)
        return True

    monkeypatch.setattr(aiosqlite, "connect", connect)
    monkeypatch.setattr(database_module, "_close_db", close)
    monkeypatch.setattr(runner_module, "_rotate_provider_session", rotate)
    lock = sqlite3.connect(path)
    assert lock.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    lock.execute("PRAGMA locking_mode=EXCLUSIVE")
    lock.execute("BEGIN EXCLUSIVE")
    lock.execute("SELECT count(*) FROM sessions").fetchone()
    task = asyncio.create_task(
        manager(tmp_path)._rotate_after_stop(
            SimpleNamespace(agent=SimpleNamespace(name="synthetic"), session_service=service),
            key=KEY,
            run_id="synthetic",
        )
    )
    try:
        # SQL's busy timeout is 150 ms. Real aiosqlite close/join can take
        # longer; observe a generous drain window, not a physical 150 ms SLA.
        done, _ = await asyncio.wait({task}, timeout=1.5)
        finished_while_locked = bool(done)
    finally:
        lock.rollback()
        lock.close()
    await asyncio.wait_for(task, 2)
    await asyncio.sleep(0.02)
    print(
        {
            "safe_SQL_deadline_diagnostic": timeline,
            "timeouts": timeouts,
            "finished_while_locked": finished_while_locked,
        }
    )
    assert finished_while_locked, {
        "timeouts": timeouts,
        "connections": len(connections),
        "closed": len(closed),
    }
    assert not rotations
    assert connections and all(connection in closed for connection in connections)
    # Adding the budget to the absolute clock can round by one clock ULP.
    ceiling = seconds + math.ulp(observed_start)
    assert all(0 < value <= ceiling for value in timeouts)
    assert all(
        not getattr(connection, "_thread", connection).is_alive() for connection in connections
    )


@pytest.mark.asyncio
async def test_stop_normal_and_missing_custom_metadata_keep_contract(tmp_path, monkeypatch):
    calls = []

    async def rotate(*args, **kwargs):
        calls.append(kwargs)
        return True

    monkeypatch.setattr(runner_module, "_rotate_provider_session", rotate)
    class Custom:
        def __init__(self, present):
            self.present = present

        async def get_session_metadata(self, app_name, user_id, session_id):
            assert (app_name, user_id, session_id) == (
                KEY.app_name,
                KEY.user_id,
                KEY.session_id,
            )
            return SimpleNamespace(lifecycle_id="synthetic-lifetime") if self.present else None

    for present in (True, False):
        await manager(tmp_path)._rotate_after_stop(
            SimpleNamespace(agent=SimpleNamespace(name="synthetic"), session_service=Custom(present)),
            key=KEY,
            run_id="synthetic",
        )
    assert len(calls) == 1
    assert calls[0]["lifecycle_id"] == "synthetic-lifetime"


@pytest.mark.asyncio
async def test_custom_reader_suppressing_timeout_cannot_rotate_after_deadline(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(manager_module, "_STOP_ROTATION_SECONDS", 0.03, raising=False)
    calls, cancellations = [], []

    class Custom:
        async def get_session_metadata(self, *_args):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancellations.append(True)
                return SimpleNamespace(lifecycle_id="late")

    async def rotate(*args, **kwargs):
        calls.append(True)

    monkeypatch.setattr(runner_module, "_rotate_provider_session", rotate)
    task = asyncio.create_task(
        manager(tmp_path)._rotate_after_stop(
            SimpleNamespace(agent=SimpleNamespace(name="synthetic"), session_service=Custom()),
            key=KEY,
            run_id="synthetic",
        )
    )
    done, _ = await asyncio.wait({task}, timeout=0.2)
    if not done:  # The parent implementation has no metadata timeout; do not hang red.
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert done and cancellations and not calls


@pytest.mark.asyncio
async def test_caller_cancellation_waits_for_custom_metadata_cleanup(tmp_path, monkeypatch):
    entered, cleanup, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    rotations = []

    class Custom:
        async def get_session_metadata(self, *_args):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleanup.set()
                await release.wait()

    async def rotate(*args, **kwargs):
        rotations.append(True)

    monkeypatch.setattr(runner_module, "_rotate_provider_session", rotate)
    task = asyncio.create_task(
        manager(tmp_path)._rotate_after_stop(
            SimpleNamespace(agent=SimpleNamespace(name="synthetic"), session_service=Custom()),
            key=KEY,
            run_id="synthetic",
        )
    )
    await entered.wait()
    task.cancel()
    await cleanup.wait()
    task.cancel()  # A second caller cancellation must not abandon cleanup.
    await asyncio.sleep(0)
    assert not task.done() and not rotations
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_unrelated_database_reads_keep_default_busy_timeout(tmp_path):
    service = DatabaseSessionService(str(tmp_path / "ordinary.sqlite3"))
    db = await service._get_db()
    try:
        cursor = await db.execute("PRAGMA busy_timeout")
        assert (await cursor.fetchone())[0] == 30000
        await cursor.close()
    finally:
        await database_module._close_db(db)


@pytest.mark.asyncio
async def test_builtin_metadata_normal_rotation_and_subclass_override(tmp_path, monkeypatch):
    calls = []

    async def rotate(*args, **kwargs):
        calls.append(kwargs)
        return True

    monkeypatch.setattr(runner_module, "_rotate_provider_session", rotate)
    service = DatabaseSessionService(str(tmp_path / "normal.sqlite3"))
    session = await service.create_session(
        KEY.app_name, KEY.user_id, agent_name="synthetic", session_id=KEY.session_id
    )
    await manager(tmp_path)._rotate_after_stop(
        SimpleNamespace(agent=SimpleNamespace(name="synthetic"), session_service=service),
        key=KEY,
        run_id="synthetic",
    )
    assert calls[0]["lifecycle_id"] == session.lifecycle_id

    class Override(DatabaseSessionService):
        async def get_session_metadata(self, *_args):
            return SimpleNamespace(lifecycle_id="custom-override")

        async def _get_db(self, **_kwargs):
            raise AssertionError("PUBLIC_BACKEND_OVERRIDE_MUST_NOT_BE_BYPASSED")

    await manager(tmp_path)._rotate_after_stop(
        SimpleNamespace(
            agent=SimpleNamespace(name="synthetic"),
            session_service=Override(str(tmp_path / "unused.sqlite3")),
        ),
        key=KEY,
        run_id="synthetic",
    )
    assert len(calls) == 2 and calls[1]["lifecycle_id"] == "custom-override"
