"""Bus subscriptions belong to the complete SSE ASGI response lifetime."""
import asyncio
import logging

import pytest
from sse_starlette.sse import SendTimeoutError

from soulbot.agents import BaseAgent
from soulbot.bus import BusEvent, EventBus
from soulbot.bus.events import AGENT_RESPONSE
from soulbot.runners import Runner
from soulbot.server.app_state import ServerRuntime
from soulbot.server.routes.sessions import create_session_router
from soulbot.sessions import DatabaseSessionService, InMemorySessionService


class SilentAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        if False:
            yield


@pytest.fixture(params=['memory', 'sqlite'])
def service(request, tmp_path):
    base = InMemorySessionService if request.param == 'memory' else DatabaseSessionService

    class CountedService(base):
        reads = 0

        async def get_session_metadata(self, *args, **kwargs):
            self.reads += 1
            return await super().get_session_metadata(*args, **kwargs)

    return CountedService() if request.param == 'memory' else CountedService(str(tmp_path / 'sessions.db'))


async def setup(service, scope):
    bus = EventBus()
    session = await service.create_session('App', 'u', agent_name='Agent', session_id='s')
    agent = SilentAgent(name='Agent', engine_backend=None)
    runtime = ServerRuntime(agents_dir=None, loader=None, session_service=service, cli_name='App',
        loaded_agents={'Agent': agent}, runners={'Agent': Runner(agent=agent, app_name='App', session_service=service)},
        bus=bus, history_service=None, cmd_executor=None, run_manager=None, runner_factory=Runner, startup_scan_done=True)
    router = create_session_router(runtime=runtime, max_message_parts=20, max_message_bytes=100000,
        max_stream_queue=2, logger=logging.getLogger('cleanup142'))
    endpoint = next(route.endpoint for route in router.routes if route.name ==
        ('user_events_stream' if scope == 'user' else 'session_events_stream'))

    async def response():
        return await endpoint('u') if scope == 'user' else await endpoint('Agent', 'u', 's')

    return bus, session, response


async def publish(bus, session, text='fresh'):
    await bus.publish(BusEvent(type=AGENT_RESPONSE, source='runner', data=dict(app_name='App',
        user_id='u', session_id='s', lifecycle_id=session.lifecycle_id, agent='Agent', text=text,
        trigger_type='scheduled')))


@pytest.mark.parametrize('scope', ['user', 'session'])
@pytest.mark.parametrize('end', ['header_disconnect', 'header_error', 'header_cancel',
    'body_disconnect', 'body_cancel', 'body_error', 'body_timeout', 'head_complete', 'head_error'])
async def test_response_lifetime_always_unsubscribes(service, scope, end):
    bus, session, make_response = await setup(service, scope)
    response = await make_response()
    assert bus.get_stats()['exact_subscriptions'] == 2
    header, body, disconnect = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def send(message):
        if message['type'] == 'http.response.start':
            header.set()
            if end in ('header_error', 'head_error'):
                raise OSError('fixture header send failed')
            if end in ('header_disconnect', 'header_cancel'):
                await asyncio.Event().wait()
        elif message.get('body'):
            body.set()
            if end == 'body_error':
                raise OSError('fixture body send failed')
            if end == 'body_timeout':
                await asyncio.Event().wait()

    async def receive():
        await disconnect.wait()
        return {'type': 'http.disconnect'}

    if end.startswith('body_'):
        await publish(bus, session)
    # Only the timeout case asserts an elapsed send deadline. Normal disconnect
    # and cancellation cases must not race a 10 ms timer under a full-suite load.
    response.send_timeout = 0.01 if end == 'body_timeout' else 1.0
    task = asyncio.create_task(response({'type': 'http', 'method': 'HEAD' if end.startswith('head_') else 'GET'}, receive, send))
    try:
        await asyncio.wait_for(header.wait(), 2)
        if end == 'header_cancel':
            task.cancel()
        elif end == 'header_disconnect':
            disconnect.set()
        elif end in ('body_disconnect', 'body_cancel'):
            await asyncio.wait_for(body.wait(), 2)
            if end == 'body_cancel':
                task.cancel()
            else:
                disconnect.set()
        if end in ('header_error', 'head_error', 'body_error'):
            with pytest.raises(OSError):
                await asyncio.wait_for(task, 2)
        elif end == 'body_timeout':
            with pytest.raises(SendTimeoutError):
                await asyncio.wait_for(task, 2)
        elif end in ('header_cancel', 'body_cancel'):
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            await asyncio.wait_for(task, 2)
        # Repeated iterator cleanup cannot be responsible for early-header cleanup.
        assert bus.get_stats()['exact_subscriptions'] == 0
        await response.body_iterator.aclose()
        await response.body_iterator.aclose()
        service.reads = 0
        delivered = bus.get_stats()['delivered']
        await publish(bus, session, 'late notification')
        assert service.reads == 0
        assert bus.get_stats()['delivered'] == delivered
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await response.body_iterator.aclose()


