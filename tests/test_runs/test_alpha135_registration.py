
import pytest

from soulbot.agents.invocation_context import RunConfig
from soulbot.bus import EventBus
from soulbot.bus.events import SESSION_UPDATED
from soulbot.runs import SessionKey, ActiveRunError
from tests.test_runs.test_run_manager import manager as manager, BlockingRunner


@pytest.mark.asyncio
async def test_registered_run_notifies_before_runner_can_publish_user_message(manager):
    runner = BlockingRunner()
    runner.bus = EventBus()
    events = []
    runner.bus.subscribe(SESSION_UPDATED, lambda event: collect(events, event))
    key = SessionKey('app', 'user', 'session')
    record = await manager.start_run(runner=runner, key=key, message='test', source_channel='web', run_config=RunConfig())
    assert len(events) == 1
    assert events[0].source == 'run_manager'
    assert events[0].data == dict(app_name='app', user_id='user', session_id='session', run_id=record.run_id)
    assert (await manager.store.get_run(record.run_id)).run_id == record.run_id
    runner.release.set()


async def collect(events, event):
    events.append(event)


@pytest.mark.asyncio
async def test_failed_notification_does_not_cancel_durable_run(manager):
    class FailingBus:
        async def publish(self, event):
            raise RuntimeError('test notification outage')
    runner = BlockingRunner()
    runner.bus = FailingBus()
    key = SessionKey('app', 'user', 'session')
    record = await manager.start_run(runner=runner, key=key, message='raw ACP', source_channel='web', run_config=RunConfig())
    await runner.started.wait()
    assert (await manager.store.get_run(record.run_id)).run_id == record.run_id
    assert not runner.cancelled.is_set()
    runner.release.set()


@pytest.mark.asyncio
async def test_rejected_duplicate_does_not_publish_false_registration(manager):
    runner = BlockingRunner()
    runner.bus = EventBus()
    events = []
    runner.bus.subscribe(SESSION_UPDATED, lambda event: collect(events, event))
    key = SessionKey('app', 'user', 'session')
    await manager.start_run(runner=runner, key=key, message='first', source_channel='web', run_config=RunConfig())
    with pytest.raises(ActiveRunError):
        await manager.start_run(runner=runner, key=key, message='second', source_channel='web', run_config=RunConfig())
    assert len(events) == 1
    runner.release.set()
