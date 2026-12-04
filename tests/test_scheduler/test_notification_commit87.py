"""Observer scheduling errors must not split a committed timer definition."""
from __future__ import annotations

import asyncio
import sqlite3
from contextlib import contextmanager
from contextlib import closing
from datetime import datetime, timedelta

import pytest

from soulbot.bus.event_bus import EventBus
from soulbot.bus.events import BusEvent
from soulbot.events import Content, Event, Part
from soulbot.scheduler.cron import CronScheduler
from soulbot.scheduler.schedule_service import ScheduleService
from soulbot.scheduler.sqlite_store import SqliteScheduleStore
from soulbot.scheduler.triggers import OnceTrigger


async def until(predicate):
    async def wait():
        while not predicate():
            await asyncio.sleep(.005)
    await asyncio.wait_for(wait(), 5)


@contextmanager
def reject_publications(*event_types, error_type=RuntimeError):
    loop = asyncio.get_running_loop()
    previous = loop.get_task_factory()
    captured = []

    def factory(owner, coroutine, context=None):
        frame = getattr(coroutine, 'cr_frame', None)
        event = frame.f_locals.get('event') if frame is not None else None
        if getattr(event, 'type', None) in event_types:
            captured.append((event.type, coroutine))
            raise error_type('synthetic private notification detail')
        if previous is not None:
            return previous(owner, coroutine, context=context)
        return asyncio.Task(coroutine, loop=owner, context=context)

    loop.set_task_factory(factory)
    try:
        yield captured
    finally:
        loop.set_task_factory(previous)


def add_future(service):
    return service.add(trigger={'type': 'once', 'run_at': (datetime.now() + timedelta(hours=1)).isoformat()},
                       task={'id': 'one', 'message': 'original future Once'},
                       from_agent='Sender', to_agent='Receiver')


@pytest.mark.parametrize('mode', ['healthy_no_modify', 'healthy_modify',
                                 'rejected_notification', 'invalid_modify'])
async def test_original86_four_controls_keep_committed_definition(tmp_path, mode):
    calls = []

    async def receiver(*_args):
        calls.append(1)
        yield Event(author='Receiver', content=Content(parts=[Part(text='known final')]))

    bus = EventBus()
    cron = CronScheduler(bus=bus)
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    service = ScheduleService(cron, bus=bus, store=store, runner_factory=receiver)
    add_future(service)
    await cron.start()
    try:
        await until(lambda: cron.get_job('sched:one').next_run is not None)
        old = cron.get_job('sched:one')
        with reject_publications(*(['cron.job.registered'] if mode == 'rejected_notification' else [])) as rejected:
            if mode == 'invalid_modify':
                with pytest.raises(ValueError):
                    service.modify('one', {'type': 'once', 'delay': -1})
            elif mode != 'healthy_no_modify':
                assert service.modify('one', {'type': 'once', 'delay': 0})['status'] == 'active'
            if mode == 'rejected_notification':
                assert len(rejected) == 1 and rejected[0][1].cr_frame is None
        timer = cron.get_job('sched:one')
        if mode in ('healthy_modify', 'rejected_notification'):
            assert service.get('one')['trigger_config'] == store.get_entry('one').trigger_config == {'type': 'once', 'delay': 0}
            assert timer is not old and timer.trigger.delay == 0
        else:
            assert timer is old and timer.trigger.run_at is not None
        assert service.restore() == 1 and cron.get_job('sched:one') is timer
        await asyncio.sleep(.6)
        if mode in ('healthy_modify', 'rejected_notification'):
            await until(lambda: store.get_entry('one').status == 'completed')
            assert calls == [1] and store.get_entry('one').run_count == 1
        else:
            assert calls == [] and store.get_entry('one').run_count == 0
    finally:
        await cron.stop()


