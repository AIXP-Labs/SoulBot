"""Publication metadata is optional, bounded and separate from package version."""
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient

from soulbot.release_info import load_host_release
from soulbot.server.routes.system import create_system_router


def test_missing_and_invalid_metadata_do_not_invent_identity_or_expose_paths(tmp_path):
    path = tmp_path / 'private.json'
    absent = load_host_release(path)
    assert absent['state'] == 'unavailable' and absent['release_id'] is None
    path.write_text('{"schema":"soulbot.host_release.v1","release_id":"D:/private/token"}')
    assert load_host_release(path) == absent
    path.write_bytes(b'x' * 8193)
    assert load_host_release(path) == absent
    assert str(tmp_path) not in json.dumps(absent)


def test_version_preserves_version_and_reports_only_whitelisted_manifest(monkeypatch, tmp_path):
    from fastapi import FastAPI
    from soulbot.server.routes import system

    item = {'schema': 'soulbot.host_release.v1', 'release_id': 'release51-test',
            'source_sha256': 'a' * 64, 'frontend_sha256': 'b' * 64,
            'built_at': '2026-11-06T00:00:00+00:00', 'published_at': None,
            'private_path': str(tmp_path)}
    path = tmp_path / 'release.json'
    path.write_text(json.dumps(item), encoding='utf-8')
    monkeypatch.setattr(system, 'load_host_release', lambda: load_host_release(path))
    app = FastAPI()
    runtime = SimpleNamespace(runners={}, cli_name='unit')
    app.include_router(create_system_router(runtime=runtime, version_string='1.0.0'))
    response = TestClient(app).get('/version')
    assert response.status_code == 200
    result = response.json()
    assert result['version'] == '1.0.0'
    assert result['host_release']['release_id'] == 'release51-test'
    assert result['host_release']['state'] == 'recorded'
    assert 'private_path' not in result['host_release']
    assert str(tmp_path) not in response.text
