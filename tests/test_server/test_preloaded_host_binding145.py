"""Preloaded Agents need the same per-instance Host binding admission.

Cold fixtures exercise the real factory, Runner, RunManager and installed SDK.
Their Agent body only emits a constant; providers and external I/O are disabled.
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
from pathlib import Path
import socket
import sys
import sysconfig

folder = Path(sys.argv[1]).resolve()
scenario = sys.argv[2]
stdlib_socket = Path(sysconfig.get_path('stdlib')).resolve() / 'socket.py'
assert Path(socket.__file__).resolve() == stdlib_socket
loop = asyncio.new_event_loop()  # Verified stdlib Windows private wakeup pair.
denied = []

def audit(event, args):
    if event == 'open':
        try:
            path = Path(args[0]).absolute()
        except (TypeError, ValueError):
            return
        if path.name in {'.env', 'auth.json', '.credentials.json'} and not path.is_relative_to(folder):
            denied.append(event)
            raise AssertionError('Private configuration I/O prohibited')
    if event in {'socket.connect', 'socket.bind', 'subprocess.Popen', 'os.system'}:
        denied.append(event)
        raise AssertionError('No actual service, model, subprocess, or network allowed')
sys.addaudithook(audit)

import httpx
import soulbot.engine_hooks as hooks
import soulbot.server.agent_loader as loader_module
import soulbot.server.api_server as api_module
import soulrun
from soulbot.agents import BaseAgent
from soulbot.events import Content, Event, Part
from soulbot.runs import SessionKey
from soulbot.server.agent_loader import AgentHostBindingRequiredError, load_error_record
from soulbot.server.api_server import create_app
from soulbot.sessions import InMemorySessionService

calls = []
def callback(*args, **kwargs):
    return None

class Fixture(BaseAgent):
    async def _run_async_impl(self, ctx):
        calls.append(self.name)
        yield Event(author=self.name, invocation_id=ctx.invocation_id,
            content=Content(role='model', parts=[Part(text='OFFLINE_CONSTANT_145')]))

def diagnostic(exc):
    assert isinstance(exc, AgentHostBindingRequiredError), type(exc)
    record = load_error_record(exc)
    assert record['code'] == 'SOULRUN_HOST_BINDING_REQUIRED', record
    assert 'directory' in record['hint'] and 'Host' in record['hint'], record
    assert 'ENGINE_SESSION_OWNERSHIP_CONFLICT' not in str(record)
    assert str(folder) not in str(record)
    return record

async def main():
    agent = Fixture(name='demo', engine_backend=None if scenario == 'plain' else 'soulrun',
        before_agent_callback=callback, after_agent_callback=callback,
        recovery_callback=callback, cancel_callback=callback)
    if scenario == 'bound':
        host = folder / 'host'
        host.mkdir()
        hooks.attach_engine_hooks(agent, host, register_engine=False)
        assert agent._engine_data_root is not None
    if scenario == 'foreign_same_name':
        hooks._ENGINE_DIRS['demo'] = folder / 'foreign' / '.soulrun_cache'
    original_global = dict(hooks._ENGINE_DIRS)
    agents_dir = None
    if scenario == 'with_dir_unbound':
        agents_dir = folder / 'agents'
        agents_dir.mkdir()
    registry = {'demo': agent}
    before = {str(p.relative_to(folder)) for p in folder.rglob('*')}
    service = InMemorySessionService()
    try:
        app = create_app(agents_dir=agents_dir, agents=registry, session_service=service,
            cli_name='fixture145', dev_ui=False)
    except AgentHostBindingRequiredError as exc:
        assert scenario in {'unbound', 'foreign_same_name'}, scenario
        assert registry == {'demo': agent} and registry['demo'] is agent
        assert agent._engine_data_root is None and calls == []
        assert hooks._ENGINE_DIRS == original_global
        assert before == {str(p.relative_to(folder)) for p in folder.rglob('*')}
        return {'early_rejection': True, 'diagnostic': diagnostic(exc), 'agent_body_calls': len(calls)}
    if scenario in {'unbound', 'foreign_same_name'}:
        raise AssertionError('HEALTH145: unbound explicit SoulRun Agent must be rejected before create_app returns')
    runtime = app.state.soulbot_runtime
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://fixture') as client:
        listing = (await client.get('/list-apps')).json()
        if scenario == 'with_dir_unbound':
            assert runtime.loaded_agents == {} and runtime.runners == {} and listing == []
            record = runtime.loader.load_errors['demo']
            assert record['code'] == 'SOULRUN_HOST_BINDING_REQUIRED', record
            assert 'directory' in record['hint'] and 'Host' in record['hint'], record
            assert runtime.engine_dirs == {} and calls == []
            assert not (agents_dir / 'demo').exists()
            assert not (agents_dir / '.soulrun_cache').exists()
            return {'loader_early_rejection': True, 'diagnostic': record}
        assert runtime.loader is None and listing == ['demo']
        assert runtime.loaded_agents is registry and runtime.loaded_agents['demo'] is agent
        assert list(runtime.runners) == ['demo'] and runtime.engine_dirs == {}
        await service.create_session('fixture145', 'u', session_id='s', agent_name='demo')
        runtime.startup_scan_done = True
        await runtime.run_manager.start()
        try:
            response = await client.post('/runs', json={'app_name': 'demo', 'user_id': 'u',
                'session_id': 's', 'new_message': {'parts': [{'text': 'offline fixture'}]}})
            assert response.status_code == 202, response.text
            deadline = loop.time() + 5
            while True:
                record = await runtime.run_manager.get_run(response.json()['run_id'],
                    key=SessionKey('fixture145', 'u', 's'))
                if record.status.terminal:
                    break
                assert loop.time() < deadline
                await asyncio.sleep(.01)
            assert record.status.value == 'COMPLETED', record.to_dict()
            saved = await service.get_session('fixture145', 'u', 's')
            assert any(part.text == 'OFFLINE_CONSTANT_145' for event in saved.events if event.content
                for part in event.content.parts)
            assert calls == ['demo']
        finally:
            await runtime.run_manager.shutdown()
    return {'loaded': 'demo', 'constant_reply': True, 'terminal': record.status.value,
        'bound': agent._engine_data_root is not None, 'agent_body_calls': len(calls)}

with asyncio.Runner(loop_factory=lambda: loop) as runner:
    result = runner.run(main())
result['denied_events'] = denied
result['stdlib_socket'] = str(stdlib_socket)
result['actual_imports'] = {m.__name__: {'file': str(Path(m.__file__).resolve()),
    'sha256': hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest()}
    for m in (api_module, loader_module, hooks, soulrun)}
print(json.dumps(result))
"""


