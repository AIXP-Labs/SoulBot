"""HTTP pagination uses synthetic state and never calls an Agent/model."""
import pytest
from httpx2 import ASGITransport, AsyncClient

from soulbot.agents import BaseAgent
from soulbot.server.api_server import create_app
from soulbot.sessions import DatabaseSessionService, InMemorySessionService


class StubAgent(BaseAgent):
    async def _run_async_impl(self, _ctx):
        raise AssertionError('Agent execution is outside the list contract')
        yield


@pytest.fixture(params=['memory', 'sqlite'])
async def client(request, tmp_path):
    service = (InMemorySessionService() if request.param == 'memory'
               else DatabaseSessionService(str(tmp_path / 'sessions.db')))
    for app, user, agent, sid in [
        ('cli', 'user', 'agent', 'a'), ('cli', 'user', 'agent', 'b'),
        ('cli', 'user', 'agent', 'c'), ('cli', 'user', 'other', 'wrong-agent'),
        ('cli', 'other-user', 'agent', 'wrong-user'), ('other-cli', 'user', 'agent', 'wrong-cli'),
    ]:
        await service.create_session(app, user, agent_name=agent, session_id=sid,
                                     state={'SYNTHETIC_PRIVATE_STATE': 'x' * 65536})
    app = create_app(agents={'agent': StubAgent(name='agent'), 'other': StubAgent(name='other')},
                     session_service=service, cli_name='cli', dev_ui=False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as result:
        yield result


@pytest.mark.asyncio
async def test_legacy_array_and_explicit_page_shape(client):
    path = '/apps/agent/users/user/sessions'
    legacy = await client.get(path)
    assert legacy.status_code == 200 and len(legacy.json()) == 3
    first = await client.get(path, params={'limit': 2})
    assert first.status_code == 200 and len(first.json()['items']) == 2
    cursor = first.json()['next_cursor']
    assert cursor
    second = await client.get(path, params={'limit': 2, 'cursor': cursor})
    assert len(second.json()['items']) == 1 and second.json()['next_cursor'] is None
    ids = [item['id'] for item in first.json()['items'] + second.json()['items']]
    assert len(set(ids)) == 3 and set(ids) == {'a', 'b', 'c'}
    assert 'SYNTHETIC_PRIVATE_STATE' not in first.text + legacy.text
    assert all('state' not in item and 'events' not in item for item in legacy.json())
    detail = await client.get('/apps/agent/users/user/sessions/a')
    assert detail.json()['state']['SYNTHETIC_PRIVATE_STATE'] == 'x' * 65536
    assert (await client.get(path, params={'cursor': cursor})).status_code == 422
    assert (await client.get('/apps/other/users/user/sessions', params={'limit': 2, 'cursor': cursor})).status_code == 422
    assert (await client.get('/apps/agent/users/other-user/sessions', params={'limit': 2, 'cursor': cursor})).status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize('params', [{'limit': 0}, {'limit': 501}, {'limit': 1, 'cursor': '*invalid'},
                                   {'limit': 1, 'cursor': 'a' * 4097}])
async def test_http_rejects_invalid_page_boundaries(client, params):
    assert (await client.get('/apps/agent/users/user/sessions', params=params)).status_code == 422
