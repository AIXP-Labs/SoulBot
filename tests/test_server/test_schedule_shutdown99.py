"""Official Host shutdown hands off metadata, not arbitrary receiver execution."""
from __future__ import annotations
from contextlib import closing

import asyncio
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI

from soulbot.events import Content, Event, Part
from soulbot.scheduler.cron import JOB_DEFERRED, CronScheduler
from soulbot.scheduler.heartbeat_store import HeartbeatStore
from soulbot.scheduler.schedule_service import ScheduleService
from soulbot.scheduler.sqlite_store import SqliteScheduleStore
from soulbot.server.lifecycle import register_cron_lifecycle


async def until(predicate):
    async def wait():
        while not predicate():
            await asyncio.sleep(.005)
    await asyncio.wait_for(wait(), 8)


async def receiver(*_args):
    yield Event(author='Receiver', content=Content(parts=[Part(text='known shutdown final99')]))


async def lifecycle_handlers(app, name):
    # Current FastAPI exposes the actual registered handlers; its APIRouter
    # no longer has the old startup()/shutdown() convenience methods.
    for handler in getattr(app.router, f'on_{name}'):
        await handler()


def make_service(tmp_path, *, channel='heartbeat', history=None, factory=receiver, shutdown_timeout=5):
    cron = CronScheduler(shutdown_timeout=shutdown_timeout)
    store = SqliteScheduleStore(str(tmp_path / 'schedule.db'))
    service = ScheduleService(cron, store=store, heartbeat_store=history, runner_factory=factory)
    service.add({'type': 'once', 'run_at': (datetime.now() + timedelta(seconds=60)).isoformat()},
                task={'id': 'one', 'message': 'synthetic only'}, origin_channel=channel,
                from_agent='Receiver', to_agent='Receiver')
    return cron, store, service


class GatedHistory(HeartbeatStore):
    def __init__(self, path):
        super().__init__(str(path))
        self.entered = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()

    def record(self, *args, **kwargs):
        try:
            result = super().record(*args, **kwargs)
            self.entered.set()
            assert self.release.wait(12)
            return result
        finally:
            self.finished.set()


@pytest.mark.parametrize('mode', ['healthy', 'before_commit', 'after_commit'])
def test_actual_uvicorn_run_finishes_metadata_before_loop_teardown(tmp_path, mode):
    """Server.run owns the loop; no test task calls loop.close/cancel_all."""
    process = subprocess.run(
        [sys.executable, '-B', '-X', 'utf8', __file__, '--server-case', mode, str(tmp_path)],
        capture_output=True, text=True, encoding='utf-8', timeout=40, check=False,
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'), cwd=tmp_path,
    )
    (tmp_path / 'server.stdout').write_text(process.stdout, encoding='utf-8')
    (tmp_path / 'server.stderr').write_text(process.stderr, encoding='utf-8')
    assert process.returncode == 0, process.stderr
    proof = json.loads((tmp_path / 'server_result.json').read_text(encoding='utf-8'))
    assert proof['receiver_calls'] == 1 and proof['heartbeat_count'] == 1
    assert proof['row']['status'] == 'completed' and proof['row']['run_count'] == 1
    assert proof['row']['last_result'] == 'known shutdown final99'
    assert proof['row']['last_error'] is None
    assert proof['lifespan']['pending_tails'] == 0 and proof['lifespan']['worker_done']
    assert proof['loop_cancelled_tails'] == 0
    assert proof['port_free'] and proof['control_done'] and proof['children'] == []


@pytest.mark.parametrize('cancel_count', [0, 2])
async def test_shutdown_without_cron_drains_owned_history_and_remembers_cancel(tmp_path, cancel_count):
    history = GatedHistory(tmp_path / 'heartbeat.db')
    _cron, store, service = make_service(tmp_path, history=history)
    dispatch = asyncio.create_task(service.fire_now('one'))
    await until(history.entered.is_set)
    app = FastAPI()
    register_cron_lifecycle(app, None, schedule_service=service)
    shutdown = asyncio.create_task(lifecycle_handlers(app, 'shutdown'))
    try:
        await until(lambda: service._closing)
        for _ in range(cancel_count):
            shutdown.cancel()
            await asyncio.sleep(.01)
        assert not shutdown.done() and not history.finished.is_set()
        history.release.set()
        if cancel_count:
            with pytest.raises(asyncio.CancelledError):
                await shutdown
        else:
            await shutdown
        await dispatch
        row = store.get_entry('one')
        assert row.status == 'completed' and row.last_result == 'known shutdown final99'
        assert history.finished.is_set()
        assert (await service.drain_metadata())['metadata_pending'] == 0
    finally:
        history.release.set()
        await asyncio.gather(dispatch, shutdown, return_exceptions=True)


