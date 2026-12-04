"""Outbound body lookup is Host-scoped; no model, CLI, service or real data."""
from __future__ import annotations

import json
import os
import stat
from types import SimpleNamespace

import pytest

from soulbot.agents.base_agent import BaseAgent
from soulbot.agents.invocation_context import RunConfig
from soulbot.engine_hooks import engine_scope
from soulbot.engine_identity import claim_context, owner_scope
from soulbot.events.event import Content, EngineSource, Event, Part
from soulbot.runners.runner import Runner, _new_turn_tally
from soulbot.runs.models import SessionKey
from soulbot.sessions.in_memory_session_service import InMemorySessionService

APP = 'test-cli'
AGENT = 'ScopedAgent'
NAME = 'node.01.Start.v1.txt'
OWN = 'own synthetic body'
FOREIGN = 'foreign synthetic body'


class ReplyAgent(BaseAgent):
    answer: str = ''
    stream_answer: bool = False

    async def _run_async_impl(self, ctx):
        if self.stream_answer:
            for text in (self.answer[:8], self.answer[8:]):
                yield Event(author=self.name, partial=True,
                            content=Content(role='model', parts=[Part(text=text)]))
        yield Event(author=self.name, content=Content(role='model', parts=[Part(text=self.answer)]))


class Bus:
    def __init__(self):
        self.events = []

    async def publish(self, event):
        self.events.append(event)


class History:
    def __init__(self):
        self.rows = []

    async def add_message(self, *args, **kwargs):
        self.rows.append((args, kwargs))


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not isinstance(value, str):
        value = json.dumps(value)
    path.write_text(value, encoding='utf-8')


async def world(tmp_path, *, bus=True, history=True):
    engine = tmp_path / '.soulrun_cache'
    sessions = InMemorySessionService()
    alice = await sessions.create_session(APP, 'alice', session_id='alice-sid', agent_name=AGENT)
    bob = await sessions.create_session(APP, 'bob', session_id='bob-sid', agent_name=AGENT)
    agent = ReplyAgent(name=AGENT)
    agent._engine_data_root = engine
    for session in (alice, bob):
        await claim_context(SimpleNamespace(agent=agent, session=session, session_service=sessions,
                                            run_config=RunConfig(context={'user_id': session.user_id})))
    for number, session, text in (('1', alice, OWN), ('2', bob, FOREIGN)):
        cache = engine / '.execution_cache' / number
        put(cache / '_index.json', {'session_id': session.id, 'trace_id': 'trace-' + number})
        put(cache / '_host_lifecycle.json', {'user_id': session.user_id})
        put(cache / '_public' / NAME, text)
    bus = Bus() if bus else None
    history = History() if history else None
    runner = Runner(agent=agent, app_name=APP, session_service=sessions, bus=bus, history_service=history)
    runner._turn_tallies[('alice', alice.id)] = _new_turn_tally(1)
    return SimpleNamespace(engine=engine, service=sessions, alice=alice, bob=bob, agent=agent,
                           bus=bus, history=history, runner=runner)


async def process(w, text, **kwargs):
    event = Event(author=AGENT, invocation_id='inv', content=Content(role='model', parts=[Part(text=text)]),
                  **kwargs)
    with owner_scope('alice', w.alice.id, {'alice'}, APP), engine_scope(w.agent):
        return await w.runner._process_agent_event(session=w.alice, event=event, user_id='alice',
            session_id=w.alice.id, run_config=RunConfig())


def outputs(w):
    values = [item.data['text'] for item in w.bus.events if item.type == 'agent.response'] if w.bus else []
    if w.history:
        values += [args[4] for args, _ in w.history.rows if args[3] == 'assistant']
    return values


@pytest.mark.asyncio
@pytest.mark.parametrize('bus,history', [(True, True), (True, False), (False, True)])
async def test_cross_user_cache_is_not_expanded_on_either_outbound_consumer(tmp_path, bus, history):
    w = await world(tmp_path, bus=bus, history=history)
    ref = f'⟦engine:2/{NAME}⟧'
    event = await process(w, ref)
    assert event.content.parts[0].text == ref and event.engine_source is None
    assert outputs(w) and all(value == ref for value in outputs(w))
    assert all(FOREIGN not in value for value in outputs(w))


