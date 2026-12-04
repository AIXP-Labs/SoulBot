"""Validation tests for CLI options that must fail before server startup."""

import pytest
from click.testing import CliRunner

from soulbot.cli import main


@pytest.mark.parametrize("command", ["web", "api-server"])
@pytest.mark.parametrize("port", ["0", "65536"])
def test_server_commands_reject_invalid_ports(command, port, tmp_path):
    result = CliRunner().invoke(
        main,
        [command, "--agents-dir", str(tmp_path), "--port", port],
    )

    assert result.exit_code == 2
    assert "65535" in result.output
