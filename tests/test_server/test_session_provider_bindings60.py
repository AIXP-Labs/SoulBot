"""Session deletion must retire its exact native-provider conversation bindings."""
from __future__ import annotations
from contextlib import closing

import asyncio
import json
import logging
import os
import sqlite3
import sys
import uuid
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from soulacp import ACPConfig, ProviderSessionStore

from soulbot.agents import LlmAgent
from soulbot.events import Event, Content, Part
from soulbot.models import acp_llm as acp
from soulbot.models.registry import ModelRegistry
from soulbot.runners import Runner
from soulbot.runs import SessionRunManager, SQLiteRunStore
from soulbot.server.app_state import ServerRuntime
from soulbot.server.routes.sessions import create_session_router
from soulbot.sessions.database_session_service import DatabaseSessionService
from soulbot.sessions import InMemorySessionService, Session

MODEL = "codex-acp/gpt-6.1-sol"


@pytest.fixture
async def native_runtime(monkeypatch, tmp_path):
    """Use real routes/SQLite/Runner/adapter/SDK pool; replace only transport."""
    class Transport:
        clients = []
        calls = []

        def __init__(self, config):
            self.config = config
            self.session_id = None
            self.is_connected = False
            self.is_pool_reusable = True
            self.history = []
            self.clients.append(self)

        async def connect(self):
            self.is_connected = True

        async def disconnect(self):
            self.is_connected = False

        async def ping(self):
            return self.is_connected

        async def ensure_session(self):
            self.session_id = f"synthetic-native-{len(self.clients)}"

        async def resume(self, sid):
            self.session_id = sid
            return True

        async def query(self, text):
            self.calls.append((self.session_id, tuple(self.history), text))
            self.history.append(text)
            return "Synthetic transport response."

    config = ACPConfig(provider="codex", model=MODEL, cwd=str(tmp_path), pool_size=3,
                       pool_max_connections=4, pool_keepalive_interval=0,
                       max_retries=1, inherit_parent_env=False)
    fields = {key: getattr(config, key) for key in acp.ACPSettingsSnapshot.model_fields
              if hasattr(config, key)}
    fields.update(mcp_servers_json=(), extra_env_items=(), config_ref="deletion-fixture",
                  config_source="synthetic-fixture", credential_source="none")
    snapshot = acp.ACPSettingsSnapshot(**fields)
    monkeypatch.setattr(acp.ACPSettingsSnapshot, "capture", classmethod(lambda _cls, **_kw: snapshot))
    for name in ("_pools", "_pool_loops", "_pool_descriptors", "_retiring_pools"):
        monkeypatch.setattr(acp.ACPLlm, name, {})
    store = ProviderSessionStore()
    monkeypatch.setattr(acp.ACPLlm, "_provider_session_store", store)

    def pool(_adapter, *, settings_snapshot=None):
        return acp.ACPLlm._get_pool_for("codex", MODEL, client_factory=Transport,
                                      settings_snapshot=settings_snapshot)

    monkeypatch.setattr(acp.ACPLlm, "_get_pool", pool)
    adapter = acp.ACPLlm(model=MODEL)
    monkeypatch.setattr(ModelRegistry, "resolve", lambda _model: adapter)
    svc = DatabaseSessionService(str(tmp_path / "sessions.db"))
    runs = SQLiteRunStore(tmp_path / "runs.db")
    manager = SessionRunManager(runs, enable_heartbeat=False)
    agent = LlmAgent(name="AgentA", model=MODEL, engine_backend=None,
                     instruction="Synthetic neutral policy.", include_contents="current_turn")
    runner = Runner(agent=agent, app_name="AgentA", session_service=svc)
    runtime = ServerRuntime(agents_dir=None, loader=None, session_service=svc,
        cli_name=None, loaded_agents={"AgentA": agent}, runners={"AgentA": runner},
        bus=None, cmd_executor=None, history_service=None, run_manager=manager,
        runner_factory=Runner, startup_scan_done=True)
    app = FastAPI()
    app.include_router(create_session_router(runtime=runtime, max_message_parts=20,
        max_message_bytes=100000, max_stream_queue=100, logger=logging.getLogger(__name__)))
    await manager.start()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture") as client:
            async def create(sid="same"):
                response = await client.post("/apps/AgentA/users/u/sessions", json={"session_id": sid})
                assert response.status_code == 200, response.text
                return response.json()

            async def send(text, sid="same"):
                response = await client.post("/run", json={"app_name": "AgentA", "user_id": "u",
                    "session_id": sid, "new_message": {"parts": [{"text": text}]}})
                assert response.status_code == 200, response.text
                return response.json()

            yield SimpleNamespace(client=client, create=create, send=send, store=store,
                svc=svc, manager=manager, calls=Transport.calls, runtime=runtime, task=tmp_path)
    finally:
        await manager.shutdown()
        await acp.ACPLlm.close_current_loop_pools()
        await runs.close()
        assert all(not client.is_connected for client in Transport.clients)


