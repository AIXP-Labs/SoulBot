"""Prompt model metadata must follow the request, not late-bound process env."""

import asyncio
import json
import os
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from soulbot.agents import InvocationContext, RunConfig
from soulbot.server.agent_loader import AgentLoader
from soulbot.sessions import Session


ROOT = Path(__file__).resolve().parents[2]
AGENT_SOURCES = (
    ROOT / "examples/simple/Soul_Agent/agent.py",
    ROOT / "src/soulbot/templates/basic/agent.py",
)
PROVIDERS = (
    ("CODEX", "codex-acp/gpt-5.6-luna"),
    ("CLAUDE", "claude-acp/opus"),
    ("GEMINI", "gemini-acp/gemini-3-flash-preview"),
    ("OPENCODE", "opencode-acp/opencode/claude-opus-5"),
)


@pytest.fixture
def load_isolated_agent(tmp_path, monkeypatch):
    calls = []

    def prepare(user_message, **kwargs):
        calls.append(kwargs)
        return {
            "turn_id": "test-turn",
            "cache_dir": str(tmp_path / "unused-cache"),
            "cache_name": "test-cache",
            "trace_id": "test-trace",
            "user_language": "en",
            "entry_mode": "fresh",
            "requested_model": kwargs["requested_model"],
        }

    # Only cache initialization is replaced: real Loader and request builder run.
    cache_module = ModuleType("prepare_cache")
    cache_module.prepare_execution_context = prepare
    monkeypatch.setitem(sys.modules, "prepare_cache", cache_module)
    import soulrun
    def prepare_package(**kwargs):
        prepare(kwargs['user_message'],requested_model=kwargs['model'])
        return SimpleNamespace(blocks=[f"[EXECUTION CONTEXT]\nrequested_model: {kwargs['model']}\n"],system_prompt='TEST_PACKAGE_POLICY')
    monkeypatch.setattr(soulrun,'run',prepare_package)
    monkeypatch.setattr(sys, "path", sys.path[:])
    monkeypatch.setattr(
        "soulbot.server.agent_loader.attach_engine_hooks", lambda agent, _: agent
    )
    for provider, _ in PROVIDERS:
        monkeypatch.delenv(f"{provider}_CLI", raising=False)
        monkeypatch.delenv(f"{provider}_MODEL", raising=False)

    def load(source, provider, model, name="model_probe", *, heartbeat_name="heartbeat.aisop.json", heartbeat_text=None):
        agent_dir = tmp_path / name
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_bytes(source.read_bytes())
        (agent_dir / "prompt.aisp.aisop.json").write_bytes((source.parent / "prompt.aisp.aisop.json").read_bytes())
        (agent_dir / heartbeat_name).write_text(
            heartbeat_text if heartbeat_text is not None else '{"aisop":{"main":"test heartbeat"}}', encoding="utf-8"
        )
        values = [f"{p}_CLI={'true' if p == provider else 'false'}" for p, _ in PROVIDERS]
        values.append(f"{provider}_MODEL={model}")
        (agent_dir / ".env").write_text("\n".join(values) + "\n", encoding="utf-8")
        agent = AgentLoader(tmp_path).load_agent(name)
        if agent.engine_backend == 'soulrun':
            # attach_engine_hooks is intentionally stubbed above; bind only this
            # private fixture root, never the live production Agent.
            agent._engine_data_root=agent_dir/'.soulrun_cache'
        assert agent.model == model
        assert os.getenv(f"{provider}_CLI") is None
        return agent

    yield load, calls
    assert not (tmp_path / "unused-cache").exists()


async def build_request(agent, channel="web"):
    return await agent._build_request(
        InvocationContext(
            agent=agent,
            session=Session(app_name="model-test", user_id="test"),
            run_config=RunConfig(context={"origin_channel": channel}),
        )
    )


@pytest.mark.parametrize('source', AGENT_SOURCES, ids=('example', 'template'))
async def test_new_heartbeat_asset_reaches_outer_aisp_without_sdk_or_task_loss(source, load_isolated_agent):
    from soulbot.models.aisp_prompt import prepare_payload

    load, calls = load_isolated_agent
    document = json.loads((source.parent / 'heartbeat.aisp.aisop.json').read_bytes())
    tasks = [{'id': 'custom_order_b', 'enabled': True, 'action': 'first'},
             {'id': 'custom_order_a', 'enabled': False, 'action': 'second'}]
    document[0]['content']['recurring_tasks'] = tasks
    document[0]['content']['custom_metadata'] = {'preserve': 'verbatim selected document'}
    text = json.dumps(document, ensure_ascii=False)
    agent = load(source, 'CODEX', 'codex-acp/test-current', heartbeat_name='heartbeat.aisp.aisop.json', heartbeat_text=text)
    request = await build_request(agent, 'heartbeat')
    outer = json.loads(request.system_instruction)
    runtime = outer[1]['content']['x_soulbot']
    selected = json.loads(runtime['heartbeat']['program'])
    assert selected == document
    assert selected[0]['content']['recurring_tasks'] == tasks
    assert runtime['paths']['heartbeat_program'].endswith('heartbeat.aisp.aisop.json')
    assert 'soulrun' not in runtime and calls == []
    assert request.prompt_format == 'aisp_host'
    before = request.model_dump(mode='json')
    prepared = prepare_payload(request, skip_tools=True)
    delivered = json.loads(prepared.query)[1]['content']['x_soulbot']
    assert delivered['heartbeat']['program'] == runtime['heartbeat']['program']
    assert json.loads(delivered['heartbeat']['program']) == document
    assert prepared.query.count('custom_order_b') == 1
    assert request.model_dump(mode='json') == before and calls == []


