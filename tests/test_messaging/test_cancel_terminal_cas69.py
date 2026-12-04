"""Late public cancel must preserve an acknowledged SQLite terminal outcome."""
from __future__ import annotations

import asyncio
from dataclasses import asdict
from contextlib import closing
import sqlite3
import threading

import pytest

from soulbot.events import Content, Event, Part
from soulbot.messaging import AgentMessageService, SqliteMessageStore
from soulbot.messaging.message_entry import AgentMessageEntry, TerminalMessageUpdate


class ObservedStore(SqliteMessageStore):
    def __init__(self, path):
        self.arm_read = False
        self.read_started = threading.Event()
        self.release_read = threading.Event()
        self.snapshot_status = None
        self.commits = []
        super().__init__(str(path))

    def get_entry(self, entry_id):
        entry = super().get_entry(entry_id)
        if self.arm_read:
            self.arm_read = False
            self.snapshot_status = entry.status
            self.read_started.set()
            assert self.release_read.wait(5), 'fixture read-return barrier timed out'
        return entry

    def current(self, entry_id):
        return super().get_entry(entry_id)

    def update_entry(self, entry):
        result = super().update_entry(entry)
        self.commits.append(type(entry).__name__)
        return result


async def until(predicate):
    async def wait():
        while not predicate():
            await asyncio.sleep(.002)
    await asyncio.wait_for(wait(), timeout=5)


def fixture(tmp_path, kind):
    store = ObservedStore(tmp_path / 'messages.db')
    entered, release_receiver = asyncio.Event(), asyncio.Event()
    calls, cancellations = [], []

    async def receiver(_agent, _message, context):
        calls.append(context['entry_id'])
        entered.set()
        try:
            await release_receiver.wait()
            if kind == 'unknown':
                yield Event(author='Receiver', error_code='ACP_OUTCOME_UNKNOWN',
                            error_message='synthetic private diagnostic',
                            error_details={'request_may_have_started': True})
            else:
                yield Event(author='Receiver', content=Content(parts=[Part(text='acknowledged final')]))
        except asyncio.CancelledError:
            cancellations.append(True)
            raise

    service = AgentMessageService(store=store, runner_factory=receiver, is_known_agent=lambda _: True)
    return store, service, entered, release_receiver, calls, cancellations


async def send(service):
    return await service.send(from_agent='Sender', to_agent='Receiver', message_id='same',
                              aisop=[{'role': 'user', 'content': 'synthetic fixture'}])


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,expected', [('final', 'delivered'), ('unknown', 'failed')])
async def test_read_snapshot_race_returns_terminal_commit_and_preserves_all_facts(tmp_path, kind, expected):
    store, service, entered, release, calls, cancellations = fixture(tmp_path, kind)
    cancel = None
    try:
        await send(service)
        await asyncio.wait_for(entered.wait(), timeout=5)
        store.arm_read = True
        cancel = asyncio.create_task(service.cancel('same'))
        assert await asyncio.to_thread(store.read_started.wait, 5)
        assert store.snapshot_status == 'processing'
        release.set()
        await until(lambda: service.get_health()['in_flight_tasks'] == 0)
        before = asdict(store.current('same'))
        assert before['status'] == expected and store.commits == ['TerminalMessageUpdate']
        store.release_read.set()
        result = await asyncio.wait_for(cancel, timeout=5)
        assert result == {'entry_id': 'same', 'status': expected}
        assert asdict(store.current('same')) == before
        assert store.commits == ['TerminalMessageUpdate']
        if kind == 'unknown':
            assert before['error'] == 'ACP_OUTCOME_UNKNOWN; request_may_have_started=true'
        else:
            assert before['result'] == 'acknowledged final'
        assert calls == ['same'] and cancellations == []
        assert service.get_health()['status'] == 'ok'
    finally:
        store.release_read.set()
        release.set()
        if cancel is not None:
            await asyncio.gather(cancel, return_exceptions=True)
        await service.close(timeout=.1)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,expected', [('final', 'delivered'), ('unknown', 'failed')])
async def test_already_terminal_cancel_is_an_exact_idempotent_noop(tmp_path, kind, expected):
    store, service, entered, release, calls, cancellations = fixture(tmp_path, kind)
    try:
        await send(service)
        await asyncio.wait_for(entered.wait(), timeout=5)
        release.set()
        await until(lambda: service.get_health()['in_flight_tasks'] == 0)
        before = asdict(store.current('same'))
        assert await service.cancel('same') == {'entry_id': 'same', 'status': expected}
        assert asdict(store.current('same')) == before and calls == ['same'] and cancellations == []
    finally:
        release.set()
        await service.close(timeout=.1)


