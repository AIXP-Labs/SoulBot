"""Host fence ownership follows public reply identity, without Engine policy."""
from __future__ import annotations

import asyncio
import json
import sys
from types import SimpleNamespace
from typing import ClassVar

import pytest

from soulbot import engine_hooks
from soulbot.agents import RunConfig
from soulbot.events import Content, Event, FunctionCall, Part
from soulbot.events.event import ExecutionActivity
from soulbot.models.base_llm import BaseLlm
from soulbot.models.llm_request import LlmResponse
from soulbot.models.registry import ModelRegistry
from soulbot.runners import Runner
from soulbot.runners.runner import (
    _capture_streamed_reports, _flush_turn_tally, _new_turn_tally, _tally_event,
)
from soulbot.server.agent_loader import AgentLoader
from soulbot.sessions import InMemorySessionService


def event(*parts, author='A', branch='parallel.A', invocation='i', partial=False, **kwargs):
    return Event(author=author, branch=branch, invocation_id=invocation, partial=partial,
                 content=Content(parts=list(parts)) if parts else None, **kwargs)


def commit(**kwargs):
    return event(Part(function_call=FunctionCall(name='node_commit')), **kwargs)


@pytest.fixture
def capture(monkeypatch):
    saved = []
    monkeypatch.setattr(engine_hooks, 'write_host_text',
                        lambda a, s, k, n, body: saved.append((k, n, body)) or 'captured')
    tally = _new_turn_tally(1)

    def push(value):
        _tally_event(tally, value)
        _capture_streamed_reports('Agent', 's', tally)

    return tally, saved, push


@pytest.mark.parametrize('identity', [dict(author='B'), dict(branch='parallel.B'), dict(invocation='j')])
def test_each_known_identity_field_isolates_text_and_commit(capture, identity):
    _, saved, push = capture
    push(event(Part(text=':::explain NodeA\nA body'), partial=True))
    push(event(Part(text='\nSIBLING\n'), **identity))
    push(commit(**identity))
    assert saved == []
    push(event(Part(text=' tail'), partial=True))
    push(commit())
    assert saved == [('explain', 'NodeA', 'A body tail\n')]


def test_two_nodes_keep_same_local_start_and_commit_independently(capture):
    tally, saved, push = capture
    for author in ('A', 'B'):
        push(event(Part(text=f':::explain Node{author}\n{author} body'), author=author,
                   branch='parallel.' + author, partial=True))
    push(commit(author='B', branch='parallel.B'))
    assert saved == [('explain', 'NodeB', 'B body\n')]
    push(event(Part(text=' tail'), partial=True))
    push(commit())
    assert saved == [('explain', 'NodeB', 'B body\n'), ('explain', 'NodeA', 'A body tail\n')]
    assert len(tally['reports_written']) == 2


def test_identical_fence_keys_are_written_once_per_stream(capture):
    _, saved, push = capture
    for author in ('A', 'B'):
        push(event(Part(text=f':::report Same\n{author}\n:::'), author=author,
                   branch='parallel.' + author))
    assert saved == [('report', 'Same', 'A\n'), ('report', 'Same', 'B\n')]


def test_activity_and_direct_are_deduplicated_only_in_their_own_branch(capture):
    tally, saved, push = capture
    for author in ('A', 'B'):
        push(event(Part(text=f':::explain Node{author}\n{author}'), author=author,
                   branch='parallel.' + author, partial=True))
    push(event(author='B', branch='parallel.B', partial=True, activity=ExecutionActivity(
        kind='tool', update_type='tool_call', label='node_commit')))
    push(commit(author='B', branch='parallel.B'))
    assert saved == [('explain', 'NodeB', 'B\n')]
    push(event(Part(text=' tail'), partial=True))
    push(commit())
    assert saved == [('explain', 'NodeB', 'B\n'), ('explain', 'NodeA', 'A tail\n')]
    assert len(tally['host_text_recoveries']) == 2


def test_new_turn_restarts_each_streams_scanner_and_written_offsets(capture):
    tally, saved, push = capture
    push(event(Part(text=':::report Same\nFirst turn\n:::')))
    next_turn = _new_turn_tally(2)
    _tally_event(next_turn, event(Part(text=':::report Same\nSecond turn\n:::')))
    _capture_streamed_reports('Agent', 's', next_turn)
    assert saved == [('report', 'Same', 'First turn\n'), ('report', 'Same', 'Second turn\n')]
    assert tally['reports_written'] == next_turn['reports_written'] == ['report:Same#0']


def test_sibling_closer_cannot_complete_another_stream(capture):
    _, saved, push = capture
    push(event(Part(text=':::report NodeA\nA'), partial=True))
    push(event(Part(text='\n:::\n'), author='B', branch='parallel.B'))
    assert saved == []
    push(event(Part(text=' tail\n:::\n'), partial=True))
    assert saved == [('report', 'NodeA', 'A tail\n')]


