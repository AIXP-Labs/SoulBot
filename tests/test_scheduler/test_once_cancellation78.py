"""An admitted Once interruption is not a new retry instruction."""
from __future__ import annotations

import asyncio
from contextlib import closing
from datetime import datetime, timedelta
import sqlite3
import threading

import pytest

from soulbot.events import Content, Event, Part
from soulbot.scheduler.cron import CronScheduler
from soulbot.scheduler.schedule_service import ScheduleService
from soulbot.scheduler.sqlite_store import SqliteScheduleStore
from soulbot.scheduler import cron as cron_module
from soulbot.scheduler.triggers import OnceTrigger


async def until(predicate):
    async def wait():
        while not predicate():
            await asyncio.sleep(.005)
    await asyncio.wait_for(wait(), 5)


def effect_count(path):
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute('SELECT COUNT(*) FROM effects').fetchone()[0]


@pytest.mark.parametrize('kind', ['completed', 'explicit_cancel', 'interrupted'])
async def test_original_public_once_restart_controls(tmp_path, kind):
    path = tmp_path / 'effects.db'
    with closing(sqlite3.connect(path)) as connection:
        connection.execute('CREATE TABLE effects (id INTEGER PRIMARY KEY)')
        connection.commit()
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def receiver(_name, _message, context):
        calls.append(context['entry_id'])
        with closing(sqlite3.connect(path)) as connection:
            connection.execute('INSERT INTO effects DEFAULT VALUES')
            connection.commit()
        if len(calls) == 1:
            started.set()
            await release.wait()
        yield Event(author='Receiver', content=Content(parts=[Part(text='synthetic final')]))

    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    cron = CronScheduler(shutdown_timeout=.1)
    service = ScheduleService(cron, store=store, runner_factory=receiver)
    service.add(trigger={'type': 'once', 'run_at': (datetime.now() + timedelta(seconds=.05)).isoformat()},
                task={'id': 'one', 'message': 'fixture'}, from_agent='Sender', to_agent='Receiver')
    await cron.start()
    try:
        await asyncio.wait_for(started.wait(), 5)
        if kind == 'completed':
            release.set()
            await until(lambda: store.get_entry('one').status == 'completed')
        elif kind == 'explicit_cancel':
            assert service.cancel('one')['status'] == 'completed'
        await cron.stop()
        await cron.start()
        await asyncio.sleep(.6)  # two unmodified real Cron ticks
        assert calls == ['one'] and effect_count(path) == 1
        row = store.get_entry('one')
        assert row.status == 'completed' and row.run_count == 1
        if kind == 'interrupted':
            assert row.last_result is None and row.last_error == 'SCHEDULE_CANCELLED_OUTCOME_UNKNOWN'
        elif kind == 'completed':
            assert row.last_result == 'synthetic final' and row.last_error is None
    finally:
        release.set()
        await cron.stop()


@pytest.fixture
def fast_ticks(monkeypatch):
    monkeypatch.setattr(cron_module, 'SCHEDULER_TICK_SECONDS', .005)


def service_fixture(tmp_path, receiver, trigger=None, **kwargs):
    store = SqliteScheduleStore(str(tmp_path / 'schedules.db'))
    cron = CronScheduler(shutdown_timeout=.03)
    service = ScheduleService(cron, store=store, runner_factory=receiver, **kwargs)
    service.add(trigger=trigger or {'type': 'once', 'delay': 0},
                task={'id': 'one', 'message': 'fixture'}, from_agent='Sender', to_agent='Receiver')
    return store, cron, service


