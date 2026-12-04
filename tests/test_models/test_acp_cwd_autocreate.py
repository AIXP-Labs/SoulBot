"""ACP_CWD is created automatically; a missing working directory is never an ACP error.

2026-09-16 21:10 production incident: ``data/`` had been cleaned, ``ACP_CWD`` still named
``data/acp_cwd``, and on Windows every CLI spawn failed at once with ``NotADirectoryError``
(WinError 267) - three host restarts, three failed turns, zero model tokens. The directory
holds no state, so the host recreates it at capture time and again for every config it
builds; an unusable path (a file at that name) is a warning naming the setting, never an
exception, and the configured value is left unchanged so the failure stays visible.
"""
from __future__ import annotations

import logging

from soulbot.models.acp_llm import ACPLlm, ACPSettingsSnapshot


def _capture() -> ACPSettingsSnapshot:
    return ACPSettingsSnapshot.capture(
        provider="claude",
        model="claude-acp/sonnet",
        extra_env=ACPLlm._build_extra_env(),
        config_source="test",
    )


def test_missing_acp_cwd_is_created_at_capture(monkeypatch, tmp_path):
    target = tmp_path / "data" / "acp_cwd"
    monkeypatch.setenv("ACP_CWD", str(target))
    assert not target.exists()

    snapshot = _capture()

    assert target.is_dir()
    assert snapshot.cwd == str(target)
    assert snapshot.build_config().cwd == str(target)


def test_acp_cwd_removed_after_capture_is_recreated_by_build_config(monkeypatch, tmp_path):
    target = tmp_path / "acp_cwd"
    monkeypatch.setenv("ACP_CWD", str(target))
    snapshot = _capture()
    assert target.is_dir()

    target.rmdir()
    assert not target.exists()

    config = snapshot.build_config()

    assert target.is_dir()
    assert config.cwd == str(target)


def test_unusable_acp_cwd_warns_and_keeps_the_setting(monkeypatch, tmp_path, caplog):
    blocker = tmp_path / "acp_cwd"
    blocker.write_text("not a directory", encoding="utf-8")
    monkeypatch.setenv("ACP_CWD", str(blocker))

    with caplog.at_level(logging.WARNING, logger="soulbot.models.acp_llm"):
        snapshot = _capture()
        config = snapshot.build_config()

    assert blocker.is_file()
    assert config.cwd == str(blocker)
    warnings = [r for r in caplog.records if "ACP_CWD" in r.getMessage()]
    assert warnings, "an unusable ACP_CWD must be reported by name"
    assert all(str(blocker) not in r.getMessage() for r in warnings)


def test_unset_acp_cwd_leaves_the_default_alone(monkeypatch):
    monkeypatch.delenv("ACP_CWD", raising=False)

    snapshot = _capture()

    assert snapshot.cwd
    assert snapshot.build_config().cwd == snapshot.cwd
