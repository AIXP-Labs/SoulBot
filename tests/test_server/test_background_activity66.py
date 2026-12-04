"""Background Runner admission and resource deletion share actual runtime ownership."""
import asyncio
import threading
from contextlib import aclosing
from pathlib import Path
from types import SimpleNamespace

from httpx2 import ASGITransport, AsyncClient
import pytest

from soulbot.agents import BaseAgent
from soulbot.cli import _build_schedule_pipeline
from soulbot.events import Content, Event, Part
from soulbot.runs import SessionRunManager, SQLiteRunStore
from soulbot.server import api_server
from soulbot.server.lifecycle import run_blocking_to_completion
from soulbot.sessions import DatabaseSessionService


async def setup(tmp_path, *, draining=False):
    entry = tmp_path / 'agents/Target66'
    entry.mkdir(parents=True)
    (entry / 'agent.py').write_text(
        'from soulbot.agents import LlmAgent\nroot_agent=LlmAgent(name="Target66",model="fixture66")\n',
        encoding='utf-8')
    (entry / 'resource.txt').write_text('preserve while executing', encoding='utf-8')
    started, release = asyncio.Event(), asyncio.Event()
    cleanup_started, cleanup_release = threading.Event(), threading.Event()
    observations = []

    class WaitingAgent(BaseAgent):
        async def _run_async_impl(self, ctx):
            started.set()
            try:
                await release.wait()
                observations.append((entry / 'resource.txt').is_file())
                yield Event(author=self.name, content=Content(role='model', parts=[Part(text='constant66')]))
            finally:
                if draining:
                    def cleanup():
                        cleanup_started.set()
                        assert cleanup_release.wait(5), 'Cleanup fixture not released'
                    await run_blocking_to_completion(cleanup, operation_name='Fixture cleanup')

    registry = {'Target66': WaitingAgent(name='Target66'), 'Sender66': WaitingAgent(name='Sender66')}
    sessions = DatabaseSessionService(str(tmp_path / 'sessions.db'))
    await sessions.create_session('Target66', 'u', session_id='same', agent_name='Target66')
    manager = SessionRunManager(SQLiteRunStore(tmp_path / 'runs.db'), enable_heartbeat=False)
    bus, executor, cron, service, heartbeat, messages = _build_schedule_pipeline(
        agents=registry, session_service=sessions, agents_dir=str(tmp_path / 'agents'))
    app = api_server.create_app(agents_dir=tmp_path / 'agents', agents=registry,
        session_service=sessions, run_manager=manager, schedule_service=service,
        message_service=messages, bus=bus, cmd_executor=executor, heartbeat_store=heartbeat, dev_ui=False)
    await manager.start()
    return SimpleNamespace(app=app, cron=cron, service=service, messages=messages, entry=entry,
        manager=manager, started=started, release=release, cleanup_started=cleanup_started,
        cleanup_release=cleanup_release, observations=observations, registry=registry)


async def finish(f):
    f.release.set()
    f.cleanup_release.set()
    await f.cron.stop()
    if f.messages is not None:
        await f.messages.close()
    await f.manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize('channel', ['schedule', 'message'])
