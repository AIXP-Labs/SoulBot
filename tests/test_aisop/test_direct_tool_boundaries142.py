"""Direct FunctionCall boundaries remain observable after streamed text."""
import json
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
from soulbot.runners.runner import _capture_streamed_reports, _new_turn_tally, _tally_event
from soulbot.server.agent_loader import AgentLoader
from soulbot.sessions import InMemorySessionService


def event(*parts, partial=False, **kwargs):
    return Event(author='Agent', invocation_id='i', partial=partial,
                 content=Content(parts=list(parts)), **kwargs)


@pytest.fixture
def capture(monkeypatch):
    saved = []

    def write(agent, session, kind, node, body):
        saved.append((kind, node, body))
        return 'captured'

    monkeypatch.setattr(engine_hooks, 'write_host_text', write)
    tally = _new_turn_tally(1)

    def push(value):
        _tally_event(tally, value)
        _capture_streamed_reports('Agent', 's', tally)

    return tally, saved, push


@pytest.mark.parametrize('call_first', [False, True])
def test_replayed_mixed_parts_keep_direct_commit_and_exact_text(capture, call_first):
    tally, saved, push = capture
    raw = ':::explain N\nExact received body.'
    push(event(Part(text=raw), partial=True))
    parts = [Part(text=raw), Part(function_call=FunctionCall(name='node_commit'))]
    push(event(*(list(reversed(parts)) if call_first else parts)))
    assert saved == [('explain', 'N', 'Exact received body.\n')]
    assert tally['visible'] == raw and tally['text_chars'] == len(raw)
    assert len(tally['host_text_recoveries']) == 1


def test_activity_and_direct_snapshot_share_one_commit_offset(capture):
    tally, saved, push = capture
    raw = ':::explain N\nOnce'
    push(event(Part(text=raw), partial=True))
    # Both observations can describe the same tool boundary.
    _tally_event(tally, Event(partial=True, activity=ExecutionActivity(
        kind='tool', update_type='tool_call', label='node_commit')))
    _tally_event(tally, event(Part(text=raw), Part(function_call=FunctionCall(name='node_commit'))))
    assert tally['text_boundaries'] == [len(raw)]
    _capture_streamed_reports('Agent', 's', tally)
    push(event(Part(function_call=FunctionCall(name='node_commit'))))
    assert not tally.get('text_boundaries')
    assert saved == [('explain', 'N', 'Once\n')]


def test_multiple_replies_and_new_turn_keep_their_own_text(capture):
    tally, saved, push = capture
    for node in ('A', 'B'):
        raw = f':::explain {node}\n{node} body'
        push(event(Part(text=raw), partial=True))
        push(event(Part(text=raw), Part(function_call=FunctionCall(name='node_commit'))))
        # A later nonstreaming response belongs to a new model reply.
        push(event(Part(text='\nNext reply.\n')))
    assert saved == [('explain', 'A', 'A body\n'), ('explain', 'B', 'B body\n')]
    assert tally['visible'].count('Next reply.') == 2
    other = _new_turn_tally(2)
    _tally_event(other, event(Part(text='New turn.')))
    assert other['visible'] == 'New turn.'


def test_ordinary_function_does_not_recover_explain(capture):
    _, saved, push = capture
    raw = ':::explain N\nBefore'
    push(event(Part(text=raw), partial=True))
    push(event(Part(text=raw), Part(function_call=FunctionCall(name='lookup'))))
    assert saved == []
    push(event(Part(text=' after'), partial=True))
    push(event(Part(function_call=FunctionCall(name='node_commit'))))
    assert saved == [('explain', 'N', 'Before after\n')]


def test_nonstreaming_parts_preserve_boundary_order(capture):
    tally, saved, push = capture
    push(event(Part(text=':::explain N\nReceived'),
               Part(function_call=FunctionCall(name='node_commit')),
               Part(text='\nLater text')))
    assert saved == [('explain', 'N', 'Received\n')]
    assert tally['visible'].endswith('Later text')


@pytest.mark.parametrize('final_text', [':::explain N\nFirst second', ' second'])
def test_final_new_text_is_not_suppressed_with_replay(capture, final_text):
    tally, saved, push = capture
    push(event(Part(text=':::explain N\nFirst'), partial=True))
    push(event(Part(text=final_text), Part(function_call=FunctionCall(name='node_commit'))))
    assert tally['visible'] == ':::explain N\nFirst second'
    assert saved == [('explain', 'N', 'First second\n')]