async def test_delete_recreate_same_id_has_fresh_native_context(native_runtime):
    rt = native_runtime
    await rt.create()
    await rt.send("Synthetic old marker.")
    deletion = await rt.client.delete("/apps/AgentA/users/u/sessions/same")
    assert deletion.status_code == 200
    assert deletion.json()["session_events_deleted"] == 2
    await rt.create()
    empty = (await rt.client.get("/apps/AgentA/users/u/sessions/same")).json()
    assert empty["events"] == [] and empty["state"] == {}
    assert "lifecycle_id" not in empty
    await rt.send("Synthetic fresh request.")
    first, second = rt.calls
    assert first[0] != second[0]
    assert second[1] == ()
    assert "Synthetic old marker." not in second[2]


async def test_fresh_session_id_keeps_native_context_separate(native_runtime):
    rt = native_runtime
    await rt.create()
    await rt.send("Synthetic old marker.")
    await rt.create("different")
    await rt.send("Synthetic fresh request.", "different")
    first, second = rt.calls
    assert first[0] != second[0] and second[1] == ()


async def test_unchanged_session_still_restores_its_native_context(native_runtime):
    rt = native_runtime
    await rt.create()
    await rt.send("Synthetic first request.")
    await rt.send("Synthetic second request.")
    first, second = rt.calls
    assert first[0] == second[0]
    assert second[1] == (first[2],)


async def native_owner(rt, *, agent="AgentA", app="AgentA", user="u", sid="same", lifecycle_id=None):
    if lifecycle_id is None:
        session = await rt.svc.get_session_metadata(app, user, sid)
        lifecycle_id = session.lifecycle_id
    return acp._provider_session_owner(agent, user, sid, app_name=app, lifecycle_id=lifecycle_id)


async def test_clear_failure_preserves_session_and_can_retry(native_runtime, monkeypatch):
    rt = native_runtime
    await rt.create()
    await rt.send("Old context.")
    owner = await native_owner(rt)
    old = await rt.store.get_session_id(owner, "codex")
    original = rt.store.clear

    async def unavailable(*_args, **_kwargs):
        raise OSError("Synthetic Store unavailable")

    monkeypatch.setattr(rt.store, "clear", unavailable)
    response = await rt.client.delete("/apps/AgentA/users/u/sessions/same")
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "PROVIDER_SESSION_RETIREMENT_PENDING"
    assert (await rt.client.get("/apps/AgentA/users/u/sessions/same")).status_code == 200
    assert await rt.store.get_session_id(owner, "codex") == old
    monkeypatch.setattr(rt.store, "clear", original)
    assert (await rt.client.delete("/apps/AgentA/users/u/sessions/same")).status_code == 200
    assert await rt.store.get_session_id(owner, "codex") is None


async def test_committed_clear_with_lost_reply_is_confirmed(native_runtime, monkeypatch):
    rt = native_runtime
    await rt.create()
    await rt.send("Old context.")
    owner = await native_owner(rt)
    original = rt.store.clear

    async def committed_then_error(*args, **kwargs):
        await original(*args, **kwargs)
        raise OSError("Synthetic reply lost after clear")

    monkeypatch.setattr(rt.store, "clear", committed_then_error)
    assert (await rt.client.delete("/apps/AgentA/users/u/sessions/same")).status_code == 200
    assert await rt.store.get_session_id(owner, "codex") is None


