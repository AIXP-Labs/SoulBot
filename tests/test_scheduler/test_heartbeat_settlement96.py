"""Heartbeat history and Once finalization share one cancellation owner."""
from __future__ import annotations

import asyncio
import sqlite3
import threading
from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timedelta

import pytest

from soulbot.bus.event_bus import EventBus
from soulbot.events import Content, Event, Part
from soulbot.scheduler.cron import CronScheduler
from soulbot.scheduler.heartbeat_store import HeartbeatStore
from soulbot.scheduler.schedule_service import ScheduleService
from soulbot.scheduler.sqlite_store import SqliteScheduleStore


async def until(predicate):
    async def wait():
        while not predicate():
            await asyncio.sleep(.005)
    await asyncio.wait_for(wait(), 5)


@pytest.mark.parametrize('mode', ['healthy', 'receiver_cancel', 'before_commit', 'after_commit'])
async def test_original95_early_once_waits_for_history_and_settlement(tmp_path, mode):
    started, committed, release_ack, worker_done = (threading.Event() for _ in range(4))
    receiver_entered = asyncio.Event()
    calls, receiver_closed = [], []

    class GatedHistory(HeartbeatStore):
        def record(self, *args, **kwargs):
            started.set()
            try:
                result = super().record(*args, **kwargs)
                committed.set()
                if mode == 'after_commit':
                    assert release_ack.wait(5)
                return result
            finally:
                worker_done.set()

    async def receiver(*_args):
        calls.append(1)
        receiver_entered.set()
        try:
            if mode == 'receiver_cancel':
                await asyncio.Event().wait()
            yield Event(author='Receiver', content=Content(parts=[Part(text='known heartbeat96')]))
        finally:
            receiver_closed.append(1)

    history = GatedHistory(str(tmp_path / 'heartbeat.db'))
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    cron, cold_cron = CronScheduler(), CronScheduler()
    service = ScheduleService(cron, store=store, heartbeat_store=history, runner_factory=receiver)
    deadline = datetime.now() + timedelta(seconds=1)
    service.add({'type': 'once', 'run_at': deadline.isoformat()},
                task={'id': 'one', 'message': 'synthetic heartbeat'}, origin_channel='heartbeat',
                from_agent='Receiver', to_agent='Receiver')
    writer = None
    if mode == 'before_commit':
        writer = sqlite3.connect(tmp_path / 'heartbeat.db', timeout=5)
        writer.execute('BEGIN IMMEDIATE')
    task = asyncio.create_task(service.fire_now('one'))
    try:
        await asyncio.wait_for(receiver_entered.wait(), 5)
        if mode in ('before_commit', 'after_commit'):
            gate = started if mode == 'before_commit' else committed
            assert await asyncio.to_thread(gate.wait, 5)
            assert history.count() == (0 if mode == 'before_commit' else 1)
            task.cancel()
            await asyncio.sleep(.02)
            task.cancel()
            await asyncio.sleep(.02)
            assert not worker_done.is_set()
            assert not task.done(), 'caller cancellation must still own the blocked history/finalizer tail'
            assert service.restore() == 0 and calls == receiver_closed == [1]
            if writer is not None:
                writer.rollback()
                writer.close()
                writer = None
            release_ack.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 5)
            assert worker_done.is_set()
        elif mode == 'receiver_cancel':
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 5)
            assert not started.is_set()
        else:
            await asyncio.wait_for(task, 5)
        row = store.get_entry('one')
        assert row.status == 'completed' and row.run_count == 1 and row.last_run is not None
        assert row.last_result == (None if mode == 'receiver_cancel' else 'known heartbeat96')
        assert row.last_error == ('SCHEDULE_CANCELLED_OUTCOME_UNKNOWN' if mode == 'receiver_cancel' else None)
        assert history.count() == (0 if mode == 'receiver_cancel' else 1)
        assert cron.get_job('sched:one') is None and service.restore() == 0
        cold = ScheduleService(cold_cron, store=store, runner_factory=receiver)
        assert cold.restore() == 0
        await cron.start()
        await cold_cron.start()
        await asyncio.sleep(max(0, deadline.timestamp() - datetime.now().timestamp()) + .05)
        assert calls == receiver_closed == [1]
    finally:
        if writer is not None:
            writer.rollback()
            writer.close()
        release_ack.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await cron.stop()
        await cold_cron.stop()
        if started.is_set():
            assert await asyncio.to_thread(worker_done.wait, 5)


