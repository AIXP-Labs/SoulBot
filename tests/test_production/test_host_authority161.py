"""Loopback read authority is a server contract, not a browser exploit claim."""
import json

import httpx
import pytest

from soulbot.server import middleware
from soulbot.server.api_server import create_app
from soulbot.sessions.in_memory_session_service import InMemorySessionService


async def _request(*, host='127.0.0.1:2026', method='GET', bind='127.0.0.1',
                   port=2026, allowed=None, headers=None, scheme='http', scope_type='http'):
    delivered = []

    async def endpoint(scope, receive, send):
        delivered.append(scope)
        await send({'type': 'http.response.start', 'status': 204, 'headers': []})
        await send({'type': 'http.response.body', 'body': b''})

    factory = getattr(middleware, 'HostAuthorityMiddleware', None)
    # Original module control exercises the pre-fix pass-through behavior.
    app = endpoint if factory is None else factory(endpoint, bind_host=bind, bind_port=port, allowed_hosts=allowed)
    messages = []

    async def receive():
        return {'type': 'http.request', 'body': b''}

    async def send(message):
        messages.append(message)

    raw = [(b'host', host.encode())] if host is not None else []
    raw.extend(headers or [])
    await app({'type': scope_type, 'method': method, 'scheme': scheme,
               'server': (bind, port), 'headers': raw}, receive, send)
    return messages[0]['status'], delivered


@pytest.mark.parametrize('method', ['GET', 'HEAD', 'OPTIONS', 'POST', 'DELETE'])
async def test_loopback_foreign_host_rejected_for_every_http_method(method):
    status, delivered = await _request(host='rebind.invalid:2026', method=method,
                                      headers=[(b'origin', b'http://rebind.invalid:2026')])
    assert status == 403 and delivered == []


@pytest.mark.parametrize('host,bind,port,scheme', [
    ('127.0.0.1:2026', '127.0.0.1', 2026, 'http'),
    ('LOCALHOST:2026', '127.0.0.1', 2026, 'http'),
    ('[::1]:2026', '::1', 2026, 'http'),
    ('localhost:2026', '::1', 2026, 'http'),
    ('127.0.0.1:2026', 'localhost', 2026, 'http'),
    ('localhost', '127.0.0.1', 80, 'http'),
    ('localhost', '127.0.0.1', 443, 'https'),
])
async def test_local_authority_controls(host, bind, port, scheme):
    status, delivered = await _request(host=host, bind=bind, port=port, scheme=scheme)
    assert status == 204 and len(delivered) == 1


@pytest.mark.parametrize('host', [None, 'localhost:0', 'user@localhost:2026',
    'localhost:2026/path', 'localhost:2026?x=y', 'localhost:2026#x',
    'localhost:2026,evil.invalid', 'localhost:2026\\evil', 'local host:2026',
    'localhost:', 'http://localhost:2026', '[::1', 'local!host:2026'])
async def test_malformed_authority_rejected(host):
    status, delivered = await _request(host=host)
    assert status == 400 and not delivered


async def test_duplicate_host_and_forwarded_headers_cannot_enlarge_trust():
    status, _ = await _request(headers=[(b'host', b'localhost:2026')])
    assert status == 400
    status, _ = await _request(host='evil.invalid:2026', headers=[
        (b'x-forwarded-host', b'localhost:2026'), (b'forwarded', b'host=localhost:2026')])
    assert status == 403
    status, _ = await _request(host='localhost:9999')
    assert status == 403


@pytest.mark.parametrize('allowed,host,expected', [
    (['proxy.example:443'], 'proxy.example:443', 204),
    (['proxy.example:443'], 'proxy.example:444', 403),
    (['proxy.example'], 'proxy.example:8443', 204),
    (['proxy.example'], 'sub.proxy.example:8443', 403),
    (['[::1]:2026'], '[::1]:2026', 204),
])
async def test_explicit_reverse_proxy_allowlist(allowed, host, expected):
    status, _ = await _request(host=host, allowed=allowed)
    assert status == expected


async def test_explicit_proxy_default_https_port_matches_omitted_header_port():
    assert (await _request(host='proxy.example', allowed=['proxy.example:443'], scheme='https'))[0] == 204
    assert (await _request(host='proxy.example', allowed=['proxy.example:443'], scheme='http'))[0] == 403


@pytest.mark.parametrize('allowed', [[], ['*'], ['*.example'], ['https://proxy.example'],
    ['user@proxy.example'], ['proxy.example/path'], ['proxy.example,other.example'], ['']])
def test_invalid_allowlist_fails_at_construction(allowed):
    factory = getattr(middleware, 'HostAuthorityMiddleware', None)
    assert factory is not None
    with pytest.raises(ValueError, match='SOULBOT_ALLOWED_HOSTS'):
        factory(None, allowed_hosts=allowed)


async def test_unknown_or_remote_bind_keeps_existing_auth_contract():
    status, delivered = await _request(host='proxy.example', bind='0.0.0.0')
    assert status == 204 and delivered


async def test_non_http_scope_is_not_reinterpreted():
    status, delivered = await _request(scope_type='websocket', host='other.invalid')
    assert status == 204 and delivered


async def test_create_app_wires_default_loopback_read_guard(monkeypatch):
    monkeypatch.delenv('SOULBOT_ALLOWED_HOSTS', raising=False)
    monkeypatch.delenv('SOULBOT_API_KEY', raising=False)
    app = create_app(agents={}, session_service=InMemorySessionService(),
                     runtime_host='127.0.0.1', runtime_port=2026)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://127.0.0.1:2026') as client:
        assert (await client.get('/health')).status_code == 200
        response = await client.get('/health', headers={'Host': 'rebind.invalid:2026'})
        assert response.status_code == 403
        assert json.loads(response.content)['detail'] == 'Untrusted Host authority'
        assert response.headers['x-content-type-options'] == 'nosniff'


async def test_create_app_explicit_proxy_and_api_key_both_required(monkeypatch):
    monkeypatch.setenv('SOULBOT_ALLOWED_HOSTS', 'proxy.example:443')
    key = 'synthetic-key-161-with-32-characters'
    monkeypatch.setenv('SOULBOT_API_KEY', key)
    app = create_app(agents={}, session_service=InMemorySessionService(),
                     runtime_host='127.0.0.1', runtime_port=2026)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://proxy.example') as client:
        assert (await client.get('/health')).status_code == 401
        assert (await client.get('/health', headers={'X-SoulBot-API-Key': key})).status_code == 200


@pytest.mark.parametrize('value', ['*', 'proxy.example,'])
def test_invalid_host_configuration_rejected_before_server_starts(monkeypatch, value):
    monkeypatch.setenv('SOULBOT_ALLOWED_HOSTS', value)
    monkeypatch.delenv('SOULBOT_API_KEY', raising=False)
    with pytest.raises(ValueError, match='SOULBOT_ALLOWED_HOSTS'):
        create_app(agents={}, session_service=InMemorySessionService())
