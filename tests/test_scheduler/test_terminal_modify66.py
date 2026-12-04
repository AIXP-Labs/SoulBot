"""Public command admission and automatic/manual terminal schedule boundaries."""
from __future__ import annotations

from dataclasses import asdict
import asyncio
import json
from types import SimpleNamespace

import pytest

from soulbot.commands.executor import CommandExecutor
from soulbot.commands.parser import parse_commands
from soulbot.events import Content, Event, Part
from soulbot.scheduler import cron as cron_module
from soulbot.scheduler.cron import CronScheduler, JOB_DEFERRED
from soulbot.scheduler.heartbeat import is_host_heartbeat_seed, register_heartbeats
from soulbot.scheduler.schedule_service import ScheduleService
from soulbot.scheduler.sqlite_store import SqliteScheduleStore


@pytest.fixture(autouse=True)
def local_ticks(monkeypatch):
    monkeypatch.setattr(cron_module, 'SCHEDULER_TICK_SECONDS', .005)


async def until(predicate):
    async def wait():
        while not predicate():
            await asyncio.sleep(.002)
    await asyncio.wait_for(wait(), timeout=4)


def setup(tmp_path, *, cron=None, heartbeat=False):
    calls = []

    async def receiver(_agent, _message, context):
        calls.append(context['entry_id'])
        text = '[heartbeat:skip] fixture' if heartbeat else f'reply{len(calls)}'
        yield Event(author='Receiver', content=Content(parts=[Part(text=text)]))

    cron = cron or CronScheduler()
    store = SqliteScheduleStore(str(tmp_path / 'schedules.db'))
    service = ScheduleService(cron, store=store, runner_factory=receiver)
    executor = CommandExecutor()
    executor.register_service('schedule', service,
                              actions={'add', 'list', 'get', 'cancel', 'pause', 'resume', 'modify'})
    return cron, store, service, executor, calls


async def command(executor, action, **params):
    raw = '<!--SOULBOT_CMD:' + json.dumps({'service': 'schedule', 'action': action, **params}) + '-->'
    parsed, remaining = parse_commands(raw)
    assert len(parsed) == 1 and not remaining
    return await executor.execute(parsed[0])


def add(service, *, trigger=None):
    service.add(trigger=trigger or {'type': 'once', 'delay': 3600},
                task={'id': 'ordinary', 'message': 'fixture'}, from_agent='Sender', to_agent='Receiver')


def test_activity_dependency_is_the_exact_factory_provider_and_read_only(tmp_path):
    _cron, _store, service, _executor, _calls = setup(tmp_path)
    assert service.agent_activity is None
    provider = object()
    service._runner_factory.agent_activity = provider
    assert service.agent_activity is provider
    with pytest.raises(AttributeError):
        service.agent_activity = object()


@pytest.mark.asyncio
@pytest.mark.parametrize('terminal_origin', ['completed', 'cancelled'])
async def test_public_terminal_modify_rejected_without_timer_or_fact_changes(tmp_path, terminal_origin):
    cron, store, service, executor, calls = setup(tmp_path)
    add(service, trigger={'type': 'once', 'delay': 0 if terminal_origin == 'completed' else 3600})
    await cron.start()
    try:
        if terminal_origin == 'completed':
            await until(lambda: store.get_entry('ordinary').status == 'completed' and not service._entry_locks)
        else:
            assert (await command(executor, 'cancel', id='ordinary'))['success'] is True
        before, public_before, call_count = asdict(store.get_entry('ordinary')), service.get('ordinary'), len(calls)
        result = await command(executor, 'modify', id='ordinary', trigger={'type': 'interval', 'seconds': .01})
        assert result == {'success': False, 'error': 'ValueError'}
        assert cron.get_job('sched:ordinary') is None
        await asyncio.sleep(.03)
        assert len(calls) == call_count
        assert asdict(store.get_entry('ordinary')) == before and service.get('ordinary') == public_before
        restored_cron = CronScheduler()
        restored = ScheduleService(restored_cron, store=store, runner_factory=service._runner_factory)
        assert restored.restore() == 0 and restored_cron.get_job('sched:ordinary') is None
    finally:
        await cron.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('initial_status', ['active', 'paused'])