async def test_original95_natural_once_bounded_stop_retains_owner_until_history_settles(tmp_path):
    started, finished = threading.Event(), threading.Event()
    calls = []

    class ObservedHistory(HeartbeatStore):
        def record(self, *args, **kwargs):
            started.set()
            try:
                return super().record(*args, **kwargs)
            finally:
                finished.set()

    async def receiver(*_args):
        calls.append(1)
        yield Event(author='Receiver', content=Content(parts=[Part(text='natural known final96')]))

    history = ObservedHistory(str(tmp_path / 'heartbeat.db'))
    store, cron = SqliteScheduleStore(str(tmp_path / 'schedule.db')), CronScheduler(shutdown_timeout=.03)
    service = ScheduleService(cron, store=store, heartbeat_store=history, runner_factory=receiver)
    service.add({'type': 'once', 'run_at': (datetime.now() + timedelta(seconds=.1)).isoformat()},
                task={'id': 'one', 'message': 'synthetic heartbeat'}, origin_channel='heartbeat')
    writer = sqlite3.connect(tmp_path / 'heartbeat.db', timeout=5)
    try:
        writer.execute('BEGIN IMMEDIATE')
        await cron.start()
        assert await asyncio.to_thread(started.wait, 5)
        await asyncio.wait_for(cron.stop(), 5)
        assert not finished.is_set() and calls == [1]
        assert cron.get_stats()['detached_async_jobs'] == 1
        writer.rollback()
        writer.close()
        writer = None
        await until(lambda: cron.get_stats()['detached_async_jobs'] == 0)
        row = store.get_entry('one')
        assert finished.is_set() and row.status == 'completed' and row.run_count == 1
        assert row.last_result == 'natural known final96' and row.last_error is None
        assert service.restore() == 0
        cold = ScheduleService(CronScheduler(), store=store, runner_factory=receiver)
        assert cold.restore() == 0
        await cron.start()
        await asyncio.sleep(.05)
        assert calls == [1]
    finally:
        if writer is not None:
            writer.rollback()
            writer.close()
        await cron.stop()
        if started.is_set():
            assert await asyncio.to_thread(finished.wait, 5)


@pytest.mark.parametrize('phase', ['before_commit', 'after_commit'])
@pytest.mark.parametrize('cancel', [False, True])
async def test_history_write_failure_still_finalizes_known_once(tmp_path, phase, cancel):
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    calls = []

    class FailingHistory(HeartbeatStore):
        def record(self, *args, **kwargs):
            try:
                if phase == 'before_commit':
                    entered.set()
                    assert release.wait(5)
                    return super().record(*args, **kwargs)
                super().record(*args, **kwargs)
                entered.set()
                assert release.wait(5)
                raise RuntimeError('PRIVATE_HISTORY96')
            finally:
                finished.set()

    async def receiver(*_args):
        calls.append(1)
        yield Event(author='Receiver', content=Content(parts=[Part(text='known failure-path final96')]))

    history = FailingHistory(str(tmp_path / 'heartbeat.db'))
    if phase == 'before_commit':
        with closing(sqlite3.connect(tmp_path / 'heartbeat.db')) as connection:
            connection.execute("CREATE TRIGGER reject_history BEFORE INSERT ON heartbeat_history "
                               "BEGIN SELECT RAISE(ABORT,'PRIVATE_HISTORY96'); END")
            connection.commit()
    store, cron = SqliteScheduleStore(str(tmp_path / 'schedule.db')), CronScheduler()
    service = ScheduleService(cron, store=store, heartbeat_store=history, runner_factory=receiver)
    service.add({'type': 'once', 'delay': 3600}, task={'id': 'one', 'message': 'synthetic'},
                origin_channel='heartbeat')
    task = asyncio.create_task(service.fire_now('one'))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        if cancel:
            task.cancel()
            await asyncio.sleep(.01)
            task.cancel()
            assert not task.done()
        release.set()
        if cancel:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 5)
        else:
            await asyncio.wait_for(task, 5)
        row = store.get_entry('one')
        error = 'IntegrityError' if phase == 'before_commit' else 'RuntimeError'
        assert row.last_error == f'Heartbeat history persistence failed: {error}'
        assert 'PRIVATE_HISTORY96' not in row.last_error
        assert row.last_result == 'known failure-path final96' and row.status == 'completed'
        assert row.run_count == 1 and calls == [1] and finished.is_set()
        assert history.count() == (0 if phase == 'before_commit' else 1)
        assert cron.get_job('sched:one') is None and service.restore() == 0
        assert ScheduleService(CronScheduler(), store=store).restore() == 0
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await cron.stop()
        assert await asyncio.to_thread(finished.wait, 5)


