"""Accepted schedule definitions own JSON values across caller template reuse."""
from __future__ import annotations

import asyncio
import json
import threading
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timedelta

import pytest

from soulbot.commands.executor import CommandExecutor
from soulbot.commands.parser import ParsedCommand
from soulbot.events import Content, Event, Part
from soulbot.scheduler.cron import CronScheduler
from soulbot.scheduler.schedule_service import ScheduleService
from soulbot.scheduler.schedule_service import MAX_SCHEDULE_PAYLOAD_BYTES
from soulbot.scheduler.sqlite_store import SqliteScheduleStore


async def until(predicate):
    async def wait():
        while not predicate():
            await asyncio.sleep(.005)
    await asyncio.wait_for(wait(), 5)


@pytest.mark.parametrize('kind', ['task', 'aisop'])
@pytest.mark.parametrize('copied', [False, True])
async def test_original89_payload_templates_keep_first_admitted_body(tmp_path, kind, copied):
    messages = {}

    async def receiver(_agent, message, context):
        messages[context['entry_id']] = message
        yield Event(author='Receiver', content=Content(parts=[Part(text='synthetic final')]))

    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    cron = CronScheduler()
    service = ScheduleService(cron, store=store, runner_factory=receiver)
    task = {'id': 'first', 'message': 'first body'}
    program = [{'role': 'user', 'content': {'task': 'first body'}}]

    def submit():
        return service.add(trigger={'type': 'once', 'delay': 0},
                           task=deepcopy(task) if copied else task,
                           aisop=(deepcopy(program) if copied else program) if kind == 'aisop' else [],
                           from_agent='Sender', to_agent='Receiver')

    try:
        assert submit() == {'entry_id': 'first', 'status': 'active'}
        at_ack = asdict(store.get_entry('first'))
        task.update(id='second', message='second body')
        program[0]['content']['task'] = 'second body'
        assert submit() == {'entry_id': 'second', 'status': 'active'}
        assert service.get('first')['task'] == at_ack['task']
        assert service.get('first')['aisop'] == at_ack['aisop']
        assert asdict(store.get_entry('first')) == at_ack
        await cron.start()
        await until(lambda: all(store.get_entry(key).run_count == 1 for key in ('first', 'second')))
        if kind == 'aisop':
            assert json.loads(messages['first'])[0]['content']['task'] == 'first body'
            assert json.loads(messages['second'])[0]['content']['task'] == 'second body'
        else:
            assert messages == {'first': 'first body', 'second': 'second body'}
        assert store.get_entry('first').task == at_ack['task']
        assert store.get_entry('first').aisop == at_ack['aisop']
    finally:
        await cron.stop()


async def test_JSON_snapshot_preserves_opaque_order_values_and_AISOP_id(tmp_path):
    observed = []

    async def receiver(_agent, message, _context):
        observed.append(message)
        yield Event(author='Receiver', content=Content(parts=[Part(text='synthetic final')]))

    shared = {'步骤': ['原始', None, True, 7, 1.25]}
    program = [{'role': 'system', 'content': {'id': 'ordered', 'graph': {
        'Start': {'next': 'End'}, 'End': {'result': shared}}}}]
    task = {'metadata': shared, 'tuple_as_JSON_array': ('甲', '乙')}
    expected = json.loads(json.dumps({'aisop': program, 'task': task}, ensure_ascii=False))
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    cron = CronScheduler()
    service = ScheduleService(cron, store=store, runner_factory=receiver)
    try:
        assert service.add({'type': 'once', 'delay': 0}, aisop=program, task=task) == {
            'entry_id': 'ordered', 'status': 'active'}
        program[0]['content']['id'] = 'caller_reused'
        program[0]['content']['graph'] = {'End': {}, 'Start': {}}
        shared['步骤'].append('caller changed')
        task['tuple_as_JSON_array'] = ('changed',)
        view, durable = service.get('ordered'), store.get_entry('ordered')
        assert view['aisop'] == durable.aisop == expected['aisop']
        assert view['task'] == durable.task == expected['task']
        assert list(view['aisop'][0]['content']['graph']) == ['Start', 'End']
        assert list(view['task']) == ['metadata', 'tuple_as_JSON_array']
        await cron.start()
        await until(lambda: store.get_entry('ordered').status == 'completed')
        assert observed == [json.dumps(expected['aisop'], ensure_ascii=False)]
        assert store.get_entry('ordered').task == expected['task']
    finally:
        await cron.stop()


@pytest.mark.parametrize('extra_bytes', [0, 1])
def test_UTF8_snapshot_budget_exact_boundary_and_rejection_no_admission(tmp_path, extra_bytes):
    trigger = {'type': 'once', 'delay': 3600}
    task = {'id': 'budget', 'message': '心'}
    size = len(json.dumps({'trigger': trigger, 'aisop': [], 'task': task},
                          ensure_ascii=False, allow_nan=False).encode('utf-8'))
    task['message'] += 'x' * (MAX_SCHEDULE_PAYLOAD_BYTES - size + extra_bytes)
    assert len(json.dumps({'trigger': trigger, 'aisop': [], 'task': task},
                          ensure_ascii=False).encode('utf-8')) == MAX_SCHEDULE_PAYLOAD_BYTES + extra_bytes
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    cron = CronScheduler()
    service = ScheduleService(cron, store=store)
    if extra_bytes:
        with pytest.raises(ValueError, match='payload exceeds'):
            service.add(trigger, task=task)
        assert service.list()['entries'] == []
        assert store.get_entry('budget') is None and cron.get_job('sched:budget') is None
    else:
        assert service.add(trigger, task=task)['entry_id'] == 'budget'
        expected = task['message']
        task['message'] = 'post-admission replacement'
        assert service.get('budget')['task']['message'] == store.get_entry('budget').task['message'] == expected


