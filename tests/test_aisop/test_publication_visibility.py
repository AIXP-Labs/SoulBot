"""Publication coverage follows visible source cards and survives internal retry."""
import hashlib
import json
from pathlib import Path

import pytest
from pydantic import PrivateAttr

from soulbot.agents import BaseAgent, RecoveryDecision
from soulbot.events import Content, Event, Part
from soulbot.host_publication import capture, current, presentation_events, publication_event
from soulbot.runners import Runner
from soulbot.sessions.database_session_service import DatabaseSessionService
from tests.test_aisop.test_inline_publication import installed_engine_namespace, make_run, final, refs

FIXTURE = json.loads((Path(__file__).parents[1] / 'fixtures/engine_publication_visibility.json').read_bytes())
PLAN = '⟦engine:1/plan.01.Start.v1.txt⟧'
NODE = '⟦engine:1/node.01.Start.v1.txt⟧'


@pytest.fixture(scope='module', autouse=True)
def package_engine():
    with installed_engine_namespace():
        yield


@pytest.mark.parametrize('case', FIXTURE['cases'], ids=lambda row: row['id'])
def test_shared_renderability_contract(case):
    from soulbot.publication_visibility import displayed_refs, safe_end
    locations = displayed_refs(case['text'])
    assert [row['file'] for row in locations] == case['files']
    for row in locations:
        assert case['text'][row['start']:row['end']] == row['raw']
    if 'safe_end' in case:
        assert safe_end(case['text']) is case['safe_end']


def test_report_literal_is_missing_and_anchor_is_outer_reference(tmp_path):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        make_run(root)
        target = final(f':::report Other\n{PLAN}\n:::\n{NODE}')
        before = target.model_dump_json()
        candidate = buffer.prepare_inline(target)[0]
        assert refs(candidate) == [PLAN]
        assert candidate['source']['after_source_chars'] == target.content.parts[0].text.index(NODE)
        assert candidate['source']['placement'] == 'before_rendered_ref'
        supplement = publication_event(buffer, candidate)
        assert len(presentation_events([target, supplement])) == 3
        assert target.model_dump_json() == before


def test_report_duplicate_does_not_capture_anchor(tmp_path):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        make_run(root)
        target = final(f':::report Other\n{NODE}\n:::\n{NODE}')
        candidate = buffer.prepare_inline(target)[0]
        assert refs(candidate) == [PLAN]
        assert candidate['source']['after_source_chars'] == target.content.parts[0].text.rindex(NODE)


@pytest.mark.parametrize('head', [':::report Other', ':::thinking', '━━━━━━━━━━ [1/2] Other ━━━━━━━━━━'])
def test_no_safe_outer_anchor_uses_independent_event_without_splitting_opaque_body(tmp_path, head):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        make_run(root)
        target = final(f'{head}\n{NODE}')
        candidate = buffer.prepare_inline(target)[0]
        assert refs(candidate) == [PLAN, NODE]
        assert candidate['source']['placement'] == 'independent'
        supplement = publication_event(buffer, candidate)
        assert presentation_events([target, supplement]) == [target, supplement]


def test_forged_valid_hash_anchor_inside_report_does_not_move_event(tmp_path):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        make_run(root)
        target = final(f':::report Other\n{NODE}\n:::\n{NODE}')
        supplement = publication_event(buffer, buffer.prepare_inline(target)[0])
        offset = target.content.parts[0].text.index(NODE)
        supplement.host_publication.update(placement='before_rendered_ref', after_source_chars=offset,
            source_prefix_sha256=hashlib.sha256(target.content.parts[0].text[:offset].encode()).hexdigest())
        assert presentation_events([target, supplement]) == [target, supplement]


@pytest.mark.parametrize('recover', [False, True])
@pytest.mark.parametrize('old_cache', [False, True])
async def test_internal_recovery_keeps_invocation_entry_baseline(tmp_path, monkeypatch, recover, old_cache):
    root = tmp_path / '.soulrun_cache'
    if old_cache:
        make_run(root, invocation='old', name='1', trace='old-trace')
    name = '2' if old_cache else '1'
    buffers = []
    async def policy(request):
        if request.phase == 'plan' and request.error_code == 'TURN_ENDED_MID_RUN':
            return RecoveryDecision(action='stop', reason='done')
        if request.phase == 'plan':
            return RecoveryDecision(action='resume', reason='retry', recovery_token='token', attempt=1)
        if request.phase == 'start':
            return RecoveryDecision(action='resume', reason='retry', recovery_token='token', attempt=1, prompt='SYNTHETIC_RESUME')
        return RecoveryDecision(action='completed', reason='done')

    class Agent(BaseAgent):
        _attempt = PrivateAttr(default=0)
        async def _run_async_impl(self, ctx):
            self._attempt += 1
            buffers.append(current(self.name, ctx.session.id))
            if self._attempt == 1:
                make_run(root, invocation=ctx.invocation_id, session=ctx.session.id, name=name)
                yield Event(author=self.name, partial=True, content=Content(parts=[Part(text='partial')]))
                if recover:
                    yield Event(author=self.name, error_code='ACP_CRASH', error_message='synthetic crash')
                    return
            yield Event(author=self.name, content=Content(parts=[Part(text='canonical unchanged')]))
    agent = Agent(name='Agent', engine_backend='soulrun', recovery_callback=policy)
    agent._engine_data_root = root
    monkeypatch.setattr('soulbot.runners.runner._capture_streamed_reports', lambda *a: None)
    monkeypatch.setattr('soulbot.runners.runner._flush_turn_tally', lambda *a: None)
    runner = Runner(agent=agent, app_name='app', session_service=DatabaseSessionService(str(tmp_path / 'sessions.db')))
    events = [event async for event in runner.run(user_id='u', session_id='session', message='SYNTHETIC')]
    saved = await DatabaseSessionService(str(tmp_path / 'sessions.db')).get_session('app', 'u', 'session')
    supplements = [event for event in saved.events if event.host_publication]
    assert len(supplements) == 1
    assert supplements[0].host_publication['refs'] == [f'⟦engine:{name}/plan.01.Start.v1.txt⟧', f'⟦engine:{name}/node.01.Start.v1.txt⟧']
    assert next(event for event in events if event.is_final_response()).content.parts[0].text == 'canonical unchanged'
    if recover:
        assert buffers[0] is buffers[1]
        assert buffers[0].closed
    assert current('Agent', 'session') is None


