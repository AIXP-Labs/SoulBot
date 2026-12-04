"""Real SQLite acceptance/deletion seams; no Engine or provider is invoked."""

import asyncio
import multiprocessing
import os
import queue
import stat
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import PrivateAttr

from soulbot.agents import BaseAgent
from soulbot.agents.invocation_context import RunConfig
from soulbot.events import Content, Event, Part
from soulbot.runs import ActiveRunError, RunStatus, SessionKey, SessionRunManager, SQLiteRunStore
from soulbot.runs import lifecycle_lock as fences
from soulbot.runners import Runner
from soulbot.sessions.database_session_service import DatabaseSessionService


class SyntheticRunner:
    agent = SimpleNamespace(name="synthetic")

    def __init__(self):
        self.called = False

    async def run(self, **_kwargs):
        self.called = True
        yield Event(author="synthetic", content=Content(parts=[Part(text="SYNTHETIC")]))


async def start(manager, key, runner=None):
    return await manager.start_run(
        runner=runner or SyntheticRunner(), key=key, message="SYNTHETIC",
        source_channel="test", run_config=RunConfig(),
    )


async def terminal(store, run_id):
    async with asyncio.timeout(5):
        while True:
            record = await store.get_run(run_id)
            if record is not None and record.status.terminal:
                return record
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
@pytest.mark.parametrize("pause_after_commit", [False, True])
async def test_cancelled_registration_resolves_real_sql_and_leaves_no_orphan(
    tmp_path, pause_after_commit,
):
    store = SQLiteRunStore(tmp_path / "runs.db")
    manager = SessionRunManager(store, enable_heartbeat=False)
    await manager.start()
    original = store._create_run_sync
    reached, release, returned = threading.Event(), threading.Event(), threading.Event()

    def paused(*args):
        try:
            if pause_after_commit:
                result = original(*args)
            reached.set()
            assert release.wait(5)
            return result if pause_after_commit else original(*args)
        finally:
            returned.set()

    store._create_run_sync = paused
    key = SessionKey("app", "user", "registration")
    runner = SyntheticRunner()
    task = asyncio.create_task(start(manager, key, runner))
    try:
        assert await asyncio.to_thread(reached.wait, 5)
        task.cancel()
        await asyncio.sleep(0.03)
        # Caller cancellation cannot abandon an already-dispatched SQLite write.
        assert not task.done()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await asyncio.to_thread(returned.wait, 5)
        store._create_run_sync = original
        rows = await store.list_runs(key)
        try:
            assert len(rows) == 1
            assert rows[0].status is RunStatus.INTERRUPTED
            assert rows[0].error_code == "RUN_REGISTRATION_CANCELLED"
            assert await store.get_active_run(key) is None
            assert not runner.called
            assert not manager._tasks
            retry = await start(manager, key)
            assert (await terminal(store, retry.run_id)).status is RunStatus.COMPLETED
        finally:
            await manager.shutdown()


@pytest.mark.asyncio
async def test_two_managers_serialize_delete_before_registration(tmp_path):
    path = tmp_path / "runs.db"
    first = SessionRunManager(SQLiteRunStore(path), enable_heartbeat=False)
    second = SessionRunManager(SQLiteRunStore(path), enable_heartbeat=False)
    await first.start()
    await second.start()
    entered, release = asyncio.Event(), asyncio.Event()
    key = SessionKey("app", "user", "deletion")
    business_rows = ["SYNTHETIC OLD ROW"]

    async def delete_persisted():
        entered.set()
        await release.wait()
        business_rows.clear()

    deletion = asyncio.create_task(first.delete_session_data(
        key, delete_persisted_session=delete_persisted,
    ))
    await asyncio.wait_for(entered.wait(), 5)
    registration = asyncio.create_task(start(second, key))
    try:
        await asyncio.sleep(0.1)
        assert not registration.done()
        assert await second.store.get_active_run(key) is None
        # Holding this fence does not block unrelated DB heartbeats.
        await asyncio.wait_for(second.store.heartbeat_instance(second.instance_id), 1)
        release.set()
        result = await deletion
        assert result.runs_deleted == 0
        assert business_rows == []
        run = await registration
        assert (await terminal(second.store, run.run_id)).status is RunStatus.COMPLETED
    finally:
        release.set()
        await asyncio.gather(deletion, registration, return_exceptions=True)
        await first.shutdown()
        await second.shutdown()