async def test_running_background_receiver_blocks_agent_delete(tmp_path, channel):
    f = await setup(tmp_path)
    try:
        async with AsyncClient(transport=ASGITransport(app=f.app), base_url='http://isolated') as client:
            if channel == 'schedule':
                f.service.add(trigger={'type': 'once', 'delay': 0},
                    task={'id': 'once66', 'message': 'Synthetic wait'}, to_agent='Target66', origin_user='u')
                await f.cron.start()
            else:
                sent = await f.messages.send(to_agent='Target66', from_agent='Sender66',
                    aisop=[{'role': 'user', 'content': 'Synthetic wait'}], origin_user='u')
            await asyncio.wait_for(f.started.wait(), 3)
            assert await f.manager.list_active_runs() == []
            blocked = await client.delete('/agents/Target66')
            assert blocked.status_code == 409, blocked.text
            assert blocked.json()['detail']['code'] == 'AGENT_RUN_ACTIVE'
            assert (f.entry / 'resource.txt').is_file()
            f.release.set()
            if channel == 'schedule':
                deadline = asyncio.get_running_loop().time() + 3
                while f.service.get('once66')['status'] != 'completed':
                    assert asyncio.get_running_loop().time() < deadline
                    await asyncio.sleep(.01)
                await f.cron.stop()
            else:
                await f.messages.close()
                assert f.messages.get(sent['message_id'])['status'] == 'delivered'
            assert f.observations == [True]
            assert (await client.delete('/agents/Target66')).status_code == 200
            assert not f.entry.exists()
    finally:
        await finish(f)


@pytest.mark.asyncio
async def test_started_deletion_rejects_new_background_admission(tmp_path, monkeypatch):
    f = await setup(tmp_path)
    deleting, release_delete = threading.Event(), threading.Event()
    original = api_server.shutil.rmtree

    def delayed_delete(path, *args, **kwargs):
        if Path(path) == f.entry:
            deleting.set()
            assert release_delete.wait(5), 'Delete fixture not released'
        return original(path, *args, **kwargs)

    monkeypatch.setattr(api_server.shutil, 'rmtree', delayed_delete)
    request = None
    try:
        async with AsyncClient(transport=ASGITransport(app=f.app), base_url='http://isolated') as client:
            request = asyncio.create_task(client.delete('/agents/Target66'))
            assert await asyncio.to_thread(deleting.wait, 3)
            f.service.add(trigger={'type': 'once', 'delay': 10},
                task={'id': 'blocked66', 'message': 'Must not execute'}, to_agent='Target66', origin_user='u')
            await f.service.fire_now('blocked66')
            assert not f.started.is_set()
            assert 'AgentDeletionInProgressError' in f.service.get('blocked66')['last_error']
            release_delete.set()
            assert (await request).status_code == 200
            assert not f.entry.exists()
    finally:
        release_delete.set()
        if request is not None:
            await asyncio.gather(request, return_exceptions=True)
        await finish(f)


@pytest.mark.asyncio
async def test_repeated_cancellation_keeps_claim_through_started_worker_cleanup(tmp_path):
    f = await setup(tmp_path, draining=True)
    task = None
    try:
        async def consume():
            async with aclosing(f.service._runner_factory('Target66', 'Synthetic wait', {'origin_user': 'u'})) as stream:
                async for _ in stream:
                    pass
        task = asyncio.create_task(consume())
        await asyncio.wait_for(f.started.wait(), 3)
        task.cancel()
        assert await asyncio.to_thread(f.cleanup_started.wait, 3)
        task.cancel()
        async with AsyncClient(transport=ASGITransport(app=f.app), base_url='http://isolated') as client:
            assert (await client.delete('/agents/Target66')).status_code == 409
            assert not task.done()
            f.cleanup_release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert (await client.delete('/agents/Target66')).status_code == 200
    finally:
        f.cleanup_release.set()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        await finish(f)


@pytest.mark.asyncio
async def test_reload_does_not_erase_old_background_activity(tmp_path):
    f = await setup(tmp_path)
    task = None
    try:
        async def consume():
            async with aclosing(f.service._runner_factory('Target66', 'Synthetic wait', {'origin_user': 'u'})) as stream:
                async for _ in stream:
                    pass
        task = asyncio.create_task(consume())
        await asyncio.wait_for(f.started.wait(), 3)
        old = f.registry['Target66']
        async with AsyncClient(transport=ASGITransport(app=f.app), base_url='http://isolated') as client:
            assert (await client.post('/agents/Target66/reload')).status_code == 200
            assert f.registry['Target66'] is not old
            assert (await client.delete('/agents/Target66')).status_code == 409
            f.release.set()
            await task
            assert (await client.delete('/agents/Target66')).status_code == 200
    finally:
        f.release.set()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        await finish(f)


