"""A stale Session object never owns a recreated Session's event/state writes."""
from __future__ import annotations
from contextlib import closing

import asyncio
import copy
import json
import os
import sqlite3
import sys

import pytest

from soulbot.agents import BaseAgent, RecoveryDecision, RunConfig
from soulbot.cli import _build_schedule_pipeline
from soulbot.events import Content, Event, EventActions, Part
from soulbot.runners import Runner
from soulbot.runs import SessionKey, SessionRunManager, SQLiteRunStore
from soulbot.sessions import DatabaseSessionService, InMemorySessionService


def event(marker):
    return Event(author="Agent", invocation_id="synthetic-invocation",
        content=Content(role="model", parts=[Part(text="Synthetic " + marker)]),
        actions=EventActions(state_delta={marker: True}))


@pytest.mark.parametrize("kind", ["sqlite", "memory"])
async def test_recreated_generation_rejects_old_event_and_state(tmp_path, kind):
    service = (DatabaseSessionService(str(tmp_path / "sessions.db")) if kind == "sqlite"
               else InMemorySessionService())
    old = await service.create_session("App", "u", agent_name="Agent", session_id="same", state={"old": True})
    await service.delete_session("App", "u", "same")
    new = await service.create_session("App", "u", agent_name="Agent", session_id="same", state={"fresh": True})
    assert old.lifecycle_id != new.lifecycle_id
    old.state["pending"] = "preserve checkpoint"
    stale = event("stale")
    old_checkpoint = old.state._checkpoint()
    previous_timestamp = old.last_update_time
    previous_actions = copy.deepcopy(stale.actions.state_delta)
    with pytest.raises(RuntimeError, match="Session lifecycle changed") as caught:
        await service.append_event(old, stale)
    assert caught.value.code == "SESSION_LIFECYCLE_CHANGED"
    assert old.state._checkpoint() == old_checkpoint
    assert old.events == [] and old.last_update_time == previous_timestamp
    assert stale.actions.state_delta == previous_actions
    loaded = await service.get_session("App", "u", "same")
    assert loaded.lifecycle_id == new.lifecycle_id and loaded.state.to_dict() == {"fresh": True}
    assert loaded.events == []


async def test_same_generation_stale_snapshot_delta_merge_is_unchanged(tmp_path):
    a = DatabaseSessionService(str(tmp_path / "shared.db"))
    b = DatabaseSessionService(a.db_path)
    first = await a.create_session("App", "u", agent_name="Agent", session_id="same", state={"base": True})
    stale = await b.get_session("App", "u", "same")
    await a.append_event(first, event("left"))
    await b.append_event(stale, event("right"))
    merged = await a.get_session("App", "u", "same")
    assert merged.state.to_dict() == {"base": True, "left": True, "right": True}
    assert len(merged.events) == 2


@pytest.mark.parametrize("legacy", [False, True], ids=["uuid", "legacy_empty"])
async def test_legacy_empty_only_matches_still_empty_row(tmp_path, legacy):
    service = DatabaseSessionService(str(tmp_path / "legacy.db"))
    await service.create_session("App", "u", agent_name="Agent", session_id="same")
    if legacy:
        with closing(sqlite3.connect(service.db_path)) as db, db:
            db.execute("UPDATE sessions SET lifecycle_id='' WHERE id='same'")
    old = await service.get_session("App", "u", "same")
    await service.append_event(old, event("valid"))
    assert len((await service.get_session("App", "u", "same")).events) == 1
    await service.delete_session("App", "u", "same")
    new = await service.create_session("App", "u", agent_name="Agent", session_id="same")
    with pytest.raises(RuntimeError, match="Session lifecycle changed"):
        await service.append_event(old, event("late"))
    assert (await service.get_session("App", "u", "same")).lifecycle_id == new.lifecycle_id
    assert (await service.get_session("App", "u", "same")).events == []


@pytest.mark.parametrize("kind", ["sqlite", "memory"])
async def test_session_aware_metadata_update_is_generation_conditional(tmp_path, kind):
    service = (DatabaseSessionService(str(tmp_path / "metadata.db")) if kind == "sqlite"
               else InMemorySessionService())
    old = await service.create_session("App", "u", agent_name="First", session_id="same")
    await service.update_last_agent_for_session(old, "Second")
    assert (await service.get_session_metadata("App", "u", "same")).last_agent == "Second"
    await service.delete_session("App", "u", "same")
    new = await service.create_session("App", "u", agent_name="Fresh", session_id="same")
    with pytest.raises(RuntimeError, match="Session lifecycle changed") as caught:
        await service.update_last_agent_for_session(old, "Late")
    assert caught.value.code == "SESSION_LIFECYCLE_CHANGED"
    current = await service.get_session_metadata("App", "u", "same")
    assert current.lifecycle_id == new.lifecycle_id and current.last_agent == "Fresh"
    await service.update_last_agent("App", "u", "same", "ExplicitByID")
    assert (await service.get_session_metadata("App", "u", "same")).last_agent == "ExplicitByID"


