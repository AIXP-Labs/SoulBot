"""alpha.62 B (04 series doc 135 §4 B): the host declares whether it has an Agent tool for node-mode sub-agent dispatch.

- agent.py (the template and the example agent: one SoulRun entry, docs/05SoulRun 80 C2) computes host_tools from the actual model:
  only Claude Code (claude-acp) has an Agent tool.
- it passes them to soulrun(host_tools=...), which hands them to the engine's prepare_execution_context; the engine records
  index.host.host_tools and runs declared-agent nodes inline at once (HOST_NO_AGENT_TOOL) when agent is False. The engine side is tested in the engine's
  tests/test_alpha62_subagent_alignment.py.
"""
from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

from tests import thin_entry
from tests.engine_root import engine_root

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "src/soulbot/templates/basic/agent.py"
PROVIDER_FLAGS = ("CODEX_CLI", "OPENCODE_CLI", "GEMINI_CLI", "OPENCLAW_CLI")


def _load_agent_template(monkeypatch, **env):
    for flag in PROVIDER_FLAGS:
        monkeypatch.delenv(flag, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    spec = importlib.util.spec_from_file_location(f"alpha62_agent_template_{'_'.join(sorted(env)) or 'claude'}", TEMPLATE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_claude_code_host_declares_the_agent_tool(monkeypatch):
    agent = _load_agent_template(monkeypatch)
    assert agent._resolve_model().startswith("claude-acp/")
    assert agent._host_tools() == {"agent": True}
    assert agent._host_tools("claude-acp/claude-opus-5") == {"agent": True}


def test_other_cli_hosts_declare_no_agent_tool(monkeypatch):
    """doc 135 §7 C4: decided from the model the turn runs on - the agent's .env flags are not process-wide at call time."""
    agent = _load_agent_template(monkeypatch, CODEX_CLI="true")
    assert agent.root_agent.model.startswith("codex-acp/") and agent._host_tools(agent.root_agent.model) == {"agent": False}
    for model in ("codex-acp/gpt-5.6-sol", "opencode-acp/opencode/claude-opus-5", "gemini-acp/gemini-3-flash-preview"):
        assert agent._host_tools(model) == {"agent": False}
    monkeypatch.setenv("CODEX_CLI", "false")
    assert agent._host_tools() == {"agent": True}   # without a model the env decides (fallback only)
    assert agent._host_tools(agent.root_agent.model) == {"agent": False}   # the imported agent's model still says Codex


def test_the_entry_passes_the_actual_host_tools_to_soulrun(monkeypatch):
    agent = _load_agent_template(monkeypatch, CODEX_CLI="true")
    calls = thin_entry.recording(agent)
    agent._router_instruction(thin_entry.context(model="codex-acp/gpt-5.6-sol"))
    assert calls[-1]["host_tools"] == {"agent": False} and calls[-1]["model"] == "codex-acp/gpt-5.6-sol"
    agent._router_instruction(thin_entry.context(model="claude-acp/claude-opus-5"))
    assert calls[-1]["host_tools"] == {"agent": True}
    from soulbot.engine_hooks import HOST_FENCES
    assert calls[-1]["host_fences"] == HOST_FENCES and calls[-1]["user_id"] == "u1"
    from tests.agent_entry_contract import assert_backend_entry_copies
    assert_backend_entry_copies(ROOT)
    # the engine accepts the declaration (alpha.62): read from its source, nothing of it is imported into this process
    tree = ast.parse((engine_root() / "python_tools" / "prepare_cache.py").read_text(encoding="utf-8"))
    prepare = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "prepare_execution_context")
    assert "host_tools" in {a.arg for a in prepare.args.args + prepare.args.kwonlyargs}
