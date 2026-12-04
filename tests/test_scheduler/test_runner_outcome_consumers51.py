"""Actual Runner outcomes must survive schedule/message delivery boundaries."""
from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import aclosing
from typing import ClassVar
import uuid

import pytest

from soulbot.agents import LlmAgent, RecoveryDecision, SequentialAgent
from soulbot.agents.invocation_context import RunConfig
from soulbot.bus.event_bus import EventBus
from soulbot.events import Content, Event, Part
from soulbot.messaging import AgentMessageService, SqliteMessageStore
from soulbot.models.base_llm import BaseLlm
from soulbot.models.llm_request import LlmResponse
from soulbot.models.registry import ModelRegistry
from soulbot.runners.runner import Runner
from soulbot.scheduler.cron import CronScheduler
from soulbot.scheduler.schedule_service import ScheduleService
from soulbot.scheduler.sqlite_store import SqliteScheduleStore
from soulbot.sessions import DatabaseSessionService


class OutcomeAdapter(BaseLlm):
    calls: ClassVar[Counter] = Counter()

    async def generate_content_async(self, request, *, stream=False):
        type(self).calls[self.model] += 1
        if '-raised-' in self.model:
            raise RuntimeError('private provider text must not leak')
        if '-typed-' in self.model or '-recovered-' in self.model and self.calls[self.model] == 1:
            yield LlmResponse(error_code='ACP_OUTCOME_UNKNOWN', error_message='private provider text must not leak',
                              error_details={'request_may_have_started': True})
        else:
            yield LlmResponse(content=Content(parts=[Part(text='accepted final')]))


@pytest.fixture(autouse=True)
def own_adapter(monkeypatch):
    # Do not reset another module's registrations during the full suite.
    monkeypatch.setattr(ModelRegistry, '_entries', list(ModelRegistry._entries))
    ModelRegistry.register(r'consumer51-.*', OutcomeAdapter)
    OutcomeAdapter.calls = Counter()
    yield
    ModelRegistry.resolve.cache_clear()


class RecoveryPolicy:
    def __init__(self):
        self.phases = []

    async def __call__(self, request):
        self.phases.append((request.phase, request.error_code))
        if request.phase == 'plan' and request.error_code == 'TURN_ENDED_MID_RUN':
            return RecoveryDecision(action='stop', reason='no_active_engine_run')
        if request.phase in ('plan', 'start'):
            return RecoveryDecision(action='resume', reason='synthetic checkpoint policy', recovery_token='owned-token',
                                    attempt=1, max_attempts=1, delay_seconds=0, prompt='Explicit policy continuation')
        return RecoveryDecision(action='completed', reason='synthetic recovery accepted')


