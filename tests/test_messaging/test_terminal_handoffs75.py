"""Terminal winners and live execution claims survive Host service handoffs."""
from __future__ import annotations

import asyncio
from contextlib import closing
from dataclasses import asdict
import sqlite3
import threading
import os
import subprocess
import sys
import uuid

import pytest

from soulbot.events import Content, Event, Part
from soulbot.messaging import AgentMessageService, SqliteMessageStore
from soulbot.messaging.message_entry import AgentMessageEntry


async def drain(service):
    await asyncio.gather(*list(service._tasks.values()), return_exceptions=True)
    await asyncio.sleep(0)


def services(tmp_path, kind):
    first_store = SqliteMessageStore(str(tmp_path / 'messages.db'))
    second_store = SqliteMessageStore(first_store._db_path)
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def receiver(_name, _text, context):
        calls.append(context['entry_id'])
        entered.set()
        await release.wait()
        if kind == 'unknown':
            yield Event(author='Receiver', error_code='ACP_OUTCOME_UNKNOWN',
                        error_details={'request_may_have_started': True})
        else:
            yield Event(author='Receiver', content=Content(parts=[Part(text='committed synthetic result')]))

    first = AgentMessageService(store=first_store, runner_factory=receiver)
    second = AgentMessageService(store=second_store, runner_factory=receiver)
    return first_store, second_store, first, second, entered, release, calls


async def send(service):
    return await service.send(from_agent='Sender', to_agent='Receiver', aisop=[], message_id='one')


