"""Real SQLite finalization must not block the loop or release work ownership early."""
from __future__ import annotations

import asyncio
from contextlib import closing
import sqlite3
import sys
import threading
import time
import traceback

import pytest

from soulbot.events import Content, Event, Part
from soulbot.scheduler import cron as cron_module
from soulbot.scheduler.cron import CronScheduler
from soulbot.scheduler.schedule_service import ScheduleService
from soulbot.scheduler.sqlite_store import SqliteScheduleStore


async def until(predicate):
    async def wait():
        while not predicate():
            await asyncio.sleep(.002)
    await asyncio.wait_for(wait(), timeout=5)


@pytest.fixture(autouse=True)
def short_local_ticks(monkeypatch):
    monkeypatch.setattr(cron_module, 'SCHEDULER_TICK_SECONDS', .01)


@pytest.mark.asyncio
@pytest.mark.parametrize('mode,contention', [
    ('once', False), ('once', True), ('interval', True), ('cancel', True), ('stop', True),
    ('other_entry', True), ('replace', True),
])
async def test_loop_progress_and_worker_drain_during_actual_sqlite_contention(tmp_path, mode, contention):
    store = SqliteScheduleStore(str(tmp_path / 'schedules.db'))
    cron = CronScheduler(shutdown_timeout=.03)
    loop, loop_thread = asyncio.get_running_loop(), threading.get_ident()
    receiver_started, release_receiver = asyncio.Event(), asyncio.Event()
    writer_ready, worker_started, release_writer, marker = (threading.Event() for _ in range(4))
    facts, errors, calls = {}, [], []
    auxiliary = []

    async def receiver(_name, _message, context):
        calls.append(context['entry_id'])
        if context['entry_id'] == 'ordinary':
            receiver_started.set()
            await release_receiver.wait()
        text = 'replacement final' if mode == 'replace' and calls.count('ordinary') == 2 else 'synthetic final'
        yield Event(author='Receiver', content=Content(parts=[Part(text=text)]))

    service = ScheduleService(cron, store=store, runner_factory=receiver)
    trigger = {'type': 'interval', 'seconds': 60} if mode in ('interval', 'other_entry', 'replace') else {'type': 'once', 'delay': 0}
    service.add(trigger=trigger, task={'id': 'ordinary', 'message': 'fixture'}, from_agent='Sender', to_agent='Receiver')
    if mode == 'other_entry':
        service.add(trigger={'type': 'interval', 'seconds': 60}, task={'id': 'other', 'message': 'fixture'},
                    from_agent='Sender', to_agent='Receiver')
        service.pause('other')
    original_save = store.save_entry

    def observed_save(entry):
        if entry.id == 'ordinary' and entry.run_count:
            worker_started.set()
        return original_save(entry)

    store.save_entry = observed_save

    def writer():
        try:
            with closing(sqlite3.connect(store._db_path)) as conn:
                if contention:
                    conn.execute('BEGIN IMMEDIATE')
                    conn.execute("UPDATE schedules SET task=task WHERE id='ordinary'")
                writer_ready.set()
                assert release_writer.wait(5)
                if contention:
                    conn.commit()
        except BaseException as exc:
            errors.append(type(exc).__name__)
            writer_ready.set()

    def observer():
        try:
            assert worker_started.wait(5)

            def on_loop():
                if mode == 'cancel':
                    async def repeated_cancel():
                        for _ in range(3):
                            callback.cancel()
                            await asyncio.sleep(0)
                        marker.set()
                    auxiliary.append(asyncio.create_task(repeated_cancel()))
                elif mode == 'stop':
                    async def stop():
                        await cron.stop()
                        marker.set()
                    auxiliary.append(asyncio.create_task(stop()))
                elif mode == 'other_entry':
                    auxiliary.append(asyncio.create_task(service.fire_now('other')))
                    loop.call_soon(marker.set)
                elif mode == 'replace':
                    async def replace_after_state_settles():
                        await asyncio.to_thread(service.modify, 'ordinary', {'type': 'once', 'delay': 0})
                    auxiliary.append(asyncio.create_task(replace_after_state_settles()))
                    marker.set()
                else:
                    marker.set()

            loop.call_soon_threadsafe(on_loop)
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if marker.is_set():
                    break
                frame = sys._current_frames().get(loop_thread)
                stack = traceback.extract_stack(frame) if frame is not None else []
                if contention and any(row.name == '_on_fired' and 'with self._state_lock' in (row.line or '')
                                      for row in stack):
                    break  # The old implementation is synchronously stuck; release the fixture safely.
                time.sleep(.002)
            facts.update(marker_before_release=marker.is_set(), callback_done_before_release=callback.done(),
                         entry_lock_held_before_release=entry_claim.locked(),
                         receiver_calls_before_release=list(calls))
        except BaseException as exc:
            errors.append(type(exc).__name__)
        finally:
            release_writer.set()

    writer_thread, observer_thread = threading.Thread(target=writer), threading.Thread(target=observer)
    await cron.start()
    try:
        await asyncio.wait_for(receiver_started.wait(), timeout=5)
        callback = cron._job_tasks['sched:ordinary']
        entry_claim = service._entry_locks['ordinary']
        assert entry_claim.locked()
        writer_thread.start()
        assert await asyncio.to_thread(writer_ready.wait, 5)
        observer_thread.start()
        release_receiver.set()
        results = await asyncio.wait_for(asyncio.gather(callback, return_exceptions=True), timeout=5)
        if auxiliary:
            await asyncio.wait_for(asyncio.gather(*auxiliary), timeout=5)
        writer_thread.join(timeout=2)
        observer_thread.join(timeout=2)
        assert not writer_thread.is_alive() and not observer_thread.is_alive() and not errors
        assert facts['marker_before_release'] is True
        if contention:
            assert facts['callback_done_before_release'] is False
            assert facts['entry_lock_held_before_release'] is True
        if mode in ('cancel', 'stop'):
            assert isinstance(results[0], asyncio.CancelledError)
        elif mode != 'replace':
            assert results == [None] and callback.cancelled() is False
        else:
            assert results == [None] or isinstance(results[0], asyncio.CancelledError)
            await until(lambda: store.get_entry('ordinary').status == 'completed')
        row = store.get_entry('ordinary')
        assert row.last_result == ('replacement final' if mode == 'replace' else 'synthetic final')
        assert row.last_error is None and row.run_count == (2 if mode == 'replace' else 1)
        assert calls.count('ordinary') == (2 if mode == 'replace' else 1)
        await until(lambda: not service._entry_locks)
        if mode == 'other_entry':
            assert calls.count('other') == 1
    finally:
        release_receiver.set()
        release_writer.set()
        if writer_thread.ident is not None:
            writer_thread.join(timeout=2)
        if observer_thread.ident is not None:
            observer_thread.join(timeout=2)
        await cron.stop()
        assert not service._entry_locks and not cron._job_tasks and not cron._detached_async_tasks


