"""A refused DELETE must not first retire its retained Session generation."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import logging
from pathlib import Path
import shutil
import threading
from types import SimpleNamespace

from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
import pytest
from soulacp import ProviderSessionStore

from soulbot.agents import RunConfig
from soulbot.engine_identity import claim_context, engine_session_lock
from soulbot.models import acp_llm
from soulbot.runs import SessionKey, SessionRunManager, SQLiteRunStore
from soulbot.server.app_state import ServerRuntime
from soulbot.server.routes import sessions as routes
from soulbot.sessions import DatabaseSessionService
from tests.test_aisop.test_execute_engine_v7_host_contract import MINI_AIAP_MD, MINI_PROGRAM
from tests.test_aisop.test_inline_publication import installed_engine_namespace


APP, USER, SID = 'audit102', 'user102', 'session102'
URL = f'/apps/{APP}/users/{USER}/sessions/{SID}'


@pytest.fixture(scope='module', autouse=True)
def native_namespace():
    with installed_engine_namespace():
        yield


class ObservedSessionService(DatabaseSessionService):
    def __init__(self, path):
        super().__init__(str(path))
        self.watch = False
        self.attempted = asyncio.Event()

    @asynccontextmanager
    async def session_run_lock(self, *args, **kwargs):
        if self.watch:
            self.attempted.set()
        async with super().session_run_lock(*args, **kwargs):
            yield


class NoModelRunner:
    def __init__(self, agent):
        self.agent = agent
        self.started = asyncio.Event()

    async def run(self, **_kwargs):
        self.started.set()
        await asyncio.Event().wait()
        if False:
            yield


@pytest.fixture
async def scene(tmp_path, monkeypatch):
    from soulrun import host

    prepare, stop = host.engine('prepare_cache'), host.engine('lib.stop_flow')
    agent_dir = tmp_path / APP
    mini = agent_dir / 'aiap/mini'
    mini.mkdir(parents=True)
    (mini / 'main.aisop.json').write_text(json.dumps(MINI_PROGRAM, ensure_ascii=False), encoding='utf-8')
    (mini / 'AIAP.md').write_text(MINI_AIAP_MD, encoding='utf-8')
    engine = agent_dir / 'soulrun_aiap'
    engine.mkdir()
    for name in ('main.aisop.json', 'AIAP.md'):
        shutil.copyfile(host.program_root() / name, engine / name)
    shutil.copytree(host.program_root() / 'schemas', engine / 'schemas')
    svc = ObservedSessionService(tmp_path / 'sessions.db')
    session = await svc.create_session(APP, USER, agent_name=APP, session_id=SID)
    agent = SimpleNamespace(name=APP, sub_agents=(), engine_backend='soulrun', _engine_data_root=engine)
    await claim_context(SimpleNamespace(agent=agent, session=session, session_service=svc,
        run_config=SimpleNamespace(context={'channel': 'web', 'user_id': USER})))
    native = prepare.prepare_execution_context('SYNTHETIC no-model deletion permission',
        engine_aiap_dir=engine, session_id=SID, origin_channel='web', user_id=USER)
    cache = Path(native['cache_dir'])
    store = ProviderSessionStore()
    monkeypatch.setattr(acp_llm.ACPLlm, '_provider_session_store', store)

    def identity(app=APP, user=USER, agent_name=APP):
        return acp_llm._provider_session_owner(agent_name, user, SID,
            app_name=app, lifecycle_id=session.lifecycle_id)

    owner = identity()
    others = [identity(app='other102'), identity(user='other102')]
    for name in [owner, *others]:
        await store.set_session_id(name, 'codex', 'synthetic-native102')
    manager = SessionRunManager(SQLiteRunStore(tmp_path / 'runs.db'), enable_heartbeat=False)
    await manager.start()
    runner = NoModelRunner(agent)
    runtime = ServerRuntime(agents_dir=tmp_path, loader=None, session_service=svc,
        cli_name=None, loaded_agents={APP: agent}, runners={APP: runner}, bus=None,
        cmd_executor=None, history_service=None, run_manager=manager,
        runner_factory=None, startup_scan_done=True, engine_dirs={APP: engine})
    app = FastAPI()
    app.include_router(routes.create_session_router(runtime=runtime, max_message_parts=128,
        max_message_bytes=10000, max_stream_queue=100, logger=logging.getLogger(__name__)))
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://fixture102') as client:
        subject = SimpleNamespace(svc=svc, session=session, owner=owner, unrelated=others,
            store=store, client=client, manager=manager, runner=runner, stop=stop,
            cache=cache, engine=engine)
        try:
            yield subject
        finally:
            await manager.shutdown(timeout=5)


async def binding(scene):
    return await scene.store.get_session_id(scene.owner, 'codex')


async def check_preserved(scene):
    assert await binding(scene) == 'synthetic-native102'
    current = await scene.svc.get_session(APP, USER, SID)
    assert current is not None and current.lifecycle_id == scene.session.lifecycle_id
    for owner in scene.unrelated:
        assert await scene.store.get_session_id(owner, 'codex') == 'synthetic-native102'


def mark_stop(scene):
    assert scene.stop.mark_stop(scene.cache, 'synthetic102', session_id=SID)['action'] == 'STOPPED'


@pytest.mark.parametrize('mode', ['already_stopped', 'late_stopped', 'explicit_end'])
async def test_original101_stopped_permission_precedes_retirement(scene, mode):
    if mode == 'already_stopped':
        mark_stop(scene)
        response = await scene.client.delete(URL)
    else:
        async with scene.svc.session_run_lock(APP, USER, SID):
            scene.svc.watch = True
            request = asyncio.create_task(scene.client.delete(URL,
                params={'end_stopped': 'true'} if mode == 'explicit_end' else {}))
            await asyncio.wait_for(scene.svc.attempted.wait(), 5)
            assert not request.done() and await binding(scene) == 'synthetic-native102'
            async with engine_session_lock(scene.engine, SID):
                mark_stop(scene)
        response = await asyncio.wait_for(request, 5)
    if mode == 'explicit_end':
        assert response.status_code == 200 and response.json()['session_deleted'] == 1
        assert await binding(scene) is None
        assert await scene.svc.get_session(APP, USER, SID) is None
        assert scene.stop.stop_state.stop_status(scene.cache)['open'] is False
        for owner in scene.unrelated:
            assert await scene.store.get_session_id(owner, 'codex') == 'synthetic-native102'
    else:
        assert response.status_code == 409 and response.json()['detail']['code'] == 'SESSION_HAS_STOPPED_RUN'
        assert scene.stop.stop_state.stop_status(scene.cache)['open'] is True
        await check_preserved(scene)


@pytest.mark.parametrize('status', ['NOT_STOPPED', 'UNKNOWN'])
async def test_native_end_denial_preserves_mapping_and_Session(scene, monkeypatch, status):
    mark_stop(scene)
    monkeypatch.setattr(routes, '_end_stopped_engine_run', lambda _cache: {'status': status})
    response = await scene.client.delete(URL, params={'end_stopped': 'true'})
    assert response.status_code == 409
    assert response.json()['detail'] == {'code': 'ENGINE_END_NOT_APPLIED', 'status': status}
    assert scene.stop.stop_state.stop_status(scene.cache)['open'] is True
    await check_preserved(scene)


async def test_active_run_refusal_never_retires(scene):
    record = await scene.manager.start_run(runner=scene.runner,
        key=SessionKey(APP, USER, SID), message='no model', source_channel='test102', run_config=RunConfig())
    await asyncio.wait_for(scene.runner.started.wait(), 5)
    response = await scene.client.delete(URL)
    assert response.status_code == 409 and response.json()['detail']['code'] == 'SESSION_RUN_ACTIVE'
    await check_preserved(scene)
    assert (await scene.manager.get_run(record.run_id, key=SessionKey(APP, USER, SID))).status.value == 'RUNNING'


async def test_normal_delete_retires_before_deleting_Session(scene, monkeypatch):
    original = scene.svc.delete_session
    calls = []

    async def observed(*args, **kwargs):
        calls.append(await binding(scene))
        assert await scene.svc.get_session(APP, USER, SID) is not None
        await original(*args, **kwargs)

    monkeypatch.setattr(scene.svc, 'delete_session', observed)
    response = await scene.client.delete(URL)
    assert response.status_code == 200 and calls == [None]
    for owner in scene.unrelated:
        assert await scene.store.get_session_id(owner, 'codex') == 'synthetic-native102'


async def test_retirement_failure_still_blocks_Session_delete(scene, monkeypatch):
    async def fail_clear(*_args):
        raise OSError('synthetic102 provider clear failure')

    monkeypatch.setattr(scene.store, 'clear', fail_clear)
    response = await scene.client.delete(URL)
    assert response.status_code == 503
    assert response.json()['detail']['code'] == 'PROVIDER_SESSION_RETIREMENT_PENDING'
    await check_preserved(scene)


async def test_cancelled_request_drains_native_end_then_retires_and_deletes(scene, monkeypatch):
    mark_stop(scene)
    entered, release = threading.Event(), threading.Event()
    original = routes._end_stopped_engine_run

    def delayed(cache):
        entered.set()
        assert release.wait(5)
        return original(cache)

    monkeypatch.setattr(routes, '_end_stopped_engine_run', delayed)
    request = asyncio.create_task(scene.client.delete(URL, params={'end_stopped': 'true'}))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        # End is not yet confirmed: no Provider mutation is authorized.
        await check_preserved(scene)
        request.cancel()
        request.cancel()
        await asyncio.sleep(0)
        assert not request.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(request, 5)
    assert await binding(scene) is None
    assert await scene.svc.get_session(APP, USER, SID) is None
    assert scene.stop.stop_state.stop_status(scene.cache)['open'] is False
    for owner in scene.unrelated:
        assert await scene.store.get_session_id(owner, 'codex') == 'synthetic-native102'
