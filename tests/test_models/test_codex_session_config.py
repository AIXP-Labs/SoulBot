"""Configured Codex effort must reach new and restored ACP sessions."""

from __future__ import annotations

import copy

import pytest
from soulacp import ACPProtocolError

from soulbot.models import acp_llm as acp_module
from soulbot.models.acp_llm import ACPLlm, ACPSettingsSnapshot


class FakeCodexClient:
    def __init__(self, config):
        self.config = config
        self.session_id = None
        self.session_config_options = []
        self.submissions = []
        self.available_efforts = ["low", "medium", "high", "xhigh", "max", "ultra"]
        self.rejected = False
        self.ignore_submission = False
        self.resume_succeeded = True

    def _configured_model_id(self):
        model_id = self.config.model.split("/", 1)[-1]
        return "" if model_id == "default" else model_id

    def _child_env_value(self, key, default=None):
        return self.config.extra_env.get(key, default)

    def _options(self):
        return [
            {
                "id": "reasoning_effort",
                "category": "thought_level",
                "type": "select",
                "currentValue": "ultra",
                "options": [{"value": effort, "name": effort} for effort in self.available_efforts],
            },
            {
                "id": "model",
                "type": "select",
                "currentValue": "gpt-6-sol",
                "options": [
                    {"value": value, "name": value} for value in ("gpt-6-sol", "gpt-6.1-sol")
                ],
            },
            {
                "id": "mode",
                "type": "select",
                "currentValue": "agent",
                "options": [
                    {"value": value, "name": value} for value in ("agent", "agent-full-access")
                ],
            },
        ]

    async def _initialize(self):
        self.session_id = "new-session"
        self.session_config_options = self._options()

    async def resume(self, session_id):
        if self.resume_succeeded:
            self.session_id = session_id
            self.session_config_options = self._options()
        return self.resume_succeeded

    async def set_config_option(self, config_id, value):
        self.submissions.append((self.session_id, config_id, value))
        if self.rejected:
            raise ACPProtocolError("Provider refused the config request")
        if not self.ignore_submission:
            option = next(item for item in self.session_config_options if item["id"] == config_id)
            option["currentValue"] = value
        return copy.deepcopy(self.session_config_options)


@pytest.fixture
def make_client(monkeypatch):
    class Pool:
        def __init__(self, config, factory):
            self.config = config
            self.factory = factory

        def start_keepalive(self):
            pass

    monkeypatch.setattr(acp_module, "ACPConnectionPool", Pool)
    monkeypatch.setattr(acp_module, "resolve_client_class", lambda provider: FakeCodexClient)
    monkeypatch.setattr(ACPLlm, "_pools", {})
    monkeypatch.setattr(ACPLlm, "_pool_loops", {})
    monkeypatch.setattr(ACPLlm, "_pool_descriptors", {})

    def create(env=None, args=None, provider="codex", client_factory=None):
        model = f"{provider}-acp/gpt-6-sol"
        snapshot = ACPSettingsSnapshot.capture(
            provider=provider,
            model=model,
            extra_env=dict(env or {}),
            config_source="test",
        )
        if args:
            snapshot = snapshot.model_copy(update={"extra_args": tuple(args)})
        pool = ACPLlm._get_pool_for(
            provider, model, settings_snapshot=snapshot, client_factory=client_factory
        )
        return pool.factory(pool.config)

    return create


@pytest.mark.asyncio
@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max", "ultra"])
async def test_new_session_applies_explicit_effort(make_client, effort):
    client = make_client({"CODEX_REASONING_EFFORT": f" {effort} "})
    await client._initialize()
    assert client.session_config_options[0]["currentValue"] == effort
    if effort != "ultra":
        assert client.submissions == [("new-session", "reasoning_effort", effort)]


@pytest.mark.asyncio
async def test_resume_reapplies_effort_to_restored_session(make_client):
    client = make_client({"CODEX_REASONING_EFFORT": "xhigh"})
    await client._initialize()
    assert await client.resume("restored-session") is True
    assert client.submissions[-1] == ("restored-session", "reasoning_effort", "xhigh")
    assert client.session_config_options[0]["currentValue"] == "xhigh"


