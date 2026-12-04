"""Restore admission is owned until its lease worker and shutdown settle."""
from __future__ import annotations

import asyncio
from contextlib import closing
import sqlite3
import threading

import pytest

from soulbot.events import Content, Event, Part
from soulbot.messaging import AgentMessageService, SqliteMessageStore
from soulbot.messaging.message_entry import AgentMessageEntry


def make_service(tmp_path, count=1):
    store = SqliteMessageStore(str(tmp_path / 'messages.db'))
    for index in range(count):
        store.save_entry(AgentMessageEntry(id=f'pending-{index}', from_agent='Sender',
                                          to_agent='Receiver', aisop=[]))
    calls = []

    async def receiver(_agent, _text, context):
        calls.append(context['entry_id'])
        yield Event(author='Receiver', content=Content(parts=[Part(text='synthetic receipt')]))

    service = AgentMessageService(store=store, runner_factory=receiver)
    return store, service, calls, receiver


def lease_rows(store):
    with closing(sqlite3.connect(store._db_path)) as connection:
        return connection.execute("SELECT name, holder_pid FROM agent_messages_locks WHERE name='restore'").fetchall()


async def drain(service):
    coordinator = service._restore_task
    if coordinator is not None:
        await asyncio.wait_for(asyncio.shield(coordinator), 5)
    await asyncio.gather(*list(service._tasks.values()), return_exceptions=True)
    await asyncio.sleep(0)


def block_acquisition(store, monkeypatch):
    blocker = sqlite3.connect(store._db_path)
    blocker.execute('BEGIN IMMEDIATE')
    entered, finished = threading.Event(), threading.Event()
    original = store.try_acquire_restore_lock

    def observed():
        entered.set()
        try:
            return original()
        finally:
            finished.set()

    monkeypatch.setattr(store, 'try_acquire_restore_lock', observed)
    return blocker, entered, finished


async def assert_waiting(task):
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(asyncio.shield(task), 0.05)


@pytest.mark.parametrize('mode', ['healthy', 'closed_first', 'cancel_restore', 'overlap'])
async def test_public_restore_close_handoff_and_replacement_once(tmp_path, monkeypatch, mode):
    store, service, calls, receiver = make_service(tmp_path)
    replacement = AgentMessageService(store=SqliteMessageStore(store._db_path), runner_factory=receiver)
    blocker = restore = closing = None
    try:
        if mode == 'healthy':
            assert await service.restore() == 1
            await drain(service)
            await service.close()
        elif mode == 'closed_first':
            await service.close()
            assert await service.restore() == 0
        else:
            blocker, entered, finished = block_acquisition(store, monkeypatch)
            restore = asyncio.create_task(service.restore())
            assert await asyncio.to_thread(entered.wait, 5)
            if mode == 'cancel_restore':
                restore.cancel()
                await assert_waiting(restore)
            closing = asyncio.create_task(service.close())
            await assert_waiting(closing)
            assert not finished.is_set() and calls == []
            blocker.rollback()
            blocker.close()
            blocker = None
            await asyncio.wait_for(closing, 5)
            if mode == 'cancel_restore':
                with pytest.raises(asyncio.CancelledError):
                    await restore
            else:
                assert await restore == 0
        assert lease_rows(store) == []
        assert await replacement.restore() == (0 if mode == 'healthy' else 1)
        await drain(replacement)
        assert calls == ['pending-0']
        assert store.get_entry('pending-0').status == 'delivered'
    finally:
        if blocker is not None:
            blocker.rollback()
            blocker.close()
        if restore is not None:
            await asyncio.gather(restore, return_exceptions=True)
        if closing is not None:
            await asyncio.gather(closing, return_exceptions=True)
        await service.close()
        await replacement.close()
    assert lease_rows(store) == []


@pytest.mark.parametrize('cancel_count', [0, 2])
async def test_repeated_close_and_caller_cancel_drain_one_acquisition(tmp_path, monkeypatch, cancel_count):
    store, service, calls, _ = make_service(tmp_path)
    blocker, entered, finished = block_acquisition(store, monkeypatch)
    restore = asyncio.create_task(service.restore())
    closing = second = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        closing = asyncio.create_task(service.close())
        await assert_waiting(closing)
        second = asyncio.create_task(service.close())
        for _ in range(cancel_count):
            closing.cancel()
            await asyncio.sleep(0)
        await assert_waiting(closing)
        await assert_waiting(second)
        assert calls == [] and not finished.is_set()
    finally:
        blocker.rollback()
        blocker.close()
    assert await asyncio.wait_for(restore, 5) == 0
    if cancel_count:
        with pytest.raises(asyncio.CancelledError):
            await closing
    else:
        await closing
    await second
    assert lease_rows(store) == [] and store.get_entry('pending-0').status == 'pending'