@pytest.mark.parametrize("source", AGENT_SOURCES, ids=("example", "template"))
@pytest.mark.parametrize("provider,model", PROVIDERS)
@pytest.mark.parametrize("channel", ("web", "heartbeat"))
async def test_prompt_matches_request_after_loader_restores_env(
    source, provider, model, channel, load_isolated_agent, monkeypatch
):
    load, calls = load_isolated_agent
    agent = load(source, provider, model)
    # Another agent's provider settings must not leak into this request's prompt.
    monkeypatch.setenv("CODEX_CLI", "true")
    monkeypatch.setenv("CODEX_MODEL", "codex-acp/unrelated-process-model")

    request = await build_request(agent, channel)

    assert request.model == model
    assert "unrelated-process-model" not in request.system_instruction
    if channel == "heartbeat":
        # Doc 277: heartbeat bypasses Engine and must not prepare an Engine run.
        assert calls == []
        assert "[EXECUTION CONTEXT]" not in request.system_instruction
        assert json.loads(request.system_instruction)[1]['content']['x_soulbot']['heartbeat']['program']
    else:
        assert calls[-1]["requested_model"] == request.model
        assert f"requested_model: {request.model}\n" in json.loads(request.system_instruction)[1]['content']['x_soulbot']['soulrun']['blocks'][0]


@pytest.mark.parametrize("source", AGENT_SOURCES, ids=("example", "template"))
async def test_missing_process_flags_cannot_inject_default_opus(source, load_isolated_agent):
    load, calls = load_isolated_agent
    agent = load(source, "CODEX", "codex-acp/gpt-5.6-luna")

    request = await build_request(agent)

    assert calls[-1]["requested_model"] == request.model
    assert "claude-acp/opus" not in request.system_instruction


@pytest.mark.parametrize("source", AGENT_SOURCES, ids=("example", "template"))
async def test_cloned_agent_uses_its_own_model_instead_of_module_root(
    source, load_isolated_agent
):
    load, calls = load_isolated_agent
    original = load(source, "CODEX", "codex-acp/gpt-5.6-luna")
    clone = original.model_copy(update={"model": "codex-acp/gpt-5.6-sol"})

    request = await build_request(clone)

    assert original.model == "codex-acp/gpt-5.6-luna"
    assert calls[-1]["requested_model"] == request.model == clone.model
    assert f"requested_model: {clone.model}\n" in json.loads(request.system_instruction)[1]['content']['x_soulbot']['soulrun']['blocks'][0]


async def test_two_agents_keep_distinct_models_after_both_env_overlays(load_isolated_agent):
    load, calls = load_isolated_agent
    first = load(AGENT_SOURCES[0], "CODEX", "codex-acp/gpt-5.6-luna", "first")
    second = load(AGENT_SOURCES[1], "GEMINI", "gemini-acp/gemini-3-flash-preview", "second")

    requests = await asyncio.gather(build_request(first), build_request(second))

    assert [call["requested_model"] for call in calls] == [r.model for r in requests]
    for request in requests:
        assert f"requested_model: {request.model}\n" in json.loads(request.system_instruction)[1]['content']['x_soulbot']['soulrun']['blocks'][0]


@pytest.mark.parametrize("source", AGENT_SOURCES, ids=("example", "template"))
def test_hot_loaded_agent_supports_older_host_identity_view(source, load_isolated_agent):
    load, calls = load_isolated_agent
    agent = load(source, "CODEX", "codex-acp/gpt-5.6-luna")
    old_context = SimpleNamespace(
        agent=SimpleNamespace(name=agent.name),
        run_config=SimpleNamespace(context={"origin_channel": "web"}),
        session=SimpleNamespace(id="old-host-session", events=[]),
    )

    prompt = agent.instruction(old_context)

    assert calls[-1]["requested_model"] == agent.model
    assert f"requested_model: {agent.model}\n" in json.loads(prompt)[1]['content']['x_soulbot']['soulrun']['blocks'][0]
    assert "claude-acp/opus" not in prompt
