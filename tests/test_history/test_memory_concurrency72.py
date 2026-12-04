"""Instance-local Memory History commits/snapshots; no models or external state."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import dis
import inspect
from pathlib import Path
import sys
import threading

import pytest

from soulbot.agents import BaseAgent
from soulbot.events import Content, Event, Part
from soulbot.history import InMemoryChatHistoryService
from soulbot.runners import Runner
from soulbot.sessions import InMemorySessionService


_FILE = inspect.getsourcefile(InMemoryChatHistoryService)


def _line(fragment):
    return next(index for index, line in enumerate(Path(_FILE).read_text(encoding='utf-8').splitlines(), 1)
                if line.strip() == fragment)


def _loop(operation, *, trace=None, done=None):
    if trace is not None:
        sys.settrace(trace)
    try:
        return asyncio.run(operation())
    finally:
        sys.settrace(None)
        if done is not None:
            done.set()


def test_real_runner_two_loops_do_not_reuse_id_or_cross_app():
    service, history = InMemorySessionService(), InMemoryChatHistoryService()
    entered, release, attempted, finished = (threading.Event() for _ in range(4))
    append_line = _line('self._messages.append(msg)')
    calls = []

    class Receiver(BaseAgent):
        async def _run_async_impl(self, ctx):
            calls.append(ctx.session.app_name)
            yield Event(author=self.name, invocation_id=ctx.invocation_id,
                content=Content(role='model', parts=[Part(text='assistant-' + ctx.session.app_name)]))

    runners = {app: Runner(agent=Receiver(name='Agent', engine_backend=None), app_name=app,
        session_service=service, history_service=history) for app in ('AppA', 'AppB')}

    def pause_first(frame, event, _arg):
        if frame.f_code.co_filename == _FILE and frame.f_code.co_name == 'add_message' and event == 'line' and frame.f_lineno == append_line and frame.f_locals['role'] == 'user':
            entered.set()
            if not release.wait(10):
                raise TimeoutError('Synthetic first writer release deadline')
        return pause_first

    def observe_second(frame, event, _arg):
        if frame.f_code.co_filename == _FILE and frame.f_code.co_name == 'add_message' and event == 'call':
            attempted.set()
        return observe_second

    async def run(app):
        return [event async for event in runners[app].run(user_id='u', session_id='same', message='user-' + app)]

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(_loop, lambda: run('AppA'), trace=pause_first)
        b = None
        try:
            assert entered.wait(10)
            b = pool.submit(_loop, lambda: run('AppB'), trace=observe_second, done=finished)
            assert attempted.wait(10)
            completed_before_first_release = finished.wait(0.2)
        finally:
            release.set()
            a.result(timeout=15)
            if b is not None:
                b.result(timeout=15)

    async def verify():
        rows = await history.get_session_history('same', user_id='u')
        assert len(rows) == len({row.id for row in rows}) == 4
        for app in ('AppA', 'AppB'):
            scoped = await history.for_app(app).get_session_history('same', user_id='u')
            assert [row.content for row in scoped] == ['user-' + app, 'assistant-' + app]
            assert len((await service.get_session(app, 'u', 'same')).events) == 2
    asyncio.run(verify())
    assert not completed_before_first_release
    assert sorted(calls) == ['AppA', 'AppB']


def test_concurrent_other_app_insert_survives_session_delete():
    history = InMemoryChatHistoryService()
    async def seed():
        await history.for_app('A').add_message('u', 'Agent', 'same', 'user', 'old-A')
        await history.for_app('B').add_message('u', 'Agent', 'same', 'user', 'keep-B')
    asyncio.run(seed())
    entered, release, attempted, finished = (threading.Event() for _ in range(4))
    store_offset = next(item.offset for item in dis.get_instructions(InMemoryChatHistoryService.delete_session_history)
                        if item.opname == 'STORE_ATTR' and item.argval == '_messages')
    assignment_line_offset = max(offset for offset, _line_number in dis.findlinestarts(
        InMemoryChatHistoryService.delete_session_history.__code__) if offset <= store_offset)

    def pause_delete(frame, event, _arg):
        if frame.f_code.co_filename == _FILE and frame.f_code.co_name == 'delete_session_history':
            if event == 'line' and frame.f_lasti == assignment_line_offset:
                entered.set()
                if not release.wait(10):
                    raise TimeoutError('Synthetic delete release deadline')
        return pause_delete

    def observe_insert(frame, event, _arg):
        if frame.f_code.co_filename == _FILE and frame.f_code.co_name == 'add_message' and event == 'call':
            attempted.set()
        return observe_insert

    with ThreadPoolExecutor(max_workers=2) as pool:
        deleting = pool.submit(_loop, lambda: history.for_app('A').delete_session_history('same'), trace=pause_delete)
        inserting = None
        try:
            assert entered.wait(10)
            inserting = pool.submit(_loop,
                lambda: history.for_app('C').add_message('u', 'Agent', 'same', 'assistant', 'keep-C'),
                trace=observe_insert, done=finished)
            assert attempted.wait(10)
            completed_before_delete_commit = finished.wait(0.2)
        finally:
            release.set()
            removed = deleting.result(timeout=15)
            if inserting is not None:
                inserting.result(timeout=15)
    assert removed == 1 and not completed_before_delete_commit
    async def verify():
        assert await history.for_app('A').count('u') == 0
        assert [row.content for row in await history.for_app('B').get_session_history('same')] == ['keep-B']
        assert [row.content for row in await history.for_app('C').get_session_history('same')] == ['keep-C']
    asyncio.run(verify())


async def test_same_loop_concurrent_callers_keep_unique_ids_and_scope():
    history = InMemoryChatHistoryService()
    async def write(app):
        for index in range(30):
            await history.for_app(app).add_message('u', 'Agent', 's', 'user', f'{app}-{index}')
            await asyncio.sleep(0)
    await asyncio.gather(write('A'), write('B'))
    rows = await history.get_session_history('s')
    assert len(rows) == len({row.id for row in rows}) == 60
    assert await history.for_app('A').count('u') == await history.for_app('B').count('u') == 30


def test_parallel_writes_queries_and_other_app_deletions_are_coherent():
    history = InMemoryChatHistoryService()
    start = threading.Barrier(4)
    async def writer(app):
        for index in range(40):
            await history.for_app(app).add_message('u', 'Agent', 'same', 'user', f'{app}-{index}')
    async def reader():
        view = history.for_app('A')
        for _ in range(40):
            for query in (view.get_session_history('same'), view.get_agent_history('u', 'Agent'), view.search('u', 'Agent', 'A-')):
                assert all(row.content.startswith('A-') for row in await query)
            assert 0 <= await view.count('u') <= 40
    async def deleter():
        for _ in range(40):
            assert 0 <= await history.for_app('B').delete_agent_history('u', 'Agent') <= 40
    def run(operation):
        start.wait(10)
        return _loop(operation)
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(run, operation) for operation in (lambda: writer('A'), lambda: writer('B'), reader, deleter)]
        for job in jobs:
            job.result(timeout=15)
    assert asyncio.run(history.for_app('A').count('u')) == 40


async def test_bare_null_app_views_and_copy_contract_are_preserved():
    history = InMemoryChatHistoryService()
    await history.add_message('u', 'Agent', 'same', 'user', 'legacy-null', l2_json='legacy-l2')
    await history.for_app('').add_message('u', 'Agent', 'same', 'assistant', 'empty-App')
    view = history.for_app('A')
    await view.add_message('u', 'Agent', 'same', 'user', 'A-body', l2_json='A-l2')
    rows = await view.get_session_history('same')
    rows[0].content = 'caller-mutated'
    assert [row.content for row in await view.search('u', 'Agent', 'A-body')] == ['A-body']
    assert [row.l2_json for row in await view.get_agent_history('u', 'Agent')] == ['A-l2']
    assert await view.delete_session_history('same') == 1
    assert [row.content for row in await history.get_session_history('same')] == ['legacy-null', 'empty-App']
    assert await history.count('u') == 2


def test_independent_memory_backend_does_not_wait_for_other_instance():
    first, other = InMemoryChatHistoryService(), InMemoryChatHistoryService()
    entered, release = threading.Event(), threading.Event()
    append_line = _line('self._messages.append(msg)')
    def trace(frame, event, _arg):
        if frame.f_code.co_filename == _FILE and frame.f_code.co_name == 'add_message' and event == 'line' and frame.f_lineno == append_line:
            entered.set()
            if not release.wait(10):
                raise TimeoutError('Synthetic independent instance deadline')
        return trace
    with ThreadPoolExecutor(max_workers=2) as pool:
        held = pool.submit(_loop, lambda: first.for_app('A').add_message('u', 'Agent', 's', 'user', 'A'), trace=trace)
        try:
            assert entered.wait(10)
            pool.submit(_loop, lambda: other.for_app('B').add_message('u', 'Agent', 's', 'user', 'B')).result(timeout=5)
        finally:
            release.set()
            held.result(timeout=15)
    assert asyncio.run(other.for_app('B').count('u')) == 1


@pytest.mark.parametrize('invalid', [True, 17, []])
async def test_invalid_scope_rejection_does_not_poison_subsequent_operations(invalid):
    history = InMemoryChatHistoryService()
    with pytest.raises(TypeError):
        await history.add_message('u', 'Agent', 's', 'user', 'bad', app_name=invalid)
    await history.for_app('A').add_message('u', 'Agent', 's', 'user', 'valid')
    assert await history.for_app('A').count('u') == 1


async def test_dto_validation_failure_releases_lock_without_partial_record():
    from pydantic import ValidationError
    history = InMemoryChatHistoryService()
    with pytest.raises(ValidationError):
        await history.for_app('A').add_message('u', 'Agent', 's', 'user', None)
    assert await history.count('u') == 0
    await history.for_app('A').add_message('u', 'Agent', 's', 'user', 'first valid')
    rows = await history.for_app('A').get_session_history('s')
    assert [(row.id, row.content) for row in rows] == [(1, 'first valid')]
