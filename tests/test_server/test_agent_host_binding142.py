"""Fail early for an opt-in Agent whose entry cannot supply its Host binding.

Cold cases use the installed SoulRun and the official Loader/Runner/API. The
Agent body yields a constant and has no model, service, or provider transport.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


_ROOT = Path(__file__).resolve().parents[2]
_CHILD = r"""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys

folder = Path(sys.argv[1]).resolve()
scenario = sys.argv[2]
loop = asyncio.new_event_loop()  # Windows' private wakeup pair precedes the audit.

def audit(event, args):
    if event == 'open':
        try:
            path = Path(args[0]).absolute()
        except (TypeError, ValueError):
            return
        if path.name in {'.env', 'auth.json', '.credentials.json'} and not path.is_relative_to(folder):
            raise AssertionError('Private configuration I/O prohibited')
    if event in {'socket.connect', 'socket.bind', 'subprocess.Popen', 'os.system'}:
        raise AssertionError('No actual service, model, subprocess, or network allowed')
sys.addaudithook(audit)

import httpx
import soulbot.engine_hooks as hooks
import soulbot.server.agent_loader as module
from soulbot.server.agent_loader import AgentLoader, load_error_record
from soulbot.server.api_server import create_app
from soulbot.sessions import InMemorySessionService
import soulrun

def atomic(path, source):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(source, encoding='utf-8')
    os.replace(temporary, path)

def source(backend=None, bound=False, name='demo'):
    value = "''.join(('soul', 'run'))" if backend == 'computed' else repr(backend)
    text = '''from soulbot.agents import BaseAgent
from soulbot.events import Content, Event, Part
def callback(*args, **kwargs): return None
class Fixture(BaseAgent):
    async def _run_async_impl(self, ctx):
        yield Event(author=self.name, invocation_id=ctx.invocation_id,
            content=Content(role='model', parts=[Part(text='OFFLINE_CONSTANT')]))
root_agent=Fixture(name=NAME,engine_backend=BACKEND,
    before_agent_callback=callback,after_agent_callback=callback,
    recovery_callback=callback,cancel_callback=callback)
'''.replace('BACKEND', value).replace('NAME', repr(name))
    if bound:
        text += '''from pathlib import Path
from soulbot.engine_hooks import attach_engine_hooks
attach_engine_hooks(root_agent, Path(__file__).parent / '_host', register_engine=False)
'''
    return text

def diagnostic(record):
    assert record['code'] == 'SOULRUN_HOST_BINDING_REQUIRED', record
    assert 'directory' in record['hint'] and 'Host' in record['hint'], record
    assert 'ENGINE_SESSION_OWNERSHIP_CONFLICT' not in str(record)
    assert str(folder) not in str(record)

async def run_constant(runtime, service, name='demo'):
    await service.create_session('fixture142', 'u', session_id='s', agent_name=name)
    events = [event async for event in runtime.runners[name].run(
        user_id='u', session_id='s', message='offline fixture')]
    assert any(part.text == 'OFFLINE_CONSTANT' for event in events if event.content
               for part in event.content.parts)
    runtime.startup_scan_done = True
    await runtime.run_manager.start()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://fixture') as client:
            response = await client.post('/runs', json={'app_name': name, 'user_id': 'u',
                'session_id': 's', 'new_message': {'parts': [{'text': 'offline fixture'}]}})
            assert response.status_code == 202, response.text
            key = runtime.session_key(name, 'u', 's')
            deadline = loop.time() + 5
            while True:
                record = await runtime.run_manager.get_run(response.json()['run_id'], key=key)
                if record.status.terminal:
                    break
                assert loop.time() < deadline
                await asyncio.sleep(.01)
            assert record.status.value == 'COMPLETED', record
    finally:
        await runtime.run_manager.shutdown()

