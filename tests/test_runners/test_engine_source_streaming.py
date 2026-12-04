"""Host source binding follows visible stream text across provider chunk boundaries."""

import json

import pytest

from soulbot.agents import LlmAgent, RunConfig
from soulbot.events import Content, Event, Part
from soulbot.events.event import EngineSource
from soulbot.events.event_actions import EventActions
from soulbot.runners.runner import Runner, _flush_turn_tally, _new_turn_tally
from soulbot.sessions import InMemorySessionService


@pytest.fixture
async def stream(tmp_path):
    root = tmp_path / '.soulrun_cache'

    def cache(number='1', **index):
        path = root / '.execution_cache' / number
        path.mkdir(parents=True, exist_ok=True)
        path.joinpath('_index.json').write_text(json.dumps({
            'session_id': 's', 'trace_id': 'true-trace', **index,
        }), encoding='utf-8')
        return path

    cache()
    agent = LlmAgent(name='demo', model='test')
    agent._engine_data_root = root
    service = InMemorySessionService()
    session = await service.create_session('demo', 'u', agent_name='demo', session_id='s')
    runner = Runner(agent=agent, app_name='demo', session_service=service)
    runner._turn_tallies[('u', 's')] = _new_turn_tally(1)

    async def process(text='', *, context=None, thought=None, **fields):
        event = Event(**{
            'author': 'demo', 'invocation_id': 'turn', 'partial': True,
            'content': Content(parts=[Part(text=text, thought=thought)]), **fields,
        })
        before = event.content.model_dump_json() if event.content else None
        result = await runner._process_agent_event(
            session=session, event=event, user_id='u', session_id='s',
            run_config=RunConfig(context=context or {}),
        )
        assert (result.content.model_dump_json() if result.content else None) == before
        return result

    return process, cache, runner


def assert_source(event, cache='1'):
    assert event.engine_source is not None
    assert event.engine_source.model_dump() == {
        'source_id': 'package', 'cache_name': cache, 'trace_id': 'true-trace',
    }


@pytest.mark.parametrize('chunks', [
    ['⟦engine:', '1/node.01.Router.match.v1.txt⟧'],
    ['⟦eng', 'ine:1', '/node.01.Router.match.v1.txt⟧'],
    *[[text[i:i + size] for i in range(0, len(text), size)]
      for text in ['⟦engine:1/node.01.Router.match.v1.txt⟧'] for size in (1, 2, 3)],
])
async def test_split_reference_binds_as_soon_as_prefix_is_complete(stream, chunks):
    process, _, _ = stream
    visible = ''
    for chunk in chunks:
        event = await process(chunk)
        visible += chunk
        if '⟦engine:1/' in visible:
            assert_source(event)
        else:
            assert event.engine_source is None
    assert_source(await process('后续说明没有引用'))


async def test_conflicting_reference_in_later_chunk_disables_binding(stream):
    process, cache, _ = stream
    assert_source(await process('⟦engine:1/node.01.Start.v1.txt⟧'))
    cache('2')
    assert (await process('⟦engine:2/node.02.End.v1.txt⟧')).engine_source is None
    assert (await process('后续说明')).engine_source is None
    assert (await process('⟦engine:2/again.txt⟧', partial=False)).engine_source is None


async def test_conflict_is_not_forgotten_when_a_later_chunk_has_one_reference(stream):
    process, _, _ = stream
    assert (await process('⟦engine:1/first.txt⟧ ⟦engine:2/other.txt⟧')).engine_source is None
    assert (await process('⟦engine:1/first.txt⟧')).engine_source is None


@pytest.mark.parametrize('excluded', [
    {'thought': True}, {'error_code': 'MODEL_ERROR'},
    {'context': {'origin_channel': 'heartbeat'}}, {'context': {'channel': 'heartbeat'}},
    {'internal': True}, {'synthetic': True},
])
async def test_excluded_event_cannot_supply_a_reference_prefix(stream, excluded):
    process, _, _ = stream
    assert (await process('⟦engine:', **excluded)).engine_source is None
    assert (await process('1/node.01.Start.v1.txt⟧')).engine_source is None


@pytest.mark.parametrize('excluded', [
    {'thought': True}, {'error_code': 'MODEL_ERROR'},
    {'context': {'origin_channel': 'heartbeat'}}, {'internal': True}, {'synthetic': True},
])
async def test_excluded_event_does_not_inherit_or_poison_a_verified_source(stream, excluded):
    process, _, _ = stream
    assert_source(await process('⟦engine:1/start.txt⟧'))
    assert (await process('⟦engine:2/ignored.txt⟧', **excluded)).engine_source is None
    assert_source(await process('后续说明'))


@pytest.mark.parametrize('index', [
    {'trace_id': None}, {'trace_id': ''}, {'trace_id': 'x' * 129},
    {'session_id': 'another-session'},
])
async def test_host_session_and_trace_are_required(stream, index):
    process, cache, _ = stream
    cache(**index)
    assert (await process('⟦engine:1/start.txt⟧')).engine_source is None
    assert (await process('后续说明')).engine_source is None


