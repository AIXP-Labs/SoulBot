"""The Host uses one owner and fence for equivalent physical cache roots."""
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

from soulbot import engine_identity as identity
from soulbot.sessions import InMemorySessionService


def extended(path: Path) -> Path:
    return Path('\\\\?\\' + str(path))


async def context(root, *, user='alice', app='app', service=None):
    service = service or InMemorySessionService()
    session = await service.create_session(app, user, agent_name='Agent133', session_id='same133')
    return SimpleNamespace(agent=SimpleNamespace(_engine_data_root=root, engine_backend='soulrun'),
                           session=session, session_service=service, run_config=None)


def old_binding(root, *, user='alice', app='app'):
    resolved = root.resolve()
    digest = hashlib.sha256(os.path.normcase(str(resolved)).encode()).hexdigest()[:32]
    target = resolved.parent / '.soulbot_engine_sessions' / digest / 'owners' / (
        hashlib.sha256(b'same133').hexdigest()[:32] + '.json')
    target.parent.mkdir(parents=True, exist_ok=True)
    value = {'schema': 'soulbot.engine_owner.v1', 'root': str(resolved),
             'app_name': app, 'user_id': user, 'session_id': 'same133'}
    target.write_text(json.dumps(value), encoding='utf-8')
    return target


@pytest.mark.skipif(os.name != 'nt', reason='Actual Windows ordinary/extended filesystem aliases')
@pytest.mark.asyncio
async def test_equivalent_windows_roots_share_binding_and_reject_other_owner(tmp_path):
    root = tmp_path / 'Agent133/.soulrun_cache'
    root.mkdir(parents=True)
    alias = extended(root)
    assert root.samefile(alias)
    assert (root.stat().st_dev, root.stat().st_ino) == (alias.stat().st_dev, alias.stat().st_ino)
    alice = await context(root)
    await identity.claim_context(alice)
    assert identity.host_state_root(root).name == identity.host_state_root(alias).name
    assert identity.binding_user(alias, 'same133', 'app') == 'alice'
    bob = await context(alias, user='bob', service=alice.session_service)
    with pytest.raises(identity.EngineOwnershipError):
        await identity.claim_context(bob)
    assert identity.binding_user(root, 'same133', 'app') == 'alice'
    assert list(root.iterdir()) == []


@pytest.mark.skipif(os.name != 'nt', reason='Actual Windows ordinary/extended filesystem aliases')
@pytest.mark.asyncio
async def test_equivalent_windows_roots_share_the_physical_sid_fence(tmp_path):
    root = tmp_path / 'Agent133/.soulrun_cache'
    root.mkdir(parents=True)
    entered = asyncio.Event()

    async def waiter():
        async with identity.engine_session_lock(extended(root), 'same133'):
            entered.set()

    async with identity.engine_session_lock(root, 'same133'):
        task = asyncio.create_task(waiter())
        try:
            await asyncio.sleep(.06)
            assert not entered.is_set()
        finally:
            if entered.is_set():
                await task
            else:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
    await asyncio.wait_for(waiter(), 2)
    assert entered.is_set()


@pytest.mark.skipif(os.name != 'nt', reason='Actual Windows ordinary/extended filesystem aliases')
@pytest.mark.asyncio
@pytest.mark.parametrize('app', ['app', 'other-app'])
async def test_old_extended_single_binding_is_read_and_preserved(tmp_path, app):
    root = tmp_path / 'Agent133/.soulrun_cache'
    root.mkdir(parents=True)
    old = old_binding(extended(root), app=app)
    raw = old.read_bytes()
    old_lock = old.parent.parent / '.host_sessions.lifecycle/ab.lock'
    old_lock.parent.mkdir()
    old_lock.write_bytes(b'\0')
    before = old_lock.stat()
    assert identity.binding_user(root, 'same133', app) == 'alice'
    await identity.claim_context(await context(root, app=app))
    assert old.read_bytes() == raw
    assert (old_lock.stat().st_dev, old_lock.stat().st_ino) == (before.st_dev, before.st_ino)
    assert identity.binding_user(extended(root), 'same133', app) == 'alice'
    assert list(root.iterdir()) == []


