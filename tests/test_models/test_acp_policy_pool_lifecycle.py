"""Document the finite policy-keyed pool lifecycle without starting a client."""

import asyncio
import subprocess

from soulacp import ACPConfig

from soulbot.models.acp_llm import ACPLlm
from soulbot.models.acp_tool_bridge import ACPToolBridge, normalize_acp_tool_specs


async def test_codex_stable_policy_reuses_changed_policy_partitions_and_explicit_close(
    monkeypatch, tmp_path
):
    def no_provider(*args, **kwargs):
        raise AssertionError("Policy-pool lifecycle test must not start a provider")

    monkeypatch.setattr(subprocess, "Popen", no_provider)
    for name in ("_pools", "_pool_loops", "_pool_descriptors", "_retiring_pools"):
        monkeypatch.setattr(ACPLlm, name, {})

    class Snapshot:
        config_source = "synthetic-policy-lifecycle"
        credential_source = "synthetic-no-credentials"

        def ref_for(self, provider, model):
            return "synthetic-fixed-config"

        def build_config(self, *, provider, model):
            return ACPConfig(
                provider=provider,
                model=model,
                cwd=str(tmp_path),
                inherit_parent_env=False,
                max_retries=0,
                enable_fallback=False,
                pool_keepalive_interval=1000,
            )

    bridge = ACPToolBridge()
    bridge._url = "http://127.0.0.1:1/mcp"
    specs = normalize_acp_tool_specs(
        [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]
    )

    def pool(policy):
        return ACPLlm._get_codex_host_pool(
            model="codex-acp/test-model",
            agent_name="synthetic-policy-lifecycle",
            specs=specs,
            system_prompt=policy,
            bridge=bridge,
            settings_snapshot=Snapshot(),
        )

    try:
        first = pool("SYNTHETIC_POLICY_ONE")
        assert pool("SYNTHETIC_POLICY_ONE") is first
        changed = pool("SYNTHETIC_POLICY_TWO")
        assert changed is not first
        await asyncio.sleep(0)
        assert len(ACPLlm._pools) == 2
        assert all(not value._entries for value in (first, changed))
        assert all(
            value._keepalive_task and not value._keepalive_task.done() for value in (first, changed)
        )
    finally:
        await ACPLlm.close_current_loop_pools()
    assert not ACPLlm._pools and not ACPLlm._retiring_pools
    assert all(
        value._keepalive_task is None or value._keepalive_task.done() for value in (first, changed)
    )