async def test_second_restore_is_not_another_lease_worker(tmp_path, monkeypatch):
    store, service, _, _ = make_service(tmp_path)
    blocker, entered, _ = block_acquisition(store, monkeypatch)
    first = asyncio.create_task(service.restore())
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        assert await asyncio.wait_for(service.restore(), 0.5) == 0
    finally:
        blocker.rollback()
        blocker.close()
        await first
        await service.close()
    assert lease_rows(store) == []


async def test_repeated_restore_caller_cancel_still_drains_and_releases(tmp_path, monkeypatch):
    store, service, calls, _ = make_service(tmp_path)
    blocker, entered, finished = block_acquisition(store, monkeypatch)
    restoring = asyncio.create_task(service.restore())
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        for _ in range(3):
            restoring.cancel()
            await asyncio.sleep(0)
        await assert_waiting(restoring)
        assert not finished.is_set()
    finally:
        blocker.rollback()
        blocker.close()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(restoring, 5)
    assert lease_rows(store) == [] and calls == []
    assert await service.restore() == 1
    await drain(service)
    await service.close()
    assert calls == ['pending-0']


@pytest.mark.parametrize('where', ['acquire', 'list'])
async def test_restore_failure_releases_admission_and_can_retry(tmp_path, monkeypatch, where):
    store, service, calls, _ = make_service(tmp_path)
    name = 'try_acquire_restore_lock' if where == 'acquire' else 'list_entries'
    original = getattr(store, name)

    def fail(*_args, **_kwargs):
        raise RuntimeError('synthetic restore failure')

    monkeypatch.setattr(store, name, fail)
    with pytest.raises(RuntimeError, match='synthetic restore failure'):
        await service.restore()
    assert lease_rows(store) == [] and calls == []
    monkeypatch.setattr(store, name, original)
    assert await service.restore() == 1
    await drain(service)
    await service.close()
    assert calls == ['pending-0'] and lease_rows(store) == []


async def test_cross_loop_close_drains_restore_owner(tmp_path, monkeypatch):
    store, service, calls, receiver = make_service(tmp_path)
    blocker, entered, _ = block_acquisition(store, monkeypatch)
    owner = asyncio.new_event_loop()
    ready = threading.Event()

    def worker():
        asyncio.set_event_loop(owner)
        ready.set()
        owner.run_forever()
        owner.close()

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    assert ready.wait(5)
    restoring = asyncio.run_coroutine_threadsafe(service.restore(), owner)
    closing = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        closing = asyncio.create_task(service.close())
        await assert_waiting(closing)
    finally:
        blocker.rollback()
        blocker.close()
    try:
        await asyncio.wait_for(closing, 5)
        assert await asyncio.wrap_future(restoring) == 0
        assert lease_rows(store) == [] and calls == []
        replacement = AgentMessageService(store=SqliteMessageStore(store._db_path), runner_factory=receiver)
        try:
            assert await replacement.restore() == 1
            await drain(replacement)
        finally:
            await replacement.close()
        assert calls == ['pending-0']
    finally:
        await service.close()
        owner.call_soon_threadsafe(owner.stop)
        await asyncio.to_thread(thread.join, 5)
    assert not thread.is_alive()


async def test_batched_restore_keeps_admitted_count_and_runs_each_once(tmp_path):
    store, service, calls, receiver = make_service(tmp_path, count=7)
    service.RESTORE_BATCH_SIZE = 2
    service.RESTORE_BATCH_DELAY = 0.001
    assert await service.restore() == 7
    assert await service.restore() == 0
    await drain(service)
    await service.close()
    assert len(calls) == len(set(calls)) == 7
    replacement = AgentMessageService(store=SqliteMessageStore(store._db_path), runner_factory=receiver)
    assert await replacement.restore() == 0
    await replacement.close()
    assert len(calls) == 7 and lease_rows(store) == []


