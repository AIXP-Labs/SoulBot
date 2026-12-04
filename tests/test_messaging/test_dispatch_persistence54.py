"""A receiver may start only after an acknowledged durable execution claim."""
from __future__ import annotations

import asyncio
from contextlib import closing
import sqlite3
import threading

import pytest

from soulbot.events import Content, Event, Part
from soulbot.messaging import AgentMessageService, SqliteMessageStore
from soulbot.messaging.message_entry import AgentMessageEntry, TerminalMessageUpdate


async def drain(service):
    tasks = list(service._tasks.values())
    if tasks:
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=5)


def fixture(tmp_path, kind='final', reply_mode='none'):
    store = SqliteMessageStore(str(tmp_path / 'messages.db'))
    calls, emitted = [], []

    async def receiver(_name, _message, context):
        calls.append(context['entry_id'])
        if kind == 'unknown':
            yield Event(author='Receiver', error_code='ACP_OUTCOME_UNKNOWN',
                        error_message='PRIVATE diagnostic', error_details={'request_may_have_started': True})
        else:
            yield Event(author='Receiver', content=Content(parts=[Part(text='synthetic final')]))

    service = AgentMessageService(store=store, runner_factory=receiver, is_known_agent=lambda _: True)
    service._emit = lambda name, data: emitted.append((name, data))
    return store, service, calls, emitted


async def send(service, message_id='same-message', reply_mode='none'):
    return await service.send(from_agent='Sender', to_agent='Receiver', message_id=message_id,
                              reply_mode=reply_mode, aisop=[{'role': 'user', 'content': 'fixture'}])


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['final', 'unknown'])
@pytest.mark.parametrize('all_updates', [False, True])
async def test_processing_write_failure_never_enters_receiver_or_replays_it(tmp_path, kind, all_updates):
    store, service, calls, _ = fixture(tmp_path, kind)
    await service.restore()
    condition = '' if all_updates else "WHEN NEW.status='processing'"
    with closing(sqlite3.connect(store._db_path)) as conn:
        conn.execute(f"CREATE TRIGGER blocked_update BEFORE UPDATE ON agent_messages {condition} "
                     "BEGIN SELECT RAISE(ABORT,'synthetic storage write failure'); END")
        conn.commit()
    await send(service)
    await drain(service)
    assert calls == []
    assert service.get_health()['status'] == 'degraded'
    with closing(sqlite3.connect(store._db_path)) as conn:
        conn.execute('DROP TRIGGER blocked_update')
        conn.commit()
    await service.close()
    restarted = AgentMessageService(store=store, runner_factory=service._runner_factory, is_known_agent=lambda _: True)
    try:
        await restarted.restore()
        await drain(restarted)
        assert len(calls) <= 1
        assert len(set(calls)) == len(calls)
    finally:
        await restarted.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,expected', [('final', 'delivered'), ('unknown', 'failed')])
async def test_healthy_typed_outcome_stays_durable_without_receiver_replay(tmp_path, kind, expected):
    store, service, calls, _ = fixture(tmp_path, kind)
    await service.restore()
    await send(service)
    await drain(service)
    assert store.get_entry('same-message').status == expected
    if kind == 'unknown':
        assert store.get_entry('same-message').error == 'ACP_OUTCOME_UNKNOWN; request_may_have_started=true'
    await service.close()
    restarted = AgentMessageService(store=store, runner_factory=service._runner_factory)
    await restarted.restore()
    await drain(restarted)
    assert calls == ['same-message']
    await restarted.close()