@pytest.mark.parametrize("kind", ["sqlite", "memory"])
async def test_missing_session_remains_key_error_and_does_not_recreate(tmp_path, kind):
    service = (DatabaseSessionService(str(tmp_path / "missing.db")) if kind == "sqlite"
               else InMemorySessionService())
    old = await service.create_session("App", "u", agent_name="Agent", session_id="same")
    await service.delete_session("App", "u", "same")
    with pytest.raises(KeyError):
        await service.append_event(old, event("late"))
    with pytest.raises(KeyError):
        await service.update_last_agent_for_session(old, "Late")
    assert await service.get_session("App", "u", "same") is None


CHILD_DELETE = """
import asyncio,json,logging,sys
from fastapi import FastAPI
import httpx
from soulbot.agents import LlmAgent
from soulbot.models.acp_llm import ACPLlm
from soulbot.runners import Runner
from soulbot.runs import SessionRunManager,SQLiteRunStore
from soulbot.server.app_state import ServerRuntime
from soulbot.server.routes.sessions import create_session_router
from soulbot.sessions import DatabaseSessionService
async def main():
    svc=DatabaseSessionService(sys.argv[1]);store=SQLiteRunStore(sys.argv[2])
    manager=SessionRunManager(store,enable_heartbeat=False)
    agent=LlmAgent(name='Agent',model='',engine_backend=None)
    runner=Runner(agent=agent,app_name='App',session_service=svc)
    runtime=ServerRuntime(agents_dir=None,loader=None,session_service=svc,cli_name='App',
        loaded_agents={'Agent':agent},runners={'Agent':runner},bus=None,cmd_executor=None,
        history_service=None,run_manager=manager,runner_factory=Runner,startup_scan_done=True)
    ACPLlm.set_provider_session_store(None)
    app=FastAPI();app.include_router(create_session_router(runtime=runtime,max_message_parts=20,
        max_message_bytes=100000,max_stream_queue=100,logger=logging.getLogger('synthetic')))
    await manager.start()
    try:
        active=len(await manager.list_active_runs())
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://fixture') as client:
            deleted=await client.delete('/apps/Agent/users/u/sessions/same')
            result={'deleted':deleted.status_code,'active':active}
            if deleted.status_code==200:
                created=await client.post('/apps/Agent/users/u/sessions',json={'session_id':'same','state':{'fresh':True}})
                assert created.status_code==200,created.text
                new=await svc.get_session_metadata('App','u','same');result['new_generation']=new.lifecycle_id
    finally:
        await manager.shutdown();await store.close()
    print('RESULT63='+json.dumps(result))
asyncio.run(main())
"""


async def delete_in_other_process(service, run_path, cwd):
    process = await asyncio.create_subprocess_exec(sys.executable, "-B", "-X", "utf8", "-c", CHILD_DELETE,
        service.db_path, str(run_path), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        cwd=cwd, env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path), "PYTHONDONTWRITEBYTECODE": "1"})
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), 20)
    except BaseException:
        if process.returncode is None:
            process.kill()
        await process.wait()
        raise
    assert process.returncode == 0, stderr.decode(errors="replace")
    return json.loads(next(line[9:] for line in stdout.decode().splitlines() if line.startswith("RESULT63=")))


