"""Masked duplicate rows cannot silently choose a different old credential."""
import pytest
from httpx2 import ASGITransport, AsyncClient

from soulbot.agents import BaseAgent
from soulbot.runs import SessionRunManager, SQLiteRunStore
from soulbot.server.agent_loader import AgentLoader
from soulbot.server.api_server import create_app
from soulbot.server.env_secrets import REDACTED_VALUE, mask_env_content, merge_redacted_env
from soulbot.sessions import InMemorySessionService


@pytest.mark.parametrize('second_key', ['API_KEY', "'API_KEY'", "export 'API_KEY'"])
@pytest.mark.parametrize('removed', [0, 1])
def test_retained_duplicate_sentinel_cannot_guess_removed_row(second_key, removed):
    current = f'API_KEY=SYNTHETIC93_FIRST\n{second_key}=SYNTHETIC93_LAST\nCODEX_MODEL=codex-acp/codex\n'
    masked, keys = mask_env_content(current)
    assert keys == ['API_KEY']
    rows = masked.splitlines(keepends=True)
    del rows[removed]
    with pytest.raises(ValueError, match='duplicate assignment count changed'):
        merge_redacted_env(''.join(rows), current)


@pytest.mark.parametrize('prepend', [True, False])
def test_added_duplicate_requires_explicit_values_not_repositioned_sentinel(prepend):
    current = 'API_KEY=SYNTHETIC93_STORED\n'
    masked, _ = mask_env_content(current)
    new = "'API_KEY'=SYNTHETIC93_NEW\n"
    incoming = new + masked if prepend else masked + new
    with pytest.raises(ValueError, match='duplicate assignment count changed'):
        merge_redacted_env(incoming, current)


def test_unchanged_mixed_alias_and_public_credential_occurrences_roundtrip():
    current = ("API_KEY='first'\r\nexport 'API_KEY'=second\n"
               "'URL'=https://public.example.invalid\nURL=https://reader:synthetic@example.invalid\r\n")
    masked, keys = mask_env_content(current)
    assert keys == ['API_KEY', 'URL']
    assert merge_redacted_env(masked, current) == current


@pytest.mark.parametrize('incoming', ['API_KEY=EXPLICIT93\nCODEX_MODEL=codex-acp/codex\n', 'CODEX_MODEL=codex-acp/codex\n'])
def test_explicit_replacement_or_entire_key_removal_is_unambiguous(incoming):
    current = 'API_KEY=first\nAPI_KEY=last\nCODEX_MODEL=codex-acp/codex\n'
    assert merge_redacted_env(incoming, current) == incoming


def test_other_public_key_cardinality_can_change_while_unique_secret_is_retained():
    current = 'API_KEY=first\nCODEX_MODEL=codex-acp/one\nCODEX_MODEL=codex-acp/two\n'
    masked, _ = mask_env_content(current)
    incoming = masked.replace('CODEX_MODEL=codex-acp/one\n', '')
    assert merge_redacted_env(incoming, current) == 'API_KEY=first\nCODEX_MODEL=codex-acp/two\n'


def test_key_without_assignment_is_preserved_without_changing_value_positions():
    current = "API_KEY\n'API_KEY'=first\n"
    masked, _ = mask_env_content(current)
    assert masked.startswith('# __SOULBOT_LOCAL_RECORD__:')
    assert merge_redacted_env(masked, current) == current
    with pytest.raises(ValueError, match="Keep the local .env placeholders"):
        merge_redacted_env(masked.splitlines(keepends=True)[1], current)


class NoModel(BaseAgent):
    async def _run_async_impl(self, ctx):
        raise AssertionError('MODEL_NOT_ALLOWED')
        yield ctx


@pytest.mark.asyncio
@pytest.mark.parametrize('removed', [0, 1])
async def test_actual_api_rejects_ambiguous_save_without_changing_file(tmp_path, monkeypatch, removed):
    auth = 'SYNTHETIC93_AUTH_FOR_ISOLATED_EDITOR_ONLY'
    monkeypatch.setenv('SOULBOT_API_KEY', auth)
    folder = tmp_path / 'Demo'
    folder.mkdir()
    env = folder / '.env'
    original = b'API_KEY=SYNTHETIC93_FIRST\r\nAPI_KEY=SYNTHETIC93_EFFECTIVE\nCODEX_MODEL=codex-acp/codex\n'
    env.write_bytes(original)
    manager = SessionRunManager(SQLiteRunStore(':memory:'), enable_heartbeat=False)
    app = create_app(agents_dir=tmp_path, agents={'Demo': NoModel(name='Demo')},
                     session_service=InMemorySessionService(), run_manager=manager, dev_ui=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
            assert (await client.get('/agents/Demo/env')).status_code == 401
            client.headers['Authorization'] = 'Bearer ' + auth
            loaded = await client.get('/agents/Demo/env')
            assert loaded.status_code == 200 and 'SYNTHETIC93_' not in loaded.text
            rows = loaded.json()['content'].splitlines(keepends=True)
            del rows[removed]
            refused = await client.put('/agents/Demo/env', json={'content': ''.join(rows)})
            assert refused.status_code == 400
            assert 'duplicate assignment count changed' in refused.text
            assert 'SYNTHETIC93_' not in refused.text and env.read_bytes() == original
            assert AgentLoader._parse_env(env)['API_KEY'] == 'SYNTHETIC93_EFFECTIVE'
            explicit = await client.put('/agents/Demo/env', json={'content': 'API_KEY=EXPLICIT93\nCODEX_MODEL=codex-acp/codex\n'})
            assert explicit.status_code == 200 and AgentLoader._parse_env(env)['API_KEY'] == 'EXPLICIT93'
            assert REDACTED_VALUE in (await client.get('/agents/Demo/env')).json()['content']
    finally:
        await manager.shutdown()