@pytest.mark.asyncio
async def test_cancelled_delete_keeps_fence_until_final_sql_finishes(tmp_path):
    path = tmp_path / "runs.db"
    first = SessionRunManager(SQLiteRunStore(path), enable_heartbeat=False)
    second = SessionRunManager(SQLiteRunStore(path), enable_heartbeat=False)
    await first.start()
    await second.start()
    entered, release = threading.Event(), threading.Event()
    original = first.store._delete_session_data_sync

    def paused(*args):
        entered.set()
        assert release.wait(5)
        return original(*args)

    first.store._delete_session_data_sync = paused
    key = SessionKey("app", "user", "cancel-delete")
    deletion = asyncio.create_task(first.delete_session_data(key))
    registration = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        deletion.cancel()
        await asyncio.sleep(0.03)
        assert not deletion.done()
        registration = asyncio.create_task(start(second, key))
        await asyncio.sleep(0.05)
        assert not registration.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await deletion
        run = await registration
        assert (await terminal(second.store, run.run_id)).status is RunStatus.COMPLETED
        assert await second.store.get_run(run.run_id) is not None
    finally:
        release.set()
        tasks = [deletion] + ([registration] if registration else [])
        await asyncio.gather(*tasks, return_exceptions=True)
        await first.shutdown()
        await second.shutdown()


