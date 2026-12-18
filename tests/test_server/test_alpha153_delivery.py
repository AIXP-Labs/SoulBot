"""Actual Runner persistence, late observation, and fail-closed menu identity."""
import json
import time
from datetime import datetime
from types import SimpleNamespace

import pytest
from pydantic import PrivateAttr

from soulbot import engine_hooks as eh
from soulbot.agents.base_agent import BaseAgent
from soulbot.events import Content, Event, Part
from soulbot.runners import Runner
from soulbot.agents.invocation_context import InvocationContext
from soulbot.input_origin import _interactive_run_config
from soulbot.sessions.session import Session
from soulbot.sessions import InMemorySessionService
from soulbot.sessions.database_session_service import DatabaseSessionService
from tests.test_aisop.test_v7_ask_before_resume import (
    RESUME, SESSION_LIMIT, _exhaust, _lifecycle, _running, _text,
    agent_dir as agent_dir, engine as engine, supply_engine as supply_engine, waiter as waiter,
)


class NoModel(BaseAgent):
    _calls: int = PrivateAttr(default=0)

    async def _run_async_impl(self, ctx):
        self._calls += 1
        raise AssertionError('Machine-menu reply reached the model')
        yield Event(author=self.name)


def opened(supply_engine, agent_dir, monkeypatch, session='s1'):
    monkeypatch.setenv(RESUME, 'false')
    root = agent_dir / 'soulrun_aiap'
    cache = _running(supply_engine, root, session)
    callback = eh.build_engine_recovery_callback(root, 'demo')
    assert _exhaust(callback, session, SESSION_LIMIT)[3].action == 'ask'
    return root, cache


async def turn(runner, text, session='s1'):
    run_config = _interactive_run_config(
        runner, user_id='u1', session_id=session, context={'channel': 'web', 'user_id': 'u1'},
    )
    return [e async for e in runner.run(user_id='u1', session_id=session, message=text, run_config=run_config)]


def _reply_context(text, *, session='s1', invocation_id='inv-2', previous=None):
    agent = NoModel(name='demo')
    event = Event(
        author='user', invocation_id=invocation_id,
        timestamp=max(time.time(), previous.timestamp + .01) if previous is not None else time.time(),
        content=Content(role='user', parts=[Part(text=text)]),
    )
    run_config = _interactive_run_config(
        SimpleNamespace(agent=agent, app_name='app'),
        user_id='u1', session_id=session, context={'channel': 'web', 'user_id': 'u1'},
    )
    ctx = InvocationContext(
        invocation_id=invocation_id, agent=agent, run_config=run_config,
        session=Session(
            id=session, app_name='app', user_id='u1', agent_name='demo',
            events=[previous, event] if previous is not None else [event],
        ),
    )
    ctx._human_reply_input = (invocation_id, event.id)
    return ctx


@pytest.mark.parametrize('storage', ['memory', 'sqlite'])
@pytest.mark.parametrize('first,second,expected', [('1', '1', 'AUTHORIZED'), ('2', '2', 'ENDED'), ('unexpected', '1', 'AUTHORIZED')])
async def test_real_runner_second_answer_is_accepted(supply_engine, agent_dir, monkeypatch, waiter, tmp_path, storage, first, second, expected):
    root, cache = opened(supply_engine, agent_dir, monkeypatch)
    service = InMemorySessionService() if storage == 'memory' else DatabaseSessionService(str(tmp_path / 'sessions.db'))
    await service.create_session(app_name='app', user_id='u1', session_id='s1', agent_name='demo')
    after_calls = []
    agent = NoModel(name='demo', before_agent_callback=eh.build_engine_question_callback(root, 'demo'),
                    after_agent_callback=lambda ctx: after_calls.append(1))
    runner = Runner(agent=agent, app_name='app', session_service=service)
    events = await turn(runner, first)
    assert len(events) == 1 and events[0].id
    assert 'question_id: supply-1' in _text(events[0].content)
    assert _lifecycle(cache)['stop']['gate']['delivered_at'] is None
    if storage == 'sqlite':
        runner = Runner(agent=agent, app_name='app', session_service=DatabaseSessionService(str(tmp_path / 'sessions.db')))
    accepted = await turn(runner, second)
    life = _lifecycle(cache)
    record = life['stop'] or life['stops'][-1]
    assert record['gate']['delivered_at']
    assert record['gate']['delivery_evidence']['event_id'] == events[0].id
    assert (life['supply'] or life['supplies'][-1])['state'] == expected
    assert agent._calls == 0 and after_calls == []
    assert len(accepted) == 1


