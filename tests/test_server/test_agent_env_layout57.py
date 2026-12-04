"""The env editor must advertise its real capability for supported Agent layouts."""
import pytest
from fastapi.testclient import TestClient

from soulbot.server.api_server import create_app
from soulbot.server.env_secrets import REDACTED_VALUE
from soulbot.sessions import InMemorySessionService


def application(tmp_path, *, single_file=False, existing_env=False):
    name = 'EnvLayout57'
    source = (
        "import os\nfrom soulbot.agents import LlmAgent\n"
        "root_agent = LlmAgent(name='EnvLayout57', model=os.environ.get('LAYOUT57_MODEL', 'fixture-before'), instruction='No model invocation.')\n"
    )
    if single_file:
        path = tmp_path / (name + '.py')
    else:
        (tmp_path / name).mkdir()
        path = tmp_path / name / 'agent.py'
    path.write_text(source, encoding='utf-8')
    if existing_env:
        (tmp_path / name / '.env').write_text('LAYOUT57_MODEL=fixture-before\nPRIVATE_API_KEY=synthetic-secret57\n', encoding='utf-8')
    return create_app(agents_dir=tmp_path, session_service=InMemorySessionService(), dev_ui=False), path


def test_single_file_reports_noneditable_and_rejects_write_without_creating_directory(tmp_path):
    app, source = application(tmp_path, single_file=True)
    before = source.read_bytes()
    shared = tmp_path / '.env'
    shared.write_text('SHARED57=preserve\n', encoding='utf-8')
    with TestClient(app) as client:
        response = client.get('/agents/EnvLayout57/env')
        assert response.status_code == 200
        body = response.json()
        assert body['supported'] is False and body['layout'] == 'single_file'
        assert body['exists'] is False and body['content'] == '' and body['redacted_keys'] == []
        assert body['note']
        saved = client.put('/agents/EnvLayout57/env', json={'content': 'LAYOUT57_MODEL=fixture-after\n'})
        assert saved.status_code == 400
        assert saved.json()['detail']['code'] == 'AGENT_ENV_UNSUPPORTED_LAYOUT'
        assert client.post('/agents/EnvLayout57/reload').json()['model'] == 'fixture-before'
    assert source.read_bytes() == before
    assert shared.read_text(encoding='utf-8') == 'SHARED57=preserve\n'
    assert not (tmp_path / 'EnvLayout57').exists()


@pytest.mark.parametrize('existing_env', [False, True])
def test_directory_env_remains_editable_and_reload_applies_its_values(tmp_path, existing_env):
    app, _ = application(tmp_path, existing_env=existing_env)
    with TestClient(app) as client:
        body = client.get('/agents/EnvLayout57/env').json()
        assert body['supported'] is True and body['layout'] == 'directory'
        assert body['exists'] is existing_env
        content = body['content']
        if existing_env:
            assert 'synthetic-secret57' not in content and 'fixture-before' not in content
            content = content.replace(
                f'LAYOUT57_MODEL={REDACTED_VALUE}', 'LAYOUT57_MODEL=fixture-after',
            )
        else:
            content = 'LAYOUT57_MODEL=fixture-after\n'
        assert client.put('/agents/EnvLayout57/env', json={'content': content}).status_code == 200
        assert client.post('/agents/EnvLayout57/reload').json()['model'] == 'fixture-after'
    saved = (tmp_path / 'EnvLayout57/.env').read_text(encoding='utf-8')
    if existing_env:
        assert 'PRIVATE_API_KEY=synthetic-secret57' in saved


def test_missing_or_reserved_agent_does_not_turn_into_a_config_target(tmp_path):
    app, _ = application(tmp_path)
    with TestClient(app) as client:
        assert client.get('/agents/Absent57/env').status_code == 404
        assert client.put('/agents/Absent57/env', json={'content': 'X=1'}).status_code == 404
        assert client.get('/agents/user/env').status_code == 400
        assert client.put('/agents/user/env', json={'content': 'X=1'}).status_code == 400
    assert not (tmp_path / 'Absent57').exists() and not (tmp_path / 'user').exists()
