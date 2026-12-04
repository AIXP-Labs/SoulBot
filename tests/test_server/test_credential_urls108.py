"""Synthetic URL credential redaction; no provider/network/production data."""
from __future__ import annotations

import pytest
import httpx

from soulbot.agents import BaseAgent
from soulbot.connect.telegram import _sanitize_tool_response
from soulbot.privacy import is_credential_url
from soulbot.server.api_server import create_app
from soulbot.server.env_secrets import REDACTED_VALUE, mask_env_content, merge_redacted_env
from soulbot.sessions import InMemorySessionService


SYNTHETIC = 'synthetic108-only-never-a-real-secret'
PRIVATE_URLS = [
    'https://example.invalid/api?access_token=' + SYNTHETIC,
    'https://example.invalid/api?API_KEY=' + SYNTHETIC,
    'https://example.invalid/api?api%5Fkey=' + SYNTHETIC + '&mode=stream',
    'https://example.invalid/api?authToken=' + SYNTHETIC,
    'https://example.invalid/api?password=' + SYNTHETIC,
    'https://example.invalid/api?mode=stream&token=' + SYNTHETIC,
    'https://example.invalid/api#access_token=' + SYNTHETIC + '&token_type=Bearer',
    'https://example.invalid/api#API%5FKEY=' + SYNTHETIC,
    'https://user:' + SYNTHETIC + '@example.invalid/api',
]
PUBLIC_URLS = [
    'https://example.invalid/api',
    'https://example.invalid/api?format=json&limit=10',
    'https://example.invalid/api?search=api_key',
    'https://example.invalid/api?access_token=',
    'https://example.invalid/api#section-password',
    'https://example.invalid/api#/settings?tab=token',
    'https://example.invalid/api#token',
]


@pytest.mark.parametrize('url', PRIVATE_URLS)
def test_known_query_or_fragment_credentials_are_redacted_and_roundtrip(url):
    content = 'SERVICE_URL="' + url + '"\nCODEX_MODEL=codex-acp/public-model\n'
    assert is_credential_url(url)
    masked, keys = mask_env_content(content)
    assert SYNTHETIC not in masked
    assert keys == ['SERVICE_URL']
    assert REDACTED_VALUE in masked
    assert merge_redacted_env(masked, content) == content
    # This existing adapter shares the classifier; it must not expose a URL
    # credential under an otherwise ordinary tool-response field name.
    assert _sanitize_tool_response({'url': url}) == {'url': '[REDACTED]'}


@pytest.mark.parametrize('url', PUBLIC_URLS)
def test_url_classifier_leaves_public_urls_alone_but_editor_hides_unlisted_values(url):
    content = 'SERVICE_URL=' + url + '\n'
    assert not is_credential_url(url)
    masked, keys = mask_env_content(content)
    assert url not in masked and keys == ['SERVICE_URL']
    assert merge_redacted_env(masked, content) == content
    assert _sanitize_tool_response({'url': url}) == {'url': url}


@pytest.mark.parametrize('ending', ['\n', '\r\n'])
def test_duplicate_multiline_query_credentials_keep_raw_ordinal_roundtrip(ending):
    content = ('SERVICE_URL="' + ending + PRIVATE_URLS[0] + ending + '"' + ending
               + "SERVICE_URL='" + PRIVATE_URLS[1] + "'" + ending)
    masked, keys = mask_env_content(content)
    assert keys == ['SERVICE_URL'] and masked.count(REDACTED_VALUE) == 2
    assert SYNTHETIC not in masked
    assert merge_redacted_env(masked, content) == content


def test_forged_query_secret_placeholder_has_no_stored_value_for_unrelated_key():
    with pytest.raises(ValueError, match='no stored value'):
        merge_redacted_env('SERVICE_URL=' + REDACTED_VALUE + '\n', 'OTHER_URL=' + PUBLIC_URLS[0] + '\n')


class NeverAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        raise AssertionError('No Agent/provider run is allowed')
        yield


@pytest.mark.parametrize('url', [PRIVATE_URLS[0], PRIVATE_URLS[2], PRIVATE_URLS[6]])
async def test_authenticated_env_GET_masks_url_and_PUT_preserves_secret(tmp_path, monkeypatch, url):
    auth = 'synthetic108-only-api-authentication'
    monkeypatch.setenv('SOULBOT_API_KEY', auth)
    agent = tmp_path / 'Agent'
    agent.mkdir()
    path = agent / '.env'
    original = 'SERVICE_URL="' + url + '"\nCODEX_MODEL=codex-acp/old-model\n'
    path.write_text(original, encoding='utf-8')
    app = create_app(agents_dir=tmp_path, agents={'Agent': NeverAgent(name='Agent', engine_backend=None)},
                     session_service=InMemorySessionService(), dev_ui=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://fixture') as client:
        denied = await client.get('/agents/Agent/env')
        assert denied.status_code == 401 and SYNTHETIC not in denied.text
        headers = {'X-SoulBot-API-Key': auth}
        loaded = await client.get('/agents/Agent/env', headers=headers)
        assert loaded.status_code == 200
        assert SYNTHETIC not in loaded.text
        assert loaded.json()['redacted_keys'] == ['SERVICE_URL']
        content = loaded.json()['content'].replace('CODEX_MODEL=codex-acp/old-model', 'CODEX_MODEL=codex-acp/new-model')
        saved = await client.put('/agents/Agent/env', headers=headers, json={'content': content})
        assert saved.status_code == 200 and SYNTHETIC not in saved.text
        reloaded = await client.get('/agents/Agent/env', headers=headers)
        assert SYNTHETIC not in reloaded.text
    assert path.read_text(encoding='utf-8') == original.replace('old-model', 'new-model')