def assert_no_restore_lease(store):
    with closing(sqlite3.connect(store._db_path)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM agent_messages_locks WHERE name='restore'").fetchone()[0] == 0


@pytest.mark.parametrize('shape', ['legacy_crash', 'terminal_before_read', 'cancel', 'final', 'unknown'])
async def test_original_recovery_terminal_winner_controls(tmp_path, monkeypatch, shape):
    a_store, b_store, a, b, entered, receiver_release, calls = services(tmp_path, shape)
    before_read, allow_read, snapshot_ready, allow_return = (threading.Event() for _ in range(4))
    restoring = None
    try:
        if shape in ('legacy_crash', 'cancel'):
            a_store.save_entry(AgentMessageEntry(id='one', from_agent='Sender', to_agent='Receiver',
                                               status='processing', aisop=[]))
        if shape == 'legacy_crash':
            assert await a.restore() == 0
            row = a_store.get_entry('one')
            assert row.status == 'failed' and row.error == 'shutdown_or_crash' and calls == []
            return
        if shape == 'terminal_before_read':
            assert await b.restore() == 0
            await send(b)
            await asyncio.wait_for(entered.wait(), 5)
            receiver_release.set()
            await drain(b)
            before = asdict(b_store.get_entry('one'))
            await b.close()
            assert await a.restore() == 0
            assert asdict(a_store.get_entry('one')) == before
            assert calls == ['one']
            return

        original_list = a_store.list_entries

        def observed(*args, **kwargs):
            if kwargs.get('status') == 'processing':
                before_read.set()
                assert allow_read.wait(5)
                rows = original_list(*args, **kwargs)
                assert [row.id for row in rows] == ['one']
                snapshot_ready.set()
                assert allow_return.wait(5)
                return rows
            return original_list(*args, **kwargs)

        monkeypatch.setattr(a_store, 'list_entries', observed)
        restoring = asyncio.create_task(a.restore())
        assert await asyncio.to_thread(before_read.wait, 5)
        assert await b.restore() == 0
        if shape != 'cancel':
            await send(b)
            await asyncio.wait_for(entered.wait(), 5)
        allow_read.set()
        assert await asyncio.to_thread(snapshot_ready.wait, 5)
        if shape == 'cancel':
            assert (await b.cancel('one'))['status'] == 'cancelled'
        else:
            receiver_release.set()
            await drain(b)
        before = asdict(b_store.get_entry('one'))
        assert before['status'] == {'cancel': 'cancelled', 'final': 'delivered', 'unknown': 'failed'}[shape]
        if shape == 'unknown':
            assert before['error'] == 'ACP_OUTCOME_UNKNOWN; request_may_have_started=true'
        allow_return.set()
        assert await asyncio.wait_for(restoring, 5) == 0
        assert asdict(a_store.get_entry('one')) == before
        assert calls == ([] if shape == 'cancel' else ['one'])
    finally:
        allow_read.set()
        allow_return.set()
        receiver_release.set()
        if restoring is not None:
            await asyncio.gather(restoring, return_exceptions=True)
        await asyncio.gather(a.close(), b.close())
    assert_no_restore_lease(a_store)


@pytest.mark.parametrize('kind', ['final', 'unknown'])
async def test_recovery_does_not_relabel_a_live_receiver_as_crashed(tmp_path, monkeypatch, kind):
    a_store, b_store, a, b, entered, release, calls = services(tmp_path, kind)
    before_read, allow_read = threading.Event(), threading.Event()
    original = a_store.list_entries

    def observe(*args, **kwargs):
        if kwargs.get('status') == 'processing':
            before_read.set()
            assert allow_read.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(a_store, 'list_entries', observe)
    restoring = asyncio.create_task(a.restore())
    try:
        assert await asyncio.to_thread(before_read.wait, 5)
        assert await b.restore() == 0
        await send(b)
        await asyncio.wait_for(entered.wait(), 5)
        processing = asdict(b_store.get_entry('one'))
        allow_read.set()
        assert await restoring == 0
        assert asdict(a_store.get_entry('one')) == processing
        assert processing['status'] == 'processing' and calls == ['one']
        release.set()
        await drain(b)
        assert b_store.get_entry('one').status == ('delivered' if kind == 'final' else 'failed')
    finally:
        allow_read.set()
        release.set()
        await asyncio.gather(restoring, return_exceptions=True)
        await asyncio.gather(a.close(), b.close())


async def test_closed_sender_reports_processing_handoff_without_cancelling_it(tmp_path, monkeypatch):
    a_store, b_store, a, b, entered, release, calls = services(tmp_path, 'final')
    saved, allow_return = asyncio.Event(), asyncio.Event()
    original = a._safe_save

    async def observe(entry):
        token = await original(entry)
        saved.set()
        await allow_return.wait()
        return token

    monkeypatch.setattr(a, '_safe_save', observe)
    sending = asyncio.create_task(send(a))
    try:
        await asyncio.wait_for(saved.wait(), 5)
        await a.close()
        assert await b.restore() == 1
        await asyncio.wait_for(entered.wait(), 5)
        before = asdict(b_store.get_entry('one'))
        allow_return.set()
        assert await sending == {'message_id': 'one', 'status': 'processing', 'depth': 0}
        assert asdict(a_store.get_entry('one')) == before and before['status'] == 'processing'
        release.set()
        await drain(b)
        assert b_store.get_entry('one').status == 'delivered' and calls == ['one']
    finally:
        allow_return.set()
        release.set()
        await asyncio.gather(sending, return_exceptions=True)
        await asyncio.gather(a.close(), b.close())


@pytest.mark.parametrize('operation', ['recovery', 'shutdown'])
def test_old_admission_cannot_change_identical_recreated_id(tmp_path, operation):
    store = SqliteMessageStore(str(tmp_path / 'messages.db'))
    entry = AgentMessageEntry(id='one', from_agent='Sender', to_agent='Receiver',
                              status='processing' if operation == 'recovery' else 'pending')
    old = store.save_entry(entry)
    assert store.delete_entry('one')
    new = store.save_entry(entry)
    assert old != new
    before = asdict(store.get_entry('one'))
    with pytest.raises(RuntimeError, match='replaced'):
        if operation == 'recovery':
            store.recover_processing(entry, old)
        else:
            store.cancel_pending_admission(entry, old)
    assert asdict(store.get_entry('one')) == before


def execution_rows(store):
    with closing(sqlite3.connect(store._db_path)) as connection:
        return connection.execute("SELECT name,holder_pid FROM agent_messages_locks "
                                  "WHERE name LIKE 'message.execution.v1:%'").fetchall()


def test_old_owner_release_and_stale_claim_do_not_touch_new_admission(tmp_path):
    store = SqliteMessageStore(str(tmp_path / 'messages.db'))
    entry = AgentMessageEntry(id='one', from_agent='Sender', to_agent='Receiver')
    old = store.save_entry(entry)
    first_owner, next_owner, first_claim, next_claim = (uuid.uuid4().hex for _ in range(4))
    assert store.delete_entry('one')
    new = store.save_entry(entry)
    assert store.claim_entry_owned(entry, old, first_owner, first_claim) is False
    assert store.claim_entry_owned(entry, new, next_owner, next_claim) is True
    before = execution_rows(store)
    store.retire_execution_claim(entry, old, first_owner, first_claim)
    store.retire_owner_claims(first_owner)
    assert execution_rows(store) == before and before[0][1] == os.getpid()
    assert store.delete_entry('one') is False
    winner, recovered = store.recover_processing(entry, new)
    assert not recovered and winner.status == 'processing'
    store.retire_execution_claim(entry, new, next_owner, next_claim)
    winner, recovered = store.recover_processing(entry, new)
    assert recovered and winner.status == 'failed' and execution_rows(store) == []
    assert store.delete_entry('one')
    with closing(sqlite3.connect(store._db_path)) as connection:
        assert connection.execute('SELECT COUNT(*) FROM agent_messages_locks').fetchone()[0] == 0


@pytest.mark.parametrize('uncertain', [False, True])
def test_live_or_unknown_process_owner_is_never_recovered(tmp_path, monkeypatch, uncertain):
    from soulbot.messaging import sqlite_store as module
    store = SqliteMessageStore(str(tmp_path / 'messages.db'))
    entry = AgentMessageEntry(id='one', from_agent='Sender', to_agent='Receiver')
    admission = store.save_entry(entry)
    owner, claim = uuid.uuid4().hex, uuid.uuid4().hex
    assert store.claim_entry_owned(entry, admission, owner, claim)
    if uncertain:
        def unreadable(_pid):
            raise OSError('synthetic inaccessible process metadata')
        monkeypatch.setattr(module, '_pid_is_alive', unreadable)
    before = asdict(store.get_entry('one'))
    row, recovered = store.recover_processing(entry, admission)
    assert not recovered and asdict(row) == before and store.delete_entry('one') is False
    store.retire_execution_claim(entry, admission, owner, claim)
    assert store.recover_processing(entry, admission)[1] is True


def test_actual_exited_process_claim_can_be_recovered_without_replay(tmp_path):
    store = SqliteMessageStore(str(tmp_path / 'messages.db'))
    entry = AgentMessageEntry(id='one', from_agent='Sender', to_agent='Receiver')
    admission = store.save_entry(entry)
    code = (
        'import os,sys,uuid; from soulbot.messaging import SqliteMessageStore; '
        's=SqliteMessageStore(sys.argv[1]); e=s.get_entry("one"); '
        'assert s.claim_entry_owned(e,sys.argv[2],uuid.uuid4().hex,uuid.uuid4().hex); print(os.getpid())'
    )
    child = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', code, store._db_path, admission],
                           cwd=tmp_path, capture_output=True, text=True, check=True)
    assert execution_rows(store)[0][1] == int(child.stdout.strip())
    result, recovered = store.recover_processing(entry, admission)
    assert recovered and result.error == 'shutdown_or_crash' and execution_rows(store) == []


