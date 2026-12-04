"""Optional observer scheduling cannot change admitted message/callback work."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import inspect
import logging
import sqlite3

import pytest

from soulbot.bus import EventBus
from soulbot.bus.events import BusEvent
from soulbot.events import Content, Event, Part
from soulbot.messaging import AgentMessageService, SqliteMessageStore


SENTINEL = 'synthetic99-secret-message-body'


class FatalObserver(BaseException):
    """A non-ordinary failure must preserve the direct caller's contract."""


@contextmanager
def reject_publish(event_type, message_id, error_type=RuntimeError):
    """Reject just one selected public Bus publication, not service Tasks."""
    loop = asyncio.get_running_loop()
    previous = loop.get_task_factory()
    refused = []

    def factory(owner_loop, coroutine, **kwargs):
        frame = getattr(coroutine, 'cr_frame', None)
        code = getattr(coroutine, 'cr_code', None)
        event = frame.f_locals.get('event') if frame is not None else None
        if (code is not None and code.co_qualname == 'EventBus.publish'
                and event is not None and event.type == event_type
                and event.data.get('message_id') == message_id):
            refused.append(coroutine)
            raise error_type(SENTINEL)
        if previous is not None:
            return previous(owner_loop, coroutine, **kwargs)
        return asyncio.Task(coroutine, loop=owner_loop, **kwargs)

    loop.set_task_factory(factory)
    try:
        yield refused
    finally:
        loop.set_task_factory(previous)


def make_service(tmp_path, *, fail_receiver=False):
    bus, calls = EventBus(), []

    async def receiver(agent, _message, _context):
        calls.append(agent)
        if agent == 'bob' and fail_receiver:
            raise RuntimeError(SENTINEL)
        yield Event(author=agent, content=Content(parts=[Part(text='synthetic99 final')]))

    store = SqliteMessageStore(str(tmp_path / 'messages.db'))
    service = AgentMessageService(bus=bus, store=store, runner_factory=receiver,
        is_known_agent=lambda agent: agent in {'alice', 'bob'})
    return service, store, bus, calls


async def drain(service):
    errors = []
    while service.get_health()['in_flight_tasks']:
        tasks = list(service._tasks.values())
        values = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 5)
        errors.extend(value for value in values if isinstance(value, BaseException))
        await asyncio.sleep(0)
    return errors


@pytest.mark.parametrize('mode', ['healthy', 'sent', 'delivered', 'failed', 'healthy_failed'])
async def test_public_send_ack_callback_and_original98_three_controls(tmp_path, mode):
    service, _, _, calls = make_service(tmp_path, fail_receiver=mode in {'failed', 'healthy_failed'})
    parent = 'msg_99_' + mode
    target = {'sent': 'agent.message.sent', 'delivered': 'agent.message.delivered',
              'failed': 'agent.message.failed'}.get(mode, 'not.a.publication')
    try:
        with reject_publish(target, parent) as refused:
            acknowledgement = await service.send(to_agent='bob', from_agent='alice',
                aisop=[], message_id=parent, reply_mode='callback')
            errors = await drain(service)
        assert acknowledgement == {'message_id': parent, 'status': 'pending', 'depth': 0}
        assert not errors
        stored = service.get(parent)
        assert stored['status'] == ('failed' if mode in {'failed', 'healthy_failed'} else 'delivered')
        assert stored['error'] == ('RuntimeError' if mode in {'failed', 'healthy_failed'} else None)
        assert SENTINEL not in str(stored)
        callbacks = service.list(parent_id=parent)['entries']
        assert len(callbacks) == 1 and callbacks[0]['status'] == 'delivered'
        assert calls == ['bob', 'alice']
        assert len(refused) == (1 if mode in {'sent', 'delivered', 'failed'} else 0)
        assert all(inspect.getcoroutinestate(coro) == inspect.CORO_CLOSED for coro in refused)
        health = service.get_health()
        assert health['status'] == 'ok'
        assert health['pending'] == health['processing'] == health['in_flight_tasks'] == 0
    finally:
        await service.close()


@pytest.mark.parametrize('error_type', [FatalObserver, asyncio.CancelledError])
async def test_public_send_preserves_baseexception_after_admission(tmp_path, error_type):
    service, _, _, calls = make_service(tmp_path)
    parent = 'msg_99_base'
    try:
        with reject_publish('agent.message.sent', parent, error_type) as refused:
            with pytest.raises(error_type):
                await service.send(to_agent='bob', from_agent='alice', aisop=[], message_id=parent)
            assert not await drain(service)
        # Cancellation is not a rollback of previously admitted work.
        assert service.get(parent)['status'] == 'delivered'
        assert calls == ['bob'] and len(refused) == 1
        assert inspect.getcoroutinestate(refused[0]) == inspect.CORO_CLOSED
    finally:
        await service.close()


