"""Session SSE validates notification generations at admission and delivery."""
import asyncio
import json
import logging

import pytest

from soulbot.agents import BaseAgent, RunConfig
from soulbot.bus import BusEvent, EventBus
from soulbot.bus.events import AGENT_RESPONSE
from soulbot.events import Content, Event, Part
from soulbot.history.sqlite_history_service import SqliteChatHistoryService
from soulbot.runners import Runner
from soulbot.server.app_state import ServerRuntime
from soulbot.server.routes.sessions import create_session_router
from soulbot.sessions import DatabaseSessionService, InMemorySessionService, SessionLifecycleChangedError


class SilentAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        if False:
            yield


async def stream_fixture(wildcard=True):
    service, bus = InMemorySessionService(), EventBus()
    session = await service.create_session('App', 'u', agent_name='Agent', session_id='same')
    agent = SilentAgent(name='Agent', engine_backend=None)
    runner = Runner(agent=agent, app_name='App', session_service=service, bus=bus)
    runtime = ServerRuntime(agents_dir=None, loader=None, session_service=service,
        cli_name='App', loaded_agents={'Agent': agent}, runners={'Agent': runner},
        bus=bus, history_service=None, cmd_executor=None, run_manager=None,
        runner_factory=Runner, startup_scan_done=True)
    router = create_session_router(runtime=runtime, max_message_parts=20,
        max_message_bytes=100000, max_stream_queue=100, logger=logging.getLogger('test139'))
    endpoint = next(route.endpoint for route in router.routes
        if route.name == ('user_events_stream' if wildcard else 'session_events_stream'))
    response = await endpoint('u') if wildcard else await endpoint('Agent', 'u', 'same')
    return service, bus, session, response


async def publish(bus, session, text, trigger='scheduled'):
    await bus.publish(BusEvent(type=AGENT_RESPONSE, source='runner', data=dict(
        app_name=session.app_name, user_id=session.user_id, session_id=session.id,
        lifecycle_id=session.lifecycle_id, agent='Agent', text=text, trigger_type=trigger)))


@pytest.mark.parametrize('queued', [False, True], ids=['late_publication', 'late_consumption'])
@pytest.mark.parametrize('trigger', ['scheduled', 'message', 'engine'])
async def test_global_stream_rejects_old_generation_and_keeps_current_control(queued, trigger):
    service, bus, old, response = await stream_fixture()
    try:
        if queued:
            await publish(bus, old, 'stale', trigger)
        await service.delete_session('App', 'u', 'same')
        new = await service.create_session('App', 'u', agent_name='Agent', session_id='same')
        if not queued:
            await publish(bus, old, 'stale', trigger)
        await publish(bus, new, 'fresh', trigger)
        item = await asyncio.wait_for(anext(response.body_iterator), 2)
        assert json.loads(item['data'])['text'] == 'fresh'
    finally:
        await response.body_iterator.aclose()


@pytest.mark.parametrize('wildcard', [False, True])
async def test_new_subscription_rejects_predecessor_and_accepts_current(wildcard):
    service, bus, old, initial = await stream_fixture(wildcard)
    await initial.body_iterator.aclose()
    await service.delete_session('App', 'u', 'same')
    new = await service.create_session('App', 'u', agent_name='Agent', session_id='same')
    # The existing fixture's runtime holds this same backend and bus.
    agent = SilentAgent(name='Agent', engine_backend=None)
    runtime = ServerRuntime(agents_dir=None, loader=None, session_service=service, cli_name='App',
        loaded_agents={'Agent': agent}, runners={'Agent': Runner(agent=agent, app_name='App', session_service=service)},
        bus=bus, history_service=None, cmd_executor=None, run_manager=None, runner_factory=Runner, startup_scan_done=True)
    router = create_session_router(runtime=runtime, max_message_parts=20, max_message_bytes=100000,
        max_stream_queue=100, logger=logging.getLogger('test139'))
    endpoint = next(route.endpoint for route in router.routes
        if route.name == ('user_events_stream' if wildcard else 'session_events_stream'))
    response = await endpoint('u') if wildcard else await endpoint('Agent', 'u', 'same')
    try:
        await publish(bus, old, 'stale')
        await publish(bus, new, 'fresh')
        item = await asyncio.wait_for(anext(response.body_iterator), 2)
        assert json.loads(item['data'])['text'] == 'fresh'
    finally:
        await response.body_iterator.aclose()