@pytest.mark.asyncio
async def test_claim_commit_acknowledgement_loss_does_not_authorize_receiver(tmp_path, monkeypatch):
    store, service, calls, _ = fixture(tmp_path)
    await service.restore()
    original = store.claim_entry

    def lost_ack(entry_id):
        assert original(entry_id) is True
        raise RuntimeError('PRIVATE claim acknowledgement lost')

    monkeypatch.setattr(store, 'claim_entry', lost_ack)
    await send(service)
    await drain(service)
    assert calls == []
    assert store.get_entry('same-message').status == 'processing'
    assert service.get_health()['claim_persistence_failures'] == 1
    monkeypatch.setattr(store, 'claim_entry', original)
    await service.close()
    restarted = AgentMessageService(store=store, runner_factory=service._runner_factory)
    await restarted.restore()
    await drain(restarted)
    assert store.get_entry('same-message').status == 'failed'
    assert calls == []
    await restarted.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('commit_first', [False, True])
async def test_cancel_drains_claim_worker_before_terminal_status(tmp_path, monkeypatch, commit_first):
    store, service, calls, _ = fixture(tmp_path)
    started, release = threading.Event(), threading.Event()
    original = store.claim_entry

    def delayed(entry_id):
        result = original(entry_id) if commit_first else None
        started.set()
        assert release.wait(5)
        return result if commit_first else original(entry_id)

    monkeypatch.setattr(store, 'claim_entry', delayed)
    await send(service)
    assert await asyncio.to_thread(started.wait, 5)
    cancelled = asyncio.create_task(service.cancel('same-message'))
    dispatch = service._tasks['same-message']

    async def cancellation_received():
        while dispatch.cancelling() == 0:
            await asyncio.sleep(0)

    await asyncio.wait_for(cancellation_received(), timeout=5)
    assert not cancelled.done() and calls == []
    release.set()
    result = await asyncio.wait_for(cancelled, timeout=5)
    assert result['status'] == 'cancelled'
    assert store.get_entry('same-message').status == 'cancelled'
    assert calls == []
    await service.close()
    assert not service._tasks


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,expected', [('final', 'delivered'), ('unknown', 'failed')])
async def test_terminal_write_failure_reconciles_only_state_not_receiver(tmp_path, monkeypatch, kind, expected):
    store, service, calls, events = fixture(tmp_path, kind)
    await service.restore()
    original = store.update_entry

    def blocked(entry):
        raise sqlite3.OperationalError('synthetic disk I/O error')

    monkeypatch.setattr(store, 'update_entry', blocked)
    await send(service)
    await drain(service)
    assert calls == ['same-message'] and store.get_entry('same-message').status == 'processing'
    health = service.get_health()
    assert health['status'] == 'degraded' and health['pending_terminal_writes'] == 1
    assert not any(name == 'agent.message.delivered' for name, _ in events)
    assert any(name == 'agent.message.persistence_failed' for name, _ in events)
    monkeypatch.setattr(store, 'update_entry', original)
    assert await service.reconcile_terminal_statuses() == 1
    assert await service.reconcile_terminal_statuses() == 0
    assert calls == ['same-message'] and store.get_entry('same-message').status == expected
    assert service.get_health().get('pending_terminal_writes', 0) == 0
    await service.close()
    restarted = AgentMessageService(store=store, runner_factory=service._runner_factory)
    await restarted.restore()
    await drain(restarted)
    assert calls == ['same-message']
    await restarted.close()


@pytest.mark.asyncio
async def test_callback_waits_for_parent_terminal_confirmation(tmp_path, monkeypatch):
    store, service, calls, events = fixture(tmp_path)
    original = store.update_entry

    def blocked(entry):
        if entry.id == 'same-message':
            raise sqlite3.OperationalError('synthetic disk I/O error')
        return original(entry)

    monkeypatch.setattr(store, 'update_entry', blocked)
    await send(service, reply_mode='callback')
    await drain(service)
    assert calls == ['same-message'] and store.count() == 1
    monkeypatch.setattr(store, 'update_entry', original)
    assert await service.reconcile_terminal_statuses() == 1
    await drain(service)
    assert calls.count('same-message') == 1 and len(calls) == 2
    assert store.count() == 2
    assert await service.reconcile_terminal_statuses() == 0
    await service.close()