@pytest.mark.parametrize('invalid', ['object', 'nonfinite', 'task_shape', 'AISOP_shape'])
def test_invalid_JSON_or_shape_rejects_without_store_or_clock(tmp_path, invalid):
    task, program = {'id': 'invalid'}, []
    if invalid == 'object':
        task['value'] = object()
    elif invalid == 'nonfinite':
        task['value'] = float('nan')
    elif invalid == 'task_shape':
        task = []
    else:
        program = ['not an object']
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    cron = CronScheduler()
    service = ScheduleService(cron, store=store)
    with pytest.raises(ValueError):
        service.add({'type': 'once', 'delay': 0}, task=task, aisop=program)
    assert service.list()['entries'] == [] and store.list_entries() == []
    assert cron.get_job('sched:invalid') is None


def test_get_and_list_views_cannot_edit_the_admitted_snapshot(tmp_path):
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    service = ScheduleService(CronScheduler(), store=store)
    task = {'id': 'views', 'message': 'original', 'nested': {'items': [1]}}
    service.add({'type': 'once', 'delay': 3600}, task=task)
    one, listed = service.get('views'), service.list()['entries'][0]
    one['task']['nested']['items'].append(2)
    listed['task']['message'] = 'changed'
    task['nested']['items'].append(3)
    assert service.get('views')['task'] == store.get_entry('views').task == {
        'id': 'views', 'message': 'original', 'nested': {'items': [1]}}


@pytest.mark.parametrize('copied', [False, True])
async def test_original89_trigger_matches_memory_SQLite_clock_and_restore(tmp_path, copied):
    calls = []

    async def receiver(*_args):
        calls.append(1)
        yield Event(author='Receiver', content=Content(parts=[Part(text='synthetic final')]))

    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    cron = CronScheduler()
    cold_cron = CronScheduler()
    service = ScheduleService(cron, store=store, runner_factory=receiver)
    cold = ScheduleService(cold_cron, store=store, runner_factory=receiver)
    original = datetime.now() + timedelta(seconds=1)
    trigger = {'type': 'once', 'run_at': original.isoformat()}
    try:
        service.add(trigger=deepcopy(trigger) if copied else trigger,
                    task={'id': 'one', 'message': 'original body'})
        timer = cron.get_job('sched:one')
        trigger['run_at'] = (original + timedelta(hours=1)).isoformat()
        assert service.get('one')['trigger_config'] == store.get_entry('one').trigger_config == {
            'type': 'once', 'run_at': original.isoformat()}
        assert timer.trigger.run_at == original
        assert service.restore() == 1 and cron.get_job('sched:one') is timer
        assert cold.restore() == 1
        assert cold.get('one')['trigger_config'] == service.get('one')['trigger_config']
        await cron.start()
        await until(lambda: store.get_entry('one').status == 'completed')
        assert calls == [1] and store.get_entry('one').run_count == 1
        assert store.get_entry('one').trigger_config['run_at'] == original.isoformat()
        assert service.restore() == 0 and cold.restore() == 0
        assert calls == [1]
    finally:
        await cron.stop()
        await cold_cron.stop()


@pytest.mark.parametrize('copied', [False, True])
async def test_original89_official_executor_worker_retains_admitted_body(tmp_path, copied):
    messages, admissions = {}, []

    class ObservedStore(SqliteScheduleStore):
        def save_entry(self, entry):
            if entry.run_count == 0:
                admissions.append(threading.get_ident())
            return super().save_entry(entry)

    async def receiver(_agent, message, context):
        messages[context['entry_id']] = message
        yield Event(author='Receiver', content=Content(parts=[Part(text='synthetic final')]))

    store = ObservedStore(str(tmp_path / 'schedule.db'))
    cron = CronScheduler()
    service = ScheduleService(cron, store=store, runner_factory=receiver)
    executor = CommandExecutor()
    executor.register_service('schedule', service, actions={'add'})
    task = {'id': 'first', 'message': 'first body'}
    try:
        for key, body in (('first', 'first body'), ('second', 'second body')):
            task.update(id=key, message=body)
            command = ParsedCommand(service='schedule', action='add',
                                    params={'trigger': {'type': 'once', 'delay': 0},
                                            'task': deepcopy(task) if copied else task,
                                            'from_agent': 'Sender', 'to_agent': 'Receiver'},
                                    raw='synthetic schedule admission')
            assert (await executor.execute(command))['success'] is True
        assert len(admissions) == 2
        assert all(worker != threading.get_ident() for worker in admissions)
        assert service.get('first')['task'] == store.get_entry('first').task == {
            'id': 'first', 'message': 'first body'}
        await cron.start()
        await until(lambda: all(store.get_entry(key).run_count == 1 for key in ('first', 'second')))
        assert messages == {'first': 'first body', 'second': 'second body'}
        assert store.get_entry('first').task['message'] == 'first body'
    finally:
        await cron.stop()
