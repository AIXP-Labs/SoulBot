"""A live Once clock is not a lost relative deadline from a cold restart."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timedelta

import pytest

from soulbot.events import Content, Event, Part
from soulbot.input_origin import run_config_from_host_context
from soulbot.scheduler import cron as cron_module
from soulbot.scheduler import schedule_service as schedule_service_module
from soulbot.scheduler.cron import CronScheduler
from soulbot.scheduler.schedule_service import ScheduleService
from soulbot.scheduler.sqlite_store import SqliteScheduleStore


async def until(predicate):
    async def waiting():
        while not predicate():
            await asyncio.sleep(.005)
    await asyncio.wait_for(waiting(), 5)


def add(service, *, kind='relative', delay=.3, message='synthetic once', now=None):
    trigger = ({'type': 'once', 'run_at': ((now or datetime.now()) + timedelta(seconds=delay)).isoformat()}
               if kind == 'absolute' else {'type': 'once', 'delay': delay})
    return service.add(trigger=trigger, task={'id': 'one', 'message': message},
                       from_agent='Sender', to_agent='Receiver')


def _install_manual_clock(monkeypatch):
    class ManualDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz is None else now.astimezone(tz)

    now = ManualDateTime(2030, 1, 1, 12)
    monkeypatch.setattr(cron_module, "datetime", ManualDateTime)
    monkeypatch.setattr(schedule_service_module, "datetime", ManualDateTime)

    def advance(deadline):
        nonlocal now
        now = deadline

    return ManualDateTime.now, advance


@pytest.mark.parametrize('mode', ['relative_no_restore', 'relative_live_restore',
                                 'absolute_live_restore', 'relative_cold_restore'])
async def test_original83_four_public_clock_controls(tmp_path, monkeypatch, mode):
    calls = []
    absolute_restore = mode == 'absolute_live_restore'
    clock_now, advance_clock = _install_manual_clock(monkeypatch) if absolute_restore else (datetime.now, None)

    async def receiver(*_args):
        calls.append(1)
        yield Event(author='Receiver', content=Content(parts=[Part(text='known final')]))

    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    original_cron = CronScheduler()
    original = ScheduleService(original_cron, store=store, runner_factory=receiver)
    add(original, kind='absolute' if absolute_restore else 'relative', now=clock_now() if absolute_restore else None)
    cron, service = original_cron, original
    if mode == 'relative_cold_restore':
        cron = CronScheduler()
        service = ScheduleService(cron, store=store, runner_factory=receiver)
    try:
        if mode == 'relative_cold_restore':
            assert service.restore() == 0
        else:
            await cron.start()
            await until(lambda: cron.get_job('sched:one').next_run is not None)
            timer = cron.get_job('sched:one')
            deadline = timer.next_run
            assert clock_now() < deadline and calls == []
            if mode.endswith('live_restore'):
                assert service.restore() == 1
                assert cron.get_job('sched:one') is timer and timer.next_run == deadline
                assert service.get('one')['status'] == 'active'
            if advance_clock is not None:
                advance_clock(deadline)
        await cron.start()
        if mode == 'relative_cold_restore':
            await asyncio.sleep(.6)
            assert calls == [] and store.get_entry('one').run_count == 0
        else:
            await until(lambda: store.get_entry('one').status == 'completed')
            assert calls == [1] and store.get_entry('one').run_count == 1
            assert store.get_entry('one').last_result == 'known final'
        assert service.get('one')['status'] == 'completed'
    finally:
        await cron.stop()
        if original_cron is not cron:
            await original_cron.stop()


@pytest.mark.parametrize('kind', ['relative', 'absolute'])
async def test_due_owned_timer_before_receiver_admission_is_preserved(tmp_path, monkeypatch, kind):
    calls = []
    clock_now, advance_clock = _install_manual_clock(monkeypatch)
    now = clock_now()

    async def receiver(*_args):
        calls.append(1)
        yield Event(author='Receiver', content=Content(parts=[Part(text='due final')]))

    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    cron = CronScheduler()
    service = ScheduleService(cron, store=store, runner_factory=receiver)
    add(service, kind=kind, delay=1, now=now)
    await cron.start()
    try:
        timer = cron.get_job('sched:one')
        assert timer is not None
        await until(lambda: timer.next_run is not None)
        deadline = timer.next_run
        assert deadline == now + timedelta(seconds=1)
        # Move to the deadline without yielding to the scheduler's next tick.
        advance_clock(deadline)
        assert calls == [] and not timer.trigger.fired
        assert service.restore() == 1
        assert cron.get_job('sched:one') is timer and timer.next_run == deadline
        await until(lambda: store.get_entry('one').status == 'completed')
        assert calls == [1] and store.get_entry('one').run_count == 1
    finally:
        await cron.stop()


@pytest.mark.parametrize('kind', ['relative', 'absolute'])
async def test_missing_clock_keeps_cold_policy(tmp_path, kind):
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    cron = CronScheduler()
    service = ScheduleService(cron, store=store)
    add(service, kind=kind, delay=3600)
    original = cron.get_job('sched:one')
    assert cron.remove_job('sched:one') is True
    assert service.restore() == (1 if kind == 'absolute' else 0)
    assert service.get('one')['status'] == ('active' if kind == 'absolute' else 'completed')
    if kind == 'relative':
        assert cron.get_job('sched:one') is None
    else:
        replacement = cron.get_job('sched:one')
        assert replacement is not original
        assert replacement.trigger.run_at == original.trigger.run_at
    assert store.get_entry('one').run_count == 0
    await cron.stop()


@pytest.mark.parametrize('action', ['cancel', 'replace', 'modify', 'pause'])
async def test_repeated_restore_and_public_crud_keep_exact_live_clock(tmp_path, action):
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    cron = CronScheduler()
    service = ScheduleService(cron, store=store)
    add(service, delay=3600)
    await cron.start()
    try:
        await until(lambda: cron.get_job('sched:one').next_run is not None)
        timer = cron.get_job('sched:one')
        deadline = timer.next_run
        assert service.restore() == service.restore() == 1
        assert cron.get_job('sched:one') is timer and timer.next_run == deadline
        if action == 'cancel':
            service.cancel('one')
        elif action == 'replace':
            service.cancel('one')
            add(service, delay=7200, message='explicit new')
        elif action == 'modify':
            service.modify('one', {'type': 'once', 'run_at': (datetime.now() + timedelta(hours=2)).isoformat()})
        else:
            service.pause('one')
        expected, current_clock = service.get('one'), cron.get_job('sched:one')
        assert service.restore() == (0 if action in ('cancel', 'pause') else 1)
        assert service.get('one') == expected
        assert cron.get_job('sched:one') is current_clock
        assert store.get_entry('one').status == expected['status']
        if action == 'pause':
            service.resume('one')
            assert service.restore() == 1
            assert cron.get_job('sched:one') is current_clock
    finally:
        await cron.stop()


@pytest.mark.parametrize('finish', ['complete', 'cancel_retiring'])
async def test_executing_or_retiring_once_does_not_gain_an_attempt(tmp_path, finish):
    entered, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = []

    async def receiver(*_args):
        calls.append(1)
        entered.set()
        if finish == 'complete':
            await release.wait()
        else:
            try:
                await asyncio.Event().wait()
            finally:
                cleaning.set()
                await release.wait()
        yield Event(author='Receiver', content=Content(parts=[Part(text='known final')]))

    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    cron = CronScheduler(shutdown_timeout=.03)
    service = ScheduleService(cron, store=store, runner_factory=receiver)
    add(service, delay=0)
    await cron.start()
    stopping = None
    try:
        await asyncio.wait_for(entered.wait(), 5)
        timer = cron.get_job('sched:one')
        assert service.restore() == 0 and cron.get_job('sched:one') is timer
        if finish == 'cancel_retiring':
            stopping = asyncio.create_task(cron.stop())
            await asyncio.wait_for(cleaning.wait(), 5)
            await stopping
            assert service.restore() == 0
            assert service.get('one')['status'] == 'active' and calls == [1]
        release.set()
        await until(lambda: store.get_entry('one').status == 'completed')
        await until(lambda: cron.get_stats()['detached_async_jobs'] == 0)
        assert service.restore() == 0 and cron.get_job('sched:one') is None
        assert store.get_entry('one').run_count == 1
        if finish == 'cancel_retiring':
            assert store.get_entry('one').last_error == 'SCHEDULE_CANCELLED_OUTCOME_UNKNOWN'
        else:
            assert store.get_entry('one').last_result == 'known final'
            assert store.get_entry('one').last_error is None
        await cron.start()
        await asyncio.sleep(.3)
        assert calls == [1]
    finally:
        release.set()
        if stopping is not None:
            await asyncio.gather(stopping, return_exceptions=True)
        await cron.stop()


async def test_pending_metadata_recovery_preserves_another_live_relative_once(tmp_path):
    calls = []

    async def receiver(_agent, _message, context):
        calls.append(context['entry_id'])
        yield Event(author='Receiver', content=Content(parts=[Part(text='known final')]))

    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    cron = CronScheduler()
    service = ScheduleService(cron, store=store, runner_factory=receiver)
    service.add(trigger={'type': 'once', 'run_at': (datetime.now() + timedelta(hours=1)).isoformat()},
                task={'id': 'pending', 'message': 'synthetic pending'}, from_agent='Sender', to_agent='Receiver')
    with closing(sqlite3.connect(store._db_path)) as connection:
        connection.execute("CREATE TRIGGER reject_final BEFORE INSERT ON schedules "
                           "WHEN NEW.id='pending' AND NEW.run_count>0 "
                           "BEGIN SELECT RAISE(ABORT,'synthetic final failure'); END")
        connection.commit()
    with pytest.raises(sqlite3.IntegrityError):
        await service.fire_now('pending')
    assert service.get('pending')['persistence_pending'] is True
    add(service, delay=.4)
    await cron.start()
    try:
        await until(lambda: cron.get_job('sched:one').next_run is not None)
        timer = cron.get_job('sched:one')
        deadline = timer.next_run
        assert service.restore() == 1
        assert 'persistence_pending' not in service.get('pending')
        assert cron.get_job('sched:one') is timer and timer.next_run == deadline
        await until(lambda: store.get_entry('one').status == 'completed')
        assert calls == ['pending', 'one']
        assert store.get_entry('pending').run_count == store.get_entry('one').run_count == 1
        assert store.get_entry('pending').last_result == 'known final'
    finally:
        await cron.stop()


class ReadGateStore(SqliteScheduleStore):
    def __init__(self, path):
        super().__init__(str(path))
        self.arm = False
        self.read, self.release = threading.Event(), threading.Event()

    def list_entries(self, status=None):
        rows = super().list_entries(status)
        if self.arm:
            self.arm = False
            self.read.set()
            assert self.release.wait(5)
        return rows


@pytest.mark.parametrize('action', ['cancel', 'replace', 'modify', 'pause'])
async def test_delayed_restore_read_cannot_claim_newer_relative_definition(tmp_path, action):
    store = ReadGateStore(tmp_path / 'schedule.db')
    cron = CronScheduler()
    service = ScheduleService(cron, store=store)
    add(service, delay=3600)
    store.arm = True
    restoring = asyncio.create_task(asyncio.to_thread(service.restore))
    try:
        assert await asyncio.to_thread(store.read.wait, 5)
        if action == 'cancel':
            service.cancel('one')
        elif action == 'replace':
            service.cancel('one')
            add(service, delay=7200, message='explicit replacement')
        elif action == 'modify':
            service.modify('one', {'type': 'once', 'delay': 7200})
        else:
            service.pause('one')
        expected, durable = service.get('one'), asdict(store.get_entry('one'))
        timer = cron.get_job('sched:one')
        store.release.set()
        assert await restoring == 0
        assert service.get('one') == expected and asdict(store.get_entry('one')) == durable
        assert cron.get_job('sched:one') is timer
    finally:
        store.release.set()
        await asyncio.gather(restoring, return_exceptions=True)
        await cron.stop()


async def test_superseded_restore_epoch_cannot_replace_preserved_clock(tmp_path):
    store = ReadGateStore(tmp_path / 'schedule.db')
    cron = CronScheduler()
    service = ScheduleService(cron, store=store)
    add(service, delay=3600)
    await cron.start()
    old = None
    try:
        await until(lambda: cron.get_job('sched:one').next_run is not None)
        timer = cron.get_job('sched:one')
        deadline = timer.next_run
        store.arm = True
        old = asyncio.create_task(asyncio.to_thread(service.restore))
        assert await asyncio.to_thread(store.read.wait, 5)
        assert service.restore() == 1
        store.release.set()
        assert await old == 0
        assert cron.get_job('sched:one') is timer and timer.next_run == deadline
    finally:
        store.release.set()
        if old is not None:
            await asyncio.gather(old, return_exceptions=True)
        await cron.stop()


@pytest.mark.parametrize('origin_channel', ['web', 'heartbeat'])
async def test_factory_context_keeps_public_shape_and_trusted_origin(tmp_path, origin_channel):
    captured = []
    message = '{"name":"synthetic ordinary text","flow":{"Start":"End"}}'
    expected = {'type': 'scheduled', 'entry_id': 'one', 'origin_channel': origin_channel,
                'origin_user': 'synthetic-user', 'to_agent': 'Receiver'}
    if origin_channel == 'heartbeat':
        expected['allow_nested_schedule'] = True

    async def receiver(agent, actual_message, context):
        assert agent == 'Receiver' and actual_message == message
        captured.append(context)
        assert dict(context) == expected
        assert json.dumps(context, ensure_ascii=False) == json.dumps(expected, ensure_ascii=False)
        config = run_config_from_host_context(context)
        assert config._input_origin.model_dump() == {
            'format': 'soulbot.input_origin.v1', 'kind': 'scheduled', 'entry_id': 'one'}
        assert dict(config.context) == expected
        assert run_config_from_host_context(dict(context))._input_origin is None
        yield Event(author='Receiver', content=Content(parts=[Part(text='known final')]))

    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    cron = CronScheduler()
    service = ScheduleService(cron, store=store, runner_factory=receiver)
    service.add(trigger={'type': 'once', 'delay': 0}, task={'id': 'one', 'message': message},
                from_agent='Sender', to_agent='Receiver', origin_channel=origin_channel,
                origin_user='synthetic-user')
    try:
        await service.fire_now('one')
        assert len(captured) == 1
        assert store.get_entry('one').last_error is None
        assert store.get_entry('one').last_result == 'known final'
    finally:
        await cron.stop()