async def test_caller_cancel_during_bounded_stop_does_not_skip_metadata(tmp_path):
    history = GatedHistory(tmp_path / 'heartbeat.db')
    _cron, store, service = make_service(tmp_path, history=history)
    dispatch = asyncio.create_task(service.fire_now('one'))
    await until(history.entered.is_set)
    stop_entered, release_stop = asyncio.Event(), asyncio.Event()

    class Clock:
        async def start(self):
            pass

        async def stop(self):
            stop_entered.set()
            await release_stop.wait()

    app = FastAPI()
    register_cron_lifecycle(app, Clock(), schedule_service=service)
    shutdown = asyncio.create_task(lifecycle_handlers(app, 'shutdown'))
    try:
        await stop_entered.wait()
        shutdown.cancel()
        shutdown.cancel()
        release_stop.set()
        await asyncio.sleep(.02)
        assert not shutdown.done() and not history.finished.is_set()
        history.release.set()
        with pytest.raises(asyncio.CancelledError):
            await shutdown
        await dispatch
        assert store.get_entry('one').run_count == 1
    finally:
        history.release.set()
        release_stop.set()
        await asyncio.gather(dispatch, shutdown, return_exceptions=True)


async def test_close_admission_defers_auto_and_refuses_manual_without_consuming_once(tmp_path):
    cron, store, service = make_service(tmp_path)
    await service.begin_shutdown()
    assert await service._on_fired('one') is JOB_DEFERRED
    with pytest.raises(RuntimeError, match='shutting down'):
        await service.fire_now('one')
    assert store.get_entry('one').run_count == 0
    assert not cron.get_job('sched:one').trigger.fired
    service.pause('one')
    assert service.get('one')['status'] == 'paused'
    assert (await service.drain_metadata())['unsettled_receiver_operations'] == 0


async def test_unfinished_receiver_is_reported_not_added_to_metadata_join(tmp_path):
    entered, release, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def unfinished(*_args):
        entered.set()
        try:
            await release.wait()
            yield Event(author='Receiver', content=Content(parts=[Part(text='done')]))
        finally:
            closed.set()

    _cron, _store, service = make_service(tmp_path, channel='web', factory=unfinished)
    dispatch = asyncio.create_task(service.fire_now('one'))
    try:
        await entered.wait()
        await service.begin_shutdown()
        report = await asyncio.wait_for(service.drain_metadata(), .5)
        assert report['metadata_pending'] == 0 and report['unsettled_receiver_operations'] == 1
        assert not dispatch.done() and not closed.is_set()
    finally:
        release.set()
        await dispatch
    assert closed.is_set()
    assert (await service.drain_metadata())['unsettled_receiver_operations'] == 0


async def test_foreign_loop_tail_is_rejected_without_cancelling_it(tmp_path):
    history = GatedHistory(tmp_path / 'heartbeat.db')
    _cron, store, service = make_service(tmp_path, history=history)
    errors = []

    def owner():
        try:
            asyncio.run(service.fire_now('one'))
        except BaseException as exc:
            errors.append(type(exc).__name__)

    thread = threading.Thread(target=owner)
    thread.start()
    try:
        await until(history.entered.is_set)
        await service.begin_shutdown()
        with pytest.raises(RuntimeError, match='owner event loop'):
            await service.drain_metadata()
        assert not history.finished.is_set() and thread.is_alive()
    finally:
        history.release.set()
        await asyncio.to_thread(thread.join, 8)
    assert not thread.is_alive() and not errors and store.get_entry('one').run_count == 1
    assert (await service.drain_metadata())['metadata_pending'] == 0