def saved_context(cache, text='1', event=None, *, session='s1'):
    opened_at = datetime.fromisoformat(_lifecycle(cache)['stop']['gate']['opened_at'].replace('Z', '+00:00')).timestamp()
    menu = (cache / '_public/menu.supply-1.txt').read_text('utf-8')
    previous = event or Event(author='demo', invocation_id='shown', timestamp=max(time.time(), opened_at),
                              content=Content(role='model', parts=[Part(text=menu)]))
    return _reply_context(text, session=session, invocation_id='answer', previous=previous)


@pytest.mark.parametrize('change', ['wrong_session', 'wrong_user', 'user_context_collision', 'wrong_trace', 'wrong_author', 'no_id', 'partial',
                                  'internal', 'synthetic', 'thought', 'old', 'future', 'wrong_text', 'wrong_ref', 'no_user_id'])
async def test_saved_menu_identity_is_fail_closed(supply_engine, agent_dir, monkeypatch, waiter, change):
    root, cache = opened(supply_engine, agent_dir, monkeypatch)
    ctx = saved_context(cache)
    event = ctx.session.events[0]
    if change == 'wrong_session':
        ctx.session.id = 'other'
    elif change == 'wrong_user':
        ctx.session.user_id = 'other'
    elif change == 'user_context_collision':
        ctx.session.user_id = 'other'
        ctx.run_config.context['user_id'] = 'other'
    elif change == 'wrong_trace':
        path = cache / '_host_lifecycle.json'
        value = json.loads(path.read_bytes())
        value['trace_id'] = 'other'
        path.write_text(json.dumps(value), encoding='utf-8')
    elif change == 'wrong_author':
        event.author = 'user'
    elif change == 'no_id':
        event.id = ''
    elif change in ('partial', 'internal', 'synthetic'):
        setattr(event, change, True)
    elif change == 'thought':
        event.content.parts[0].thought = True
    elif change == 'old':
        event.timestamp = 1
    elif change == 'future':
        event.timestamp = ctx.session.events[-1].timestamp + 1
    elif change == 'no_user_id':
        ctx.session.user_id = None
    else:
        event.content.parts[0].text = 'other menu' if change == 'wrong_text' else '⟦engine:999/menu.supply-1.txt⟧'
    before = (cache / '_host_lifecycle.json').read_bytes()
    await eh.build_engine_question_callback(root, 'demo')(ctx)
    life = _lifecycle(cache)
    assert life['stop']['gate']['delivered_at'] is None
    assert not life.get('fault_reentry') and life['supply']['state'] == 'ASKED'
    if change in ('wrong_session', 'wrong_trace'):
        assert (cache / '_host_lifecycle.json').read_bytes() == before


async def test_mark_failure_keeps_bound_answer_out_of_model(supply_engine, agent_dir, monkeypatch, waiter):
    root, cache = opened(supply_engine, agent_dir, monkeypatch)
    ctx = saved_context(cache)
    def fail(*args, **kwargs):
        raise OSError('isolated lifecycle write failed')
    monkeypatch.setattr(supply_engine.stop_flow, 'mark_stop_menu_delivered', fail)
    result = await eh.build_engine_question_callback(root, 'demo')(ctx)
    assert result is not None
    assert '暂停' in _text(result)
    assert _lifecycle(cache)['stop']['gate']['delivered_at'] is None


async def test_exact_reference_is_delivery_evidence(supply_engine, agent_dir, monkeypatch, waiter):
    root, cache = opened(supply_engine, agent_dir, monkeypatch)
    ctx = saved_context(cache)
    ctx.session.events[0].content.parts[0].text = f'⟦engine:{cache.name}/menu.supply-1.txt⟧'
    result = await eh.build_engine_question_callback(root, 'demo')(ctx)
    assert _text(result).startswith('已授权继续')
    life = _lifecycle(cache)
    assert life['stops'][-1]['gate']['delivery_evidence']['event_id'] == ctx.session.events[0].id