async def test_shared_store_closing_other_service_does_not_retire_live_claim(tmp_path):
    store, _, a, original_b, entered, release, calls = services(tmp_path, 'final')
    b = AgentMessageService(store=store, runner_factory=original_b._runner_factory)
    c = AgentMessageService(store=SqliteMessageStore(store._db_path), runner_factory=original_b._runner_factory)
    try:
        assert a._execution_owner != b._execution_owner
        assert await a.restore() == 0 and await b.restore() == 0
        await send(b)
        await asyncio.wait_for(entered.wait(), 5)
        before = execution_rows(store)
        await a.close()
        assert execution_rows(store) == before
        assert await c.restore() == 0
        assert store.get_entry('one').status == 'processing'
        release.set()
        await drain(b)
        assert store.get_entry('one').status == 'delivered' and calls == ['one']
    finally:
        release.set()
        await asyncio.gather(a.close(), b.close(), c.close(), original_b.close())


@pytest.mark.parametrize('cancel_receiver', [False, True])
async def test_retire_write_failure_keeps_claim_until_owner_close(tmp_path, monkeypatch, cancel_receiver):
    store, _, service, other, entered, release, calls = services(tmp_path, 'final')
    def fail(*_args):
        raise sqlite3.OperationalError('synthetic execution retire I/O failure')
    monkeypatch.setattr(store, 'retire_execution_claim', fail)
    await send(service)
    await asyncio.wait_for(entered.wait(), 5)
    dispatch = service._tasks['one']
    if cancel_receiver:
        assert (await service.cancel('one'))['status'] == 'cancelled'
        assert dispatch.cancelled()
    else:
        release.set()
        await drain(service)
        assert store.get_entry('one').status == 'delivered'
    assert calls == ['one'] and service._terminal_contexts == {}
    assert execution_rows(store) and all(pid == os.getpid() for _name, pid in execution_rows(store))
    await asyncio.gather(service.close(), other.close())
    assert all(pid == 0 for _name, pid in execution_rows(store))
    service.RETENTION_DAYS = 0
    assert service.cleanup() == 1 and execution_rows(store) == []