@pytest.mark.parametrize("managed", [False, True], ids=["ordinary_cli_schedule", "managed_409_control"])
async def test_cross_process_receiver_cannot_complete_into_recreated_session(tmp_path, managed, monkeypatch):
    monkeypatch.setenv("SOULBOT_ENABLE_MESSAGING", "false")
    entered, release = asyncio.Event(), asyncio.Event()
    receiver_calls, recoveries, delivered = [], [], []

    async def recovery(request):
        recoveries.append(request)
        return RecoveryDecision(action="stop", reason="synthetic-control")

    class Receiver(BaseAgent):
        async def _run_async_impl(self, ctx):
            receiver_calls.append(ctx.session.lifecycle_id)
            entered.set()
            await release.wait()
            yield event("old_completion")

    service = DatabaseSessionService(str(tmp_path / "sessions.db"))
    old = await service.create_session("App", "u", agent_name="Agent", session_id="same")
    agent = Receiver(name="Agent", recovery_callback=recovery, engine_backend=None)
    manager = store = cron = task = None
    if managed:
        store = SQLiteRunStore(tmp_path / "runs.db")
        manager = SessionRunManager(store, enable_heartbeat=False)
        runner = Runner(agent=agent, app_name="App", session_service=service)
        record = await manager.start_run(runner=runner, key=SessionKey("App", "u", "same"),
            message="Synthetic managed input", source_channel="web", run_config=RunConfig())
    else:
        agents = tmp_path / "agents"
        agents.mkdir()
        _, _, cron, schedule, _, _ = _build_schedule_pipeline({"Agent": agent}, service,
            agents_dir=str(agents), cli_name="App")

        async def consume():
            async for item in schedule._runner_factory("Agent", "Synthetic ordinary schedule input",
                    {"origin_channel": "schedule", "origin_user": "u"}):
                delivered.append(item)

        task = asyncio.create_task(consume())
    try:
        await asyncio.wait_for(entered.wait(), 5)
        remote = await delete_in_other_process(service, tmp_path / "runs.db", tmp_path)
        release.set()
        if managed:
            assert remote["deleted"] == 409 and remote["active"] == 1
            async for _ in manager.subscribe(record.run_id, key=SessionKey("App", "u", "same")):
                pass
            current = await service.get_session("App", "u", "same")
            assert current.lifecycle_id == old.lifecycle_id and current.state["old_completion"] is True
        else:
            assert remote["deleted"] == 200 and remote["active"] == 0
            with pytest.raises(RuntimeError, match="Session lifecycle changed") as caught:
                await task
            assert caught.value.code == "SESSION_LIFECYCLE_CHANGED"
            current = await service.get_session("App", "u", "same")
            assert current.lifecycle_id == remote["new_generation"] != old.lifecycle_id
            assert current.state.to_dict() == {"fresh": True} and current.events == []
            assert delivered == [] and recoveries == []
        assert receiver_calls == [old.lifecycle_id]
    finally:
        release.set()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        if manager is not None:
            await manager.shutdown()
            await store.close()
        if cron is not None:
            await cron.stop()


async def test_runner_metadata_read_then_recreate_does_not_change_new_last_agent(tmp_path):
    receiver_calls = []

    class Receiver(BaseAgent):
        async def _run_async_impl(self, ctx):
            receiver_calls.append(ctx.session.lifecycle_id)
            yield event("unreachable")

    class ReadWindowService(DatabaseSessionService):
        armed = False

        async def get_session(self, *args, **kwargs):
            result = await super().get_session(*args, **kwargs)
            if self.armed:
                self.armed = False
                remote = await delete_in_other_process(self, tmp_path / "runs.db", tmp_path)
                assert remote["deleted"] == 200
            return result

    service = ReadWindowService(str(tmp_path / "metadata-window.db"))
    await service.create_session("App", "u", agent_name="Original", session_id="same")
    service.armed = True
    runner = Runner(agent=Receiver(name="LateAgent"), app_name="App", session_service=service)
    with pytest.raises(RuntimeError, match="Session lifecycle changed"):
        _ = [item async for item in runner.run(user_id="u", session_id="same", message="Synthetic input")]
    current = await service.get_session("App", "u", "same")
    assert current.last_agent == "Agent" and current.events == [] and current.state.to_dict() == {"fresh": True}
    assert receiver_calls == []


async def test_host_supplement_stale_identity_is_not_swallowed_or_acknowledged(monkeypatch):
    from types import SimpleNamespace
    from soulbot.runners import runner as runner_module
    from soulbot.sessions import SessionLifecycleChangedError

    class Agent(BaseAgent):
        async def _run_async_impl(self, ctx):
            yield event("unused")

    service = InMemorySessionService()
    session = await service.create_session("App", "u", agent_name="Agent", session_id="same")
    runner = Runner(agent=Agent(name="Agent"), app_name="App", session_service=service)
    writes, acknowledgements = [], []

    async def changed(**_kwargs):
        writes.append(1)
        raise SessionLifecycleChangedError()

    monkeypatch.setattr(runner, "_process_agent_event", changed)
    monkeypatch.setattr(runner_module, "publication_event", lambda *_args: event("supplement"))
    publication = SimpleNamespace(blocked=set(), validate=lambda _candidate: True,
        acknowledge=lambda _candidate: acknowledgements.append(1))
    candidates = [dict(status="READY", blocks=["synthetic"], key=str(index), source={}) for index in range(2)]
    with pytest.raises(SessionLifecycleChangedError):
        _ = [item async for item in runner._publish_engine_supplements(publication, candidates,
             session=session, user_id="u", session_id="same", run_config=RunConfig())]
    assert writes == [1] and acknowledgements == [] and session.events == []