@pytest.mark.asyncio
async def test_missing_resume_does_not_submit_config(make_client):
    client = make_client({"CODEX_REASONING_EFFORT": "xhigh"})
    client.resume_succeeded = False
    assert await client.resume("missing-session") is False
    assert client.submissions == []


@pytest.mark.asyncio
async def test_unset_effort_preserves_provider_default(make_client):
    client = make_client()
    await client._initialize()
    assert client.session_config_options[0]["currentValue"] == "ultra"
    assert client.submissions == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "args",
    [
        ["-c", 'model_reasoning_effort="high"'],
        ["--config", 'model_reasoning_effort="high"'],
        ['--config=model_reasoning_effort="high"'],
    ],
)
async def test_explicit_config_argument_overrides_env(make_client, args):
    client = make_client({"CODEX_REASONING_EFFORT": "xhigh"}, args=args)
    await client._initialize()
    assert client.session_config_options[0]["currentValue"] == "high"


@pytest.mark.asyncio
async def test_unsupported_effort_is_not_silently_ignored(make_client):
    client = make_client({"CODEX_REASONING_EFFORT": "xhigh"})
    client.available_efforts = ["low", "medium"]
    with pytest.raises(ACPProtocolError, match="reasoning effort"):
        await client._initialize()


@pytest.mark.asyncio
async def test_provider_rejection_remains_a_failure(make_client):
    client = make_client({"CODEX_REASONING_EFFORT": "xhigh"})
    client.rejected = True
    with pytest.raises(ACPProtocolError, match="refused"):
        await client._initialize()


@pytest.mark.asyncio
async def test_provider_must_confirm_requested_value(make_client):
    client = make_client({"CODEX_REASONING_EFFORT": "xhigh"})
    client.ignore_submission = True
    with pytest.raises(ACPProtocolError, match="confirm"):
        await client._initialize()


@pytest.mark.asyncio
async def test_missing_config_option_is_not_silent_fallback(make_client):
    client = make_client({"CODEX_REASONING_EFFORT": "xhigh"})
    original_options = client._options
    client._options = lambda: original_options()[1:]
    with pytest.raises(ACPProtocolError, match="reasoning effort"):
        await client._initialize()


@pytest.mark.asyncio
async def test_other_providers_are_not_reconfigured(make_client):
    client = make_client({"CODEX_REASONING_EFFORT": "xhigh"}, provider="claude")
    await client._initialize()
    assert client.submissions == []


@pytest.mark.asyncio
async def test_permission_flags_do_not_select_full_access(make_client, caplog):
    client = make_client(
        {
            "CODEX_REASONING_EFFORT": "xhigh",
            "CODEX_SANDBOX_MODE": "workspace-write",
            "CODEX_APPROVAL_POLICY": "never",
            "CODEX_NETWORK_ACCESS": "true",
        }
    )
    with pytest.raises(ACPProtocolError, match="CODEX_PERMISSION_SETTINGS_UNSUPPORTED"):
        await client._initialize()
    assert client.submissions == []  # Unsupported permissions refuse all session changes.
    assert "CODEX_ACP_PERMISSION_SETTINGS_NOT_APPLIED" in caplog.text


@pytest.mark.asyncio
async def test_grouped_effort_options_use_protocol_parser(make_client):
    client = make_client({"CODEX_REASONING_EFFORT": "xhigh"})
    original_options = client._options

    def grouped():
        options = original_options()
        options[0]["options"] = [
            {
                "group": "supported",
                "name": "Supported efforts",
                "options": options[0]["options"],
            }
        ]
        return options

    client._options = grouped
    await client._initialize()
    assert client.session_config_options[0]["currentValue"] == "xhigh"


@pytest.mark.asyncio
async def test_parent_env_change_does_not_replace_captured_value(make_client, monkeypatch):
    client = make_client({"CODEX_REASONING_EFFORT": "xhigh"})
    monkeypatch.setenv("CODEX_REASONING_EFFORT", "low")
    await client._initialize()
    assert await client.resume("restored-session") is True
    assert all(value == "xhigh" for _, _, value in client.submissions)


@pytest.mark.asyncio
async def test_last_cli_override_wins_and_accepts_bare_value(make_client):
    client = make_client(
        args=[
            "-c",
            'model_reasoning_effort="low"',
            "--config=model_reasoning_effort=xhigh",
        ]
    )
    await client._initialize()
    assert client.session_config_options[0]["currentValue"] == "xhigh"