@pytest.mark.parametrize('change', ['keep', 'modify', 'cancel'])
async def test_history_tail_respects_definition_and_terminal_failure_fence(tmp_path, change):
    history = GatedHistory(tmp_path / 'heartbeat.db')
    _cron, store, service = make_service(tmp_path, history=history)
    dispatch = asyncio.create_task(service.fire_now('one'))
    await until(history.entered.is_set)
    if change == 'keep':
        with closing(sqlite3.connect(tmp_path / 'schedule.db')) as db, db:
            db.execute("CREATE TRIGGER reject_terminal BEFORE INSERT ON schedules "
                       "WHEN NEW.status='completed' BEGIN SELECT RAISE(ABORT,'fixture failure'); END")
    elif change == 'modify':
        service.modify('one', trigger={'type': 'interval', 'seconds': 600})
    else:
        service.cancel('one')
    await service.begin_shutdown()
    drain = asyncio.create_task(service.drain_metadata())
    history.release.set()
    report = await drain
    result = await asyncio.gather(dispatch, return_exceptions=True)
    assert report['metadata_pending'] == 0 and history.count() == 1
    if change == 'keep':
        assert isinstance(result[0], sqlite3.IntegrityError)
        assert service.get('one')['persistence_pending'] is True
        assert store.get_entry('one').status == 'active'
        with closing(sqlite3.connect(tmp_path / 'schedule.db')) as db, db:
            db.execute('DROP TRIGGER reject_terminal')
        assert service.restore() == 0
        assert store.get_entry('one').status == 'completed'
        assert 'persistence_pending' not in service.get('one')
    else:
        assert result == [None]
        assert store.get_entry('one').status == ('active' if change == 'modify' else 'completed')
        assert store.get_entry('one').last_result is None


async def test_nonheartbeat_and_ordinary_cron_restart_remain_supported(tmp_path):
    cron, store, service = make_service(tmp_path, channel='web')
    await cron.start()
    await cron.stop()
    await cron.start()
    try:
        await service.fire_now('one')
        assert store.get_entry('one').last_result == 'known shutdown final99'
    finally:
        await cron.stop()
    await service.begin_shutdown()
    report = await service.drain_metadata()
    assert report['metadata_pending'] == report['unsettled_receiver_operations'] == 0


async def test_legacy_lifecycle_without_service_and_internal_stop_cancel():
    stopped = []

    class Clock:
        async def start(self):
            stopped.append('start')

        async def stop(self):
            stopped.append('stop')
            raise asyncio.CancelledError

    class Service:
        async def begin_shutdown(self):
            stopped.append('begin')

        async def drain_metadata(self):
            stopped.append('drain')
            return {'metadata_pending': 0, 'unsettled_receiver_operations': 0}

    app = FastAPI()
    register_cron_lifecycle(app, Clock(), schedule_service=Service())
    await lifecycle_handlers(app, 'startup')
    with pytest.raises(asyncio.CancelledError):
        await lifecycle_handlers(app, 'shutdown')
    assert stopped == ['start', 'begin', 'stop', 'drain']
    legacy = FastAPI()
    register_cron_lifecycle(legacy, None)
    assert not legacy.router.on_shutdown


@pytest.mark.parametrize('after_commit', [False, True])
async def test_history_failure_keeps_known_final_and_actual_once_status(tmp_path, after_commit):
    class FailingHistory(HeartbeatStore):
        def record(self, *args, **kwargs):
            result = super().record(*args, **kwargs)
            if after_commit:
                raise RuntimeError('fixture ACK failure after real COMMIT')
            return result

    history = FailingHistory(str(tmp_path / 'heartbeat.db'))
    if not after_commit:
        with closing(sqlite3.connect(tmp_path / 'heartbeat.db')) as db, db:
            table = db.execute("SELECT name FROM sqlite_master WHERE type='table' "
                               "AND name NOT LIKE 'sqlite_%'").fetchone()[0]
            db.execute(f'CREATE TRIGGER reject_history BEFORE INSERT ON {table} '
                       "BEGIN SELECT RAISE(ABORT,'fixture history failure'); END")
    _cron, store, service = make_service(tmp_path, history=history)
    await service.fire_now('one')
    await service.begin_shutdown()
    assert (await service.drain_metadata())['metadata_pending'] == 0
    row = store.get_entry('one')
    assert row.status == 'completed' and row.run_count == 1
    assert row.last_result == 'known shutdown final99'
    assert row.last_error.startswith('Heartbeat history persistence failed:')
    assert history.count() == int(after_commit)