@pytest.mark.parametrize('cancel', [False, True])
async def test_terminal_SQL_failure_keeps_exact_pending_fence_and_cancel_priority(tmp_path, cancel):
    committed, release, done = threading.Event(), threading.Event(), threading.Event()
    calls = []

    class GatedHistory(HeartbeatStore):
        def record(self, *args, **kwargs):
            try:
                result = super().record(*args, **kwargs)
                committed.set()
                assert release.wait(5)
                return result
            finally:
                done.set()

    async def receiver(*_args):
        calls.append(1)
        yield Event(author='Receiver', content=Content(parts=[Part(text='pending known final96')]))

    history = GatedHistory(str(tmp_path / 'heartbeat.db'))
    store, cron = SqliteScheduleStore(str(tmp_path / 'schedule.db')), CronScheduler()
    service = ScheduleService(cron, store=store, heartbeat_store=history, runner_factory=receiver)
    service.add({'type': 'once', 'run_at': (datetime.now() + timedelta(hours=1)).isoformat()},
                task={'id': 'one', 'message': 'synthetic'}, origin_channel='heartbeat')
    with closing(sqlite3.connect(tmp_path / 'schedule.db')) as connection:
        for operation in ('INSERT', 'UPDATE'):
            connection.execute(f"CREATE TRIGGER reject_terminal_{operation} BEFORE {operation} ON schedules "
                               "WHEN NEW.run_count>0 BEGIN SELECT RAISE(ABORT,'PRIVATE_TERMINAL96'); END")
        connection.commit()
    task = asyncio.create_task(service.fire_now('one'))
    try:
        assert await asyncio.to_thread(committed.wait, 5)
        if cancel:
            task.cancel()
            await asyncio.sleep(.01)
            task.cancel()
            assert not task.done()
        release.set()
        expected = asyncio.CancelledError if cancel else sqlite3.IntegrityError
        with pytest.raises(expected) as caught:
            await asyncio.wait_for(task, 5)
        if cancel:
            assert isinstance(caught.value.__cause__, sqlite3.IntegrityError)
        assert done.is_set() and history.count() == 1 and calls == [1]
        view = service.get('one')
        assert view['status'] == 'completed' and view['persistence_pending'] is True
        assert view['last_result'] == 'pending known final96' and view['last_error'] is None
        assert service.list()['entries'][0]['persistence_pending'] is True
        assert store.get_entry('one').status == 'active' and store.get_entry('one').run_count == 0
        assert cron.get_job('sched:one') is None
        assert service.restore() == 0 and service.get('one')['persistence_pending'] is True
        await cron.start()
        await asyncio.sleep(.03)
        assert calls == [1]
        with closing(sqlite3.connect(tmp_path / 'schedule.db')) as connection:
            for operation in ('INSERT', 'UPDATE'):
                connection.execute(f'DROP TRIGGER reject_terminal_{operation}')
            connection.commit()
        assert service.restore() == 0
        assert 'persistence_pending' not in service.get('one')
        assert store.get_entry('one').last_result == 'pending known final96'
        assert store.get_entry('one').status == 'completed' and calls == [1]
        assert ScheduleService(CronScheduler(), store=store).restore() == 0
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await cron.stop()


@pytest.mark.parametrize('action', ['same_definition', 'modify', 'cancel', 'replace'])
async def test_due_timer_or_new_definition_cannot_cross_old_tail_owner(tmp_path, action):
    committed, release = threading.Event(), threading.Event()
    deferred = asyncio.Event()
    calls = []

    class FirstGatedHistory(HeartbeatStore):
        def record(self, *args, **kwargs):
            result = super().record(*args, **kwargs)
            if len(calls) == 1:
                committed.set()
                assert release.wait(5)
            return result

    async def receiver(_name, message, _context):
        calls.append(message)
        yield Event(author='Receiver', content=Content(parts=[Part(text=message + ' final')]))

    async def observe(event):
        if event.data['job_id'] == 'sched:one':
            deferred.set()

    bus = EventBus()
    bus.subscribe('cron.job.deferred', observe)
    history = FirstGatedHistory(str(tmp_path / 'heartbeat.db'))
    store, cron = SqliteScheduleStore(str(tmp_path / 'schedule.db')), CronScheduler(bus=bus)
    service = ScheduleService(cron, store=store, heartbeat_store=history, runner_factory=receiver)
    service.add({'type': 'once', 'run_at': (datetime.now() + timedelta(seconds=.2)).isoformat()},
                task={'id': 'one', 'message': 'old'}, origin_channel='heartbeat')
    old = asyncio.create_task(service.fire_now('one'))
    try:
        assert await asyncio.to_thread(committed.wait, 5)
        if action == 'modify':
            service.modify('one', {'type': 'once', 'delay': 0})
        elif action in ('cancel', 'replace'):
            service.cancel('one')
            if action == 'replace':
                service.add({'type': 'once', 'delay': 0}, task={'id': 'one', 'message': 'new'},
                            origin_channel='heartbeat')
        at_ack = asdict(store.get_entry('one'))
        old.cancel()
        await asyncio.sleep(.01)
        old.cancel()
        await cron.start()
        if action != 'cancel':
            await asyncio.wait_for(deferred.wait(), 5)
            assert not cron.get_job('sched:one').trigger.fired
        assert calls == ['old'] and not old.done()
        assert asdict(store.get_entry('one')) == at_ack
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(old, 5)
        if action in ('modify', 'replace'):
            await until(lambda: store.get_entry('one').status == 'completed')
            assert calls == ['old', 'new' if action == 'replace' else 'old']
            assert store.get_entry('one').last_result == calls[-1] + ' final'
            assert store.get_entry('one').last_error is None
        elif action == 'cancel':
            assert asdict(store.get_entry('one')) == at_ack and calls == ['old']
        else:
            assert store.get_entry('one').last_result == 'old final' and calls == ['old']
        assert 'persistence_pending' not in service.get('one')
        assert service.restore() == 0
    finally:
        release.set()
        if not old.done():
            old.cancel()
        await asyncio.gather(old, return_exceptions=True)
        await cron.stop()