async def test_normalized_trace_carrier_roundtrips_through_snapshot_and_restore(tmp_path):
    store, _, service, other, entered, release, calls = services(tmp_path, 'final')
    entry = AgentMessageEntry(id='one', from_agent='Sender', to_agent='Receiver',
        otel_headers={'TraceParent': '00-' + '1' * 32 + '-' + '2' * 16 + '-01', 'ignored': 'discard'})
    token = store.save_entry(entry)
    rows = store.list_entries(status='pending')
    assert store.snapshot_admission(rows, rows[0]) == token
    assert list(rows[0].otel_headers) == ['traceparent']
    assert await service.restore() == 1
    await asyncio.wait_for(entered.wait(), 5)
    release.set()
    await drain(service)
    assert store.get_entry('one').status == 'delivered' and calls == ['one']
    await asyncio.gather(service.close(), other.close())


async def test_stopped_foreign_loop_cannot_retire_a_resumable_receiver(tmp_path):
    store = SqliteMessageStore(str(tmp_path / 'messages.db'))
    entered, paused, resume, running_again = (threading.Event() for _ in range(4))
    calls = []

    async def receiver(_name, _message, context):
        calls.append(context['entry_id'])
        entered.set()
        await asyncio.Event().wait()
        yield Event(author='Receiver', content=Content(parts=[Part(text='unreachable')]))

    service = AgentMessageService(store=store, runner_factory=receiver)
    other = AgentMessageService(store=SqliteMessageStore(store._db_path), runner_factory=receiver)
    owner = asyncio.new_event_loop()

    def run_owner():
        asyncio.set_event_loop(owner)
        owner.run_forever()
        paused.set()
        assert resume.wait(10)
        owner.call_soon(running_again.set)
        owner.run_forever()
        owner.close()

    thread = threading.Thread(target=run_owner, daemon=True)
    thread.start()
    async def setup():
        assert await service.restore() == 0
        return await send(service)
    submitted = asyncio.run_coroutine_threadsafe(setup(), owner)
    try:
        await asyncio.wrap_future(submitted)
        assert await asyncio.to_thread(entered.wait, 5)
        owner.call_soon_threadsafe(owner.stop)
        assert await asyncio.to_thread(paused.wait, 5)
        before = execution_rows(store)
        with pytest.raises(RuntimeError, match='owner loop stopped'):
            await service.close(timeout=0)
        assert execution_rows(store) == before and service._tasks
        assert await other.restore() == 0 and store.get_entry('one').status == 'processing'
        resume.set()
        assert await asyncio.to_thread(running_again.wait, 5)
        await service.close(timeout=0)
        assert service._tasks == {} and store.get_entry('one').status == 'cancelled'
        assert calls == ['one']
    finally:
        resume.set()
        assert await asyncio.to_thread(running_again.wait, 5)
        await service.close(timeout=0)
        await other.close()
        owner.call_soon_threadsafe(owner.stop)
        await asyncio.to_thread(thread.join, 5)
    assert not thread.is_alive()


