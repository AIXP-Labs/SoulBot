"""The opt-in Host must not mix program files, run data or predecessor history."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from soulbot.agents import LlmAgent
from soulbot.engine_hooks import engine_dir_of
from soulbot.engine_paths import ENGINE_DIRNAME, engine_directories
from soulbot.server.routes.engine_view import create_engine_view_router
from tests.test_server.test_engine_view_api import _index


def cold(source, *arguments):
    env = {**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[2] / 'src'),
           'PYTHONDONTWRITEBYTECODE': '1'}
    for key in ('SOULBOT_ENGINE_TEST_DIR', 'SOULBOT_TEST_REFERENCE_ROOT'):
        env.pop(key, None)
    result = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', source, *map(str, arguments)],
                            env=env, text=True, encoding='utf-8', capture_output=True, timeout=45)
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def test_backend_declaration_is_optional_and_not_serialized():
    old = LlmAgent(name='old', model='test')
    new = LlmAgent(name='new', model='test', engine_backend='soulrun')
    assert old.engine_backend is None
    assert new.engine_backend == 'soulrun'
    assert 'engine_backend' not in new.model_dump()
    with pytest.raises(ValueError):
        LlmAgent(name='bad', model='test', engine_backend='guess')


def test_explicit_package_backend_separates_roots_without_creating_data(tmp_path):
    from soulbot.engine_paths import program_directory
    (tmp_path / 'aiap').mkdir()
    old = tmp_path / ENGINE_DIRNAME
    (old / 'python_tools').mkdir(parents=True)
    assert engine_dir_of(tmp_path) == old
    data = engine_dir_of(tmp_path, backend='soulrun')
    assert data == tmp_path / '.soulrun_cache'
    assert program_directory(data) != data
    assert (program_directory(data) / 'python_tools/lib/engine_core.py').is_file()
    assert not data.exists()


def test_history_roots_include_both_predecessors_and_new_data(tmp_path):
    names = ['soulrun_aiap', 'soulbot_execute_engine_aiap', '.soulrun_cache']
    for name in names:
        (tmp_path / name).mkdir()
    assert {p.name for p in engine_directories(tmp_path)} == set(names)


def test_attach_uses_installed_core_and_preserves_custom_callbacks(tmp_path):
    (tmp_path / 'aiap').mkdir()
    result = cold('''
import json, sys
from pathlib import Path
from soulbot.agents import LlmAgent
from soulbot.engine_hooks import attach_engine_hooks, engine_dir_for
from soulrun import host
def custom(*a, **k): return None
agent = LlmAgent(name='new', model='test', engine_backend='soulrun',
    before_agent_callback=custom, after_agent_callback=custom,
    recovery_callback=custom, cancel_callback=custom)
attach_engine_hooks(agent, Path(sys.argv[1]))
print(json.dumps(dict(data=str(engine_dir_for('new')),
    loaded=str(Path(host.engine('prepare_cache').__file__).resolve()),
    callbacks=all(getattr(agent, k) is custom for k in
        ('before_agent_callback','after_agent_callback','recovery_callback','cancel_callback')))))
''', tmp_path)
    assert Path(result['data']) == tmp_path / '.soulrun_cache'
    assert 'site-packages' in result['loaded']
    assert result['callbacks']
    assert not (tmp_path / '.soulrun_cache').exists()


def test_foreign_core_cannot_be_adopted_or_replace_modules(tmp_path):
    result = cold('''
import json, sys, types
from pathlib import Path
from soulbot.agents import LlmAgent
from soulbot.engine_hooks import attach_engine_hooks, engine_dir_for
foreign = types.ModuleType('prepare_cache'); foreign.__file__ = str(Path(sys.argv[1])/'foreign.py')
sys.modules['prepare_cache'] = foreign
try:
    attach_engine_hooks(LlmAgent(name='new', model='test', engine_backend='soulrun'), Path(sys.argv[1]))
except Exception as exc:
    print(json.dumps(dict(code=getattr(exc,'code',None), preserved=sys.modules['prepare_cache'] is foreign,
                         unregistered=engine_dir_for('new') is None)))
else:
    raise AssertionError('A foreign core was accepted')
''', tmp_path)
    assert result == dict(code='ENGINE_NAME_CLASH', preserved=True, unregistered=True)


def test_same_named_apps_are_task_scoped_and_binding_is_restored(tmp_path):
    result = cold('''
import asyncio, json, sys
from pathlib import Path
from soulbot.agents import LlmAgent
from soulbot.engine_hooks import attach_engine_hooks, engine_dir_for, engine_scope
root=Path(sys.argv[1])
agents=[]
for name in ('first','second'):
    target=root/name;target.mkdir()
    agents.append(attach_engine_hooks(LlmAgent(name='same',model='test',engine_backend='soulrun'),target))
async def one(agent):
    with engine_scope(agent):
        await asyncio.sleep(0.01)
        return str(engine_dir_for('same'))
async def go():return await asyncio.gather(*(one(agent) for agent in agents))
values=asyncio.run(go())
try:
    with engine_scope(agents[0]):raise ValueError('expected')
except ValueError:pass
print(json.dumps(dict(values=values,restored=str(engine_dir_for('same')))))
''', tmp_path)
    assert result['values'] == [str(tmp_path / n / '.soulrun_cache') for n in ('first', 'second')]
    assert result['restored'] == str(tmp_path / 'second/.soulrun_cache')


def test_unbound_agent_shields_same_named_engine_in_and_outside_nested_scope(tmp_path, monkeypatch):
    from soulbot.engine_hooks import _ENGINE_DIRS, engine_dir_for, engine_scope

    name = 'same'
    foreign_root = tmp_path / 'foreign'
    bound = LlmAgent(name=name, model='test')
    bound._engine_data_root = tmp_path / 'bound'
    plain = LlmAgent(name=name, model='test')
    monkeypatch.setitem(_ENGINE_DIRS, name, foreign_root)

    with engine_scope(plain):
        assert engine_dir_for(name) is None
    with engine_scope(bound):
        assert engine_dir_for(name) == bound._engine_data_root
        with engine_scope(plain):
            assert engine_dir_for(name) is None
        assert engine_dir_for(name) == bound._engine_data_root
    assert engine_dir_for(name) == foreign_root


def test_directory_attach_after_package_load_also_refuses_mixed_execution(tmp_path):
    root = tmp_path / 'soulrun_aiap/python_tools'
    root.mkdir(parents=True)
    result = cold('''
import json,sys
from pathlib import Path
from soulrun import host
from soulbot.agents import LlmAgent
from soulbot.engine_hooks import attach_engine_hooks, engine_dir_for
loaded=host.engine('prepare_cache')
try:attach_engine_hooks(LlmAgent(name='legacy',model='test'),Path(sys.argv[1]))
except ValueError as exc:
    print(json.dumps(dict(refused='ENGINE_NAME_CLASH' in str(exc),
        unchanged=sys.modules['prepare_cache'] is loaded,unregistered=engine_dir_for('legacy') is None)))
else:raise AssertionError('Reverse module mixing was accepted')
''', tmp_path)
    assert result == dict(refused=True, unchanged=True, unregistered=True)


def test_loader_and_preloaded_app_use_the_same_explicit_data_root(tmp_path):
    package = tmp_path / 'demo'
    package.mkdir()
    (package / 'agent.py').write_text(
        "from soulbot.agents import LlmAgent\nroot_agent=LlmAgent(name='demo',model='test',engine_backend='soulrun')\n",
        encoding='utf-8')
    result = cold('''
import json,sys
from pathlib import Path
from soulbot.server.agent_loader import AgentLoader
from soulbot.server.api_server import create_app
from soulbot.sessions import InMemorySessionService
from soulbot.engine_hooks import engine_dir_for
folder=Path(sys.argv[1]);registry={};loader=AgentLoader(folder,engine_dirs=registry)
agent=loader.load_agent('demo');root=folder/'demo/.soulrun_cache'
app=create_app(agents_dir=folder,agents={'demo':agent},session_service=InMemorySessionService(),dev_ui=False)
runtime=app.state.soulbot_runtime
ok=registry==runtime.engine_dirs=={'demo':root}
loader.clear_agent_cache('demo')
print(json.dumps(dict(bound=ok,cleared=not registry and engine_dir_for('demo') is None,data_created=root.exists())))
''', tmp_path)
    assert result == dict(bound=True, cleared=True, data_created=False)


def test_agent_environment_cannot_silently_select_an_unqualified_external_root(tmp_path):
    agent = tmp_path / 'demo'
    agent.mkdir()
    (agent / 'agent.py').write_text(
        "from soulbot.agents import LlmAgent\nroot_agent=LlmAgent(name='demo',model='test',engine_backend='soulrun')\n",
        encoding='utf-8')
    external = tmp_path / 'external-cache'
    (agent / '.env').write_text('SOULRUN_CACHE_DIR=' + str(external) + '\n', encoding='utf-8')
    result = cold('''
import json,sys,os
from pathlib import Path
from soulbot.server.agent_loader import AgentLoader
folder=Path(sys.argv[1]);old=os.environ.get('SOULRUN_CACHE_DIR');registry={}
try:AgentLoader(folder,engine_dirs=registry).load_agent('demo')
except ValueError as exc:
    print(json.dumps(dict(refused='standard-layout' in str(exc),restored=os.environ.get('SOULRUN_CACHE_DIR')==old,
                         unregistered=not registry,unwritten=not (folder/'external-cache').exists())))
else:raise AssertionError('Agent env was ignored or an unqualified root was accepted')
''', tmp_path)
    assert result == dict(refused=True, restored=True, unregistered=True, unwritten=True)


def test_real_api_prepares_under_bound_root_even_if_process_cache_setting_changes(tmp_path):
    program = tmp_path / 'aiap/demo/main.aisop.json'
    program.parent.mkdir(parents=True)
    program.write_text(json.dumps([
        {'role': 'system', 'content': {'protocol': 'AIAP V1.0.0', 'id': 'demo.main', 'name': 'Demo',
            'version': '1.0.0', 'summary': 'A short generic test', 'loading_mode': 'normal', 'trust_level': 2}},
        {'role': 'user', 'content': {'instruction': 'RUN aisop.main', 'user_input': '{user_input}',
            'aisop': {'main': 'graph TD\n Start[Start] --> endNode((End))'},
            'functions': {'Start': {'step1': 'Provide the requested explanation.'}}}}
    ]), encoding='utf-8')
    result = cold('''
import importlib.util,json,os,sys
from pathlib import Path
from types import SimpleNamespace
from soulbot.engine_hooks import attach_engine_hooks
from soulbot.agents import RunConfig
from soulbot.events import Event,Content,Part
root=Path(sys.argv[1])
entry=Path(__import__('soulbot').__file__).parent/'templates/basic/agent.py'
spec=importlib.util.spec_from_file_location('pilot_actual',entry)
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
module._AGENT_DIR=root
agent=attach_engine_hooks(module.root_agent,root)
os.environ['SOULRUN_CACHE_DIR']=str(root/'wrong-unbound-root')
event=Event(author='user',invocation_id='actual',content=Content(role='user',parts=[Part(text='Run the demo')]))
ctx=SimpleNamespace(agent=agent,session=SimpleNamespace(id='actual-session',events=[event]),invocation_id='actual',
    run_config=RunConfig(context={'channel':'web','user_id':'test-user'}))
prompt=agent.instruction(ctx)
indices=list((root/'.soulrun_cache/.execution_cache').glob('*/_index.json'))
index=json.loads(indices[0].read_bytes())
opening=json.loads(prompt)[1]['content']['x_soulbot']['soulrun']['opening']
print(json.dumps(dict(count=len(indices),session=index['session_id'],policy=opening.startswith('ASSERT'),
    wrong=(root/'wrong-unbound-root').exists(),context='[EXECUTION CONTEXT]' in prompt,
    slim='[LOADED AISOP: engine_node.aisop.json]' in prompt)))
''', tmp_path)
    assert result == dict(count=1, session='actual-session', policy=True, wrong=False, context=True, slim=True)


def test_legacy_pending_answer_in_package_agent_is_read_only(tmp_path):
    old = tmp_path / ENGINE_DIRNAME / '.execution_cache/1'
    old.mkdir(parents=True)
    index = _index('old', 'WAITING_USER')
    index['user_language'] = 'en'
    (old / '_index.json').write_text(json.dumps(index), encoding='utf-8')
    before = ((old / '_index.json').read_bytes(), (old / '_index.json').stat().st_mtime_ns)
    result = cold('''
import asyncio, json, sys
from pathlib import Path
from types import SimpleNamespace
from soulbot.agents import LlmAgent, RunConfig
from soulbot.events import Event, Content, Part
from soulbot.engine_hooks import attach_engine_hooks
agent = attach_engine_hooks(LlmAgent(name='new',model='test',engine_backend='soulrun'),Path(sys.argv[1]))
event=Event(author='user',invocation_id='t',content=Content(role='user',parts=[Part(text='1')]))
ctx=SimpleNamespace(session=SimpleNamespace(id='old',events=[event]),invocation_id='t',run_config=RunConfig())
reply=asyncio.run(agent.before_agent_callback(ctx))
print(json.dumps(dict(text=reply.parts[0].text if reply else None)))
''', tmp_path)
    assert 'READ_ONLY' in result['text']
    assert not (tmp_path / '.soulrun_cache').exists()
    assert before == ((old / '_index.json').read_bytes(), (old / '_index.json').stat().st_mtime_ns)


def test_all_three_history_roots_are_listed_without_rebinding(tmp_path):
    app_dir = tmp_path / 'demo'
    for n, name in enumerate(['soulrun_aiap', 'soulbot_execute_engine_aiap', '.soulrun_cache']):
        cache = app_dir / name / '.execution_cache/1'
        cache.mkdir(parents=True)
        index = _index('same', 'COMPLETED')
        index['trace_id'] = f'trace-{n}'
        (cache / '_index.json').write_text(json.dumps(index), encoding='utf-8')
    app = FastAPI()
    app.include_router(create_engine_view_router(agents_dir=tmp_path))
    with TestClient(app) as client:
        prefix = '/apps/demo/users/u/sessions/same/engine/runs'
        rows = client.get(prefix).json()
        assert len(rows) == 3
        # Refusing ambiguity is necessary, but not a successful full-history migration.
        assert client.get(prefix + '/1/view').status_code == 409
