"""Editor assignment ownership follows the actual dotenv parser, without interpolation."""
from io import StringIO

import pytest
from dotenv import dotenv_values
from httpx2 import ASGITransport, AsyncClient

from soulbot.agents import BaseAgent
from soulbot.runs import SessionRunManager, SQLiteRunStore
from soulbot.server.agent_loader import AgentLoader
from soulbot.server.api_server import create_app
from soulbot.server.env_secrets import REDACTED_VALUE, mask_env_content, merge_redacted_env
from soulbot.sessions import InMemorySessionService


@pytest.mark.parametrize('key_text,key', [
    ('API_KEY', 'API_KEY'), ("'API_KEY'", 'API_KEY'),
    ("export 'API_KEY'", 'API_KEY'), ("'MY API KEY'", 'MY API KEY'),
    ("'MY_API_KEY='", 'MY_API_KEY='), ('CONFIG.API_KEY', 'CONFIG.API_KEY'),
    ('MY-API-KEY', 'MY-API-KEY'), ('"API_KEY"', '"API_KEY"'),
])
def test_actual_dotenv_key_semantics_mask_and_restore(key_text, key):
    current = f'{key_text}=SYNTHETIC90_PRIVATE\nCODEX_MODEL=codex-acp/codex\n'
    assert dotenv_values(stream=StringIO(current), interpolate=False)[key] == 'SYNTHETIC90_PRIVATE'
    masked, keys = mask_env_content(current)
    assert 'SYNTHETIC90_PRIVATE' not in masked
    assert keys == ([key] if key == 'API_KEY' else [])
    assert merge_redacted_env(masked, current) == current


@pytest.mark.parametrize('quote', ["'", '"'])
@pytest.mark.parametrize('ending', ['\n', '\r\n'])
def test_quoted_key_multiline_raw_value_roundtrip(quote, ending):
    current = f"\nexport 'SIGNING_PRIVATE_KEY' = {quote}line-one{ending}line-two{quote} # keep{ending}"
    masked, keys = mask_env_content(current)
    assert 'line-one' not in masked and 'line-two' not in masked
    assert keys == [] and 'SIGNING_PRIVATE_KEY' not in masked
    assert merge_redacted_env(masked, current) == current


def test_mixed_public_and_private_occurrences_keep_exact_positions():
    current = ("'CODEX_MODEL'=codex-acp/gpt-6.2-sol\r\n"
               'CODEX_MODEL=https://reader:SYNTHETIC90_ONE@example.invalid/api\n'
               "'CODEX_MODEL'=codex-acp/default\n"
               "export 'CODEX_MODEL'='https://reader:SYNTHETIC90_TWO@example.invalid/api'\r\n")
    masked, keys = mask_env_content(current)
    assert 'SYNTHETIC90_ONE' not in masked and 'SYNTHETIC90_TWO' not in masked
    assert 'codex-acp/gpt-6.2-sol' in masked and 'codex-acp/default' in masked
    assert keys == ['CODEX_MODEL'] and masked.count(REDACTED_VALUE) == 2
    assert merge_redacted_env(masked, current) == current


def test_mixed_quoted_and_bare_duplicate_secret_keys_restore_in_order():
    current = "API_KEY='first'\nexport 'API_KEY'=second\r\n'API_KEY'=third\n"
    masked, keys = mask_env_content(current)
    assert keys == ['API_KEY'] and masked.count(REDACTED_VALUE) == 3
    assert merge_redacted_env(masked, current) == current


@pytest.mark.parametrize('key_text', ['API_KEY', "'API_KEY'", "export 'API_KEY'", '"API_KEY"'])
@pytest.mark.parametrize('quote', ['', "'", '"'])
def test_forged_placeholder_uses_actual_key_and_value_semantics(key_text, quote):
    with pytest.raises(ValueError, match='no stored value'):
        merge_redacted_env(f'{key_text}={quote}{REDACTED_VALUE}{quote}\n', 'CODEX_MODEL=codex-acp/codex\n')


def test_placeholder_cannot_target_a_public_occurrence_of_same_key():
    current = 'CODEX_MODEL=codex-acp/default\nCODEX_MODEL=https://a:synthetic@example.invalid\n'
    with pytest.raises(ValueError, match='no stored value'):
        merge_redacted_env(
            f"CODEX_MODEL={REDACTED_VALUE}\nCODEX_MODEL=codex-acp/default\n", current,
        )


