"""Directory executors must not precede valid, arbitrarily declared package Agents.

Each integration case uses a cold interpreter and the installed, unmodified SoulRun
SDK. Directory fixtures copy its complete public program tree; no model is run.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


_CANDIDATE = Path(__file__).resolve().parents[2]
_CHILD = r'''
import hashlib, json, sys
from pathlib import Path
root = Path(sys.argv[1]).resolve()
def audit(event, args):
    if event == 'open':
        try:
            path = Path(args[0]).absolute()
        except (TypeError, ValueError):
            return
        if path.name in {'.env', 'auth.json', '.credentials.json'} and not path.is_relative_to(root):
            raise AssertionError('Private configuration I/O prohibited')
    if event in {'socket.connect', 'socket.bind', 'subprocess.Popen', 'os.system'}:
        raise AssertionError('Cold loading must not start network or processes')
sys.addaudithook(audit)
from soulbot.server.agent_loader import AgentLoader
import soulbot.server.agent_loader as module
foreign = root / '_foreign'
if foreign.is_dir():
    sys.path.insert(0, str(foreign))
    import preserved_foreign
    if (foreign / 'prepare_cache.py').is_file():
        import prepare_cache
loader = AgentLoader(root)
names = json.loads(sys.argv[2])
skip = json.loads(sys.argv[3])
agents = loader.load_agents(names, skip=skip)
def origin(name):
    return getattr(sys.modules.get(name), '__file__', None)
print(json.dumps({
    'actual_module': str(Path(module.__file__).resolve()),
    'module_sha256': hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest(),
    'loaded': {name: agent.engine_backend for name, agent in agents.items()},
    'errors': loader.load_errors,
    'recognized': {name: loader.is_soulrun_entry(name) for name in loader.list_agents()},
    'engine_dirs': {name: str(path) for name, path in loader.engine_dirs.items()},
    'stop_decision_origin': origin('stop_decision'),
    'prepare_cache_origin': origin('prepare_cache'),
    'preserved_foreign_origin': origin('preserved_foreign'),
    'agent_paths': [path for path in sys.path if str(root) in path and '_foreign' not in path],
    'agent_modules': [name for name, value in tuple(sys.modules.items())
                      if str(root) in str(getattr(value, '__file__', '')) and '_foreign' not in
                      str(getattr(value, '__file__', ''))],
    'import_counts': {path.parent.name: path.read_text(encoding='utf-8')
                      for path in root.glob('*/import_count.txt')},
}))
'''


@pytest.fixture(scope='module')
def sdk_program():
    spec = importlib.util.find_spec('soulrun')
    assert spec is not None and spec.origin is not None
    program = Path(spec.origin).parent / 'soulrun_aiap'
    assert (program / 'python_tools/lib/engine_core.py').is_file()
    return program


def _count_import():
    return ("from pathlib import Path\n"
            "_count = Path(__file__).parent / 'import_count.txt'\n"
            "_count.write_text((_count.read_text(encoding='utf-8') if _count.exists() else '') + '1', "
            "encoding='utf-8')\n")


def _modern(root, name, declaration):
    agent = root / name
    (agent / 'aiap').mkdir(parents=True)
    source = _count_import() + 'from soulbot.agents import LlmAgent\n'
    if declaration == 'computed':
        source += "backend = ''.join(('soul', 'run'))\n"
        source += f"root_agent = LlmAgent(name={name!r}, model='test', engine_backend=backend)\n"
    else:
        source += f"root_agent = LlmAgent(name={name!r}, model='test', engine_backend='soulrun')\n"
    if declaration == 'direct':
        (agent / 'agent.py').write_text(source, encoding='utf-8')
    else:
        (agent / '__init__.py').write_text('from .definition import root_agent\n', encoding='utf-8')
        (agent / 'definition.py').write_text(source, encoding='utf-8')


def _legacy(root, name, sdk_program, dirname='soulrun_aiap', *, broken=False):
    agent = root / name
    shutil.copytree(sdk_program, agent / dirname,
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.env', '.env.*'))
    source = (_count_import() + 'import sys\n'
              f"sys.path.insert(0, str(Path(__file__).parent / {dirname!r} / 'python_tools'))\n"
              'import stop_decision\n'
              'from soulbot.agents import LlmAgent\n')
    source += ('raise ImportError("synthetic failed directory Agent")\n' if broken else
               f"root_agent = LlmAgent(name={name!r}, model='test')\n")
    (agent / 'agent.py').write_text(source, encoding='utf-8')


def _ordinary(root, name):
    agent = root / name
    agent.mkdir()
    (agent / 'agent.py').write_text(_count_import() + 'from soulbot.agents import LlmAgent\n'
                                   f"root_agent = LlmAgent(name={name!r}, model='test')\n",
                                   encoding='utf-8')


def _cold(root, request, *, names=None, skip=()):
    synthetic_home = root / '_home'
    synthetic_home.mkdir()
    env = {key: value for key, value in os.environ.items() if key.upper() in {
        'SYSTEMROOT', 'WINDIR', 'PATH', 'COMSPEC', 'PATHEXT', 'TEMP', 'TMP',
    }}
    env.update({'PYTHONPATH': os.pathsep.join(map(str, (_CANDIDATE / 'src', _CANDIDATE))),
                'PYTHONDONTWRITEBYTECODE': '1', 'USERPROFILE': str(synthetic_home),
                'APPDATA': str(synthetic_home / 'AppData/Roaming'),
                'LOCALAPPDATA': str(synthetic_home / 'AppData/Local')})
    run = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', _CHILD, str(root),
                          json.dumps(names), json.dumps(list(skip))], cwd=root, env=env,
                         text=True, encoding='utf-8', capture_output=True, timeout=45)
    assert run.returncode == 0, run.stdout + run.stderr
    result = json.loads(run.stdout)
    request.node.user_properties.append(('cold_probe', json.dumps(result, ensure_ascii=False)))
    source = _CANDIDATE / 'src/soulbot/server/agent_loader.py'
    assert Path(result['actual_module']) == source
    assert result['module_sha256'] == hashlib.sha256(source.read_bytes()).hexdigest()
    return result


@pytest.mark.parametrize('legacy, modern', [('Alpha', 'Zed'), ('Zeta', 'Main')])
@pytest.mark.parametrize('declaration', ['direct', 'indirect', 'computed'])
@pytest.mark.parametrize('dirname', ['soulrun_aiap', 'soulbot_execute_engine_aiap'])
def test_sdk_agent_precedes_directory_executor(tmp_path, request, sdk_program,
                                              legacy, modern, declaration, dirname):
    _legacy(tmp_path, legacy, sdk_program, dirname)
    _modern(tmp_path, modern, declaration)
    result = _cold(tmp_path, request)
    assert result['loaded'] == {modern: 'soulrun'}
    assert set(result['errors']) == {legacy}
    assert result['errors'][legacy]['code'] == 'ENGINE_NAME_CLASH'
    assert result['stop_decision_origin'] is None
    assert result['agent_paths'] == []
    assert result['import_counts'] == {legacy: '1', modern: '1'}
    assert result['engine_dirs'] == {modern: str(tmp_path / modern / '.soulrun_cache')}
    if declaration != 'direct':
        assert result['recognized'][modern] is False  # text hint is deliberately incomplete


@pytest.mark.parametrize('dirname', ['soulrun_aiap', 'soulbot_execute_engine_aiap'])
def test_directory_executor_alone_remains_supported(tmp_path, request, sdk_program, dirname):
    _legacy(tmp_path, 'Solo', sdk_program, dirname)
    result = _cold(tmp_path, request)
    assert result['loaded'] == {'Solo': None}
    assert result['errors'] == {}
    assert result['import_counts'] == {'Solo': '1'}
    assert Path(result['stop_decision_origin']).is_relative_to(tmp_path / 'Solo' / dirname)
    assert result['engine_dirs'] == {'Solo': str(tmp_path / 'Solo' / dirname)}


@pytest.mark.parametrize('legacy, ordinary', [('Alpha', 'Zed'), ('Zeta', 'Main')])
def test_ordinary_agent_is_imported_before_directory_executor(tmp_path, request, sdk_program,
                                                            legacy, ordinary):
    _legacy(tmp_path, legacy, sdk_program)
    _ordinary(tmp_path, ordinary)
    result = _cold(tmp_path, request, names=[legacy, ordinary])
    assert list(result['loaded']) == [ordinary, legacy]
    assert result['errors'] == {}
    assert result['import_counts'] == {legacy: '1', ordinary: '1'}


def test_failed_directory_import_cleans_only_its_own_modules(tmp_path, request, sdk_program):
    _legacy(tmp_path, 'Broken', sdk_program, broken=True)
    _ordinary(tmp_path, 'Healthy')
    foreign = tmp_path / '_foreign'
    foreign.mkdir()
    (foreign / 'preserved_foreign.py').write_text('VALUE = 1\n', encoding='utf-8')
    result = _cold(tmp_path, request)
    assert result['loaded'] == {'Healthy': None}
    assert result['errors']['Broken']['error'] == 'ImportError'
    assert result['errors']['Broken']['code'] is None
    assert result['stop_decision_origin'] is None
    assert result['agent_paths'] == []
    assert Path(result['preserved_foreign_origin']) == foreign / 'preserved_foreign.py'
    assert all('Broken' not in name for name in result['agent_modules'])
    assert result['import_counts'] == {'Broken': '1', 'Healthy': '1'}


def test_unknown_engine_module_still_rejected_and_preserved(tmp_path, request):
    _modern(tmp_path, 'Modern', 'computed')
    foreign = tmp_path / '_foreign'
    foreign.mkdir()
    for name in ('preserved_foreign', 'prepare_cache'):
        (foreign / f'{name}.py').write_text('VALUE = 1\n', encoding='utf-8')
    result = _cold(tmp_path, request)
    assert result['loaded'] == {}
    assert result['errors']['Modern']['code'] == 'ENGINE_NAME_CLASH'
    assert Path(result['prepare_cache_origin']) == foreign / 'prepare_cache.py'
    assert Path(result['preserved_foreign_origin']) == foreign / 'preserved_foreign.py'
    assert result['engine_dirs'] == {}
    assert result['import_counts'] == {'Modern': '1'}


def test_explicit_names_skip_and_stable_order_within_source_group(tmp_path, request, sdk_program):
    _legacy(tmp_path, 'Legacy', sdk_program)
    for name in ('First', 'Second', 'Skipped'):
        _ordinary(tmp_path, name)
    result = _cold(tmp_path, request, names=['Legacy', 'Second', 'Skipped', 'First'], skip=['Skipped'])
    assert list(result['loaded']) == ['Second', 'First', 'Legacy']
    assert result['errors'] == {}
    assert result['import_counts'] == {'Legacy': '1', 'Second': '1', 'First': '1'}