@pytest.mark.parametrize('origin', ['web', 'heartbeat'])
async def test_no_heartbeat_store_keeps_normal_terminal_contract(tmp_path, origin):
    calls = []

    async def receiver(*_args):
        calls.append(1)
        yield Event(author='Receiver', content=Content(parts=[Part(text='normal final96')]))

    store, cron = SqliteScheduleStore(str(tmp_path / 'schedule.db')), CronScheduler()
    service = ScheduleService(cron, store=store, runner_factory=receiver)
    service.add({'type': 'once', 'delay': 3600}, task={'id': 'one', 'message': 'synthetic'},
                origin_channel=origin)
    await service.fire_now('one')
    row = store.get_entry('one')
    assert row.status == 'completed' and row.run_count == 1
    assert row.last_result == 'normal final96' and row.last_error is None and calls == [1]
    assert cron.get_job('sched:one') is None and service.restore() == 0


async def test_history_error_does_not_replace_prior_typed_unknown(tmp_path):
    history = HeartbeatStore(str(tmp_path / 'heartbeat.db'))
    with closing(sqlite3.connect(tmp_path / 'heartbeat.db')) as connection:
        connection.execute("CREATE TRIGGER reject_history BEFORE INSERT ON heartbeat_history "
                           "BEGIN SELECT RAISE(ABORT,'PRIVATE_HISTORY96'); END")
        connection.commit()

    async def receiver(*_args):
        yield Event(author='Receiver', content=Content(parts=[Part(text='child final')]))
        yield Event(author='Receiver', error_code='ACP_OUTCOME_UNKNOWN', error_message='PRIVATE96',
                    error_details={'request_may_have_started': True})

    store, cron = SqliteScheduleStore(str(tmp_path / 'schedule.db')), CronScheduler()
    service = ScheduleService(cron, store=store, runner_factory=receiver, heartbeat_store=history)
    service.add({'type': 'once', 'delay': 3600}, task={'id': 'one', 'message': 'synthetic'},
                origin_channel='heartbeat')
    await service.fire_now('one')
    row = store.get_entry('one')
    assert row.last_error == 'ACP_OUTCOME_UNKNOWN; request_may_have_started=true'
    assert row.last_result is None and history.count() == 0
    assert row.status == 'completed' and row.run_count == 1


async def test_cancel_during_terminal_COMMIT_ack_keeps_known_history_and_result(tmp_path):
    committed, release = threading.Event(), threading.Event()

    class GatedTerminalStore(SqliteScheduleStore):
        def save_entry(self, entry):
            result = super().save_entry(entry)
            if entry.run_count:
                committed.set()
                assert release.wait(5)
            return result

    async def receiver(*_args):
        yield Event(author='Receiver', content=Content(parts=[Part(text='known commit final96')]))

    history = HeartbeatStore(str(tmp_path / 'heartbeat.db'))
    store, cron = GatedTerminalStore(str(tmp_path / 'schedule.db')), CronScheduler()
    service = ScheduleService(cron, store=store, runner_factory=receiver, heartbeat_store=history)
    service.add({'type': 'once', 'delay': 3600}, task={'id': 'one', 'message': 'synthetic'},
                origin_channel='heartbeat')
    task = asyncio.create_task(service.fire_now('one'))
    try:
        assert await asyncio.to_thread(committed.wait, 5)
        assert store.get_entry('one').status == 'completed' and history.count() == 1
        task.cancel()
        await asyncio.sleep(.01)
        task.cancel()
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)
        row = store.get_entry('one')
        assert row.last_result == 'known commit final96' and row.last_error is None
        assert row.run_count == 1 and history.count() == 1
        assert 'persistence_pending' not in service.get('one')
        assert cron.get_job('sched:one') is None and service.restore() == 0
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
