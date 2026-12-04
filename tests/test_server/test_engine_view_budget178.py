"""The actual Host HTTP projection preserves identity and fails budgets explicitly."""
import asyncio
import hashlib
from types import SimpleNamespace

import pytest

from tests.test_server.test_engine_view_api import SESSION, agents_dir as agents_dir, client as client
from soulbot.server import host_view_io as view_io
from soulbot.server.routes import engine_view

URL = f'/apps/demo_agent/users/u/sessions/{SESSION}/engine/runs/3/view'


def test_large_block_and_unchanged_poll_use_streamed_full_hash_off_event_loop(client, agents_dir, monkeypatch):
    path = agents_dir / 'demo_agent/soulrun_aiap/.execution_cache/3/_public/prefix.02.Start.v1.txt'
    raw = ('header\n' + '界🙂\n' * 100000).encode()
    path.write_bytes(raw)
    read_bytes = type(path).read_bytes
    read_text = type(path).read_text
    blocks = engine_view._blocks
    observed_threads = []

    def no_whole_bytes(target):
        assert target != path, 'A full Path.read_bytes allocation was used'
        return read_bytes(target)

    def no_whole_text(target, *args, **kwargs):
        assert target != path, 'A full Path.read_text allocation was used'
        return read_text(target, *args, **kwargs)

    def off_loop(*args, **kwargs):
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        observed_threads.append(True)
        assert view_io.has_view_budget()
        return blocks(*args, **kwargs)

    monkeypatch.setattr(type(path), 'read_bytes', no_whole_bytes)
    monkeypatch.setattr(type(path), 'read_text', no_whole_text)
    monkeypatch.setattr(engine_view, '_blocks', off_loop)
    response = client.get(URL)
    assert response.status_code == 200
    body = response.json()
    block = next(value for value in body['blocks'] if value['file'].endswith(path.name))
    assert block['sha256'] == hashlib.sha256(raw).hexdigest() and block['bytes'] == len(raw)
    assert block['text'] == raw[:engine_view.MAX_BLOCK_BYTES].decode('utf-8', errors='replace')
    assert block['truncated'] is True
    same = client.get(URL, params={'since': body['etag']})
    assert same.status_code == 200 and same.json()['unchanged'] is True
    assert len(observed_threads) == 2  # Hashes remain complete, even on an unchanged poll.


@pytest.mark.parametrize('options,reason', [
    ({'file_limit': 4096}, 'file-bytes'),
    ({'metadata_limit': 32}, 'metadata-bytes'),
    ({'total_limit': 1}, 'total-bytes'),
    ({'block_limit': 2}, 'block-count'),
    ({'entry_limit': 2}, 'entry-count'),
])
def test_budget_rejects_whole_projection_without_partial_success(client, agents_dir, monkeypatch, options, reason):
    public = agents_dir / 'demo_agent/soulrun_aiap/.execution_cache/3/_public'
    (public / 'prefix.02.Start.v1.txt').write_bytes(b'x\n' * 3000)
    original = view_io.ViewReadBudget
    monkeypatch.setattr(view_io, 'ViewReadBudget', lambda: original(**options))
    response = client.get(URL)
    assert response.status_code == 413
    assert response.json() == {'detail': {'code': 'HOST_VIEW_RESOURCE_LIMIT', 'limit': reason}}
    assert 'blocks' not in response.json() and 'sha256' not in response.text


def test_offloaded_projection_keeps_wrong_owner_trace_and_source_rejection(client):
    assert client.get(URL.replace('/users/u/', '/users/foreign/')).status_code == 404
    assert client.get(URL, params={'trace_id': 'foreign-trace'}).status_code == 404
    assert client.get(URL, params={'source_id': 'predecessor'}).status_code == 404
    assert client.get(URL, params={'source_id': 'directory', 'trace_id': 't-1-abc'}).status_code == 200


def test_final_answer_keeps_character_limit_and_universal_newlines(client, agents_dir):
    final = agents_dir / 'demo_agent/soulrun_aiap/.execution_cache/3/_final_user_answer.txt'
    text = '界🙂\r\n' * 100000
    final.write_bytes(text.encode())
    response = client.get(URL)
    assert response.status_code == 200
    assert response.json()['final_answer'] == text.replace('\r\n', '\n')[:engine_view.MAX_BLOCK_BYTES]


@pytest.mark.parametrize('name', ['stop', 'supply', 'resume'])
def test_legacy_soft_helpers_do_not_swallow_resource_limit(name, tmp_path, monkeypatch):
    def exceeded(*_args):
        raise view_io.HostViewResourceLimit('metadata-bytes')

    module = SimpleNamespace(stop_status=exceeded, supply_status=exceeded, resume_interrupted_enabled=exceeded)
    monkeypatch.setattr(engine_view, '_stop_state_for', lambda root: module)
    monkeypatch.setattr(engine_view.importlib, 'import_module', lambda _: module)
    call = {'stop': lambda: engine_view._stop_status(tmp_path, tmp_path),
            'supply': lambda: engine_view._supply_status(tmp_path, tmp_path),
            'resume': engine_view._resume_mode}[name]
    with pytest.raises(view_io.HostViewResourceLimit, match='metadata-bytes'):
        call()


def test_helper_resource_limit_is_HTTP413_not_closed_partial200(client, monkeypatch):
    def exceeded(*_args):
        raise view_io.HostViewResourceLimit('metadata-bytes')

    monkeypatch.setattr(engine_view, '_stop_state_for', lambda root: SimpleNamespace(stop_status=exceeded))
    response = client.get(URL)
    assert response.status_code == 413 and response.json()['detail']['code'] == 'HOST_VIEW_RESOURCE_LIMIT'