async def factory_for(tmp_path, kind):
    suffix = uuid.uuid4().hex
    policy = RecoveryPolicy() if kind == 'recovered' else None
    if kind == 'composite':
        agent = SequentialAgent(name='Receiver', sub_agents=[
            LlmAgent(name='First', model='consumer51-ok-' + suffix),
            LlmAgent(name='Last', model='consumer51-typed-' + suffix)])
    else:
        agent = LlmAgent(name='Receiver', model=f'consumer51-{kind}-' + suffix, recovery_callback=policy)
    service = DatabaseSessionService(db_path=str(tmp_path / 'sessions.db'))
    sid = 's-' + suffix
    await service.create_session(app_name='outcome51', user_id='fixture', session_id=sid, agent_name='Receiver')
    runner = Runner(agent=agent, app_name='outcome51', session_service=service)
    observed = []

    async def factory(name, message, context):
        assert name == 'Receiver'
        async with aclosing(runner.run(user_id='fixture', session_id=sid, message=message,
            run_config=RunConfig(context=context, max_llm_calls=3))) as stream:
            async for event in stream:
                observed.append(event)
                yield event

    return factory, observed, policy, service, sid


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['typed', 'composite', 'raised', 'ok', 'recovered'])
async def test_schedule_preserves_unhandled_typed_outcome(tmp_path, kind):
    factory, events, policy, sessions, sid = await factory_for(tmp_path, kind)
    bus, published = EventBus(), []

    async def record(event):
        published.append(event)

    bus.subscribe('schedule.executed', record)
    bus.subscribe('schedule.failed', record)
    store = SqliteScheduleStore(str(tmp_path / 'schedules.db'))
    cron = CronScheduler()
    service = ScheduleService(cron=cron, bus=bus, runner_factory=factory, store=store)
    service.add(trigger={'type': 'once', 'delay': 0}, task={'id': 'ordinary', 'message': 'synthetic fixture'},
                from_agent='Sender', to_agent='Receiver', origin_channel='web')
    await service.fire_now('ordinary')
    row = store.get_entry('ordinary')
    assert row.status == 'completed'  # Consumed once trigger is not a business success claim.
    if kind in {'typed', 'composite', 'raised'}:
        assert row.last_error
        assert [event.type for event in published] == ['schedule.failed']
        assert 'private provider text' not in row.last_error
        if kind != 'raised':
            assert 'ACP_OUTCOME_UNKNOWN' in row.last_error
            assert any(event.error_code == 'ACP_OUTCOME_UNKNOWN' for event in events)
    else:
        assert row.last_error is None
        assert row.last_result == 'accepted final'
        assert [event.type for event in published] == ['schedule.executed']
    assert not cron.is_running
    if kind == 'recovered':
        assert policy and ('complete', 'ACP_OUTCOME_UNKNOWN') in policy.phases
        assert not any(event.error_code for event in events)
        stored = await sessions.get_session(app_name='outcome51', user_id='fixture', session_id=sid)
        assert any(event.internal and event.error_code == 'ACP_OUTCOME_UNKNOWN' for event in stored.events)
        assert sum(OutcomeAdapter.calls.values()) == 2
    elif kind == 'composite':
        assert [event.author for event in events] == ['First', 'Last']
        assert sum(OutcomeAdapter.calls.values()) == 2
    else:
        assert sum(OutcomeAdapter.calls.values()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['typed', 'composite', 'raised', 'ok', 'recovered'])
async def test_message_preserves_unhandled_typed_outcome(tmp_path, kind):
    factory, events, policy, sessions, sid = await factory_for(tmp_path, kind)
    store = SqliteMessageStore(str(tmp_path / 'messages.db'))
    service = AgentMessageService(store=store, runner_factory=factory, is_known_agent=lambda _: True)
    sent = await service.send(from_agent='Sender', to_agent='Receiver',
                              aisop=[{'role': 'user', 'content': 'synthetic fixture'}])
    task = service._tasks.get(sent['message_id'])
    if task is not None:
        await asyncio.wait_for(asyncio.shield(task), timeout=10)
    row = store.get_entry(sent['message_id'])
    if kind in {'typed', 'composite', 'raised'}:
        assert row.status == 'failed'
        assert row.error and 'private provider text' not in row.error
        if kind != 'raised':
            assert 'ACP_OUTCOME_UNKNOWN' in row.error
    else:
        assert row.status == 'delivered' and row.error is None
        assert row.result == 'accepted final'
    if kind == 'recovered':
        assert policy and ('complete', 'ACP_OUTCOME_UNKNOWN') in policy.phases
        assert not any(event.error_code for event in events)
        stored = await sessions.get_session(app_name='outcome51', user_id='fixture', session_id=sid)
        assert any(event.internal and event.error_code == 'ACP_OUTCOME_UNKNOWN' for event in stored.events)
    assert sum(OutcomeAdapter.calls.values()) == (2 if kind in {'composite', 'recovered'} else 1)
    await service.close()
    assert not service._tasks