async def test_unknown_clear_confirmation_does_not_delete_session(native_runtime, monkeypatch):
    rt = native_runtime
    await rt.create()
    await rt.send("Old context.")
    original = rt.store.get_session_id

    async def unknown(*_args, **_kwargs):
        raise OSError("Synthetic read unavailable")

    monkeypatch.setattr(rt.store, "get_session_id", unknown)
    response = await rt.client.delete("/apps/AgentA/users/u/sessions/same")
    assert response.status_code == 503
    assert (await rt.client.get("/apps/AgentA/users/u/sessions/same")).status_code == 200
    monkeypatch.setattr(rt.store, "get_session_id", original)
    assert (await rt.client.delete("/apps/AgentA/users/u/sessions/same")).status_code == 200


async def test_cancelled_delete_drains_clear_before_registering_new_run(native_runtime, monkeypatch):
    rt = native_runtime
    await rt.create()
    await rt.send("Old context.")
    entered, release = asyncio.Event(), asyncio.Event()
    original = rt.store.clear

    async def blocked(*args, **kwargs):
        entered.set()
        await release.wait()
        await original(*args, **kwargs)

    monkeypatch.setattr(rt.store, "clear", blocked)
    deleting = asyncio.create_task(rt.client.delete("/apps/AgentA/users/u/sessions/same"))
    await asyncio.wait_for(entered.wait(), 2)
    deleting.cancel()
    sending = asyncio.create_task(rt.send("Fresh implicit Session."))
    await asyncio.sleep(0.02)
    assert not deleting.done() and not sending.done()
    assert len(rt.calls) == 1
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await deleting
    await sending
    assert rt.calls[0][0] != rt.calls[1][0] and rt.calls[1][1] == ()


async def test_delete_retires_historical_and_shared_cli_agent_owners_only(native_runtime):
    rt = native_runtime
    rt.runtime.cli_name = "SharedCLI"
    rt.runtime.runners["AgentA"].app_name = "SharedCLI"
    await rt.create()
    session = await rt.svc.get_session("SharedCLI", "u", "same")
    await rt.svc.append_event(session, Event(author="RemovedChild", invocation_id="synthetic",
        content=Content(role="model", parts=[Part(text="Synthetic historical reply.")])))
    generation = session.lifecycle_id
    target = [await native_owner(rt, app="SharedCLI", agent=name) for name in ("AgentA", "RemovedChild")]
    controls = [
        await native_owner(rt, app="OtherApp", lifecycle_id=generation),
        await native_owner(rt, app="SharedCLI", user="other", lifecycle_id=generation),
        await native_owner(rt, app="SharedCLI", sid="different", lifecycle_id=generation),
        await native_owner(rt, app="SharedCLI", agent="Unrelated", lifecycle_id=generation),
        await native_owner(rt, app="SharedCLI", lifecycle_id=str(uuid.uuid4())),
    ]
    for owner in target + controls:
        for provider in acp.FALLBACK_MAP:
            await rt.store.set_session_id(owner, provider, "synthetic-bound")
    assert (await rt.client.delete("/apps/AgentA/users/u/sessions/same")).status_code == 200
    for owner in target:
        for provider in acp.FALLBACK_MAP:
            assert await rt.store.get_session_id(owner, provider) is None
    for owner in controls:
        for provider in acp.FALLBACK_MAP:
            assert await rt.store.get_session_id(owner, provider) == "synthetic-bound"


async def test_agent_without_provider_store_still_deletes(native_runtime, monkeypatch):
    rt = native_runtime
    await rt.create()
    monkeypatch.setattr(acp.ACPLlm, "_provider_session_store", None)
    assert (await rt.client.delete("/apps/AgentA/users/u/sessions/same")).status_code == 200


@pytest.mark.parametrize("service_kind", ["memory", "sqlite"])
async def test_fixed_clock_still_creates_distinct_generations(tmp_path, monkeypatch, service_kind):
    monkeypatch.setattr("time.time", lambda: 123.0)
    if service_kind == "memory":
        # Pydantic binds the original default factory at class construction.
        # Replace only this service's constructor seam to supply the fixed clock.
        from soulbot.sessions import in_memory_session_service

        monkeypatch.setattr(in_memory_session_service, "Session",
            lambda **values: Session(created_at=123.0, last_update_time=123.0, **values))
    service = (InMemorySessionService() if service_kind == "memory"
               else DatabaseSessionService(str(tmp_path / "clock.db")))
    first = await service.create_session("App", "u", agent_name="A", session_id="same")
    await service.delete_session("App", "u", "same")
    second = await service.create_session("App", "u", agent_name="A", session_id="same")
    assert first.created_at == second.created_at == 123
    assert first.lifecycle_id != second.lifecycle_id
    assert str(uuid.UUID(first.lifecycle_id)) == first.lifecycle_id
    assert Session.model_validate(second.model_dump()).lifecycle_id == second.lifecycle_id
    assert second.lifecycle_id not in repr(second)
    assert second.state.to_dict() == {}