@pytest.mark.parametrize('cancel_stop', [False, True])
async def test_retiring_receiver_finishes_before_cancelled_once_is_consumed(tmp_path, fast_ticks, cancel_stop):
    started, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = []

    async def receiver(*_args):
        calls.append(1)
        started.set()
        try:
            await asyncio.Event().wait()
            yield Event(author='Receiver')
        finally:
            cleaning.set()
            await release.wait()

    store, cron, service = service_fixture(tmp_path, receiver)
    await cron.start()
    stop = None
    try:
        await asyncio.wait_for(started.wait(), 5)
        old = cron._job_tasks['sched:one']
        stop = asyncio.create_task(cron.stop())
        await asyncio.wait_for(cleaning.wait(), 5)
        if cancel_stop:
            stop.cancel()
            await asyncio.sleep(0)
            stop.cancel()
            with pytest.raises(asyncio.CancelledError):
                await stop
        else:
            await stop
        assert not old.done() and cron.get_stats()['detached_async_jobs'] == 1
        await cron.start()
        await asyncio.sleep(.03)
        assert calls == [1] and not old.done()
        release.set()
        await asyncio.gather(old, return_exceptions=True)
        await until(lambda: not cron._detached_async_tasks)
        await asyncio.sleep(.02)
        assert calls == [1] and store.get_entry('one').last_error == 'SCHEDULE_CANCELLED_OUTCOME_UNKNOWN'
        assert old.cancelled() and not service._entry_locks
    finally:
        release.set()
        if stop:
            await asyncio.gather(stop, return_exceptions=True)
        await cron.stop()


async def test_cancel_before_receiver_keeps_once_eligible_without_unknown(tmp_path, fast_ticks):
    preflight_started, release_preflight = threading.Event(), threading.Event()
    calls = []

    def preflight(_entry):
        preflight_started.set()
        assert release_preflight.wait(5)
        return None

    async def receiver(*_args):
        calls.append(1)
        yield Event(author='Receiver', content=Content(parts=[Part(text='normal heartbeat fixture')]))

    store = SqliteScheduleStore(str(tmp_path / 'schedules.db'))
    cron = CronScheduler()
    service = ScheduleService(cron, store=store, runner_factory=receiver, heartbeat_preflight=preflight)
    service.add(trigger={'type': 'once', 'delay': 0}, task={'id': 'one', 'message': 'fixture'},
                from_agent='Sender', to_agent='Receiver', origin_channel='heartbeat')
    await cron.start()
    try:
        assert await asyncio.to_thread(preflight_started.wait, 5)
        await cron.stop()
        row, timer = store.get_entry('one'), cron.get_job('sched:one')
        assert calls == [] and row.status == 'active' and row.run_count == 0 and row.last_error is None
        assert timer.status == 'active' and timer.trigger.fired is False
        release_preflight.set()
        await cron.start()
        await until(lambda: store.get_entry('one').status == 'completed')
        assert calls == [1] and store.get_entry('one').run_count == 1
    finally:
        release_preflight.set()
        await cron.stop()


async def test_wrapper_cancel_before_callback_does_not_leave_running_guard(tmp_path, fast_ticks, monkeypatch):
    gate = asyncio.Event()
    calls = []

    async def receiver(*_args):
        calls.append(1)
        yield Event(author='Receiver', content=Content(parts=[Part(text='fixture')]))

    store, cron, _service = service_fixture(tmp_path, receiver)
    original = cron._execute_job

    async def not_entered(job):
        gate.set()
        await asyncio.Event().wait()
        return await original(job)

    monkeypatch.setattr(cron, '_execute_job', not_entered)
    await cron.start()
    try:
        await asyncio.wait_for(gate.wait(), 5)
        await cron.stop()
        assert calls == [] and not cron.get_job('sched:one').is_running
        assert not cron.get_job('sched:one').trigger.fired
        monkeypatch.setattr(cron, '_execute_job', original)
        await cron.start()
        await until(lambda: store.get_entry('one').status == 'completed')
        assert calls == [1]
    finally:
        await cron.stop()


