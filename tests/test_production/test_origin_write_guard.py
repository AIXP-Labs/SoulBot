"""Unsafe browser writes must be checked independently of CORS and API auth."""
import base64
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from httpx2 import ASGITransport, AsyncClient

from soulbot.agents import BaseAgent
from soulbot.runs import SQLiteRunStore, SessionRunManager
from soulbot.server.api_server import create_app
from soulbot.sessions import InMemorySessionService


class NoModelAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        raise AssertionError('Origin tests must not invoke models')
        yield


@pytest.fixture
async def guarded_app(monkeypatch, tmp_path):
    managers = []

    def build(*, api_key='', origins=None, runtime_host='127.0.0.1', runtime_port=2026):
        monkeypatch.setenv('SOULBOT_API_KEY', api_key)
        if origins is not None:
            monkeypatch.setenv('SOULBOT_CORS_ORIGINS', origins)
        else:
            monkeypatch.delenv('SOULBOT_CORS_ORIGINS', raising=False)
        manager = SessionRunManager(SQLiteRunStore(':memory:'), enable_heartbeat=False)
        managers.append(manager)
        agent = NoModelAgent(name='Probe')
        app = create_app(agents_dir=tmp_path, agents={'Probe': agent},
            session_service=InMemorySessionService(), run_manager=manager, dev_ui=False,
            runtime_host=runtime_host, runtime_port=runtime_port)
        calls = []

        def clear(name):
            calls.append(('clear', name))

        def load(name):
            calls.append(('load', name))
            return agent

        def begin_reload(name):
            def staged_load():
                clear(name)
                return load(name)

            @asynccontextmanager
            async def publication():
                yield

            return SimpleNamespace(load=staged_load, publication=publication,
                                   commit=lambda: None, rollback=lambda: None)

        app.state.soulbot_runtime.loader = SimpleNamespace(
            clear_agent_cache=clear, load_agent=load, begin_reload=begin_reload, load_errors={})
        return app, calls

    yield build
    for manager in managers:
        await manager.shutdown()


async def post_reload(app, headers, base='http://127.0.0.1:2026'):
    async with AsyncClient(transport=ASGITransport(app=app), base_url=base) as client:
        return await client.post('/agents/Probe/reload', content=b'', headers=headers)


@pytest.mark.parametrize('origin', [
    'https://untrusted.example', 'http://127.0.0.1:9999', 'null',
    'http://user:password@127.0.0.1:2026', 'http://127.0.0.1:2026/path',
    'http://127.0.0.1:2026?query=1', 'file://127.0.0.1:2026',
    'http://127.0.0.1:0', 'http://127.0.0.1:2026?', 'http://127.0.0.1:2026#',
])
async def test_simple_untrusted_post_cannot_reach_mutation(guarded_app, origin):
    app, calls = guarded_app()
    response = await post_reload(app, {'Origin': origin,
        'Content-Type': 'application/x-www-form-urlencoded'})
    assert response.status_code == 403
    assert response.json() == {'detail': 'Untrusted request origin'}
    assert not calls
    assert response.headers['x-content-type-options'] == 'nosniff'


@pytest.mark.parametrize('origin', [None, 'http://127.0.0.1:2026',
    'http://localhost:2026', 'http://127.0.0.1:5173'])
async def test_cli_same_origin_and_explicit_dev_origin_work(guarded_app, origin):
    app, calls = guarded_app()
    response = await post_reload(app, {} if origin is None else {'Origin': origin},
        base=origin if origin == 'http://localhost:2026' else 'http://127.0.0.1:2026')
    assert response.status_code == 200 and calls == [('clear', 'Probe'), ('load', 'Probe')]


async def test_explicit_remote_origin_is_trusted(guarded_app):
    app, calls = guarded_app(origins='https://ui.example:8443')
    response = await post_reload(app, {'Origin': 'https://ui.example:8443'})
    assert response.status_code == 200 and len(calls) == 2