async def test_sqlite_second_service_and_apps_preserve_exact_generation(tmp_path):
    path = str(tmp_path / "shared.db")
    first, second = DatabaseSessionService(path), DatabaseSessionService(path)
    a = await first.create_session("AppA", "u", agent_name="A", session_id="same")
    b = await second.create_session("AppB", "u", agent_name="A", session_id="same")
    assert a.lifecycle_id != b.lifecycle_id
    for reader in (second.get_session, second.get_session_metadata):
        assert (await reader("AppA", "u", "same")).lifecycle_id == a.lifecycle_id
    assert (await second.list_sessions("AppA", "u", "A"))[0].lifecycle_id == a.lifecycle_id
    assert (await second.list_all_sessions("AppA", "u"))[0].lifecycle_id == a.lifecycle_id


async def test_old_database_column_migration_preserves_every_old_value(tmp_path):
    path = tmp_path / "old.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE sessions(id TEXT,app_name TEXT,user_id TEXT,state TEXT,last_update_time REAL,title TEXT,created_at REAL,last_agent TEXT,agent_name TEXT,PRIMARY KEY(app_name,user_id,id))")
        db.execute("INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?,?)", ("same", "App", "u", '{"safe":1}', 7.0, "Old title", 3.0, "A", "A"))
        before = db.execute("SELECT * FROM sessions").fetchone()
    service = DatabaseSessionService(str(path))
    old = await service.get_session("App", "u", "same")
    assert old.lifecycle_id == ""
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute("SELECT * FROM sessions").fetchone() == (*before, "")
    assert acp._provider_session_owner("A", "u", "same", app_name="App", lifecycle_id=old.lifecycle_id) == acp._provider_session_owner("A", "u", "same", app_name="App")


