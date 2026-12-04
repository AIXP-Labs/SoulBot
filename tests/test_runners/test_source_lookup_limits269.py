"""Presentation fallback has one finite lookup; literal text never grants scope."""

import json
import os
from pathlib import Path

from soulbot import engine_hooks
from soulbot.engine_identity import owner_scope
import pytest
from tests.test_runners.test_engine_source_streaming import stream as stream


async def test_oversized_index_is_omitted_and_literal_reply_unchanged(stream):
    process, cache, _ = stream
    path = cache(padding='x' * (2 * 1024 * 1024))
    assert path.joinpath('_index.json').stat().st_size > 2 * 1024 * 1024
    event = await process('⟦engine:1/node.txt⟧')
    assert event.engine_source is None
    assert event.content.parts[0].text == '⟦engine:1/node.txt⟧'


async def test_directory_scan_overflow_omits_whole_lookup(stream):
    process, cache, _ = stream
    parent = cache().parent
    for number in range(2, 514):
        (parent / str(number)).mkdir()
    assert (await process('⟦engine:1/node.txt⟧')).engine_source is None


async def test_aggregate_double_read_budget_precedes_older_matching_cache(stream):
    process, cache, _ = stream
    for number in range(2, 7):
        cache(str(number), session_id='other', padding='x' * (2 * 1024 * 1024 - 200))
    assert (await process('⟦engine:1/node.txt⟧')).engine_source is None


async def test_same_size_rewrite_and_restored_mtime_never_grants_binding(stream, monkeypatch):
    process, cache, _ = stream
    path = cache(trace_id='old-trace') / '_index.json'
    before = path.stat()
    replacement = path.read_bytes().replace(b'old-trace', b'new-trace')
    opened = Path.open
    changed = False

    class Reader:
        def __init__(self, inner):
            self.inner = inner

        def read(self, *args, **kwargs):
            nonlocal changed
            result = self.inner.read(*args, **kwargs)
            if not changed:
                changed = True
                path.write_bytes(replacement)
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            return result

        def __getattr__(self, name):
            return getattr(self.inner, name)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.inner.close()

    def controlled(target, mode='r', *args, **kwargs):
        inner = opened(target, mode, *args, **kwargs)
        return Reader(inner) if target == path and mode in ('r', 'rb') else inner

    monkeypatch.setattr(Path, 'open', controlled)
    assert (await process('⟦engine:1/node.txt⟧')).engine_source is None
    assert changed


def test_nonpresentation_lookup_retains_existing_business_contract(tmp_path):
    root = tmp_path / '.soulrun_cache'
    path = root / '.execution_cache' / '1'
    path.mkdir(parents=True)
    (path / '_index.json').write_text(json.dumps({'session_id': 's', 'padding': 'x' * (2 * 1024 * 1024)}), encoding='utf-8')
    assert engine_hooks._latest_cache_for_session(root, 's')[0] == path


@pytest.mark.parametrize('owner,oversized,allowed', [('u', False, True), ('other', False, False), ('u', True, False)])
def test_original_owner_gate_and_lifecycle_reads_share_budget(tmp_path, owner, oversized, allowed):
    root = tmp_path / '.soulrun_cache'
    path = root / '.execution_cache' / '1'
    path.mkdir(parents=True)
    (path / '_index.json').write_text(json.dumps({'session_id': 's'}), encoding='utf-8')
    (path / '_host_lifecycle.json').write_text(json.dumps({'user_id': owner, 'padding': 'x' * (2 * 1024 * 1024 if oversized else 0)}), encoding='utf-8')
    with owner_scope('u', 's', app_name='app'):
        assert (engine_hooks._latest_cache_for_display(root, 's')[0] is not None) is allowed


def test_metadata_attempt_cap_and_eof_capacity_before_open(tmp_path, monkeypatch):
    path = tmp_path / 'index'
    path.write_bytes(b'{}')
    budget = engine_hooks._DisplayLookupBudget()
    assert budget.read_json(path) == {}
    assert budget.requested_bytes == 6 and budget.files == 1
    budget.files = 64

    def forbidden(*args, **kwargs):
        raise AssertionError('A rejected attempt must not open its content')

    monkeypatch.setattr(Path, 'open', forbidden)
    with pytest.raises(engine_hooks._DisplayLookupLimit):
        budget.read_json(path)


def test_index_encoding_preserves_existing_utf8_contract(tmp_path):
    root = tmp_path / '.soulrun_cache'
    path = root / '.execution_cache' / '1'
    path.mkdir(parents=True)
    (path / '_index.json').write_bytes(json.dumps({'session_id': 's'}).encode('utf-16'))
    assert engine_hooks._latest_cache_for_display(root, 's') == (None, {})