@pytest.mark.asyncio
async def test_real_inflight_cancel_still_cancels_and_drains_the_receiver(tmp_path):
    store, service, entered, release, calls, cancellations = fixture(tmp_path, 'final')
    try:
        await send(service)
        await asyncio.wait_for(entered.wait(), timeout=5)
        assert await service.cancel('same') == {'entry_id': 'same', 'status': 'cancelled'}
        row = store.current('same')
        assert row.status == 'cancelled' and row.error == 'cancelled'
        assert calls == ['same'] and cancellations == [True]
        assert service.get_health()['in_flight_tasks'] == 0
    finally:
        release.set()
        await service.close(timeout=.1)


@pytest.mark.parametrize('status', ['pending', 'processing', 'delivered', 'failed', 'cancelled'])
def test_store_cancellation_changes_only_nonterminal_status_and_time(tmp_path, status):
    store = SqliteMessageStore(str(tmp_path / 'direct.db'))
    entry = AgentMessageEntry(id='same', from_agent='Sender', to_agent='Receiver', status=status,
                              aisop=[{'role': 'user', 'content': 'request'}], created_at='original',
                              delivered_at='old-time', result='prior observed partial',
                              error='ACP_OUTCOME_UNKNOWN; request_may_have_started=true')
    store.save_entry(entry)
    before = asdict(store.get_entry('same'))
    result = store.cancel_entry('same')
    after = asdict(store.get_entry('same'))
    assert asdict(result) == after
    if status in ('pending', 'processing'):
        assert after['status'] == 'cancelled' and after['delivered_at'] != 'old-time'
        assert {k: v for k, v in after.items() if k not in {'status', 'delivered_at'}} == {
            k: v for k, v in before.items() if k not in {'status', 'delivered_at'}}
    else:
        assert after == before
    assert asdict(store.cancel_entry('same')) == after


def test_missing_store_cancel_does_not_create_any_row(tmp_path):
    store = SqliteMessageStore(str(tmp_path / 'missing.db'))
    assert store.cancel_entry('missing') is None and store.count() == 0


@pytest.mark.asyncio
async def test_pending_cancel_prevents_later_restore_without_receiver_dispatch(tmp_path):
    store = SqliteMessageStore(str(tmp_path / 'pending.db'))
    store.save_entry(AgentMessageEntry(id='same', from_agent='Sender', to_agent='Receiver'))
    calls = []

    async def receiver(*_args):
        calls.append(True)
        yield Event(author='Receiver', content=Content(parts=[Part(text='unexpected')]))

    service = AgentMessageService(store=store, runner_factory=receiver)
    assert await service.cancel('same') == {'entry_id': 'same', 'status': 'cancelled'}
    await service.close()
    restarted = AgentMessageService(store=store, runner_factory=receiver)
    try:
        assert await restarted.restore() == 0
        assert calls == [] and store.get_entry('same').status == 'cancelled'
    finally:
        await restarted.close()


@pytest.mark.asyncio
async def test_cancel_write_failure_rolls_back_and_never_reports_success(tmp_path):
    store = SqliteMessageStore(str(tmp_path / 'failure.db'))
    store.save_entry(AgentMessageEntry(id='same', from_agent='Sender', to_agent='Receiver'))
    before = asdict(store.get_entry('same'))
    with closing(sqlite3.connect(store._db_path)) as conn:
        conn.execute("CREATE TRIGGER blocked_cancel BEFORE UPDATE ON agent_messages "
                     "WHEN NEW.status='cancelled' BEGIN SELECT RAISE(ABORT,'fixture failure'); END")
        conn.commit()
    service = AgentMessageService(store=store)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            await service.cancel('same')
        assert asdict(store.get_entry('same')) == before
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_cancel_commit_acknowledgement_loss_is_explicit_and_repeated_cancel_is_safe(tmp_path, monkeypatch):
    store = SqliteMessageStore(str(tmp_path / 'ack.db'))
    store.save_entry(AgentMessageEntry(id='same', from_agent='Sender', to_agent='Receiver'))
    original = store.cancel_entry
    writes = []

    def lost_ack(entry_id):
        writes.append(entry_id)
        original(entry_id)
        raise RuntimeError('fixture lost COMMIT acknowledgement')

    monkeypatch.setattr(store, 'cancel_entry', lost_ack)
    service = AgentMessageService(store=store)
    try:
        with pytest.raises(RuntimeError):
            await service.cancel('same')
        before = asdict(store.get_entry('same'))
        assert before['status'] == 'cancelled'
        assert await service.cancel('same') == {'entry_id': 'same', 'status': 'cancelled'}
        assert asdict(store.get_entry('same')) == before and writes == ['same']
    finally:
        await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('commit_first', [False, True])
