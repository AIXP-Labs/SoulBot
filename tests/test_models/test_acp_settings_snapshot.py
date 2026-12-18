"""ACP configuration snapshots bind pools without exposing credentials."""
from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from soulbot.agents.llm_agent import LlmAgent
from soulbot.models.acp_llm import ACPLlm, ACPSettingsSnapshot
from soulbot.models.llm_request import LlmRequest
from soulbot.server.agent_loader import AgentLoader


def _capture() -> ACPSettingsSnapshot:
    return ACPSettingsSnapshot.capture(
        provider="claude",
        model="claude-acp/sonnet",
        extra_env=ACPLlm._build_extra_env(),
        config_source="test",
    )


@pytest.fixture
def fake_acp_client(monkeypatch):
    class Pool:
        def __init__(self, config, factory):
            self.client = factory(config)

        def start_keepalive(self):
            pass

    monkeypatch.setattr("soulbot.models.acp_llm.ACPConnectionPool", Pool)
    for name in ("_pools", "_pool_loops", "_pool_descriptors", "_retiring_pools"):
        monkeypatch.setattr(ACPLlm, name, {})

    def client_for(snapshot=None):
        return ACPLlm._get_pool_for(
            "claude",
            "claude-acp/sonnet",
            client_factory=lambda config: SimpleNamespace(config=config),
            settings_snapshot=snapshot,
        ).client

    return client_for


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, False), ("", False), ("true", True), ("false", False), (" YES ", True)],
)
def test_auto_approve_default_and_explicit_values_reach_fake_connector(
    monkeypatch, fake_acp_client, value, expected,
):
    monkeypatch.setenv("AUTO_APPROVE_PERMISSIONS", "true")
    if value is None:
        monkeypatch.delenv("ACP_AUTO_APPROVE", raising=False)
    else:
        monkeypatch.setenv("ACP_AUTO_APPROVE", value)

    assert fake_acp_client().config.auto_approve_permissions is expected


@pytest.mark.parametrize("value", ["sometimes", " "])
def test_auto_approve_rejects_invalid_values(monkeypatch, value):
    monkeypatch.setenv("ACP_AUTO_APPROVE", value)
    with pytest.raises(ValueError, match="ACP_AUTO_APPROVE must be one of"):
        _capture()


def test_auto_approve_preserves_agent_overlay_on_reload(tmp_path, monkeypatch, fake_acp_client):
    monkeypatch.setenv("ACP_AUTO_APPROVE", "false")
    (tmp_path / ".env").write_text("ACP_AUTO_APPROVE=true\n", encoding="utf-8")
    for name in ("inherited_agent", "own_agent"):
        directory = tmp_path / name
        directory.mkdir()
        (directory / "agent.py").write_text(
            "from soulbot.agents import LlmAgent\n"
            f"root_agent = LlmAgent(name={name!r}, model='claude-acp/sonnet')\n",
            encoding="utf-8",
        )

    own_env = tmp_path / "own_agent" / ".env"
    own_env.write_text("ACP_AUTO_APPROVE=false\n", encoding="utf-8")
    loader = AgentLoader(tmp_path)
    inherited = loader.load_agent("inherited_agent")
    own = loader.load_agent("own_agent")
    inherited_snapshot = inherited._runtime_model_settings
    own_snapshot = own._runtime_model_settings
    assert fake_acp_client(inherited_snapshot).config.auto_approve_permissions is True
    assert fake_acp_client(own_snapshot).config.auto_approve_permissions is False

    own_env.write_text("ACP_AUTO_APPROVE=\n", encoding="utf-8")
    reload = loader.begin_reload("own_agent")
    replacement = reload.load()
    reload.commit()

    replacement_config = fake_acp_client(replacement._runtime_model_settings).config
    assert replacement_config.auto_approve_permissions is False
    assert fake_acp_client(inherited_snapshot).config.auto_approve_permissions is True
    assert fake_acp_client(own_snapshot).config.auto_approve_permissions is False
    assert os.environ["ACP_AUTO_APPROVE"] == "false"


def test_snapshot_is_stable_after_environment_changes(monkeypatch):
    secret = "sk-ant-test-secret-value"
    monkeypatch.setenv("ACP_TIMEOUT_PROMPT", "17")
    monkeypatch.setenv("ANTHROPIC_API_KEY", secret)
    first = _capture()

    monkeypatch.setenv("ACP_TIMEOUT_PROMPT", "29")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-replacement-secret")
    second = _capture()

    assert first.build_config().timeout_prompt == 17
    assert second.build_config().timeout_prompt == 29
    assert first.config_ref != second.config_ref
    assert first.credential_ref != second.credential_ref
    assert secret not in repr(first)
    assert secret not in str(first)


def test_snapshot_freezes_launch_credentials_and_safe_serialization(monkeypatch):
    secret = "sk-ant-snapshot-secret"
    replacement = "sk-ant-later-secret"
    monkeypatch.setenv("ANTHROPIC_API_KEY", secret)
    snapshot = _capture()

    monkeypatch.setenv("ANTHROPIC_API_KEY", replacement)
    config = snapshot.build_config()

    assert config.extra_env["ANTHROPIC_API_KEY"] == secret
    assert replacement not in config.extra_env.values()
    serialized = json.dumps(snapshot.model_dump(mode="json"), sort_keys=True)
    assert secret not in serialized
    assert replacement not in serialized
    assert "extra_env_items" not in serialized
    assert "mcp_servers_json" not in serialized
    with pytest.raises(ValidationError, match="frozen"):
        snapshot.timeout_prompt = 99


