"""Public History admission reserves membership before exposing History.

These tests use synthetic Session data and never call a model or provider.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import os
import sys
import threading

import pytest

from soulbot.sessions import DatabaseSessionService, InMemorySessionService
from soulbot.sessions.base_session_service import BaseSessionService
from soulbot.sessions.history_commit import history_commit_lock


APP, USER, OTHER, SID = "history133", "alice", "bob", "same-sid"


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
@pytest.mark.parametrize("operation", ["create", "delete"])
async def test_public_history_same_task_crud_progresses_with_independent_delete(
    tmp_path, backend, operation,
):
    """B signals before M: after the fix B must wait there, not inside H."""
    history_entered, member_attempted, proceed = (
        asyncio.Event(), asyncio.Event(), asyncio.Event()
    )
    events = []
    base = InMemorySessionService if backend == "memory" else DatabaseSessionService

    class Observed(base):
        @asynccontextmanager
        async def session_membership_lock(self, app_name, session_id):
            if asyncio.current_task().get_name() == "independent-delete133":
                events.append("B_attempts_membership")
                member_attempted.set()
            async with super().session_membership_lock(app_name, session_id):
                yield

    service = Observed() if backend == "memory" else Observed(str(tmp_path / "sessions.db"))
    if operation == "delete":
        await service.create_session(APP, USER, agent_name="Agent", session_id=SID)

    async def owner():
        async with service.session_history_lock(APP, USER, SID):
            events.append("A_owns_public_history")
            history_entered.set()
            await proceed.wait()
            events.append("A_starts_same_task_" + operation)
            if operation == "create":
                await service.create_session(APP, USER, agent_name="Agent", session_id=SID)
            else:
                await service.delete_session(APP, USER, SID)
            events.append("A_completed_same_task_" + operation)

    async def independent():
        await service.delete_session(APP, USER, SID)
        events.append("B_completed_delete")

    owning = asyncio.create_task(owner(), name="public-history-owner133")
    deleting = None
    try:
        await asyncio.wait_for(history_entered.wait(), 3)
        deleting = asyncio.create_task(independent(), name="independent-delete133")
        await asyncio.wait_for(member_attempted.wait(), 3)
        proceed.set()
        done, _ = await asyncio.wait({owning, deleting}, timeout=1)
        assert owning in done and deleting in done, events
        owning.result()
        deleting.result()
        assert events.index("A_completed_same_task_" + operation) < events.index("B_completed_delete")
        assert await service.get_session(APP, USER, SID) is None
    finally:
        proceed.set()
        tasks = [task for task in (owning, deleting) if task is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _service(tmp_path, backend):
    return (InMemorySessionService() if backend == "memory"
            else DatabaseSessionService(str(tmp_path / "sessions.db")))


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
async def test_public_history_reserves_membership_for_other_users(tmp_path, backend):
    service = _service(tmp_path, backend)
    entered, release, attempted = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def holder():
        async with service.session_history_lock(APP, USER, SID):
            entered.set()
            await release.wait()

    async def create_other():
        attempted.set()
        await service.create_session(APP, OTHER, agent_name="Agent", session_id=SID)

    holding = asyncio.create_task(holder())
    creating = None
    try:
        await asyncio.wait_for(entered.wait(), 3)
        creating = asyncio.create_task(create_other())
        await asyncio.wait_for(attempted.wait(), 3)
        await asyncio.sleep(0.05)
        assert not creating.done(), "public History exposed H without reserving same-SID membership"
        assert await service.get_session_users(APP, SID) == set()
    finally:
        release.set()
        await holding
        if creating is not None:
            await asyncio.wait_for(creating, 3)
    assert await service.get_session_users(APP, SID) == {OTHER}


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
@pytest.mark.parametrize("operation", ["create", "delete", "history", "membership"])
async def test_public_history_rejects_inherited_child_admission(tmp_path, backend, operation):
    service = _service(tmp_path, backend)

    async def child():
        if operation == "create":
            await service.create_session(APP, OTHER, agent_name="Agent", session_id=SID)
        elif operation == "delete":
            await service.delete_session(APP, USER, SID)
        elif operation == "history":
            async with service.session_history_lock(APP, OTHER, SID):
                pytest.fail("child inherited History admission")
        else:
            async with service.session_membership_lock(APP, SID):
                pytest.fail("child inherited membership admission")

    async with service.session_history_lock(APP, USER, SID):
        with pytest.raises(RuntimeError, match="child task cannot inherit"):
            await asyncio.create_task(child())
    await service.create_session(APP, OTHER, agent_name="Agent", session_id=SID)
    assert await service.get_session_users(APP, SID) == {OTHER}


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
async def test_cancelled_public_history_membership_waiter_releases_cleanly(tmp_path, backend):
    service = _service(tmp_path, backend)
    entered, release = asyncio.Event(), asyncio.Event()

    async def holder():
        async with service.session_history_lock(APP, USER, SID):
            entered.set()
            await release.wait()

    async def waiting():
        async with service.session_history_lock(APP, OTHER, SID):
            pytest.fail("cancelled public History waiter acquired admission")

    holding = asyncio.create_task(holder())
    waiter = None
    try:
        await asyncio.wait_for(entered.wait(), 3)
        waiter = asyncio.create_task(waiting())
        await asyncio.sleep(0.05)
        assert not waiter.done()
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
    finally:
        release.set()
        await holding
        if waiter is not None:
            await asyncio.gather(waiter, return_exceptions=True)
    await asyncio.wait_for(service.create_session(APP, OTHER, agent_name="Agent", session_id=SID), 3)


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
async def test_cancelled_public_history_wait_rolls_back_reserved_membership(tmp_path, backend):
    """Exercise cancellation between M and H, using a lower fence as a gate."""
    raw_entered, release, reserved = asyncio.Event(), asyncio.Event(), asyncio.Event()
    base = InMemorySessionService if backend == "memory" else DatabaseSessionService

    class Observed(base):
        @asynccontextmanager
        async def session_membership_lock(self, app_name, session_id):
            async with super().session_membership_lock(app_name, session_id):
                if asyncio.current_task().get_name() == "history-waiter133":
                    reserved.set()
                yield

    service = Observed() if backend == "memory" else Observed(str(tmp_path / "sessions.db"))
    await service.create_session(APP, USER, agent_name="Agent", session_id=SID)
    namespace, path = service._history_commit_identity()

    async def raw_holder():
        async with history_commit_lock(namespace, path, APP, USER, SID):
            raw_entered.set()
            await release.wait()

    async def waiting():
        async with service.session_history_lock(APP, USER, SID):
            pytest.fail("cancelled History waiter crossed its lower fence")

    async def probe_membership():
        async with service.session_membership_lock(APP, SID):
            pass

    holding = asyncio.create_task(raw_holder())
    waiter = None
    try:
        await asyncio.wait_for(raw_entered.wait(), 3)
        waiter = asyncio.create_task(waiting(), name="history-waiter133")
        await asyncio.wait_for(reserved.wait(), 3)
        assert not waiter.done()
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        # H is still occupied: cancellation must already have returned M.
        await asyncio.wait_for(probe_membership(), 3)
    finally:
        release.set()
        await holding
        if waiter is not None:
            await asyncio.gather(waiter, return_exceptions=True)
    await service.delete_session(APP, USER, SID)


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
async def test_failed_history_admission_rolls_back_reserved_membership(tmp_path, monkeypatch, backend):
    from soulbot.sessions import history_commit

    service = _service(tmp_path, backend)
    await service.create_session(APP, USER, agent_name="Agent", session_id=SID)
    namespace, _ = service._history_commit_identity()
    original = history_commit.history_commit_lock

    @asynccontextmanager
    async def failing(identity, *args):
        if identity == namespace:
            raise OSError("synthetic History fence failure")
        async with original(identity, *args):
            yield

    with monkeypatch.context() as patch:
        patch.setattr(history_commit, "history_commit_lock", failing)
        with pytest.raises(OSError, match="synthetic History fence"):
            async with service.session_history_lock(APP, USER, SID):
                pytest.fail("failed History fence exposed its body")
    await asyncio.wait_for(service.delete_session(APP, USER, SID), 3)


async def test_sqlite_public_history_reentry_uses_other_canonical_service(tmp_path):
    (tmp_path / "alias").mkdir()
    service = DatabaseSessionService(str(tmp_path / "sessions.db"))
    other = DatabaseSessionService(os.path.join(str(tmp_path), "alias", "..", "sessions.db"))
    await service.create_session(APP, USER, agent_name="Agent", session_id=SID)
    async with service.session_history_lock(APP, USER, SID):
        await other.delete_session(APP, USER, SID)
        await other.create_session(APP, USER, agent_name="Agent", session_id=SID)
    assert await service.get_session_users(APP, SID) == {USER}


def test_sqlite_public_history_membership_coordinates_instances_and_loops(tmp_path):
    entered, attempted, finished, release = (threading.Event() for _ in range(4))
    errors = []
    database = str(tmp_path / "sessions.db")

    def worker(holder):
        async def run():
            service = DatabaseSessionService(database)
            if holder:
                async with service.session_history_lock(APP, USER, SID):
                    entered.set()
                    if not await asyncio.to_thread(release.wait, 5):
                        raise TimeoutError("test did not release public History")
            else:
                attempted.set()
                await service.create_session(APP, OTHER, agent_name="Agent", session_id=SID)
                finished.set()
        try:
            asyncio.run(run())
        except BaseException as exc:
            errors.append(exc)

    holder = threading.Thread(target=worker, args=(True,), daemon=True)
    waiter = threading.Thread(target=worker, args=(False,), daemon=True)
    holder.start()
    try:
        assert entered.wait(3)
        waiter.start()
        assert attempted.wait(3)
        assert not finished.wait(0.1), "another loop changed same-SID membership under public History"
    finally:
        release.set()
        holder.join(5)
        if waiter.ident is not None:
            waiter.join(5)
    assert not holder.is_alive() and not waiter.is_alive()
    assert not errors
    assert finished.is_set()


async def test_sqlite_public_history_membership_is_cross_process(tmp_path):
    service = DatabaseSessionService(str(tmp_path / "sessions.db"))
    await service.create_session(APP, USER, agent_name="Agent", session_id=SID)
    release = tmp_path / "release-child"
    source = '''
import asyncio, sys
from pathlib import Path
from soulbot.sessions import DatabaseSessionService
async def main():
    service = DatabaseSessionService(sys.argv[1])
    async with service.session_history_lock(sys.argv[2], sys.argv[3], sys.argv[4]):
        print('PUBLIC_HISTORY133', flush=True)
        while not Path(sys.argv[5]).exists():
            await asyncio.sleep(0.01)
asyncio.run(main())
'''
    directories = [tmp_path / ".sessions.db.history-commit.lifecycle",
                   tmp_path / ".sessions.db.history-commit.membership.lifecycle"]
    before = {str(path): path.stat().st_ino for directory in directories for path in directory.iterdir()}
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-B", "-X", "utf8", "-c", source, service.db_path, APP, USER, SID, str(release),
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path),
                          "PYTHONDONTWRITEBYTECODE": "1"},
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    creating = None
    try:
        assert (await asyncio.wait_for(process.stdout.readline(), 10)).strip() == b"PUBLIC_HISTORY133"
        creating = asyncio.create_task(service.create_session(APP, OTHER, agent_name="Agent", session_id=SID))
        await asyncio.sleep(0.08)
        assert not creating.done(), "another process changed membership under public History"
        assert await service.get_session_users(APP, SID) == {USER}
        release.write_text("release", encoding="utf-8")
        _, stderr = await asyncio.wait_for(process.communicate(), 10)
        assert process.returncode == 0, stderr.decode(errors="replace")
        await asyncio.wait_for(creating, 3)
    finally:
        release.write_text("release", encoding="utf-8")
        if process.returncode is None:
            process.kill()
            await process.communicate()
        if creating is not None:
            await asyncio.gather(creating, return_exceptions=True)
    assert await service.get_session_users(APP, SID) == {USER, OTHER}
    after = {str(path): path.stat().st_ino for directory in directories for path in directory.iterdir()}
    assert all(after[name] == inode for name, inode in before.items())
    assert all(len(list(directory.iterdir())) <= 256 for directory in directories)


async def test_legacy_custom_backend_keeps_nonabstract_membership_extension():
    calls = []

    class Legacy(BaseSessionService):
        # Older integrations need not call the newer Base __init__.
        def __init__(self):
            pass

        async def create_session(self, *args, **kwargs):
            raise NotImplementedError

        async def get_session(self, *args, **kwargs):
            return None

        async def list_sessions(self, *args, **kwargs):
            return []

        async def delete_session(self, *args, **kwargs):
            pass

        @asynccontextmanager
        async def session_membership_lock(self, app_name, session_id):
            calls.append("membership-enter")
            async with super().session_membership_lock(app_name, session_id):
                yield
            calls.append("membership-exit")

    service = Legacy()
    assert "session_membership_lock" not in BaseSessionService.__abstractmethods__
    async with service.session_history_lock(APP, USER, SID):
        calls.append("history-body")
        async with service.session_history_lock(APP, USER, SID):
            calls.append("same-task-reentry")
    assert calls == ["membership-enter", "history-body", "membership-enter",
                     "same-task-reentry", "membership-exit", "membership-exit"]
