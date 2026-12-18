"""Native Engine ending and HTTP Session registration share one idle fence."""

import asyncio
import hashlib
import json
import logging
import shutil
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient

from soulbot.runs import SessionRunManager, SQLiteRunStore
from soulbot.agents.recovery import RecoveryRequest
from soulbot.server.app_state import ServerRuntime
from soulbot.server.routes.engine_actions import create_engine_actions_router
from soulbot.server.routes.sessions import create_session_router
from soulbot.sessions import InMemorySessionService
from tests.test_aisop.test_execute_engine_v7_host_contract import MINI_AIAP_MD, MINI_PROGRAM, _drive_running
from tests.test_aisop.test_inline_publication import installed_engine_namespace

BASE = "/apps/audit_agent/users/u/sessions/s1"


@pytest.fixture(scope="module", autouse=True)
def native_engine_namespace():
    # Preserve the full suite's directory-mode Engine modules, using the same
    # qualified namespace quarantine as the existing package-mode Host tests.
    with installed_engine_namespace():
        yield


class NoModelRunner:
    app_name = "audit_agent"
    agent = SimpleNamespace(name="audit_agent", cancel_callback=None)

    def __init__(self):
        self.started = asyncio.Event()

    async def run(self, **_kwargs):
        self.started.set()
        await asyncio.Event().wait()
        if False:
            yield None


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
async def harness(tmp_path):
    from soulrun import host

    prepare = host.engine("prepare_cache")
    stop = host.engine("lib.stop_flow")
    native_root = host.program_root()
    agent = tmp_path / "audit_agent"
    mini = agent / "aiap/mini"
    mini.mkdir(parents=True)
    (mini / "main.aisop.json").write_text(json.dumps(MINI_PROGRAM, ensure_ascii=False), encoding="utf-8")
    (mini / "AIAP.md").write_text(MINI_AIAP_MD, encoding="utf-8")
    engine = agent / "soulrun_aiap"
    engine.mkdir()
    for name in ("main.aisop.json", "AIAP.md"):
        shutil.copyfile(native_root / name, engine / name)
    shutil.copytree(native_root / "schemas", engine / "schemas")
    context = prepare.prepare_execution_context(
        "SYNTHETIC lifecycle test", engine_aiap_dir=engine,
        session_id="s1", origin_channel="web", user_id="u",
    )
    cache = context["cache_dir"]
    cache = Path(cache)
    assert stop.mark_stop(cache, "synthetic-old-run", session_id="s1")["action"] == "STOPPED"
    service = InMemorySessionService()
    await service.create_session("audit_agent", "u", session_id="s1", agent_name="audit_agent")
    managers, clients, runners = [], [], []
    try:
        for _ in range(2):
            manager = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
            await manager.start()
            managers.append(manager)
            runner = NoModelRunner()
            runners.append(runner)
            runtime = ServerRuntime(
                agents_dir=tmp_path, loader=None, session_service=service, cli_name=None,
                loaded_agents={}, runners={"audit_agent": runner}, bus=None, cmd_executor=None,
                history_service=None, run_manager=manager, runner_factory=lambda: None,
                startup_scan_done=True, engine_dirs={"audit_agent": engine},
            )
            app = FastAPI()
            app.include_router(create_session_router(
                runtime=runtime, max_message_parts=128, max_message_bytes=10000,
                max_stream_queue=100, logger=logging.getLogger(__name__),
            ))
            app.include_router(create_engine_actions_router(runtime=runtime))
            clients.append(AsyncClient(
                transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test",
            ))
        yield SimpleNamespace(
            cache=cache, engine=engine, prepare=prepare, stop=stop,
            clients=clients, managers=managers, runners=runners,
        )
    finally:
        for client in clients:
            await client.aclose()
        for manager in reversed(managers):
            await manager.shutdown(timeout=5)
            assert manager.store._closed
            assert not manager._tasks


async def register(client):
    return await client.post("/runs", json={
        "app_name": "audit_agent", "user_id": "u", "session_id": "s1",
        "new_message": {"parts": [{"text": "SYNTHETIC no-model hold"}]},
    })


async def end_request(client, endpoint):
    if endpoint == "delete":
        return await client.delete(BASE, params={"end_stopped": "true"})
    return await client.post(BASE + "/engine/stopped/end")


