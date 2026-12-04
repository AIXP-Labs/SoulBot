"""Preserve completed receiver facts without claiming notification delivery."""
from __future__ import annotations

import asyncio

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


async def run_case(tmp_path, mode, *, heartbeat=False, final_text='known final93', thought=False):
    calls, receiver_closed, notification_closed, delivered, failures = [], [], [], [], []
    entered = asyncio.Event()
    blocked = asyncio.Event()

    async def receiver(*_args):
        calls.append(1)
        try:
            entered.set()
            if mode == 'receiver_timeout':
                await blocked.wait()
            parts = ([Part(text='PRIVATE_THOUGHT93', thought=True)] if thought else [])
            parts.append(Part(text=final_text))
            yield Event(author='Receiver', content=Content(parts=parts))
            if mode == 'typed_failure':
                yield Event(author='Receiver', error_code='ACP_OUTCOME_UNKNOWN',
                            error_message='PRIVATE93', error_details={'request_may_have_started': True})
            elif mode == 'receiver_failure':
                raise RuntimeError('PRIVATE93')
            elif mode == 'receiver_upstream_timeout':
                raise TimeoutError('PRIVATE93')
        finally:
            receiver_closed.append(1)

    async def channel(event):
        delivered.append(dict(event.data))
        try:
            entered.set()
            if mode == 'notification_timeout':
                await blocked.wait()
            elif mode == 'subscriber_failure':
                raise RuntimeError('PRIVATE93')
        finally:
            notification_closed.append(1)

    async def failure(event):
        failures.append(dict(event.data))

    class PublisherFailureBus(EventBus):
        async def publish(self, event):
            if event.type == 'schedule.executed':
                error = TimeoutError if mode == 'publisher_timeout' else RuntimeError
                raise error('PRIVATE93')
            return await super().publish(event)

    bus = PublisherFailureBus() if mode in ('publisher_failure', 'publisher_timeout') else EventBus()
    bus.subscribe('schedule.executed', channel)
    bus.subscribe('schedule.failed', failure)
    cron = CronScheduler(bus=bus)
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    hb = HeartbeatStore(str(tmp_path / 'heartbeat.db')) if heartbeat else None
    service = ScheduleService(cron, bus=bus, runner_factory=receiver, store=store,
                              heartbeat_store=hb, execution_timeout=.2)
    service.add({'type': 'once', 'delay': 0}, task={'id': 'one', 'message': 'synthetic request'},
                from_agent='Sender', to_agent='Receiver', origin_channel='heartbeat' if heartbeat else 'web')
    await cron.start()
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await until(lambda: store.get_entry('one').status == 'completed')
        if mode not in ('healthy', 'subscriber_failure'):
            await until(lambda: len(failures) == 1)
        row = store.get_entry('one')
        assert calls == receiver_closed == [1]
        assert row.run_count == 1
        assert service.get('one')['last_result'] == row.last_result
        assert service.get('one')['last_error'] == row.last_error
        expected_channel = mode in ('healthy', 'notification_timeout', 'subscriber_failure')
        assert notification_closed == ([1] if expected_channel else [])
        assert service.restore() == 0
        cold = ScheduleService(CronScheduler(), store=store, runner_factory=receiver)
        assert cold.restore() == 0 and calls == [1]
        return row, delivered, failures, hb.query() if hb else [], bus.get_dead_letters()
    finally:
        blocked.set()
        await cron.stop()


@pytest.mark.parametrize('mode', ['healthy', 'receiver_timeout', 'notification_timeout'])
async def test_original92_three_controls_preserve_known_receiver_result(tmp_path, mode):
    row, delivered, failures, _, _ = await run_case(tmp_path, mode)
    if mode == 'healthy':
        assert row.last_result == 'known final93' and row.last_error is None
        assert delivered[0]['result'] == 'known final93' and failures == []
    elif mode == 'receiver_timeout':
        assert row.last_result is None
        assert row.last_error == 'Schedule execution timed out after 0.2s'
        assert delivered == []
    else:
        assert row.last_result == delivered[0]['result'] == 'known final93'
        assert row.last_error == 'Schedule notification timed out after 0.2s'
        assert failures[0]['failure_stage'] == 'notification'


@pytest.mark.parametrize('mode,error_name', [('publisher_failure', 'RuntimeError'),
                                          ('publisher_timeout', 'TimeoutError')])
async def test_public_publisher_failure_preserves_final_and_uses_notification_stage(tmp_path, mode, error_name):
    row, delivered, failures, _, _ = await run_case(tmp_path, mode)
    assert row.last_result == 'known final93' and delivered == []
    assert row.last_error == f'Schedule notification failed: {error_name}'
    assert failures[0]['failure_stage'] == 'notification'
    assert 'PRIVATE93' not in row.last_error