@pytest.mark.parametrize('trigger', [{'type': 'interval', 'seconds': 60}, {'type': 'cron', 'minute': None}])
async def test_periodic_cancel_preserves_future_trigger_instead_of_tick_retry(tmp_path, fast_ticks, trigger):
    started = asyncio.Event()
    calls = []

    async def receiver(*_args):
        calls.append(1)
        started.set()
        await asyncio.Event().wait()
        yield Event(author='Receiver')

    store, cron, service = service_fixture(tmp_path, receiver, trigger=trigger)
    if trigger['type'] == 'cron':
        # Exercise the real Cron trigger's cancellation/advancement without
        # waiting a minute: explicit public manual execution is a separate
        # control below; a direct owned callback is the primitive boundary.
        job = cron.get_job('sched:one')
        task = asyncio.create_task(cron._execute_job(job))
        cron._job_tasks[job.id] = task
        task.add_done_callback(lambda done: cron._job_task_done(job.id, done, job=job))
    else:
        await cron.start()
    try:
        await asyncio.wait_for(started.wait(), 5)
        owned = cron._job_tasks['sched:one']
        await cron.stop()
        # Bounded stop may return while its owned finalization is retiring.
        # SQLite commit precedes the wrapper's trigger advancement, so observe
        # that exact wrapper's completion rather than an intermediate DB row.
        await until(owned.done)
        timer = cron.get_job('sched:one')
        assert timer.status == 'active' and timer.next_run > datetime.now()
        assert store.get_entry('one').status == 'active' and store.get_entry('one').run_count == 1
        assert store.get_entry('one').last_error == 'SCHEDULE_CANCELLED_OUTCOME_UNKNOWN'
        await cron.start()
        await asyncio.sleep(.03)
        assert calls == [1]
    finally:
        await cron.stop()


async def test_new_definition_after_cancel_is_not_overwritten_by_old_unknown(tmp_path, fast_ticks):
    entered, cleaning, release, replacement = (asyncio.Event() for _ in range(4))
    calls = []

    async def receiver(*_args):
        calls.append(1)
        if len(calls) == 1:
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaning.set()
                await release.wait()
        else:
            replacement.set()
        yield Event(author='Receiver', content=Content(parts=[Part(text='new definition final')]))

    store, cron, service = service_fixture(tmp_path, receiver)
    await cron.start()
    try:
        await asyncio.wait_for(entered.wait(), 5)
        stopping = asyncio.create_task(cron.stop())
        await asyncio.wait_for(cleaning.wait(), 5)
        service.modify('one', {'type': 'once', 'delay': 0})
        await stopping
        await cron.start()
        release.set()
        await asyncio.wait_for(replacement.wait(), 5)
        await until(lambda: store.get_entry('one').status == 'completed')
        row = store.get_entry('one')
        assert calls == [1, 1] and row.last_result == 'new definition final' and row.last_error is None
    finally:
        release.set()
        await cron.stop()


@pytest.mark.parametrize('finish', ['reconcile', 'new_definition'])
async def test_failed_cancel_write_cannot_rearm_old_future_once(tmp_path, fast_ticks, finish):
    started = asyncio.Event()
    calls = []

    async def receiver(*_args):
        calls.append(1)
        if len(calls) == 1:
            started.set()
            await asyncio.Event().wait()
        yield Event(author='Receiver', content=Content(parts=[Part(text='new request final')]))

    store, cron, service = service_fixture(tmp_path, receiver,
        trigger={'type': 'once', 'run_at': (datetime.now() + timedelta(hours=1)).isoformat()})
    manual = asyncio.create_task(service.fire_now('one'))
    try:
        await asyncio.wait_for(started.wait(), 5)
        with closing(sqlite3.connect(store._db_path)) as connection:
            connection.execute("CREATE TRIGGER reject_cancel BEFORE INSERT ON schedules WHEN NEW.run_count>0 "
                               "BEGIN SELECT RAISE(ABORT,'synthetic cancel write failure'); END")
            connection.execute("CREATE TRIGGER reject_cancel_update BEFORE UPDATE ON schedules WHEN NEW.run_count>0 "
                               "BEGIN SELECT RAISE(ABORT,'synthetic cancel write failure'); END")
            connection.commit()
        manual.cancel()
        with pytest.raises(asyncio.CancelledError):
            await manual
        assert service.get('one')['persistence_pending'] is True
        assert service.list()['entries'][0]['persistence_pending'] is True
        assert store.get_entry('one').status == 'active'
        assert service.restore() == 0 and cron.get_job('sched:one') is None
        await cron.start()
        await asyncio.sleep(.03)
        assert calls == [1]
        with closing(sqlite3.connect(store._db_path)) as connection:
            connection.execute('DROP TRIGGER reject_cancel')
            connection.execute('DROP TRIGGER reject_cancel_update')
            connection.commit()
        if finish == 'reconcile':
            assert service.restore() == 0
            assert 'persistence_pending' not in service.get('one')
            assert store.get_entry('one').status == 'completed'
            assert store.get_entry('one').last_error == 'SCHEDULE_CANCELLED_OUTCOME_UNKNOWN'
        else:
            service.add(trigger={'type': 'once', 'delay': 0}, task={'id': 'one', 'message': 'explicit new intent'},
                        from_agent='Sender', to_agent='Receiver')
            assert 'persistence_pending' not in service.get('one')
            await until(lambda: store.get_entry('one').status == 'completed')
            assert calls == [1, 1] and store.get_entry('one').last_error is None
        assert not service._pending_once_settlements
    finally:
        manual.cancel()
        await asyncio.gather(manual, return_exceptions=True)
        await cron.stop()


