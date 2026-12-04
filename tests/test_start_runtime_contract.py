"""The launcher checks the connector entry points and default persistence."""
import shutil
import pytest

import start
import soulacp.binary


@pytest.mark.parametrize('missing', ['aiosqlite', 'soulrun'])
def test_default_launcher_rejects_missing_declared_execution_dependencies(monkeypatch, missing):
    original = start.importlib.util.find_spec
    monkeypatch.setattr(start.importlib.util, 'find_spec',
                        lambda name: None if name == missing else original(name))
    assert start._runtime_dependency_issue() is not None


def test_global_codex_without_the_acp_adapter_does_not_pass(monkeypatch):
    monkeypatch.setattr(shutil, 'which',
                        lambda name: '/synthetic/codex' if name == 'codex' else None)
    monkeypatch.setattr(soulacp.binary, 'find_binary_in_environment', lambda names, env=None: None)
    assert start._check_llm_tools() == []


@pytest.mark.parametrize(('command', 'display'), [
    ('codex-acp', 'Codex ACP'), ('claude-agent-acp', 'Claude ACP'),
    ('opencode', 'OpenCode'), ('gemini', 'Gemini CLI'),
])
def test_actual_connector_entry_point_is_sufficient(monkeypatch, command, display):
    monkeypatch.setattr(shutil, 'which', lambda name: None)
    monkeypatch.setattr(soulacp.binary, 'find_binary_in_environment',
                        lambda names, env=None: '/synthetic/adapter' if command in names else None)
    assert start._check_llm_tools() == [display]


def test_launcher_repair_includes_its_default_sqlite_backend(monkeypatch, tmp_path):
    commands = []
    monkeypatch.setattr(start, '_resolve_soulbot_dir', lambda: tmp_path)
    monkeypatch.setattr(start, '_runtime_dependency_issue', lambda: None)
    monkeypatch.setattr('builtins.input', lambda prompt: '')
    monkeypatch.setattr(start.subprocess, 'call',
                        lambda command, **kwargs: commands.append(command) or 0)
    assert start._check_and_install()
    assert commands[0][-1] == '.[sqlite]'


def test_missing_connector_discovery_fails_closed(monkeypatch):
    def broken(names, env=None):
        raise RuntimeError('synthetic finder failure')
    monkeypatch.setattr(soulacp.binary, 'find_binary_in_environment', broken)
    assert start._check_llm_tools() == []