def test_owner_is_explicit_and_runtime_scoped():
    from soulbot.agent_activity import AgentActivityRegistry, resolve_agent_activity
    first, second = {'Same': object()}, {'Same': object()}
    a, b = AgentActivityRegistry(first), AgentActivityRegistry(second)
    with a.claim('Same') as accepted:
        assert accepted and a.active_count('Same') == 1
        with b.deletion('Same'):
            assert b.active_count('Same') == 0
    assert a.active_count('Same') == 0
    assert resolve_agent_activity(first, None, SimpleNamespace(agent_activity=a)) is a
    assert resolve_agent_activity(first, a, SimpleNamespace(agent_activity=a)) is a
    with pytest.raises(ValueError, match='actual Agent registry'):
        resolve_agent_activity(second, a)
    with pytest.raises(ValueError, match='actual Agent registry'):
        resolve_agent_activity(first, a, SimpleNamespace(agent_activity=AgentActivityRegistry(first)))
    with pytest.raises(TypeError):
        resolve_agent_activity(first, object())
    with a.claim('Missing') as accepted:
        assert not accepted and a.active_count('Missing') == 0


@pytest.mark.asyncio
async def test_iterator_close_retains_activity_until_real_cleanup_finishes():
    from soulbot.agent_activity import AgentActivityRegistry, AgentBackgroundActiveError, BackgroundRunnerFactory
    owner = AgentActivityRegistry({'Same': object()})
    cleanup_started, cleanup_release = threading.Event(), threading.Event()

    async def original(*args):
        try:
            yield 'one'
        finally:
            def cleanup():
                cleanup_started.set()
                assert cleanup_release.wait(5)
            await run_blocking_to_completion(cleanup, operation_name='Iterator cleanup')

    stream = BackgroundRunnerFactory(original, owner)('Same', '', {})
    assert await anext(stream) == 'one'
    closing = asyncio.create_task(stream.aclose())
    try:
        assert await asyncio.to_thread(cleanup_started.wait, 3)
        with pytest.raises(AgentBackgroundActiveError):
            with owner.deletion('Same'):
                pytest.fail('Active close must not allow deletion')
        closing.cancel()
        cleanup_release.set()
        with pytest.raises(asyncio.CancelledError):
            await closing
        assert owner.active_count('Same') == 0
    finally:
        cleanup_release.set()
        await asyncio.gather(closing, return_exceptions=True)


@pytest.mark.asyncio
async def test_missing_target_retires_cached_runner_without_invoking_receiver():
    from soulbot.agent_activity import AgentActivityRegistry, BackgroundRunnerFactory
    called, retired = [], []

    async def original(*args):
        called.append(True)
        yield 'must not execute'

    wrapped = BackgroundRunnerFactory(original, AgentActivityRegistry({}), on_missing=retired.append)
    assert [event async for event in wrapped('Gone', '', {})] == []
    assert retired == ['Gone'] and called == []


def test_shared_owner_can_coordinate_other_event_loop_threads():
    from soulbot.agent_activity import AgentActivityRegistry, AgentBackgroundActiveError
    owner = AgentActivityRegistry({'Same': object()})
    started, release = threading.Event(), threading.Event()

    def other_loop():
        async def hold():
            with owner.claim('Same'):
                started.set()
                assert await asyncio.to_thread(release.wait, 3)
        asyncio.run(hold())

    thread = threading.Thread(target=other_loop)
    thread.start()
    try:
        assert started.wait(3)
        with pytest.raises(AgentBackgroundActiveError):
            with owner.deletion('Same'):
                pytest.fail('Other event loop still owns activity')
    finally:
        release.set()
        thread.join(4)
    assert not thread.is_alive() and owner.active_count('Same') == 0