async def main():
    global app
    agents = folder / 'agents'
    agents.mkdir()
    entry = agents / 'demo.py'
    preloaded = None
    if scenario == 'directory_soulrun':
        (agents/'demo').mkdir()
        entry = agents/'demo/agent.py'
        atomic(entry, source('soulrun'))
    elif scenario == 'computed_soulrun':
        atomic(entry, source('computed'))
    elif scenario == 'singlefile_name':
        entry = agents/'singlefile.py'
        atomic(entry, source(name='singlefile'))
    elif scenario.startswith('preloaded_') or scenario.startswith('direct_') or scenario == 'foreign_same_name':
        atomic(agents/'_fixture.py', source('soulrun', scenario == 'preloaded_bound'))
        if scenario == 'preloaded_bound':
            (agents/'_host').mkdir()
        fixture = AgentLoader._import_from_path('_fixture', agents/'_fixture.py')
        preloaded = {'demo': fixture.root_agent}
        if scenario.startswith('direct_'):
            loader = AgentLoader(agents)
            if scenario == 'direct_load':
                atomic(entry, source('computed'))
            try:
                if scenario == 'direct_load':
                    loader.load_agent('demo')
                else:
                    loader.bind_engine('demo', fixture.root_agent)
            except ValueError as exc:
                diagnostic(load_error_record(exc))
            else:
                raise AssertionError('Unbound opt-in Agent was accepted')
            assert loader.engine_dirs == {} and not (agents/'demo').exists()
            return {'early_rejection': True}
        if scenario == 'foreign_same_name':
            hooks._ENGINE_DIRS['demo'] = folder/'unrelated/.soulrun_cache'
    else:
        bound = scenario in {'single_bound', 'reload_bound'}
        if bound:
            (agents/'_host').mkdir()
        atomic(entry, source('soulrun' if scenario in {'single_soulrun', 'single_bound', 'reload_bound'} else None, bound))
    service = InMemorySessionService()
    app = create_app(agents_dir=agents, agents=preloaded, session_service=service,
                     cli_name='fixture142', dev_ui=False)
    runtime = app.state.soulbot_runtime
    reject = scenario in {'single_soulrun', 'computed_soulrun', 'preloaded_unbound', 'foreign_same_name'}
    if reject:
        assert runtime.loaded_agents == {} and runtime.runners == {}
        assert runtime.engine_dirs == {}
        diagnostic(runtime.loader.load_errors['demo'])
        if preloaded is None:
            assert runtime.loader.owned_agent_modules('demo') == {}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://fixture') as client:
            assert (await client.get('/list-apps')).json() == []
            rows = (await client.get('/agents/load-errors')).json()['agents']
            assert len(rows) == 1 and rows[0]['name'] == 'demo'
            diagnostic(rows[0])
            response = await client.post('/runs', json={'app_name': 'demo', 'user_id': 'u',
                'session_id': 's', 'new_message': {'parts': [{'text': 'must not run'}]}})
            assert response.status_code == 404, response.text
        assert not (agents/'demo').exists() and not (agents/'.soulrun_cache').exists()
        return {'early_rejection': True, 'load_errors': runtime.loader.load_errors}
    name = 'singlefile' if scenario == 'singlefile_name' else 'demo'
    assert list(runtime.loaded_agents) == [name] and runtime.loader.load_errors == {}
    if scenario.startswith('reload_'):
        original_agent = runtime.loaded_agents['demo']
        original_runner = runtime.runners['demo']
        original_modules = runtime.loader.owned_agent_modules('demo')
        original_engines = dict(runtime.engine_dirs)
        original_global = dict(hooks._ENGINE_DIRS)
        atomic(entry, source('soulrun'))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://fixture') as client:
            failed = await client.post('/agents/demo/reload')
            assert failed.status_code == 500, failed.text
            diagnostic(failed.json()['detail'])
            assert runtime.loaded_agents['demo'] is original_agent
            assert runtime.runners['demo'] is original_runner
            assert runtime.loader.owned_agent_modules('demo') == original_modules
            assert runtime.engine_dirs == original_engines and hooks._ENGINE_DIRS == original_global
            assert runtime.loader.load_errors == {}  # The original served Agent was not skipped.
            await run_constant(runtime, service)
            atomic(entry, source())
            succeeded = await client.post('/agents/demo/reload')
            assert succeeded.status_code == 200, succeeded.text
            assert runtime.loaded_agents['demo'] is not original_agent
        return {'reload_rejected_and_retained': True, 'retry': 200}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://fixture') as client:
        assert (await client.get('/list-apps')).json() == [name]
        if preloaded is None:
            assert (await client.post('/agents/'+name+'/reload')).status_code == 200
    await run_constant(runtime, service, name)
    return {'loaded': name, 'constant_reply': True, 'completed': True}

with asyncio.Runner(loop_factory=lambda: loop) as runner:
    result = runner.run(main())
result['actual_imports'] = {m.__name__: {'file': str(Path(m.__file__).resolve()),
    'sha256': hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest()}
    for m in (module, hooks, soulrun)}
print(json.dumps(result))
"""


def _cold(tmp_path, request, scenario):
    home = tmp_path/'_home'
    home.mkdir()
    env = {key: value for key, value in os.environ.items() if key.upper() in {
        'SYSTEMROOT', 'WINDIR', 'PATH', 'COMSPEC', 'PATHEXT', 'TEMP', 'TMP'}}
    env.update(PYTHONPATH=os.pathsep.join(map(str, (_ROOT/'src', _ROOT))),
               PYTHONDONTWRITEBYTECODE='1', PYTHONNOUSERSITE='1', USERPROFILE=str(home),
               HOME=str(home), APPDATA=str(home/'AppData/Roaming'),
               LOCALAPPDATA=str(home/'AppData/Local'))
    run = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', _CHILD, str(tmp_path), scenario],
                         cwd=tmp_path, env=env, text=True, encoding='utf-8', capture_output=True, timeout=45)
    assert run.returncode == 0, run.stdout + run.stderr
    result = json.loads(run.stdout)
    source = _ROOT/'src/soulbot/server/agent_loader.py'
    assert Path(result['actual_imports']['soulbot.server.agent_loader']['file']) == source
    assert result['actual_imports']['soulbot.server.agent_loader']['sha256'] == hashlib.sha256(source.read_bytes()).hexdigest()
    request.node.user_properties.append(('cold_probe', json.dumps(result)))
    return result


@pytest.mark.parametrize('scenario', [
    'single_plain', 'directory_soulrun', 'single_bound', 'single_soulrun', 'computed_soulrun',
    'preloaded_unbound', 'preloaded_bound', 'foreign_same_name', 'singlefile_name',
    'direct_load', 'direct_bind', 'reload_plain', 'reload_bound',
])
def test_host_binding_admission_and_reload(tmp_path, request, scenario):
    _cold(tmp_path, request, scenario)
