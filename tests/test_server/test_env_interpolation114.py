"""Real dotenv interpolation must not observe another thread's Agent overlay."""
from concurrent.futures import ThreadPoolExecutor
import os
import sys
import threading
from types import ModuleType

import pytest

from soulbot.server import agent_loader as loader_module
from soulbot.server.agent_loader import AgentLoader


ROOT_KEY = 'SOULBOT_TEST114_SHARED_ROOT'
PROFILE_KEY = 'SOULBOT_TEST114_PROFILE'
SIGNALS_MODULE = 'soulbot_test114_signals'
AGENT = (
    'import os\nfrom pathlib import Path\nfrom soulbot.agents import BaseAgent\n'
    'class FixtureAgent(BaseAgent):\n'
    '    async def _run_async_impl(self, ctx):\n'
    '        if False:\n            yield ctx\n'
)


def _agents(tmp_path, monkeypatch, *, literal=False, fail=False):
    monkeypatch.setenv(ROOT_KEY, 'SYNTHETIC_SHARED')
    monkeypatch.delenv(PROFILE_KEY, raising=False)
    (tmp_path / '.env').write_text(f'{ROOT_KEY}=SYNTHETIC_SHARED\n', encoding='utf-8')
    signals = ModuleType(SIGNALS_MODULE)
    signals.entered = threading.Event()
    signals.release = threading.Event()
    monkeypatch.setitem(sys.modules, SIGNALS_MODULE, signals)
    for name in ('A', 'B'):
        directory = tmp_path / name
        directory.mkdir()
        if name == 'A':
            env = f'{ROOT_KEY}=SYNTHETIC_AGENT_A\n'
            gate = (
                f'from {SIGNALS_MODULE} import entered, release\n'
                'entered.set()\n'
                'if not release.wait(10):\n    raise RuntimeError("GATE_TIMEOUT")\n'
            )
            if fail:
                gate += 'raise ValueError("SYNTHETIC_IMPORT_FAILURE")\n'
        else:
            env = (f'{PROFILE_KEY}=SYNTHETIC_LITERAL_B\n' if literal
                   else f'{PROFILE_KEY}=${{{ROOT_KEY}}}\n')
            gate = ''
        (directory / '.env').write_text(env, encoding='utf-8')
        (directory / 'agent.py').write_text(
            AGENT + gate + f'root_agent=FixtureAgent(name=Path(__file__).parent.name, description=os.getenv("{PROFILE_KEY}", ""))\n',
            encoding='utf-8',
        )
    return signals


def _observe_lock_attempt(monkeypatch, progressed):
    """Forward the real RLock unchanged, observing only B's acquire attempt."""
    real = loader_module._ENV_OVERLAY_LOCK

    class ObservedLock:
        def __enter__(self):
            if threading.current_thread().name.startswith('env114-B'):
                progressed.set()
            real.acquire()
            return self

        def __exit__(self, *args):
            real.release()

    monkeypatch.setattr(loader_module, '_ENV_OVERLAY_LOCK', ObservedLock())


@pytest.mark.parametrize('entry', ['load_agent', 'get_agent_env', 'constructor', 'parse_env'])
def test_parallel_interpolation_waits_for_other_agent_overlay(tmp_path, monkeypatch, entry):
    signals = _agents(tmp_path, monkeypatch)
    loader = AgentLoader(tmp_path)
    other = tmp_path / 'other_root'
    other.mkdir()
    (other / '.env').write_text(f'{PROFILE_KEY}=${{{ROOT_KEY}}}\n', encoding='utf-8')
    progressed = threading.Event()
    _observe_lock_attempt(monkeypatch, progressed)

    def b_operation():
        try:
            if entry == 'load_agent':
                return loader.load_agent('B').description
            if entry == 'get_agent_env':
                return loader.get_agent_env('B')[PROFILE_KEY]
            if entry == 'constructor':
                return AgentLoader(other).get_agent_env('no_such_agent')[PROFILE_KEY]
            return AgentLoader._parse_env(other / '.env')[PROFILE_KEY]
        finally:
            # Old unlocked direct readers complete; fixed readers signal their
            # actual lock attempt. Both paths give a deterministic handshake.
            progressed.set()

    try:
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix='env114-A') as a_pool, \
                ThreadPoolExecutor(max_workers=1, thread_name_prefix='env114-B') as b_pool:
            a = a_pool.submit(loader.load_agent, 'A')
            assert signals.entered.wait(5)
            b = b_pool.submit(b_operation)
            try:
                assert progressed.wait(5)
            finally:
                signals.release.set()
            a.result(timeout=5)
            assert b.result(timeout=5) == 'SYNTHETIC_SHARED'
        assert os.environ[ROOT_KEY] == 'SYNTHETIC_SHARED'
        assert PROFILE_KEY not in os.environ
    finally:
        signals.release.set()
        loader.clear_agent_cache('A')
        loader.clear_agent_cache('B')


