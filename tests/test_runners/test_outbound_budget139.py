"""One outbound rendering has bounded work even when references fail."""
from __future__ import annotations

import json

import pytest

from soulbot import engine_identity
from soulbot import outbound_engine_refs as resolver
from tests.test_runners.test_outbound_reference_scope import NAME, OWN, put, scoped, world


def roomy(monkeypatch):
    monkeypatch.setattr(resolver, 'MAX_LOOKUP_SECONDS', 10000, raising=False)
    monkeypatch.setattr(resolver, 'MAX_METADATA_READ_BYTES', 1024 * 1024, raising=False)
    monkeypatch.setattr(resolver, 'MAX_TOTAL_READ_BYTES', 2 * 1024 * 1024, raising=False)


@pytest.mark.asyncio
async def test_repeated_metadata_is_charged_to_one_render_not_each_reference(tmp_path, monkeypatch):
    w = await world(tmp_path)
    index = w.engine / '.execution_cache/1/_index.json'
    value = json.loads(index.read_text(encoding='utf-8'))
    put(index, {**value, 'synthetic_padding': 'x' * 8192})
    roomy(monkeypatch)
    monkeypatch.setattr(resolver, 'MAX_METADATA_READ_BYTES', 60000, raising=False)
    actual = []
    original = resolver._read_bytes

    def observe(path, *args, **kwargs):
        raw = original(path, *args, **kwargs)
        if '_public' not in path.parts:
            actual.append(len(raw))
        return raw

    monkeypatch.setattr(resolver, '_read_bytes', observe)
    ref = f'⟦engine:1/{NAME}⟧'
    result = scoped(w, ref * 128)
    assert sum(actual) <= 60000
    assert OWN in result and result.endswith(ref)
    assert result.count(ref) > 0  # Every refused locator remains complete.


@pytest.mark.asyncio
@pytest.mark.parametrize('missing', [False, True])
async def test_reference_attempt_limit_includes_failed_body_lookups(tmp_path, monkeypatch, missing):
    w = await world(tmp_path)
    roomy(monkeypatch)
    monkeypatch.setattr(resolver, 'MAX_LOOKUP_ATTEMPTS', 3, raising=False)
    body_attempts = []
    original = resolver._read_bytes

    def observe(path, *args, **kwargs):
        if '_public' in path.parts:
            body_attempts.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(resolver, '_read_bytes', observe)
    name = 'node.99.Missing.v1.txt' if missing else NAME
    ref = f'⟦engine:1/{name}⟧'
    result = scoped(w, ref * 128)
    assert len(body_attempts) == 3
    assert result == (ref * 128 if missing else ('\n' + OWN + '\n') * 3 + ref * 125)


@pytest.mark.asyncio
async def test_metadata_larger_than_remaining_budget_is_not_opened(tmp_path, monkeypatch):
    w = await world(tmp_path)
    index = w.engine / '.execution_cache/1/_index.json'
    value = json.loads(index.read_text(encoding='utf-8'))
    put(index, {**value, 'synthetic_padding': 'x' * 8192})
    roomy(monkeypatch)
    monkeypatch.setattr(resolver, 'MAX_METADATA_READ_BYTES', 4096, raising=False)
    original = resolver.os.open
    opened = []

    def observe(path, *args, **kwargs):
        opened.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(resolver.os, 'open', observe)
    ref = f'⟦engine:1/{NAME}⟧'
    assert scoped(w, ref * 128) == ref * 128
    assert opened == []


@pytest.mark.asyncio
async def test_owner_rechecks_use_the_same_strict_budgeted_reader(tmp_path, monkeypatch):
    w = await world(tmp_path)
    roomy(monkeypatch)

    def unbudgeted(*args, **kwargs):
        pytest.fail('Outbound ownership must not bypass its strict reader')

    monkeypatch.setattr(engine_identity, '_json', unbudgeted)
    ref = f'⟦engine:1/{NAME}⟧'
    assert scoped(w, ref) == '\n' + OWN + '\n'


@pytest.mark.asyncio
async def test_read_attempt_limit_counts_missing_metadata_and_resets_per_render(tmp_path, monkeypatch):
    w = await world(tmp_path)
    roomy(monkeypatch)
    monkeypatch.setattr(resolver, 'MAX_READ_ATTEMPTS', 1, raising=False)
    ref = f'⟦engine:1/{NAME}⟧'
    attempts = []
    original = resolver._path_info

    def observe(path, *args, **kwargs):
        attempts.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(resolver, '_path_info', observe)
    assert scoped(w, ref * 128) == ref * 128
    first = len(attempts)
    assert 0 < first <= 3  # First strict read checks one path before/opened/after.
    assert scoped(w, ref) == ref
    assert len(attempts) == first * 2


@pytest.mark.asyncio
async def test_elapsed_budget_refuses_remaining_work_and_preserves_original(tmp_path, monkeypatch):
    w = await world(tmp_path)
    roomy(monkeypatch)
    monkeypatch.setattr(resolver, 'MAX_LOOKUP_SECONDS', 0.1, raising=False)
    clock = [0.0]
    monkeypatch.setattr(resolver, '_work_clock', lambda: clock[0], raising=False)
    original = resolver._read_bytes
    reads = []

    def observe(path, *args, **kwargs):
        raw = original(path, *args, **kwargs)
        reads.append(path)
        clock[0] = 1.0
        return raw

    monkeypatch.setattr(resolver, '_read_bytes', observe)
    ref = f'⟦engine:1/{NAME}⟧'
    assert scoped(w, ref * 128) == ref * 128
    assert len(reads) == 1


@pytest.mark.asyncio
async def test_total_body_read_budget_preserves_complete_unexpanded_suffix(tmp_path, monkeypatch):
    w = await world(tmp_path)
    roomy(monkeypatch)
    put(w.engine / '.execution_cache/1/_public' / NAME, 'b' * 8192)
    monkeypatch.setattr(resolver, 'MAX_TOTAL_READ_BYTES', 14000, raising=False)
    actual = []
    original = resolver._read_bytes

    def observe(path, *args, **kwargs):
        raw = original(path, *args, **kwargs)
        actual.append(len(raw))
        return raw

    monkeypatch.setattr(resolver, '_read_bytes', observe)
    ref = f'⟦engine:1/{NAME}⟧'
    rendered = scoped(w, ref * 128)
    assert sum(actual) <= 14000
    assert rendered.startswith('\n' + 'b' * 8192 + '\n')
    assert rendered.endswith(ref * 127)