@pytest.mark.skipif(os.name != 'nt', reason='Actual Windows ordinary/extended filesystem aliases')
@pytest.mark.asyncio
@pytest.mark.parametrize(('user', 'app'), [('bob', 'app'), ('alice', 'other-app')])
async def test_old_extended_binding_cannot_be_bypassed_by_normal_spelling(tmp_path, user, app):
    root = tmp_path / 'Agent133/.soulrun_cache'
    root.mkdir(parents=True)
    old = old_binding(extended(root))
    raw = old.read_bytes()
    with pytest.raises(identity.EngineOwnershipError):
        await identity.claim_context(await context(root, user=user, app=app))
    assert old.read_bytes() == raw
    assert not identity._binding_path(root, 'same133').exists()


@pytest.mark.skipif(os.name != 'nt', reason='Actual Windows ordinary/extended filesystem aliases')
@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['other-user', 'other-app', 'corrupt'])
async def test_conflicting_old_alias_bindings_fail_closed_without_replacing_either(tmp_path, fault):
    root = tmp_path / 'Agent133/.soulrun_cache'
    root.mkdir(parents=True)
    ordinary = old_binding(root)
    alias = old_binding(extended(root), user='bob' if fault == 'other-user' else 'alice',
                        app='other-app' if fault == 'other-app' else 'app')
    if fault == 'corrupt':
        alias.write_bytes(b'{')
    before = ordinary.read_bytes(), alias.read_bytes()
    with pytest.raises(identity.EngineOwnershipError):
        await identity.claim_context(await context(root))
    assert identity.binding_user(root, 'same133', 'app') is None
    assert (ordinary.read_bytes(), alias.read_bytes()) == before


@pytest.mark.asyncio
async def test_old_ordinary_binding_remains_compatible_and_distinct_roots_are_independent(tmp_path):
    first, second = [tmp_path / name / '.soulrun_cache' for name in ('first', 'second')]
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    old = old_binding(first)
    raw = old.read_bytes()
    await identity.claim_context(await context(first))
    await identity.claim_context(await context(second, user='bob', app='other-app'))
    assert old.read_bytes() == raw
    assert identity.host_state_root(first).name != identity.host_state_root(second).name
    assert identity.binding_user(first, 'same133', 'app') == 'alice'
    assert identity.binding_user(second, 'same133', 'other-app') == 'bob'
    entered = asyncio.Event()

    async def independent():
        async with identity.engine_session_lock(second, 'same133'):
            entered.set()

    async with identity.engine_session_lock(first, 'same133'):
        await asyncio.wait_for(independent(), 2)
    assert entered.is_set()


@pytest.mark.skipif(os.name != 'nt', reason='Actual standard Windows SoulRun backend binding')
def test_standard_loader_binds_one_physical_cache_and_one_host_key(tmp_path):
    agents = tmp_path / 'agents'
    (agents / 'Agent133/aiap').mkdir(parents=True)
    (agents / 'Agent133/aisp').mkdir()
    (agents / 'Agent133/.soulrun_cache').mkdir()
    # Installed SoulRun and historical directory fixtures own the same plain
    # module names. Keep the standard SDK binding in its own process.
    code = '''
import importlib.util,json,sys
from pathlib import Path
import soulbot
spec=importlib.util.spec_from_file_location('soulbot.engine_identity',sys.argv[2])
identity=importlib.util.module_from_spec(spec)
sys.modules['soulbot.engine_identity']=identity
soulbot.engine_identity=identity
spec.loader.exec_module(identity)
from soulbot.agents import LlmAgent
from soulbot.server.agent_loader import AgentLoader
agents=Path(sys.argv[1])
roots=[]
for configured in (agents,Path(chr(92)*2+'?'+chr(92)+str(agents))):
    loader=AgentLoader(configured)
    agent=loader.bind_engine('Agent133',LlmAgent(name='Agent133',engine_backend='soulrun'))
    roots.append(agent._engine_data_root)
assert roots[0].samefile(roots[1])
assert identity.host_state_root(roots[0]).name==identity.host_state_root(roots[1]).name
print(json.dumps({'same_physical_cache':True,'one_host_key':True,'models':0,'native_calls':0}))
'''
    project = Path(__file__).resolve().parents[2]
    env = {**os.environ, 'PYTHONPATH': str(project / 'src') + os.pathsep + str(project),
           'PYTHONDONTWRITEBYTECODE': '1'}
    env.pop('SOULBOT_ENGINE_TEST_DIR', None)
    result = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', code,
                             str(agents), str(Path(identity.__file__).resolve())],
                            cwd=tmp_path, env=env, capture_output=True, text=True,
                            encoding='utf-8', timeout=30,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)['one_host_key'] is True