@pytest.mark.asyncio
async def test_full_runner_claims_real_owner_but_does_not_expand_other_session(tmp_path):
    w = await world(tmp_path)
    w.agent.answer = f'⟦engine:2/{NAME}⟧'
    events = [event async for event in w.runner.run(user_id='alice', session_id=w.alice.id, message='synthetic')]
    canonical = [event for event in events if event.author == AGENT and event.content and not event.partial]
    assert len(canonical) == 1 and canonical[0].engine_source is None
    assert canonical[0].content.parts[0].text == w.agent.answer
    assert outputs(w) == [w.agent.answer, w.agent.answer]


@pytest.mark.asyncio
@pytest.mark.parametrize('stream', [False, True])
async def test_own_reference_preserves_canonical_and_expands_outbound_once(tmp_path, stream):
    w = await world(tmp_path)
    w.agent.answer = f'⟦engine:1/{NAME}⟧'
    w.agent.stream_answer = stream
    events = [event async for event in w.runner.run(user_id='alice', session_id=w.alice.id, message='synthetic')]
    canonical = next(event for event in events if event.author == AGENT and event.content and not event.partial)
    assert canonical.content.parts[0].text == w.agent.answer
    assert canonical.engine_source == EngineSource(source_id='package', cache_name='1', trace_id='trace-1')
    assert outputs(w) == ['\n' + OWN + '\n', '\n' + OWN + '\n']


@pytest.mark.asyncio
async def test_same_cache_multiple_files_and_missing_reference_are_handled_individually(tmp_path):
    w = await world(tmp_path)
    put(w.engine / '.execution_cache/1/_public/plan.01.Start.v1.txt', 'own plan')
    missing = '⟦engine:1/node.99.Missing.v1.txt⟧'
    text = f'⟦engine:1/{NAME}⟧⟦engine:1/plan.01.Start.v1.txt⟧{missing}'
    event = await process(w, text)
    assert event.content.parts[0].text == text
    assert outputs(w) == [f'\n{OWN}\n\nown plan\n{missing}'] * 2


@pytest.mark.asyncio
async def test_mixed_cache_ambiguity_and_forged_input_source_do_not_authorize_expansion(tmp_path):
    w = await world(tmp_path)
    text = f'⟦engine:1/{NAME}⟧⟦engine:2/{NAME}⟧'
    event = await process(w, text, engine_source=EngineSource(source_id='package', cache_name='2', trace_id='trace-2'))
    assert event.engine_source is None
    assert outputs(w) == [text, text]


def scoped(w, text, *, key=None, source=None, root=None, legacy_users=frozenset({'alice'})):
    from soulbot.engine_hooks import expand_engine_refs_scoped
    return expand_engine_refs_scoped(text, w.engine if root is None else root,
        session_key=key or SessionKey(APP, 'alice', w.alice.id),
        engine_source=source or EngineSource(source_id='package', cache_name='1', trace_id='trace-1'),
        legacy_users=legacy_users)


@pytest.mark.asyncio
@pytest.mark.parametrize('mismatch', ['app', 'user', 'sid', 'cache', 'trace', 'source', 'root'])
async def test_scope_mismatch_is_refused_before_public_body_read(tmp_path, monkeypatch, mismatch):
    from soulbot import outbound_engine_refs as resolver
    w = await world(tmp_path)
    ref = f'⟦engine:1/{NAME}⟧'
    key = SessionKey('other-app' if mismatch == 'app' else APP,
                     'bob' if mismatch == 'user' else 'alice',
                     w.bob.id if mismatch == 'sid' else w.alice.id)
    source = EngineSource(source_id='directory' if mismatch == 'source' else 'package',
        cache_name='2' if mismatch == 'cache' else '1', trace_id='wrong' if mismatch == 'trace' else 'trace-1')
    root = tmp_path / 'different/soulrun_aiap' if mismatch == 'root' else w.engine
    reads = []
    original = resolver._read_bytes

    def observed(path, *args, **kwargs):
        if '_public' in path.parts:
            reads.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(resolver, '_read_bytes', observed)
    assert scoped(w, ref, key=key, source=source, root=root) == ref
    assert reads == []


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['index_duplicate', 'life_invalid', 'binding_invalid', 'binding_app', 'life_owner'])
async def test_bad_or_conflicting_metadata_is_not_used_for_outbound_body(tmp_path, monkeypatch, kind):
    from soulbot import outbound_engine_refs as resolver
    from soulbot.engine_identity import _binding_path
    w = await world(tmp_path)
    cache = w.engine / '.execution_cache/1'
    if kind == 'index_duplicate':
        put(cache / '_index.json', '{"session_id":"alice-sid","trace_id":"bad","trace_id":"trace-1"}')
    elif kind == 'life_invalid':
        put(cache / '_host_lifecycle.json', '{invalid')
    elif kind == 'binding_invalid':
        put(_binding_path(w.engine, w.alice.id), '{invalid')
    elif kind == 'binding_app':
        path = _binding_path(w.engine, w.alice.id)
        value = json.loads(path.read_text())
        value['app_name'] = 'other-app'
        put(path, value)
    else:
        put(cache / '_host_lifecycle.json', {'user_id': 'bob'})
    reads = []
    original = resolver._read_bytes

    def observed(path, *args, **kwargs):
        if '_public' in path.parts:
            reads.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(resolver, '_read_bytes', observed)
    ref = f'⟦engine:1/{NAME}⟧'
    assert scoped(w, ref) == ref and reads == []


