"""Public defaults do not imply controls that the Host never consumes."""
from pathlib import Path

from dotenv import dotenv_values

from soulbot.templates import scaffold_agent


def test_scaffold_and_example_omit_ineffective_authorization_and_cache_flags(tmp_path):
    example = Path(__file__).resolve().parents[2] / 'examples/simple/Soul_Agent/.env.example'
    generated = scaffold_agent('EnvDefaultsProbe', 'basic', tmp_path)
    expected = dotenv_values(example)
    assert dotenv_values(generated / '.env') == expected
    assert dotenv_values(generated / '.env.example') == expected
    for name in ('OPENCODE_AGENT_MODE', 'OPENCODE_MODEL_OVERRIDE', 'CACHE_NUM'):
        assert name not in expected
    assert expected['OPENCODE_MODEL'].startswith('opencode-acp/')
    assert expected['ACP_ENABLE_FALLBACK'] == 'false'
    assert expected['ACP_AUTO_APPROVE'] == 'false'
    assert expected['TELEGRAM_ALLOW_ALL_USERS'] == 'false'
