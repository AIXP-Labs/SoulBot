"""Bound failed Host lookups without delaying new-cache or reply boundaries."""
import json
from unittest.mock import Mock

import pytest

from soulbot import engine_hooks
from soulbot.agents import RunConfig
from soulbot.events import Content, Event, Part
from soulbot.runners import runner as module
from tests.test_runners.test_engine_source_streaming import stream as stream


@pytest.fixture
def clock(monkeypatch):
    current = [10.0]
    monkeypatch.setattr(module, '_engine_source_clock', lambda: current[0], raising=False)
    return current


async def test_thousand_small_chunks_do_not_repeat_an_unchanged_negative_scan(stream, clock, monkeypatch):
    process, _, _ = stream
    lookup = Mock(return_value=(None, {}))
    monkeypatch.setattr(engine_hooks, '_latest_cache_for_session', lookup)
    assert (await process('⟦engine:1/node.txt⟧')).engine_source is None
    for _ in range(1000):
        assert (await process('字')).engine_source is None
    assert lookup.call_count == 1
    clock[0] += 0.249
    await process('仍未就绪')
    assert lookup.call_count == 1
    clock[0] += 0.002
    await process('稍后重试')
    assert lookup.call_count == 2


async def test_existing_index_becoming_valid_retries_before_the_deadline(stream, clock, monkeypatch):
    process, cache, _ = stream
    cache(trace_id=None)
    lookup = Mock(wraps=engine_hooks._latest_cache_for_session)
    monkeypatch.setattr(engine_hooks, '_latest_cache_for_session', lookup)
    assert (await process('⟦engine:1/node.txt⟧')).engine_source is None
    cache(trace_id='new-host-trace')
    result = await process('索引已经就绪')
    assert result.engine_source.trace_id == 'new-host-trace'
    assert lookup.call_count == 2


async def test_new_matching_cache_retries_immediately(stream, clock):
    process, cache, _ = stream
    assert (await process('⟦engine:2/node.txt⟧')).engine_source is None
    cache('2')
    assert (await process('新缓存到达')).engine_source.cache_name == '2'


async def test_final_forces_a_host_retry_even_when_file_stats_are_unchanged(stream, clock, monkeypatch):
    process, cache, _ = stream
    path = cache()
    lookup = Mock(return_value=(None, {}))
    monkeypatch.setattr(engine_hooks, '_latest_cache_for_session', lookup)
    await process('⟦engine:1/node.txt⟧')
    lookup.return_value = (path, {'session_id': 's', 'trace_id': 'ready'})
    assert (await process('⟦engine:1/node.txt⟧', partial=False)).engine_source.trace_id == 'ready'
    assert lookup.call_count == 2


async def test_negative_lookup_budget_isolated_by_reply_invocation_author_branch_root_and_session(stream, clock, monkeypatch, tmp_path):
    process, _, runner = stream
    lookup = Mock(return_value=(None, {}))
    monkeypatch.setattr(engine_hooks, '_latest_cache_for_session', lookup)
    ref = '⟦engine:1/node.txt⟧'
    for fields in ({}, {'author': 'child'}, {'branch': 'parallel'}, {'invocation_id': 'next'}):
        await process(ref, **fields)
    assert lookup.call_count == 4
    await process(ref, invocation_id='next', partial=False)
    await process(ref, invocation_id='next')
    assert lookup.call_count == 6  # final + a separate reply each get their own attempt
    runner.agent._engine_data_root = tmp_path / 'another' / '.soulrun_cache'
    await process(ref, invocation_id='next')
    assert lookup.call_count == 7
    service = runner.session_service
    session = await service.create_session('demo', 'u', agent_name='demo', session_id='another')
    runner._turn_tallies['another'] = module._new_turn_tally(1)
    await runner._process_agent_event(session=session,
        event=Event(author='demo', invocation_id='next', partial=True, content=Content(parts=[Part(text=ref)])),
        user_id='u', session_id='another', run_config=RunConfig())
    assert lookup.call_count == 8


async def test_unreadable_host_cache_fails_closed_and_is_retried_later(stream, clock, monkeypatch):
    process, cache, _ = stream
    path = cache()
    lookup = Mock(side_effect=PermissionError('diagnostic text must not escape'))
    monkeypatch.setattr(engine_hooks, '_latest_cache_for_session', lookup)
    assert (await process('⟦engine:1/node.txt⟧')).engine_source is None
    lookup.side_effect = None
    lookup.return_value = (path, json.loads((path / '_index.json').read_text(encoding='utf-8')))
    clock[0] += 1
    assert (await process('稍后可读')).engine_source is not None