async def test_repeated_caller_cancellation_drains_the_owned_cancel_writer(tmp_path, monkeypatch, commit_first):
    store = SqliteMessageStore(str(tmp_path / 'drain.db'))
    store.save_entry(AgentMessageEntry(id='same', from_agent='Sender', to_agent='Receiver'))
    original = store.cancel_entry
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()

    def held(entry_id):
        try:
            result = original(entry_id) if commit_first else None
            entered.set()
            assert release.wait(5)
            return result if commit_first else original(entry_id)
        finally:
            finished.set()

    monkeypatch.setattr(store, 'cancel_entry', held)
    service = AgentMessageService(store=store)
    task = asyncio.create_task(service.cancel('same'))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        for _ in range(3):
            task.cancel()
            await asyncio.sleep(0)
        assert not task.done() and not finished.is_set()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5)
        assert finished.is_set() and store.get_entry('same').status == 'cancelled'
        assert await service.cancel('same') == {'entry_id': 'same', 'status': 'cancelled'}
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await service.close()


@pytest.mark.asyncio
async def test_pending_unknown_terminal_fact_is_not_recast_as_cancelled(tmp_path, monkeypatch):
    store, service, entered, release, calls, cancellations = fixture(tmp_path, 'unknown')
    original = store.update_entry

    def unavailable_terminal(entry):
        if isinstance(entry, TerminalMessageUpdate):
            raise sqlite3.OperationalError('fixture persistence unavailable')
        return original(entry)

    monkeypatch.setattr(store, 'update_entry', unavailable_terminal)
    try:
        await send(service)
        await asyncio.wait_for(entered.wait(), timeout=5)
        release.set()
        await until(lambda: service.get_health()['in_flight_tasks'] == 0)
        pending = service._pending_terminal_writes['same']
        assert pending.status == 'failed' and pending.error == 'ACP_OUTCOME_UNKNOWN; request_may_have_started=true'
        assert await service.cancel('same') == {'entry_id': 'same', 'status': 'processing',
                                               'error': 'terminal outcome persistence pending'}
        assert service._pending_terminal_writes['same'] is pending
        assert store.current('same').status == 'processing' and service.get_health()['status'] == 'degraded'
        monkeypatch.setattr(store, 'update_entry', original)
        assert await service.reconcile_terminal_statuses() == 1
        assert store.current('same').status == 'failed' and store.current('same').error == pending.error
        assert await service.cancel('same') == {'entry_id': 'same', 'status': 'failed'}
        assert calls == ['same'] and cancellations == []
    finally:
        release.set()
        monkeypatch.setattr(store, 'update_entry', original)
        await service.close(timeout=.1)


@pytest.mark.asyncio
async def test_row_disappearing_after_cancel_read_is_not_recreated_or_reported_cancelled(tmp_path):
    store = ObservedStore(tmp_path / 'removed.db')
    store.save_entry(AgentMessageEntry(id='same', from_agent='Sender', to_agent='Receiver'))
    store.arm_read = True
    service = AgentMessageService(store=store)
    task = asyncio.create_task(service.cancel('same'))
    try:
        assert await asyncio.to_thread(store.read_started.wait, 5)
        assert store.delete_entry('same') is True
        store.release_read.set()
        assert await task == {'entry_id': 'same', 'status': 'unknown', 'error': 'not found'}
        assert store.count() == 0
    finally:
        store.release_read.set()
        await asyncio.gather(task, return_exceptions=True)
        await service.close()


@pytest.mark.asyncio
async def test_actual_sqlite_writer_contention_keeps_loop_live_and_cancel_owned(tmp_path, monkeypatch):
    store = SqliteMessageStore(str(tmp_path / 'contention.db'))
    store.save_entry(AgentMessageEntry(id='same', from_agent='Sender', to_agent='Receiver'))
    entered, finished = threading.Event(), threading.Event()
    original = store.cancel_entry

    def observed(entry_id):
        entered.set()
        try:
            return original(entry_id)
        finally:
            finished.set()

    monkeypatch.setattr(store, 'cancel_entry', observed)
    service = AgentMessageService(store=store)
    with closing(sqlite3.connect(store._db_path)) as writer:
        writer.execute('BEGIN IMMEDIATE')
        task = asyncio.create_task(service.cancel('same'))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            for _ in range(3):
                task.cancel()
                await asyncio.sleep(0)
            # The loop can still execute this marker while the DB worker waits.
            marker = asyncio.Event()
            asyncio.get_running_loop().call_soon(marker.set)
            await asyncio.wait_for(marker.wait(), timeout=5)
            assert not task.done() and not finished.is_set()
            assert store.get_entry('same').status == 'pending'
            writer.commit()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=5)
            assert finished.is_set() and store.get_entry('same').status == 'cancelled'
        finally:
            writer.rollback()
            await asyncio.gather(task, return_exceptions=True)
            await service.close()
