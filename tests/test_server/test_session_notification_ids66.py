"""The same persisted final Event ID is forwarded on optional bus/SSE metadata."""
from __future__ import annotations

import json
import logging

import pytest

from soulbot.agents import BaseAgent, RunConfig
from soulbot.bus import BusEvent, EventBus
from soulbot.bus.events import AGENT_RESPONSE
from soulbot.events import Content, Event, Part
from soulbot.runners import Runner
from soulbot.runs import SQLiteRunStore, SessionRunManager
from soulbot.server.app_state import ServerRuntime
from soulbot.server.routes.sessions import create_session_router
from soulbot.sessions import InMemorySessionService


@pytest.mark.parametrize('wildcard', [False, True])
@pytest.mark.parametrize('event_id', ['actual-event-id', None, 17])
async def test_session_sse_preserves_optional_string_id_and_existing_scope(tmp_path, wildcard, event_id):
    service = InMemorySessionService()
    await service.create_session('App', 'u', agent_name='Agent', session_id='same')
    bus = EventBus()
    store = SQLiteRunStore(tmp_path / 'runs.db')
    manager = SessionRunManager(store, enable_heartbeat=False)

    class Receiver(BaseAgent):
        async def _run_async_impl(self, ctx):
            yield Event(author=self.name, invocation_id=ctx.invocation_id,
                content=Content(role='model', parts=[Part(text='reply')]))

    agent = Receiver(name='Agent', engine_backend=None)
    runner = Runner(agent=agent, app_name='App', session_service=service, bus=bus)
    runtime = ServerRuntime(agents_dir=None, loader=None, session_service=service,
        cli_name='App', loaded_agents={'Agent': agent}, runners={'Agent': runner},
        bus=bus, history_service=None, cmd_executor=None, run_manager=manager,
        runner_factory=Runner, startup_scan_done=True)
    router = create_session_router(runtime=runtime, max_message_parts=20,
        max_message_bytes=100000, max_stream_queue=100, logger=logging.getLogger('test66'))
    suffix = '/users/{user_id}/events/stream' if wildcard else '/apps/{app_name}/users/{user_id}/sessions/{session_id}/events/stream'
    endpoint = next(route.endpoint for route in router.routes if route.path == suffix)
    response = await endpoint(user_id='u') if wildcard else await endpoint(app_name='Agent', user_id='u', session_id='same')
    try:
        data = {'agent': 'Agent', 'text': 'body', 'app_name': 'App', 'user_id': 'other',
                'session_id': 'same', 'trigger_type': 'scheduled', 'event_id': 'foreign'}
        await bus.publish(BusEvent(type=AGENT_RESPONSE, data=data, source='synthetic-control'))
        data = {**data, 'user_id': 'u'}
        data.pop('event_id')
        if event_id is not None:
            data['event_id'] = event_id
        await bus.publish(BusEvent(type=AGENT_RESPONSE, data=data, source='synthetic-control'))
        item = await anext(response.body_iterator)
        result = json.loads(item['data'])
        assert result['text'] == 'body'
        assert result.get('event_id') == (event_id if isinstance(event_id, str) else None)
        if wildcard:
            assert result['app_name'] == 'App' and result['user_id'] == 'u'
            assert result['session_id'] == 'same'
    finally:
        await response.body_iterator.aclose()
        await store.close()


async def test_runner_bus_event_id_is_the_exact_persisted_final_id():
    service = InMemorySessionService()
    bus, received = EventBus(), []

    class Receiver(BaseAgent):
        async def _run_async_impl(self, ctx):
            yield Event(author=self.name, invocation_id=ctx.invocation_id,
                content=Content(role='model', parts=[Part(text='reply')]))

    async def collect(event):
        received.append(event.data)

    bus.subscribe(AGENT_RESPONSE, collect)
    runner = Runner(agent=Receiver(name='Agent', engine_backend=None), app_name='App',
        session_service=service, bus=bus)
    emitted = [event async for event in runner.run(user_id='u', session_id='same', message='input',
        run_config=RunConfig(context={'type': 'scheduled'}))]
    session = await service.get_session('App', 'u', 'same')
    final = emitted[-1]
    assert received[0]['event_id'] == final.id == session.events[-1].id
    assert received[0]['text'] == 'reply'
    assert received[0]['trigger_type'] == 'scheduled'
