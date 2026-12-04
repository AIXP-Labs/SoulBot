"""Accepted producer setup and diagnostic metadata use synthetic local runners."""
import asyncio
from types import SimpleNamespace

import pytest

from soulbot import host_publication
from soulbot.agents.invocation_context import RunConfig
from soulbot.events import Content, Event, Part
from soulbot.runs import RunStatus, SessionKey, SessionRunManager, SQLiteRunStore


class Runner:
    agent = SimpleNamespace(name='synthetic')

    async def run(self, **_kwargs):
        yield Event(author='synthetic', content=Content(parts=[Part(text='SYNTHETIC')]))


async def start(manager, key, runner):
    return await manager.start_run(runner=runner, key=key, message='SYNTHETIC',
                                   source_channel='test', run_config=RunConfig())


async def settled(manager, run_id):
    async with asyncio.timeout(5):
        while True:
            record = await manager.store.get_run(run_id)
            if record.status.terminal and run_id not in manager._tasks:
                return record
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['agent_name', 'bus'])
async def test_metadata_failure_rejects_before_acceptance_and_allows_retry(tmp_path, field):
    class Broken(Runner):
        def __getattribute__(self, name):
            if name == field:
                raise RuntimeError('SYNTHETIC METADATA FAILURE')
            return super().__getattribute__(name)

    manager = SessionRunManager(SQLiteRunStore(tmp_path / 'runs.db'), enable_heartbeat=False)
    key = SessionKey('app', 'user', 'metadata')
    try:
        with pytest.raises(RuntimeError, match='SYNTHETIC METADATA'):
            await start(manager, key, Broken())
        assert await manager.store.list_runs(key) == []
        assert not manager._tasks and not manager._lifecycle_operations
        good = await start(manager, key, Runner())
        assert (await settled(manager, good.run_id)).status is RunStatus.COMPLETED
    finally:
        await manager.shutdown(timeout=1)


@pytest.mark.asyncio
async def test_publication_owner_is_snapshotted_once_before_acceptance(tmp_path):
    observed = []

    class Once(Runner):
        reads = 0

        @property
        def agent_name(self):
            self.reads += 1
            if self.reads != 1:
                raise RuntimeError('MUST NOT READ AFTER ACCEPTANCE')
            return 'snapshot-owner'

        async def run(self, **kwargs):
            observed.append(host_publication._RUN.get().owner)
            async for event in super().run(**kwargs):
                yield event

    manager = SessionRunManager(SQLiteRunStore(tmp_path / 'runs.db'), enable_heartbeat=False)
    runner = Once()
    try:
        record = await start(manager, SessionKey('app', 'user', 'once'), runner)
        assert (await settled(manager, record.run_id)).status is RunStatus.COMPLETED
        assert runner.reads == 1 and observed == ['snapshot-owner']
        assert host_publication._RUN.get() is None
    finally:
        await manager.shutdown(timeout=1)


@pytest.mark.asyncio
async def test_publication_bind_failure_terminalizes_and_releases_session(tmp_path, monkeypatch):
    manager = SessionRunManager(SQLiteRunStore(tmp_path / 'runs.db'), enable_heartbeat=False)
    key = SessionKey('app', 'user', 'bind')

    def fail(*_args):
        raise RuntimeError('SYNTHETIC BIND FAILURE')

    try:
        with monkeypatch.context() as patch:
            patch.setattr(host_publication, 'bind_run', fail)
            record = await start(manager, key, Runner())
            failed = await settled(manager, record.run_id)
        assert failed.status is RunStatus.FAILED and failed.error_code == 'RUN_FAILED'
        assert await manager.store.get_active_run(key) is None
        retry = await start(manager, key, Runner())
        assert (await settled(manager, retry.run_id)).status is RunStatus.COMPLETED
    finally:
        await manager.shutdown(timeout=1)


@pytest.mark.asyncio
async def test_publication_reset_failure_still_removes_confirmed_producer(tmp_path, monkeypatch):
    manager = SessionRunManager(SQLiteRunStore(tmp_path / 'runs.db'), enable_heartbeat=False)
    key = SessionKey('app', 'user', 'reset')
    original = host_publication.reset_run

    def fail(token):
        original(token)
        raise RuntimeError('SYNTHETIC RESET FAILURE')

    try:
        with monkeypatch.context() as patch:
            patch.setattr(host_publication, 'reset_run', fail)
            record = await start(manager, key, Runner())
            producer = manager._tasks[record.run_id].task
            result = await asyncio.gather(producer, return_exceptions=True)
            assert isinstance(result[0], RuntimeError)
            assert (await settled(manager, record.run_id)).status is RunStatus.COMPLETED
        assert not manager._tasks
        retry = await start(manager, key, Runner())
        assert (await settled(manager, retry.run_id)).status is RunStatus.COMPLETED
    finally:
        await manager.shutdown(timeout=1)