def test_snapshot_does_not_inherit_api_key_added_after_capture(monkeypatch):
    for name in (
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "OPENAI_API_KEY",
        "OPENCODE_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    snapshot = _capture()

    monkeypatch.setenv("OPENAI_API_KEY", "late-secret")

    assert snapshot.build_config().extra_env["OPENAI_API_KEY"] == ""


def test_adapter_and_agent_capture_configuration_at_construction(monkeypatch):
    monkeypatch.setenv("ACP_TIMEOUT_PROMPT", "31")
    adapter = ACPLlm(model="claude-acp/sonnet")
    agent = LlmAgent(name="agent", model="claude-acp/sonnet")

    monkeypatch.setenv("ACP_TIMEOUT_PROMPT", "47")

    assert adapter._get_config().timeout_prompt == 31
    assert agent._runtime_model_settings.build_config().timeout_prompt == 31

    request = LlmRequest(model=agent.model)
    request._runtime_model_settings = agent._runtime_model_settings
    assert adapter._settings_for_request(request) is agent._runtime_model_settings


def test_show_thoughts_is_per_agent_disclosure_policy_not_base_pool_identity(monkeypatch):
    monkeypatch.setenv("SHOW_THOUGHTS", "false")
    hidden = _capture()
    monkeypatch.setenv("SHOW_THOUGHTS", "true")
    visible = _capture()

    assert hidden.show_thoughts is False
    assert visible.show_thoughts is True
    assert hidden.config_ref == visible.config_ref
    assert hidden.build_config() == visible.build_config()


def test_show_thoughts_defaults_to_enabled_when_unset(monkeypatch):
    monkeypatch.delenv("SHOW_THOUGHTS", raising=False)

    assert _capture().show_thoughts is True


def test_show_thoughts_rejects_invalid_boolean(monkeypatch):
    monkeypatch.setenv("SHOW_THOUGHTS", "sometimes")

    with pytest.raises(ValueError, match="SHOW_THOUGHTS must be one of"):
        _capture()


def test_documented_provider_controls_are_frozen_per_agent(monkeypatch):
    controls = {
        "CLAUDE_CODE_EFFORT_LEVEL": "max",
        "MAX_THINKING_TOKENS": "4096",
        "CODEX_REASONING_EFFORT": "xhigh",
        "CODEX_SANDBOX_MODE": "workspace-write",
        "CODEX_APPROVAL_POLICY": "never",
        "CODEX_NETWORK_ACCESS": "true",
    }
    for key, value in controls.items():
        monkeypatch.setenv(key, value)
    snapshot = _capture()
    for key in controls:
        monkeypatch.delenv(key)

    config = snapshot.build_config()
    assert {key: config.extra_env[key] for key in controls} == controls


def test_pool_identity_includes_snapshot_and_diagnostics_are_safe(
    monkeypatch,
):
    created = []

    class Pool:
        def __init__(self, config, factory):
            self._config = config
            self.factory = factory
            self.keepalive_started = False
            created.append(self)

        def start_keepalive(self):
            self.keepalive_started = True

        def get_stats(self):
            return {"active": 0, "created_total": 0, "policy": {}}

    monkeypatch.setattr("soulbot.models.acp_llm.ACPConnectionPool", Pool)
    monkeypatch.setattr(
        "soulbot.models.acp_llm.resolve_client_class",
        lambda provider: object,
    )
    monkeypatch.setattr(ACPLlm, "_pools", {})
    monkeypatch.setattr(ACPLlm, "_pool_loops", {})
    monkeypatch.setattr(ACPLlm, "_pool_descriptors", {})

    monkeypatch.setenv("ACP_TIMEOUT_PROMPT", "11")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "first-private-credential")
    first_snapshot = _capture()
    first = ACPLlm._get_pool_for(
        "claude",
        "claude-acp/sonnet",
        settings_snapshot=first_snapshot,
    )
    same = ACPLlm._get_pool_for(
        "claude",
        "claude-acp/sonnet",
        settings_snapshot=first_snapshot,
    )

    monkeypatch.setenv("ANTHROPIC_API_KEY", "second-private-credential")
    second_snapshot = _capture()
    second = ACPLlm._get_pool_for(
        "claude",
        "claude-acp/sonnet",
        settings_snapshot=second_snapshot,
    )

    assert first is same
    assert first is not second
    assert len(created) == 2
    assert all(pool.keepalive_started for pool in created)

    diagnostics = ACPLlm.get_pool_diagnostics()
    assert {item["config_ref"] for item in diagnostics} == {
        first_snapshot.ref_for("claude", "claude-acp/sonnet"),
        second_snapshot.ref_for("claude", "claude-acp/sonnet"),
    }
    assert {item["config_source"] for item in diagnostics} == {"test"}
    assert {item["auth_source"] for item in diagnostics} == {"environment"}
    blob = repr(diagnostics)
    assert "first-private-credential" not in blob
    assert "second-private-credential" not in blob
