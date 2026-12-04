"""Host cache paths and legacy membership stay authorized through native actions.

Native callbacks below are boundary stand-ins. Existing engine action tests
exercise SoulRun results; these tests never run a model or provider.
"""
from __future__ import annotations
from contextlib import closing

import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
from types import ModuleType, SimpleNamespace

from httpx2 import ASGITransport, AsyncClient
import pytest

from soulbot.agents import BaseAgent
from soulbot.engine_identity import EngineOwnershipError, claim_context, engine_session_lock
from soulbot.runs import SQLiteRunStore, SessionRunManager
from soulbot.server.api_server import create_app
from soulbot.server.routes import engine_actions, engine_view, sessions
from soulbot.sessions import DatabaseSessionService, InMemorySessionService


APP, SID, USER, OTHER = "cache_guard130", "same-public-sid", "alice", "bob"
KEY = "synthetic-host-admission130-key-000000000"
BASE = f"/apps/{APP}/users/{USER}/sessions/{SID}"


class NeverRun(BaseAgent):
    async def _run_async_impl(self, ctx):
        raise AssertionError("No Agent/model/provider may run in these tests")
        yield


def _json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _digest(path):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in path.iterdir() if p.is_file()}


def _junction(path, target):
    if os.name == "nt":
        result = subprocess.run([str(Path(os.environ["SYSTEMROOT"]) / "System32/cmd.exe"),
                                 "/d", "/c", "mklink", "/J", str(path), str(target)],
                                capture_output=True, timeout=10)
        assert result.returncode == 0, result.stderr.decode(errors="replace")
        assert path.lstat().st_file_attributes & 0x400
    else:
        path.symlink_to(target, target_is_directory=True)


@asynccontextmanager
async def _case(tmp_path, monkeypatch, backend="memory", *, legacy=True):
    monkeypatch.setenv("SOULBOT_API_KEY", KEY)
    managed = tmp_path / "managed"
    managed.mkdir()
    root = managed / APP / "soulrun_aiap"
    cache = root / ".execution_cache" / "1"
    _json(cache / "_index.json", {"session_id": SID, "trace_id": "trace130", "run_state": "RUNNING"})
    life = {"session_id": SID, "trace_id": "trace130"}
    if not legacy:
        life["user_id"] = USER
    _json(cache / "_host_lifecycle.json", life)
    (cache / "_final_user_answer.txt").write_text("synthetic-owned-final", encoding="utf-8")
    service = (InMemorySessionService() if backend == "memory"
               else DatabaseSessionService(str(tmp_path / "sessions.db")))
    manager = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    agent = NeverRun(name=APP)
    app = create_app(agents_dir=managed, agents={APP: agent}, session_service=service,
                     run_manager=manager, dev_ui=False)
    runtime = app.state.soulbot_runtime
    runtime.engine_dirs[APP] = root
    calls = []

    def native(target, by="human"):
        calls.append(Path(target))
        return {"status": "ENDED", "stop_id": "s-130", "run_state": "ABANDONED"}

    prepare = ModuleType("prepare_cache")
    prepare._read_lifecycle = lambda target: json.loads((target / "_host_lifecycle.json").read_text(encoding="utf-8"))
    stop_state = SimpleNamespace(stop_status=lambda target: {"open": True, "stop_id": "s-130"})
    stop_flow = SimpleNamespace(end_stopped_run=native)
    monkeypatch.setitem(sys.modules, "prepare_cache", prepare)
    monkeypatch.setattr(engine_actions, "_stop_modules", lambda: (stop_state, stop_flow))
    monkeypatch.setattr(sessions, "_end_stopped_engine_run", native)
    monkeypatch.setattr(engine_view, "_stop_state_for", lambda root: None)
    from soulbot.models.acp_llm import ACPLlm

    async def retire(**kwargs):
        pass

    monkeypatch.setattr(ACPLlm, "retire_session_bindings", retire)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://host130",
                           headers={"X-SoulBot-API-Key": KEY}) as client:
        assert (await client.post(f"/apps/{APP}/users/{USER}/sessions", json={"session_id": SID})).status_code == 200
        try:
            yield SimpleNamespace(client=client, service=service, root=root, cache=cache,
                                  calls=calls, native=native, stop_flow=stop_flow, agent=agent,
                                  runtime=runtime, path=tmp_path)
        finally:
            await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["data_root", "cache_root", "cache", "inside_cache"])