async def test_remote_cancel_and_cleanup_keep_claim_until_iterator_finally_drains(tmp_path):
    store = SqliteMessageStore(str(tmp_path / 'messages.db'))
    entered, cleanup_entered, finish_cleanup = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = []

    async def receiver(_name, _message, context):
        calls.append(context['entry_id'])
        entered.set()
        try:
            await asyncio.Event().wait()
            yield Event(author='Receiver')
        finally:
            cleanup_entered.set()
            await finish_cleanup.wait()

    owner = AgentMessageService(store=store, runner_factory=receiver)
    remote = AgentMessageService(store=SqliteMessageStore(store._db_path), runner_factory=receiver)
    closing = None
    try:
        assert await owner.restore() == 0 and await remote.restore() == 0
        await send(owner)
        await asyncio.wait_for(entered.wait(), 5)
        assert (await remote.cancel('one'))['status'] == 'cancelled'
        before = execution_rows(store)
        owner.RETENTION_DAYS = 0
        assert owner.cleanup() == 0 and store.delete_entry('one') is False
        closing = asyncio.create_task(owner.close(timeout=0))
        await asyncio.wait_for(cleanup_entered.wait(), 5)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(closing), .05)
        assert execution_rows(store) == before and all(pid > 0 for _name, pid in before)
        finish_cleanup.set()
        await closing
        assert calls == ['one'] and all(pid == 0 for _name, pid in execution_rows(store))
        assert owner.cleanup() == 1 and execution_rows(store) == []
    finally:
        finish_cleanup.set()
        if closing:
            await closing
        await asyncio.gather(owner.close(timeout=0), remote.close())


async def test_cancelled_dispatch_retire_failure_does_not_mask_original_cancel(tmp_path, monkeypatch):
    store, _, service, other, entered, release, calls = services(tmp_path, 'final')
    retire_entered, allow_retire = threading.Event(), threading.Event()

    def failed_retire(*_args):
        retire_entered.set()
        assert allow_retire.wait(5)
        raise sqlite3.OperationalError('synthetic retire failure after cancellation')

    monkeypatch.setattr(store, 'retire_execution_claim', failed_retire)
    await send(service)
    await asyncio.wait_for(entered.wait(), 5)
    dispatch = service._tasks['one']
    cancelling = asyncio.create_task(service.cancel('one'))
    try:
        assert await asyncio.to_thread(retire_entered.wait, 5)
        cancelling.cancel()
        await asyncio.sleep(0)
        cancelling.cancel()
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(cancelling), .05)
    finally:
        allow_retire.set()
    with pytest.raises(asyncio.CancelledError):
        await cancelling
    assert dispatch.cancelled() and service._terminal_contexts == {} and calls == ['one']
    assert store.get_entry('one').status == 'cancelled'
    await asyncio.gather(service.close(), other.close())
    assert all(pid == 0 for _name, pid in execution_rows(store))