def test_no_interpolation_or_double_quoted_key_normalization(monkeypatch):
    monkeypatch.setenv('SYNTHETIC90_EXPANSION', 'https://u:synthetic@example.invalid')
    current = "'REF'=${SYNTHETIC90_EXPANSION}\n\"API_KEY\"=literal-key\nAPI_KEY=bare-key\n"
    masked, keys = mask_env_content(current)
    assert 'SYNTHETIC90_EXPANSION' not in masked and 'literal-key' not in masked
    assert keys == ['API_KEY', 'REF']
    assert merge_redacted_env(masked, current) == current


@pytest.mark.parametrize('content', ["API_KEY='unterminated\n", "'API_KEY'='first' trailing='bad'\n"])
def test_invalid_binding_fails_closed_without_echo(content):
    with pytest.raises(ValueError) as caught:
        mask_env_content(content)
    assert 'unterminated' not in str(caught.value) and 'trailing' not in str(caught.value)


def test_comments_empty_values_and_key_without_value_are_preserved():
    current = "# ordinary comment\r\n'API_KEY'\nexport 'EMPTY_TOKEN'='' # empty\nCODEX_MODEL=codex-acp/codex\n"
    masked, keys = mask_env_content(current)
    assert 'ordinary comment' not in masked and "'API_KEY'" not in masked and '# empty' not in masked
    assert keys == [] and 'EMPTY_TOKEN' not in masked
    assert merge_redacted_env(masked, current) == current


class NoModelAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        raise AssertionError('NO_MODEL_CALL')
        yield ctx


@pytest.mark.asyncio
@pytest.mark.parametrize('key_text,key,value', [
    ("'OPENAI_API_KEY'", 'OPENAI_API_KEY', 'SYNTHETIC90_QUOTED'),
    ("export 'OPENAI_API_KEY'", 'OPENAI_API_KEY', 'SYNTHETIC90_EXPORT'),
    ("'SERVICE_URL'", 'SERVICE_URL', 'https://reader:SYNTHETIC90_URL@example.invalid/api'),
])
async def test_real_authenticated_env_api_redacts_and_roundtrips(tmp_path, monkeypatch, key_text, key, value):
    auth = 'SYNTHETIC90_AUTH_FOR_ISOLATED_ASGI_ONLY'
    monkeypatch.setenv('SOULBOT_API_KEY', auth)
    folder = tmp_path / 'Demo'
    folder.mkdir()
    env_file = folder / '.env'
    original = f'{key_text}={value}\r\nCODEX_MODEL=codex-acp/codex\n'
    env_file.write_bytes(original.encode())
    assert AgentLoader._parse_env(env_file)[key] == value
    manager = SessionRunManager(SQLiteRunStore(':memory:'), enable_heartbeat=False)
    app = create_app(agents_dir=tmp_path, agents={'Demo': NoModelAgent(name='Demo')},
                     session_service=InMemorySessionService(), run_manager=manager, dev_ui=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            assert (await client.get('/agents/Demo/env')).status_code == 401
            client.headers['Authorization'] = 'Bearer ' + auth
            loaded = await client.get('/agents/Demo/env')
            assert loaded.status_code == 200 and value not in loaded.text
            assert loaded.json()['redacted_keys'] == [key]
            saved = await client.put('/agents/Demo/env', json={'content': loaded.json()['content']})
            assert saved.status_code == 200
            assert env_file.read_bytes() == original.encode()
            forged = await client.put('/agents/Demo/env', json={'content': f"'NEW_API_KEY'='{REDACTED_VALUE}'\n"})
            assert forged.status_code == 400 and env_file.read_bytes() == original.encode()
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_invalid_file_api_returns_safe_error_without_write(tmp_path, monkeypatch):
    monkeypatch.delenv('SOULBOT_API_KEY', raising=False)
    folder = tmp_path / 'Demo'
    folder.mkdir()
    env_file = folder / '.env'
    original = "'API_KEY'='SYNTHETIC90_UNTERMINATED\n"
    env_file.write_text(original, encoding='utf-8')
    manager = SessionRunManager(SQLiteRunStore(':memory:'), enable_heartbeat=False)
    app = create_app(agents_dir=tmp_path, agents={'Demo': NoModelAgent(name='Demo')},
                     session_service=InMemorySessionService(), run_manager=manager, dev_ui=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            response = await client.get('/agents/Demo/env')
            assert response.status_code == 400
            assert 'SYNTHETIC90_UNTERMINATED' not in response.text
            assert env_file.read_text(encoding='utf-8') == original
    finally:
        await manager.shutdown()