def test_publication_text_cannot_close_or_contaminate_model_fence(capture):
    _, saved, push = capture
    push(event(Part(text=':::explain NodeA\nA'), partial=True))
    push(event(Part(text='\nPUBLICATION\n:::\n'), host_publication={'kind': 'fixture'}))
    push(commit())
    assert saved == [('explain', 'NodeA', 'A\n')]


def test_unidentified_activity_never_guesses_between_known_streams(capture):
    _, saved, push = capture
    for author in ('A', 'B'):
        push(event(Part(text=f':::explain Node{author}\n{author}'), author=author,
                   branch='parallel.' + author, partial=True))
    push(Event(partial=True, activity=ExecutionActivity(
        kind='tool', update_type='tool_call', label='node_commit')))
    assert saved == []
    push(commit())
    assert saved == [('explain', 'NodeA', 'A\n')]


def test_partial_activity_identity_does_not_borrow_other_authors_stream(capture):
    _, saved, push = capture
    push(event(Part(text=':::explain NodeA\nA'), partial=True))
    push(Event(invocation_id='i', author='B', partial=True, activity=ExecutionActivity(
        kind='tool', update_type='tool_call', label='node_commit')))
    assert saved == []
    push(commit())
    assert saved == [('explain', 'NodeA', 'A\n')]


def test_serial_multiple_replies_and_turn_flush_keep_aggregate_timeline(capture, monkeypatch):
    tally, saved, push = capture
    for number in range(3):
        raw = f'\n:::explain Node{number}\nBody{number}'
        push(event(Part(text=raw), partial=True))
        push(event(Part(text=raw), Part(function_call=FunctionCall(name='node_commit'))))
        push(event(Part(text='\nReply complete.\n')))
    assert saved == [('explain', f'Node{n}', f'Body{n}\n') for n in range(3)]
    assert tally['text_chars'] == len(tally['visible'])
    timeline = []
    monkeypatch.setattr(engine_hooks, 'record_turn_timeline', lambda a, s, t: timeline.append(dict(t)))
    _flush_turn_tally('Agent', 's', tally)
    assert not any(key.startswith('_host_text') for key in timeline[0])
    assert 'visible' not in timeline[0] and 'reports_written' not in timeline[0]
    assert len(timeline[0]['host_text_recoveries']) == 3


def test_stream_work_is_linear_and_idle_streams_are_not_rescanned(capture):
    tally, saved, push = capture
    for number in range(32):
        push(event(Part(text=f':::explain N{number}\nbody'), author=f'A{number}',
                   branch=f'p.{number}', partial=True))
    streams = tally['_host_text_streams']
    before = {key: state['scanner'].scanned_chars for key, state in streams.items()}
    text = '\n:::report ' + 'n' * 1200 + '\r\n' + 'body' * 1000 + '\r\n:::'
    for char in text:
        push(event(Part(text=char), author='Busy', branch='p.busy', partial=True))
    assert all(streams[key]['scanner'].scanned_chars == work for key, work in before.items())
    assert sum(len(state['visible']) for state in streams.values()) == len(tally['visible'])
    assert sum(state['scanner'].scanned_chars for state in streams.values()) < 16 * len(tally['visible'])
    assert saved == [('report', 'n' * 1200, 'body' * 1000 + '\n')]


_PUBLIC = {}


def observe(*args, **kwargs):
    return None


def stop(*args, **kwargs):
    from soulbot.agents.recovery import RecoveryDecision
    return RecoveryDecision(action='stop', reason='offline observation complete')


async def read_a():
    return await _read_host('A')


async def read_b():
    return await _read_host('B')


async def _read_host(author):
    number = ParallelModel.calls[author] - 1
    node = f'Node{author}{number}'
    cache = _PUBLIC['root'] / '.execution_cache/9'
    path = cache / f'_host_explain.{node}.txt'
    other = cache / f'_host_explain.NodeA{number}.txt'
    _PUBLIC['observations'].append(dict(author=author, round=number,
        body=path.read_text(encoding='utf-8') if path.exists() else None,
        a_body=other.read_text(encoding='utf-8') if other.exists() else None))
    _PUBLIC['b_done' if author == 'B' else 'a_committed'][number].set()
    return {'offline_read_only': True}


read_a.__name__ = read_b.__name__ = 'node_commit'


class ParallelModel(BaseLlm):
    calls: ClassVar[dict] = {}

    async def generate_content_async(self, request, *, stream=False):
        author = 'A' if request.model.endswith('-a145') else 'B'
        number = self.calls.get(author, 0)
        self.calls[author] = number + 1
        if number >= _PUBLIC['rounds']:
            yield LlmResponse(content=Content(parts=[Part(text='Done ' + author)]))
            return
        node = f'Node{author}{number}'
        raw = f'\n:::explain {node}\n{author}{number} body'
        if author == 'A':
            yield LlmResponse(partial=True, content=Content(parts=[Part(text=raw)]))
            _PUBLIC['a_ready'][number].set()
            if _PUBLIC['mode'] != 'serial':
                await _PUBLIC['b_done'][number].wait()
            tail = ' tail'
            yield LlmResponse(partial=True, content=Content(parts=[Part(text=tail)]))
            yield LlmResponse(content=Content(parts=[Part(text=raw + tail),
                Part(function_call=FunctionCall(name='node_commit'))]))
        else:
            await _PUBLIC['a_ready'][number].wait()
            if _PUBLIC['mode'] == 'serial':
                await _PUBLIC['a_committed'][number].wait()
            yield LlmResponse(content=Content(parts=[Part(text=raw),
                Part(function_call=FunctionCall(name='node_commit'))]))