@pytest.mark.asyncio
async def test_explicit_legacy_uniqueness_is_required_when_no_owner_metadata_exists(tmp_path):
    from soulbot.engine_identity import _binding_path
    w = await world(tmp_path)
    _binding_path(w.engine, w.alice.id).unlink()
    (w.engine / '.execution_cache/1/_host_lifecycle.json').unlink()
    ref = f'⟦engine:1/{NAME}⟧'
    assert scoped(w, ref, legacy_users=None) == ref
    assert scoped(w, ref, legacy_users={'alice', 'bob'}) == ref
    assert scoped(w, ref, legacy_users={'alice'}) == '\n' + OWN + '\n'


@pytest.mark.asyncio
async def test_missing_source_is_not_authorized_by_any_process_registry(tmp_path, monkeypatch):
    from soulbot import engine_hooks, outbound_engine_refs as resolver
    w = await world(tmp_path)
    monkeypatch.setitem(engine_hooks._ENGINE_DIRS, AGENT, w.engine)
    monkeypatch.setattr(resolver, '_read_bytes', lambda *a, **k: pytest.fail('No metadata/body read without a source'))
    ref = f'⟦engine:1/{NAME}⟧'
    assert engine_hooks.expand_engine_refs_scoped(ref, w.engine,
        session_key=SessionKey(APP, 'alice', w.alice.id), engine_source=None) == ref


@pytest.mark.asyncio
async def test_trace_changed_after_partial_binding_does_not_expand_new_trace_body(tmp_path):
    w = await world(tmp_path)
    ref = f'⟦engine:1/{NAME}⟧'
    first = await process(w, ref, partial=True)
    assert first.engine_source.trace_id == 'trace-1' and outputs(w) == []
    put(w.engine / '.execution_cache/1/_index.json', {'session_id': w.alice.id, 'trace_id': 'trace-new'})
    final = await process(w, ref)
    assert final.content.parts[0].text == ref
    assert outputs(w) == [ref, ref]


@pytest.mark.asyncio
async def test_source_changes_during_public_read_leave_original_literal(tmp_path, monkeypatch):
    from soulbot import outbound_engine_refs as resolver
    w = await world(tmp_path)
    read = resolver._read_bytes

    def replace_trace(path, *args, **kwargs):
        raw = read(path, *args, **kwargs)
        if '_public' in path.parts:
            put(w.engine / '.execution_cache/1/_index.json', {'session_id': w.alice.id, 'trace_id': 'changed'})
        return raw

    monkeypatch.setattr(resolver, '_read_bytes', replace_trace)
    ref = f'⟦engine:1/{NAME}⟧'
    assert scoped(w, ref) == ref


@pytest.mark.asyncio
@pytest.mark.parametrize('part', ['public_file', 'index', 'owner'])
async def test_hardlinked_selected_files_are_not_expanded(tmp_path, part):
    from soulbot.engine_identity import _binding_path
    w = await world(tmp_path)
    paths = {'public_file': w.engine / '.execution_cache/1/_public' / NAME,
             'index': w.engine / '.execution_cache/1/_index.json',
             'owner': _binding_path(w.engine, w.alice.id)}
    os.link(paths[part], tmp_path / 'other-link')
    ref = f'⟦engine:1/{NAME}⟧'
    assert scoped(w, ref) == ref


@pytest.mark.asyncio
async def test_symlinked_public_file_does_not_escape_root(tmp_path):
    w = await world(tmp_path)
    public = w.engine / '.execution_cache/1/_public' / NAME
    outside = tmp_path / 'outside.txt'
    put(outside, FOREIGN)
    public.unlink()
    try:
        public.symlink_to(outside)
    except OSError:
        pytest.skip('Creating a real symlink is not permitted by this Windows account')
    ref = f'⟦engine:1/{NAME}⟧'
    assert scoped(w, ref) == ref