async def test_session_subscription_remains_bound_to_its_original_generation():
    service, bus, old, response = await stream_fixture(False)
    await publish(bus, old, 'queued old')
    await service.delete_session('App', 'u', 'same')
    new = await service.create_session('App', 'u', agent_name='Agent', session_id='same')
    await publish(bus, new, 'new generation requires new subscription')
    reading = asyncio.create_task(anext(response.body_iterator))
    try:
        await asyncio.sleep(0.02)
        assert not reading.done()
    finally:
        reading.cancel()
        await asyncio.gather(reading, return_exceptions=True)
        await response.body_iterator.aclose()


async def test_untagged_custom_notification_is_bound_when_it_enters_queue():
    service, bus, _, response = await stream_fixture()
    try:
        await bus.publish(BusEvent(type=AGENT_RESPONSE, source='legacy-extension', data=dict(
            app_name='App', user_id='u', session_id='same', text='legacy queued', trigger_type='scheduled')))
        await service.delete_session('App', 'u', 'same')
        fresh = await service.create_session('App', 'u', agent_name='Agent', session_id='same')
        await publish(bus, fresh, 'fresh')
        item = await asyncio.wait_for(anext(response.body_iterator), 2)
        assert json.loads(item['data'])['text'] == 'fresh'
    finally:
        await response.body_iterator.aclose()


async def test_runner_keeps_legacy_custom_backend_with_empty_lifecycle():
    class LegacyBackend(InMemorySessionService):
        async def create_session(self, *args, **kwargs):
            session = await super().create_session(*args, **kwargs)
            # A third-party backend predating lifecycle metadata may return
            # an empty generation and implement only the original read API.
            session = session.model_copy(update={'lifecycle_id': ''})
            self._store[session.app_name][session.user_id][session.id] = session
            return session

    class Receiver(BaseAgent):
        async def _run_async_impl(self, ctx):
            yield Event(author=self.name, invocation_id=ctx.invocation_id,
                content=Content(role='model', parts=[Part(text='legacy reply')]))

    service, bus, received = LegacyBackend(), EventBus(), []

    async def observe(event):
        received.append(event.data)

    bus.subscribe(AGENT_RESPONSE, observe)
    runner = Runner(agent=Receiver(name='Agent', engine_backend=None), app_name='App', session_service=service, bus=bus)
    emitted = [event async for event in runner.run(user_id='u', session_id='same', message='input',
        run_config=RunConfig(context={'type': 'scheduled'}))]
    assert len(emitted) == 1 and received[0]['text'] == 'legacy reply'
    assert received[0]['lifecycle_id'] == ''