@pytest.mark.parametrize('worker', [False, True])
@pytest.mark.parametrize('action,event_type', [
    ('add', 'cron.job.registered'), ('modify', 'cron.job.registered'),
    ('cancel', 'cron.job.removed'), ('pause', 'cron.job.paused'), ('resume', 'cron.job.resumed'),
    ('add', 'schedule.created'), ('cancel', 'schedule.cancelled'),
])
async def test_observer_rejection_keeps_crud_ack_and_three_layer_state(tmp_path, caplog, worker, action, event_type):
    bus = EventBus()
    bus.bind_current_loop()
    cron = CronScheduler(bus=bus)
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    service = ScheduleService(cron, bus=bus, store=store)
    if action != 'add':
        add_future(service)
    if action == 'resume':
        service.pause('one')
    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()
    loop_errors = []
    # Worker submission retains the EventBus's existing Future/error contract;
    # observe its public loop error callback instead of changing that product.
    def observe_loop_error(owner, context):
        loop_errors.append(context.get('exception'))
        if previous_handler is not None:
            previous_handler(owner, context)
        else:
            owner.default_exception_handler(context)

    loop.set_exception_handler(observe_loop_error)

    def operation():
        if action == 'add':
            return add_future(service)
        if action == 'modify':
            return service.modify('one', {'type': 'once', 'run_at': (datetime.now() + timedelta(hours=2)).isoformat()})
        return getattr(service, action)('one')

    try:
        with reject_publications(event_type) as rejected:
            ack = await asyncio.to_thread(operation) if worker else operation()
            await asyncio.sleep(.02)
            assert len(rejected) == 1 and rejected[0][1].cr_frame is None
        expected_status = 'completed' if action == 'cancel' else 'paused' if action == 'pause' else 'active'
        assert ack['status'] == service.get('one')['status'] == store.get_entry('one').status == expected_status
        timer = cron.get_job('sched:one')
        if action == 'cancel':
            assert timer is None
        else:
            assert timer.status == expected_status
            assert timer.trigger.run_at.isoformat() == store.get_entry('one').trigger_config['run_at']
        observer_logs = '\n'.join(record.getMessage() for record in caplog.records
                                  if record.name in {'soulbot.scheduler.cron', 'soulbot.scheduler.schedule_service'})
        assert 'synthetic private notification detail' not in observer_logs
        if worker:
            assert len(loop_errors) == 1 and isinstance(loop_errors[0], RuntimeError)
        else:
            assert loop_errors == []
            assert 'observer notification' in caplog.text
    finally:
        loop.set_exception_handler(previous_handler)
        await cron.stop()


@pytest.mark.parametrize('error_type', [RuntimeError, asyncio.CancelledError])
async def test_direct_event_bus_still_propagates_and_closes_publication(error_type):
    bus = EventBus()
    with reject_publications('direct.public', error_type=error_type) as rejected:
        with pytest.raises(error_type):
            bus.publish_background(BusEvent(type='direct.public'))
        assert len(rejected) == 1 and rejected[0][1].cr_frame is None


async def test_cron_notification_does_not_swallow_cancelled_error():
    cron = CronScheduler(bus=EventBus())
    with reject_publications('cron.job.registered', error_type=asyncio.CancelledError) as rejected:
        with pytest.raises(asyncio.CancelledError):
            cron.add_job('direct', lambda: None, OnceTrigger(delay=3600))
        assert len(rejected) == 1 and rejected[0][1].cr_frame is None
    # Cancellation is not a no-side-effect proof; only its propagation is
    # asserted. This test never starts or retries that accepted primitive.
    cron.remove_job('direct')
    await cron.stop()


async def test_real_store_and_timer_validation_errors_still_reject(tmp_path):
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    cron = CronScheduler(bus=EventBus())
    service = ScheduleService(cron, bus=EventBus(), store=store)
    with closing(sqlite3.connect(store._db_path)) as connection:
        connection.execute("CREATE TRIGGER reject_save BEFORE INSERT ON schedules "
                           "BEGIN SELECT RAISE(ABORT,'synthetic actual Store failure'); END")
        connection.commit()
    with reject_publications('cron.job.registered', 'schedule.created') as rejected:
        with pytest.raises(sqlite3.IntegrityError):
            add_future(service)
        assert rejected == [] and cron.get_job('sched:one') is None
        assert store.get_entry('one') is None
        with pytest.raises(ValueError, match='not found'):
            service.get('one')
        with pytest.raises(ValueError):
            cron.add_job('invalid', lambda: None, OnceTrigger(delay=1), timeout=0)
        assert rejected == [] and cron.get_job('invalid') is None
    await cron.stop()