@pytest.mark.parametrize('scope', ['user', 'session'])
async def test_live_client_receives_once_beside_closed_client(service, scope):
    bus, session, make_response = await setup(service, scope)
    closed = await make_response()

    async def send_closed(message):
        raise OSError('fixture closed header')

    async def receive_never():
        await asyncio.Event().wait()

    with pytest.raises(OSError):
        await closed({'type': 'http', 'method': 'GET'}, receive_never, send_closed)
    live = await make_response()
    header, delivered, disconnect = asyncio.Event(), asyncio.Event(), asyncio.Event()
    bodies = []

    async def send(message):
        if message['type'] == 'http.response.start':
            header.set()
        elif message.get('body'):
            bodies.append(message['body'])
            delivered.set()

    async def receive():
        await disconnect.wait()
        return {'type': 'http.disconnect'}

    task = asyncio.create_task(live({'type': 'http', 'method': 'GET'}, receive, send))
    try:
        await asyncio.wait_for(header.wait(), 2)
        service.reads = 0
        await publish(bus, session, 'one live delivery')
        await asyncio.wait_for(delivered.wait(), 2)
        assert len(bodies) == 1 and b'one live delivery' in bodies[0]
        assert service.reads == 2  # admission and delivery, for the live client only
        assert bus.get_stats()['exact_subscriptions'] == 2
    finally:
        disconnect.set()
        await asyncio.wait_for(task, 2)
    assert bus.get_stats()['exact_subscriptions'] == 0


@pytest.mark.parametrize('scope', ['user', 'session'])
async def test_cleanup_is_idempotent_and_snapshotted_callback_is_inert(service, scope, monkeypatch):
    bus, session, make_response = await setup(service, scope)
    response = await make_response()
    # EventBus snapshots its handlers before async delivery; a callback already
    # captured by a concurrent publisher may arrive after unsubscribe.
    callback = bus._exact[AGENT_RESPONSE][0].handler
    unsubscribed = []
    original = bus.unsubscribe

    def unsubscribe(event_type, handler):
        unsubscribed.append((event_type, handler))
        return original(event_type, handler)

    monkeypatch.setattr(bus, 'unsubscribe', unsubscribe)
    await publish(bus, session)
    await anext(response.body_iterator)
    await response.body_iterator.aclose()

    async def send(message):
        raise OSError('fixture response cannot send headers')

    async def receive():
        await asyncio.Event().wait()

    with pytest.raises(OSError):
        await response({'type': 'http', 'method': 'GET'}, receive, send)
    await response.body_iterator.aclose()
    assert len(unsubscribed) == 2
    service.reads = 0
    await callback(BusEvent(type=AGENT_RESPONSE, source='runner', data=dict(app_name='App',
        user_id='u', session_id='s', lifecycle_id=session.lifecycle_id, agent='Agent',
        text='captured before disconnect', trigger_type='scheduled')))
    assert service.reads == 0
