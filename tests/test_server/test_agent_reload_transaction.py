"""Failed Agent reload keeps the currently served Host state, not just object identity."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest


SCENE = r'''
import asyncio,json,sys
from pathlib import Path
from unittest.mock import patch
import httpx
from soulbot import engine_hooks
from soulbot.runs import SessionRunManager,SQLiteRunStore
from soulbot.server.api_server import create_app
from soulbot.server import agent_loader
from soulbot.server.app_state import ServerRuntime
from soulbot.sessions import InMemorySessionService

async def main():
    folder,phase=Path(sys.argv[1]),sys.argv[2]
    package=folder/'agents/demo';package.mkdir(parents=True)
    entry=package/'agent.py'
    valid="from soulbot.agents import LlmAgent\nroot_agent=LlmAgent(name='demo',model='test',engine_backend='soulrun')\n"
    entry.write_text(valid,encoding='utf-8')
    (package/'.env').write_text('REVIEW_RELOAD_TOKEN=before\n',encoding='utf-8')
    service=InMemorySessionService()
    await service.create_session('cli','alice',session_id='s',agent_name='demo')
    store=SQLiteRunStore(folder/'runs.db')
    manager=SessionRunManager(store,enable_heartbeat=False,retention_days=0)
    app=create_app(agents_dir=folder/'agents',session_service=service,run_manager=manager,
        cli_name='cli',dev_ui=False,close_run_manager_on_shutdown=False)
    runtime=app.state.soulbot_runtime
    runtime.startup_scan_done=True
    await manager.start()
    loader=runtime.loader
    old_agent,old_runner=runtime.loaded_agents['demo'],runtime.runners['demo']
    old_env=loader.get_agent_env('demo')
    old_modules=loader.owned_agent_modules('demo')
    root=runtime.engine_dirs['demo']
    foreign=folder/'other-app/.soulrun_cache'
    if phase=='foreign':engine_hooks._ENGINE_DIRS['demo']=foreign
    expected_global=engine_hooks.engine_dir_for('demo')
    (package/'.env').write_text('REVIEW_RELOAD_TOKEN=after\n',encoding='utf-8')
    if phase=='syntax':entry.write_text('root_agent = (\n',encoding='utf-8')
    if phase=='import':entry.write_text('raise ImportError("synthetic")\n',encoding='utf-8')
    real_attach=agent_loader.attach_engine_hooks
    real_prepare=ServerRuntime.prepare_agent
    real_factory=runtime.runner_factory
    flags=[]
    def attach(*args,**kwargs):
        flags.append(kwargs.get('register_engine',True))
        result=real_attach(*args,**kwargs)
        if phase=='attach':raise ValueError('synthetic attach failure')
        return result
    def prepare(self,agent):
        if phase in {'prepare','foreign'}:raise ValueError('synthetic prepare failure')
        return real_prepare(self,agent)
    def factory(*args,**kwargs):
        if phase=='build':raise ValueError('synthetic build failure')
        return real_factory(*args,**kwargs)
    runtime.runner_factory=factory
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app,raise_app_exceptions=False),base_url='http://temporary.local') as client:
        with patch.object(agent_loader,'attach_engine_hooks',attach),patch.object(ServerRuntime,'prepare_agent',prepare):
            response=await client.post('/agents/demo/reload')
        checks={'failed_500':response.status_code==500,
            'old_agent_same':runtime.loaded_agents['demo'] is old_agent,
            'old_runner_same':runtime.runners['demo'] is old_runner,
            'old_runtime_root':runtime.engine_dirs.get('demo')==root,
            'global_owner_preserved':engine_hooks.engine_dir_for('demo')==expected_global,
            'old_env_same':loader.get_agent_env('demo') is old_env and old_env['REVIEW_RELOAD_TOKEN']=='before',
            'private_modules_same':loader.owned_agent_modules('demo')==old_modules,
            'stage_did_not_publish_process_registry':all(flag is False for flag in flags)}
        entry.write_text(valid,encoding='utf-8');runtime.runner_factory=real_factory
        retry=await client.post('/agents/demo/reload')
        checks.update(retry_200=retry.status_code==200,new_agent_published=runtime.loaded_agents['demo'] is not old_agent,
            new_runner_published=runtime.runners['demo'] is not old_runner,
            new_env_published=loader.get_agent_env('demo')['REVIEW_RELOAD_TOKEN']=='after',
            runtime_root_preserved=runtime.engine_dirs.get('demo')==root,
            foreign_not_overwritten=phase!='foreign' or engine_hooks.engine_dir_for('demo')==foreign)
    await manager.shutdown()
    checks['shutdown_complete']=manager._shutdown_complete
    print(json.dumps(checks))
asyncio.run(main())
'''


@pytest.mark.parametrize('phase', ['syntax', 'import', 'attach', 'prepare', 'build', 'foreign'])
def test_failed_reload_preserves_framework_bookkeeping_and_healthy_retry(tmp_path, phase):
    root = Path(__file__).resolve().parents[2]
    env = {**os.environ, 'PYTHONPATH': str(root / 'src') + os.pathsep + str(root),
           'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONUTF8': '1'}
    for key in ('SOULBOT_API_KEY', 'PYTEST_ADDOPTS', 'SOULBOT_STORAGE_STAGE', 'SOULBOT_ENGINE_TEST_DIR'):
        env.pop(key, None)
    result = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', SCENE, str(tmp_path), phase],
                            capture_output=True, text=True, encoding='utf-8', timeout=45, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    checks = json.loads(result.stdout)
    assert checks and all(value is True for value in checks.values()), checks


@pytest.mark.asyncio
async def test_staged_load_keeps_old_registries_until_commit(tmp_path):
    from soulbot import engine_hooks
    from soulbot.server.agent_loader import AgentLoader
    package = tmp_path / 'demo'
    package.mkdir()
    (package / 'agent.py').write_text(
        "from soulbot.agents import LlmAgent\nroot_agent=LlmAgent(name='demo',model='test')\n", encoding='utf-8')
    # A non-engine reload can retire this loader's old Engine entry on commit,
    # while loading the replacement leaves the served root untouched.
    old_root = package / '.soulrun_cache'
    loader = AgentLoader(tmp_path, engine_dirs={'demo': old_root})
    previous = engine_hooks._ENGINE_DIRS.get('demo')
    engine_hooks._ENGINE_DIRS['demo'] = old_root
    try:
        transaction = loader.begin_reload('demo')
        transaction.load()
        assert loader.engine_dirs['demo'] == old_root
        assert engine_hooks.engine_dir_for('demo') == old_root
        transaction.commit()
        assert 'demo' not in loader.engine_dirs
        assert engine_hooks.engine_dir_for('demo') is None
    finally:
        if previous is None:
            engine_hooks._ENGINE_DIRS.pop('demo', None)
        else:
            engine_hooks._ENGINE_DIRS['demo'] = previous


def test_rollback_does_not_overwrite_a_newer_private_module(tmp_path):
    from types import ModuleType
    from soulbot.server.agent_loader import AgentLoader
    package = tmp_path / 'demo'
    package.mkdir()
    (package / 'agent.py').write_text(
        "from soulbot.agents import LlmAgent\nroot_agent=LlmAgent(name='demo',model='test')\n", encoding='utf-8')
    loader = AgentLoader(tmp_path)
    loader.load_agent('demo')
    transaction = loader.begin_reload('demo')
    transaction.load()
    slots = loader.owned_agent_modules('demo')
    name = next(iter(slots))
    newer = ModuleType(name)
    sys.modules[name] = newer
    try:
        transaction.rollback()
        assert sys.modules[name] is newer
    finally:
        loader.clear_agent_cache('demo')


def _in_memory_stage(tmp_path):
    from types import SimpleNamespace
    from soulbot import engine_hooks
    from soulbot.server.agent_reload import AgentReload
    before, after = tmp_path / 'before', tmp_path / 'after'
    loader = SimpleNamespace(engine_dirs={'demo': before}, _agent_envs={'demo': {'value': 'before'}})
    stage = AgentReload(loader, 'demo')
    stage.agent = object()
    stage.staged = SimpleNamespace(engine_dirs={'demo': after}, _agent_envs={'demo': {'value': 'after'}})
    stage.before_global = before
    engine_hooks._ENGINE_DIRS['demo'] = before
    return stage, before, after


def test_commit_serializes_foreign_publication_before_comparing_and_writing(tmp_path):
    from soulbot import engine_hooks
    from soulbot.server.agent_loader import _ENV_OVERLAY_LOCK
    stage, before, after = _in_memory_stage(tmp_path)
    foreign = tmp_path / 'foreign'
    entered, release, completed = threading.Event(), threading.Event(), threading.Event()
    errors = []

    def publish_foreign():
        with _ENV_OVERLAY_LOCK:
            entered.set()
            if not release.wait(5):
                errors.append('test release timed out')
            engine_hooks._ENGINE_DIRS['demo'] = foreign

    def commit():
        try:
            stage.commit()
        except BaseException as exc:
            errors.append(exc)
        finally:
            completed.set()

    publisher = threading.Thread(target=publish_foreign)
    committer = threading.Thread(target=commit)
    publisher.start()
    try:
        assert entered.wait(5)
        committer.start()
        assert not completed.wait(0.05), 'Commit must not pass a foreign loader holding the registry lock'
        assert engine_hooks._ENGINE_DIRS['demo'] == before
    finally:
        release.set()
        publisher.join(5)
        if committer.ident is not None:
            committer.join(5)
    assert not errors and not publisher.is_alive() and not committer.is_alive()
    assert stage.loader.engine_dirs['demo'] == after
    assert engine_hooks._ENGINE_DIRS['demo'] == foreign


@pytest.mark.asyncio
async def test_publication_wait_is_cooperative_and_served_state_stays_old(tmp_path):
    import asyncio
    from soulbot import engine_hooks
    from soulbot.server.agent_loader import _ENV_OVERLAY_LOCK
    stage, before, after = _in_memory_stage(tmp_path)
    entered, release = threading.Event(), threading.Event()
    served = {'agent': 'old', 'runner': 'old'}

    def hold():
        with _ENV_OVERLAY_LOCK:
            entered.set()
            release.wait(5)

    worker = threading.Thread(target=hold)
    worker.start()
    task = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)

        async def publish():
            async with stage.publication():
                stage.commit()
                served.update(agent='new', runner='new')

        task = asyncio.create_task(publish())
        await asyncio.wait_for(asyncio.sleep(0.02), 1)
        assert not task.done()
        assert served == {'agent': 'old', 'runner': 'old'}
        assert stage.loader.engine_dirs['demo'] == before
        release.set()
        await asyncio.wait_for(task, 5)
        assert stage.loader.engine_dirs['demo'] == after
        assert engine_hooks._ENGINE_DIRS['demo'] == after
        assert served == {'agent': 'new', 'runner': 'new'}
    finally:
        release.set()
        worker.join(5)
        if task is not None and not task.done():
            await task
