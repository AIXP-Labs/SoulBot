"""Scoped rendering consumes the Host physical-root binding contract strictly."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from soulbot import outbound_engine_refs as resolver
from soulbot._host_engine_paths import root_key, state_roots
from soulbot.engine_identity import _binding_path
from soulbot.events.event import EngineSource
from soulbot.runs.models import SessionKey
from tests.test_runners.test_outbound_reference_scope import NAME, OWN, put, scoped, world
from tests.test_server.test_engine_metadata_paths133 import junction


def scene(tmp_path):
    root = tmp_path / 'Agent133/.soulrun_cache'
    cache = root / '.execution_cache/1'
    put(cache / '_index.json', {'session_id': 'same133', 'trace_id': 'trace133'})
    put(cache / '_host_lifecycle.json', {'user_id': 'alice'})
    put(cache / '_public' / NAME, OWN)
    value = {'schema': 'soulbot.engine_owner.v1', 'root': str(root.resolve()),
             'app_name': 'app133', 'user_id': 'alice', 'session_id': 'same133'}
    put(_binding_path(root, 'same133'), value)
    return SimpleNamespace(root=root, value=value, key=SessionKey('app133', 'alice', 'same133'),
                           source=EngineSource(source_id='package', cache_name='1', trace_id='trace133'))


def render(w):
    return resolver.expand_scoped(f'⟦engine:1/{NAME}⟧', w.root,
                                  session_key=w.key, engine_source=w.source, legacy_users={'alice'})


def owner_path(w, location):
    states = state_roots(w.root)
    if location == 'legacy':
        if len(states) == 1:
            pytest.skip('Actual Windows extended-spelling legacy sidecar')
        return states[1] / 'owners' / (hashlib.sha256(b'same133').hexdigest()[:32] + '.json')
    return _binding_path(w.root, 'same133')


def legacy_only(w):
    target = owner_path(w, 'legacy')
    value = {**w.value, 'root': '\\\\?\\' + str(w.root.resolve())}
    put(target, value)
    _binding_path(w.root, 'same133').unlink()
    return target


@pytest.mark.asyncio
async def test_actual_claim_canonical_root_payload_expands_healthy_scoped_body(tmp_path):
    w = await world(tmp_path)
    value = json.loads(_binding_path(w.engine, w.alice.id).read_text(encoding='utf-8'))
    assert value['root'] == root_key(w.engine)
    assert scoped(w, f'⟦engine:1/{NAME}⟧') == '\n' + OWN + '\n'


@pytest.mark.skipif(os.name != 'nt', reason='Actual Windows equivalent payload spellings')
@pytest.mark.parametrize('spelling', ['canonical', 'ordinary', 'extended', 'case'])
def test_equivalent_binding_root_payloads_preserve_scope(tmp_path, spelling):
    w = scene(tmp_path)
    roots = {'canonical': root_key(w.root), 'ordinary': str(w.root.resolve()),
             'extended': '\\\\?\\' + str(w.root.resolve()), 'case': str(w.root.resolve()).upper()}
    put(_binding_path(w.root, 'same133'), {**w.value, 'root': roots[spelling]})
    assert render(w) == '\n' + OWN + '\n'


@pytest.mark.skipif(os.name != 'nt', reason='Actual Windows legacy sidecar')
def test_old_extended_only_binding_expands_without_rewriting_metadata(tmp_path):
    w = scene(tmp_path)
    target = legacy_only(w)
    raw = target.read_bytes()
    assert render(w) == '\n' + OWN + '\n'
    assert target.read_bytes() == raw
    assert not _binding_path(w.root, 'same133').exists()


@pytest.mark.skipif(os.name != 'nt', reason='Actual Windows canonical/legacy binding conflict')
@pytest.mark.parametrize('fault', ['user', 'app', 'root', 'sid', 'corrupt'])
def test_conflicting_canonical_and_old_extended_binding_never_reads_public_body(tmp_path, monkeypatch, fault):
    w = scene(tmp_path)
    value = {**w.value, 'root': '\\\\?\\' + str(w.root.resolve())}
    if fault == 'corrupt':
        value = '{'
    else:
        field = {'user': 'user_id', 'app': 'app_name', 'root': 'root', 'sid': 'session_id'}[fault]
        value[field] = str(w.root.parent / 'other-cache') if fault == 'root' else 'different133'
    target = owner_path(w, 'legacy')
    put(target, value)
    before = _binding_path(w.root, 'same133').read_bytes(), target.read_bytes()
    original = resolver._read_bytes
    public_reads = []

    def observed(path, *args, **kwargs):
        if '_public' in path.parts:
            public_reads.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(resolver, '_read_bytes', observed)
    assert render(w) == f'⟦engine:1/{NAME}⟧'
    assert public_reads == []
    assert (_binding_path(w.root, 'same133').read_bytes(), target.read_bytes()) == before


@pytest.mark.parametrize('location', ['canonical', 'legacy'])
def test_duplicate_binding_keys_are_rejected_in_every_sidecar(tmp_path, location):
    w = scene(tmp_path)
    target = legacy_only(w) if location == 'legacy' else owner_path(w, location)
    value = json.loads(target.read_text(encoding='utf-8'))
    raw = json.dumps(value)
    target.write_text(raw[:-1] + ',"user_id":"alice"}', encoding='utf-8')
    assert render(w) == f'⟦engine:1/{NAME}⟧'


@pytest.mark.parametrize('location', ['canonical', 'legacy'])
def test_binding_byte_budget_is_checked_before_owner_open(tmp_path, monkeypatch, location):
    w = scene(tmp_path)
    target = legacy_only(w) if location == 'legacy' else owner_path(w, location)
    value = json.loads(target.read_text(encoding='utf-8'))
    put(target, {**value, 'padding': 'p' * resolver.MAX_FILE_BYTES})
    opened = []
    original = resolver.os.open

    def observed(path, *args, **kwargs):
        if Path(path) == target:
            opened.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(resolver.os, 'open', observed)
    assert render(w) == f'⟦engine:1/{NAME}⟧'
    assert opened == []


@pytest.mark.parametrize('location', ['canonical', 'legacy'])
@pytest.mark.parametrize('shape', ['metadata', 'digest', 'owners'])
def test_binding_ancestor_link_is_rejected_before_strict_reader_or_open(tmp_path, monkeypatch, location, shape):
    w = scene(tmp_path)
    target = legacy_only(w) if location == 'legacy' else owner_path(w, location)
    state = target.parent.parent
    source = {'metadata': state.parent, 'digest': state, 'owners': target.parent}[shape]
    outside = tmp_path / 'synthetic_external'
    outside.mkdir()
    moved = outside / source.name
    assert not list(source.rglob('*.lock')), 'This synthetic metadata has no fence inodes'
    source.rename(moved)
    junction(source, moved)
    raw = {str(p.relative_to(outside)): p.read_bytes() for p in outside.rglob('*') if p.is_file()}
    reads, opened = [], []
    original_json, original_open = resolver._json, resolver.os.open

    def observed_json(path, *args, **kwargs):
        if '.soulbot_engine_sessions' in path.parts:
            reads.append(path)
        return original_json(path, *args, **kwargs)

    def observed_open(path, *args, **kwargs):
        if '.soulbot_engine_sessions' in Path(path).parts:
            opened.append(path)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(resolver, '_json', observed_json)
    monkeypatch.setattr(resolver.os, 'open', observed_open)
    assert render(w) == f'⟦engine:1/{NAME}⟧'
    assert opened == []
    assert reads == []
    assert {str(p.relative_to(outside)): p.read_bytes() for p in outside.rglob('*') if p.is_file()} == raw


@pytest.mark.parametrize('mismatch', ['app', 'user', 'sid', 'trace', 'root'])
def test_canonical_payload_does_not_authorize_other_scope(tmp_path, monkeypatch, mismatch):
    w = scene(tmp_path)
    put(_binding_path(w.root, 'same133'), {**w.value, 'root': root_key(w.root)})
    if mismatch == 'trace':
        w.source = EngineSource(source_id='package', cache_name='1', trace_id='different133')
    elif mismatch == 'root':
        put(_binding_path(w.root, 'same133'), {**w.value, 'root': str(w.root.parent / 'other-cache')})
    else:
        w.key = SessionKey('different133' if mismatch == 'app' else 'app133',
                           'different133' if mismatch == 'user' else 'alice',
                           'different133' if mismatch == 'sid' else 'same133')
    reads = []
    original = resolver._read_bytes

    def observed(path, *args, **kwargs):
        if '_public' in path.parts:
            reads.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(resolver, '_read_bytes', observed)
    assert render(w) == f'⟦engine:1/{NAME}⟧'
    assert reads == []
