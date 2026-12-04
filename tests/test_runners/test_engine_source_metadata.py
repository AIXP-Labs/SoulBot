"""Location metadata is Host-assigned, content-preserving and bounded per invocation."""
import json

import pytest

from soulbot.agents import LlmAgent, RunConfig
from soulbot.events import Content, Event, Part
from soulbot.events.event import EngineSource
from soulbot.runners.runner import Runner, _new_turn_tally
from soulbot.sessions import InMemorySessionService


@pytest.mark.asyncio
async def test_incoming_source_cannot_override_host_and_chunks_do_not_rescan(tmp_path, monkeypatch):
    from soulbot import engine_hooks
    root = tmp_path / '.soulrun_cache'
    cache = root / '.execution_cache/1'
    cache.mkdir(parents=True)
    (cache / '_index.json').write_text(json.dumps({'session_id': 's', 'trace_id': 'true-trace'}), encoding='utf-8')
    agent = LlmAgent(name='demo', model='test')
    agent._engine_data_root = root
    service = InMemorySessionService()
    session = await service.create_session('demo', 'u', agent_name='demo', session_id='s')
    runner = Runner(agent=agent, app_name='demo', session_service=service)
    runner._turn_tallies[('u', 's')] = _new_turn_tally(1)
    real = engine_hooks._latest_cache_for_session
    calls = []
    def read(*args, **kwargs):
        calls.append(args)
        return real(*args, **kwargs)
    monkeypatch.setattr(engine_hooks, '_latest_cache_for_session', read)
    for _ in range(10):
        event = Event(author='demo', invocation_id='turn', partial=True,
            engine_source=EngineSource(source_id='directory', cache_name='999', trace_id='fake'),
            content=Content(parts=[Part(text='⟦engine:1/node.02.Start.v1.txt⟧')]))
        before = event.content.model_dump_json()
        result = await runner._process_agent_event(session=session, event=event, user_id='u', session_id='s', run_config=RunConfig())
        assert result.engine_source.model_dump() == {'source_id': 'package', 'cache_name': '1', 'trace_id': 'true-trace'}
        assert result.content.model_dump_json() == before
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_early_text_does_not_pin_a_new_invocation_to_the_previous_cache(tmp_path):
    root = tmp_path / '.soulrun_cache'
    old = root / '.execution_cache/1'
    old.mkdir(parents=True)
    (old / '_index.json').write_text(json.dumps({'session_id': 's', 'trace_id': 'old'}), encoding='utf-8')
    agent = LlmAgent(name='demo', model='test')
    agent._engine_data_root = root
    service = InMemorySessionService()
    session = await service.create_session('demo', 'u', agent_name='demo', session_id='s')
    runner = Runner(agent=agent, app_name='demo', session_service=service)
    runner._turn_tallies[('u', 's')] = _new_turn_tally(1)
    async def process(text):
        event = Event(author='demo', invocation_id='new-turn', partial=True,
                      content=Content(parts=[Part(text=text)]))
        return await runner._process_agent_event(session=session, event=event, user_id='u', session_id='s', run_config=RunConfig())
    assert (await process('Starting a new request')).engine_source is None
    new = root / '.execution_cache/2'
    new.mkdir()
    (new / '_index.json').write_text(json.dumps({'session_id': 's', 'trace_id': 'new'}), encoding='utf-8')
    assert (await process('⟦engine:2/node.02.Start.v1.txt⟧')).engine_source.model_dump() == {
        'source_id': 'package', 'cache_name': '2', 'trace_id': 'new',
    }
