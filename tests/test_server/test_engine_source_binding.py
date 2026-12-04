"""A source selector locates history; it must never select another run or grant authority."""
import hashlib
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from soulbot.server.routes.engine_view import create_engine_view_router
from tests.test_server.test_engine_view_api import _index

ROOTS = {'directory': 'soulrun_aiap', 'predecessor': 'soulbot_execute_engine_aiap', 'package': '.soulrun_cache'}


@pytest.fixture
def history(tmp_path):
    caches = {}
    for n, (source, folder) in enumerate(ROOTS.items()):
        cache = tmp_path / 'demo' / folder / '.execution_cache/1'
        (cache / '_public').mkdir(parents=True)
        index = _index('same-session', 'COMPLETED', trace_id='trace-' + source,
                       started_at=f'2026-10-{10+n:02d}T12:00:00Z')
        (cache / '_index.json').write_text(json.dumps(index), encoding='utf-8')
        (cache / '_public/node.02.Start.v1.txt').write_text('ORIGINAL-' + source, encoding='utf-8')
        caches[source] = cache
    app = FastAPI()
    app.include_router(create_engine_view_router(agents_dir=tmp_path))
    with TestClient(app) as client:
        yield client, caches


def test_list_exposes_three_source_identities_and_creation_order(history):
    client, caches = history
    rows = client.get('/apps/demo/users/u/sessions/same-session/engine/runs').json()
    assert [r['source_id'] for r in rows] == ['package', 'predecessor', 'directory']
    assert len({(r['source_id'], r['cache_name']) for r in rows}) == 3


@pytest.mark.parametrize('source', ROOTS)
def test_exact_source_and_trace_read_their_own_original_without_writes(history, source):
    client, caches = history
    before = {str(p): (p.read_bytes(), p.stat().st_mtime_ns) for c in caches.values() for p in c.rglob('*') if p.is_file()}
    prefix = '/apps/demo/users/u/sessions/same-session/engine/runs/1/view'
    result = client.get(prefix, params={'source_id': source, 'trace_id': 'trace-' + source})
    assert result.status_code == 200
    body = result.json()
    assert body['run']['source_id'] == source
    assert body['blocks'][0]['text'] == 'ORIGINAL-' + source
    assert client.get(prefix, params={'trace_id': 'trace-' + source}).json()['run']['source_id'] == source
    assert before == {str(p): (p.read_bytes(), p.stat().st_mtime_ns) for c in caches.values() for p in c.rglob('*') if p.is_file()}


def test_missing_invalid_or_conflicting_identity_never_falls_back(history):
    client, _ = history
    prefix = '/apps/demo/users/u/sessions/same-session/engine/runs/1/view'
    assert client.get(prefix).status_code == 409
    assert client.get(prefix, params={'source_id': '../../private'}).status_code in (400, 422)
    assert client.get(prefix, params={'source_id': 'package', 'trace_id': 'trace-directory'}).status_code == 404
    assert client.get(prefix, params={'trace_id': 'missing'}).status_code == 404
    assert client.get(prefix.replace('same-session', 'another-session'), params={'source_id': 'package'}).status_code == 404


def test_reports_use_same_source_and_digest_binding(history):
    client, caches = history
    for source, cache in caches.items():
        raw = ('COMPLETE REPORT ' + source).encode()
        sha = hashlib.sha256(raw).hexdigest()
        (cache / '_reports').mkdir()
        (cache / '_reports' / f'sha256-{sha}.txt').write_bytes(raw)
        record = {'node': 'Engine.execute-report', 'visit': 1,
                  'machine': {'execution_report': {'full_sha256': sha}}}
        node = json.dumps(record).encode()
        (cache / '4.Engine.execute-report.json').write_bytes(node)
        index = json.loads((cache / '_index.json').read_bytes())
        index['nodes']['Engine.execute-report'] = {'cache_sha256': hashlib.sha256(node).hexdigest()}
        (cache / '_index.json').write_text(json.dumps(index), encoding='utf-8')
        prefix = f'/apps/demo/users/u/sessions/same-session/engine/runs/1/reports/{sha}'
        result = client.get(prefix, params={'source_id': source, 'trace_id': 'trace-' + source})
        assert result.status_code == 200 and result.json()['text'] == raw.decode()
        assert client.get(prefix, params={'source_id': 'package' if source != 'package' else 'directory'}).json()['status'] == 'REPORT_UNBOUND'


def test_duplicate_trace_alone_is_still_ambiguous(history):
    client, caches = history
    for cache in caches.values():
        path = cache / '_index.json'
        index = json.loads(path.read_bytes())
        index['trace_id'] = 'duplicate'
        path.write_text(json.dumps(index), encoding='utf-8')
    prefix = '/apps/demo/users/u/sessions/same-session/engine/runs/1/view'
    assert client.get(prefix, params={'trace_id': 'duplicate'}).status_code == 409
    response = client.get(prefix, params={'trace_id': 'duplicate', 'source_id': 'directory'})
    assert response.status_code == 200
    assert response.json()['blocks'][0]['text'] == 'ORIGINAL-directory'


def test_only_actual_active_root_is_writable(history):
    _, caches = history
    app = FastAPI()
    app.include_router(create_engine_view_router(
        agents_dir=caches['package'].parents[3],
        active_engine_dirs={'demo': caches['package'].parents[1]},
    ))
    with TestClient(app) as client:
        rows = client.get('/apps/demo/users/u/sessions/same-session/engine/runs').json()
        assert {r['source_id']: r['read_only'] for r in rows} == {
            'directory': True, 'predecessor': True, 'package': False,
        }
