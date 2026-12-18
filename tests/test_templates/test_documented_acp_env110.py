"""Public/generated configuration must control the installed connector's flags."""
from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

from dotenv import dotenv_values
import pytest
from soulacp import ACPConfig

from soulbot.templates import scaffold_agent

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('source', ['scaffold', 'public_example'])
@pytest.mark.parametrize(('key', 'attribute', 'value', 'expected'), [
    ('ACP_AUTO_APPROVE', 'auto_approve_permissions', 'false', False),
    ('ACP_AUTO_APPROVE', 'auto_approve_permissions', 'true', True),
    ('ACP_ENABLE_FALLBACK', 'enable_fallback', 'true', True),
])
def test_documented_connector_flags_reach_the_actual_sdk(tmp_path, source, key, attribute, value, expected):
    if source == 'scaffold':
        folder = scaffold_agent('DocumentedConfig', 'basic', tmp_path)
        path = folder / '.env'
    else:
        path = ROOT / 'examples/simple/Soul_Agent/.env.example'
    values = dotenv_values(path, interpolate=False)
    assert key in values, 'The documented flag must use the connector environment name'
    assert not {'AUTO_APPROVE_PERMISSIONS', 'ENABLE_FALLBACK'}.intersection(values)
    values[key] = value
    clean = {name: item for name, item in values.items() if item is not None}
    # No production environment, Provider launch, login data or model request.
    # Clearing the native Windows environment loses empty variables used by Git.
    with patch.object(os, 'environ', clean):
        config = ACPConfig.from_env()
    assert getattr(config, attribute) is expected