def test_replay_suppression_does_not_cross_parallel_branch_or_thought(capture):
    tally, _, push = capture
    push(event(Part(text='thinking', thought=True), Part(text='A'), partial=True, branch='one'))
    push(event(Part(text='B'), branch='two'))
    push(event(Part(text='thinking more', thought=True), Part(text='A plus'), branch='one'))
    assert tally['visible'] == 'AB plus'
    assert tally['thought_chars'] == len('thinking more')


class BoundaryModel(BaseLlm):
    calls: ClassVar[int] = 0
    mode: ClassVar[str] = ''
    raw: ClassVar[str] = ':::explain N\nExact explanation before tool.'

    async def generate_content_async(self, request, *, stream=False):
        type(self).calls += 1
        if type(self).calls > 1:
            yield LlmResponse(content=Content(parts=[Part(text='Done.')]))
            return
        if stream:
            yield LlmResponse(partial=True, content=Content(parts=[Part(text=self.raw)]))
        if self.mode == 'activity':
            yield LlmResponse(partial=True, activity=ExecutionActivity(
                kind='tool', update_type='tool_call', label='node_commit'))
        yield LlmResponse(content=Content(parts=[Part(text=self.raw),
            Part(function_call=FunctionCall(name='node_commit'))]))


@pytest.fixture
def package_engine_namespace():
    # The full suite also runs the same Engine bytes in directory mode. Reuse
    # its verified namespace quarantine; unknown origins still reach the SDK's
    # real rejection gate, and every prior object/path/check entry is restored.
    from tests.test_aisop.test_inline_publication import installed_engine_namespace

    with installed_engine_namespace():
        yield


@pytest.mark.parametrize('mode', ['direct', 'activity', 'nonstreaming'])
async def test_public_loader_binding_captures_before_read_only_tool(tmp_path, monkeypatch, mode, package_engine_namespace):
    # Standard public Loader -> bind_engine -> attach_engine_hooks, without
    # invoking real Engine policy, a provider, or a real node_commit.
    monkeypatch.setattr(ModelRegistry, '_entries', list(ModelRegistry._entries))
    ModelRegistry.register('fixture-boundaries142', BoundaryModel)
    BoundaryModel.calls, BoundaryModel.mode = 0, mode
    agents = tmp_path / 'agents'
    directory = agents / 'BoundaryFixture142'
    (directory / 'aiap').mkdir(parents=True)
    (directory / 'agent.py').write_text('''from pathlib import Path
import json
from soulbot.agents import LlmAgent
from soulbot.agents.recovery import RecoveryDecision
def observe(*args, **kwargs):
    return None
def stop(*args, **kwargs):
    return RecoveryDecision(action='stop', reason='offline observation complete')
async def node_commit() -> dict:
    """Read Host handoff only; do not execute any Engine decision."""
    root = Path(__file__).parent
    path = root / '.soulrun_cache/.execution_cache/9/_host_explain.N.txt'
    (root / 'observed.json').write_text(json.dumps({'body': path.read_text(encoding='utf-8') if path.exists() else None}), encoding='utf-8')
    return {'fixture': True}
root_agent = LlmAgent(name='BoundaryFixture142', model='fixture-boundaries142',
    engine_backend='soulrun', tools=[node_commit], before_agent_callback=observe,
    after_agent_callback=observe, recovery_callback=stop, cancel_callback=observe)
''', encoding='utf-8')
    loader = AgentLoader(agents)
    loaded = loader.load_agents()
    assert not loader.load_errors
    agent = loaded['BoundaryFixture142']
    root = loader.engine_dirs[agent.name]
    assert root == directory.resolve() / '.soulrun_cache' == agent._engine_data_root
    cache = root / '.execution_cache' / '9'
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
    emitted = [value async for value in runner.run(user_id='u', session_id='s', message='fixture',
        run_config=RunConfig(streaming=mode != 'nonstreaming'))]
    assert emitted and BoundaryModel.calls == 2
    assert json.loads((directory / 'observed.json').read_text(encoding='utf-8')) == {
        'body': 'Exact explanation before tool.\n'}
    assert len([args for args in writes if args[2] == 'explain']) == 1
    ModelRegistry.resolve.cache_clear()
