"""docs/05SoulRun 87 (#12): a SoulRun agent reports what the host saw of sub-agents through SoulRun's named doors
(soulrun.host), never through the engine's modules; a door that is missing fails loudly instead of being skipped."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from soulbot import engine_hooks as hooks
from tests.test_aisop.test_alpha129_native_bridge import response, start, terminal, update


@pytest.fixture
def doors(monkeypatch):
    """A SoulRun agent's bridge, with every soulrun.host door recording its call. The engine's modules hold none of the
    dispatch functions, so a call that went past the doors would fail."""
    from soulrun import host
    seen = []
    answers = dict(observe_agent_start=dict(status='START_BOUND', ticket='ticket'),
                   observe_agent_return=dict(status='RETURN_OBSERVED'), observe_agent_task_event=dict(status='TASK_START_BOUND'),
                   observe_resume_failure=dict(status='DELIVERY_FAILURE_BOUND'), resumed_agent_start=None,
                   parent_policy_ref='a' * 64, observe_tool_request=dict(status='REQUEST_BOUND'),
                   observe_tool_result=dict(status='REQUEST_CLOSED'), resolve_tool_parent=dict(status='DIRECT_PARENT'))
    for name, answer in answers.items():
        monkeypatch.setattr(host, name, lambda *a, _name=name, _answer=answer, **kw: seen.append((_name, a, kw)) or _answer)
    monkeypatch.setattr(host, 'dispatches_nodes', lambda index: seen.append(('dispatches_nodes', (index,), {}))
                        or index.get('loading_mode') == 'node')
    monkeypatch.setattr(hooks, 'engine_dir_for', lambda name: Path('agent') / '.soulrun_cache')
    monkeypatch.setattr(hooks, '_latest_cache_for_session', lambda *a: (Path('cache/1'), dict(loading_mode='node')))
    monkeypatch.setattr(hooks.importlib, 'import_module', lambda name: SimpleNamespace())
    return hooks.AgentToolReturnBridge('agent', 'chat', 'parent'), seen


def _called(seen):
    return [name for name, *_ in seen if name != 'dispatches_nodes']


def _call(seen, door):
    return next((args, kw) for name, args, kw in reversed(seen) if name == door)


def test_a_soulrun_agents_sub_agent_start_and_return_go_through_soulruns_doors(doors):
    obj, seen = doors
    start(obj, prompt='bootstrap', run_in_background=False)
    terminal(obj, 'Agent', 'agent-call', dict(status='completed', agentId='child-01234567', prompt='bootstrap', content=[]))
    assert _called(seen) == ['observe_agent_start', 'observe_agent_return']
    args, kw = _call(seen, 'observe_agent_start')
    assert args == (Path('cache/1'), hashlib.sha256(b'bootstrap').hexdigest()) and kw['session_id'] == 'parent'
    returned = _call(seen, 'observe_agent_return')[1]
    assert returned['agent_id'] == 'child-01234567' and returned['observation']['classification'] == 'tool_terminal'


def test_a_resume_its_failure_and_its_sdk_events_go_through_soulruns_doors(doors):
    obj, seen = doors
    start(obj, name='SendMessage', call='send', to='child-01234567', message='bootstrap')
    obj.note(update('SendMessage', 'send', status='failed'))
    obj.note_native_task(dict(sessionId='parent', message=dict(type='system', subtype='task_started', task_id='child-01234567',
                                                               tool_use_id='send', uuid='sdk-1', session_id='parent')))
    assert _called(seen) == ['observe_agent_start', 'observe_resume_failure', 'observe_agent_task_event']
    assert _call(seen, 'observe_agent_start')[1]['resume_agent_id'] == 'child-01234567'
    assert _call(seen, 'observe_resume_failure')[0] == (Path('cache/1'), 'ticket')
    task = _call(seen, 'observe_agent_task_event')[1]
    assert task['event_type'] == 'task_started' and task['agent_id'] == 'child-01234567'


def test_a_completion_seen_through_task_output_asks_soulrun_for_the_start(doors):
    obj, seen = doors
    start(obj, name='TaskOutput', call='poll-call', task_id='child-01234567', block=True)
    terminal(obj, 'TaskOutput', 'poll-call', dict(retrieval_status='success', task=dict(
        task_id='child-01234567', task_type='local_agent', status='completed', prompt='resume bootstrap')))
    assert _called(seen) == ['resumed_agent_start']
    assert _call(seen, 'resumed_agent_start')[1] == dict(session_id='parent', agent_id='child-01234567',
                                                         bootstrap_sha256=hashlib.sha256(b'resume bootstrap').hexdigest())


def test_a_sub_agents_own_tool_calls_and_the_parent_policy_go_through_soulruns_doors(doors, monkeypatch):
    obj, seen = doors
    start(obj, prompt='bootstrap', run_in_background=False)
    child = update('Read', 'child-call', status='pending', rawInput=dict(file_path='data.json'), content=[])
    child['sessionUpdate'] = 'tool_call'
    child['_meta']['claudeCode']['parentToolUseId'] = 'agent-call'
    obj.note(child)
    end = update('Read', 'child-call', status='completed')
    end['_meta']['claudeCode']['parentToolUseId'] = 'agent-call'
    obj.note(end)
    assert _called(seen) == ['observe_agent_start', 'observe_tool_request', 'observe_tool_result']
    assert _call(seen, 'observe_tool_request')[1]['raw_input'] == dict(file_path='data.json')
    assert _call(seen, 'observe_tool_result')[1]['status'] == 'completed'
    assert hooks.native_parent_policy('agent', 'chat', 'parent') == 'a' * 64
    assert _call(seen, 'parent_policy_ref')[0] == (Path('cache/1'), 'parent')


@pytest.mark.parametrize('door', ['observe_agent_start', 'observe_agent_task_event', 'parent_policy_ref'])
def test_a_door_the_installed_soulrun_lacks_is_an_error_not_a_skip(doors, monkeypatch, caplog, door):
    """Before, a function the engine no longer had was skipped without a word (getattr): the run then stopped at every
    resumed gate and nobody saw why. Now the missing door is an error the host logs."""
    from soulrun import host
    obj, seen = doors
    monkeypatch.delattr(host, door)
    start(obj, prompt='bootstrap', run_in_background=False)
    obj.note_native_task(dict(sessionId='parent', message=dict(type='system', subtype='task_started', task_id='child-01234567',
                                                               tool_use_id='send', uuid='sdk-1', session_id='parent')))
    assert hooks.native_parent_policy('agent', 'chat', 'parent') == (None if door == 'parent_policy_ref' else 'a' * 64)
    assert 'AttributeError' in caplog.text


def test_a_soulrun_without_the_dispatch_doors_is_refused_when_the_agent_is_attached(tmp_path):
    """In a fresh process, as the host loads agents (the engine of the package is SoulRun's own there)."""
    source = '''
import json, sys
from pathlib import Path
from soulrun import host
from soulbot.agents import LlmAgent
from soulbot.engine_hooks import DISPATCH_DOORS, attach_engine_hooks, engine_dir_for
complete = attach_engine_hooks(LlmAgent(name='complete', model='test', engine_backend='soulrun'), Path(sys.argv[1]) / 'a')
del host.observe_agent_return
try:
    attach_engine_hooks(LlmAgent(name='older', model='test', engine_backend='soulrun'), Path(sys.argv[1]) / 'b')
except ValueError as exc:
    print(json.dumps(dict(refused=str(exc).split(':')[0], named='observe_agent_return' in str(exc),
                          unregistered=engine_dir_for('older') is None, first=engine_dir_for('complete') is not None,
                          doors=all(hasattr(sys.modules['soulrun.host'], n) for n in DISPATCH_DOORS if n != 'observe_agent_return'))))
else:
    raise AssertionError('a SoulRun without its dispatch doors was attached')
'''
    for name in ('a', 'b'):
        (tmp_path / name / 'aiap').mkdir(parents=True)
    env = {**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[2] / 'src'), 'PYTHONDONTWRITEBYTECODE': '1'}
    for key in ('SOULBOT_ENGINE_TEST_DIR', 'SOULBOT_TEST_REFERENCE_ROOT'):
        env.pop(key, None)
    done = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', source, str(tmp_path)], env=env, text=True,
                          encoding='utf-8', capture_output=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    assert json.loads(done.stdout) == dict(refused='SOULRUN_DISPATCH_DOORS_MISSING', named=True, unregistered=True,
                                           first=True, doors=True)