def test_metadata_prefix_queries_are_indexed_and_do_not_delete_adjacent_names(tmp_path):
    from soulbot.messaging import sqlite_store as module
    store = SqliteMessageStore(str(tmp_path / 'messages.db'))
    first = AgentMessageEntry(id='one', from_agent='Sender', to_agent='Receiver')
    second = AgentMessageEntry(id='two', from_agent='Sender', to_agent='Receiver')
    store.save_entry(first)
    store.save_entry(second)
    prefix = module._ADMISSION_PREFIX + module._id_digest(first.id) + ':'
    lower, upper = module._prefix_range(prefix)
    with closing(sqlite3.connect(store._db_path)) as connection:
        connection.execute('INSERT INTO agent_messages_locks VALUES (?,?,?)', (upper, 0, 0))
        connection.commit()
        plan = connection.execute('EXPLAIN QUERY PLAN SELECT name FROM agent_messages_locks '
                                  'WHERE name>=? AND name<?', (lower, upper)).fetchall()
        assert any('SEARCH' in row[-1] for row in plan)
    assert store.delete_entry('one')
    assert store.get_entry('two') is not None
    with closing(sqlite3.connect(store._db_path)) as connection:
        assert connection.execute('SELECT name FROM agent_messages_locks WHERE name=?', (upper,)).fetchone()


@pytest.mark.parametrize('operation', ['recovery', 'shutdown'])
def test_transaction_failure_rolls_back_message_and_metadata(tmp_path, operation):
    store = SqliteMessageStore(str(tmp_path / 'messages.db'))
    entry = AgentMessageEntry(id='one', from_agent='Sender', to_agent='Receiver',
                              status='processing' if operation == 'recovery' else 'pending')
    admission = store.save_entry(entry)
    before = asdict(store.get_entry('one'))
    with closing(sqlite3.connect(store._db_path)) as connection:
        metadata_before = connection.execute('SELECT * FROM agent_messages_locks').fetchall()
        connection.execute("CREATE TRIGGER reject_transition BEFORE UPDATE ON agent_messages "
                           "BEGIN SELECT RAISE(ABORT,'synthetic failure'); END")
        connection.commit()
    with pytest.raises(sqlite3.IntegrityError, match='synthetic failure'):
        if operation == 'recovery':
            store.recover_processing(entry, admission)
        else:
            store.cancel_pending_admission(entry, admission)
    assert asdict(store.get_entry('one')) == before
    with closing(sqlite3.connect(store._db_path)) as connection:
        assert connection.execute('SELECT * FROM agent_messages_locks').fetchall() == metadata_before


async def test_old_pending_terminal_fact_cannot_write_a_recreated_admission(tmp_path, monkeypatch):
    store, _, service, other, entered, release, calls = services(tmp_path, 'unknown')
    original_update = store.update_entry

    def fail(_entry):
        raise sqlite3.OperationalError('synthetic terminal write unavailable')

    monkeypatch.setattr(store, 'update_entry', fail)
    await send(service)
    await asyncio.wait_for(entered.wait(), 5)
    release.set()
    await drain(service)
    assert len(service._pending_terminal_writes) == len(service._terminal_contexts) == 1
    await service.close()
    monkeypatch.setattr(store, 'update_entry', original_update)
    original = store.get_entry('one')
    assert store.delete_entry('one')
    original.status, original.result, original.error, original.delivered_at = 'pending', None, None, None
    admission = store.save_entry(original)
    owner, claim = uuid.uuid4().hex, uuid.uuid4().hex
    assert store.claim_entry_owned(original, admission, owner, claim)
    before, ownership = asdict(store.get_entry('one')), execution_rows(store)
    assert await service.reconcile_terminal_statuses() == 0
    await service.close()
    assert asdict(store.get_entry('one')) == before and execution_rows(store) == ownership
    assert len(service._pending_terminal_writes) == 1 and calls == ['one']
    store.retire_execution_claim(original, admission, owner, claim)
    await other.close()