@pytest.mark.asyncio
@pytest.mark.parametrize('consumer', ['schedule', 'message'])
@pytest.mark.parametrize('tail', ['normal', 'raised', 'cancelled'])
async def test_stream_is_drained_and_unknown_is_not_hidden_by_child_or_cleanup(tmp_path, consumer, tail):
    stages = []

    async def factory(_name, _message, _context):
        try:
            yield Event(author='First', content=Content(parts=[Part(text='child final')]))
            yield Event(author='Last', error_code='ACP_OUTCOME_UNKNOWN',
                        error_message='PRIVATE message and credentials',
                        error_details={'request_may_have_started': True, 'secret': 'PRIVATE details'})
            stages.append('after_error')
            if tail == 'raised':
                raise RuntimeError('PRIVATE cleanup')
            if tail == 'cancelled':
                raise asyncio.CancelledError()
        finally:
            stages.append('closed')

    if consumer == 'schedule':
        store = SqliteScheduleStore(str(tmp_path / 'schedules.db'))
        service = ScheduleService(cron=CronScheduler(), store=store, runner_factory=factory)
        service.add(trigger={'type': 'once', 'delay': 0}, task={'id': 'drain', 'message': 'fixture'},
                    from_agent='Sender', to_agent='Receiver', origin_channel='web')
        if tail == 'cancelled':
            with pytest.raises(asyncio.CancelledError):
                await service.fire_now('drain')
        else:
            await service.fire_now('drain')
            assert store.get_entry('drain').last_error == 'ACP_OUTCOME_UNKNOWN; request_may_have_started=true'
    else:
        store = SqliteMessageStore(str(tmp_path / 'messages.db'))
        service = AgentMessageService(store=store, runner_factory=factory, is_known_agent=lambda _: True)
        sent = await service.send(from_agent='Sender', to_agent='Receiver',
                                  aisop=[{'role': 'user', 'content': 'fixture'}])
        task = service._tasks.get(sent['message_id'])
        if task is not None:
            if tail == 'cancelled':
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(asyncio.shield(task), timeout=10)
            else:
                await asyncio.wait_for(asyncio.shield(task), timeout=10)
        row = store.get_entry(sent['message_id'])
        assert row.status == ('cancelled' if tail == 'cancelled' else 'failed')
        assert row.error == ('cancelled' if tail == 'cancelled' else
                             'ACP_OUTCOME_UNKNOWN; request_may_have_started=true')
        assert row.result is None
        await service.close()
    assert stages == ['after_error', 'closed']


@pytest.mark.asyncio
@pytest.mark.parametrize('consumer', ['schedule', 'message'])
async def test_audit_synthetic_and_partial_errors_are_not_outward_failures(tmp_path, consumer):
    async def factory(_name, _message, _context):
        for flags in [{'internal': True}, {'synthetic': True}, {'partial': True}, {'host_publication': {}}]:
            yield Event(author='Receiver', error_code='INTERNAL_AUDIT', **flags)
        yield Event(author='Receiver', content=Content(parts=[Part(text='public final')]))

    if consumer == 'schedule':
        store = SqliteScheduleStore(str(tmp_path / 'schedules.db'))
        service = ScheduleService(cron=CronScheduler(), store=store, runner_factory=factory)
        service.add(trigger={'type': 'once', 'delay': 0}, task={'id': 'audit', 'message': 'fixture'},
                    from_agent='Sender', to_agent='Receiver', origin_channel='web')
        await service.fire_now('audit')
        row = store.get_entry('audit')
        assert row.last_error is None and row.last_result == 'public final'
    else:
        store = SqliteMessageStore(str(tmp_path / 'messages.db'))
        service = AgentMessageService(store=store, runner_factory=factory, is_known_agent=lambda _: True)
        sent = await service.send(from_agent='Sender', to_agent='Receiver',
                                  aisop=[{'role': 'user', 'content': 'fixture'}])
        task = service._tasks.get(sent['message_id'])
        if task is not None:
            await asyncio.wait_for(asyncio.shield(task), timeout=10)
        row = store.get_entry(sent['message_id'])
        assert row.status == 'delivered' and row.error is None and row.result == 'public final'
        await service.close()