@pytest.mark.parametrize("action", ["end", "delete"])
async def test_host_rejects_logical_directory_links(tmp_path, monkeypatch, shape, action):
    async with _case(tmp_path, monkeypatch, legacy=False) as case:
        import shutil

        outside = tmp_path / "outside" / "run"
        shutil.copytree(case.cache, outside)
        if shape == "data_root":
            outside = tmp_path / "outside" / "engine"
            shutil.copytree(case.root, outside)
            shutil.rmtree(case.root)
            _junction(case.root, outside)
            foreign = outside / ".execution_cache" / "1"
        elif shape == "cache_root":
            shutil.rmtree(case.root / ".execution_cache")
            target = tmp_path / "outside" / "caches"
            target.mkdir()
            shutil.move(str(outside), str(target / "1"))
            _junction(case.root / ".execution_cache", target)
            foreign = target / "1"
        else:
            foreign = outside
            if shape == "inside_cache":
                # A same-root alias is still rejected. Keep its target out of
                # the numeric-cache enumeration so it is not independently a
                # legitimate latest run for this exact owner/session.
                foreign = case.root / "unselected-target"
                shutil.copytree(outside, foreign)
            shutil.rmtree(case.cache)
            _junction(case.cache, foreign)
        before = _digest(foreign)
        assert (await case.client.post(BASE + "/engine/stopped/end", headers={"X-SoulBot-API-Key": "wrong"})).status_code == 401
        view = await case.client.get(BASE + "/engine/runs/1/view")
        assert view.status_code == 404
        listing = await case.client.get(BASE + "/engine/runs")
        assert listing.status_code == 200
        assert all(row["cache_name"] != "1" for row in listing.json())
        response = (await case.client.post(BASE + "/engine/stopped/end") if action == "end"
                    else await case.client.delete(BASE, params={"end_stopped": "true"}))
        assert response.status_code == (404 if action == "end" else 200)
        assert case.calls == []
        assert _digest(foreign) == before
        if shape == "data_root":
            assert not (outside.parent / ".soulbot_engine_sessions").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["_index.json", "_host_lifecycle.json", "_final_user_answer.txt", "_evidence.json"])
async def test_host_rejects_linked_input_files(tmp_path, monkeypatch, name):
    async with _case(tmp_path, monkeypatch, legacy=False) as case:
        target = tmp_path / "outside-file"
        path = case.cache / name
        if not path.exists():
            path.write_text("[]", encoding="utf-8")
        target.write_bytes(path.read_bytes())
        path.unlink()
        # Hardlinks need no privileged Windows symlink entitlement and expose
        # the same unowned file alias. Directory junction cases run above.
        os.link(target, path)
        before = target.read_bytes()
        response = await case.client.get(BASE + "/engine/runs/1/view")
        if name in {"_index.json", "_host_lifecycle.json"}:
            assert response.status_code == 404
        else:
            assert response.status_code == 200
            assert response.json()["final_answer" if name.startswith("_final") else "evidence"] is None
        if name in {"_index.json", "_host_lifecycle.json"}:
            assert (await case.client.post(BASE + "/engine/stopped/end")).status_code == 404
            assert case.calls == []
        assert target.read_bytes() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["_index.lock", "_terminal_facts.json", "_public"])
async def test_native_entry_rejects_linked_write_components(tmp_path, monkeypatch, name):
    async with _case(tmp_path, monkeypatch, legacy=False) as case:
        target = tmp_path / "outside-component"
        path = case.cache / name
        if name == "_public":
            target.mkdir()
            (target / "ended.txt").write_text("synthetic-external-body", encoding="utf-8")
            _junction(path, target)
            before = _digest(target)
        else:
            target.write_text("synthetic-external-body", encoding="utf-8")
            os.link(target, path)
            before = target.read_bytes()
        assert (await case.client.post(BASE + "/engine/stopped/end")).status_code == 404
        assert (await case.client.delete(BASE, params={"end_stopped": "true"})).status_code == 200
        assert case.calls == []
        assert (_digest(target) if name == "_public" else target.read_bytes()) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["end", "delete"])
