"""Host-owned inline supplements preserve ACP bytes and reject unrelated runs."""
import hashlib
import json
from contextlib import contextmanager
from pathlib import Path

import pytest

from soulbot.events import Content, Event, Part
from soulbot.host_publication import capture, presentation_events, publication_event


@contextmanager
def installed_engine_namespace():
    """Run package-mode tests beside the suite's directory-mode Engine copy.

    tests.engine_root deliberately loads identical Engine bytes from a temporary
    directory. SoulRun correctly rejects those foreign module origins. Quarantine
    that namespace for this module, use the real installed loader, then restore
    every prior module object/path/check-cache entry for the remaining suite.
    Production loader checks and publication proofs are never mocked or relaxed.
    """
    import sys
    from soulrun import _engine, host
    from tests import engine_root as engine_fixture
    names = _engine.engine_names()
    def owned(name):
        return name.split('.', 1)[0] in names
    installed = _engine.TOOLS_DIR.resolve()
    staged = engine_fixture._STAGED
    staged_tools = (staged / 'python_tools').resolve() if staged is not None else None
    def qualified(value):
        """An unknown module, even inside lib.*, must remain for the loader to reject."""
        origin = getattr(value, '__file__', None)
        spec_origin = getattr(getattr(value, '__spec__', None), 'origin', None)
        if not origin or not spec_origin:
            return False
        try:
            path = Path(origin).resolve()
            if path != Path(spec_origin).resolve() or not path.is_file():
                return False
            if path.is_relative_to(installed):
                return True
            if staged_tools is not None and path.is_relative_to(staged_tools):
                counterpart = installed / path.relative_to(staged_tools)
                return counterpart.is_file() and path.read_bytes() == counterpart.read_bytes()
        except OSError:
            return False
        return False
    modules = {name: value for name, value in sys.modules.items() if owned(name)}
    verified = {name: value for name, value in modules.items() if qualified(value)}
    paths = list(sys.path)
    checked = set(_engine._CHECKED)
    for name in verified:
        del sys.modules[name]
    # Remove only the known test-copy tools path. Unknown search paths and their
    # modules retain the real loader's fail-closed origin checks.
    if staged_tools is not None:
        sys.path[:] = [value for value in sys.path if Path(value or '.').resolve() != staged_tools]
    try:
        core = host.engine('lib.engine_core')
        assert Path(core.__file__).resolve().is_relative_to(_engine.TOOLS_DIR.resolve())
        yield
    finally:
        for name, value in list(sys.modules.items()):
            if owned(name) and qualified(value):
                del sys.modules[name]
        sys.modules.update(modules)
        sys.path[:] = paths
        _engine._CHECKED.clear()
        _engine._CHECKED.update(checked)


@pytest.fixture(scope='module', autouse=True)
def installed_package_engine_scope():
    with installed_engine_namespace():
        yield


