"""Renaming must not hide old records or choose a different session's cache."""
import json
import os
from pathlib import Path
import subprocess
import sys

from fastapi import FastAPI
from fastapi.testclient import TestClient

from soulbot.engine_hooks import engine_dir_of, _latest_cache_for_session
from soulbot.server.routes.engine_view import create_engine_view_router
from tests.test_server.test_engine_view_api import _index

from types import SimpleNamespace
from soulbot.agents import RunConfig
from soulbot.events import Event, Content, Part
from soulbot.engine_hooks import build_engine_question_callback


LEGACY = 'soulbot_execute_engine_aiap'
CURRENT = 'soulrun_aiap'


def cache(root, engine, session):
    path = root / 'demo' / engine / '.execution_cache/1'
    path.mkdir(parents=True)
    (path / '_index.json').write_text(json.dumps(_index(session, 'COMPLETED')), encoding='utf-8')
    (path / '_public').mkdir()
    return path


def test_history_same_number_never_crosses_sessions(tmp_path):
    old = cache(tmp_path, LEGACY, 'old-session')
    cache(tmp_path, CURRENT, 'new-session')
    before = (old / '_index.json').read_bytes(), (old / '_index.json').stat().st_mtime_ns
    app = FastAPI()
    app.include_router(create_engine_view_router(agents_dir=tmp_path))
    with TestClient(app) as client:
        for session in ['old-session', 'new-session']:
            prefix = f'/apps/demo/users/u/sessions/{session}/engine/runs'
            assert len(client.get(prefix).json()) == 1
            view = client.get(prefix + '/1/view')
            assert view.status_code == 200 and view.json()['run']['session_id'] == session
    assert ((old / '_index.json').read_bytes(), (old / '_index.json').stat().st_mtime_ns) == before


def test_ambiguous_same_session_cache_is_not_guessed(tmp_path):
    cache(tmp_path, LEGACY, 'same')
    cache(tmp_path, CURRENT, 'same')
    app = FastAPI()
    app.include_router(create_engine_view_router(agents_dir=tmp_path))
    with TestClient(app) as client:
        assert client.get('/apps/demo/users/u/sessions/same/engine/runs/1/view').status_code == 409


def test_canonical_execution_and_legacy_session_detection(tmp_path):
    old = cache(tmp_path, LEGACY, 'old')
    new = cache(tmp_path, CURRENT, 'new')
    for name in [LEGACY, CURRENT]:
        (tmp_path / 'demo' / name / 'python_tools').mkdir()
    assert engine_dir_of(tmp_path / 'demo') == new.parent.parent
    assert _latest_cache_for_session(new.parent.parent, 'old')[0] is None
    assert _latest_cache_for_session(new.parent.parent, 'old', include_legacy=True)[0] == old
    assert _latest_cache_for_session(new.parent.parent, 'new')[0] == new


def test_incomplete_canonical_install_never_reenables_legacy_execution(tmp_path):
    (tmp_path / 'demo' / LEGACY / 'python_tools').mkdir(parents=True)
    (tmp_path / 'demo' / CURRENT).mkdir()
    assert engine_dir_of(tmp_path / 'demo') is None




def _installed_sdk_worker(source, tmp_path):
    """Package-mode contracts cannot share directory-mode collection's plain-name modules.

    Keep the installed-wheel boundary when the parent pytest uses -I. Adding the
    repository root exposes test helpers only; it does not add the src directory.
    """
    root = Path(__file__).resolve().parents[2]
    environment = dict(os.environ)
    for key in ('SOULBOT_ENGINE_TEST_DIR', 'SOULBOT_TEST_REFERENCE_ROOT'):
        environment.pop(key, None)
    command = [sys.executable, *(['-I'] if sys.flags.isolated else []), '-B', '-X', 'utf8', '-c',
               'import sys\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\n' + source,
               str(root), str(tmp_path)]
    result = subprocess.run(command, cwd=root, env=environment, text=True, encoding='utf-8',
                            capture_output=True, timeout=45)
    assert result.returncode == 0, result.stdout + result.stderr


def test_old_pending_answer_returns_read_only_without_new_cache(tmp_path):
    _installed_sdk_worker('''
import asyncio
from tests.test_server.test_soulrun_paths import _assert_old_pending_answer_is_read_only
asyncio.run(_assert_old_pending_answer_is_read_only(Path(sys.argv[2])))
''', tmp_path)


async def _assert_old_pending_answer_is_read_only(tmp_path):
    from soulrun import host

    # This is the same history canary in a fresh package-mode process, even
    # when directory-mode tests have already imported their copied engine.
    assert 'lib' not in sys.modules
    recovery = host.engine('checkpoint_recovery')
    assert Path(recovery.__file__).resolve().is_relative_to(host.program_root().resolve())
    old = cache(tmp_path, LEGACY, 'old')
    index = json.loads((old / '_index.json').read_bytes())
    index.update(run_state='WAITING_USER', user_language='en')
    (old / '_index.json').write_text(json.dumps(index), encoding='utf-8')
    canonical = tmp_path / 'demo' / CURRENT
    (canonical / 'python_tools').mkdir(parents=True)
    before = {str(p): (p.read_bytes(), p.stat().st_mtime_ns) for p in old.rglob('*') if p.is_file()}
    callback = build_engine_question_callback(canonical, 'demo')
    event = Event(author='user', invocation_id='turn', content=Content(role='user', parts=[Part(text='1')]))
    context = SimpleNamespace(session=SimpleNamespace(id='old', events=[event]), invocation_id='turn', run_config=RunConfig())
    reply = await callback(context)
    assert reply is not None and 'READ_ONLY' in reply.parts[0].text
    assert not (canonical / '.execution_cache').exists()
    assert before == {str(p): (p.read_bytes(), p.stat().st_mtime_ns) for p in old.rglob('*') if p.is_file()}


def test_installed_sdk_refuses_directory_engine_without_replacing_modules(tmp_path):
    _installed_sdk_worker('''
import shutil
from tests.engine_root import installed_engine
from soulrun import host
from soulrun.errors import EngineUnavailable

stage = Path(sys.argv[2]) / 'soulrun_aiap'
shutil.copytree(installed_engine(), stage, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
sys.path.insert(0, str(stage / 'python_tools'))
import lib
original = lib
origin = Path(lib.__file__).resolve()
assert origin.is_relative_to(stage)
try:
    host.engine('checkpoint_recovery')
except EngineUnavailable as error:
    assert error.code == 'ENGINE_NAME_CLASH'
else:
    raise AssertionError('The installed SDK accepted a directory-mode engine module')
assert sys.modules['lib'] is original
assert Path(sys.modules['lib'].__file__).resolve() == origin
''', tmp_path)