@pytest.mark.parametrize("legacy", [False, True])
async def test_other_process_recreation_cannot_restore_this_process_old_mapping(native_runtime, legacy):
    rt = native_runtime
    await rt.create()
    if legacy:
        with closing(sqlite3.connect(rt.svc.db_path)) as db, db:
            db.execute("UPDATE sessions SET lifecycle_id='' WHERE id='same'")
    await rt.send("Synthetic old context in process A.")
    old = await rt.svc.get_session_metadata("AgentA", "u", "same")
    owner = await native_owner(rt)
    mapping = await rt.store.get_session_id(owner, "codex")
    code = """
import asyncio,json,sys,logging
import httpx
from fastapi import FastAPI
from soulacp import ProviderSessionStore
from soulbot.agents import LlmAgent
from soulbot.models.acp_llm import ACPLlm
from soulbot.runners import Runner
from soulbot.runs import SessionRunManager,SQLiteRunStore
from soulbot.server.app_state import ServerRuntime
from soulbot.server.routes.sessions import create_session_router
from soulbot.sessions.database_session_service import DatabaseSessionService
async def main():
    service=DatabaseSessionService(sys.argv[1])
    old=await service.get_session_metadata('AgentA','u','same')
    store=SQLiteRunStore(sys.argv[2])
    manager=SessionRunManager(store,enable_heartbeat=False)
    agent=LlmAgent(name='AgentA',model='',engine_backend=None)
    runner=Runner(agent=agent,app_name='AgentA',session_service=service)
    runtime=ServerRuntime(agents_dir=None,loader=None,session_service=service,cli_name=None,
        loaded_agents={'AgentA':agent},runners={'AgentA':runner},bus=None,cmd_executor=None,
        history_service=None,run_manager=manager,runner_factory=Runner,startup_scan_done=True)
    app=FastAPI()
    app.include_router(create_session_router(runtime=runtime,max_message_parts=20,
        max_message_bytes=100000,max_stream_queue=100,logger=logging.getLogger('fixture')))
    ACPLlm.set_provider_session_store(ProviderSessionStore())
    await manager.start()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://fixture') as client:
            deleted=await client.delete('/apps/AgentA/users/u/sessions/same')
            assert deleted.status_code==200,deleted.text
            created=await client.post('/apps/AgentA/users/u/sessions',json={'session_id':'same'})
            assert created.status_code==200,created.text
        new=await service.get_session_metadata('AgentA','u','same')
    finally:
        await manager.shutdown()
        await store.close()
    print(json.dumps({'old':old.lifecycle_id,'new':new.lifecycle_id}))
asyncio.run(main())
"""
    process = await asyncio.create_subprocess_exec(sys.executable, "-B", "-X", "utf8", "-c", code,
        rt.svc.db_path, str(rt.manager.store.db_path), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        cwd=rt.task, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    stdout, stderr = await asyncio.wait_for(process.communicate(), 20)
    assert process.returncode == 0, stderr.decode()
    identities = json.loads(stdout)
    assert identities["old"] == old.lifecycle_id and identities["new"] != old.lifecycle_id
    assert await rt.store.get_session_id(owner, "codex") == mapping  # Remote memory cannot be cleared here.
    await rt.send("Synthetic fresh request after another process recreated Session.")
    assert rt.calls[0][0] != rt.calls[1][0] and rt.calls[1][1] == ()


@pytest.mark.parametrize("generation", [None, False, 1, [], "broken", "A" * 36])
def test_invalid_explicit_generation_never_downgrades(generation):
    assert acp._provider_session_owner("A", "u", "same", app_name="App", lifecycle_id=generation) is None


def test_generation_owner_never_reads_legacy_owner():
    legacy = acp._provider_session_owner("A", "u", "same", app_name="App")
    current = acp._provider_session_owner("A", "u", "same", app_name="App", lifecycle_id=str(uuid.uuid4()))
    assert legacy.startswith("soulbot-session:v2:")
    assert current.startswith("soulbot-session:v3:") and current != legacy
    assert Session(id="same").lifecycle_id == ""


async def test_legacy_empty_generation_keeps_exact_v2_native_context(native_runtime):
    rt = native_runtime
    await rt.create()
    with closing(sqlite3.connect(rt.svc.db_path)) as db, db:
        db.execute("UPDATE sessions SET lifecycle_id='' WHERE id='same'")
    await rt.send("Legacy first request.")
    owner = acp._provider_session_owner("AgentA", "u", "same", app_name="AgentA")
    assert await rt.store.get_session_id(owner, "codex") == rt.calls[0][0]
    await rt.send("Legacy second request.")
    assert rt.calls[1][0] == rt.calls[0][0] and rt.calls[1][1] == (rt.calls[0][2],)


async def test_stop_rotation_retires_current_generation_only(native_runtime):
    rt = native_runtime
    await rt.create()
    await rt.send("Current generation.")
    current = await native_owner(rt)
    legacy = acp._provider_session_owner("AgentA", "u", "same", app_name="AgentA")
    other = await native_owner(rt, lifecycle_id=str(uuid.uuid4()))
    await rt.store.set_session_id(legacy, "codex", "legacy")
    await rt.store.set_session_id(other, "codex", "another-generation")
    from soulbot.runs import SessionKey

    await rt.manager._rotate_after_stop(rt.runtime.runners["AgentA"],
        key=SessionKey("AgentA", "u", "same"), run_id="synthetic-control")
    assert await rt.store.get_session_id(current, "codex") is None
    assert await rt.store.get_session_id(legacy, "codex") == "legacy"
    assert await rt.store.get_session_id(other, "codex") == "another-generation"


@pytest.mark.parametrize("change", ["replace", "delete", "empty"])
def test_aisp_generation_late_change_is_rejected_without_entering_prompt(change):
    from tests.test_models.test_provider_app_scope import structured_request
    from soulbot.models.aisp_prompt import AispPromptError, prepare_payload

    request = structured_request()
    generation = str(uuid.uuid4())
    request.metadata["_session_lifecycle_id"] = generation
    prepared = prepare_payload(request)
    assert generation not in prepared.query and generation not in prepared.trusted_system
    assert prepared.binding_request(request).metadata["_session_lifecycle_id"] == generation
    if change == "replace":
        request.metadata["_session_lifecycle_id"] = str(uuid.uuid4())
    elif change == "empty":
        request.metadata["_session_lifecycle_id"] = ""
    else:
        request.metadata.pop("_session_lifecycle_id")
    with pytest.raises(AispPromptError, match="prepared_source_changed"):
        prepared.assert_source_unchanged(request)