@pytest.mark.asyncio
async def test_lock_waiter_cancellation_is_prompt_and_has_no_db_side_effect(tmp_path):
    manager = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    await manager.start()
    key = SessionKey("app", "user", "waiting")
    namespace, path = manager.store.lifecycle_lock_identity()
    runner = SyntheticRunner()
    try:
        async with fences.session_lifecycle_lock(namespace, path, key):
            registration = asyncio.create_task(start(manager, key, runner))
            await asyncio.sleep(0.03)
            registration.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(registration, 1)
            assert await manager.store.list_runs(key) == []
        assert not runner.called
        assert not fences._entries
        run = await start(manager, key)
        assert (await terminal(manager.store, run.run_id)).status is RunStatus.COMPLETED
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_shutdown_drains_registration_without_starting_a_model_and_can_retry(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs.db")
    manager = SessionRunManager(store, enable_heartbeat=False)
    await manager.start()
    original = store._create_run_sync
    entered, release = threading.Event(), threading.Event()

    def paused(*args):
        record = original(*args)
        entered.set()
        assert release.wait(5)
        return record

    store._create_run_sync = paused
    runner = SyntheticRunner()
    key = SessionKey("app", "user", "shutdown-registration")
    registration = asyncio.create_task(start(manager, key, runner))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        with pytest.raises(TimeoutError, match="lifecycle operations"):
            await manager.shutdown(timeout=0.05)
        # We did not falsely stop the lease or close the DB under its SQL worker.
        assert not store._closed
        assert not manager._heartbeat_stop.is_set()
        await store.heartbeat_instance(manager.instance_id)
        assert not runner.called
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await registration
        rows = await store.list_runs(key)
        assert len(rows) == 1 and rows[0].status is RunStatus.INTERRUPTED
        assert rows[0].error_code == "RUNTIME_INTERRUPTED"
        assert not runner.called and not manager._tasks
        assert not manager._lifecycle_operations
        await manager.shutdown()
        assert store._closed and manager._shutdown_complete
    finally:
        release.set()
        await asyncio.gather(registration, return_exceptions=True)
        await manager.shutdown()


@pytest.mark.asyncio
async def test_explicit_cancel_waits_for_registration_handoff(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs.db")
    manager = SessionRunManager(store, enable_heartbeat=False)
    await manager.start()
    original = store._create_run_sync
    entered, release = threading.Event(), threading.Event()

    def paused(*args):
        record = original(*args)
        entered.set()
        assert release.wait(5)
        return record

    class Blocking(SyntheticRunner):
        async def run(self, **kwargs):
            self.called = True
            await asyncio.Event().wait()
            yield  # pragma: no cover - makes a no-model async iterator

    store._create_run_sync = paused
    key = SessionKey("app", "user", "handoff")
    registration = asyncio.create_task(start(manager, key, Blocking()))
    cancellation = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        record = await store.get_active_run(key)
        cancellation = asyncio.create_task(manager.cancel_run(record.run_id, key=key))
        await asyncio.sleep(0.03)
        assert not cancellation.done()
        release.set()
        await registration
        result = await cancellation
        assert result.status is RunStatus.CANCELLED
        assert result.error_code != "RUN_TASK_MISSING"
    finally:
        release.set()
        await asyncio.gather(registration, *([cancellation] if cancellation else []), return_exceptions=True)
        await manager.shutdown()


@pytest.mark.asyncio
async def test_delete_fails_before_callback_when_other_live_manager_owns_run(tmp_path):
    path = tmp_path / "runs.db"
    first = SessionRunManager(SQLiteRunStore(path), enable_heartbeat=False)
    second = SessionRunManager(SQLiteRunStore(path), enable_heartbeat=False)
    called = False
    key = SessionKey("app", "user", "live-owner")

    class Blocking(SyntheticRunner):
        async def run(self, **kwargs):
            await asyncio.Event().wait()
            yield  # pragma: no cover

    async def delete():
        nonlocal called
        called = True

    try:
        run = await start(first, key, Blocking())
        await second.start()
        with pytest.raises(ActiveRunError):
            await second.delete_session_data(key, delete_persisted_session=delete)
        assert not called
        assert (await first.store.get_run(run.run_id)).owner_instance_id == first.instance_id
    finally:
        await first.shutdown()
        await second.shutdown()


def _child_delete(path, entered, release, results):
    """Spawned process uses actual manager/store and only synthetic callbacks."""
    async def run():
        manager = SessionRunManager(SQLiteRunStore(path), enable_heartbeat=False)
        key = SessionKey("app", "user", "process-shared")

        async def delete():
            entered.set()
            while not release.is_set():
                await asyncio.sleep(0.01)

        try:
            result = await manager.delete_session_data(key, delete_persisted_session=delete)
            results.put(("deleted", result.runs_deleted))
        finally:
            await manager.shutdown()

    asyncio.run(run())


@pytest.mark.asyncio
@pytest.mark.parametrize("kill_holder", [False, True])
async def test_real_spawned_process_fence_and_os_crash_release(tmp_path, kill_holder):
    path = tmp_path / "runs.db"
    manager = SessionRunManager(SQLiteRunStore(path), enable_heartbeat=False)
    await manager.start()
    context = multiprocessing.get_context("spawn")
    entered, release = context.Event(), context.Event()
    results = context.Queue()
    child = context.Process(target=_child_delete, args=(str(path), entered, release, results))
    child.start()
    registration = None
    try:
        assert await asyncio.to_thread(entered.wait, 10)
        key = SessionKey("app", "user", "process-shared")
        registration = asyncio.create_task(start(manager, key))
        await asyncio.sleep(0.1)
        assert not registration.done()
        assert await manager.store.get_active_run(key) is None
        await asyncio.wait_for(manager.store.heartbeat_instance(manager.instance_id), 1)
        if kill_holder:
            child.terminate()  # Only this test's child; tests OS lock release on exit.
        else:
            release.set()
        await asyncio.to_thread(child.join, 10)
        assert not child.is_alive()
        if not kill_holder:
            assert child.exitcode == 0
            assert await asyncio.to_thread(results.get, True, 3) == ("deleted", 0)
        run = await asyncio.wait_for(registration, 5)
        assert (await terminal(manager.store, run.run_id)).status is RunStatus.COMPLETED
        assert not fences._entries
    finally:
        release.set()
        if child.is_alive():
            child.terminate()
            await asyncio.to_thread(child.join, 5)
        if registration:
            await asyncio.gather(registration, return_exceptions=True)
        results.close()
        results.join_thread()
        child.close()
        await manager.shutdown()


@pytest.mark.asyncio
async def test_cross_loop_managers_share_the_file_fence(tmp_path):
    path = tmp_path / "runs.db"
    entered, release = threading.Event(), threading.Event()
    result = queue.Queue()
    key = SessionKey("app", "user", "cross-loop")

    def other_loop():
        async def work():
            manager = SessionRunManager(SQLiteRunStore(path), enable_heartbeat=False)

            async def delete():
                entered.set()
                while not release.is_set():
                    await asyncio.sleep(0.01)

            try:
                value = await manager.delete_session_data(key, delete_persisted_session=delete)
                result.put(value.runs_deleted)
            finally:
                await manager.shutdown()

        try:
            asyncio.run(work())
        except BaseException as exc:
            result.put(exc)

    worker = threading.Thread(target=other_loop)
    manager = SessionRunManager(SQLiteRunStore(path), enable_heartbeat=False)
    await manager.start()
    worker.start()
    registration = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        registration = asyncio.create_task(start(manager, key))
        await asyncio.sleep(0.1)
        assert not registration.done()
        release.set()
        run = await asyncio.wait_for(registration, 5)
        assert (await terminal(manager.store, run.run_id)).status is RunStatus.COMPLETED
        await asyncio.to_thread(worker.join, 5)
        assert not worker.is_alive()
        assert result.get_nowait() == 0
    finally:
        release.set()
        await asyncio.to_thread(worker.join, 5)
        if registration:
            await asyncio.gather(registration, return_exceptions=True)
        await manager.shutdown()


@pytest.mark.asyncio
async def test_memory_store_identity_shared_and_independent_databases(tmp_path):
    first, second = SQLiteRunStore(":memory:"), SQLiteRunStore(":memory:")
    await first.initialize()
    await second.initialize()
    key = SessionKey("app", "user", "memory")
    try:
        namespace, path = first.lifecycle_lock_identity()
        assert path is None and namespace is first
        async with fences.session_lifecycle_lock(namespace, path, key):
            # A distinct :memory: store is a different physical database.
            async with fences.session_lifecycle_lock(*second.lifecycle_lock_identity(), key):
                pass
            waiter = asyncio.create_task(_brief_lock(first, key))
            await asyncio.sleep(0.02)
            assert not waiter.done()
        await asyncio.wait_for(waiter, 1)
        assert not list(tmp_path.iterdir())
        assert not fences._entries
    finally:
        await first.close()
        await second.close()


async def _brief_lock(store, key):
    async with fences.session_lifecycle_lock(*store.lifecycle_lock_identity(), key):
        pass


@pytest.mark.asyncio
async def test_fixed_stripes_and_exception_release_have_bounded_files(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs.db")
    await store.initialize()
    try:
        with pytest.raises(ValueError, match="synthetic"):
            async with fences.session_lifecycle_lock(
                *store.lifecycle_lock_identity(), SessionKey("app", "user", "error"),
            ):
                raise ValueError("synthetic")
        for index in range(1200):
            await _brief_lock(store, SessionKey("app", "user", str(index)))
        assert 1 <= len(list((tmp_path / ".runs.db.lifecycle").glob("*.lock"))) <= 256
        assert not fences._entries
    finally:
        await store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("alias", ["hardlink", "directory"] + ([] if os.name == "nt" else ["symlink"]))
async def test_lock_aliases_fail_closed_without_touching_target(tmp_path, alias):
    store = SQLiteRunStore(tmp_path / "runs.db")
    await store.initialize()
    key = SessionKey("app", "user", "alias")
    folder = tmp_path / ".runs.db.lifecycle"
    folder.mkdir()
    path = folder / f"{fences._stripe(key):02x}.lock"
    target = tmp_path / "SYNTHETIC_TARGET"
    target.write_bytes(b"SYNTHETIC MUST NOT CHANGE")
    try:
        if alias == "hardlink":
            os.link(target, path)
        elif alias == "symlink":
            path.symlink_to(target)
        else:
            path.mkdir()
        with pytest.raises((RuntimeError, OSError)):
            await _brief_lock(store, key)
        assert target.read_bytes() == b"SYNTHETIC MUST NOT CHANGE"
        assert not fences._entries
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_coordination_directory_cannot_redirect_to_another_directory(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs.db")
    await store.initialize()
    directory = tmp_path / ".runs.db.lifecycle"
    target = tmp_path / "synthetic_target"
    target.mkdir()
    try:
        if os.name == "nt":
            # Use the system junction command with fixed names inside tmp_path.
            cmd = Path(os.environ["SYSTEMROOT"]) / "System32" / "cmd.exe"
            subprocess.run(
                [str(cmd), "/d", "/c", "mklink", "/J", directory.name, target.name],
                cwd=tmp_path,
                check=True,
                capture_output=True,
                timeout=10,
            )
            assert directory.lstat().st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
            assert directory.samefile(target)
        else:
            directory.symlink_to(target, target_is_directory=True)
        with pytest.raises(RuntimeError, match="symlink/reparse"):
            await _brief_lock(store, SessionKey("app", "user", "redirect"))
        assert list(target.iterdir()) == []
        assert not fences._entries and not fences._open_fds
    finally:
        if os.name == "nt" and directory.exists():
            directory.rmdir()  # Remove only this test's junction, not its target.
        elif directory.is_symlink():
            directory.unlink()
        await store.close()


class SyntheticAgent(BaseAgent):
    _entered: asyncio.Event = PrivateAttr(default_factory=asyncio.Event)
    _release: asyncio.Event = PrivateAttr(default_factory=asyncio.Event)

    async def _run_async_impl(self, ctx):
        self._entered.set()
        await self._release.wait()
        yield Event(author=self.name, content=Content(parts=[Part(text="SYNTHETIC")]))


@pytest.mark.asyncio
async def test_real_session_delete_and_runner_two_managers_do_not_report_false_conflict(tmp_path):
    key = SessionKey("app", "user", "real-session")
    service = DatabaseSessionService(str(tmp_path / "sessions.db"))
    session = await service.create_session(
        key.app_name, key.user_id, session_id=key.session_id,
        agent_name="synthetic", state={"SYNTHETIC_OLD": True},
    )
    old = Event(author="synthetic", content=Content(parts=[Part(text="SYNTHETIC OLD")]))
    await service.append_event(session, old)
    first = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    second = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    await first.start()
    await second.start()
    entered, release = asyncio.Event(), asyncio.Event()
    agent = SyntheticAgent(name="synthetic")
    runner = Runner(agent=agent, app_name=key.app_name, session_service=service)

    async def route_shaped_delete():
        async with service.session_run_lock(key.app_name, key.user_id, key.session_id):
            assert await service.get_session(key.app_name, key.user_id, key.session_id)
            entered.set()
            await release.wait()
            await service.delete_session(key.app_name, key.user_id, key.session_id)

    deletion = asyncio.create_task(first.delete_session_data(key, delete_persisted_session=route_shaped_delete))
    registration = None
    try:
        await asyncio.wait_for(entered.wait(), 5)
        registration = asyncio.create_task(start(second, key, runner))
        await asyncio.sleep(0.05)
        assert not registration.done()
        current = await service.get_session(key.app_name, key.user_id, key.session_id)
        assert current.state["SYNTHETIC_OLD"] and any(e.id == old.id for e in current.events)
        assert await second.store.get_active_run(key) is None
        release.set()
        assert (await deletion).runs_deleted == 0  # Success, never post-delete 409.
        run = await registration
        await asyncio.wait_for(agent._entered.wait(), 5)
        current = await service.get_session(key.app_name, key.user_id, key.session_id)
        assert "SYNTHETIC_OLD" not in current.state
        assert not any(e.id == old.id for e in current.events)
        assert len(current.events) == 1  # Expected new Session after successful delete.
        agent._release.set()
        assert (await terminal(second.store, run.run_id)).status is RunStatus.COMPLETED
    finally:
        release.set()
        agent._release.set()
        await asyncio.gather(deletion, *([registration] if registration else []), return_exceptions=True)
        await first.shutdown()
        await second.shutdown()


@pytest.mark.asyncio
async def test_other_stripe_can_register_while_delete_callback_waits(tmp_path):
    path = tmp_path / "runs.db"
    first = SessionRunManager(SQLiteRunStore(path), enable_heartbeat=False)
    second = SessionRunManager(SQLiteRunStore(path), enable_heartbeat=False)
    await first.start()
    await second.start()
    key = SessionKey("app", "user", "held")
    other = next(SessionKey("app", "user", str(index)) for index in range(1000)
                 if fences._stripe(SessionKey("app", "user", str(index))) != fences._stripe(key))
    entered, release = asyncio.Event(), asyncio.Event()

    async def delete():
        entered.set()
        await release.wait()

    deletion = asyncio.create_task(first.delete_session_data(key, delete_persisted_session=delete))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        run = await asyncio.wait_for(start(second, other), 1)
        assert (await terminal(second.store, run.run_id)).status is RunStatus.COMPLETED
        assert not deletion.done()
    finally:
        release.set()
        await deletion
        await first.shutdown()
        await second.shutdown()


@pytest.mark.asyncio
async def test_repeated_cancellation_during_terminal_compensation_keeps_fence(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs.db")
    manager = SessionRunManager(store, enable_heartbeat=False)
    await manager.start()
    original_create, original_finish = store._create_run_sync, store._finish_run_sync
    created, release_create = threading.Event(), threading.Event()
    finishing, release_finish = threading.Event(), threading.Event()

    def create(*args):
        record = original_create(*args)
        created.set()
        assert release_create.wait(5)
        return record

    def finish(*args):
        finishing.set()
        assert release_finish.wait(5)
        return original_finish(*args)

    store._create_run_sync, store._finish_run_sync = create, finish
    key = SessionKey("app", "user", "repeated-cancel")
    runner = SyntheticRunner()
    task = asyncio.create_task(start(manager, key, runner))
    waiter = None
    try:
        assert await asyncio.to_thread(created.wait, 5)
        task.cancel()
        release_create.set()
        assert await asyncio.to_thread(finishing.wait, 5)
        task.cancel()
        waiter = asyncio.create_task(_brief_lock(store, key))
        await asyncio.sleep(0.03)
        assert not task.done() and not waiter.done()
        release_finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(waiter, 1)
        assert await store.get_active_run(key) is None
        assert not runner.called
    finally:
        release_create.set()
        release_finish.set()
        await asyncio.gather(task, *([waiter] if waiter else []), return_exceptions=True)
        await manager.shutdown()


@pytest.mark.asyncio
async def test_cancelled_delete_drains_callback_before_unlock(tmp_path):
    first = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    second = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    await first.start()
    await second.start()
    entered, release = asyncio.Event(), asyncio.Event()
    changed = []
    key = SessionKey("app", "user", "callback-cancel")

    async def delete():
        entered.set()
        await release.wait()
        changed.append("deleted")

    deletion = asyncio.create_task(first.delete_session_data(key, delete_persisted_session=delete))
    registration = None
    try:
        await asyncio.wait_for(entered.wait(), 5)
        deletion.cancel()
        registration = asyncio.create_task(start(second, key))
        await asyncio.sleep(0.05)
        assert changed == [] and not deletion.done() and not registration.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await deletion
        assert changed == ["deleted"]
        run = await registration
        assert (await terminal(second.store, run.run_id)).status is RunStatus.COMPLETED
    finally:
        release.set()
        await asyncio.gather(deletion, *([registration] if registration else []), return_exceptions=True)
        await first.shutdown()
        await second.shutdown()


@pytest.mark.asyncio
async def test_lock_open_failure_and_callback_error_release_all_resources(tmp_path, monkeypatch):
    manager = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    await manager.start()
    key = SessionKey("app", "user", "error")

    def fail(_fd):
        raise OSError("SYNTHETIC LOCK FAILURE")

    async def callback():
        raise ValueError("SYNTHETIC CALLBACK FAILURE")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(fences, "_try_lock", fail)
            with pytest.raises(OSError, match="SYNTHETIC LOCK"):
                await start(manager, key)
        assert not fences._entries and not fences._open_fds
        assert not manager._lifecycle_operations
        assert await manager.store.list_runs(key) == []
        with pytest.raises(ValueError, match="SYNTHETIC CALLBACK"):
            await manager.delete_session_data(key, delete_persisted_session=callback)
        assert not fences._entries and not fences._open_fds
        run = await start(manager, key)
        assert (await terminal(manager.store, run.run_id)).status is RunStatus.COMPLETED
    finally:
        await manager.shutdown()


def _child_live_run(path, entered, release, results):
    async def run():
        manager = SessionRunManager(SQLiteRunStore(path), enable_heartbeat=False)

        class Blocking(SyntheticRunner):
            async def run(self, **kwargs):
                entered.set()
                while not release.is_set():
                    await asyncio.sleep(0.01)
                yield Event(author="synthetic", content=Content(parts=[Part(text="SYNTHETIC")]))

        try:
            record = await start(manager, SessionKey("app", "user", "process-live"), Blocking())
            final = await terminal(manager.store, record.run_id)
            results.put(final.status.value)
        finally:
            await manager.shutdown()

    asyncio.run(run())


@pytest.mark.asyncio
async def test_delete_never_mutates_session_under_another_live_process_run(tmp_path):
    path = tmp_path / "runs.db"
    manager = SessionRunManager(SQLiteRunStore(path), enable_heartbeat=False)
    await manager.start()
    context = multiprocessing.get_context("spawn")
    entered, release, results = context.Event(), context.Event(), context.Queue()
    child = context.Process(target=_child_live_run, args=(str(path), entered, release, results))
    child.start()
    changed = []

    async def delete():
        changed.append("must not delete")

    try:
        assert await asyncio.to_thread(entered.wait, 10)
        with pytest.raises(ActiveRunError):
            await manager.delete_session_data(
                SessionKey("app", "user", "process-live"), delete_persisted_session=delete,
            )
        assert changed == []
        release.set()
        await asyncio.to_thread(child.join, 10)
        assert child.exitcode == 0
        assert await asyncio.to_thread(results.get, True, 3) == "COMPLETED"
    finally:
        release.set()
        if child.is_alive():
            child.terminate()
            await asyncio.to_thread(child.join, 5)
        results.close()
        results.join_thread()
        child.close()
        await manager.shutdown()


@pytest.mark.asyncio
async def test_producer_task_factory_failure_closes_coroutine_and_compensates(tmp_path, monkeypatch):
    manager = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    await manager.start()
    loop = asyncio.get_running_loop()
    original = loop.create_task
    captured = []

    def reject_producer(coroutine, *args, **kwargs):
        if getattr(coroutine, "cr_code", None) is SessionRunManager._produce.__code__:
            captured.append(coroutine)
            raise RuntimeError("SYNTHETIC TASK FACTORY FAILURE")
        return original(coroutine, *args, **kwargs)

    key = SessionKey("app", "user", "task-factory")
    runner = SyntheticRunner()
    try:
        with monkeypatch.context() as patch:
            patch.setattr(loop, "create_task", reject_producer)
            with pytest.raises(RuntimeError, match="SYNTHETIC TASK FACTORY"):
                await start(manager, key, runner)
        assert len(captured) == 1 and captured[0].cr_frame is None
        assert not runner.called and not manager._tasks
        assert await manager.store.get_active_run(key) is None
        rows = await manager.store.list_runs(key)
        assert len(rows) == 1 and rows[0].status is RunStatus.FAILED
        assert rows[0].error_code == "RUN_TASK_START_FAILED"
        assert not fences._entries and not fences._open_fds
        assert not manager._lifecycle_operations
        retry = await start(manager, key)
        assert (await terminal(manager.store, retry.run_id)).status is RunStatus.COMPLETED
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_runner_metadata_getter_failure_precedes_durable_acceptance(tmp_path, monkeypatch):
    manager = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    await manager.start()
    loop = asyncio.get_running_loop()
    original = loop.create_task
    created = []

    class BrokenAgent:
        name = "synthetic"

        @property
        def cancel_callback(self):
            raise ValueError("SYNTHETIC STARTUP METADATA FAILURE")

    def track_producer(coroutine, *args, **kwargs):
        task = original(coroutine, *args, **kwargs)
        if getattr(coroutine, "cr_code", None) is SessionRunManager._produce.__code__:
            created.append(task)
        return task

    runner = SyntheticRunner()
    runner.agent = BrokenAgent()
    key = SessionKey("app", "user", "startup-metadata")
    try:
        with monkeypatch.context() as patch:
            patch.setattr(loop, "create_task", track_producer)
            with pytest.raises(ValueError, match="SYNTHETIC STARTUP METADATA"):
                await start(manager, key, runner)
        assert await manager.store.list_runs(key) == []
        assert not created and not manager._tasks and not runner.called
        assert not manager._lifecycle_operations
        assert not fences._entries and not fences._open_fds
        retry = await start(manager, key)
        assert (await terminal(manager.store, retry.run_id)).status is RunStatus.COMPLETED
    finally:
        await asyncio.gather(*created, return_exceptions=True)
        await manager.shutdown()


@pytest.mark.asyncio
async def test_canonical_filename_pins_relative_cwd_and_case_alias(tmp_path, monkeypatch):
    folder = tmp_path / "first"
    folder.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(folder)
    first = SQLiteRunStore("runs.db")
    await first.initialize()
    monkeypatch.chdir(other)
    alias = str(folder / "runs.db")
    if os.name == "nt":
        alias = alias.swapcase()
    second = SQLiteRunStore(alias)
    await second.initialize()
    try:
        assert first.lifecycle_lock_identity() == second.lifecycle_lock_identity()
        await _brief_lock(first, SessionKey("app", "user", "cwd"))
        assert not (other / ".runs.db.lifecycle").exists()
    finally:
        await first.close()
        await second.close()


@pytest.mark.asyncio
async def test_database_hardlink_is_not_a_second_independent_fence(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs.db")
    await store.initialize()
    alias = tmp_path / "runs-alias.db"
    try:
        os.link(tmp_path / "runs.db", alias)
        with pytest.raises(RuntimeError, match="hardlink"):
            store.lifecycle_lock_identity()
        assert not (tmp_path / ".runs.db.lifecycle").exists()
    finally:
        alias.unlink(missing_ok=True)
        await store.close()