@pytest.mark.asyncio
@pytest.mark.parametrize('name', ['../private.txt', '..\\private.txt', '_index.json', 'notes.txt'])
async def test_private_or_traversal_locator_stays_literal(tmp_path, name):
    w = await world(tmp_path)
    ref = f'⟦engine:1/{name}⟧'
    assert scoped(w, ref) == ref


@pytest.mark.asyncio
async def test_immutable_name_digest_and_render_budget_preserve_literal_on_refusal(tmp_path, monkeypatch):
    import hashlib
    from soulbot import outbound_engine_refs as resolver
    w = await world(tmp_path)
    digest = hashlib.sha256(OWN.encode()).hexdigest()
    name = f'plan.01.Start.v1.{digest}.txt'
    path = w.engine / '.execution_cache/1/_public' / name
    put(path, OWN)
    ref = f'⟦engine:1/{name}⟧'
    assert scoped(w, ref) == '\n' + OWN + '\n'
    put(path, 'not the named digest')
    assert scoped(w, ref) == ref
    monkeypatch.setattr(resolver, 'MAX_RENDERED_PUBLIC_BYTES', len(OWN.encode()))
    plain = f'⟦engine:1/{NAME}⟧'
    assert scoped(w, plain + plain) == '\n' + OWN + '\n' + plain


@pytest.mark.asyncio
async def test_post_host_message_uses_actual_agent_root_without_implicit_process_fallback(tmp_path, monkeypatch):
    from soulbot import engine_hooks
    w = await world(tmp_path / 'own')
    other = await world(tmp_path / 'another-app')
    put(other.engine / '.execution_cache/1/_public' / NAME, FOREIGN)
    monkeypatch.setitem(engine_hooks._ENGINE_DIRS, AGENT, other.engine)
    ref = f'⟦engine:1/{NAME}⟧'
    event = await w.runner.post_host_message(user_id='alice', session_id=w.alice.id, text=ref)
    assert event.content.parts[0].text == ref
    assert outputs(w) == ['\n' + OWN + '\n'] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize('excluded', [{'internal': True}, {'synthetic': True},
                                    {'host_publication': {'kind': 'engine_canonical_supplement'}}])
async def test_nonpublic_events_do_not_fanout_or_modify_canonical(tmp_path, excluded):
    w = await world(tmp_path)
    ref = f'⟦engine:1/{NAME}⟧'
    event = await process(w, ref, **excluded)
    assert event.content.parts[0].text == ref and outputs(w) == []


@pytest.mark.asyncio
async def test_validated_inline_publication_keeps_source_and_is_not_model_final(tmp_path):
    w = await world(tmp_path)
    source = {'publication_origin': 'inline_engine', 'source_id': 'package', 'cache_name': '1', 'trace_id': 'trace-1'}
    candidate = {'source': source}
    buffer = SimpleNamespace(session_id=w.alice.id, invocation_id='inv', agent_name=AGENT,
        branch=None, engine_root=w.engine, validate=lambda value: value is candidate)
    ref = f'⟦engine:1/{NAME}⟧'
    event = Event(author=AGENT, invocation_id='inv', content=Content(role='model', parts=[Part(text=ref)]),
                  host_publication={'kind': 'engine_canonical_supplement'})
    with owner_scope('alice', w.alice.id, {'alice'}, APP), engine_scope(w.agent):
        saved = await w.runner._process_agent_event(session=w.alice, event=event, user_id='alice',
            session_id=w.alice.id, run_config=RunConfig(), publication_binding=(buffer, candidate))
    assert saved.engine_source.trace_id == 'trace-1' and saved.content.parts[0].text == ref
    assert outputs(w) == []
    assert scoped(w, ref, source=saved.engine_source) == '\n' + OWN + '\n'


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != 'nt', reason='Actual Windows junction control')
async def test_windows_public_directory_junction_does_not_escape_root(tmp_path):
    import subprocess
    w = await world(tmp_path)
    public = w.engine / '.execution_cache/1/_public'
    (public / NAME).unlink()
    public.rmdir()
    outside = tmp_path / 'junction-target'
    put(outside / NAME, FOREIGN)
    result = subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(public), str(outside)],
        capture_output=True, check=False)
    assert result.returncode == 0, 'Unable to establish the real junction control'
    try:
        assert public.lstat().st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
        ref = f'⟦engine:1/{NAME}⟧'
        assert scoped(w, ref) == ref
    finally:
        # rmdir removes only this junction, never its target or synthetic body.
        public.rmdir()
    assert (outside / NAME).read_text(encoding='utf-8') == FOREIGN