@pytest.mark.asyncio
async def test_actual_sqlite_finalization_failure_is_observed_without_replaying_once(tmp_path):
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def receiver(_name, _message, _context):
        calls.append(1)
        started.set()
        await release.wait()
        yield Event(author='Receiver', content=Content(parts=[Part(text='synthetic final')]))

    store = SqliteScheduleStore(str(tmp_path / 'schedules.db'))
    cron = CronScheduler()
    service = ScheduleService(cron, store=store, runner_factory=receiver)
    service.add(trigger={'type': 'once', 'delay': 0}, task={'id': 'ordinary', 'message': 'fixture'},
                from_agent='Sender', to_agent='Receiver')
    await cron.start()
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        callback, job = cron._job_tasks['sched:ordinary'], cron.get_job('sched:ordinary')
        with closing(sqlite3.connect(store._db_path)) as conn:
            conn.execute("CREATE TRIGGER reject_finalization BEFORE INSERT ON schedules WHEN NEW.run_count>0 "
                         "BEGIN SELECT RAISE(ABORT,'synthetic finalization unavailable'); END")
            conn.commit()
        release.set()
        await asyncio.wait_for(callback, timeout=5)
        assert callback.cancelled() is False
        assert job.error_count == 1 and job.last_error == 'IntegrityError'
        assert calls == [1]
        with closing(sqlite3.connect(store._db_path)) as conn:
            conn.execute('DROP TRIGGER reject_finalization')
            conn.commit()
        restored = ScheduleService(CronScheduler(), store=store, runner_factory=receiver)
        assert restored.restore() == 0 and calls == [1]  # Existing relative Once restoration stays conservative.
    finally:
        release.set()
        await cron.stop()


@pytest.mark.asyncio
async def test_completion_removal_keeps_wrapper_owned_until_real_return():
    cron = CronScheduler()
    started, release = asyncio.Event(), asyncio.Event()

    async def job():
        started.set()
        await release.wait()

    from soulbot.scheduler.triggers import OnceTrigger

    cron.add_job('owned', job, OnceTrigger(delay=0))
    await cron.start()
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        callback = cron._job_tasks['owned']
        assert cron.remove_job('owned', cancel_running=False) is True
        assert not callback.done() and callback.cancelling() == 0
        assert cron.get_stats()['detached_async_jobs'] == 1
        release.set()
        await callback
        await until(lambda: cron.get_stats()['detached_async_jobs'] == 0)
    finally:
        release.set()
        await cron.stop()