def pause_end(harness, monkeypatch, *, fail=False):
    entered, release = threading.Event(), threading.Event()
    original = harness.stop.end_stopped_run
    results = []

    def end(*args, **kwargs):
        entered.set()
        assert release.wait(5), "Native end barrier timed out"
        if fail:
            raise RuntimeError("synthetic native end failure")
        result = original(*args, **kwargs)
        results.append(result)
        return result

    monkeypatch.setattr(harness.stop, "end_stopped_run", end)
    return entered, release, results


def observe_registration_fence(manager, monkeypatch):
    attempted, acquired = asyncio.Event(), asyncio.Event()
    original = manager._session_lifecycle_lock

    @asynccontextmanager
    async def observed(key):
        attempted.set()
        async with original(key):
            acquired.set()
            yield

    monkeypatch.setattr(manager, "_session_lifecycle_lock", observed)
    return attempted, acquired


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["delete", "end"])
@pytest.mark.parametrize("other_manager", [False, True])
async def test_native_end_finishes_before_same_session_registration(
    harness, monkeypatch, endpoint, other_manager,
):
    entered, release, results = pause_end(harness, monkeypatch)
    ending = asyncio.create_task(end_request(harness.clients[0], endpoint))
    registration = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        # A Session fence does not hold the journal connection or pause leases.
        await asyncio.wait_for(harness.managers[1].store.heartbeat_instance(
            harness.managers[1].instance_id,
        ), 2)
        attempted, acquired = observe_registration_fence(harness.managers[int(other_manager)], monkeypatch)
        registration = asyncio.create_task(register(harness.clients[int(other_manager)]))
        await asyncio.wait_for(attempted.wait(), 5)
        assert not acquired.is_set(), "Registration acquired the fence before native end finished"
        assert not registration.done(), "Registration escaped the Engine-end Session fence"
        release.set()
        ended = await asyncio.wait_for(ending, 5)
        assert ended.status_code == 200, ended.text
        assert (await asyncio.wait_for(registration, 5)).status_code == 202
        assert results[0]["status"] == "ENDED"
        assert json.loads((harness.cache / "_index.json").read_text(encoding="utf-8"))["run_state"] == "ABANDONED"
    finally:
        release.set()
        await asyncio.gather(ending, *([registration] if registration else []), return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["delete", "end"])
async def test_preexisting_active_run_prevents_any_native_end(harness, monkeypatch, endpoint):
    before = [sha(harness.cache / name) for name in ("_index.json", "_host_lifecycle.json")]
    entered, release, _ = pause_end(harness, monkeypatch)
    release.set()
    assert (await register(harness.clients[1])).status_code == 202
    response = await end_request(harness.clients[0], endpoint)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "SESSION_RUN_ACTIVE"
    assert not entered.is_set()
    assert before == [sha(harness.cache / name) for name in ("_index.json", "_host_lifecycle.json")]


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["delete", "end"])
@pytest.mark.parametrize("other_manager", [False, True])
async def test_cancelled_http_end_drains_native_action_before_releasing_fence(
    harness, monkeypatch, endpoint, other_manager,
):
    entered, release, results = pause_end(harness, monkeypatch)
    ending = asyncio.create_task(end_request(harness.clients[0], endpoint))
    registration = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        ending.cancel()
        await asyncio.sleep(0.02)
        assert not ending.done(), "Cancelled HTTP waiter abandoned a running native action"
        attempted, acquired = observe_registration_fence(harness.managers[int(other_manager)], monkeypatch)
        registration = asyncio.create_task(register(harness.clients[int(other_manager)]))
        await asyncio.wait_for(attempted.wait(), 5)
        assert not acquired.is_set()
        assert not registration.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await ending
        assert (await asyncio.wait_for(registration, 5)).status_code == 202
        assert results[0]["status"] == "ENDED"
    finally:
        release.set()
        await asyncio.gather(ending, *([registration] if registration else []), return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["delete", "end"])