async def test_already_delivered_does_not_scan_history(supply_engine, agent_dir, monkeypatch, waiter):
    root, cache = opened(supply_engine, agent_dir, monkeypatch)
    supply_engine.stop_flow.mark_stop_menu_delivered(cache, 's-1')
    monkeypatch.setattr(eh, '_mark_saved_machine_menu_delivered', lambda *args: (_ for _ in ()).throw(AssertionError('unexpected scan')))
    result = await eh.build_engine_question_callback(root, 'demo')(_reply_context('1'))
    assert _text(result).startswith('已授权继续')


async def test_delivery_write_failure_then_retry_uses_same_event(supply_engine, agent_dir, monkeypatch, waiter):
    root, cache = opened(supply_engine, agent_dir, monkeypatch)
    ctx = saved_context(cache)
    actual = supply_engine.stop_flow.mark_stop_menu_delivered
    def fail(*args, **kwargs):
        raise OSError('isolated write failure')
    monkeypatch.setattr(supply_engine.stop_flow, 'mark_stop_menu_delivered', fail)
    assert await eh.build_engine_question_callback(root, 'demo')(ctx) is not None
    assert _lifecycle(cache)['stop']['gate']['delivered_at'] is None
    monkeypatch.setattr(supply_engine.stop_flow, 'mark_stop_menu_delivered', actual)
    result = await eh.build_engine_question_callback(root, 'demo')(ctx)
    assert _text(result).startswith('已授权继续')
    life = _lifecycle(cache)
    assert life['stops'][-1]['gate']['delivery_evidence']['event_id'] == ctx.session.events[0].id
    assert len(life['stops']) == 1


async def test_gate_ended_during_delivery_does_not_become_new_task(supply_engine, agent_dir, monkeypatch, waiter):
    root, cache = opened(supply_engine, agent_dir, monkeypatch)
    ctx = saved_context(cache)
    actual = supply_engine.stop_flow.mark_stop_menu_delivered
    def ended(*args, **kwargs):
        assert supply_engine.stop_flow.end_stopped_run(cache, session_id='s1')['status'] == 'ENDED'
        return actual(*args, **kwargs)
    monkeypatch.setattr(supply_engine.stop_flow, 'mark_stop_menu_delivered', ended)
    result = await eh.build_engine_question_callback(root, 'demo')(ctx)
    assert result is not None and '未采纳' in _text(result)
    life = _lifecycle(cache)
    assert life['stop'] is None and life['supplies'][-1]['state'] == 'ENDED'
    assert life['stops'][-1]['gate']['delivered_at'] is None
    assert waiter.calls == []


async def test_ending_after_continue_revokes_without_reobserving(supply_engine, agent_dir, monkeypatch, waiter):
    root, cache = opened(supply_engine, agent_dir, monkeypatch)
    assert _text(await eh.build_engine_question_callback(root, 'demo')(saved_context(cache))).startswith('已授权继续')
    ended = await eh.build_engine_question_callback(root, 'demo')(_reply_context('结束', invocation_id='end'))
    assert '已结束' in _text(ended)
    assert _lifecycle(cache)['supplies'][-1]['state'] == 'ENDED'


async def test_interleaved_sessions_have_separate_event_proofs(supply_engine, agent_dir, monkeypatch, waiter):
    root, first = opened(supply_engine, agent_dir, monkeypatch, 's1')
    _, second = opened(supply_engine, agent_dir, monkeypatch, 's2')
    ctx1 = saved_context(first)
    ctx2 = saved_context(second, session='s2')
    assert _text(await eh.build_engine_question_callback(root, 'demo')(ctx1)).startswith('已授权继续')
    assert _lifecycle(second)['stop']['gate']['delivered_at'] is None
    assert _text(await eh.build_engine_question_callback(root, 'demo')(ctx2)).startswith('已授权继续')
    event1 = _lifecycle(first)['stops'][-1]['gate']['delivery_evidence']['event_id']
    event2 = _lifecycle(second)['stops'][-1]['gate']['delivery_evidence']['event_id']
    assert event1 == ctx1.session.events[0].id and event2 == ctx2.session.events[0].id and event1 != event2
