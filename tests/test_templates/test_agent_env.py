"""Generated agent env files must not pin soulacp timeouts.

The scaffold once shipped three 30-day timeout values with a comment claiming
they merely restated the library defaults. When soulacp later revised those
defaults, the comment became false and every generated agent silently kept the
old behaviour — including the 30-day idle timeout the pool-lifecycle work had
been done to remove.

The rule these tests pin: a config file may deviate from library defaults, but
it may not *restate* them. Restating is what turns into a silent override.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from soulbot.templates import generate_agent_env

# The exact values that caused the regression. Their absence is what we assert;
# any future intentional pin must carry its own justification comment and will
# need this list updated deliberately.
STALE_PINS = ("ACP_TIMEOUT_PROMPT", "ACP_TIMEOUT_STREAM", "ACP_POOL_IDLE_TIMEOUT")
STALE_VALUE = "2592000"

REPO_ROOT = Path(__file__).resolve().parents[2]
TRACKED_ENV_EXAMPLE = REPO_ROOT / "examples" / "simple" / "Soul_Agent" / ".env.example"
CODEX_AGENT_DEFAULTS = (
    REPO_ROOT / "src" / "soulbot" / "templates" / "basic" / "agent.py",
    REPO_ROOT / "examples" / "simple" / "Soul_Agent" / "agent.py",
)


def _load_agent_module(path: Path, suffix: str):
    spec = importlib.util.spec_from_file_location(f"soulbot_agent_{suffix}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def generated_env(tmp_path: Path) -> dict[str, str]:
    generate_agent_env(tmp_path)
    return {
        name: (tmp_path / name).read_text(encoding="utf-8") for name in (".env", ".env.example")
    }


@pytest.mark.parametrize("filename", [".env", ".env.example"])
def test_scaffold_does_not_pin_the_stale_timeout_value(generated_env, filename):
    content = generated_env[filename]

    assert STALE_VALUE not in content, (
        f"{filename} still pins the 30-day timeout; new agents would inherit it"
    )


@pytest.mark.parametrize("filename", [".env", ".env.example"])
def test_scaffold_leaves_acp_timeouts_unset(generated_env, filename):
    """Unset means "inherit the reviewed library default" — the desired state."""
    assignments = [
        line
        for line in generated_env[filename].splitlines()
        if not line.lstrip().startswith("#")
        and any(line.startswith(f"{key}=") for key in STALE_PINS)
    ]

    assert not assignments, f"{filename} assigns {assignments}"


@pytest.mark.parametrize("filename", [".env", ".env.example"])
def test_scaffold_drops_the_claim_that_values_match_library_defaults(generated_env, filename):
    """That claim is what stopped anyone from re-checking. It must not return."""
    lowered = generated_env[filename].lower()

    assert "matches soulacp source default" not in lowered


def test_tracked_env_example_carries_no_stale_pin():
    """The example is copied by hand; a stale pin here re-enters through people."""
    if not TRACKED_ENV_EXAMPLE.exists():  # pragma: no cover - layout guard
        pytest.skip(f"{TRACKED_ENV_EXAMPLE} not present")

    content = TRACKED_ENV_EXAMPLE.read_text(encoding="utf-8")

    assert STALE_VALUE not in content
    assert "matches soulacp source default" not in content.lower()


@pytest.mark.parametrize("filename", [".env", ".env.example"])
def test_generated_file_documents_the_override_path(generated_env, filename):
    lowered = generated_env[filename].lower()

    assert "acp_" in lowered, "the generated file should still mention ACP_* keys"
    assert "override" in lowered or "deviate" in lowered, (
        "a reader must learn that deliberate overrides are possible"
    )


def test_scaffold_and_tracked_example_use_latest_opus_default(generated_env):
    expected = "CLAUDE_MODEL=claude-acp/claude-opus-5-5"
    assert all(expected in content for content in generated_env.values())
    assert expected in TRACKED_ENV_EXAMPLE.read_text(encoding="utf-8")


def test_scaffold_and_tracked_example_use_opencode_opus_5_default(generated_env):
    expected = "OPENCODE_MODEL=opencode-acp/opencode/claude-opus-5"
    assert all(expected in content for content in generated_env.values())
    assert expected in TRACKED_ENV_EXAMPLE.read_text(encoding="utf-8")


def test_scaffold_and_tracked_example_use_current_codex_alias(generated_env):
    expected = "CODEX_MODEL=codex-acp/gpt-6.2-sol"
    tracked = TRACKED_ENV_EXAMPLE.read_text(encoding="utf-8")

    for content in (*generated_env.values(), tracked):
        assignments = [line for line in content.splitlines() if line.startswith("CODEX_MODEL=")]
        assert assignments == [expected]


def test_scaffold_and_tracked_example_enable_reasoning_timeline(generated_env):
    expected = "SHOW_THOUGHTS=true"
    tracked = TRACKED_ENV_EXAMPLE.read_text(encoding="utf-8")

    assert all(expected in content for content in generated_env.values())
    assert expected in tracked


def test_scaffold_and_tracked_example_put_telegram_then_reasoning_first(generated_env):
    tracked = TRACKED_ENV_EXAMPLE.read_text(encoding="utf-8")
    expected = ["TELEGRAM_BOT_TOKEN=", "SHOW_THOUGHTS=true"]

    for content in (*generated_env.values(), tracked):
        assignments = [
            line for line in content.splitlines()
            if line and not line.startswith("#") and "=" in line
        ]
        assert assignments[:2] == expected
        assert "false hides only reasoning" in content


@pytest.mark.parametrize("path", CODEX_AGENT_DEFAULTS)
@pytest.mark.parametrize("provider", ["CODEX", "OPENCODE", "GEMINI", "CLAUDE"])
def test_model_defaults_follow_public_env(path, provider, generated_env, monkeypatch):
    from dotenv import dotenv_values
    from io import StringIO

    defaults = dotenv_values(stream=StringIO(generated_env[".env"]), interpolate=False)
    key = f"{provider}_MODEL"
    expected = defaults[key]
    assert expected
    for name in ("CODEX", "OPENCODE", "GEMINI", "CLAUDE"):
        monkeypatch.setenv(f"{name}_CLI", "true" if name == provider else "false")
        monkeypatch.delenv(f"{name}_MODEL", raising=False)

    module = _load_agent_module(path, path.parent.name)
    assert module.root_agent.model == expected
    for empty in ("", " \t "):
        monkeypatch.setenv(key, empty)
        assert module._resolve_model() == expected
    override = expected.split("/", 1)[0] + "/explicit-choice"
    monkeypatch.setenv(key, override)
    assert module._resolve_model() == override


@pytest.mark.parametrize("path", CODEX_AGENT_DEFAULTS)
def test_model_defaults_preserve_backend_priority(path, monkeypatch):
    providers = ("CODEX", "OPENCODE", "GEMINI", "CLAUDE")
    for name in providers:
        monkeypatch.setenv(f"{name}_CLI", "1")
        monkeypatch.delenv(f"{name}_MODEL", raising=False)
    module = _load_agent_module(path, path.parent.name)
    for name in providers:
        assert module._resolve_model().startswith(name.lower() + "-acp/")
        monkeypatch.setenv(f"{name}_CLI", "false")
    assert module._resolve_model() == "claude-acp/claude-opus-5-5"


def test_template_and_example_agents_delegate_router_read_to_model_each_turn():
    for path in CODEX_AGENT_DEFAULTS:
        source = path.read_text(encoding="utf-8")
        assert "_router_cache: list | None" not in source
        assert "_load_router_cache" not in source
        assert "router = json.load(f)" not in source
        if '_run = _soulrun(' in source:
            assert 'soulrun_blocks=_run.blocks' in source
            assert 'soulrun_prompt=_run.system_prompt or ""' in source
            assert 'sys.path.insert' not in source
            assert '_prepare_execution_context(' not in source
        else:
            assert '"[EXECUTE ENGINE ENTRY]\\n"' in source
            assert '(_ENGINE_AIAP_DIR / "main.aisop.json").resolve()' in source
            assert "read_mode: available-read-only-tool" in source
            assert "use read-only shell directly" in source
        assert "Do not use Python or shell for this read" not in source
        assert "[LOADED AISOP: {file_id}.aisop.json]" not in source


@pytest.mark.parametrize("path", CODEX_AGENT_DEFAULTS)
def test_normal_prompt_uses_the_backend_authority_fresh_each_turn(
    path: Path, tmp_path: Path,
):
    module = _load_agent_module(path, path.parent.name)
    prepare_calls = []

    def fake_prepare(user_message, **kwargs):
        prepare_calls.append((user_message, kwargs))
        return {
            "turn_id": len(prepare_calls),
            "cache_dir": str(path.parent / ".execution_cache" / str(len(prepare_calls))),
            "cache_name": str(len(prepare_calls)),
            "trace_id": f"trace-{len(prepare_calls)}",
            "user_language": "zh",
        }

    package=module.root_agent.engine_backend == 'soulrun'
    if package:
        def fake_package(**kwargs):
            prepare_calls.append(kwargs)
            return SimpleNamespace(blocks=['EXACT_PACKAGE_BLOCK_1','EXACT_PACKAGE_BLOCK_2'],system_prompt='EXACT_PACKAGE_POLICY')
        module._soulrun=fake_package
        module.root_agent._engine_data_root=tmp_path/'.soulrun_cache'
    else:
        module._prepare_execution_context = fake_prepare
    context = SimpleNamespace(
        agent=SimpleNamespace(model=module.root_agent.model),
        human_turn=True,
        run_config=SimpleNamespace(context={"origin_channel": "web"}),
        session=SimpleNamespace(id="session-read-main", user_id="u1", events=[]),
    )

    prompts = [module._router_instruction(context), module._router_instruction(context)]
    if package:
        assert len(prepare_calls)==2
        for call,prompt in zip(prepare_calls,prompts,strict=True):
            assert call['model']==module.root_agent.model
            assert call['session_id']=='session-read-main'
            assert call['soulrun_cache_dir']==tmp_path/'.soulrun_cache'
            assert call['host_tools']==module._host_tools(module.root_agent.model)
            assert call['human_turn'] is True
            doc=json.loads(prompt)
            assert doc[1]['content']['x_soulbot']['soulrun']=={
                'opening':'EXACT_PACKAGE_POLICY','blocks':['EXACT_PACKAGE_BLOCK_1','EXACT_PACKAGE_BLOCK_2']}
            assert '[EXECUTE ENGINE ENTRY]' not in prompt
        return
    entry_path = (path.parent / "soulrun_aiap" / "main.aisop.json").resolve()
    main_text = entry_path.read_text(encoding="utf-8-sig")

    assert len(prepare_calls) == 2
    for prompt in prompts:
        entry_block = prompt.rsplit("[EXECUTE ENGINE ENTRY]\n", maxsplit=1)[1]
        assert f"entry_path: {entry_path}" in entry_block
        assert "entry: aisop.main" in entry_block
        assert "read_mode: available-read-only-tool" in entry_block
        assert "Get-Content -LiteralPath <entry_path> -Raw -Encoding UTF8" in entry_block
        assert "cat -- <entry_path>" in entry_block
        assert "Read is a capability, not a required tool name" in entry_block
        assert "Do not probe missing tools" in entry_block
        assert "If truncated, read the missing content before execution" in entry_block
        assert "HALT and never execute from memory" in entry_block
        assert "sha256" not in entry_block.lower()
        assert "[LOADED AISOP: main.aisop.json]" not in prompt
        assert main_text not in prompt
        assert len(prompt.encode("utf-8")) < len(main_text.encode("utf-8"))
        assert "User_Language=中文" in prompt
        assert "Thought_Output_MUST_USE=中文" in prompt
        assert "FIRST_RESPONSE_MUST_BE=tool_use" in prompt
        assert "VISIBLE_TEXT_BEFORE_FIRST_TOOL=FORBIDDEN" in prompt
        assert "FIRST_TOOL_ACTION=complete_physical_read(entry_path)" in prompt
        assert "FIRST_TOOL_MUST_BE=Read(entry_path)" not in prompt
        assert "SHOW_THOUGHTS_FORWARDING=UNCHANGED" in prompt


@pytest.mark.parametrize("path", CODEX_AGENT_DEFAULTS)
def test_heartbeat_prompt_keeps_dedicated_inline_aisop(path: Path):
    module = _load_agent_module(path, f"heartbeat_{path.parent.name}")
    module._prepare_execution_context = lambda *args, **kwargs: {
        "turn_id": 1,
        "cache_dir": "heartbeat-cache",
        "cache_name": "heartbeat",
        "trace_id": "heartbeat-trace",
    }
    program = {'aisop': {'main': 'heartbeat'}}
    module.read_heartbeat_program = lambda directory: (directory / 'heartbeat.aisp.aisop.json', program)
    prepare_calls = []
    module._soulrun = lambda **kwargs: prepare_calls.append(kwargs)
    context = SimpleNamespace(
        agent=SimpleNamespace(model=module.root_agent.model),
        run_config=SimpleNamespace(context={"origin_channel": "heartbeat"}),
        session=SimpleNamespace(id="heartbeat-session", events=[]),
    )

    prompt = module._router_instruction(context)

    doc=json.loads(prompt)
    assert doc[1]['content']['x_soulbot']['heartbeat']['program'] == json.dumps(
        program, ensure_ascii=False, indent=2)
    assert prepare_calls == []
    assert 'soulrun' not in doc[1]['content']['x_soulbot']
    assert "\n\n[EXECUTE ENGINE ENTRY]\n" not in prompt


def test_template_and_example_agents_accept_host_channel_as_origin_fallback():
    for path in CODEX_AGENT_DEFAULTS:
        source = path.read_text(encoding="utf-8")
        assert 'run_context.get("origin_channel")' in source
        assert 'or run_context.get("channel")' in source


def test_template_and_example_agents_start_with_engine_owned_fast_entry():
    required = (
        "IMPORTANT EXECUTION INSTRUCTION:",
        "Do not analyze or explain how to execute.",
        "physically read the Execute Engine entry supplied in [EXECUTE ENGINE ENTRY]",
        "as the first tool action. Immediately and strictly execute aisop.main",
        "From the first visible token",
        "ACP-visible thinking, reasoning",
    )

    for path in CODEX_AGENT_DEFAULTS:
        source = path.read_text(encoding="utf-8")
        if '_run = _soulrun(' in source:
            assert 'soulrun_prompt=_run.system_prompt or ""' in source
            assert 'soulrun_blocks=_run.blocks' in source
            asset=(path.parent/'prompt.aisp.aisop.json').read_text(encoding='utf-8')
            assert 'without running Engine or business tools' in asset
        else:
            assert all(clause in source for clause in required)
            assert source.index("IMPORTANT EXECUTION INSTRUCTION:") < source.index(
                "def _router_instruction"
            )


def test_generated_env_documents_telegram_security_controls(generated_env):
    expected = {
        "TELEGRAM_ALLOWED_USER_IDS=",
        "TELEGRAM_ALLOW_ALL_USERS=false",
        "SOULBOT_TELEGRAM_SHARED_USER=false",
        "SOULBOT_TELEGRAM_MAX_TRACKED_USERS=10000",
    }
    for content in generated_env.values():
        assert expected.issubset(set(content.splitlines()))


def test_generated_env_documents_otel_retention_controls(generated_env):
    expected = {
        "SOULBOT_OTEL_RETENTION_ENABLED=false",
        "# SOULBOT_OTEL_COMPRESS_AFTER_DAYS=7",
        "# SOULBOT_OTEL_RETENTION_DAYS=30",
        "# SOULBOT_OTEL_RETENTION_MAX_BYTES=1073741824",
    }
    for content in generated_env.values():
        assert expected.issubset(set(content.splitlines()))


def test_scaffold_and_tracked_env_example_are_identical(generated_env):
    """The checked-in example must remain an exact mirror of the scaffold."""
    tracked = TRACKED_ENV_EXAMPLE.read_text(encoding="utf-8")

    assert generated_env[".env"] == tracked
    assert generated_env[".env.example"] == tracked