@pytest.mark.asyncio
async def test_terminal_pending_payload_is_bounded_and_contains_no_request_body(tmp_path, monkeypatch):
    store, service, calls, _ = fixture(tmp_path)
    service.MAX_PENDING_TERMINAL_WRITES = 2
    original = store.update_entry

    def blocked(_entry):
        raise sqlite3.OperationalError('synthetic disk I/O error')

    monkeypatch.setattr(store, 'update_entry', blocked)
    for number in range(3):
        await send(service, f'message-{number}')
    await drain(service)
    assert len(calls) == 3
    assert len(service._pending_terminal_writes) == 2
    assert service.get_health()['terminal_persistence_overflow'] == 1
    assert all(not hasattr(item, 'aisop') and len(item.result or '') <= service.RESULT_MAX_CHARS
               for item in service._pending_terminal_writes.values())
    monkeypatch.setattr(store, 'update_entry', original)
    assert await service.reconcile_terminal_statuses() == 2
    await service.close()
    restarted = AgentMessageService(store=store, runner_factory=service._runner_factory)
    await restarted.restore()
    await drain(restarted)
    assert len(calls) == 3  # Overflow remains durable PROCESSING; never a replayable PENDING.
    await restarted.close()


@pytest.mark.asyncio
async def test_claim_conflict_does_not_override_existing_cancelled_row(tmp_path, monkeypatch):
    store, service, calls, _ = fixture(tmp_path)
    original = store.claim_entry

    def concurrent_cancel(entry_id):
        row = store.get_entry(entry_id)
        row.status = 'cancelled'
        store.update_entry(row)
        return original(entry_id)

    monkeypatch.setattr(store, 'claim_entry', concurrent_cancel)
    await send(service)
    await drain(service)
    assert calls == [] and store.get_entry('same-message').status == 'cancelled'
    assert service.get_health().get('pending_terminal_writes', 0) == 0
    await service.close()


@pytest.mark.asyncio
async def test_terminal_ack_loss_is_confirmed_without_reentering_receiver(tmp_path, monkeypatch):
    store, service, calls, events = fixture(tmp_path)
    original = store.update_entry

    def ack_lost(entry):
        original(entry)
        raise RuntimeError('PRIVATE terminal acknowledgement lost')

    monkeypatch.setattr(store, 'update_entry', ack_lost)
    await send(service)
    await drain(service)
    assert calls == ['same-message'] and store.get_entry('same-message').status == 'delivered'
    assert service.get_health().get('pending_terminal_writes', 0) == 0
    assert sum(name == 'agent.message.delivered' for name, _ in events) == 1
    await service.close()


@pytest.mark.asyncio
async def test_real_sqlite_claim_compare_and_set_allows_only_one_winner(tmp_path):
    store = SqliteMessageStore(str(tmp_path / 'claim.db'))
    store.save_entry(AgentMessageEntry(id='claim-once', from_agent='Sender', to_agent='Receiver'))
    values = await asyncio.gather(*(asyncio.to_thread(store.claim_entry, 'claim-once') for _ in range(2)))
    assert sorted(values) == [False, True]
    assert store.get_entry('claim-once').status == 'processing'


@pytest.mark.asyncio
async def test_claim_busy_retry_exhaustion_never_dispatches(tmp_path, monkeypatch):
    store, service, calls, _ = fixture(tmp_path)
    original = store.claim_entry
    attempts = []
    service.SAVE_RETRY_BASE_DELAY = 0

    def busy(entry_id):
        attempts.append(entry_id)
        raise sqlite3.OperationalError('database is locked')

    monkeypatch.setattr(store, 'claim_entry', busy)
    await send(service)
    await drain(service)
    assert len(attempts) == service.SAVE_RETRY_ATTEMPTS
    assert calls == [] and store.get_entry('same-message').status == 'pending'
    assert service.get_health()['claim_persistence_failures'] == 1
    monkeypatch.setattr(store, 'claim_entry', original)
    await service.close()


