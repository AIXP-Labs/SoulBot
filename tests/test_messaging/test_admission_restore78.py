"""Public message admission/restore lifecycle, synthetic local receivers only."""
from __future__ import annotations

import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
import sqlite3
import threading
import uuid

import pytest

from soulbot.events import Content, Event, Part
from soulbot.messaging import AgentMessageService, SqliteMessageStore
from soulbot.messaging.message_entry import AgentMessageEntry


def setup_service(tmp_path, store=None):
    store = store or SqliteMessageStore(str(tmp_path / 'messages.db'))
    calls = []

    async def receiver(_name, text, _context):
        calls.append(text)
        yield Event(author='Receiver', content=Content(parts=[Part(text='synthetic completion')]))

    return store, AgentMessageService(store=store, runner_factory=receiver), receiver, calls


async def send(service, identity='same'):
    return await service.send(from_agent='Sender', to_agent='Receiver', aisop=[], message_id=identity)


async def drain(service):
    await asyncio.gather(*list(service._tasks.values()), return_exceptions=True)
    await asyncio.sleep(0)


def locks(store):
    with closing(sqlite3.connect(store._db_path)) as connection:
        return connection.execute("SELECT name,holder_pid,acquired_at FROM agent_messages_locks "
                                  "WHERE name='restore' OR name GLOB 'message.restore-owner.v1:*' ORDER BY name").fetchall()


def pending(store, identity='same', *, old=False):
    store.save_entry(AgentMessageEntry(id=identity, from_agent='Sender', to_agent='Receiver', aisop=[],
        created_at=(datetime.now(timezone.utc) - timedelta(days=31 if old else 0)).isoformat()))


@pytest.mark.parametrize('old_backlog', [False, True])
async def test_reuse_rejected_before_save_while_old_retirement_ack_is_pending(tmp_path, monkeypatch, old_backlog):
    if old_backlog:
        monkeypatch.delenv('SOULBOT_MESSAGE_RETENTION_DAYS', raising=False)
    else:
        monkeypatch.setenv('SOULBOT_MESSAGE_RETENTION_DAYS', '0')
    store, service, _, calls = setup_service(tmp_path)
    entered, release = threading.Event(), threading.Event()
    original = store.retire_execution_claim
    block = True

    def delayed(*args):
        nonlocal block
        original(*args)
        if block:
            block = False
            entered.set()
            assert release.wait(5)

    monkeypatch.setattr(store, 'retire_execution_claim', delayed)
    try:
        if old_backlog:
            pending(store, old=True)
            assert await service.restore() == 1 and service.RETENTION_DAYS == 30
        else:
            await send(service)
            assert service.RETENTION_DAYS == 0
        assert await asyncio.to_thread(entered.wait, 5)
        # cleanup uses strict created_at < cutoff; a completed worker may
        # still share the message's real wall-clock tick.
        created_at = datetime.fromisoformat(store.get_entry('same').created_at)
        deadline = asyncio.get_running_loop().time() + 2
        while datetime.now(timezone.utc) <= created_at:
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError('Real UTC clock did not advance beyond message creation')
            await asyncio.sleep(0)
        assert service.cleanup() == 1
        with pytest.raises(ValueError, match='duplicate_message_id'):
            await send(service)
        assert store.get_entry('same') is None, 'A rejected new admission must not leave pending work'
        release.set()
        await drain(service)
        await send(service)
        await drain(service)
        assert len(calls) == 2 and store.get_entry('same').status == 'delivered'
    finally:
        release.set()
        await service.close()


@pytest.mark.parametrize('cancel_first', [False, True])
async def test_same_id_is_reserved_before_first_save_await(tmp_path, monkeypatch, cancel_first):
    store, service, _, calls = setup_service(tmp_path)
    entered, release = asyncio.Event(), asyncio.Event()
    original = service._safe_save
    saves = []

    async def delayed(entry):
        saves.append(entry.id)
        if len(saves) == 1:
            entered.set()
            await release.wait()
        return await original(entry)

    monkeypatch.setattr(service, '_safe_save', delayed)
    first = asyncio.create_task(send(service))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        if cancel_first:
            first.cancel()
            await asyncio.sleep(0)
        with pytest.raises(ValueError, match='duplicate_message_id'):
            await send(service)
        assert saves == ['same'] and store.get_entry('same') is None
        release.set()
        if cancel_first:
            with pytest.raises(asyncio.CancelledError):
                await first
            # Cancellation may have accepted a saved pending row; never claim
            # that cancelling an unknown save rolled back its commit.
            assert store.get_entry('same').status == 'pending' and calls == []
        else:
            await first
            await drain(service)
            assert len(calls) == 1
    finally:
        release.set()
        await asyncio.gather(first, return_exceptions=True)
        await service.close()