async def test_cancel_during_successful_finalization_preserves_known_result(tmp_path, fast_ticks, monkeypatch):
    writer, release = threading.Event(), threading.Event()
    receiver_started, allow_final = asyncio.Event(), asyncio.Event()
    calls = []

    async def receiver(*_args):
        calls.append(1)
        receiver_started.set()
        await allow_final.wait()
        yield Event(author='Receiver', content=Content(parts=[Part(text='known completed final')]))

    store, cron, service = service_fixture(tmp_path, receiver)
    original = store.save_entry

    def observe(entry):
        if entry.run_count:
            writer.set()
            assert release.wait(5)
        return original(entry)

    monkeypatch.setattr(store, 'save_entry', observe)
    await cron.start()
    try:
        await asyncio.wait_for(receiver_started.wait(), 5)
        old = cron._job_tasks['sched:one']
        allow_final.set()
        assert await asyncio.to_thread(writer.wait, 5)
        old.cancel()
        await asyncio.sleep(0)
        old.cancel()
        assert not old.done()
        release.set()
        await asyncio.gather(old, return_exceptions=True)
        row = store.get_entry('one')
        assert old.cancelled() and row.last_result == 'known completed final' and row.last_error is None
        assert not service._pending_once_settlements
        await cron.stop()
        await cron.start()
        await asyncio.sleep(.02)
        assert calls == [1]
    finally:
        allow_final.set()
        release.set()
        await cron.stop()


@pytest.mark.parametrize('kind', ['typed', 'final'])
async def test_cancel_preserves_already_observed_error_or_final_text(tmp_path, fast_ticks, kind):
    holding = asyncio.Event()
    calls = []

    async def receiver(*_args):
        calls.append(1)
        if kind == 'typed':
            yield Event(author='Receiver', error_code='ACP_OUTCOME_UNKNOWN',
                        error_details={'request_may_have_started': True})
        else:
            yield Event(author='Receiver', content=Content(parts=[Part(text='observed final text')]))
        holding.set()
        await asyncio.Event().wait()

    store, cron, _service = service_fixture(tmp_path, receiver)
    await cron.start()
    try:
        await asyncio.wait_for(holding.wait(), 5)
        await cron.stop()
        await until(lambda: store.get_entry('one').status == 'completed')
        row = store.get_entry('one')
        assert row.status == 'completed' and row.run_count == 1
        if kind == 'typed':
            assert row.last_error == 'ACP_OUTCOME_UNKNOWN; request_may_have_started=true'
        else:
            assert row.last_result == 'observed final text' and row.last_error == 'SCHEDULE_CANCELLED_OUTCOME_UNKNOWN'
        await cron.start()
        await asyncio.sleep(.02)
        assert calls == [1]
    finally:
        await cron.stop()