async def test_active_and_paused_modify_once_still_settle_durably(tmp_path, initial_status):
    cron, store, service, executor, calls = setup(tmp_path)
    add(service)
    if initial_status == 'paused':
        service.pause('ordinary')
    result = await command(executor, 'modify', id='ordinary', trigger={'type': 'once', 'delay': 0})
    assert result == {'success': True, 'data': {'entry_id': 'ordinary', 'status': 'active'}}
    await cron.start()
    try:
        await until(lambda: store.get_entry('ordinary').status == 'completed' and not service._entry_locks)
        row = store.get_entry('ordinary')
        assert len(calls) == 1 and row.run_count == 1 and row.last_result == 'reply1'
        assert row.last_error is None and cron.get_job('sched:ordinary') is None
        restored = ScheduleService(CronScheduler(), store=store)
        assert restored.restore() == 0
    finally:
        await cron.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('terminal', [False, True])
async def test_invalid_trigger_keeps_original_rows_and_timer(tmp_path, terminal):
    cron, store, service, executor, calls = setup(tmp_path)
    add(service)
    if terminal:
        service.cancel('ordinary')
    before, old_job = asdict(store.get_entry('ordinary')), cron.get_job('sched:ordinary')
    result = await command(executor, 'modify', id='ordinary', trigger={'type': 'invalid'})
    assert result == {'success': False, 'error': 'ValueError'}
    assert asdict(store.get_entry('ordinary')) == before
    assert cron.get_job('sched:ordinary') is old_job and calls == []


def test_active_modify_installation_failure_rolls_back_without_rearming(tmp_path):
    class RejectingCron(CronScheduler):
        reject = False

        def add_job(self, *args, **kwargs):
            if self.reject:
                raise RuntimeError('fixture rejects before mutation')
            return super().add_job(*args, **kwargs)

    cron = RejectingCron()
    _, store, service, _executor, calls = setup(tmp_path, cron=cron)
    add(service)
    before, public_before, old_job = asdict(store.get_entry('ordinary')), service.get('ordinary'), cron.get_job('sched:ordinary')
    cron.reject = True
    with pytest.raises(RuntimeError):
        service.modify('ordinary', {'type': 'once', 'delay': 0})
    assert asdict(store.get_entry('ordinary')) == before and service.get('ordinary') == public_before
    assert cron.get_job('sched:ordinary') is old_job and calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize('status', ['paused', 'completed', 'cancelled'])
async def test_late_automatic_callback_cannot_execute_inactive_entry(tmp_path, status):
    cron, store, service, _executor, calls = setup(tmp_path)
    add(service)
    # A real registered callback may have been captured before a concurrent
    # status transition; no scheduler registry is injected or edited here.
    callback = cron.get_job('sched:ordinary').func
    if status == 'paused':
        service.pause('ordinary')
    elif status == 'completed':
        await service.fire_now('ordinary')
    else:
        service.cancel('ordinary')
    before, public_before, call_count = asdict(store.get_entry('ordinary')), service.get('ordinary'), len(calls)
    assert await callback(entry_id='ordinary') is JOB_DEFERRED
    assert len(calls) == call_count
    assert asdict(store.get_entry('ordinary')) == before and service.get('ordinary') == public_before
    assert not service._entry_locks


@pytest.mark.asyncio
@pytest.mark.parametrize('status', ['active', 'paused', 'completed', 'cancelled'])
async def test_explicit_manual_execution_preserves_legal_entry_contract_and_terminal_facts(tmp_path, status):
    cron, store, service, _executor, calls = setup(tmp_path)
    add(service, trigger={'type': 'once', 'delay': 3600} if status == 'completed'
        else {'type': 'interval', 'seconds': 60})
    if status == 'paused':
        service.pause('ordinary')
    elif status == 'completed':
        await service.fire_now('ordinary')
    elif status == 'cancelled':
        service.cancel('ordinary')
    before, public_before, call_count = asdict(store.get_entry('ordinary')), service.get('ordinary'), len(calls)
    await service.fire_now('ordinary')
    assert len(calls) == call_count + 1
    after = store.get_entry('ordinary')
    if status in ('completed', 'cancelled'):
        assert asdict(after) == before and service.get('ordinary') == public_before
        assert cron.get_job('sched:ordinary') is None
    else:
        assert after.status == status and after.run_count == 1 and after.last_result == 'reply1'
        assert cron.get_job('sched:ordinary').status == status
    assert not service._entry_locks