@pytest.mark.parametrize('error_type', [RuntimeError, asyncio.CancelledError])
async def test_direct_event_bus_still_closes_and_rethrows(error_type):
    bus = EventBus()
    with reject_publish('agent.message.sent', 'direct99', error_type) as refused:
        with pytest.raises(error_type):
            bus.publish_background(BusEvent(type='agent.message.sent', data={'message_id': 'direct99'}))
    assert len(refused) == 1
    assert inspect.getcoroutinestate(refused[0]) == inspect.CORO_CLOSED


async def test_observer_warning_contains_no_exception_or_payload_body(tmp_path, caplog):
    service, _, _, _ = make_service(tmp_path)
    try:
        with caplog.at_level(logging.WARNING, logger='soulbot.messaging.message_service'):
            with reject_publish('agent.message.sent', 'private99') as refused:
                service._emit('agent.message.sent', {'message_id': 'private99', 'body': SENTINEL})
        assert len(refused) == 1
        warnings = [record.getMessage() for record in caplog.records
                    if record.name == 'soulbot.messaging.message_service']
        assert len(warnings) == 1 and 'RuntimeError' in warnings[0]
        assert all(SENTINEL not in message and 'private99' not in message for message in warnings)
    finally:
        await service.close()


async def test_persistence_notification_refusal_keeps_real_pending_terminal(tmp_path, monkeypatch):
    service, store, _, calls = make_service(tmp_path)
    original = store.update_entry

    def fail_update(*_args, **_kwargs):
        raise sqlite3.OperationalError('synthetic99 disk I/O failure')

    monkeypatch.setattr(store, 'update_entry', fail_update)
    try:
        with reject_publish('agent.message.persistence_failed', 'pending99') as refused:
            ack = await service.send(to_agent='bob', from_agent='alice', aisop=[], message_id='pending99')
            errors = await drain(service)
        assert ack['message_id'] == 'pending99' and not errors
        assert calls == ['bob'] and len(refused) == 1
        assert service.get('pending99')['status'] == 'processing'
        assert service.get_health()['status'] == 'degraded'
        assert service.get_health()['pending_terminal_writes'] == 1
        assert service.list(parent_id='pending99')['entries'] == []
        monkeypatch.setattr(store, 'update_entry', original)
        await service.reconcile_terminal_statuses()
        assert service.get('pending99')['status'] == 'delivered'
        assert calls == ['bob']
    finally:
        monkeypatch.setattr(store, 'update_entry', original)
        await service.close()


async def test_real_save_failure_still_fails_before_receiver(tmp_path, monkeypatch):
    service, store, _, calls = make_service(tmp_path)

    def fail_save(*_args, **_kwargs):
        raise sqlite3.OperationalError('synthetic99 disk I/O failure')

    monkeypatch.setattr(store, 'save_entry', fail_save)
    try:
        with pytest.raises(sqlite3.OperationalError):
            await service.send(to_agent='bob', from_agent='alice', aisop=[], message_id='save99')
        assert not calls and service.get_health()['total'] == 0
    finally:
        await service.close()


async def test_actual_dispatch_cancel_still_cancels_without_callback(tmp_path):
    service, _, _, calls = make_service(tmp_path)
    entered = asyncio.Event()

    async def blocked_receiver(agent, _message, _context):
        calls.append(agent)
        entered.set()
        await asyncio.Event().wait()
        yield Event(author=agent, content=Content(parts=[Part(text='unreachable')]))

    service._runner_factory = blocked_receiver
    try:
        await service.send(to_agent='bob', from_agent='alice', aisop=[], message_id='cancel99',
                           reply_mode='callback')
        await asyncio.wait_for(entered.wait(), 5)
        task = service._tasks['cancel99']
        with reject_publish('agent.message.failed', 'cancel99') as refused:
            result = await service.cancel('cancel99')
            with pytest.raises(asyncio.CancelledError):
                await task
        assert result['status'] == 'cancelled'
        assert service.get('cancel99')['status'] == 'cancelled'
        assert service.list(parent_id='cancel99')['entries'] == []
        assert calls == ['bob'] and len(refused) == 1
    finally:
        await service.close()
