"""Launcher discovery follows public SoulACP provider discovery without models."""
from __future__ import annotations

import pytest
import soulacp
import soulacp.binary
import start


@pytest.mark.parametrize("alias", ["claude-agent-acp", "claude-code-acp"])
def test_claude_supported_alias_is_discovered_by_actual_sdk_rule(monkeypatch, alias):
    monkeypatch.setattr(soulacp.binary, "find_binary_in_environment",
                        lambda names, environment=None: "/synthetic/" + alias if alias in names else None)
    assert start._check_llm_tools() == ["Claude ACP"]


def test_launcher_delegates_claude_discovery_to_the_public_connector(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(soulacp.binary, "find_binary_in_environment", lambda names, environment=None: None)

    def find_claude():
        calls.append("connector-owned")
        return "/synthetic/claude-code-acp"

    monkeypatch.setattr(soulacp, "find_claude_binary", find_claude)
    assert start._check_llm_tools() == ["Claude ACP"]
    assert calls == ["connector-owned"]
    assert "claude-code-acp" in capsys.readouterr().out


def test_global_codex_does_not_replace_missing_codex_acp(monkeypatch):
    monkeypatch.setattr(soulacp.binary, "find_binary_in_environment",
                        lambda names, environment=None: "/synthetic/codex" if "codex" in names else None)
    assert start._check_llm_tools() == []


def test_other_connector_providers_keep_their_native_discovery(monkeypatch):
    monkeypatch.setattr(soulacp.binary, "find_binary_in_environment",
                        lambda names, environment=None: "/synthetic/" + names[0]
                        if any(name in names for name in ("codex-acp", "gemini", "opencode")) else None)
    assert start._check_llm_tools() == ["Codex ACP", "OpenCode", "Gemini CLI"]
