"""Restore publications cannot supersede already acknowledged live work."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from contextlib import closing
from dataclasses import asdict, replace
from datetime import datetime, timedelta

import pytest

from soulbot.events import Content, Event, Part
from soulbot.scheduler.cron import CronScheduler
from soulbot.scheduler.schedule_service import ScheduleEntry, ScheduleService
from soulbot.scheduler.sqlite_store import SqliteScheduleStore


class ReadGateStore(SqliteScheduleStore):
    def __init__(self, path):
        super().__init__(str(path))
        self.arm = False
        self.read = threading.Event()
        self.release = threading.Event()

    def list_entries(self, status=None):
        rows = super().list_entries(status)
        if self.arm:
            self.arm = False
            self.read.set()
            assert self.release.wait(5)
        return rows


def add(service, *, message='old', trigger=None):
    return service.add(trigger=trigger or {'type': 'interval', 'hours': 1},
                       task={'id': 'one', 'message': message}, from_agent='Sender', to_agent='Receiver')


@pytest.mark.parametrize('action', ['cancel', 'add', 'modify', 'pause'])
async def test_snapshot_return_cannot_override_acknowledged_crud(tmp_path, action):
    store = ReadGateStore(tmp_path / 'schedule.db')
    cron = CronScheduler()
    service = ScheduleService(cron, store=store)
    add(service)
    if action == 'add':
        service.cancel('one')
    store.arm = True
    restoring = asyncio.create_task(asyncio.to_thread(service.restore))
    try:
        assert await asyncio.to_thread(store.read.wait, 5)
        if action == 'cancel':
            ack = service.cancel('one')
        elif action == 'add':
            ack = add(service, message='explicit new')
        elif action == 'modify':
            ack = service.modify('one', {'type': 'interval', 'hours': 2})
        else:
            ack = service.pause('one')
        expected = service.get('one')
        durable = asdict(store.get_entry('one'))
        timer = cron.get_job('sched:one')
        store.release.set()
        assert await restoring == 0
        assert service.get('one') == expected
        assert asdict(store.get_entry('one')) == durable
        assert cron.get_job('sched:one') is timer
        assert expected['status'] == ack['status']
    finally:
        store.release.set()
        await asyncio.gather(restoring, return_exceptions=True)
        await cron.stop()


@pytest.mark.parametrize('action', ['cancel', 'modify'])
async def test_live_receiver_definition_is_not_replaced_by_restore(tmp_path, action):
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def receiver(*_args):
        calls.append(1)
        entered.set()
        await release.wait()
        yield Event(author='Receiver', content=Content(parts=[Part(text='known final')]))

    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    cron = CronScheduler()
    service = ScheduleService(cron, store=store, runner_factory=receiver)
    add(service, trigger={'type': 'once', 'run_at': (datetime.now() + timedelta(hours=1)).isoformat()})
    manual = asyncio.create_task(service.fire_now('one'))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert service.restore() == 0
        if action == 'cancel':
            service.cancel('one')
        else:
            service.modify('one', {'type': 'interval', 'hours': 2})
        expected = service.get('one')
        release.set()
        await manual
        assert service.get('one') == expected and calls == [1]
        assert asdict(store.get_entry('one'))['status'] == expected['status']
    finally:
        release.set()
        await asyncio.gather(manual, return_exceptions=True)
        await cron.stop()


@pytest.mark.parametrize('action', ['cancel', 'modify', 'add'])
async def test_trigger_build_return_rechecks_definition_before_install(tmp_path, monkeypatch, action):
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    cron = CronScheduler()
    service = ScheduleService(cron, store=store)
    add(service)
    entered, release = threading.Event(), threading.Event()
    original = service._build_trigger

    def gated(config):
        trigger = original(config)
        if threading.current_thread() is not threading.main_thread():
            entered.set()
            assert release.wait(5)
        return trigger

    monkeypatch.setattr(service, '_build_trigger', gated)
    restoring = asyncio.create_task(asyncio.to_thread(service.restore))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        if action == 'cancel':
            service.cancel('one')
        elif action == 'modify':
            service.modify('one', {'type': 'interval', 'hours': 2})
        else:
            service.cancel('one')
            add(service, message='new during build')
        expected, timer = service.get('one'), cron.get_job('sched:one')
        release.set()
        assert await restoring == 0
        assert service.get('one') == expected
        assert cron.get_job('sched:one') is timer
        assert asdict(store.get_entry('one'))['status'] == expected['status']
    finally:
        release.set()
        await asyncio.gather(restoring, return_exceptions=True)
        await cron.stop()


@pytest.mark.parametrize('action', ['cancel', 'modify'])
def test_registration_reentry_cannot_publish_or_remove_newer_timer(tmp_path, monkeypatch, action):
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    seed = ScheduleService(CronScheduler(), store=store)
    add(seed)
    cron = CronScheduler()
    service = ScheduleService(cron, store=store)
    original = cron.add_job
    acknowledgements = []
    timers = []

    def registering(*args, **kwargs):
        result = original(*args, **kwargs)
        if not acknowledgements:
            acknowledgements.append('entered')
            if action == 'cancel':
                acknowledgements.append(service.cancel('one'))
            else:
                acknowledgements.append(service.modify('one', {'type': 'interval', 'hours': 2}))
            timers.append(cron.get_job('sched:one'))
        return result

    monkeypatch.setattr(cron, 'add_job', registering)
    assert service.restore() == 0
    assert len(acknowledgements) == 2
    assert service.get('one')['status'] == acknowledgements[1]['status']
    assert cron.get_job('sched:one') is timers[0]
    assert asdict(store.get_entry('one'))['status'] == acknowledgements[1]['status']
    if action == 'modify':
        assert service.get('one')['trigger_config']['hours'] == 2


class ConditionalGateStore(SqliteScheduleStore):
    def __init__(self, path, *, after_commit=False):
        super().__init__(str(path))
        self.entered, self.release = threading.Event(), threading.Event()
        self.after_commit = after_commit
        self.calls = 0

    def save_entry_if_unchanged(self, entry, expected):
        self.calls += 1
        if self.after_commit:
            result = super().save_entry_if_unchanged(entry, expected)
        self.entered.set()
        assert self.release.wait(5)
        return result if self.after_commit else super().save_entry_if_unchanged(entry, expected)


@pytest.mark.parametrize('after_commit', [False, True])
async def test_expired_terminal_write_cannot_overwrite_new_add(tmp_path, after_commit):
    store = ConditionalGateStore(tmp_path / 'schedule.db', after_commit=after_commit)
    old = ScheduleEntry('one', {'type': 'once', 'run_at': (datetime.now() - timedelta(hours=1)).isoformat()},
                        task={'message': 'expired'}, created_at='old identity')
    store.save_entry(old)
    cron = CronScheduler()
    service = ScheduleService(cron, store=store)
    restoring = asyncio.create_task(asyncio.to_thread(service.restore))
    try:
        assert await asyncio.to_thread(store.entered.wait, 5)
        ack = add(service, message='new explicit definition')
        expected, timer = service.get('one'), cron.get_job('sched:one')
        store.release.set()
        assert await restoring == 0
        assert service.get('one') == expected and ack['status'] == 'active'
        assert asdict(store.get_entry('one'))['task']['message'] == 'new explicit definition'
        assert cron.get_job('sched:one') is timer
    finally:
        store.release.set()
        await asyncio.gather(restoring, return_exceptions=True)
        await cron.stop()


async def test_registration_failure_terminal_write_loses_to_cancel_and_new_add(tmp_path, monkeypatch):
    store = ConditionalGateStore(tmp_path / 'schedule.db')
    seed = ScheduleService(CronScheduler(), store=store)
    add(seed)
    cron = CronScheduler()
    service = ScheduleService(cron, store=store)
    original = cron.add_job
    attempts = []

    def fail_first(*args, **kwargs):
        result = original(*args, **kwargs)
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError('synthetic after-install failure')
        return result

    monkeypatch.setattr(cron, 'add_job', fail_first)
    restoring = asyncio.create_task(asyncio.to_thread(service.restore))
    try:
        assert await asyncio.to_thread(store.entered.wait, 5)
        service.cancel('one')
        add(service, message='new after registration failure')
        expected, timer = service.get('one'), cron.get_job('sched:one')
        store.release.set()
        assert await restoring == 0
        assert service.get('one') == expected
        assert store.get_entry('one').task['message'] == 'new after registration failure'
        assert cron.get_job('sched:one') is timer
    finally:
        store.release.set()
        await asyncio.gather(restoring, return_exceptions=True)
        await cron.stop()


def test_cold_and_repeated_restore_counts_and_preserves_clocks(tmp_path):
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    for entry_id, trigger, status in (
        ('interval', {'type': 'interval', 'hours': 1}, 'active'),
        ('cron', {'type': 'cron', 'minute': 4}, 'active'),
        ('future', {'type': 'once', 'run_at': (datetime.now() + timedelta(days=1)).isoformat()}, 'active'),
        ('expired', {'type': 'once', 'run_at': (datetime.now() - timedelta(days=1)).isoformat()}, 'active'),
        ('relative', {'type': 'once', 'delay': 60}, 'active'),
        ('invalid', {'type': 'cron', 'minute': 99}, 'active'),
        ('paused', {'type': 'interval', 'hours': 1}, 'paused'),
        ('done', {'type': 'interval', 'hours': 1}, 'completed'),
    ):
        store.save_entry(ScheduleEntry(entry_id, trigger, status=status))
    with closing(sqlite3.connect(store._db_path)) as connection:
        schema = connection.execute('SELECT sql FROM sqlite_master ORDER BY name').fetchall()
    cron = CronScheduler()
    service = ScheduleService(cron, store=store)
    assert service.restore() == 3
    clocks = {job.id: job for job in cron.get_jobs()}
    assert service.restore() == 3
    assert all(cron.get_job(job_id) is job for job_id, job in clocks.items())
    for entry_id in ('expired', 'relative', 'invalid', 'done'):
        assert service.get(entry_id)['status'] == store.get_entry(entry_id).status == 'completed'
    assert service.get('paused')['status'] == 'paused'
    with closing(sqlite3.connect(store._db_path)) as connection:
        assert connection.execute('SELECT sql FROM sqlite_master ORDER BY name').fetchall() == schema


@pytest.mark.parametrize('change', ['none', 'terminal', 'new_identity', 'delete'])
def test_conditional_store_updates_only_exact_existing_semantic_row(tmp_path, change):
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    expected = ScheduleEntry('one', {'type': 'once', 'delay': 1}, task={'a': 1}, created_at='old')
    store.save_entry(expected)
    if change == 'terminal':
        store.save_entry(replace(expected, status='completed', last_result='winner'))
    elif change == 'new_identity':
        store.save_entry(replace(expected, created_at='new', task={'a': 2}))
    elif change == 'delete':
        store.delete_entry('one')
    else:
        # A legacy bare Store row can have different insignificant JSON layout.
        with closing(sqlite3.connect(store._db_path)) as connection:
            connection.execute('UPDATE schedules SET task=? WHERE id=?', ('{ "a" : 1 }', 'one'))
            connection.commit()
    before = store.get_entry('one')
    updated = replace(expected, status='completed', last_result='settled')
    assert store.save_entry_if_unchanged(updated, expected) is (change == 'none')
    assert store.get_entry('one') == (updated if change == 'none' else before)


async def test_concurrent_restore_latest_reader_only_publishes_once(tmp_path):
    store = ReadGateStore(tmp_path / 'schedule.db')
    seed = ScheduleService(CronScheduler(), store=store)
    add(seed)
    cron = CronScheduler()
    service = ScheduleService(cron, store=store)
    store.arm = True
    old = asyncio.create_task(asyncio.to_thread(service.restore))
    try:
        assert await asyncio.to_thread(store.read.wait, 5)
        assert service.restore() == 1
        timer = cron.get_job('sched:one')
        store.release.set()
        assert await old == 0
        assert cron.get_job('sched:one') is timer and service.get('one')['status'] == 'active'
    finally:
        store.release.set()
        await asyncio.gather(old, return_exceptions=True)
        await cron.stop()


async def test_restore_while_manual_once_runs_keeps_known_completion(tmp_path):
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def receiver(*_args):
        calls.append(1)
        entered.set()
        await release.wait()
        yield Event(author='Receiver', content=Content(parts=[Part(text='known final')]))

    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    cron = CronScheduler()
    service = ScheduleService(cron, store=store, runner_factory=receiver)
    add(service, trigger={'type': 'once', 'run_at': (datetime.now() + timedelta(hours=1)).isoformat()})
    manual = asyncio.create_task(service.fire_now('one'))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert service.restore() == 0
        release.set()
        await manual
        assert calls == [1]
        assert store.get_entry('one').last_result == 'known final'
        assert store.get_entry('one').run_count == 1 and service.get('one')['status'] == 'completed'
        assert service.restore() == 0 and cron.get_job('sched:one') is None
    finally:
        release.set()
        await asyncio.gather(manual, return_exceptions=True)
        await cron.stop()


async def test_pending_terminal_cas_cannot_touch_explicit_new_definition(tmp_path):
    async def receiver(*_args):
        yield Event(author='Receiver', content=Content(parts=[Part(text='known result')]))

    store = ConditionalGateStore(tmp_path / 'schedule.db')
    cron = CronScheduler()
    service = ScheduleService(cron, store=store, runner_factory=receiver)
    add(service, trigger={'type': 'once', 'run_at': (datetime.now() + timedelta(hours=1)).isoformat()})
    with closing(sqlite3.connect(store._db_path)) as connection:
        connection.execute("CREATE TRIGGER reject_final BEFORE INSERT ON schedules WHEN NEW.run_count>0 "
                           "BEGIN SELECT RAISE(ABORT,'synthetic terminal failure'); END")
        connection.commit()
    with pytest.raises(sqlite3.IntegrityError):
        await service.fire_now('one')
    assert service.get('one')['persistence_pending'] is True
    restoring = asyncio.create_task(asyncio.to_thread(service.restore))
    try:
        assert await asyncio.to_thread(store.entered.wait, 5)
        add(service, message='explicit replacement')
        expected, timer = service.get('one'), cron.get_job('sched:one')
        store.release.set()
        assert await restoring == 0
        assert service.get('one') == expected and 'persistence_pending' not in expected
        assert store.get_entry('one').task['message'] == 'explicit replacement'
        assert cron.get_job('sched:one') is timer
    finally:
        store.release.set()
        await asyncio.gather(restoring, return_exceptions=True)
        await cron.stop()


def test_conditional_sql_failure_and_lost_ack_do_not_fake_recovery_success(tmp_path, monkeypatch):
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    old = ScheduleEntry('one', {'type': 'once', 'delay': 10}, created_at='identity')
    store.save_entry(old)
    service = ScheduleService(CronScheduler(), store=store)
    with closing(sqlite3.connect(store._db_path)) as connection:
        connection.execute("CREATE TRIGGER reject_update BEFORE UPDATE ON schedules "
                           "BEGIN SELECT RAISE(ABORT,'synthetic recovery write failure'); END")
        connection.commit()
    assert service.restore() == 0
    assert store.get_entry('one') == old
    with pytest.raises(ValueError, match='not found'):
        service.get('one')
    with closing(sqlite3.connect(store._db_path)) as connection:
        connection.execute('DROP TRIGGER reject_update')
        connection.commit()
    original = store.save_entry_if_unchanged

    def ack_lost(entry, expected):
        assert original(entry, expected) is True
        raise OSError('synthetic committed acknowledgement loss')

    monkeypatch.setattr(store, 'save_entry_if_unchanged', ack_lost)
    assert service.restore() == 0
    assert store.get_entry('one').status == 'completed'
    with pytest.raises(ValueError, match='not found'):
        service.get('one')
    monkeypatch.setattr(store, 'save_entry_if_unchanged', original)
    assert service.restore() == 0
    assert service.get('one')['status'] == 'completed'


def test_legacy_store_loads_timers_but_cannot_unconditionally_save_terminal(tmp_path, caplog):
    durable = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    durable.save_entry(ScheduleEntry('one', {'type': 'interval', 'hours': 1}))
    durable.save_entry(ScheduleEntry('expired', {'type': 'once', 'delay': 1}))

    class LegacyStore:
        def list_entries(self):
            return durable.list_entries()

        def save_entry(self, _entry):
            pytest.fail('Recovery cannot fall back to an unconditional legacy write')

    service = ScheduleService(CronScheduler(), store=LegacyStore())
    assert service.restore() == 1
    assert service.get('one')['status'] == 'active'
    assert durable.get_entry('expired').status == 'active'
    assert 'does not support conditional recovery writes' in caplog.text


def test_conditional_store_rejects_different_message_id_without_writes(tmp_path):
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    expected = ScheduleEntry('one', {'type': 'interval', 'hours': 1})
    store.save_entry(expected)
    with pytest.raises(ValueError, match='same id'):
        store.save_entry_if_unchanged(replace(expected, id='other', status='completed'), expected)
    assert store.list_entries() == [expected]


@pytest.mark.parametrize('change', ['object_order', 'array_order', 'boolean_to_number',
                                  'ordered_program', 'ordered_task'])
def test_conditional_store_compares_json_structures_not_serialization_order(tmp_path, change):
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    expected = ScheduleEntry('one', {'type': 'interval', 'hours': 1},
                             aisop=[{'flow': {'Start': 'first', 'End': 'last'}}],
                             task={'first': {'a': True, 'b': 2}, 'second': [1, 2]})
    store.save_entry(expected)
    with closing(sqlite3.connect(store._db_path)) as connection:
        column, value = {
            'object_order': ('trigger_config', '{"hours":1,"type":"interval"}'),
            'array_order': ('task', '{"first":{"a":true,"b":2},"second":[2,1]}'),
            'boolean_to_number': ('task', '{"first":{"a":1,"b":2},"second":[1,2]}'),
            'ordered_program': ('aisop', '[{"flow":{"End":"last","Start":"first"}}]'),
            'ordered_task': ('task', '{"second":[1,2],"first":{"a":true,"b":2}}'),
        }[change]
        connection.execute(f'UPDATE schedules SET {column}=? WHERE id=?', (value, 'one'))
        connection.commit()
    before = store.get_entry('one')
    updated = replace(expected, status='completed', last_result='settled')
    assert store.save_entry_if_unchanged(updated, expected) is (change == 'object_order')
    assert store.get_entry('one') == (updated if change == 'object_order' else before)


@pytest.mark.parametrize('payload', ['aisop', 'task'])
async def test_pending_terminal_does_not_replace_store_ordered_payload(tmp_path, payload):
    async def receiver(*_args):
        yield Event(author='Receiver', content=Content(parts=[Part(text='known result')]))

    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    service = ScheduleService(CronScheduler(), store=store, runner_factory=receiver)
    service.add(trigger={'type': 'once', 'run_at': (datetime.now() + timedelta(hours=1)).isoformat()},
                aisop=[{'flow': {'Start': 'first', 'End': 'last'}}],
                task={'id': 'one', 'message': 'opaque', 'graph': {'Start': 'first', 'End': 'last'}},
                from_agent='Sender', to_agent='Receiver')
    with closing(sqlite3.connect(store._db_path)) as connection:
        connection.execute("CREATE TRIGGER reject_final BEFORE INSERT ON schedules WHEN NEW.run_count>0 "
                           "BEGIN SELECT RAISE(ABORT,'synthetic terminal failure'); END")
        connection.commit()
    with pytest.raises(sqlite3.IntegrityError):
        await service.fire_now('one')
    assert service.get('one')['persistence_pending'] is True
    row = store.get_entry('one')
    if payload == 'aisop':
        row.aisop = [{'flow': {'End': 'last', 'Start': 'first'}}]
    else:
        row.task = dict(row.task, graph={'End': 'last', 'Start': 'first'})
    store.save_entry(row)
    expected = json.dumps(asdict(row), ensure_ascii=False)
    assert service.restore() == 0
    assert json.dumps(asdict(store.get_entry('one')), ensure_ascii=False) == expected
    assert service.get('one')['persistence_pending'] is True
    assert service.get('one')['last_result'] == 'known result'