@pytest.mark.asyncio
async def test_close_drains_inflight_claim_and_never_dispatches_late(tmp_path, monkeypatch):
    store, service, calls, _ = fixture(tmp_path)
    started, release = threading.Event(), threading.Event()
    original = store.claim_entry

    def delayed(entry_id):
        started.set()
        assert release.wait(5)
        return original(entry_id)

    monkeypatch.setattr(store, 'claim_entry', delayed)
    await send(service)
    assert await asyncio.to_thread(started.wait, 5)
    dispatch = service._tasks['same-message']
    closing = asyncio.create_task(service.close(timeout=0))

    async def cancellation_received():
        while dispatch.cancelling() == 0:
            await asyncio.sleep(0)

    await asyncio.wait_for(cancellation_received(), timeout=5)
    assert not closing.done() and calls == []
    release.set()
    await asyncio.wait_for(closing, timeout=5)
    assert store.get_entry('same-message').status == 'cancelled'
    assert calls == [] and not service._tasks


@pytest.mark.asyncio
async def test_reconciliation_read_failure_retains_terminal_responsibility(tmp_path, monkeypatch):
    store, service, calls, events = fixture(tmp_path)
    original_update, original_get = store.update_entry, store.get_entry

    def blocked(_entry):
        raise sqlite3.OperationalError('synthetic disk I/O error')

    monkeypatch.setattr(store, 'update_entry', blocked)
    await send(service)
    await drain(service)
    monkeypatch.setattr(store, 'update_entry', original_update)

    def failed_read(_entry_id):
        raise sqlite3.OperationalError('synthetic read failure')

    monkeypatch.setattr(store, 'get_entry', failed_read)
    assert await service.reconcile_terminal_statuses() == 0
    assert len(service._pending_terminal_writes) == 1 and calls == ['same-message']
    assert not any(name == 'agent.message.delivered' for name, _ in events)
    monkeypatch.setattr(store, 'get_entry', original_get)
    assert await service.reconcile_terminal_statuses() == 1
    assert len(service._pending_terminal_writes) == 0 and calls == ['same-message']
    assert sum(name == 'agent.message.delivered' for name, _ in events) == 1
    await service.close()


@pytest.mark.asyncio
async def test_unreconciled_typed_unknown_is_not_automatically_replayed_after_restart(tmp_path, monkeypatch):
    store, service, calls, _ = fixture(tmp_path, 'unknown')
    await service.restore()
    original = store.update_entry

    def blocked(_entry):
        raise sqlite3.OperationalError('synthetic disk I/O error')

    monkeypatch.setattr(store, 'update_entry', blocked)
    await send(service)
    await drain(service)
    assert store.get_entry('same-message').status == 'processing' and calls == ['same-message']
    await service.close()  # Storage is still broken, so its one terminal-only retry also fails.
    assert len(service._pending_terminal_writes) == 1
    monkeypatch.setattr(store, 'update_entry', original)
    restarted = AgentMessageService(store=store, runner_factory=service._runner_factory)
    try:
        assert await restarted.restore() == 0
        await drain(restarted)
        row = store.get_entry('same-message')
        assert row.status == 'failed' and row.error == 'shutdown_or_crash'
        assert calls == ['same-message']
    finally:
        await restarted.close()


def test_terminal_patch_never_overwrites_concurrent_cancel(tmp_path):
    store = SqliteMessageStore(str(tmp_path / 'cancel.db'))
    store.save_entry(AgentMessageEntry(id='cancelled', from_agent='Sender', to_agent='Receiver'))
    assert store.claim_entry('cancelled') is True
    row = store.get_entry('cancelled')
    row.status = 'cancelled'
    store.update_entry(row)
    patch = TerminalMessageUpdate('cancelled', 'delivered', None, 'late final', None)
    with pytest.raises(RuntimeError, match='conflicts'):
        store.update_entry(patch)
    assert store.get_entry('cancelled').status == 'cancelled'
