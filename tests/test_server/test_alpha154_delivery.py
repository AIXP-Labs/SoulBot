"""Real Runner menu-file recovery; historical observation never grants consent."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from soulbot import engine_hooks as eh
from soulbot.runners import Runner
from soulbot.sessions import InMemorySessionService
from soulbot.sessions.database_session_service import DatabaseSessionService
from tests.test_server.test_alpha153_delivery import (
    NoModel, agent_dir as agent_dir, engine as engine, opened, saved_context, supply_engine as supply_engine, turn, waiter as waiter,
)
from tests.test_aisop.test_v7_ask_before_resume import RESUME, _lifecycle, _running, _text


async def setup(supply_engine, agent_dir, monkeypatch, tmp_path, storage):
    root, cache = opened(supply_engine, agent_dir, monkeypatch)
    service = InMemorySessionService() if storage == 'memory' else DatabaseSessionService(str(tmp_path / 'sessions.db'))
    await service.create_session(app_name='app', user_id='u1', session_id='s1', agent_name='demo')
    after = []
    agent = NoModel(name='demo', before_agent_callback=eh.build_engine_question_callback(root, 'demo'),
                    after_agent_callback=lambda ctx: after.append(1))
    return root, cache, service, agent, after, Runner(agent=agent, app_name='app', session_service=service)


def menu_path(cache):
    return cache / '_public/menu.supply-1.txt'


def assert_waiting(cache, agent, after):
    life = _lifecycle(cache)
    assert life['stop']['gate']['delivered_at'] is None
    assert life['supply']['state'] == 'ASKED' and not life.get('fault_reentry')
    assert agent._calls == 0 and after == []


@pytest.mark.parametrize('storage', ['memory', 'sqlite'])
@pytest.mark.parametrize('first,second,end', [('1', '1', False), ('2', '2', True), ('99', '1', False)])
async def test_missing_menu_real_runner_accepts_only_new_answer(supply_engine, agent_dir, monkeypatch, waiter, tmp_path, storage, first, second, end):
    root, cache, service, agent, after, runner = await setup(supply_engine, agent_dir, monkeypatch, tmp_path, storage)
    original = menu_path(cache).read_bytes()
    before = _lifecycle(cache)['stop']['gate']
    menu_path(cache).unlink()
    shown = await turn(runner, first)
    assert len(shown) == 1 and shown[0].id and 'question_id: supply-1' in _text(shown[0].content)
    assert menu_path(cache).is_file()
    assert_waiting(cache, agent, after)
    gate = _lifecycle(cache)['stop']['gate']
    assert gate['question_id'] == before['question_id'] and gate['options'] == before['options']
    if first == '99':
        session = await service.get_session('app', 'u1', 's1')
        assert any(e.author == 'user' and _text(e.content) == '99' for e in session.events)
    else:
        assert menu_path(cache).read_bytes() == original
    if storage == 'sqlite':
        runner = Runner(agent=agent, app_name='app', session_service=DatabaseSessionService(str(tmp_path / 'sessions.db')))
    accepted = await turn(runner, second)
    assert len(accepted) == 1
    life = _lifecycle(cache)
    assert life['stop'] is None and len(life['stops']) == 1
    assert life['stops'][0]['gate']['delivery_evidence']['event_id'] == shown[0].id
    assert life['stops'][0]['gate']['answer']['text'] == second
    assert (life['supply'] or life['supplies'][-1])['state'] == ('ENDED' if end else 'AUTHORIZED')
    assert agent._calls == 0 and after == []


@pytest.mark.parametrize('storage', ['memory', 'sqlite'])
async def test_prior_reference_cannot_stamp_missing_menu(supply_engine, agent_dir, monkeypatch, waiter, tmp_path, storage):
    _, cache, _, agent, after, runner = await setup(supply_engine, agent_dir, monkeypatch, tmp_path, storage)
    prior = await runner.post_host_message(user_id='u1', session_id='s1', text=f'⟦engine:{cache.name}/menu.supply-1.txt⟧', kind='engine')
    menu_path(cache).unlink()
    shown = await turn(runner, '1')
    assert_waiting(cache, agent, after)
    await turn(runner, '1')
    evidence = _lifecycle(cache)['stops'][-1]['gate']['delivery_evidence']
    assert evidence['event_id'] == shown[0].id and evidence['event_id'] != prior.id


@pytest.mark.parametrize('storage', ['memory', 'sqlite'])
@pytest.mark.parametrize('failure', ['encoding', 'directory'])
async def test_unreadable_menu_is_preserved_without_temp_leaks(supply_engine, agent_dir, monkeypatch, waiter, tmp_path, storage, failure):
    _, cache, _, agent, after, runner = await setup(supply_engine, agent_dir, monkeypatch, tmp_path, storage)
    path = menu_path(cache)
    if failure == 'encoding':
        path.write_bytes(b'\xff\xfe damaged menu')
        before = path.read_bytes()
    else:
        path.unlink()
        path.mkdir()
        before = path.stat().st_mtime_ns
    public = {p.name for p in path.parent.iterdir()}
    for text in ('1', '1', '2'):
        result = await turn(runner, text)
        notice = _text(result[0].content)
        assert '题面文件' in notice and '普通新任务' in notice
        assert '只有仍未记录时才重答' not in notice
        assert_waiting(cache, agent, after)
        assert {p.name for p in path.parent.iterdir()} == public
    assert path.read_bytes() == before if failure == 'encoding' else path.stat().st_mtime_ns == before
    assert supply_engine.stop_flow.end_stopped_run(cache, session_id='s1')['status'] == 'ENDED'
    assert _lifecycle(cache)['stops'][-1]['gate']['delivered_at'] is None


@pytest.mark.parametrize('storage', ['memory', 'sqlite'])
async def test_permission_error_pause_then_release(supply_engine, agent_dir, monkeypatch, waiter, tmp_path, storage):
    _, cache, _, agent, after, runner = await setup(supply_engine, agent_dir, monkeypatch, tmp_path, storage)
    path, original = menu_path(cache), Path.read_text
    def blocked(self, *args, **kwargs):
        if self == path:
            raise PermissionError('isolated menu read held')
        return original(self, *args, **kwargs)
    with monkeypatch.context() as patched:
        patched.setattr(Path, 'read_text', blocked)
        for text in ('1', '2'):
            result = await turn(runner, text)
            assert '题面文件' in _text(result[0].content)
            assert_waiting(cache, agent, after)
    shown = await turn(runner, '1')
    assert 'question_id: supply-1' in _text(shown[0].content)
    await turn(runner, '1')
    assert _lifecycle(cache)['stops'][-1]['gate']['delivery_evidence']['event_id'] == shown[0].id
    assert agent._calls == 0


@pytest.mark.skipif(sys.platform != 'win32', reason='Native Windows byte-range read-lock semantics')
async def test_native_windows_lock_pause_then_release(supply_engine, agent_dir, monkeypatch, waiter, tmp_path):
    import msvcrt
    _, cache, _, agent, after, runner = await setup(supply_engine, agent_dir, monkeypatch, tmp_path, 'sqlite')
    path = menu_path(cache)
    with path.open('r+b') as handle:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, path.stat().st_size)
        try:
            with pytest.raises(PermissionError):
                path.read_text('utf-8')
            result = await turn(runner, '1')
            assert '题面文件' in _text(result[0].content)
            assert_waiting(cache, agent, after)
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, path.stat().st_size)
    shown = await turn(runner, '1')
    await turn(runner, '1')
    assert _lifecycle(cache)['stops'][-1]['gate']['delivery_evidence']['event_id'] == shown[0].id


@pytest.mark.parametrize('storage', ['memory', 'sqlite'])
async def test_regeneration_write_failure_does_not_authorize(supply_engine, agent_dir, monkeypatch, waiter, tmp_path, storage):
    _, cache, _, agent, after, runner = await setup(supply_engine, agent_dir, monkeypatch, tmp_path, storage)
    menu_path(cache).unlink()
    from lib.run_store import RunStore
    actual = RunStore.write_public
    def failed(self, name, text):
        if self.cache_dir == cache and name == 'menu.supply-1.txt':
            raise OSError('isolated pre-write menu failure')
        return actual(self, name, text)
    with monkeypatch.context() as patched:
        patched.setattr(RunStore, 'write_public', failed)
        result = await turn(runner, '1')
        assert '题面文件' in _text(result[0].content)
        assert not menu_path(cache).exists()
        assert_waiting(cache, agent, after)
    shown = await turn(runner, '1')
    await turn(runner, '1')
    assert _lifecycle(cache)['stops'][-1]['gate']['delivery_evidence']['event_id'] == shown[0].id


@pytest.mark.parametrize('storage', ['memory', 'sqlite'])
async def test_delivered_gate_does_not_require_menu_again(supply_engine, agent_dir, monkeypatch, waiter, tmp_path, storage):
    _, cache, _, agent, after, runner = await setup(supply_engine, agent_dir, monkeypatch, tmp_path, storage)
    assert supply_engine.stop_flow.mark_stop_menu_delivered(cache, 's-1')['status'] == 'DELIVERED'
    menu_path(cache).unlink()
    result = await turn(runner, '1')
    assert _text(result[0].content).startswith('已授权继续')
    assert not menu_path(cache).exists() and agent._calls == 0


async def test_missing_menu_ending_during_observation_never_reaches_model(supply_engine, agent_dir, monkeypatch, waiter, tmp_path):
    _, cache, _, agent, after, runner = await setup(supply_engine, agent_dir, monkeypatch, tmp_path, 'memory')
    path, actual = menu_path(cache), Path.read_text
    path.unlink()
    def ended(self, *args, **kwargs):
        if self == path:
            assert supply_engine.stop_flow.end_stopped_run(cache, session_id='s1')['status'] == 'ENDED'
            raise FileNotFoundError(str(path))
        return actual(self, *args, **kwargs)
    monkeypatch.setattr(Path, 'read_text', ended)
    result = await turn(runner, '1')
    assert result and '未采纳' in _text(result[0].content)
    assert _lifecycle(cache)['stop'] is None and waiter.calls == []
    assert agent._calls == 0


@pytest.mark.parametrize('storage', ['memory', 'sqlite'])
@pytest.mark.parametrize('source', ['restart_doubt', 'execution_doubt'])
async def test_other_machine_sources_reshow_then_end(supply_engine, agent_dir, monkeypatch, waiter, tmp_path, storage, source):
    monkeypatch.setenv(RESUME, 'false')
    root = agent_dir / 'soulrun_aiap'
    cache = _running(supply_engine, root)
    if source == 'restart_doubt':
        supply_engine.prepare._write_lifecycle(cache, created_at=(datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat())
        gate = supply_engine.prepare.open_restart_question(cache, instance_started_at=datetime.now(timezone.utc).isoformat(), resume_mode=False)
    else:
        index = json.loads((cache / '_index.json').read_bytes())
        gate = supply_engine.supply_flow.open_supply_question(cache, index, error_code='ENGINE_NO_PROGRESS',
            error_details={'supply_kind': 'no_progress', 'supply_text': 'isolated no-progress fixture'},
            invocation_id='fixture-open', attempts=4, progress_mark=None, since=None)
    life = _lifecycle(cache)
    assert gate['status'] == 'OPENED' and life['stop']['gate']['source'] == source
    qid = life['stop']['gate']['question_id']
    choice = str(next(n for n, option in enumerate(life['stop']['gate']['options'], 1) if option['intent'] == 'end_run'))
    (cache / '_public' / f'menu.{qid}.txt').unlink()
    service = InMemorySessionService() if storage == 'memory' else DatabaseSessionService(str(tmp_path / 'other.db'))
    await service.create_session(app_name='app', user_id='u1', session_id='s1', agent_name='demo')
    agent = NoModel(name='demo', before_agent_callback=eh.build_engine_question_callback(root, 'demo'))
    runner = Runner(agent=agent, app_name='app', session_service=service)
    shown = await turn(runner, choice)
    assert qid in _text(shown[0].content) and _lifecycle(cache)['stop']['gate']['delivered_at'] is None
    await turn(runner, choice)
    life = _lifecycle(cache)
    assert life['stop'] is None and life['stops'][-1]['gate']['delivery_evidence']['event_id'] == shown[0].id
    assert json.loads((cache / '_index.json').read_bytes())['run_state'] == 'ABANDONED'
    assert agent._calls == 0


@pytest.mark.parametrize('lang', ['zh', 'en'])
async def test_readable_menu_retains_persistence_notice(supply_engine, agent_dir, monkeypatch, waiter, lang):
    root, cache = opened(supply_engine, agent_dir, monkeypatch)
    index = json.loads((cache / '_index.json').read_bytes())
    index['user_language'] = lang
    (cache / '_index.json').write_text(json.dumps(index), encoding='utf-8')
    monkeypatch.setattr(supply_engine.stop_flow, 'mark_stop_menu_delivered', lambda *a, **k: (_ for _ in ()).throw(OSError('isolated mark failure')))
    result = await eh.build_engine_question_callback(root, 'demo')(saved_context(cache))
    text = _text(result)
    assert ('完整持久化未能确认' if lang == 'zh' else 'Full persistence') in text
    assert '题面文件' not in text and 'menu file' not in text.lower()


async def test_saved_permission_projection_notice_wins_over_file_error(supply_engine, tmp_path, monkeypatch):
    from tests.test_server.test_alpha152_host import make_gate
    from types import SimpleNamespace
    cache = make_gate(tmp_path, resolved=True)
    (cache / '_public/menu.q1.txt').unlink()
    import checkpoint_recovery
    monkeypatch.setattr(checkpoint_recovery, 'find_cache_dir', lambda *a, **k: cache)
    monkeypatch.setattr(supply_engine.supply_flow, 'host_answer', lambda *a, **k: (_ for _ in ()).throw(OSError('isolated projection failure')))
    monkeypatch.setattr(eh, '_last_user_text', lambda *a: '1')
    ctx = SimpleNamespace(session=SimpleNamespace(id='s1', user_id='u1'), run_config=SimpleNamespace(context={}),
                          invocation_id='answer', agent=SimpleNamespace(model='fixture'), human_turn=True)
    result = await eh.build_engine_question_callback(tmp_path, 'demo')(ctx)
    assert '已经保存' in _text(result) and '题面文件' not in _text(result)
