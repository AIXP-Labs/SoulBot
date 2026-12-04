"""Full Host user ownership before native cache reads/actions/preparation."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from tests._journal_seed import _owned_journal_lifetime as _owned_journal_lifetime

from tests.test_server.test_engine_actions_api import (
    APP, BASE, END, SESSION, USER, _stopped,
    agents_dir as agents_dir, client as client, engine as engine,
    stop_engine as stop_engine,
)


def _digest(cache):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in cache.iterdir() if p.is_file()}


def _other(client):
    assert client.post(f"/apps/{APP}/users/other/sessions", json={"session_id": SESSION}).status_code == 200
    return BASE.replace(f"/users/{USER}/", "/users/other/")


def test_routes_list_and_view_exclude_other_users_cache(client, stop_engine, agents_dir):
    cache = _stopped(stop_engine, agents_dir)
    other = _other(client)
    assert len(client.get(BASE + "/engine/runs").json()) == 1
    assert client.get(other + "/engine/runs").json() == []
    assert client.get(other + f"/engine/runs/{cache.name}/view").status_code == 404
    assert client.get(other + f"/engine/runs/{cache.name}/reports/" + "a" * 64).status_code == 404


def test_routes_end_foreign_owner_is_rejected_before_native_write(client, stop_engine, agents_dir):
    cache = _stopped(stop_engine, agents_dir)
    other = _other(client)
    before = _digest(cache)
    result = client.post(other + "/engine/stopped/end")
    assert result.status_code == 404
    assert _digest(cache) == before
    assert client.post(END).status_code == 200


def test_routes_delete_foreign_host_session_keeps_native_cache(client, stop_engine, agents_dir):
    cache = _stopped(stop_engine, agents_dir)
    other = _other(client)
    before = _digest(cache)
    assert client.delete(other + "?end_stopped=true").status_code == 200
    assert _digest(cache) == before
    assert client.get(BASE).status_code == 200


def test_new_execution_rejects_conflict_before_run_registration(client, stop_engine, agents_dir):
    cache = _stopped(stop_engine, agents_dir)
    other = _other(client)
    before = _digest(cache)
    result = client.post("/runs", json={"app_name": APP, "user_id": "other", "session_id": SESSION,
                                      "new_message": {"parts": [{"text": "SYNTHETIC never dispatched"}]}})
    assert result.status_code == 409
    assert result.json()["detail"]["code"] == "ENGINE_SESSION_OWNERSHIP_CONFLICT"
    assert client.get(other + "/runs").json() == []
    assert _digest(cache) == before


def test_legacy_owner_is_proved_only_for_unique_host_user(client, stop_engine, agents_dir):
    cache = _stopped(stop_engine, agents_dir)
    path = cache / "_host_lifecycle.json"
    life = json.loads(path.read_text(encoding="utf-8"))
    life.pop("user_id")
    path.write_text(json.dumps(life), encoding="utf-8")
    assert len(client.get(BASE + "/engine/runs").json()) == 1
    other = _other(client)
    before = _digest(cache)
    assert client.get(BASE + "/engine/runs").json() == []
    assert client.get(other + "/engine/runs").json() == []
    assert client.post(END).status_code == 404
    assert _digest(cache) == before


@pytest.mark.asyncio
async def test_claim_conflicting_user_fails_without_touching_native_cache(tmp_path):
    from soulbot.engine_identity import EngineOwnershipError, claim_context
    from soulbot.sessions import InMemorySessionService
    service = InMemorySessionService()
    root = tmp_path / ".soulrun_cache"
    root.mkdir()
    agent = SimpleNamespace(engine_backend="soulrun", _engine_data_root=root)
    sessions = [await service.create_session("app", u, agent_name="a", session_id="same") for u in ("alice", "bob")]
    contexts = [SimpleNamespace(agent=agent, session=s, session_service=service, run_config=None) for s in sessions]
    outcomes = await asyncio.gather(*(claim_context(ctx) for ctx in contexts), return_exceptions=True)
    assert sum(x is None for x in outcomes) == 1
    assert sum(isinstance(x, EngineOwnershipError) for x in outcomes) == 1
    assert not (root / ".execution_cache").exists()
    await claim_context(contexts[0])


@pytest.mark.asyncio
async def test_claim_legacy_unique_binding_remains_owned_when_another_session_is_created(tmp_path):
    from soulbot.engine_identity import EngineOwnershipError, binding_user, claim_context
    from soulbot.sessions import InMemorySessionService
    service = InMemorySessionService()
    session = await service.create_session("app", "alice", agent_name="a", session_id="same")
    root = tmp_path / ".soulrun_cache"
    cache = root / ".execution_cache/1"
    cache.mkdir(parents=True)
    (cache / "_index.json").write_text(json.dumps({"session_id": "same"}), encoding="utf-8")
    (cache / "_host_lifecycle.json").write_text("{}", encoding="utf-8")
    before = _digest(cache)
    agent = SimpleNamespace(engine_backend="soulrun", _engine_data_root=root)
    ctx = SimpleNamespace(agent=agent, session=session, session_service=service, run_config=None)
    await claim_context(ctx)
    assert binding_user(root, "same", "app") == "alice"
    other = await service.create_session("app", "bob", agent_name="a", session_id="same")
    with pytest.raises(EngineOwnershipError):
        await claim_context(SimpleNamespace(agent=agent, session=other, session_service=service, run_config=None))
    assert _digest(cache) == before
    await claim_context(ctx)


def test_cancel_callback_rejects_explicit_wrong_user(stop_engine, agents_dir):
    from soulbot.engine_hooks import build_engine_cancel_callback
    cache = _stopped(stop_engine, agents_dir)
    callback = build_engine_cancel_callback(agents_dir / APP / "soulrun_aiap")
    before = _digest(cache)
    outcome = callback(session_id=SESSION, user_id="other", run_id="synthetic-other", error_code="RUN_CANCELLED")
    assert outcome["action"] == "identity_mismatch"
    assert outcome["rotate_provider_session"] is False
    assert _digest(cache) == before


@pytest.mark.asyncio
async def test_session_owner_query_is_exact_for_both_builtin_services(tmp_path):
    from soulbot.sessions import DatabaseSessionService, InMemorySessionService
    for service in (InMemorySessionService(), DatabaseSessionService(str(tmp_path / "sessions.db"))):
        await service.create_session("app", "alice", agent_name="a", session_id="same")
        await service.create_session("app", "bob", agent_name="b", session_id="same")
        await service.create_session("other", "charlie", agent_name="a", session_id="same")
        assert await service.get_session_users("app", "same") == {"alice", "bob"}
        assert await service.get_session_users("app", "missing") == set()


@pytest.mark.asyncio
async def test_agent_entry_rejects_before_callback_or_executor_prepare(tmp_path):
    from soulbot.agents import BaseAgent
    from soulbot.agents.invocation_context import InvocationContext
    from soulbot.engine_identity import EngineOwnershipError
    from soulbot.events import Event
    from soulbot.sessions import InMemorySessionService

    reached = []

    class NativeEntry(BaseAgent):
        async def _run_async_impl(self, ctx):
            reached.append(ctx.session.user_id)
            yield Event(author=self.name, invocation_id=ctx.invocation_id)

    def before(ctx):
        reached.append("before:" + ctx.session.user_id)

    service = InMemorySessionService()
    agent = NativeEntry(name="native", before_agent_callback=before)
    agent._engine_data_root = tmp_path / ".soulrun_cache"
    alice = await service.create_session("app", "alice", agent_name="native", session_id="same")
    bob = await service.create_session("app", "bob", agent_name="native", session_id="same")
    async for _ in agent.run_async(InvocationContext(agent=agent, session=alice, session_service=service)):
        pass
    with pytest.raises(EngineOwnershipError):
        async for _ in agent.run_async(InvocationContext(agent=agent, session=bob, session_service=service)):
            pass
    assert reached == ["before:alice", "alice"]


@pytest.mark.asyncio
async def test_claim_unknown_legacy_and_corrupt_binding_fail_closed(tmp_path):
    from soulbot.engine_identity import EngineOwnershipError, claim_context, host_state_root
    from soulbot.sessions import InMemorySessionService
    service = InMemorySessionService()
    sessions = [await service.create_session("app", u, agent_name="a", session_id="same") for u in ("alice", "bob")]
    root = tmp_path / ".soulrun_cache"
    cache = root / ".execution_cache/1"
    cache.mkdir(parents=True)
    (cache / "_index.json").write_text(json.dumps({"session_id": "same"}), encoding="utf-8")
    before = _digest(cache)
    agent = SimpleNamespace(engine_backend="soulrun", _engine_data_root=root)
    for session in sessions:
        with pytest.raises(EngineOwnershipError):
            await claim_context(SimpleNamespace(agent=agent, session=session, session_service=service, run_config=None))
    assert _digest(cache) == before
    # An unreadable/partial Host binding must never be replaced as a new claim.
    directory = host_state_root(root) / "owners"
    directory.mkdir(parents=True)
    target = directory / (hashlib.sha256(b"same").hexdigest()[:32] + ".json")
    target.write_text("{", encoding="utf-8")
    with pytest.raises(EngineOwnershipError):
        await claim_context(SimpleNamespace(agent=agent, session=sessions[0], session_service=service, run_config=None))
    assert target.read_text(encoding="utf-8") == "{"


@pytest.mark.asyncio
async def test_claim_separates_physical_roots_and_host_app(tmp_path):
    from soulbot.engine_identity import EngineOwnershipError, claim_context
    from soulbot.sessions import InMemorySessionService
    service = InMemorySessionService()
    alice = await service.create_session("one", "alice", agent_name="a", session_id="same")
    bob = await service.create_session("two", "bob", agent_name="a", session_id="same")
    first = SimpleNamespace(engine_backend="soulrun", _engine_data_root=tmp_path / "a/.soulrun_cache")
    second = SimpleNamespace(engine_backend="soulrun", _engine_data_root=tmp_path / "b/.soulrun_cache")
    await claim_context(SimpleNamespace(agent=first, session=alice, session_service=service, run_config=None))
    await claim_context(SimpleNamespace(agent=second, session=bob, session_service=service, run_config=None))
    with pytest.raises(EngineOwnershipError):
        await claim_context(SimpleNamespace(agent=first, session=bob, session_service=service, run_config=None))


@pytest.mark.asyncio
async def test_physical_engine_fence_waiter_cancellation_releases_ownership(tmp_path):
    from soulbot.engine_identity import engine_session_lock
    root = tmp_path / ".soulrun_cache"
    root.mkdir()
    entered = asyncio.Event()

    async def waiter():
        async with engine_session_lock(root, "same"):
            entered.set()

    async with engine_session_lock(root, "same"):
        task = asyncio.create_task(waiter())
        await asyncio.sleep(0.03)
        assert not entered.is_set()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    await asyncio.wait_for(waiter(), 1)
    assert entered.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["wrong_app", "conflicting_lifecycle", "corrupt_binding"])
async def test_permanent_binding_is_checked_before_lifecycle_fallback(tmp_path, fault):
    from soulbot.engine_identity import cache_user_matches, claim_context, host_state_root
    from soulbot.sessions import InMemorySessionService
    service = InMemorySessionService()
    alice = await service.create_session("app", "alice", agent_name="a", session_id="same")
    root = tmp_path / ".soulrun_cache"
    agent = SimpleNamespace(engine_backend="soulrun", _engine_data_root=root)
    await claim_context(SimpleNamespace(agent=agent, session=alice, session_service=service, run_config=None))
    cache = root / ".execution_cache/1"
    cache.mkdir(parents=True)
    lifecycle = cache / "_host_lifecycle.json"
    lifecycle.write_text(json.dumps({"user_id": "alice"}), encoding="utf-8")
    assert cache_user_matches(cache, "same", "alice", app_name="app")
    if fault == "wrong_app":
        assert not cache_user_matches(cache, "same", "alice", app_name="other")
    elif fault == "conflicting_lifecycle":
        lifecycle.write_text(json.dumps({"user_id": "bob"}), encoding="utf-8")
        assert not cache_user_matches(cache, "same", "alice", app_name="app")
        assert not cache_user_matches(cache, "same", "bob", app_name="app")
    else:
        next((host_state_root(root) / "owners").glob("*.json")).write_text("{", encoding="utf-8")
        assert not cache_user_matches(cache, "same", "alice", app_name="app")


@pytest.mark.asyncio
async def test_request_context_cannot_override_the_canonical_host_user(tmp_path):
    from soulbot.engine_identity import EngineOwnershipError, claim_context, host_state_root
    from soulbot.sessions import InMemorySessionService
    service = InMemorySessionService()
    session = await service.create_session("app", "alice", agent_name="a", session_id="same")
    root = tmp_path / ".soulrun_cache"
    with pytest.raises(EngineOwnershipError):
        await claim_context(SimpleNamespace(agent=SimpleNamespace(engine_backend="soulrun", _engine_data_root=root),
                            session=session, session_service=service,
                            run_config=SimpleNamespace(context={"user_id": "bob"})))
    assert not (host_state_root(root) / "owners").exists()


@pytest.mark.parametrize("known_user", [True, False])
def test_startup_selects_owner_latest_before_sid_deduplication(tmp_path, monkeypatch, engine, known_user):
    from soulbot import engine_hooks
    from tests._journal_seed import journal_manager, seed_run
    from tests.test_server.test_startup_scan_session_journal import APP as JOURNAL_APP, _engine, _runtime
    native = _engine(tmp_path, {"1": {"session_id": "same", **({"user_id": "alice"} if known_user else {})}})
    manager = journal_manager(JOURNAL_APP, "same", user="alice", how="interrupted")
    seed_run(manager.store, app=JOURNAL_APP, user="bob", session="same", status="FAILED", started_at=10**12)
    marks = []
    monkeypatch.setenv("SOULBOT_RESUME_INTERRUPTED_RUNS", "true")
    monkeypatch.setattr(engine.prepare, "mark_interrupted", lambda cache, reason: marks.append(str(cache)))
    try:
        report = engine_hooks.scan_interrupted_runs_sync(_runtime(native, manager))
        assert len(marks) == (1 if known_user else 0)
        if known_user:
            assert [row["user_id"] for row in report["to_resume"]] == ["alice"]
        else:
            assert [row["reason"] for row in report["skipped"]] == ["unproved_engine_user"]
    finally:
        manager.store._close_sync()


def test_actual_sdk_fresh_prepare_accepts_host_claim_without_cache_pollution(tmp_path):
    # Package and historical directory-mode engines own plain module names;
    # a dedicated process exercises the public installed SDK without mixing them.
    from tests.test_aisop.test_execute_engine_v7_host_contract import MINI_AIAP_MD, MINI_PROGRAM
    agent_dir = tmp_path / "agent"
    mini = agent_dir / "aiap/mini"
    mini.mkdir(parents=True)
    (agent_dir / "aisp").mkdir()
    (mini / "main.aisop.json").write_text(json.dumps(MINI_PROGRAM), encoding="utf-8")
    (mini / "AIAP.md").write_text(MINI_AIAP_MD, encoding="utf-8")
    code = '''
import asyncio, json, sys
from pathlib import Path
from types import SimpleNamespace
from soulbot.engine_identity import claim_context
from soulbot.sessions import InMemorySessionService
from soulrun import host, run
async def main():
    agent = Path(sys.argv[1])
    root = agent / '.soulrun_cache'
    service = InMemorySessionService()
    session = await service.create_session('app', 'alice', agent_name='native', session_id='fresh')
    ctx = SimpleNamespace(agent=SimpleNamespace(engine_backend='soulrun', _engine_data_root=root),
        session=session, session_service=service, run_config=None)
    await claim_context(ctx)
    selected = host.soulrun_cache_dir(agent_dir=agent, soulrun_cache_dir=root)
    assert selected == root
    assert not list(root.iterdir()), 'Host claim wrote into executor-owned namespace'
    prepared = run(user_message='SYNTHETIC prepare only; no model', agent_dir=agent,
        soulrun_cache_dir=root, session_id='fresh', user_id='alice', channel='web')
    assert prepared.cache_dir and Path(prepared.cache_dir).is_dir()
    before = {str(p.relative_to(root)): p.read_bytes() for p in root.rglob('*') if p.is_file()}
    await claim_context(ctx)
    assert host.soulrun_cache_dir(agent_dir=agent, soulrun_cache_dir=root) == root
    assert {str(p.relative_to(root)): p.read_bytes() for p in root.rglob('*') if p.is_file()} == before
    print(json.dumps({'sdk_prepared': True, 'model_requests': 0}))
asyncio.run(main())
'''
    project = Path(__file__).resolve().parents[2]
    env = dict(os.environ, PYTHONPATH=str(project / "src") + os.pathsep + str(project),
               PYTHONDONTWRITEBYTECODE="1")
    env.pop("SOULBOT_ENGINE_TEST_DIR", None)
    result = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", code, str(agent_dir)],
                            cwd=tmp_path, env=env, capture_output=True, text=True,
                            encoding="utf-8", timeout=30,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["sdk_prepared"] is True