def test_a_directory_engine_keeps_its_own_functions(monkeypatch):
    """An agent with its own engine folder is not SoulRun's: its engine answers under the doors' names, as before."""
    calls = []
    core = SimpleNamespace(
        native_parent_policy=lambda *a: None,
        dispatch_scope=SimpleNamespace(enabled=lambda index: True),
        observe_dispatch_start=lambda *a, **kw: calls.append('engine start') or dict(status='START_BOUND', ticket='t'),
        record_dispatch_return=lambda *a, **kw: calls.append(('engine return', kw.get('observation') is not None)) or {})
    monkeypatch.setattr(hooks, 'engine_dir_for', lambda name: Path('agent') / 'soulrun_aiap')
    monkeypatch.setattr(hooks, '_latest_cache_for_session', lambda *a: (Path('cache/1'), {}))
    monkeypatch.setattr(hooks.importlib, 'import_module', lambda name: core)
    obj = hooks.AgentToolReturnBridge('agent', 'chat', 'parent')
    start(obj, prompt='bootstrap', run_in_background=False)
    obj.note(response('Agent', 'agent-call', dict(status='completed', agentId='child-01234567', prompt='bootstrap', content=[])))
    obj.note(update('Agent', 'agent-call', status='completed'))
    assert calls == ['engine start', ('engine return', True)]