def dump(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')


def make_run(root, *, invocation='inv', session='session', trace='trace', name='1'):
    cache = root / '.execution_cache' / name
    source = dict(node='Start', kind='business', visit=1, ordinal=0,
                  machine=dict(trace_id=trace, dispatch=None), payload={})
    dump(cache / 'example.Start.json', source)
    digest = hashlib.sha256((cache / 'example.Start.json').read_bytes()).hexdigest()
    dump(cache / '_index.json', dict(session_id=session, trace_id=trace, program=dict(name='example'),
        catalog=[dict(name='Start', kind='business', ordinal=0, parent=None)], catalog_history={},
        nodes=dict(Start=dict(status='COMMITTED', visit=1, cache_sha256=digest)),
        completed=[dict(name='Start', visit=1)]))
    dump(cache / '_host_lifecycle.json', dict(session_id=session, trace_id=trace, engine_run=True))
    dump(root / '.soulrun' / 'turns' / f'{name}.json',
         dict(turn_id=name, host_turn_id=invocation, turn=1, trace_id=trace))
    public = cache / '_public'
    public.mkdir()
    (public / 'plan.01.Start.v1.txt').write_text('plan accepted Start', encoding='utf-8')
    (public / 'node.01.Start.v1.txt').write_text('node accepted Start', encoding='utf-8')
    (public / 'menu.q1.txt').write_text('not automatic authority', encoding='utf-8')
    (public / 'final_answer.txt').write_text('not automatic authority', encoding='utf-8')
    return cache


def final(text='raw canonical', *, author='Agent', branch=None, invocation='inv'):
    return Event(author=author, branch=branch, invocation_id=invocation,
                 content=Content(parts=[Part(text=text)]))


def refs(candidate):
    return [row['ref'] for row in candidate['blocks']]


def test_inline_new_accepted_files_are_independent_durable_refs(tmp_path):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        cache = make_run(root)
        event = final('raw ⟦engine:1/plan.01.Start.v1.txt⟧')
        before = event.model_dump_json()
        candidate = buffer.prepare_inline(event)[0]
        assert refs(candidate) == ['⟦engine:1/node.01.Start.v1.txt⟧']
        assert not buffer.acknowledged
        supplement = publication_event(buffer, candidate)
        assert supplement.host_publication['publication_origin'] == 'inline_engine'
        assert supplement.host_publication['session_id'] == 'session'
        assert supplement.host_publication['source_id'] == 'package'
        assert supplement.host_publication['cache_name'] == '1'
        assert supplement.host_publication['trace_id'] == 'trace'
        assert supplement.host_publication['author'] == 'Agent'
        assert supplement.host_publication['branch'] is None
        assert candidate['blocks'][0]['source_sha256'] == hashlib.sha256(
            (cache / 'example.Start.json').read_bytes()).hexdigest()
        assert buffer.validate(candidate)
        buffer.acknowledge(candidate)
        assert buffer.prepare_inline(event) == []
        assert event.model_dump_json() == before
        assert not supplement.is_final_response()
        assert set(refs(candidate)) <= set(supplement.host_publication['refs'])


@pytest.mark.parametrize('mutation', ['session', 'trace', 'turn', 'lifecycle', 'source', 'source_identity',
                                    'dispatch', 'state_status', 'state_visit'])
def test_wrong_or_changed_authority_never_produces_inline_refs(tmp_path, mutation):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        cache = make_run(root)
        path = {'session': cache / '_index.json', 'trace': root / '.soulrun/turns/1.json',
                'turn': root / '.soulrun/turns/1.json', 'lifecycle': cache / '_host_lifecycle.json',
                'source': cache / 'example.Start.json', 'source_identity': cache / 'example.Start.json',
                'dispatch': cache / 'example.Start.json', 'state_status': cache / '_index.json',
                'state_visit': cache / '_index.json'}[mutation]
        data = json.loads(path.read_bytes())
        if mutation in {'session', 'lifecycle'}:
            data['session_id'] = 'another-session'
        elif mutation == 'trace':
            data['trace_id'] = 'another-trace'
        elif mutation == 'turn':
            data['host_turn_id'] = 'previous-invocation'
        elif mutation == 'source':
            data['payload'] = dict(changed=True)
        elif mutation == 'state_status':
            data['nodes']['Start']['status'] = 'PLANNED'
        elif mutation == 'state_visit':
            data['nodes']['Start']['visit'] = 2
        else:
            if mutation == 'source_identity':
                data['machine']['trace_id'] = 'another-trace'
            else:
                data['machine']['dispatch'] = dict(actor='sub_agent', ticket='unreturned')
        dump(path, data)
        if mutation in {'source_identity', 'dispatch'}:
            index = json.loads((cache / '_index.json').read_bytes())
            index['nodes']['Start']['cache_sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
            dump(cache / '_index.json', index)
        assert buffer.prepare_inline(final()) == []
        assert not buffer.acknowledged


def test_existing_cache_and_same_session_old_turn_are_not_catchup_authority(tmp_path):
    root = tmp_path / '.soulrun_cache'
    make_run(root)
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        assert buffer.prepare_inline(final()) == []


@pytest.mark.parametrize('kwargs', [dict(author='Child'), dict(branch='other'), dict(invocation='old')])
def test_cross_stream_event_does_not_supply_inline_target(tmp_path, kwargs):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        make_run(root)
        assert buffer.prepare_inline(final(**kwargs)) == []


@pytest.mark.parametrize('thought', [True, False])
def test_partial_or_thought_only_never_authorizes_automatic_supplement(tmp_path, thought):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        make_run(root)
        event = final()
        event.partial = not thought
        event.content.parts[0].thought = thought
        assert buffer.prepare_inline(event) == []


def test_changed_block_between_prepare_and_save_fails_validation_without_ack(tmp_path):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        cache = make_run(root)
        candidate = buffer.prepare_inline(final())[0]
        (cache / '_public/node.01.Start.v1.txt').write_text('changed', encoding='utf-8')
        assert not buffer.validate(candidate)
        assert not buffer.acknowledged
        assert buffer.pending


def test_publication_anchor_scope_counts_author_and_branch_independently():
    with capture('Agent', 'session', 'inv') as buffer:
        buffer.observe(final('unrelated', author='Child'))
        buffer.observe(final('unrelated', branch='parallel'))
        assert buffer.response_sequence == 1


def test_branch_mismatch_never_moves_supplement_into_other_reply():
    target = final('same')
    supplement = Event(author='Agent', invocation_id='inv', branch='other',
        host_publication=dict(kind='engine_canonical_supplement', invocation_id='inv',
            response_sequence=1, after_source_chars=0, source_prefix_sha256=hashlib.sha256(b'').hexdigest()),
        content=Content(parts=[Part(text='separate')]))
    assert presentation_events([supplement, target]) == [supplement, target]


def test_thought_duplicate_cannot_capture_public_anchor(tmp_path):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        make_run(root)
        ref = '⟦engine:1/node.01.Start.v1.txt⟧'
        event = final(ref)
        event.content.parts.insert(0, Part(text='thought ' + ref, thought=True))
        candidate = buffer.prepare_inline(event)[0]
        assert candidate['source']['after_source_chars'] == len(event.content.parts[0].text)
        assert candidate['source']['target_event_id'] == event.id
        assert refs(candidate) == ['⟦engine:1/plan.01.Start.v1.txt⟧']


def test_history_over_scan_budget_does_not_disable_new_turn(tmp_path):
    root = tmp_path / '.soulrun_cache'
    for number in range(1, 205):
        (root / '.execution_cache' / str(number)).mkdir(parents=True)
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        make_run(root, name='205')
        assert len(buffer.prepare_inline(final())[0]['blocks']) == 2


def test_capture_dedup_does_not_consume_another_turns_same_ref():
    prior = Event(author='Agent', invocation_id='old',
        host_publication=dict(kind='engine_canonical_supplement', refs=['same-ref']))
    with capture('Agent', 'session', 'new', events=[prior]) as buffer:
        assert 'same-ref' not in buffer.seen_refs


def test_trusted_producer_run_binding_is_owner_and_session_scoped():
    from soulbot.host_publication import bind_run, reset_run
    token = bind_run('host-run', 'session', 'Agent')
    try:
        with capture('Agent', 'session', 'inv') as buffer:
            assert buffer.run_id == 'host-run'
        with capture('Child', 'session', 'inv') as buffer:
            assert buffer.run_id is None
        with capture('Agent', 'other', 'inv') as buffer:
            assert buffer.run_id is None
    finally:
        reset_run(token)
    with capture('Agent', 'session', 'inv') as buffer:
        assert buffer.run_id is None


def runner_fixture(root, monkeypatch, *, late_dispatch=False, database=False):
    from soulbot.agents import BaseAgent
    from soulbot.runners import Runner
    from soulbot.sessions import InMemorySessionService
    from soulbot.host_publication import current
    from tests.test_aisop.test_alpha155_publication import core_fixture

    class InlineAgent(BaseAgent):
        async def _run_async_impl(self, ctx):
            if not late_dispatch:
                make_run(root, invocation=ctx.invocation_id, session=ctx.session.id)
            yield Event(author=self.name, partial=True, content=Content(parts=[Part(text='raw canonical')]))
            yield final(invocation=ctx.invocation_id)
            if late_dispatch:
                core, _, _ = core_fixture()
                current(self.name, ctx.session.id).note_return(core, Path('fixture-cache'), 'ticket', 'provider',
                    dict(status='RETURN_OBSERVED'))

    agent = InlineAgent(name='Agent', engine_backend='soulrun')
    agent._engine_data_root = root
    monkeypatch.setattr('soulbot.runners.runner._capture_streamed_reports', lambda *args: None)
    if database:
        from soulbot.sessions.database_session_service import DatabaseSessionService
        service = DatabaseSessionService(str(root.parent / 'sessions.db'))
    else:
        service = InMemorySessionService()
    return Runner(agent=agent, app_name='app', session_service=service), service


async def test_runner_persists_inline_supplement_once_and_preserves_canonical(tmp_path, monkeypatch):
    root = tmp_path / '.soulrun_cache'
    runner, service = runner_fixture(root, monkeypatch)
    events = [e async for e in runner.run(user_id='u', session_id='session', message='hello')]
    supplements = [e for e in events if e.host_publication]
    assert len(supplements) == 1
    assert supplements[0].engine_source.model_dump() == dict(source_id='package', cache_name='1', trace_id='trace')
    canonical = next(e for e in events if e.is_final_response())
    assert canonical.content.parts[0].text == 'raw canonical'
    assert events.index(canonical) < events.index(supplements[0])
    session = await service.get_session('app', 'u', 'session')
    assert [e.id for e in session.events if e.host_publication] == [supplements[0].id]
    assert [e.id for e in presentation_events(session.events)].count(supplements[0].id) == 1


async def test_session_write_failure_never_acknowledges_or_changes_acp(tmp_path, monkeypatch):
    from soulbot.host_publication import PublicationBuffer
    runner, service = runner_fixture(tmp_path / '.soulrun_cache', monkeypatch)
    append = service.append_event
    acked = []
    original_ack = PublicationBuffer.acknowledge
    def ack(self, candidate):
        acked.append(candidate)
        original_ack(self, candidate)
    async def fail(session, event):
        if event.host_publication:
            raise OSError('injected session storage failure')
        return await append(session, event)
    monkeypatch.setattr(service, 'append_event', fail)
    monkeypatch.setattr(PublicationBuffer, 'acknowledge', ack)
    events = [e async for e in runner.run(user_id='u', session_id='session', message='hello')]
    assert not acked and not any(e.host_publication for e in events)
    assert next(e for e in events if e.is_final_response()).content.parts[0].text == 'raw canonical'
    saved = await service.get_session('app', 'u', 'session')
    assert any(e.is_final_response() and e.content.parts[0].text == 'raw canonical' for e in saved.events)


async def test_consumer_close_after_yield_is_not_delivery_ack(tmp_path, monkeypatch):
    from soulbot.host_publication import PublicationBuffer
    runner, _ = runner_fixture(tmp_path / '.soulrun_cache', monkeypatch)
    acked = []
    monkeypatch.setattr(PublicationBuffer, 'acknowledge', lambda *args: acked.append(True))
    stream = runner.run(user_id='u', session_id='session', message='hello')
    try:
        async for event in stream:
            if event.host_publication:
                break
    finally:
        await stream.aclose()
    assert not acked


async def test_journal_failure_does_not_ack_and_never_rewrites_canonical(tmp_path, monkeypatch):
    import asyncio
    from soulbot.runs import SessionKey, SessionRunManager, SQLiteRunStore
    from soulbot.host_publication import PublicationBuffer
    runner, service = runner_fixture(tmp_path / '.soulrun_cache', monkeypatch, database=True)
    store = SQLiteRunStore(tmp_path / 'runs.db')
    manager = SessionRunManager(store=store)
    append = store.append_event
    acked = []
    seen_run_ids = []
    durable_canonical = []
    monkeypatch.setattr(PublicationBuffer, 'acknowledge', lambda *args: acked.append(True))
    async def fail(run_id, **kwargs):
        event = json.loads(kwargs['event_json'])
        if event.get('host_publication'):
            seen_run_ids.append(event['host_publication']['run_id'])
            raise OSError('injected journal failure')
        if any(p.get('text') == 'raw canonical' for p in (event.get('content') or {}).get('parts', [])) \
                and not event.get('partial'):
            durable_canonical.append(event)
        return await append(run_id, **kwargs)
    monkeypatch.setattr(store, 'append_event', fail)
    try:
        key = SessionKey('app', 'u', 'session')
        from soulbot.agents.invocation_context import RunConfig
        record = await manager.start_run(runner=runner, key=key, message='hello',
            source_channel='web', run_config=RunConfig())
        for _ in range(500):
            result = await manager.get_run(record.run_id, key=key)
            if result.status.terminal:
                break
            await asyncio.sleep(.01)
        assert result.status.value == 'FAILED'
        assert seen_run_ids == [record.run_id]
        assert not acked
        session = await service.get_session('app', 'u', 'session')
        canonical = next(e for e in session.events if e.is_final_response() and e.author == 'Agent')
        assert canonical.content.parts[0].text == 'raw canonical'
        assert durable_canonical == [json.loads(canonical.model_dump_json())]
        from soulbot.sessions.database_session_service import DatabaseSessionService
        reopened = await DatabaseSessionService(str(tmp_path / 'sessions.db')).get_session('app', 'u', 'session')
        assert any(e.model_dump_json() == canonical.model_dump_json() for e in reopened.events)
    finally:
        await manager.shutdown()


async def test_late_dispatch_is_drained_after_final_with_original_reply_anchor(tmp_path, monkeypatch):
    runner, _ = runner_fixture(tmp_path / '.soulrun_cache', monkeypatch, late_dispatch=True)
    events = [e async for e in runner.run(user_id='u', session_id='session', message='hello')]
    canonical = next(e for e in events if e.is_final_response())
    supplement = next(e for e in events if e.host_publication)
    assert events.index(supplement) > events.index(canonical)
    assert supplement.host_publication['response_sequence'] == 1
    assert supplement.host_publication['target_event_id'] == canonical.id


def test_mixed_tool_message_is_not_inline_reply_target(tmp_path):
    from soulbot.events import FunctionCall
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        make_run(root)
        event = final()
        event.content.parts.append(Part(function_call=FunctionCall(name='tool', args={})))
        assert buffer.prepare_inline(event) == []


def test_proof_reader_failure_does_not_change_original_reply(tmp_path, monkeypatch):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        make_run(root)
        event = final()
        before = event.model_dump_json()
        def fail(*args):
            raise RuntimeError('injected parser failure')
        monkeypatch.setattr('soulbot.host_inline_publication.project', fail)
        assert buffer.prepare_inline(event) == []
        assert event.model_dump_json() == before and not buffer.acknowledged


@pytest.mark.parametrize('thought_separator', [False, True])
def test_ref_across_visible_parts_is_known_but_not_across_thought(tmp_path, thought_separator):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        make_run(root)
        event = final()
        event.content.parts = [Part(text='⟦engine:1/node.'), Part(text='01.Start.v1.txt⟧')]
        if thought_separator:
            event.content.parts.insert(1, Part(text='private', thought=True))
        candidate = buffer.prepare_inline(event)[0]
        assert ('⟦engine:1/node.01.Start.v1.txt⟧' in refs(candidate)) is thought_separator


def test_new_file_in_resumed_cache_allowed_without_replaying_previous_files(tmp_path):
    root = tmp_path / '.soulrun_cache'
    cache = make_run(root, invocation='previous')
    (cache / '_public/node.01.Start.v1.txt').unlink()
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        dump(root / '.soulrun/turns/1.json', dict(turn_id='1', host_turn_id='inv', turn=2, trace_id='trace'))
        (cache / '_public/node.01.Start.v1.txt').write_text('accepted new node', encoding='utf-8')
        assert refs(buffer.prepare_inline(final())[0]) == ['⟦engine:1/node.01.Start.v1.txt⟧']


@pytest.mark.parametrize('field,value', [('source_id', 'directory'), ('cache_name', '2'),
    ('trace_id', 'other'), ('author', 'Child'), ('branch', 'other'), ('target_event_id', 'other')])
def test_inline_display_metadata_cannot_cross_source_or_reply(tmp_path, field, value):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        make_run(root)
        target = final('prefix ⟦engine:1/node.01.Start.v1.txt⟧')
        supplement = publication_event(buffer, buffer.prepare_inline(target)[0])
        supplement.host_publication[field] = value
        assert presentation_events([supplement, target]) == [supplement, target]


async def test_expired_producer_binding_not_inherited_by_late_task():
    import asyncio
    from soulbot.host_publication import bind_run, reset_run
    release = asyncio.Event()
    async def late():
        await release.wait()
        with capture('Agent', 'session', 'new') as buffer:
            return buffer.run_id
    token = bind_run('old-run', 'session', 'Agent')
    task = asyncio.create_task(late())
    reset_run(token)
    release.set()
    assert await task is None


def test_outer_branch_mismatch_does_not_move_inline_event(tmp_path):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        make_run(root)
        target = final('prefix ⟦engine:1/node.01.Start.v1.txt⟧')
        supplement = publication_event(buffer, buffer.prepare_inline(target)[0])
        supplement.branch = 'other'
        assert presentation_events([supplement, target]) == [supplement, target]


def test_covered_dispatch_does_not_rescan_every_token_or_claim_delivery():
    from tests.test_aisop.test_alpha155_publication import core_fixture
    core, expected, calls = core_fixture()
    with capture('Agent', 'session', 'inv') as buffer:
        buffer.note_return(core, Path('fixture-cache'), 'ticket', 'provider', dict(status='RETURN_OBSERVED'))
        buffer.observe(Event(author='Agent', invocation_id='inv', partial=True,
            content=Content(parts=[Part(text=''.join(expected))])))
        candidate = buffer.prepare()[0]
        assert not candidate['blocks']
        for _ in range(100):
            buffer.observe(Event(author='Agent', invocation_id='inv', partial=True,
                content=Content(parts=[Part(text='x')])))
            assert buffer.prepare() == []
        assert len(calls) == 1
        assert not buffer.acknowledged and buffer.pending
        # A provider final is an independent snapshot: omission must be rechecked.
        candidate = buffer.prepare('final without refs', complete_reply=True)[0]
        assert refs(candidate) == expected and len(calls) == 2
        assert not buffer.acknowledged


async def test_two_durable_stores_finish_only_after_supplement_and_reload(tmp_path, monkeypatch):
    import asyncio
    from soulbot.agents.invocation_context import RunConfig
    from soulbot.runs import SessionKey, SessionRunManager, SQLiteRunStore
    from soulbot.sessions.database_session_service import DatabaseSessionService
    runner, _ = runner_fixture(tmp_path / '.soulrun_cache', monkeypatch, database=True)
    manager = SessionRunManager(store=SQLiteRunStore(tmp_path / 'runs.db'))
    key = SessionKey('app', 'u', 'session')
    try:
        run = await manager.start_run(runner=runner, key=key, message='hello',
            source_channel='web', run_config=RunConfig())
        for _ in range(500):
            result = await manager.get_run(run.run_id, key=key)
            if result.status.terminal:
                break
            await asyncio.sleep(.01)
        assert result.status.value == 'COMPLETED'
        journal = await manager.store.list_events(run.run_id, key=key)
        events = [Event.model_validate_json(row.event_json) for row in journal]
        canonical = next(e for e in events if e.is_final_response())
        supplement = next(e for e in events if e.host_publication)
        assert result.canonical_event_id == canonical.id
        assert result.terminal_seq < result.last_seq
        assert supplement.host_publication['run_id'] == run.run_id
        assert supplement.host_publication['target_event_id'] == canonical.id
        reopened = await DatabaseSessionService(str(tmp_path / 'sessions.db')).get_session('app', 'u', 'session')
        assert {e.id for e in reopened.events} >= {canonical.id, supplement.id}
        assert sum(e.host_publication is not None for e in reopened.events) == 1
        assert [e.id for e in presentation_events(reopened.events)].count(supplement.id) == 1
    finally:
        await manager.shutdown()


@pytest.mark.parametrize('after_prepare', [False, True])
def test_foreign_hardlink_is_not_current_agent_public_authority(tmp_path, after_prepare):
    import os
    root = tmp_path / '.soulrun_cache'
    foreign = tmp_path / 'OtherAgent' / 'private.txt'
    foreign.parent.mkdir()
    foreign.write_bytes(b'SYNTHETIC_OTHER_AGENT_NOT_PUBLIC')
    original = foreign.read_bytes()
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        cache = make_run(root)
        if after_prepare:
            candidate = buffer.prepare_inline(final())[0]
        public = cache / '_public/node.01.Start.v1.txt'
        public.unlink()
        os.link(foreign, public)
        assert public.stat().st_nlink == 2
        if after_prepare:
            assert not buffer.validate(candidate)
        else:
            assert buffer.prepare_inline(final()) == []
        assert not buffer.acknowledged
        assert foreign.read_bytes() == original


def test_real_package_loader_still_rejects_foreign_engine_namespace(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from soulrun import host
    from soulrun.errors import EngineUnavailable
    foreign = SimpleNamespace(__file__=str(tmp_path / 'OtherAgent' / 'foreign.py'))
    monkeypatch.setitem(sys.modules, 'lib.synthetic_foreign', foreign)
    with pytest.raises(EngineUnavailable) as caught:
        host.engine('lib.engine_core')
    assert caught.value.code == 'ENGINE_NAME_CLASH'


def test_package_test_isolation_preserves_unknown_foreign_and_restores_modules(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from soulrun import _engine
    from soulrun.errors import EngineUnavailable
    core = sys.modules['lib.engine_core']
    paths, checked = list(sys.path), set(_engine._CHECKED)
    foreign = SimpleNamespace(__file__=str(tmp_path / 'OtherAgent' / 'foreign.py'))
    monkeypatch.setitem(sys.modules, 'lib.synthetic_foreign', foreign)
    with pytest.raises(EngineUnavailable) as caught:
        with installed_engine_namespace():
            pytest.fail('Unknown foreign namespace must never be silently cleared')
    assert caught.value.code == 'ENGINE_NAME_CLASH'
    assert sys.modules['lib.synthetic_foreign'] is foreign
    assert sys.modules['lib.engine_core'] is core
    assert sys.path == paths and _engine._CHECKED == checked


def test_foreign_namespace_subprocess_remains_fail_closed_without_ack(tmp_path):
    import subprocess
    import sys
    child = r'''
import json, sys
from pathlib import Path
from types import SimpleNamespace
from tests.test_aisop.test_inline_publication import make_run, final, installed_engine_namespace
from soulbot.host_publication import capture
from soulrun.errors import EngineUnavailable
foreign=SimpleNamespace(__file__=str(Path(sys.argv[1])/'OtherAgent'/'foreign.py'))
sys.modules['lib.synthetic_foreign']=foreign
code=None
try:
    with installed_engine_namespace():
        raise AssertionError('unknown namespace was bypassed')
except EngineUnavailable as exc:
    code=exc.code
root=Path(sys.argv[1])/'.soulrun_cache'
with capture('Agent','session','inv',engine_root=root) as buffer:
    make_run(root)
    candidates=buffer.prepare_inline(final())
    result=dict(code=code,candidates=len(candidates),ack=len(buffer.acknowledged),
                unknown_preserved=sys.modules['lib.synthetic_foreign'] is foreign)
print(json.dumps(result))
'''
    result = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', child, str(tmp_path)],
        cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True, timeout=30, check=True)
    assert json.loads(result.stdout) == dict(code='ENGINE_NAME_CLASH', candidates=0, ack=0, unknown_preserved=True)


def native_run(base, root, *, backedge):
    """Use real installed run/serve/commit APIs, with no provider or model call."""
    import copy
    import soulrun
    from soulrun import host
    from tests.test_aisop.test_execute_engine_v7_host_contract import MINI_PROGRAM, MINI_AIAP_MD, _payload

    aiap, aisp = base / 'aiap', base / 'aisp'
    mini = aiap / 'mini'
    mini.mkdir(parents=True)
    aisp.mkdir()
    program = copy.deepcopy(MINI_PROGRAM)
    program[1]['content']['aisop']['main'] = (
        'graph TD\n    Start[入口] --> Compute[计算]\n    Compute --> Save[保存]\n'
        '    Save --> endNode((End))\n    Sorry[结束] --> endNode'
        + ('\n    Compute --> Start' if backedge else ''))
    program[1]['content']['functions']['Compute'] = dict(step1='Calculate synthetic state.', Error='e')
    del program[1]['content']['functions']['Ask']
    dump(mini / 'main.aisop.json', program)
    (mini / 'AIAP.md').write_text(MINI_AIAP_MD, encoding='utf-8')
    core = host.engine('lib.engine_core')
    context = soulrun.run(user_message='SYNTHETIC Host regression', agent_dir=base,
        aiap_dir=aiap, aisp_dir=aisp, soulrun_cache_dir=root, session_id='session',
        host_turn_id='inv', model='synthetic-no-model', host_tools={'agent': False})
    cache = Path(context.cache_dir)
    for name, payload in [
        ('Router.match', _payload('Router.match', done=('step1', 'step2', 'step3'),
            route=dict(package='mini', rationale='synthetic'))),
        ('Router.cache-setup', _payload('Router.cache-setup', done=('step1', 'step2'),
            outer_nodes_in_path=['Start', 'Compute', 'Save'])),
        ('Start', _payload('Start', done=('step1',))),
        ('Compute', _payload('Compute', done=('step1',), **(dict(next_hint='Start') if backedge else {}))),
    ]:
        core.serve(cache)
        committed = core.commit(cache, name, json.dumps(payload))
        assert not committed['errors']
    return core, cache, committed


@pytest.mark.parametrize('backedge', [False, True], ids=['forward', 'graph-backedge'])
def test_native_accepted_catalog_rebase_keeps_missing_inline_receipts(tmp_path, backedge):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        core, cache, committed = native_run(tmp_path, root, backedge=backedge)
        index = json.loads((cache / '_index.json').read_bytes())
        entry = next(row for row in index['catalog'] if row['name'] == 'Compute')
        source_path = core._cache_path_for(core.RunStore(cache), index, entry, 1)
        source_raw = source_path.read_bytes()
        source = json.loads(source_raw)
        assert index['nodes']['Compute']['status'] == 'COMMITTED'
        assert hashlib.sha256(source_raw).hexdigest() == index['nodes']['Compute']['cache_sha256']
        if backedge:
            assert entry['ordinal'] != index['catalog_history']['Compute']['ordinal']
            assert source['machine']['revisit']['reason'] == 'graph_backedge'
        target = final('SYNTHETIC canonical with missing refs')
        original = target.model_dump_json()
        candidates = buffer.prepare_inline(target)
        assert len(candidates) == 1
        candidate = candidates[0]
        assert len(refs(candidate)) == 8
        assert committed['public_block_ref'] in refs(candidate)
        assert f'⟦engine:{cache.name}/plan.04.Compute.v1.txt⟧' in refs(candidate)
        assert buffer.validate(candidate)
        assert not buffer.acknowledged
        assert target.model_dump_json() == original
        assert source_path.read_bytes() == source_raw


@pytest.mark.parametrize('field,value', [('kind', 'engine'), ('parent', 'Other'),
    ('depth', 99), ('doc', 'foreign.json'), ('task', 'foreign'), ('node', 'Other'),
    ('depth', False), ('depth', 0.0)])
def test_native_rebase_does_not_authorize_nonordinal_catalog_conflict(tmp_path, field, value):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        _, cache, _ = native_run(tmp_path, root, backedge=True)
        index = json.loads((cache / '_index.json').read_bytes())
        index['catalog_history']['Compute'][field] = value
        dump(cache / '_index.json', index)
        assert buffer.prepare_inline(final()) == []
        assert not buffer.acknowledged


@pytest.mark.parametrize('mutation', ['sha', 'reason', 'source', 'source_visit', 'source_visit_bool'])
def test_native_closing_alias_requires_accepted_sha_and_exact_revisit(tmp_path, mutation):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        core, cache, committed = native_run(tmp_path, root, backedge=True)
        index = json.loads((cache / '_index.json').read_bytes())
        entry = next(row for row in index['catalog'] if row['name'] == 'Compute')
        source_path = core._cache_path_for(core.RunStore(cache), index, entry, 1)
        if mutation == 'sha':
            index['nodes']['Compute']['cache_sha256'] = '0' * 64
        else:
            source = json.loads(source_path.read_bytes())
            field = 'source_visit' if mutation == 'source_visit_bool' else mutation
            source['machine']['revisit'][field] = dict(reason='other', source='Other', source_visit=2,
                source_visit_bool=True)[mutation]
            dump(source_path, source)
            index['nodes']['Compute']['cache_sha256'] = hashlib.sha256(source_path.read_bytes()).hexdigest()
        dump(cache / '_index.json', index)
        candidates = buffer.prepare_inline(final())
        assert len(candidates) == 1
        actual = refs(candidates[0])
        assert committed['public_block_ref'] not in actual
        plan = f'⟦engine:{cache.name}/plan.04.Compute.v1.txt⟧'
        assert (plan in actual) is (mutation != 'sha')
        assert not buffer.acknowledged


def test_native_rebase_closing_receipt_does_not_allow_arbitrary_filename_aliases(tmp_path):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        _, cache, committed = native_run(tmp_path, root, backedge=True)
        public = cache / '_public'
        raw = (public / 'node.03.Compute.v1.txt').read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        aliases = ['node.99.Compute.v1.txt', 'plan.03.Compute.v1.txt',
                   f'node.03.Compute.v1.{digest}.txt']
        for name in aliases:
            (public / name).write_bytes(raw)
        candidate = buffer.prepare_inline(final())[0]
        assert committed['public_block_ref'] in refs(candidate)
        assert not set(refs(candidate)) & {f'⟦engine:{cache.name}/{name}⟧' for name in aliases}


@pytest.mark.parametrize('kwargs', [dict(author='Child'), dict(branch='other'), dict(invocation='old')])
def test_native_rebase_does_not_cross_target_scope(tmp_path, kwargs):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        native_run(tmp_path, root, backedge=True)
        assert buffer.prepare_inline(final(**kwargs)) == []
        assert not buffer.acknowledged


@pytest.mark.parametrize('ordinal', [True, -1, '1'])
@pytest.mark.parametrize('history', [False, True], ids=['current', 'history'])
def test_catalog_rebase_requires_nonnegative_integer_positions(tmp_path, ordinal, history):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        cache = make_run(root)
        index = json.loads((cache / '_index.json').read_bytes())
        if history:
            index['catalog_history']['Start'] = dict(index['catalog'][0], ordinal=ordinal)
        else:
            index['catalog'][0]['ordinal'] = ordinal
        dump(cache / '_index.json', index)
        assert buffer.prepare_inline(final()) == []
        assert not buffer.acknowledged


def test_duplicate_current_catalog_positions_are_not_a_rebase_authority(tmp_path):
    root = tmp_path / '.soulrun_cache'
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        cache = make_run(root)
        index = json.loads((cache / '_index.json').read_bytes())
        index['catalog'].append(dict(index['catalog'][0], ordinal=1))
        dump(cache / '_index.json', index)
        assert buffer.prepare_inline(final()) == []
        assert not buffer.acknowledged


class ReadProbe:
    """Observe actual file reads while keeping the real owned descriptor."""

    def __init__(self, handle, hook):
        self.handle, self.hook = handle, hook

    def __getattr__(self, name):
        return getattr(self.handle, name)

    def __enter__(self):
        self.handle.__enter__()
        return self

    def __exit__(self, *args):
        return self.handle.__exit__(*args)

    def read(self, size=-1):
        return self.hook(self.handle, size)


def test_bounded_reader_does_not_use_unbounded_path_read_bytes(tmp_path, monkeypatch):
    from soulbot import host_inline_publication as inline

    target = tmp_path / 'receipt.txt'
    target.write_bytes(b'original')

    def unbounded(*args, **kwargs):
        raise AssertionError('Path.read_bytes cannot cap a growing file')

    monkeypatch.setattr(Path, 'read_bytes', unbounded)
    assert inline._bytes(target, tmp_path) == b'original'


def test_bounded_reader_rejects_replacement_before_first_read(tmp_path, monkeypatch):
    import os
    from soulbot import host_inline_publication as inline

    target, replacement = tmp_path / 'receipt.txt', tmp_path / 'replacement.txt'
    target.write_bytes(b'original')
    replacement.write_bytes(b'foreign!')
    original_open = Path.open
    reads = []

    def opening(path, *args, **kwargs):
        if path == target and (args[0] if args else kwargs.get('mode', 'r')) == 'rb':
            os.replace(replacement, target)
            return ReadProbe(original_open(path, *args, **kwargs),
                             lambda handle, size: reads.append(size) or handle.read(size))
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', opening)
    with pytest.raises(ValueError):
        inline._bytes(target, tmp_path)
    assert reads == []


def test_bounded_reader_rejects_growth_with_finite_requests(tmp_path, monkeypatch):
    from soulbot import host_inline_publication as inline

    target = tmp_path / 'receipt.txt'
    target.write_bytes(b'old')
    original_open = Path.open
    reads = []

    def reading(handle, size):
        reads.append(size)
        if len(reads) == 1:
            with original_open(target, 'ab') as writer:
                writer.write(b'growth-after-stat')
        return handle.read(size)

    def opening(path, *args, **kwargs):
        handle = original_open(path, *args, **kwargs)
        return ReadProbe(handle, reading) if path == target and args == ('rb',) else handle

    monkeypatch.setattr(Path, 'open', opening)
    with pytest.raises(ValueError):
        inline._bytes(target, tmp_path)
    assert reads and all(0 < size <= 4 for size in reads)


def test_bounded_reader_compares_bytes_even_if_metadata_is_spoofed(tmp_path, monkeypatch):
    import os
    from soulbot import host_inline_publication as inline

    target = tmp_path / 'receipt.txt'
    target.write_bytes(b'original')
    before = target.stat()
    original_open, original_stat, original_lstat, original_fstat = (
        Path.open, Path.stat, Path.lstat, os.fstat)
    opened, requests = [], []

    def reading(handle, size):
        requests.append(size)
        result = handle.read(size)
        if len(requests) == 1:
            with original_open(target, 'wb') as writer:
                writer.write(b'modified')
        return result

    def opening(path, *args, **kwargs):
        handle = original_open(path, *args, **kwargs)
        if path == target and args == ('rb',):
            opened.append(handle.fileno())
            return ReadProbe(handle, reading)
        return handle

    monkeypatch.setattr(Path, 'open', opening)
    monkeypatch.setattr(Path, 'stat', lambda path, *a, **kw:
                        before if path == target else original_stat(path, *a, **kw))
    monkeypatch.setattr(Path, 'lstat', lambda path, *a, **kw:
                        before if path == target else original_lstat(path, *a, **kw))
    monkeypatch.setattr(os, 'fstat', lambda fd:
                        before if fd in opened else original_fstat(fd))
    with pytest.raises(ValueError):
        inline._bytes(target, tmp_path)
    assert len(requests) == 2 and all(size == before.st_size + 1 for size in requests)


def test_aggregate_project_file_budget_omits_all_groups_and_preserves_model(tmp_path, monkeypatch):
    from soulbot import host_inline_publication as inline

    root = tmp_path / '.soulrun_cache'
    monkeypatch.setattr(inline, 'MAX_PROJECT_FILES', 9, raising=False)
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        make_run(root, name='1')
        make_run(root, name='2')
        event = final('unaltered canonical model event')
        before = event.model_dump_json()
        assert buffer.prepare_inline(event) == []
        assert event.model_dump_json() == before
        assert not buffer.acknowledged


def test_aggregate_project_byte_budget_is_not_reset_per_cache(tmp_path, monkeypatch):
    from soulbot import host_inline_publication as inline

    root = tmp_path / '.soulrun_cache'
    cache = make_run(root, name='1')
    turn = root / '.soulrun/turns/1.json'
    reads = [turn, cache / '_index.json', cache / '_host_lifecycle.json',
             cache / 'example.Start.json', cache / '_public/plan.01.Start.v1.txt',
             cache / '_public/node.01.Start.v1.txt', cache / '_index.json',
             turn, cache / '_host_lifecycle.json']
    monkeypatch.setattr(inline, 'MAX_PROJECT_BYTES',
                        2 * sum(path.stat().st_size + 1 for path in reads), raising=False)
    assert len(inline.project(root, 'session', 'inv', set())) == 1
    make_run(root, name='2')
    assert inline.project(root, 'session', 'inv', set()) == []


def test_aggregate_project_scan_budget_is_not_reset_per_directory(tmp_path, monkeypatch):
    from soulbot import host_inline_publication as inline

    root = tmp_path / '.soulrun_cache'
    make_run(root, name='1')
    monkeypatch.setattr(inline, 'MAX_SCAN_ENTRIES', 7, raising=False)
    assert len(inline.project(root, 'session', 'inv', set())) == 1
    make_run(root, name='2')
    assert inline.project(root, 'session', 'inv', set()) == []


def test_project_uses_lazy_directory_scans(tmp_path, monkeypatch):
    from soulbot import host_inline_publication as inline

    root = tmp_path / '.soulrun_cache'
    cache = make_run(root)
    original = Path.iterdir

    def unbounded(path):
        if path in {root / '.execution_cache', cache / '_public'}:
            raise AssertionError('Path.iterdir materializes os.listdir on supported Python 3.11/3.12')
        return original(path)

    monkeypatch.setattr(Path, 'iterdir', unbounded)
    assert len(inline.project(root, 'session', 'inv', set())) == 1


def test_projection_and_later_proof_validation_share_a_sticky_budget(tmp_path, monkeypatch):
    from soulbot import host_inline_publication as inline

    root = tmp_path / '.soulrun_cache'
    monkeypatch.setattr(inline, 'MAX_PROJECT_FILES', 9, raising=False)
    with capture('Agent', 'session', 'inv', engine_root=root) as buffer:
        make_run(root)
        event = final('original canonical text')
        before = event.model_dump_json()
        candidate = buffer.prepare_inline(event)[0]
        assert not buffer.validate(candidate)
        assert not buffer.validate(candidate)
        assert candidate['_proof']['budget'].exhausted
        assert event.model_dump_json() == before and not buffer.acknowledged


def test_project_work_budget_and_failed_baseline_are_unavailable_proof(tmp_path, monkeypatch):
    from soulbot import host_inline_publication as inline

    root = tmp_path / '.soulrun_cache'
    make_run(root)
    monkeypatch.setattr(inline, 'MAX_WORK', 0, raising=False)
    previous = inline.existing_files(root)
    assert previous == {('@unavailable', 'budget')}
    assert inline.project(root, 'session', 'inv', previous) == []
    assert inline.project(root, 'session', 'inv', set()) == []