async def test_host_revalidates_cache_link_after_action_lock_wait(tmp_path, monkeypatch, action):
    async with _case(tmp_path, monkeypatch, legacy=False) as case:
        waiting = asyncio.Event()

        @asynccontextmanager
        async def observed_lock(root, sid):
            waiting.set()
            async with engine_session_lock(root, sid):
                yield

        if action == "end":
            monkeypatch.setattr(engine_actions, "engine_session_lock", observed_lock)
            lock = engine_session_lock(case.root, SID)
        else:
            original = case.service.session_run_lock

            @asynccontextmanager
            async def observed_run_lock(*args):
                waiting.set()
                async with original(*args):
                    yield

            monkeypatch.setattr(case.service, "session_run_lock", observed_run_lock)
            lock = original(APP, USER, SID)
        async with lock:
            operation = asyncio.create_task(case.client.post(BASE + "/engine/stopped/end") if action == "end"
                                            else case.client.delete(BASE, params={"end_stopped": "true"}))
            await asyncio.wait_for(waiting.wait(), 2)
            import shutil

            outside = tmp_path / "late-outside-cache"
            shutil.move(str(case.cache), str(outside))
            _junction(case.cache, outside)
            before = _digest(outside)
        assert (await asyncio.wait_for(operation, 3)).status_code == (404 if action == "end" else 200)
        assert case.calls == []
        assert _digest(outside) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["memory", "sqlite"])
@pytest.mark.parametrize("action", ["end", "delete", "claim"])
async def test_legacy_waiter_rechecks_membership_inside_admission(tmp_path, monkeypatch, backend, action):
    async with _case(tmp_path, monkeypatch, backend) as case:
        observed = asyncio.Event()
        waiting_engine = asyncio.Event()
        reader = case.service.get_session_users

        async def read(*args):
            value = await reader(*args)
            observed.set()
            return value

        monkeypatch.setattr(case.service, "get_session_users", read)

        @asynccontextmanager
        async def observed_engine_lock(root, sid):
            waiting_engine.set()
            async with engine_session_lock(root, sid):
                yield

        import soulbot.engine_identity as identity
        monkeypatch.setattr(engine_actions, "engine_session_lock", observed_engine_lock)
        monkeypatch.setattr(identity, "engine_session_lock", observed_engine_lock)

        async def invoke():
            if action == "claim":
                case.agent._engine_data_root = case.root
                session = await case.service.get_session(APP, USER, SID)
                try:
                    await claim_context(SimpleNamespace(agent=case.agent, session=session,
                                                        session_service=case.service, run_config=None))
                except EngineOwnershipError:
                    return "ownership_conflict"
                return "claimed"
            if action == "end":
                return (await case.client.post(BASE + "/engine/stopped/end")).status_code
            return (await case.client.delete(BASE, params={"end_stopped": "true"})).status_code

        lock = (case.service.session_run_lock(APP, USER, SID) if action == "delete"
                else engine_session_lock(case.root, SID))
        async with lock:
            task = asyncio.create_task(invoke())
            # End/claim now read only after the held Engine fence. Delete's
            # advisory preflight still reads before the execution fence.
            if action == "delete":
                await asyncio.wait_for(observed.wait(), 2)
            else:
                await asyncio.wait_for(waiting_engine.wait(), 2)
            assert not task.done()
            assert (await case.client.post(f"/apps/{APP}/users/{OTHER}/sessions", json={"session_id": SID})).status_code == 200
        result = await asyncio.wait_for(task, 3)
        assert result == {"end": 404, "delete": 200, "claim": "ownership_conflict"}[action]
        assert case.calls == []
        assert await case.service.get_session(APP, OTHER, SID) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["memory", "sqlite"])
@pytest.mark.parametrize("action", ["end", "delete"])
async def test_membership_cannot_change_after_fresh_read_until_native_settles(tmp_path, monkeypatch, backend, action):
    async with _case(tmp_path, monkeypatch, backend) as case:
        entered, release = threading.Event(), threading.Event()

        def native(target, by="human"):
            entered.set()
            assert release.wait(3)
            case.calls.append(Path(target))
            return {"status": "ENDED", "stop_id": "s-130", "run_state": "ABANDONED"}

        case.stop_flow.end_stopped_run = native
        monkeypatch.setattr(sessions, "_end_stopped_engine_run", native)
        operation = asyncio.create_task(case.client.post(BASE + "/engine/stopped/end") if action == "end"
                                        else case.client.delete(BASE, params={"end_stopped": "true"}))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            create_other = asyncio.create_task(case.client.post(f"/apps/{APP}/users/{OTHER}/sessions", json={"session_id": SID}))
            await asyncio.sleep(0.06)
            assert not create_other.done(), "same-SID create crossed the native mutation admission"
            assert await case.service.get_session_users(APP, SID) == {USER}
        finally:
            release.set()
        assert (await asyncio.wait_for(operation, 3)).status_code == 200
        assert (await asyncio.wait_for(create_other, 3)).status_code == 200
        assert len(case.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["memory", "sqlite"])
