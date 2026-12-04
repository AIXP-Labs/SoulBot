"""Resource writes require a managed directory entry before any copy/download."""
import json
import os
from pathlib import Path

from fastapi.testclient import TestClient
import pytest
import soulbot
from soulbot.agents import LlmAgent
from soulbot.server import api_server
from soulbot.sessions import InMemorySessionService


NAME = 'ResourceLayout60'
OPERATIONS = [
    ('/agents/{}/aisops/add-from-library', {'group': 'incoming60_aiap'}, 'local'),
    ('/agents/{}/aisps/add-from-library', {'skill': 'incoming60_aisp'}, 'local'),
    ('/agents/{}/aisops/delete', {'path': 'aiap/installed60_aiap'}, 'delete'),
    ('/agents/{}/aisps/delete', {'path': 'aisp/installed60_aisp'}, 'delete'),
    ('/aiap-store/install', {'program': 'incoming60_aiap', 'agent_name': NAME, 'repo': 'o/r'}, 'remote'),
    ('/aisp-store/install', {'skill': 'incoming60_aisp', 'agent_name': NAME, 'repo': 'o/r'}, 'remote'),
]


def snapshot(base):
    return {p.relative_to(base).as_posix(): p.read_bytes() for p in base.rglob('*')
            if p.is_file() and 'data' not in p.relative_to(base).parts and p.suffix != '.pyc'}


def package(path, suffix):
    path.mkdir(parents=True)
    (path / ('aisp.aisop.json' if suffix == 'aisp' else 'main.aisop.json')).write_text(
        json.dumps([{'role': 'system', 'content': {'protocol': 'AISP V1.0.0', 'tools': []}}]), encoding='utf-8')


def application(tmp_path, monkeypatch, layout):
    if os.environ.get('SOULBOT_API60_SOURCE'):
        assert Path(soulbot.__file__).resolve() == Path(os.environ['SOULBOT_API60_SOURCE']) / 'soulbot/__init__.py'
    source = f"from soulbot.agents import LlmAgent\nroot_agent=LlmAgent(name='{NAME}', model='fixture60', instruction='No model call.')\n"
    if layout in ('directory', 'dual_entry', 'registered'):
        (tmp_path / NAME).mkdir()
        if layout != 'registered':
            (tmp_path / NAME / 'agent.py').write_text(source, encoding='utf-8')
    if layout not in ('directory', 'registered'):
        (tmp_path / (NAME + '.py')).write_text(source, encoding='utf-8')
    if layout in ('directory', 'single_resources', 'dual_entry', 'registered'):
        for suffix in ('aiap', 'aisp'):
            package(tmp_path / NAME / suffix / ('installed60_' + suffix), suffix)
    for suffix in ('aiap', 'aisp'):
        package(tmp_path / (suffix + '_store') / ('incoming60_' + suffix), suffix)
    calls = []

    def download(url, dest, **kwargs):
        calls.append(url)
        package(dest, 'aisp' if dest.name.endswith('_aisp') else 'aiap')
        return 1

    monkeypatch.setattr(api_server, 'download_store_dir', download)
    agents = {NAME: LlmAgent(name=NAME, model='fixture60', instruction='No model call.')} if layout == 'registered' else None
    return api_server.create_app(agents_dir=tmp_path, agents=agents, session_service=InMemorySessionService(), dev_ui=False), calls


@pytest.mark.parametrize('layout', ['single', 'single_resources'])
@pytest.mark.parametrize('endpoint,body,kind', OPERATIONS)
def test_single_file_resource_writes_are_rejected_before_any_filesystem_or_download(tmp_path, monkeypatch, layout, endpoint, body, kind):
    app, calls = application(tmp_path, monkeypatch, layout)
    with TestClient(app) as client:
        before = snapshot(tmp_path)
        response = client.post(endpoint.format(NAME), json=body)
        assert response.status_code == 400
        assert response.json()['detail']['code'] == 'AGENT_RESOURCE_UNSUPPORTED_LAYOUT'
        assert snapshot(tmp_path) == before
        assert calls == []


@pytest.mark.parametrize('endpoint,body,kind', OPERATIONS)
@pytest.mark.parametrize('layout', ['directory', 'registered'])
def test_directory_resource_writes_remain_supported(tmp_path, monkeypatch, endpoint, body, kind, layout):
    app, calls = application(tmp_path, monkeypatch, layout)
    with TestClient(app) as client:
        assert client.get('/apps/' + NAME).json()['capabilities']['resource_mutation'] is True
        response = client.post(endpoint.format(NAME), json=body)
        assert response.status_code == 200, response.json()
        assert len(calls) == (1 if kind == 'remote' else 0)


@pytest.mark.parametrize('layout,supported', [('single', False), ('single_resources', False), ('directory', True), ('registered', True)])
def test_capability_reflects_actual_entry_and_does_not_create_a_directory(tmp_path, monkeypatch, layout, supported):
    app, _ = application(tmp_path, monkeypatch, layout)
    with TestClient(app) as client:
        before = snapshot(tmp_path)
        capabilities = client.get('/apps/' + NAME).json()['capabilities']
        assert capabilities['resource_mutation'] is supported
        assert bool(capabilities.get('resource_mutation_note')) is (not supported)
        assert snapshot(tmp_path) == before
        for suffix in ('aisops', 'aisps'):
            assert client.get('/agents/' + NAME + '/' + suffix).status_code == 200


def test_rejected_install_does_not_turn_single_file_delete_into_an_ambiguous_layout(tmp_path, monkeypatch):
    app, calls = application(tmp_path, monkeypatch, 'single')
    with TestClient(app) as client:
        response = client.post('/agents/' + NAME + '/aisps/add-from-library', json={'skill': 'incoming60_aisp'})
        assert response.status_code == 400
        assert not (tmp_path / NAME).exists()
        assert client.delete('/agents/' + NAME).status_code == 200
        assert not (tmp_path / (NAME + '.py')).exists()
        assert calls == []


@pytest.mark.parametrize('layout', ['single_resources', 'dual_entry'])
def test_existing_ambiguous_agent_delete_keeps_both_paths_and_unknown_assets(tmp_path, monkeypatch, layout):
    app, _ = application(tmp_path, monkeypatch, layout)
    (tmp_path / NAME / 'keep-user-file.txt').write_text('preserve', encoding='utf-8')
    with TestClient(app) as client:
        before = snapshot(tmp_path)
        assert client.delete('/agents/' + NAME).status_code == 409
        assert snapshot(tmp_path) == before


def test_public_library_download_is_available_for_single_file_while_targeted_install_is_not(tmp_path, monkeypatch):
    app, calls = application(tmp_path, monkeypatch, 'single')
    with TestClient(app) as client:
        response = client.post('/aisp-store/download', json={'skill': 'download60_aisp', 'repo': 'o/r'})
        assert response.status_code == 200, response.json()
        assert (tmp_path / 'aisp_store/download60_aisp/aisp.aisop.json').is_file()
        assert len(calls) == 1 and not (tmp_path / NAME).exists()


def test_missing_agent_cannot_become_a_resource_target(tmp_path, monkeypatch):
    app, calls = application(tmp_path, monkeypatch, 'directory')
    with TestClient(app) as client:
        before = snapshot(tmp_path)
        assert client.post('/agents/Absent60/aisps/add-from-library', json={'skill': 'incoming60_aisp'}).status_code == 404
        assert client.post('/aisp-store/install', json={'skill': 'incoming60_aisp', 'agent_name': 'Absent60', 'repo': 'o/r'}).status_code == 404
        assert snapshot(tmp_path) == before and calls == []