async def test_native_end_error_releases_fence_without_deleting_session(harness, monkeypatch, endpoint):
    entered, release, results = pause_end(harness, monkeypatch, fail=True)
    before = [sha(harness.cache / name) for name in ("_index.json", "_host_lifecycle.json")]
    ending = asyncio.create_task(end_request(harness.clients[0], endpoint))
    registration = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        attempted, acquired = observe_registration_fence(harness.managers[1], monkeypatch)
        registration = asyncio.create_task(register(harness.clients[1]))
        await asyncio.wait_for(attempted.wait(), 5)
        assert not acquired.is_set()
        assert not registration.done()
        release.set()
        assert (await asyncio.wait_for(ending, 5)).status_code == 500
        assert (await asyncio.wait_for(registration, 5)).status_code == 202
        assert not results
        assert before == [sha(harness.cache / name) for name in ("_index.json", "_host_lifecycle.json")]
        assert (await harness.clients[0].get(BASE)).status_code == 200
    finally:
        release.set()
        await asyncio.gather(ending, *([registration] if registration else []), return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_request", [False, True])
async def test_authorized_supply_end_uses_the_same_drained_idle_fence(
    harness, monkeypatch, cancel_request,
):
    from soulrun import host

    # Native synthetic preparation/commits only: open and authorize a real supply
    # wait, instead of fabricating lifecycle/index JSON or a successful end result.
    assert harness.stop.end_stopped_run(harness.cache)["status"] == "ENDED"
    context = harness.prepare.prepare_execution_context(
        "SYNTHETIC supply wait", engine_aiap_dir=harness.engine,
        session_id="s1", origin_channel="web", user_id="u",
    )
    cache = Path(context["cache_dir"])
    _drive_running(host.engine("lib.engine_core"), cache)
    checkpoint = host.engine("checkpoint_recovery")
    for _ in range(4):
        decision = checkpoint.handle_runner_recovery(harness.engine, RecoveryRequest(
            phase="plan", session_id="s1", invocation_id="synthetic-supply",
            error_code="ACP_PROMPT_INTERRUPTED",
            error_details={"supply_interruption": True, "supply_kind": "session_limit",
                           "supply_text": "synthetic session limit; resets 2:50pm (America/New_York)",
                           "supply_reset_text": "resets 2:50pm (America/New_York)"},
        ), resume_mode=False)
    assert decision["action"] == "ask" and decision["question_id"] == "supply-1"
    assert harness.stop.mark_stop_menu_delivered(cache, "s-1")["status"] == "DELIVERED"
    authorized = harness.prepare.prepare_execution_context(
        "1", engine_aiap_dir=harness.engine, session_id="s1", origin_channel="web", user_id="u",
    )
    assert authorized["entry_mode"] == "supply_wait"
    assert json.loads((cache / "_host_lifecycle.json").read_text(encoding="utf-8"))["supply"]["state"] == "AUTHORIZED"
    supply = host.engine("lib.supply_flow")
    original = supply.end_wait
    entered, release = threading.Event(), threading.Event()
    results = []

    def paused(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        result = original(*args, **kwargs)
        results.append(result)
        return result

    monkeypatch.setattr(supply, "end_wait", paused)
    ending = asyncio.create_task(end_request(harness.clients[0], "end"))
    registration = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        if cancel_request:
            ending.cancel()
            await asyncio.sleep(0.02)
            assert not ending.done()
        attempted, acquired = observe_registration_fence(harness.managers[1], monkeypatch)
        registration = asyncio.create_task(register(harness.clients[1]))
        await asyncio.wait_for(attempted.wait(), 5)
        assert not acquired.is_set()
        release.set()
        if cancel_request:
            with pytest.raises(asyncio.CancelledError):
                await ending
        else:
            response = await asyncio.wait_for(ending, 5)
            assert response.status_code == 200, response.text
            assert response.json()["supply_state"] == "ENDED"
        assert (await asyncio.wait_for(registration, 5)).status_code == 202
        assert results[0]["status"] == "ENDED"
        assert json.loads((cache / "_index.json").read_text(encoding="utf-8"))["run_state"] == "ABANDONED"
        life = json.loads((cache / "_host_lifecycle.json").read_text(encoding="utf-8"))
        assert life["supply"] is None and life["supplies"][-1]["state"] == "ENDED"
    finally:
        release.set()
        await asyncio.gather(ending, *([registration] if registration else []), return_exceptions=True)