@pytest.mark.parametrize('history_enabled', [False, True], ids=['no_history', 'real_history'])
@pytest.mark.parametrize('trigger', ['scheduled', 'message', 'engine'])
async def test_official_factory_rejects_post_commit_predecessor_before_bus(tmp_path, monkeypatch, history_enabled, trigger):
    from soulbot.cli import _build_schedule_pipeline

    monkeypatch.setenv('SOULBOT_ENABLE_MESSAGING', 'false')
    committed, release = asyncio.Event(), asyncio.Event()

    class PausedAfterCommit(DatabaseSessionService):
        async def append_event(self, session, event):
            value = await super().append_event(session, event)
            if event.author == 'Agent':
                committed.set()
                await release.wait()
            return value

    class Receiver(BaseAgent):
        async def _run_async_impl(self, ctx):
            yield Event(author=self.name, invocation_id=ctx.invocation_id,
                content=Content(role='model', parts=[Part(text='old completion')]))

    service = PausedAfterCommit(str(tmp_path / 'sessions.db'))
    old = await service.create_session('App', 'u', agent_name='Agent', session_id='same')
    history = SqliteChatHistoryService(str(tmp_path / 'history.db')) if history_enabled else None
    agent = Receiver(name='Agent', engine_backend=None)
    agents = tmp_path / 'agents'
    agents.mkdir()
    bus, _, cron, schedule, _, _ = _build_schedule_pipeline({'Agent': agent}, service,
        agents_dir=str(agents), cli_name='App', history_service=history)
    notifications = []

    async def observe(event):
        notifications.append(event.data)

    bus.subscribe(AGENT_RESPONSE, observe)

    async def run():
        return [event async for event in schedule._runner_factory('Agent', 'input',
            {'origin_channel': 'schedule', 'origin_user': 'u', 'type': trigger})]

    running = asyncio.create_task(run())
    try:
        await asyncio.wait_for(committed.wait(), 5)
        independent = DatabaseSessionService(service.db_path)
        assert len((await independent.get_session('App', 'u', 'same')).events) == 2
        await independent.delete_session('App', 'u', 'same')
        fresh = await independent.create_session('App', 'u', agent_name='Agent', session_id='same', state={'fresh': True})
        assert fresh.lifecycle_id != old.lifecycle_id
        release.set()
        with pytest.raises(SessionLifecycleChangedError):
            await running
        assert notifications == []
        current = await independent.get_session('App', 'u', 'same')
        assert current.events == [] and current.state.to_dict() == {'fresh': True}
        if history_enabled:
            rows = await history.get_session_history('same', user_id='u', app_name='App')
            assert [row.role for row in rows] == ['user']
    finally:
        release.set()
        await asyncio.gather(running, return_exceptions=True)
        await cron.stop()


async def test_lifecycle_check_before_delayed_bus_is_rechecked_by_consumer():
    entered, release = asyncio.Event(), asyncio.Event()

    class DelayedBus(EventBus):
        async def publish(self, event):
            if event.type == AGENT_RESPONSE:
                entered.set()
                await release.wait()
            return await super().publish(event)

    class Receiver(BaseAgent):
        async def _run_async_impl(self, ctx):
            yield Event(author=self.name, invocation_id=ctx.invocation_id,
                content=Content(role='model', parts=[Part(text='stale')]))

    service, bus = InMemorySessionService(), DelayedBus()
    old = await service.create_session('App', 'u', agent_name='Agent', session_id='same')
    agent = Receiver(name='Agent', engine_backend=None)
    runner = Runner(agent=agent, app_name='App', session_service=service, bus=bus)
    runtime = ServerRuntime(agents_dir=None, loader=None, session_service=service, cli_name='App',
        loaded_agents={'Agent': agent}, runners={'Agent': runner}, bus=bus, history_service=None,
        cmd_executor=None, run_manager=None, runner_factory=Runner, startup_scan_done=True)
    router = create_session_router(runtime=runtime, max_message_parts=20, max_message_bytes=100000,
        max_stream_queue=100, logger=logging.getLogger('test139'))
    endpoint = next(route.endpoint for route in router.routes if route.name == 'user_events_stream')
    response = await endpoint('u')

    async def run():
        return [event async for event in runner.run(user_id='u', session_id='same', message='input',
            run_config=RunConfig(context={'type': 'scheduled'}))]

    running = asyncio.create_task(run())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        await service.delete_session('App', 'u', 'same')
        fresh = await service.create_session('App', 'u', agent_name='Agent', session_id='same')
        assert fresh.lifecycle_id != old.lifecycle_id
        release.set()
        await running
        await publish(bus, fresh, 'fresh')
        item = await asyncio.wait_for(anext(response.body_iterator), 2)
        assert json.loads(item['data'])['text'] == 'fresh'
        assert (await service.get_session('App', 'u', 'same')).events == []
    finally:
        release.set()
        await asyncio.gather(running, return_exceptions=True)
        await response.body_iterator.aclose()