async def test_actual_subscriber_failure_keeps_EventBus_dead_letter_policy(tmp_path):
    row, delivered, failures, _, dead_letters = await run_case(tmp_path, 'subscriber_failure')
    assert row.last_result == delivered[0]['result'] == 'known final93'
    assert row.last_error is None and failures == []
    assert len(dead_letters) == 1 and dead_letters[0].event.type == 'schedule.executed'
    assert dead_letters[0].error == 'RuntimeError' and dead_letters[0].event.data == {}


@pytest.mark.parametrize('mode,error', [
    ('typed_failure', 'ACP_OUTCOME_UNKNOWN; request_may_have_started=true'),
    ('receiver_failure', 'RuntimeError'), ('receiver_upstream_timeout', 'TimeoutError')])
async def test_incomplete_or_typed_receiver_does_not_become_notification_failure(tmp_path, mode, error):
    row, delivered, failures, _, _ = await run_case(tmp_path, mode)
    assert row.last_result is None and row.last_error == error
    assert delivered == [] and failures[0]['failure_stage'] == 'receiver'
    assert 'PRIVATE93' not in row.last_error


@pytest.mark.parametrize('phase', ['receiver_before_final', 'receiver_after_final', 'notification'])
async def test_repeated_caller_cancel_drains_and_preserves_existing_unknown_code(tmp_path, phase):
    holding, cleanup_started, release_cleanup = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls, ended, failures = [], [], []

    async def cleanup():
        cleanup_started.set()
        await release_cleanup.wait()

    async def receiver(*_args):
        calls.append(1)
        try:
            if phase != 'receiver_before_final':
                yield Event(author='Receiver', content=Content(parts=[Part(text='known final93')]))
            if phase != 'notification':
                holding.set()
                await asyncio.Event().wait()
        finally:
            if phase != 'notification':
                await cleanup()
            ended.append(1)

    async def channel(_event):
        holding.set()
        try:
            await asyncio.Event().wait()
        finally:
            await cleanup()

    async def failed(event):
        failures.append(dict(event.data))

    bus = EventBus()
    bus.subscribe('schedule.executed', channel)
    bus.subscribe('schedule.failed', failed)
    store, cron = SqliteScheduleStore(str(tmp_path / 'schedule.db')), CronScheduler()
    service = ScheduleService(cron, store=store, bus=bus, runner_factory=receiver, execution_timeout=10)
    service.add({'type': 'once', 'delay': 3600}, task={'id': 'one', 'message': 'fixture'})
    task = asyncio.create_task(service.fire_now('one'))
    try:
        await asyncio.wait_for(holding.wait(), 5)
        task.cancel()
        await asyncio.wait_for(cleanup_started.wait(), 5)
        task.cancel()
        await asyncio.sleep(.01)
        assert not task.done()
        release_cleanup.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)
        await until(lambda: len(failures) == 1)
        row = store.get_entry('one')
        assert calls == ended == [1] and row.run_count == 1 and row.status == 'completed'
        assert row.last_result == (None if phase == 'receiver_before_final' else 'known final93')
        assert row.last_error == 'SCHEDULE_CANCELLED_OUTCOME_UNKNOWN'
        assert failures[0]['failure_stage'] == ('notification' if phase == 'notification' else 'receiver')
        assert service.restore() == 0
    finally:
        release_cleanup.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await cron.stop()


@pytest.mark.parametrize('mode', ['healthy', 'receiver_timeout', 'notification_timeout'])
async def test_heartbeat_history_keeps_known_final_with_real_failed_status(tmp_path, mode):
    row, _, failures, records, _ = await run_case(tmp_path, mode, heartbeat=True)
    assert len(records) == 1 and records[0]['duration_ms'] >= 0
    history = records[0]
    assert history['result'] == (row.last_result or '')
    assert history['error'] == (row.last_error or '')
    assert history['status'] == ('completed' if mode == 'healthy' else 'failed')
    if mode == 'notification_timeout':
        assert row.last_result == 'known final93' and failures[0]['failure_stage'] == 'notification'
    elif mode == 'receiver_timeout':
        assert row.last_result is None and failures[0]['failure_stage'] == 'receiver'


async def test_notification_failure_retains_bounded_message_without_thought(tmp_path):
    row, _, failures, _, _ = await run_case(tmp_path, 'publisher_failure', final_text='x' * 2500, thought=True)
    assert row.last_result == 'x' * 2000
    assert row.last_error == 'Schedule notification failed: RuntimeError'
    assert failures[0]['failure_stage'] == 'notification'
    assert 'PRIVATE_THOUGHT93' not in row.last_result