async def test_bounded_stop_does_not_add_uncooperative_receiver_to_host_join(tmp_path):
    entered, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def unfinished(*_args):
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            await release.wait()
        yield Event(author='Receiver', content=Content(parts=[Part(text='late final')]))

    cron, _store, service = make_service(tmp_path, channel='web', factory=unfinished, shutdown_timeout=.02)
    # Public debug task is not clock-owned; use an actually due automatic timer.
    service.modify('one', trigger={'type': 'once', 'delay': .01})
    await cron.start()
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await service.begin_shutdown()
        await asyncio.wait_for(cron.stop(), .5)
        assert cancelled.is_set()
        report = await asyncio.wait_for(service.drain_metadata(), .5)
        assert report['unsettled_receiver_operations'] == 1
        assert cron.get_stats()['detached_async_jobs'] == 1
    finally:
        release.set()
        await until(lambda: cron.get_stats()['detached_async_jobs'] == 0)
        await cron.stop()


async def test_drain_rechecks_metadata_entering_while_earlier_tail_is_awaited(tmp_path):
    entered = {key: threading.Event() for key in ('one', 'two')}
    release = {key: threading.Event() for key in ('one', 'two')}
    second_receiver = asyncio.Event()

    class History(HeartbeatStore):
        def record(self, *args, **kwargs):
            result = super().record(*args, **kwargs)
            key = kwargs['entry_id']
            entered[key].set()
            assert release[key].wait(8)
            return result

    async def factory(_agent, message, _context):
        if message == 'second':
            await second_receiver.wait()
        async for event in receiver():
            yield event

    history = History(str(tmp_path / 'heartbeat.db'))
    _cron, store, service = make_service(tmp_path, history=history, factory=factory)
    service.add({'type': 'once', 'delay': 600}, task={'id': 'two', 'message': 'second'},
                origin_channel='heartbeat', from_agent='Receiver', to_agent='Receiver')
    first = asyncio.create_task(service.fire_now('one'))
    second = asyncio.create_task(service.fire_now('two'))
    await until(entered['one'].is_set)
    await until(lambda: service.get('two')['run_count'] == 1)
    await service.begin_shutdown()
    drain = asyncio.create_task(service.drain_metadata())
    try:
        await asyncio.sleep(.01)
        second_receiver.set()
        await until(entered['two'].is_set)
        release['one'].set()
        await first
        await asyncio.sleep(.02)
        assert not drain.done(), 'drain must resnapshot the second registered metadata owner'
        release['two'].set()
        assert (await drain)['metadata_pending'] == 0
        await second
        assert history.count() == 2
        assert all(store.get_entry(key).status == 'completed' for key in entered)
    finally:
        second_receiver.set()
        for gate in release.values():
            gate.set()
        await asyncio.gather(first, second, drain, return_exceptions=True)