def test_operational_claims_add_no_tables_or_columns(tmp_path):
    store = SqliteMessageStore(str(tmp_path / 'messages.db'))
    with closing(sqlite3.connect(store._db_path)) as connection:
        assert {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")} == {
            'agent_messages', 'agent_messages_locks',
        }
        assert [row[1] for row in connection.execute('PRAGMA table_info(agent_messages_locks)')] == [
            'name', 'holder_pid', 'acquired_at',
        ]
        assert [row[1] for row in connection.execute('PRAGMA table_info(agent_messages)')] == [
            'id', 'from_agent', 'to_agent', 'aisop', 'status', 'reply_mode', 'parent_id', 'depth',
            'origin_channel', 'origin_user', 'otel_headers', 'created_at', 'delivered_at', 'result', 'error',
        ]


async def test_bus_failure_does_not_leak_terminal_context_or_replace_receiver_facts(tmp_path, monkeypatch):
    store, _, service, other, entered, release, calls = services(tmp_path, 'final')

    def emit(event_type, _data):
        if event_type == 'agent.message.delivered':
            raise RuntimeError('synthetic bus publication failure')

    monkeypatch.setattr(service, '_emit', emit)
    await send(service)
    await asyncio.wait_for(entered.wait(), 5)
    dispatch = service._tasks['one']
    release.set()
    result = await asyncio.gather(dispatch, return_exceptions=True)
    assert isinstance(result[0], RuntimeError) and str(result[0]) == 'synthetic bus publication failure'
    assert service._terminal_contexts == {} and execution_rows(store) == []
    assert store.get_entry('one').status == 'delivered' and calls == ['one']
    await asyncio.gather(service.close(), other.close())


@pytest.mark.parametrize('shape', ['closed_before_send', 'uncontested', 'final', 'unknown'])
async def test_original_closed_sender_terminal_winner_controls(tmp_path, monkeypatch, shape):
    a_store, b_store, a, b, entered, receiver_release, calls = services(tmp_path, shape)
    saved, allow_return = asyncio.Event(), asyncio.Event()
    sending = None
    try:
        assert await a.restore() == 0
        if shape == 'closed_before_send':
            await a.close()
            with pytest.raises(ValueError, match='service_closed'):
                await send(a)
            assert a_store.get_entry('one') is None and await b.restore() == 0 and calls == []
            return
        original_save = a._safe_save

        async def observed(entry):
            result = await original_save(entry)
            saved.set()
            await allow_return.wait()
            return result

        monkeypatch.setattr(a, '_safe_save', observed)
        sending = asyncio.create_task(send(a))
        await asyncio.wait_for(saved.wait(), 5)
        assert a_store.get_entry('one').status == 'pending'
        await a.close()
        assert_no_restore_lease(a_store)
        before = None
        if shape in ('final', 'unknown'):
            assert await b.restore() == 1
            await asyncio.wait_for(entered.wait(), 5)
            receiver_release.set()
            await drain(b)
            before = asdict(b_store.get_entry('one'))
            assert before['status'] == ('delivered' if shape == 'final' else 'failed')
        allow_return.set()
        if before is None:
            with pytest.raises(ValueError, match='service_closed'):
                await asyncio.wait_for(sending, 5)
            row = a_store.get_entry('one')
            assert row.status == 'cancelled' and row.error == 'service_closed'
            assert await b.restore() == 0 and calls == []
        else:
            result = await asyncio.wait_for(sending, 5)
            assert result == {'message_id': 'one', 'status': before['status'], 'depth': 0}
            assert asdict(a_store.get_entry('one')) == before and calls == ['one']
    finally:
        allow_return.set()
        receiver_release.set()
        if sending is not None:
            await asyncio.gather(sending, return_exceptions=True)
        await asyncio.gather(a.close(), b.close())
    assert_no_restore_lease(a_store)