@pytest.mark.asyncio
async def test_fdopen_failure_closes_the_owned_descriptor(tmp_path, monkeypatch):
    from soulbot import outbound_engine_refs as resolver
    w = await world(tmp_path)
    public = w.engine / '.execution_cache/1/_public' / NAME
    original_open, original_fdopen = resolver.os.open, resolver.os.fdopen
    selected = []

    def observed_open(path, *args, **kwargs):
        fd = original_open(path, *args, **kwargs)
        if path == public:
            selected.append(fd)
        return fd

    def failing_fdopen(fd, *args, **kwargs):
        if fd in selected:
            raise OSError('synthetic fdopen failure')
        return original_fdopen(fd, *args, **kwargs)

    monkeypatch.setattr(resolver.os, 'open', observed_open)
    monkeypatch.setattr(resolver.os, 'fdopen', failing_fdopen)
    ref = f'⟦engine:1/{NAME}⟧'
    assert scoped(w, ref) == ref and len(selected) == 1
    with pytest.raises(OSError):
        os.fstat(selected[0])


@pytest.mark.asyncio
async def test_path_replacement_before_open_is_rejected_before_first_public_byte(tmp_path, monkeypatch):
    from soulbot import outbound_engine_refs as resolver
    w = await world(tmp_path)
    public = w.engine / '.execution_cache/1/_public' / NAME
    replacement = tmp_path / 'replacement.txt'
    put(replacement, FOREIGN)
    original_open, original_fdopen = resolver.os.open, resolver.os.fdopen
    selected = set()
    reads = []

    def replaced_open(path, *args, **kwargs):
        if path == public:
            os.replace(replacement, public)
        fd = original_open(path, *args, **kwargs)
        if path == public:
            selected.add(fd)
        return fd

    class ObservedSource:
        def __init__(self, source):
            self.source = source

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.source.close()

        def fileno(self):
            return self.source.fileno()

        def read(self, count):
            reads.append(count)
            return self.source.read(count)

    def observed_fdopen(fd, *args, **kwargs):
        source = original_fdopen(fd, *args, **kwargs)
        if fd in selected:
            selected.remove(fd)
            return ObservedSource(source)
        return source

    monkeypatch.setattr(resolver.os, 'open', replaced_open)
    monkeypatch.setattr(resolver.os, 'fdopen', observed_fdopen)
    ref = f'⟦engine:1/{NAME}⟧'
    assert scoped(w, ref) == ref
    assert reads == [] and public.read_text(encoding='utf-8') == FOREIGN


@pytest.mark.asyncio
async def test_error_event_does_not_gain_authority_from_text_or_incoming_source(tmp_path):
    w = await world(tmp_path)
    ref = f'⟦engine:1/{NAME}⟧'
    event = await process(w, ref, error_code='SYNTHETIC_FAILURE',
        engine_source=EngineSource(source_id='package', cache_name='1', trace_id='trace-1'))
    assert event.engine_source is None and event.content.parts[0].text == ref
    assert outputs(w) == [ref, ref]


@pytest.mark.asyncio
async def test_thought_reference_is_not_public_or_a_source_binding(tmp_path):
    w = await world(tmp_path)
    ref = f'⟦engine:2/{NAME}⟧'
    event = Event(author=AGENT, invocation_id='inv', content=Content(role='model', parts=[Part(text=ref, thought=True)]))
    with owner_scope('alice', w.alice.id, {'alice'}, APP), engine_scope(w.agent):
        saved = await w.runner._process_agent_event(session=w.alice, event=event, user_id='alice',
            session_id=w.alice.id, run_config=RunConfig())
    assert saved.engine_source is None and saved.content.parts[0].text == ref
    assert saved.content.parts[0].thought is True
    assert all(ref not in value and FOREIGN not in value for value in outputs(w))


@pytest.mark.asyncio
async def test_expansion_does_not_rewrite_native_files_or_canonical_parts(tmp_path):
    import hashlib
    w = await world(tmp_path)
    public = w.engine / '.execution_cache/1/_public' / NAME
    public.write_bytes('中文\r\nbody\r\n'.encode())
    files = [path for path in w.engine.rglob('*') if path.is_file()]
    before = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}
    ref = f'⟦engine:1/{NAME}⟧'
    event = await process(w, ref)
    assert event.content.parts[0].text == ref
    assert outputs(w) == ['\n中文\r\nbody\r\n'] * 2
    assert {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in files} == before