@pytest.mark.asyncio
@pytest.mark.parametrize("override", ['""', "false", "123", '"typo"'])
async def test_invalid_override_cannot_silently_fall_back(make_client, override):
    client = make_client(args=["-c", f"model_reasoning_effort={override}"])
    with pytest.raises(ACPProtocolError, match="reasoning effort"):
        await client._initialize()


@pytest.mark.asyncio
async def test_unrelated_argument_containing_key_does_not_override(make_client):
    client = make_client(args=["-c", 'note="model_reasoning_effort"'])
    await client._initialize()
    assert client.submissions == []


@pytest.mark.asyncio
async def test_custom_client_factory_is_not_wrapped(make_client):
    client = make_client({"CODEX_REASONING_EFFORT": "xhigh"}, client_factory=FakeCodexClient)
    assert type(client) is FakeCodexClient
    await client._initialize()
    assert client.submissions == []


@pytest.mark.asyncio
async def test_resume_reselects_model_before_effort(make_client):
    client = make_client({"CODEX_REASONING_EFFORT": "xhigh"})
    original_resume = client.resume
    base_resume = FakeCodexClient.resume

    async def load_provider_default(session_id):
        restored = await base_resume(client, session_id)
        client.session_config_options[1]["currentValue"] = "gpt-6.1-sol"
        return restored

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(FakeCodexClient, "resume", lambda self, sid: load_provider_default(sid))
        assert await original_resume("restored-session") is True
    assert client.submissions == [
        ("restored-session", "model", "gpt-6-sol"),
        ("restored-session", "reasoning_effort", "xhigh"),
    ]


@pytest.mark.asyncio
async def test_unavailable_requested_model_cannot_silently_change(make_client):
    client = make_client()
    client.config.model = "codex-acp/unavailable-model"
    with pytest.raises(ACPProtocolError, match="model"):
        await client._initialize()


@pytest.mark.asyncio
async def test_model_change_requires_provider_confirmation(make_client):
    client = make_client()
    original_options = client._options

    def provider_default():
        options = original_options()
        options[1]["currentValue"] = "gpt-6.1-sol"
        return options

    client._options = provider_default
    client.ignore_submission = True
    with pytest.raises(ACPProtocolError, match="confirm.*model"):
        await client._initialize()


FULL_ACCESS = {
    "CODEX_SANDBOX_MODE": "danger-full-access",
    "CODEX_APPROVAL_POLICY": "never",
    "CODEX_NETWORK_ACCESS": "true",
}


@pytest.mark.asyncio
async def test_permission_configuration_rejects_read_only_without_silent_full_access(make_client):
    client = make_client({"CODEX_SANDBOX_MODE": "read-only", "CODEX_APPROVAL_POLICY": "never",
                          "CODEX_NETWORK_ACCESS": "false"})
    options = client._options

    def full_default():
        rows = options()
        rows[2]["currentValue"] = "agent-full-access"
        return rows

    client._options = full_default
    with pytest.raises(ACPProtocolError, match="CODEX_PERMISSION_SETTINGS_UNSUPPORTED"):
        await client._initialize()
    assert client.submissions == []
    assert client.session_config_options[2]["currentValue"] == "agent-full-access"
    assert client.codex_permission_status["state"] == "unsupported"


@pytest.mark.asyncio
async def test_permission_configuration_is_checked_before_other_session_changes(make_client):
    client = make_client({"CODEX_REASONING_EFFORT": "xhigh", "CODEX_SANDBOX_MODE": "read-only"})
    with pytest.raises(ACPProtocolError, match="CODEX_PERMISSION_SETTINGS_UNSUPPORTED"):
        await client._initialize()
    assert client.submissions == []


@pytest.mark.asyncio
async def test_permission_configuration_default_is_not_claimed_as_applied_sandbox(make_client):
    client = make_client()
    await client._initialize()
    assert client.codex_permission_status == {
        "state": "provider_default", "requested": {}, "confirmed_preset": None,
        "os_enforcement_verified": False,
    }