async def test_close_coalesces_lease_release_across_callers(tmp_path, monkeypatch):
    store, service, _, _ = make_service(tmp_path, count=0)
    assert await service.restore() == 0
    entered, release = threading.Event(), threading.Event()
    original = store.release_restore_lock
    releases = []

    def observed():
        releases.append(1)
        entered.set()
        assert release.wait(5)
        return original()

    monkeypatch.setattr(store, 'release_restore_lock', observed)
    first = asyncio.create_task(service.close())
    assert await asyncio.to_thread(entered.wait, 5)
    second = asyncio.create_task(service.close())
    try:
        await assert_waiting(second)
        assert releases == [1]
    finally:
        release.set()
        await asyncio.gather(first, second)
    assert releases == [1] and lease_rows(store) == []


async def test_no_store_restore_and_close_stay_idempotent():
    service = AgentMessageService()
    assert await service.restore() == 0
    await asyncio.gather(service.close(), service.close())
    assert await service.restore() == 0


async def test_close_sees_admission_before_its_restore_body_starts(tmp_path, monkeypatch):
    store, service, calls, _ = make_service(tmp_path)
    entered = asyncio.Event()
    original = service._restore_admitted

    async def delayed_body():
        entered.set()
        await asyncio.Event().wait()
        return await original()

    monkeypatch.setattr(service, '_restore_admitted', delayed_body)
    restoring = asyncio.create_task(service.restore())
    await asyncio.wait_for(entered.wait(), 5)
    await service.close()
    assert await restoring == 0
    assert lease_rows(store) == [] and calls == []
    assert store.get_entry('pending-0').status == 'pending'


async def test_release_failure_stays_owned_for_a_later_close(tmp_path, monkeypatch):
    store, service, _, _ = make_service(tmp_path, count=0)
    assert await service.restore() == 0
    original = store.release_restore_lock

    def failed_release():
        raise sqlite3.OperationalError('synthetic release failure')

    monkeypatch.setattr(store, 'release_restore_lock', failed_release)
    await service.close()
    assert lease_rows(store) and service._restore_done
    monkeypatch.setattr(store, 'release_restore_lock', original)
    await service.close()
    assert lease_rows(store) == [] and not service._restore_done


@pytest.mark.parametrize('cancel_callers', [False, True])
async def test_close_cancels_registered_batch_while_public_handoff_gate_waits(
    tmp_path, monkeypatch, cancel_callers,
):
    store, service, calls, receiver = make_service(tmp_path, count=7)
    service.RESTORE_BATCH_SIZE = 1
    return_ready, allow_return = asyncio.Event(), asyncio.Event()
    release_entered, allow_release = threading.Event(), threading.Event()
    settle, release_lease = service._settle_owned_task, store.release_restore_lock

    async def observe_return(task, *, cancel_on_caller):
        result = await settle(task, cancel_on_caller=cancel_on_caller)
        if cancel_on_caller:
            # The admitted operation has registered its coordinator. Hold only
            # the public return boundary, not any database or service lock.
            return_ready.set()
            await allow_return.wait()
        return result

    def observed_release():
        release_entered.set()
        assert allow_release.wait(5)
        return release_lease()

    monkeypatch.setattr(service, '_settle_owned_task', observe_return)
    monkeypatch.setattr(store, 'release_restore_lock', observed_release)
    restoring = asyncio.create_task(service.restore())
    closing = None
    try:
        await asyncio.wait_for(return_ready.wait(), 5)
        gate, coordinator = service._restore_batch_gate, service._restore_task
        assert gate is not None and not gate.is_set()
        assert coordinator is not None and not coordinator.done() and calls == []
        closing = asyncio.create_task(service.close())
        assert await asyncio.to_thread(release_entered.wait, 5)
        assert coordinator.cancelled() and service._restore_task is None
        if cancel_callers:
            for _ in range(2):
                closing.cancel()
                restoring.cancel()
                await asyncio.sleep(0)
        await assert_waiting(closing)
        assert calls == [] and store.count(status='pending') == 7
    finally:
        allow_release.set()
        allow_return.set()
        results = await asyncio.gather(restoring, *([closing] if closing else []), return_exceptions=True)
        await service.close()
    if cancel_callers:
        assert all(isinstance(result, asyncio.CancelledError) for result in results)
    else:
        # The count is admitted pending work, not an assertion that every
        # receiver started before a later shutdown cancelled the coordinator.
        assert results == [7, None]
    assert calls == [] and lease_rows(store) == []
    replacement = AgentMessageService(store=SqliteMessageStore(store._db_path), runner_factory=receiver)
    try:
        assert await replacement.restore() == 7
        await drain(replacement)
    finally:
        await replacement.close()
    assert len(calls) == len(set(calls)) == 7 and lease_rows(store) == []