@pytest.mark.parametrize('scenario', ['unbound', 'foreign_same_name', 'plain', 'bound', 'with_dir_unbound'])
def test_preloaded_host_binding(tmp_path, request, scenario):
    home = tmp_path / '_home'
    home.mkdir()
    env = {key: value for key, value in os.environ.items() if key.upper() in {
        'SYSTEMROOT', 'WINDIR', 'PATH', 'COMSPEC', 'PATHEXT'}}
    env.update(PYTHONPATH=os.pathsep.join(map(str, (_ROOT / 'src', _ROOT))),
        PYTHONDONTWRITEBYTECODE='1', PYTHONNOUSERSITE='1', USERPROFILE=str(home),
        HOME=str(home), APPDATA=str(home / 'roaming'), LOCALAPPDATA=str(home / 'local'),
        TEMP=str(home), TMP=str(home), CLAUDE_CLI='false', CODEX_CLI='false',
        OPENCODE_CLI='false', GEMINI_CLI='false', ACP_ENABLE_FALLBACK='false',
        SOULBOT_ACP_FALLBACK='false', SOULBOT_ENABLE_MESSAGING='false',
        SOULBOT_RESUME_INTERRUPTED_RUNS='false')
    run = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', _CHILD, str(tmp_path), scenario],
        cwd=tmp_path, env=env, text=True, encoding='utf-8', capture_output=True, timeout=45)
    assert run.returncode == 0, run.stdout + run.stderr
    result = json.loads(run.stdout)
    for module, relative in (
        ('soulbot.server.api_server', 'src/soulbot/server/api_server.py'),
        ('soulbot.server.agent_loader', 'src/soulbot/server/agent_loader.py'),
    ):
        source = _ROOT / relative
        assert Path(result['actual_imports'][module]['file']) == source
        assert result['actual_imports'][module]['sha256'] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert result['denied_events'] == []
    request.node.user_properties.append(('cold_probe', json.dumps(result)))