@pytest.mark.parametrize('kind', ['ordinary', 'typed_unknown'])
async def test_real_receiver_failure_retains_its_original_outcome(tmp_path, caplog, kind):
    calls = []

    async def receiver(*_args):
        calls.append(1)
        if kind == 'ordinary':
            raise ValueError('synthetic private execution detail')
        yield Event(author='Receiver', error_code='ACP_OUTCOME_UNKNOWN',
                    error_details={'request_may_have_started': True})

    bus = EventBus()
    cron = CronScheduler(bus=bus)
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    service = ScheduleService(cron, bus=bus, store=store, runner_factory=receiver)
    add_future(service)
    with reject_publications('schedule.failed', 'cron.job.removed') as rejected:
        await service.fire_now('one')
        assert len(rejected) == 2 and all(coro.cr_frame is None for _, coro in rejected)
    expected = 'ValueError' if kind == 'ordinary' else 'ACP_OUTCOME_UNKNOWN; request_may_have_started=true'
    row = store.get_entry('one')
    assert row.status == 'completed' and row.run_count == 1 and row.last_result is None
    assert row.last_error == expected and calls == [1]
    # Finalization emits cron.removed from its SQLite worker, so that callback's
    # public asyncio error policy is outside the two observer log boundaries.
    # Keep that EventBus/loop contract intact, while checking our own logs.
    observer_logs = '\n'.join(record.getMessage() for record in caplog.records
                              if record.name in {'soulbot.scheduler.cron', 'soulbot.scheduler.schedule_service'})
    assert 'synthetic private execution detail' not in observer_logs
    assert 'synthetic private notification detail' not in observer_logs
    assert service.restore() == 0
    await cron.start()
    try:
        await asyncio.sleep(.3)
        assert calls == [1]
    finally:
        await cron.stop()


async def test_final_write_failure_keeps_pending_fence_despite_observer_failure(tmp_path):
    calls = []

    async def receiver(*_args):
        calls.append(1)
        yield Event(author='Receiver', error_code='ACP_OUTCOME_UNKNOWN',
                    error_details={'request_may_have_started': True})

    bus = EventBus()
    cron = CronScheduler(bus=bus)
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    service = ScheduleService(cron, bus=bus, store=store, runner_factory=receiver)
    add_future(service)
    with closing(sqlite3.connect(store._db_path)) as connection:
        for operation in ('INSERT', 'UPDATE'):
            connection.execute(f"CREATE TRIGGER reject_{operation.lower()} BEFORE {operation} ON schedules "
                               "WHEN NEW.run_count>0 BEGIN SELECT RAISE(ABORT,'synthetic final failure'); END")
        connection.commit()
    with reject_publications('schedule.failed', 'cron.job.removed'):
        with pytest.raises(sqlite3.IntegrityError):
            await service.fire_now('one')
    assert service.get('one')['persistence_pending'] is True and store.get_entry('one').status == 'active'
    assert service.get('one')['last_error'] == 'ACP_OUTCOME_UNKNOWN; request_may_have_started=true'
    assert service.restore() == 0 and cron.get_job('sched:one') is None
    assert service.get('one')['persistence_pending'] is True
    with closing(sqlite3.connect(store._db_path)) as connection:
        connection.execute('DROP TRIGGER reject_insert')
        connection.execute('DROP TRIGGER reject_update')
        connection.commit()
    assert service.restore() == 0 and 'persistence_pending' not in service.get('one')
    assert store.get_entry('one').status == 'completed' and store.get_entry('one').run_count == 1
    assert calls == [1]
    await cron.stop()