async def test_latest_cache_number_must_match_the_reference(stream):
    process, cache, _ = stream
    cache('2')
    assert (await process('⟦engine:1/old.txt⟧')).engine_source is None


async def test_reference_before_cache_creation_is_retried_on_later_text(stream):
    process, cache, _ = stream
    cache(trace_id=None)
    assert (await process('⟦engine:1/start.txt⟧')).engine_source is None
    cache()
    assert_source(await process('正文'))


async def test_incoming_source_is_discarded_even_after_a_split_prefix(stream):
    process, _, _ = stream
    spoof = EngineSource(source_id='directory', cache_name='999', trace_id='fake')
    assert (await process('⟦engine:', engine_source=spoof)).engine_source is None
    assert_source(await process('1/start.txt⟧', engine_source=spoof))


async def test_invocation_change_clears_prefix_and_verified_source(stream):
    process, _, _ = stream
    assert (await process('⟦engine:')).engine_source is None
    assert (await process('1/start.txt⟧', invocation_id='next')).engine_source is None
    assert_source(await process('⟦engine:1/start.txt⟧', invocation_id='next'))
    assert (await process('新一轮', invocation_id='third')).engine_source is None


@pytest.mark.parametrize('other', [{'author': 'child'}, {'branch': 'parallel.child'}])
async def test_interleaved_reply_streams_keep_separate_prefixes(stream, other):
    process, _, _ = stream
    assert (await process('⟦engine:')).engine_source is None
    assert (await process('1/child.txt⟧', **other)).engine_source is None
    assert_source(await process('1/parent.txt⟧'))
    assert (await process('child text', **other)).engine_source is None


async def test_final_snapshot_is_not_appended_to_the_partial_tail(stream):
    process, _, _ = stream
    assert (await process('⟦engine:')).engine_source is None
    assert (await process('1/this-is-a-final-snapshot.txt⟧', partial=False)).engine_source is None
    assert (await process('1/new-partial.txt⟧')).engine_source is None
    assert_source(await process('⟦engine:1/complete-final.txt⟧', partial=False))


async def test_new_reply_after_final_cannot_inherit_the_previous_source(stream):
    process, _, _ = stream
    assert_source(await process('⟦engine:1/complete-final.txt⟧', partial=False))
    assert (await process('新回复')).engine_source is None
    assert (await process('⟦engine:')).engine_source is None
    assert_source(await process('1/next-reply.txt⟧'))


async def test_consecutive_final_replies_do_not_inherit_a_source(stream):
    process, _, _ = stream
    assert_source(await process('⟦engine:1/first-reply.txt⟧', partial=False))
    assert (await process('另一条完整回复没有引用', partial=False)).engine_source is None


async def test_consecutive_final_replies_verify_their_own_cache(stream):
    process, cache, _ = stream
    assert_source(await process('⟦engine:1/first-reply.txt⟧', partial=False))
    cache('2')
    assert_source(await process('⟦engine:2/second-reply.txt⟧', partial=False), cache='2')


async def test_empty_final_closes_the_previous_partial_reply(stream):
    process, _, _ = stream
    assert_source(await process('⟦engine:1/start.txt⟧'))
    assert (await process('', partial=False, content=None,
                          actions=EventActions(skip_summarization=True))).engine_source is None
    assert (await process('新回复')).engine_source is None


async def test_longest_cache_number_can_span_every_prefix_character(stream):
    process, cache, _ = stream
    cache('123456789')
    prefix = '⟦engine:123456789/'
    for char in prefix[:-1]:
        assert (await process(char)).engine_source is None
    assert_source(await process('/'), cache='123456789')
    assert_source(await process('node.01.Start.v1.txt⟧'), cache='123456789')


async def test_publication_is_independent_of_model_partial_tail(stream):
    process, _, _ = stream
    assert (await process('⟦engine:')).engine_source is None
    publication = {'kind': 'engine_canonical_supplement'}
    assert_source(await process('⟦engine:1/publication.txt⟧', partial=False,
                                host_publication=publication))
    assert_source(await process('1/model.txt⟧'))


async def test_new_turn_tally_does_not_inherit_a_source(stream):
    process, _, runner = stream
    assert_source(await process('⟦engine:1/start.txt⟧'))
    runner._turn_tallies[('u', 's')] = _new_turn_tally(2)
    assert (await process('新一轮', invocation_id='next')).engine_source is None


async def test_stream_parser_state_is_not_persisted_in_turn_timeline(stream, monkeypatch):
    from soulbot import engine_hooks

    process, _, runner = stream
    await process('⟦engine:1/start.txt⟧')
    recorded = []
    monkeypatch.setattr(engine_hooks, 'record_turn_timeline', lambda *args: recorded.append(args[-1]))
    _flush_turn_tally('demo', 's', runner._turn_tallies.pop(('u', 's')))
    assert len(recorded) == 1
    assert all(not key.startswith('_engine_') for key in recorded[0])