async def test_save_failure_releases_only_its_reservation(tmp_path, monkeypatch):
    store, service, _, calls = setup_service(tmp_path)
    original = store.save_entry

    def failed(_entry):
        raise sqlite3.OperationalError('synthetic save I/O failure')

    monkeypatch.setattr(store, 'save_entry', failed)
    with pytest.raises(sqlite3.OperationalError):
        await send(service)
    monkeypatch.setattr(store, 'save_entry', original)
    await send(service)
    await drain(service)
    assert len(calls) == 1
    await service.close()


async def test_task_creation_failure_settles_exact_saved_pending(tmp_path, monkeypatch):
    store, service, _, calls = setup_service(tmp_path)
    original = service._spawn_dispatch
    monkeypatch.setattr(service, '_spawn_dispatch', lambda *_args, **_kwargs: False)
    try:
        with pytest.raises(ValueError, match='duplicate_message_id'):
            await send(service)
        assert store.get_entry('same').status == 'cancelled'
        assert calls == []
        monkeypatch.setattr(service, '_spawn_dispatch', original)
        assert store.delete_entry('same')
        await send(service)
        await drain(service)
        assert len(calls) == 1
    finally:
        await service.close()


@pytest.mark.parametrize('shared_store', [False, True])
async def test_reset_rescans_with_exact_service_lease_and_close_releases(tmp_path, shared_store):
    store, owner, receiver, calls = setup_service(tmp_path)
    other_store = store if shared_store else SqliteMessageStore(store._db_path)
    other = AgentMessageService(store=other_store, runner_factory=receiver)
    try:
        assert await owner.restore() == 0
        held = locks(store)
        assert await other.restore() == 0
        await other.close()
        assert locks(store) == held
        for index in range(3):
            pending(store, f'pending-{index}')
            owner.reset_restore_guard()
            assert await owner.restore() == 1
            await drain(owner)
        assert len(calls) == 3
        await owner.close()
        assert locks(store) == []
        owner.reset_restore_guard()
        assert await owner.restore() == 0 and locks(store) == []
    finally:
        await asyncio.gather(owner.close(), other.close())


async def test_legacy_restore_methods_cannot_release_an_owned_service_lease(tmp_path):
    store, owner, receiver, _ = setup_service(tmp_path)
    other = AgentMessageService(store=store, runner_factory=receiver)
    try:
        assert await owner.restore() == 0
        before = locks(store)
        assert store.try_acquire_restore_lock() is False
        assert store.release_restore_lock() is None
        assert locks(store) == before
        assert await other.restore() == 0
        await owner.close()
        assert locks(store) == []
        assert store.try_acquire_restore_lock() is True
        assert store.try_acquire_restore_lock() is False
        assert store.release_restore_lock() is None
        assert locks(store) == []
    finally:
        await asyncio.gather(owner.close(), other.close())


async def test_release_commit_then_error_does_not_allow_old_owner_to_release_replacement(tmp_path, monkeypatch):
    store, old, receiver, _ = setup_service(tmp_path)
    other = AgentMessageService(store=store, runner_factory=receiver)
    original = store.release_restore_lock

    def unknown():
        original()
        raise RuntimeError('synthetic release acknowledgement lost')

    try:
        assert await old.restore() == 0
        monkeypatch.setattr(store, 'release_restore_lock', unknown)
        await old.close()
        assert locks(store) == []
        monkeypatch.setattr(store, 'release_restore_lock', original)
        assert await other.restore() == 0
        before = locks(store)
        await old.close()
        assert locks(store) == before
    finally:
        monkeypatch.setattr(store, 'release_restore_lock', original)
        await asyncio.gather(old.close(), other.close())