def server_case(mode, directory):
    """Finite ACK control; baseline releases only on real loop-teardown cancel."""
    import psutil
    import uvicorn

    from soulbot.agents import BaseAgent
    from soulbot.cli import _build_prebound_uvicorn_server, _reserve_server_socket
    from soulbot.runs import SessionRunManager, SQLiteRunStore
    from soulbot.server.api_server import create_app
    from soulbot.sessions import InMemorySessionService

    started, release, finished, drain_entered, lifespan_ended = (threading.Event() for _ in range(5))
    cancelled_tails, calls, errors, lifespan = [], [], [], {}

    class NoModel(BaseAgent):
        async def _run_async_impl(self, ctx):
            raise AssertionError('NO_MODEL_ALLOWED')
            yield ctx

    class History(HeartbeatStore):
        def record(self, *args, **kwargs):
            try:
                if mode == 'before_commit':
                    started.set()
                result = super().record(*args, **kwargs)
                started.set()
                if mode == 'after_commit':
                    assert release.wait(18)
                return result
            finally:
                finished.set()

    class ObservedService(ScheduleService):
        async def drain_metadata(self):
            drain_entered.set()
            return await super().drain_metadata()

    async def actual_receiver(*_args):
        calls.append(1)
        async for event in receiver():
            yield event

    history = History(str(directory / 'heartbeat.db'))
    store = SqliteScheduleStore(str(directory / 'schedule.db'))
    cron = CronScheduler()  # Actual default five-second bounded stop.
    service = ObservedService(cron, store=store, heartbeat_store=history, runner_factory=actual_receiver)
    service.add({'type': 'once', 'delay': .05}, task={'id': 'one', 'message': 'synthetic'},
                origin_channel='heartbeat', from_agent='Receiver', to_agent='Receiver')
    manager = SessionRunManager(SQLiteRunStore(':memory:'), enable_heartbeat=False)
    app = create_app(agents={'Receiver': NoModel(name='Receiver')},
                     session_service=InMemorySessionService(), run_manager=manager,
                     schedule_service=service, heartbeat_store=history, cron=cron, dev_ui=False)
    sock = _reserve_server_socket('127.0.0.1', 0)
    port = sock.getsockname()[1]
    server = _build_prebound_uvicorn_server(uvicorn.Config(
        app, host='127.0.0.1', port=port, access_log=False, log_config=None,
        timeout_graceful_shutdown=5))

    def tail_done(task):
        cancelled_tails.append(task.cancelled())
        release.set()

    async def observe_end():
        tails = [task for task in asyncio.all_tasks() if
                 getattr(task.get_coro(), '__qualname__', '') ==
                 'ScheduleService._on_fired_inner.<locals>.settle_terminal']
        lifespan.update(pending_tails=len(tails), worker_done=finished.is_set(), stats=cron.get_stats())
        for task in tails:
            task.add_done_callback(tail_done)
        lifespan_ended.set()

    app.router.add_event_handler('shutdown', observe_end)
    writer_ready = threading.Event()

    def control():
        writer = None
        try:
            if mode == 'before_commit':
                writer = sqlite3.connect(directory / 'heartbeat.db', timeout=5)
                writer.execute('BEGIN IMMEDIATE')
            writer_ready.set()
            assert started.wait(10)
            if mode == 'healthy':
                release.set()
            server.should_exit = True
            if mode != 'healthy':
                # Correct Host enters drain before lifespan ends. The old Host
                # never calls it; its actual Runner.close cancellation releases
                # the same finite fixture gate. No cancellation hook is added.
                for _ in range(1600):
                    if drain_entered.is_set() or release.is_set():
                        break
                    threading.Event().wait(.01)
                else:
                    raise AssertionError('no shutdown handoff within fixture bound')
                release.set()
        except BaseException as exc:
            errors.append(type(exc).__name__)
            release.set()
            server.should_exit = True
        finally:
            if writer is not None:
                writer.rollback()
                writer.close()

    controller = threading.Thread(target=control)
    controller.start()
    assert writer_ready.wait(5)
    identity = {'pid': os.getpid(), 'birth': psutil.Process().create_time(), 'port': port}
    try:
        server.run(sockets=[sock])
    finally:
        release.set()
        sock.close()
        controller.join(18)
    assert not controller.is_alive() and not errors and finished.is_set()
    with socket.socket() as check:
        check.bind(('127.0.0.1', port))
    row = store.get_entry('one')
    proof = dict(mode=mode, identity=identity, receiver_calls=len(calls), heartbeat_count=history.count(),
                 row={'status': row.status, 'run_count': row.run_count, 'last_result': row.last_result,
                      'last_error': row.last_error}, lifespan=lifespan,
                 loop_cancelled_tails=sum(cancelled_tails), port_free=True,
                 control_done=True, children=[p.pid for p in psutil.Process().children()],
                 actual_uvicorn_run=True, default_cron_stop=True, model_calls=0, HTTP_requests=0)
    (directory / 'server_result.json').write_text(json.dumps(proof, indent=2), encoding='utf-8')
    print(json.dumps(proof))


if __name__ == '__main__':
    assert sys.argv[1] == '--server-case'
    server_case(sys.argv[2], Path(sys.argv[3]))
