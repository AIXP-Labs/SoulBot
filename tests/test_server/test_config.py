"""Tests for process-level configuration loading."""

from __future__ import annotations

import os

import pytest

from soulbot.server.config import load_dotenv


def test_load_dotenv_rejects_symbolic_link_before_loading(tmp_path, monkeypatch):
    target = tmp_path / "outside.env"
    target.write_text("SOULBOT_SYMLINK_SECRET=must-not-load\n", encoding="utf-8")
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    try:
        (config_dir / ".env").symlink_to(target)
    except OSError:
        pytest.skip("symbolic-link creation is unavailable")
    monkeypatch.delenv("SOULBOT_SYMLINK_SECRET", raising=False)

    with pytest.raises(ValueError, match="Symbolic-link .env"):
        load_dotenv(config_dir)

    assert "SOULBOT_SYMLINK_SECRET" not in os.environ