@pytest.mark.asyncio
async def test_permission_configuration_confirmed_status_is_defensive_copy(make_client):
    client = make_client(FULL_ACCESS)
    await client._initialize()
    status = client.codex_permission_status
    assert status["state"] == "confirmed"
    assert status["confirmed_preset"] == "agent-full-access"
    assert status["os_enforcement_verified"] is False
    status["requested"]["CODEX_SANDBOX_MODE"] = "read-only"
    assert client.codex_permission_status["requested"]["CODEX_SANDBOX_MODE"] == "danger-full-access"


@pytest.mark.asyncio
async def test_permission_configuration_unconfirmed_is_explicit(make_client):
    client = make_client(FULL_ACCESS)
    client.ignore_submission = True
    with pytest.raises(ACPProtocolError, match="CODEX_PERMISSION_UNCONFIRMED"):
        await client._initialize()
    assert client.codex_permission_status["state"] == "unconfirmed"
    assert client.codex_permission_status["confirmed_preset"] is None


@pytest.mark.parametrize("state", ["unsupported", "unconfirmed"])
def test_permission_configuration_refusal_is_pre_prompt_and_never_falls_back(state):
    from soulbot.models.codex_config import CodexPermissionConfigError

    error = CodexPermissionConfigError(state)
    outcome = acp_module._structured_acp_failure(
        error, provider="codex", model="codex-acp/gpt-6.1-sol", prompt_started=False,
    )
    assert outcome is not None
    code, message, details, fallback = outcome
    assert code == error.public_code
    assert "no prompt was sent" in message
    assert details["error_class"] == "permission_configuration"
    assert details["permission_state"] == state
    assert details["request_may_have_started"] is False
    assert fallback is False


@pytest.mark.asyncio
async def test_explicit_full_access_is_applied_and_confirmed(make_client, caplog):
    client = make_client(FULL_ACCESS)
    await client._initialize()
    assert client.submissions == [("new-session", "mode", "agent-full-access")]
    assert client.session_config_options[2]["currentValue"] == "agent-full-access"
    assert "CODEX_ACP_PERMISSION_SETTINGS_NOT_APPLIED" not in caplog.text


@pytest.mark.asyncio
async def test_full_access_is_reapplied_on_resume(make_client):
    client = make_client(FULL_ACCESS)
    await client._initialize()
    assert await client.resume("restored-session")
    assert client.submissions[-1] == ("restored-session", "mode", "agent-full-access")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changed",
    [
        {"CODEX_SANDBOX_MODE": "workspace-write"},
        {"CODEX_APPROVAL_POLICY": "on-request"},
        {"CODEX_NETWORK_ACCESS": "false"},
    ],
)
async def test_partial_or_restricted_permissions_do_not_expand(make_client, changed, caplog):
    client = make_client({**FULL_ACCESS, **changed})
    with pytest.raises(ACPProtocolError, match="CODEX_PERMISSION_SETTINGS_UNSUPPORTED"):
        await client._initialize()
    assert client.submissions == []
    assert "CODEX_ACP_PERMISSION_SETTINGS_NOT_APPLIED" in caplog.text


@pytest.mark.asyncio
async def test_full_access_requires_advertised_mode(make_client):
    client = make_client(FULL_ACCESS)
    original_options = client._options
    client._options = lambda: original_options()[:2]
    with pytest.raises(ACPProtocolError, match="permission mode"):
        await client._initialize()


@pytest.mark.asyncio
async def test_full_access_requires_confirmation(make_client):
    client = make_client(FULL_ACCESS)
    client.ignore_submission = True
    with pytest.raises(ACPProtocolError, match="confirm.*permission mode"):
        await client._initialize()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "override",
    [
        'sandbox_mode="workspace-write"',
        'approval_policy="on-request"',
        "sandbox_workspace_write.network_access=false",
    ],
)
async def test_explicit_permission_restriction_overrides_full_access_env(make_client, override):
    client = make_client(FULL_ACCESS, args=["-c", override])
    with pytest.raises(ACPProtocolError, match="CODEX_PERMISSION_SETTINGS_UNSUPPORTED"):
        await client._initialize()
    assert client.submissions == []


@pytest.mark.asyncio
async def test_explicit_permission_arguments_can_select_full_access(make_client):
    client = make_client(
        args=[
            "-c",
            'sandbox_mode="danger-full-access"',
            "--config=approval_policy=never",
            "--config",
            "sandbox_workspace_write.network_access=true",
        ]
    )
    await client._initialize()
    assert client.session_config_options[2]["currentValue"] == "agent-full-access"