@pytest.fixture
def package_engine_namespace(monkeypatch):
    from tests import engine_root as engine_fixture
    from tests.test_aisop.test_inline_publication import installed_engine_namespace

    # The runner supplies an owned public stage instead of the helper's atexit
    # deleting fixture. Its existing byte/source verifier still does all checks.
    monkeypatch.setattr(engine_fixture, '_STAGED', engine_fixture.engine_root())
    with installed_engine_namespace():
        yield


@pytest.mark.parametrize(('mode', 'rounds'), [('parallel', 1), ('parallel', 2), ('serial', 2)])
async def test_public_loader_parallel_nodes_and_rounds_keep_exact_handoffs(
        tmp_path, monkeypatch, package_engine_namespace, mode, rounds):
    global _PUBLIC
    _PUBLIC = dict(mode=mode, rounds=rounds, observations=[],
        **{key: [asyncio.Event() for _ in range(rounds)]
           for key in ('a_ready', 'b_done', 'a_committed')})
    ParallelModel.calls = {}
    monkeypatch.setitem(sys.modules, '_parallel_host_fences145_fixture', sys.modules[__name__])
    monkeypatch.setattr(ModelRegistry, '_entries', list(ModelRegistry._entries))
    for author in ('a', 'b'):
        ModelRegistry.register(f'fixture-{author}145', ParallelModel)
    directory = tmp_path / 'agents/ParallelFixture145'
    (directory / 'aiap').mkdir(parents=True)
    (directory / 'agent.py').write_text('''from soulbot.agents import LlmAgent, ParallelAgent
from _parallel_host_fences145_fixture import observe, stop, read_a, read_b
a=LlmAgent(name='A',model='fixture-a145',tools=[read_a])
b=LlmAgent(name='B',model='fixture-b145',tools=[read_b])
root_agent=ParallelAgent(name='ParallelFixture145',sub_agents=[a,b],engine_backend='soulrun',
    before_agent_callback=observe,after_agent_callback=observe,recovery_callback=stop,cancel_callback=observe)
''', encoding='utf-8')
    loader = AgentLoader(tmp_path / 'agents')
    loaded = loader.load_agents()
    assert not loader.load_errors
    agent = loaded['ParallelFixture145']
    root = _PUBLIC['root'] = agent._engine_data_root
    assert root == loader.engine_dirs[agent.name] == directory.resolve() / '.soulrun_cache'
    cache = root / '.execution_cache/9'
    cache.mkdir(parents=True)
    (cache / '_index.json').write_text(json.dumps(dict(session_id='s', run_state='RUNNING',
        updated_at='2026-11-09T00:00:00Z')), encoding='utf-8')
    writes = []
    original = engine_hooks.write_host_text

    def track(*args, **kwargs):
        writes.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(engine_hooks, 'write_host_text', track)
    runner = Runner(agent=agent, app_name='App', session_service=InMemorySessionService())

    async def consume():
        return [value async for value in runner.run(user_id='u', session_id='s', message='offline',
            run_config=RunConfig(streaming=True))]

    emitted = await asyncio.wait_for(consume(), 10)
    assert emitted and not any(value.error_code for value in emitted)
    assert {value.branch for value in emitted if value.content} >= {
        'ParallelFixture145.A', 'ParallelFixture145.B'}
    assert ParallelModel.calls == {'A': rounds + 1, 'B': rounds + 1}
    rows = {(row['author'], row['round']): row for row in _PUBLIC['observations']}
    assert len(rows) == rounds * 2
    for number in range(rounds):
        assert rows['A', number]['body'] == f'A{number} body tail\n'
        assert rows['B', number]['body'] == f'B{number} body\n'
        assert rows['B', number]['a_body'] == (f'A{number} body tail\n' if mode == 'serial' else None)
    assert len([args for args in writes if args[2] == 'explain']) == rounds * 2
    ModelRegistry.resolve.cache_clear()


def test_namespace_helper_keeps_unknown_source_rejection(tmp_path, monkeypatch):
    from soulrun.errors import EngineUnavailable
    from tests.test_aisop.test_inline_publication import installed_engine_namespace

    foreign = SimpleNamespace(__file__=str(tmp_path / 'foreign.py'))
    monkeypatch.setitem(sys.modules, 'lib.unknown145', foreign)
    with pytest.raises(EngineUnavailable) as caught:
        with installed_engine_namespace():
            pytest.fail('Unknown source must never be removed to make the Loader pass')
    assert caught.value.code == 'ENGINE_NAME_CLASH'
    assert sys.modules['lib.unknown145'] is foreign