async def test_acquire_commit_then_error_is_settled_without_same_pid_guess(tmp_path, monkeypatch):
    store, service, receiver, calls = setup_service(tmp_path)
    original = store.try_acquire_restore_lock

    def unknown():
        assert original() is True
        raise RuntimeError('synthetic acquire acknowledgement lost')

    monkeypatch.setattr(store, 'try_acquire_restore_lock', unknown)
    with pytest.raises(RuntimeError, match='acknowledgement lost'):
        await service.restore()
    await service.close()
    assert locks(store) == [] and calls == []
    monkeypatch.setattr(store, 'try_acquire_restore_lock', original)
    replacement = AgentMessageService(store=store, runner_factory=receiver)
    try:
        assert await replacement.restore() == 0
    finally:
        await replacement.close()


@pytest.mark.parametrize('mode', ['wrong_owner', 'malformed', 'future_version', 'mismatched_pid'])
def test_owned_release_is_exact_and_unknown_metadata_is_fail_closed(tmp_path, mode):
    store = SqliteMessageStore(str(tmp_path / 'messages.db'))
    owner = uuid.uuid4().hex
    acquire = getattr(store, 'try_acquire_restore_lock_owned', None)
    assert callable(acquire)
    assert acquire(owner) is True
    before = locks(store)
    if mode == 'wrong_owner':
        store.release_restore_lock_owned(uuid.uuid4().hex)
        assert locks(store) == before

        assert acquire(uuid.uuid4().hex) is False
    else:
        with closing(sqlite3.connect(store._db_path)) as connection:
            if mode == 'mismatched_pid':
                connection.execute("UPDATE agent_messages_locks SET holder_pid=0 WHERE name LIKE 'message.restore-owner.v1:%'")
            else:
                name = 'message.restore-owner.v2:' + owner if mode == 'future_version' else 'message.restore-owner.v1:invalid'
                connection.execute("UPDATE agent_messages_locks SET name=? WHERE name LIKE 'message.restore-owner.v1:%'", (name,))
            connection.commit()
        before = locks(store)
        with pytest.raises(RuntimeError):
            store.release_restore_lock_owned(owner)
        assert locks(store) == before


async def test_cross_loop_same_id_cannot_pass_the_save_reservation(tmp_path, monkeypatch):
    store, service, _, calls = setup_service(tmp_path)
    entered, release = threading.Event(), threading.Event()
    original = store.save_entry
    saved = []
    errors = []

    def delayed(entry):
        saved.append(entry.id)
        if len(saved) == 1:
            entered.set()
            assert release.wait(5)
        return original(entry)

    monkeypatch.setattr(store, 'save_entry', delayed)

    def worker():
        async def run():
            await send(service)
            await drain(service)
        try:
            asyncio.run(run())
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        with pytest.raises(ValueError, match='duplicate_message_id'):
            await send(service)
        assert saved == ['same']
    finally:
        release.set()
        await asyncio.to_thread(thread.join, 5)
        await service.close()
    assert not thread.is_alive() and errors == [] and len(calls) == 1


@pytest.mark.parametrize('cancel_close', [False, True])
async def test_reset_rescan_late_acquire_and_close_remain_owned(tmp_path, monkeypatch, cancel_close):
    store, service, receiver, calls = setup_service(tmp_path)
    assert await service.restore() == 0
    pending(store)
    service.reset_restore_guard()
    original = store.try_acquire_restore_lock
    entered, release = threading.Event(), threading.Event()

    def delayed():
        result = original()
        entered.set()
        assert release.wait(5)
        return result

    monkeypatch.setattr(store, 'try_acquire_restore_lock', delayed)
    rescan = asyncio.create_task(service.restore())
    closing = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        closing = asyncio.create_task(service.close())
        if cancel_close:
            await asyncio.sleep(0)
            closing.cancel()
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(closing), .05)
    finally:
        release.set()
    if cancel_close:
        with pytest.raises(asyncio.CancelledError):
            await closing
    else:
        await closing
    assert await rescan == 0 and calls == [] and locks(store) == []
    monkeypatch.setattr(store, 'try_acquire_restore_lock', original)
    replacement = AgentMessageService(store=store, runner_factory=receiver)
    try:
        assert await replacement.restore() == 1
        await drain(replacement)
        assert len(calls) == 1
    finally:
        await replacement.close()