def test_dispatch_report_refs_do_not_claim_coverage_and_open_body_is_independent():
    from tests.test_aisop.test_alpha155_publication import core_fixture
    core, expected, _ = core_fixture()
    with capture('Agent', 'session', 'inv') as buffer:
        buffer.note_return(core, Path('fixture-cache'), 'ticket', 'provider', dict(status='RETURN_OBSERVED'))
        buffer.observe(Event(author='Agent', invocation_id='inv', partial=True,
            content=Content(parts=[Part(text=':::report Other\n' + '\n'.join(expected))])))
        candidate = buffer.prepare()[0]
        assert refs(candidate) == expected
        assert candidate['source']['placement'] == 'independent'
        assert not buffer.acknowledged


def test_dispatch_refs_cannot_be_assembled_across_thought_parts():
    from tests.test_aisop.test_alpha155_publication import core_fixture
    core, expected, _ = core_fixture()
    with capture('Agent', 'session', 'inv') as buffer:
        buffer.note_return(core, Path('fixture-cache'), 'ticket', 'provider', dict(status='RETURN_OBSERVED'))
        buffer.observe(Event(author='Agent', invocation_id='inv', partial=True,
            content=Content(parts=[Part(text=expected[0][:12]), Part(text='private', thought=True), Part(text=expected[0][12:])])))
        assert refs(buffer.prepare()[0]) == expected


async def test_already_delivered_refs_do_not_replay_after_internal_retry(tmp_path, monkeypatch):
    root = tmp_path / '.soulrun_cache'
    async def policy(request):
        if request.phase == 'plan' and request.error_code == 'TURN_ENDED_MID_RUN':
            return RecoveryDecision(action='stop', reason='done')
        if request.phase == 'plan':
            return RecoveryDecision(action='resume', reason='retry', recovery_token='token', attempt=1)
        if request.phase == 'start':
            return RecoveryDecision(action='resume', reason='retry', recovery_token='token', attempt=1, prompt='SYNTHETIC_RESUME')
        return RecoveryDecision(action='completed', reason='done')
    class Agent(BaseAgent):
        _attempt = PrivateAttr(default=0)
        async def _run_async_impl(self, ctx):
            self._attempt += 1
            if self._attempt == 1:
                make_run(root, invocation=ctx.invocation_id, session=ctx.session.id)
            yield Event(author=self.name, content=Content(parts=[Part(text='canonical unchanged')]))
            if self._attempt == 1:
                yield Event(author=self.name, error_code='ACP_CRASH', error_message='synthetic crash')
    agent = Agent(name='Agent', engine_backend='soulrun', recovery_callback=policy)
    agent._engine_data_root = root
    monkeypatch.setattr('soulbot.runners.runner._capture_streamed_reports', lambda *a: None)
    monkeypatch.setattr('soulbot.runners.runner._flush_turn_tally', lambda *a: None)
    runner = Runner(agent=agent, app_name='app', session_service=DatabaseSessionService(str(tmp_path / 'sessions.db')))
    events = [event async for event in runner.run(user_id='u', session_id='session', message='SYNTHETIC')]
    assert sum(bool(event.host_publication) for event in events) == 1
    assert sum(event.is_final_response() for event in events) == 2
    assert current('Agent', 'session') is None


def test_attempt_reset_preserves_initial_baseline_and_ref_identity(tmp_path):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        before = buffer.previous_files
        buffer.inline_seen.add(('1', 'trace', PLAN))
        buffer.observe(Event(author='Agent', invocation_id='inv', partial=True,
            content=Content(parts=[Part(text=':::report Other\n' + PLAN)])))
        buffer.begin_attempt()
        assert buffer.previous_files is before
        assert buffer.inline_seen == {('1', 'trace', PLAN)}
        assert not buffer.message_runs and not buffer.source_text and buffer.last_final is None
        assert buffer.response_sequence == 1