@pytest.mark.parametrize('literal', [False, True])
def test_sequential_interpolation_and_literal_keep_existing_meaning(tmp_path, monkeypatch, literal):
    signals = _agents(tmp_path, monkeypatch, literal=literal)
    loader = AgentLoader(tmp_path)
    signals.release.set()
    try:
        loader.load_agent('A')
        assert loader.load_agent('B').description == ('SYNTHETIC_LITERAL_B' if literal else 'SYNTHETIC_SHARED')
        cached = loader.get_agent_env('B')
        assert loader.get_agent_env('B') is cached
        assert cached[ROOT_KEY] == 'SYNTHETIC_SHARED'
    finally:
        loader.clear_agent_cache('A')
        loader.clear_agent_cache('B')


def test_parallel_literal_is_not_changed_by_other_overlay(tmp_path, monkeypatch):
    signals = _agents(tmp_path, monkeypatch, literal=True)
    loader = AgentLoader(tmp_path)
    progressed = threading.Event()
    _observe_lock_attempt(monkeypatch, progressed)
    try:
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix='env114-A') as a_pool, \
                ThreadPoolExecutor(max_workers=1, thread_name_prefix='env114-B') as b_pool:
            a = a_pool.submit(loader.load_agent, 'A')
            assert signals.entered.wait(5)
            b = b_pool.submit(loader.load_agent, 'B')
            try:
                assert progressed.wait(5)
            finally:
                signals.release.set()
            a.result(timeout=5)
            assert b.result(timeout=5).description == 'SYNTHETIC_LITERAL_B'
    finally:
        signals.release.set()
        loader.clear_agent_cache('A')
        loader.clear_agent_cache('B')


def test_failed_import_restores_environment_before_waiting_interpolation(tmp_path, monkeypatch):
    signals = _agents(tmp_path, monkeypatch, fail=True)
    loader = AgentLoader(tmp_path)
    progressed = threading.Event()
    _observe_lock_attempt(monkeypatch, progressed)
    try:
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix='env114-A') as a_pool, \
                ThreadPoolExecutor(max_workers=1, thread_name_prefix='env114-B') as b_pool:
            a = a_pool.submit(loader.load_agent, 'A')
            assert signals.entered.wait(5)
            b = b_pool.submit(loader.load_agent, 'B')
            try:
                assert progressed.wait(5)
            finally:
                signals.release.set()
            with pytest.raises(ValueError, match='SYNTHETIC_IMPORT_FAILURE'):
                a.result(timeout=5)
            assert b.result(timeout=5).description == 'SYNTHETIC_SHARED'
        assert os.environ[ROOT_KEY] == 'SYNTHETIC_SHARED'
        assert PROFILE_KEY not in os.environ
    finally:
        signals.release.set()
        loader.clear_agent_cache('A')
        loader.clear_agent_cache('B')


def test_file_local_interpolation_agent_override_and_empty_values_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv(ROOT_KEY, 'SYNTHETIC_PROCESS')
    (tmp_path / '.env').write_text(f'{ROOT_KEY}=SYNTHETIC_ROOT\nEMPTY=from-root\n', encoding='utf-8')
    directory = tmp_path / 'B'
    directory.mkdir()
    (directory / 'agent.py').write_text('placeholder = True\n', encoding='utf-8')
    (directory / '.env').write_text(
        f'{ROOT_KEY}=SYNTHETIC_AGENT\n{PROFILE_KEY}=${{{ROOT_KEY}}}\nEMPTY=\nBARE\n', encoding='utf-8',
    )
    env = AgentLoader(tmp_path).get_agent_env('B')
    assert env[ROOT_KEY] == env[PROFILE_KEY] == 'SYNTHETIC_AGENT'
    assert env['EMPTY'] == ''
    assert 'BARE' not in env
    assert os.environ[ROOT_KEY] == 'SYNTHETIC_PROCESS'


def test_same_thread_nested_overlay_preserves_existing_reentrant_semantics(tmp_path, monkeypatch):
    """Trusted nested imports remain stacked, not an isolation sandbox."""
    signals = _agents(tmp_path, monkeypatch)
    loader = AgentLoader(tmp_path)
    signals.release.set()
    with loader._agent_env_overlay('A'):
        assert loader.get_agent_env('B')[PROFILE_KEY] == 'SYNTHETIC_AGENT_A'
    assert os.environ[ROOT_KEY] == 'SYNTHETIC_SHARED'