async def test_explicit_origin_does_not_trust_a_distinct_trailing_dot_origin(guarded_app):
    app, calls = guarded_app(origins='https://ui.example')
    response = await post_reload(app, {'Origin': 'https://ui.example.'})
    assert response.status_code == 403 and not calls
    accepted = await post_reload(app, {'Origin': 'https://ui.example'})
    assert accepted.status_code == 200 and len(calls) == 2


def test_origin_parser_rejects_an_empty_explicit_port():
    from soulbot.server.middleware import _origin_identity

    assert _origin_identity('http://127.0.0.1:') is None
    assert _origin_identity('http://127.0.0.1') == ('http', '127.0.0.1', 80)


async def test_host_header_cannot_declare_itself_a_trusted_origin(guarded_app):
    app, calls = guarded_app()
    response = await post_reload(app, {'Host': 'untrusted.example:2026',
                                      'Origin': 'http://untrusted.example:2026'})
    assert response.status_code == 403 and not calls


async def test_loopback_alias_is_not_a_cross_origin_permission(guarded_app):
    app, calls = guarded_app()
    response = await post_reload(app, {'Origin': 'http://localhost:2026'})
    assert response.status_code == 403 and not calls


async def test_wildcard_cors_does_not_disable_write_origin_guard(guarded_app):
    app, calls = guarded_app(origins='*')
    response = await post_reload(app, {'Origin': 'https://untrusted.example'})
    assert response.status_code == 403 and not calls


async def test_basic_credentials_do_not_override_untrusted_origin(guarded_app):
    key = 'synthetic-origin-key-' + 'x' * 32
    auth = 'Basic ' + base64.b64encode(('soulbot:' + key).encode()).decode()
    app, calls = guarded_app(api_key=key)
    refused = await post_reload(app, {'Origin': 'https://untrusted.example',
                                     'Authorization': auth})
    assert refused.status_code == 403 and not calls
    accepted = await post_reload(app, {'Origin': 'http://127.0.0.1:2026',
                                      'Authorization': auth})
    assert accepted.status_code == 200 and len(calls) == 2


async def test_missing_key_still_fails_on_a_trusted_origin(guarded_app):
    app, calls = guarded_app(api_key='synthetic-origin-key-' + 'x' * 32)
    response = await post_reload(app, {'Origin': 'http://127.0.0.1:2026'})
    assert response.status_code == 401 and not calls


async def test_cross_site_fetch_metadata_without_origin_is_not_a_cli(guarded_app):
    app, calls = guarded_app()
    response = await post_reload(app, {'Sec-Fetch-Site': 'cross-site'})
    assert response.status_code == 403 and not calls


async def test_duplicate_origins_are_rejected(guarded_app):
    app, calls = guarded_app()
    response = await post_reload(app, [('Origin', 'http://127.0.0.1:2026'),
                                      ('Origin', 'https://untrusted.example')])
    assert response.status_code == 403 and not calls


async def test_same_origin_browser_without_origin_uses_transport_identity(guarded_app):
    app, calls = guarded_app()
    response = await post_reload(app, {'Sec-Fetch-Site': 'same-origin'})
    assert response.status_code == 200 and len(calls) == 2
    refused = await post_reload(app, {'Sec-Fetch-Site': 'same-origin',
                                     'Host': 'untrusted.example:2026'})
    assert refused.status_code == 403 and len(calls) == 2


async def test_read_and_preflight_keep_existing_cors_semantics(guarded_app):
    app, calls = guarded_app()
    async with AsyncClient(transport=ASGITransport(app=app),
                           base_url='http://127.0.0.1:2026') as client:
        read = await client.get('/health', headers={'Origin': 'https://untrusted.example'})
        options = await client.options('/agents/Probe/reload', headers={
            'Origin': 'https://untrusted.example', 'Access-Control-Request-Method': 'POST'})
    assert read.status_code == 200 and 'access-control-allow-origin' not in read.headers
    assert options.status_code == 400 and not calls