async def test_explicit_owner_remains_authorized_with_shared_public_sid(tmp_path, monkeypatch, backend):
    async with _case(tmp_path, monkeypatch, backend, legacy=False) as case:
        assert (await case.client.post(f"/apps/{APP}/users/{OTHER}/sessions", json={"session_id": SID})).status_code == 200
        assert (await case.client.get(BASE + "/engine/runs/1/view")).json()["final_answer"] == "synthetic-owned-final"
        response = await case.client.post(BASE + "/engine/stopped/end")
        assert response.status_code == 200
        assert response.json() == {"status": "ENDED", "cache_name": "1", "stop_id": "s-130", "run_state": "ABANDONED"}
        assert case.calls == [case.cache]


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["memory", "sqlite"])
async def test_builtin_direct_crud_shares_membership_and_cancelled_waiters_release(tmp_path, backend):
    service = (InMemorySessionService() if backend == "memory"
               else DatabaseSessionService(str(tmp_path / "direct.db")))
    await service.create_session(APP, USER, agent_name=APP, session_id=SID)
    entered, release = asyncio.Event(), asyncio.Event()

    async def holder():
        async with service.session_membership_lock(APP, SID):
            # Reentry is same-task only, as with History commits.
            async with service.session_membership_lock(APP, SID):
                entered.set()
                await release.wait()

    hold = asyncio.create_task(holder())
    await entered.wait()
    create = asyncio.create_task(service.create_session(APP, OTHER, agent_name=APP, session_id=SID))
    delete = asyncio.create_task(service.delete_session(APP, USER, SID))
    try:
        await asyncio.sleep(0.04)
        assert not create.done() and not delete.done()
        create.cancel()
        with pytest.raises(asyncio.CancelledError):
            await create
        assert await service.get_session_users(APP, SID) == {USER}
    finally:
        release.set()
        await hold
    await asyncio.wait_for(delete, 2)
    await asyncio.wait_for(service.create_session(APP, OTHER, agent_name=APP, session_id=SID), 2)
    assert await service.get_session_users(APP, SID) == {OTHER}


@pytest.mark.asyncio
async def test_sqlite_membership_fence_is_cross_process_bounded_and_has_no_ddl(tmp_path):
    service = DatabaseSessionService(str(tmp_path / "members.db"))
    await service.create_session(APP, USER, agent_name=APP, session_id=SID)
    with closing(sqlite3.connect(service.db_path)) as db, db:
        schema = db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall()
    source = '''
import asyncio, sys
from soulbot.sessions import DatabaseSessionService
async def main():
    svc = DatabaseSessionService(sys.argv[1])
    async with svc.session_membership_lock(sys.argv[2], sys.argv[3]):
        print('MEMBERSHIP_LOCKED130', flush=True)
        await asyncio.Event().wait()
asyncio.run(main())
'''
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-B", "-X", "utf8", "-c", source, service.db_path, APP, SID,
        cwd=tmp_path, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    waiter = None
    directory = tmp_path / ".members.db.history-commit.membership.lifecycle"
    before = {p.name: p.stat().st_ino for p in directory.iterdir()}
    try:
        assert (await asyncio.wait_for(process.stdout.readline(), 8)).strip() == b"MEMBERSHIP_LOCKED130"
        other = DatabaseSessionService(service.db_path)
        waiter = asyncio.create_task(other.create_session(APP, OTHER, agent_name=APP, session_id=SID))
        await asyncio.sleep(0.06)
        assert not waiter.done()
        assert await service.get_session_users(APP, SID) == {USER}
    finally:
        if process.returncode is None:
            process.kill()
        await process.communicate()
    assert waiter is not None
    await asyncio.wait_for(waiter, 3)
    assert {p.name: p.stat().st_ino for p in directory.iterdir()} == before
    assert len(before) <= 256
    assert all(len(name) == 7 and name.endswith(".lock") for name in before)
    with closing(sqlite3.connect(service.db_path)) as db, db:
        assert db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall() == schema


@pytest.mark.asyncio
async def test_relative_claim_preserves_canonical_owner_binding(tmp_path, monkeypatch):
    from soulbot.engine_identity import binding_user

    monkeypatch.chdir(tmp_path)
    service = InMemorySessionService()
    session = await service.create_session(APP, USER, agent_name=APP, session_id=SID)
    root = Path("agent/soulrun_aiap")
    await claim_context(SimpleNamespace(agent=SimpleNamespace(_engine_data_root=root), session=session,
                                       session_service=service, run_config=None))
    assert binding_user(root, SID, APP) == USER