def test_windows_unc_and_dos_identity_keys_preserve_other_device_namespaces():
    from soulbot._host_engine_paths import windows_root_key
    assert windows_root_key('C:\\Agent133\\.soulrun_cache') == windows_root_key('\\\\?\\c:\\agent133\\.soulrun_cache')
    assert windows_root_key('\\\\server\\share\\Agent133') == windows_root_key('\\\\?\\UNC\\SERVER\\SHARE\\agent133')
    assert windows_root_key('\\\\?\\Volume{133}\\Agent133').startswith('\\\\?\\volume{133}\\')
    assert windows_root_key('\\\\?\\C:\\Agent133.').endswith('agent133.')
    assert windows_root_key('\\\\?\\C:\\Agent133 ').endswith('agent133 ')


@pytest.mark.skipif(os.name != 'nt', reason='Actual Windows long-path I/O and case aliases')
@pytest.mark.asyncio
async def test_windows_long_io_paths_keep_one_owner_across_prefix_and_case(tmp_path):
    directory = tmp_path / ('long133a' * 10)
    # Keep the >MAX_PATH precondition independent from pytest's base directory.
    while len(str(directory / '.soulrun_cache')) <= 260:
        directory /= 'long133b'
    root = directory / '.soulrun_cache'
    assert len(str(root)) > 260
    alias = extended(root)
    alias.mkdir(parents=True)
    # Ordinary >MAX_PATH I/O depends on the executable/OS long-path policy;
    # identity folding must not force such I/O on a valid extended Path.
    assert alias.samefile(Path(str(alias).upper()))
    await identity.claim_context(await context(alias))
    assert identity.binding_user(alias, 'same133', 'app') == 'alice'
    assert identity.binding_user(Path(str(alias).upper()), 'same133', 'app') == 'alice'
    assert identity._binding_path(alias, 'same133').is_file()


@pytest.mark.skipif(os.name != 'nt', reason='Actual Windows aliases and cross-process fence')
@pytest.mark.asyncio
async def test_equivalent_windows_fence_is_also_shared_across_processes(tmp_path):
    root = tmp_path / 'Agent133/.soulrun_cache'
    root.mkdir(parents=True)
    code = '''
import asyncio,importlib.util,sys
from pathlib import Path
import soulbot
spec=importlib.util.spec_from_file_location('soulbot.engine_identity',sys.argv[2])
identity=importlib.util.module_from_spec(spec)
sys.modules['soulbot.engine_identity']=identity
soulbot.engine_identity=identity
spec.loader.exec_module(identity)
async def main():
    async with identity.engine_session_lock(Path(sys.argv[1]),'same133'):
        print('PHYSICAL_FENCE133',flush=True)
        await asyncio.Event().wait()
asyncio.run(main())
'''
    project = Path(__file__).resolve().parents[2]
    env = {**os.environ, 'PYTHONPATH': str(project / 'src') + os.pathsep + str(project),
           'PYTHONDONTWRITEBYTECODE': '1'}
    process = await asyncio.create_subprocess_exec(
        sys.executable, '-B', '-X', 'utf8', '-c', code, str(root), str(Path(identity.__file__).resolve()),
        cwd=tmp_path, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    entered = asyncio.Event()

    async def waiter():
        async with identity.engine_session_lock(extended(root), 'same133'):
            entered.set()

    task = None
    try:
        assert (await asyncio.wait_for(process.stdout.readline(), 8)).strip() == b'PHYSICAL_FENCE133'
        lock = next((identity.host_state_root(root) / '.host_sessions.lifecycle').glob('*.lock'))
        before = lock.stat()
        task = asyncio.create_task(waiter())
        await asyncio.sleep(.06)
        assert not entered.is_set()
    finally:
        if process.returncode is None:
            process.kill()
        await process.communicate()
        if task is not None:
            await asyncio.wait_for(task, 3)
    assert entered.is_set()
    assert (lock.stat().st_dev, lock.stat().st_ino) == (before.st_dev, before.st_ino)