@pytest.mark.parametrize('after_commit', [False, True])
async def test_late_release_worker_cannot_touch_replacement_owner(tmp_path, monkeypatch, after_commit):
    store, service, receiver, _ = setup_service(tmp_path)
    other = AgentMessageService(store=store, runner_factory=receiver)
    assert await service.restore() == 0
    original = store.release_restore_lock
    entered, release = threading.Event(), threading.Event()

    def delayed():
        if after_commit:
            original()
        entered.set()
        assert release.wait(5)
        if not after_commit:
            original()

    monkeypatch.setattr(store, 'release_restore_lock', delayed)
    closing = asyncio.create_task(service.close())
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        if after_commit:
            assert await other.restore() == 0
            replacement = locks(store)
            assert replacement
        else:
            # Use the legacy bool API here: failed Service admission also
            # invokes release and would deliberately wait on this same gate.
            assert store.try_acquire_restore_lock() is False
        release.set()
        await closing
        if after_commit:
            assert locks(store) == replacement
    finally:
        release.set()
        monkeypatch.setattr(store, 'release_restore_lock', original)
        await asyncio.gather(service.close(), other.close())


async def test_release_failure_reports_pending_until_exact_retry(tmp_path, monkeypatch):
    store, service, _, _ = setup_service(tmp_path)
    assert await service.restore() == 0
    original = store.release_restore_lock

    def failed():
        raise sqlite3.OperationalError('synthetic release I/O failure')

    monkeypatch.setattr(store, 'release_restore_lock', failed)
    await service.close()
    assert service.get_health()['restore_lease_pending'] == 1 and locks(store)
    monkeypatch.setattr(store, 'release_restore_lock', original)
    await service.close()
    assert service.get_health().get('restore_lease_pending', 0) == 0 and locks(store) == []


async def test_actual_dispatch_task_factory_failure_leaves_no_pending_or_unawaited_coroutine(tmp_path):
    store, service, _, calls = setup_service(tmp_path)
    loop = asyncio.get_running_loop()
    original = loop.get_task_factory()
    rejected = []

    def factory(current_loop, coroutine, **kwargs):
        if getattr(getattr(coroutine, 'cr_code', None), 'co_name', '') == '_dispatch':
            rejected.append(coroutine)
            raise RuntimeError('synthetic dispatch task creation failure')
        if original:
            return original(current_loop, coroutine, **kwargs)
        return asyncio.Task(coroutine, loop=current_loop, **kwargs)

    loop.set_task_factory(factory)
    try:
        with pytest.raises(RuntimeError, match='task creation failure'):
            await send(service)
    finally:
        loop.set_task_factory(original)
        await service.close()
    assert len(rejected) == 1 and rejected[0].cr_frame is None
    assert store.get_entry('same').status == 'cancelled' and calls == []


@pytest.mark.parametrize('finished', [False, True])
async def test_post_save_spawn_failure_reports_other_service_winner(tmp_path, monkeypatch, finished):
    store, service, _, _ = setup_service(tmp_path)
    saved, release_save = asyncio.Event(), asyncio.Event()
    receiver_entered, release_receiver = asyncio.Event(), asyncio.Event()
    calls = []
    original = service._safe_save

    async def delayed(entry):
        token = await original(entry)
        saved.set()
        await release_save.wait()
        return token

    async def receiver(_name, _text, _context):
        calls.append('received')
        receiver_entered.set()
        await release_receiver.wait()
        yield Event(author='Receiver', content=Content(parts=[Part(text='winner completion')]))

    other = AgentMessageService(store=store, runner_factory=receiver)
    monkeypatch.setattr(service, '_safe_save', delayed)
    monkeypatch.setattr(service, '_spawn_dispatch', lambda *_args, **_kwargs: False)
    sending = asyncio.create_task(send(service))
    try:
        await asyncio.wait_for(saved.wait(), 5)
        assert await other.restore() == 1
        await asyncio.wait_for(receiver_entered.wait(), 5)
        if finished:
            release_receiver.set()
            await drain(other)
        expected = store.get_entry('same')
        release_save.set()
        result = await sending
        assert result['status'] == ('delivered' if finished else 'processing')
        assert store.get_entry('same') == expected
        assert calls == ['received']
    finally:
        release_save.set()
        release_receiver.set()
        await asyncio.gather(sending, return_exceptions=True)
        await asyncio.gather(service.close(), other.close())