@pytest.mark.asyncio
@pytest.mark.parametrize('status', ['active', 'paused', 'completed'])
async def test_manual_heartbeat_keeps_host_activation_policy(tmp_path, status):
    _cron, store, service, _executor, calls = setup(tmp_path, heartbeat=True)
    registered, _catchups = register_heartbeats(
        {'Receiver': SimpleNamespace(heartbeat={'cron': '0 0 * * *', 'aisop': 'heartbeat'})}, service)
    assert registered == 1 and is_host_heartbeat_seed(service._entries['hb_Receiver'])
    if status == 'paused':
        service.pause('hb_Receiver')
    elif status == 'completed':
        service.cancel('hb_Receiver')
    before = asdict(store.get_entry('hb_Receiver'))
    await service.fire_now('hb_Receiver')
    after = store.get_entry('hb_Receiver')
    if status == 'active':
        assert calls == ['hb_Receiver'] and after.status == 'active' and after.run_count == 1
        assert after.last_result == '[heartbeat:skip] fixture'
    else:
        assert calls == [] and asdict(after) == before
    assert not service._entry_locks


@pytest.mark.asyncio
async def test_child_task_cannot_inherit_manual_dispatch_for_the_same_entry(tmp_path, monkeypatch):
    _cron, store, service, _executor, calls = setup(tmp_path)
    add(service)
    service.cancel('ordinary')
    before = asdict(store.get_entry('ordinary'))
    original = service._on_fired

    async def delegate_to_child(entry_id):
        assert await asyncio.create_task(original(entry_id)) is JOB_DEFERRED

    monkeypatch.setattr(service, '_on_fired', delegate_to_child)
    await service.fire_now('ordinary')
    assert calls == [] and asdict(store.get_entry('ordinary')) == before
    monkeypatch.setattr(service, '_on_fired', original)
    await service.fire_now('ordinary')
    assert calls == ['ordinary'] and asdict(store.get_entry('ordinary')) == before


@pytest.mark.asyncio
async def test_manual_scope_resets_after_exception_before_same_task_automatic_call(tmp_path, monkeypatch):
    _cron, store, service, _executor, calls = setup(tmp_path)
    add(service)
    service.cancel('ordinary')
    before = asdict(store.get_entry('ordinary'))
    original = service._on_fired_inner

    async def fail(_entry_id):
        raise RuntimeError('fixture fails within manual scope')

    monkeypatch.setattr(service, '_on_fired_inner', fail)
    with pytest.raises(RuntimeError):
        await service.fire_now('ordinary')
    monkeypatch.setattr(service, '_on_fired_inner', original)
    assert await service._on_fired('ordinary') is JOB_DEFERRED
    assert calls == [] and asdict(store.get_entry('ordinary')) == before
    await service.fire_now('ordinary')
    assert calls == ['ordinary'] and asdict(store.get_entry('ordinary')) == before


@pytest.mark.asyncio
async def test_manual_scope_does_not_cross_entry_service_or_concurrent_automatic_task(tmp_path, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def receiver(_agent, _message, context):
        calls.append(context['entry_id'])
        entered.set()
        await release.wait()
        yield Event(author='Receiver', content=Content(parts=[Part(text='manual final')]))

    service = ScheduleService(CronScheduler(), store=SqliteScheduleStore(str(tmp_path / 'one.db')),
                              runner_factory=receiver)
    foreign = ScheduleService(CronScheduler(), store=SqliteScheduleStore(str(tmp_path / 'two.db')),
                              runner_factory=receiver)
    add(service)
    add(foreign)
    service.cancel('ordinary')
    foreign.cancel('ordinary')
    service.add(trigger={'type': 'once', 'delay': 3600}, task={'id': 'other', 'message': 'fixture'})
    service.pause('other')
    original = service._on_fired

    async def checked_manual(entry_id):
        # Same exact Task: only entry/service identity prevents these two
        # automatic calls from borrowing the outer manual permission.
        assert await original('other') is JOB_DEFERRED
        assert await foreign._on_fired('ordinary') is JOB_DEFERRED
        return await original(entry_id)

    monkeypatch.setattr(service, '_on_fired', checked_manual)
    manual = asyncio.create_task(service.fire_now('ordinary'))
    try:
        await asyncio.wait_for(entered.wait(), timeout=4)
        assert await original('other') is JOB_DEFERRED
        assert calls == ['ordinary']
        release.set()
        await manual
        assert service.get('ordinary')['status'] == 'completed'
        assert service.get('ordinary')['run_count'] == 0
        assert service.get('other')['status'] == 'paused' and service.get('other')['run_count'] == 0
        assert foreign.get('ordinary')['run_count'] == 0
    finally:
        release.set()
        await manual