@pytest.mark.parametrize('kind', ['result', 'typed'])
@pytest.mark.parametrize('cancel', [False, True])
async def test_failed_final_write_fences_known_future_once(tmp_path, monkeypatch, kind, cancel):
    writer, release = threading.Event(), threading.Event()
    calls = []

    async def receiver(*_args):
        calls.append(1)
        if kind == 'typed':
            yield Event(author='Receiver', error_code='ACP_OUTCOME_UNKNOWN',
                        error_details={'request_may_have_started': True})
        else:
            yield Event(author='Receiver', content=Content(parts=[Part(text='known completed final')]))

    store, cron, service = service_fixture(tmp_path, receiver,
        trigger={'type': 'once', 'run_at': (datetime.now() + timedelta(hours=1)).isoformat()})
    original = store.save_entry

    def observe(entry):
        if entry.run_count:
            writer.set()
            assert release.wait(5)
        return original(entry)

    monkeypatch.setattr(store, 'save_entry', observe)
    with closing(sqlite3.connect(store._db_path)) as connection:
        connection.execute("CREATE TRIGGER reject_final BEFORE INSERT ON schedules WHEN NEW.run_count>0 "
                           "BEGIN SELECT RAISE(ABORT,'synthetic final write failure'); END")
        connection.execute("CREATE TRIGGER reject_final_update BEFORE UPDATE ON schedules WHEN NEW.run_count>0 "
                           "BEGIN SELECT RAISE(ABORT,'synthetic final write failure'); END")
        connection.commit()
    manual = asyncio.create_task(service.fire_now('one'))
    try:
        assert await asyncio.to_thread(writer.wait, 5)
        if cancel:
            manual.cancel()
            await asyncio.sleep(0)
            manual.cancel()
            assert not manual.done()
        release.set()
        with pytest.raises(asyncio.CancelledError if cancel else sqlite3.IntegrityError):
            await manual
        observed = service.get('one')
        expected_error = ('ACP_OUTCOME_UNKNOWN; request_may_have_started=true' if kind == 'typed' else None)
        expected_result = None if kind == 'typed' else 'known completed final'
        assert observed['status'] == 'completed'
        assert observed['last_result'] == expected_result and observed['last_error'] == expected_error
        assert store.get_entry('one').status == 'active'
        # A future absolute Once remains eligible in the old durable row.
        # Public restore must not replace the already settled in-memory facts.
        restored = service.restore()
        assert (restored, cron.get_job('sched:one')) == (0, None)
        assert observed['persistence_pending'] is True
        assert service.list()['entries'][0]['persistence_pending'] is True
        assert calls == [1]
        with closing(sqlite3.connect(store._db_path)) as connection:
            connection.execute('DROP TRIGGER reject_final')
            connection.execute('DROP TRIGGER reject_final_update')
            connection.commit()
        assert service.restore() == 0
        row = store.get_entry('one')
        assert row.status == 'completed' and row.run_count == 1
        assert row.last_result == expected_result and row.last_error == expected_error
        assert 'persistence_pending' not in service.get('one')
        assert not service._pending_once_settlements and calls == [1]
    finally:
        release.set()
        await asyncio.gather(manual, return_exceptions=True)
        await cron.stop()


async def test_detached_sync_once_does_not_run_again_after_real_worker_finishes(fast_ticks):
    entered, release = threading.Event(), threading.Event()
    calls = []

    def callback():
        calls.append(1)
        entered.set()
        assert release.wait(5)

    cron = CronScheduler(shutdown_timeout=.02)
    cron.add_job('one', callback, OnceTrigger(delay=0))
    await cron.start()
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        await cron.stop()
        await cron.start()
        await asyncio.sleep(.02)
        assert calls == [1] and cron.get_stats()['sync_workers'] == 1
        release.set()
        await until(lambda: cron.get_stats()['sync_workers'] == 0)
        await asyncio.sleep(.02)
        assert calls == [1] and cron.get_job('one').trigger.fired
        assert cron.get_job('one').last_error == 'JOB_CANCELLED_OUTCOME_UNKNOWN'
    finally:
        release.set()
        await cron.stop()


async def test_busy_deferred_once_is_not_consumed_or_mislabelled_unknown(tmp_path, fast_ticks):
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def receiver(*_args):
        calls.append(1)
        entered.set()
        await release.wait()
        yield Event(author='Receiver', content=Content(parts=[Part(text='manual final')]))

    store, cron, service = service_fixture(tmp_path, receiver)
    manual = asyncio.create_task(service.fire_now('one'))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await cron.start()
        await asyncio.sleep(.03)
        assert calls == [1] and cron.get_job('sched:one').trigger.fired is False
        assert cron.get_job('sched:one').last_error is None
        await cron.stop()
        release.set()
        await manual
        assert store.get_entry('one').last_error is None and store.get_entry('one').run_count == 1
    finally:
        release.set()
        await asyncio.gather(manual, return_exceptions=True)
        await cron.stop()
