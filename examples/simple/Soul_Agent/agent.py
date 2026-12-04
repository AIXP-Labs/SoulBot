# ruff: noqa: E402
"""A SoulBot agent whose turns run on SoulRun: its programs in aiap/ and aisp/, its runs in .soulrun_cache/."""

import json
import logging
import os
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

import soulbot
from soulbot.agents import LlmAgent
from soulbot.host_prompt import load_host_prompt, render_host_prompt
from soulbot.heartbeat_program import heartbeat_path, load_heartbeat_program, read_heartbeat_program

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

_AGENT_DIR = Path(__file__).parent
_AIAP_DIR = (_AGENT_DIR / "aiap").resolve()
_AIAP_STORE_DIR = (_AGENT_DIR.parent / "aiap_store").resolve()
_AISP_DIR = (_AGENT_DIR / "aisp").resolve()

# The Execute Engine comes from the installed SoulRun package (soulrun_aiap); this agent folder holds only its own
# programs (aiap/, aisp/) and its run data (.soulrun_cache/, bound by the host). It carries no engine folder.

# The Host-private AISP heartbeat is read live; legacy files remain compatible.
def _load_heartbeat_aisop() -> str:
    """Compatibility alias for callers that load this agent's heartbeat text."""
    return load_heartbeat_program(_AGENT_DIR)


# Capability doc path (AI reads on demand, not injected into prompt).
_SCHEDULE_GUIDE = Path(soulbot.__file__).parent / "docs" / "schedule_guide.md"
_MCP_GUIDE = Path(soulbot.__file__).parent / "docs" / "mcp_guide.md"
_MESSAGE_GUIDE = Path(soulbot.__file__).parent / "docs" / "message_guide.md"


# ---------------------------------------------------------------------------
# Execute Engine - soulrun(...) prepares each engine turn: its blocks and the opening instruction that goes with them
# ---------------------------------------------------------------------------

from soulrun import run as _soulrun  # noqa: E402
from soulbot.engine_hooks import HOST_FENCES as _HOST_FENCES, _last_user_text  # noqa: E402


# Load and validate the immutable prompt source before preparing any SDK turn.
_PROMPT_ASSET = load_host_prompt(_AGENT_DIR / "prompt.aisp.aisop.json")


def _router_instruction(_ctx) -> str:
    """Bind Host facts and exactly one existing SoulRun/heartbeat path."""
    run_config = getattr(_ctx, "run_config", None)
    run_context = getattr(run_config, "context", None) or {}
    origin_channel = (
        run_context.get("origin_channel")
        or run_context.get("channel")
        or ""
    )
    host_user_id = str(run_context.get("user_id") or "")
    origin_type = str(run_context.get("type") or "")
    human_turn = origin_type not in ("scheduled", "message", "supply_probe", "engine_recovery")
    context = {"current_time": datetime.now().astimezone().isoformat(timespec="seconds")}
    agent_name = getattr(getattr(_ctx, "agent", None), "name", None) or _AGENT_DIR.name
    paths = {
        "aiap": str(_AIAP_DIR), "aiap_store": str(_AIAP_STORE_DIR), "aisp": str(_AISP_DIR),
        "schedule_guide": str(_SCHEDULE_GUIDE), "message_guide": str(_MESSAGE_GUIDE),
        "mcp_guide": str(_MCP_GUIDE), "heartbeat_program": str(heartbeat_path(_AGENT_DIR)),
    }
    if origin_channel == "heartbeat":
        loaded = read_heartbeat_program(_AGENT_DIR)
        program = ""
        if loaded is not None:
            source, document = loaded
            paths["heartbeat_program"] = str(source)
            try:
                program = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False)
            except (ValueError, TypeError, RecursionError):
                pass
        return render_host_prompt(
            _PROMPT_ASSET, mode="heartbeat" if program else "heartbeat_missing",
            context=context, paths=paths, heartbeat_program=program,
            agent_name=agent_name,
        )
    session = getattr(_ctx, "session", None)
    session_id = getattr(session, "id", None)
    user_message = _last_user_text(session, getattr(_ctx, "invocation_id", None),
                                  allow_synthetic=origin_type in ("supply_probe", "engine_recovery"))
    bound_agent = getattr(_ctx, "agent", None)
    data_root = getattr(bound_agent, "_engine_data_root", None) or root_agent._engine_data_root
    if data_root is None:
        raise RuntimeError('SoulRun Agent must be bound to its Host before preparing a turn')
    _run = _soulrun(
        user_message=user_message,
        agent_dir=_AGENT_DIR,
        soulrun_cache_dir=data_root,
        session_id=session_id,
        user_id=host_user_id or None,
        channel=origin_channel,
        model=getattr(_ctx.agent, "model", root_agent.model),
        host_fences=_HOST_FENCES,
        host_tools=_host_tools(getattr(_ctx.agent, "model", root_agent.model)),
        human_turn=human_turn,
        host_turn_id=getattr(_ctx, "invocation_id", None),
        origin_type=origin_type or None,
    )
    return render_host_prompt(
        _PROMPT_ASSET, mode="soulrun" if _run.system_prompt else "text_only",
        context=context, paths=paths, soulrun_prompt=_run.system_prompt or "",
        soulrun_blocks=_run.blocks,
        agent_name=agent_name,
    )


# ---------------------------------------------------------------------------
# Model resolution
# ---------------------------------------------------------------------------

def _resolve_model() -> str:
    """Pick the active model from .env provider flags."""
    if os.getenv("CODEX_CLI", "").lower() in ("true", "1"):
        return os.getenv("CODEX_MODEL", "codex-acp/gpt-5.6")
    if os.getenv("OPENCODE_CLI", "").lower() in ("true", "1"):
        return os.getenv("OPENCODE_MODEL", "opencode-acp/opencode/claude-opus-5")
    if os.getenv("GEMINI_CLI", "").lower() in ("true", "1"):
        return os.getenv("GEMINI_MODEL", "gemini-acp/gemini-3-flash-preview")
    return os.getenv("CLAUDE_MODEL", "claude-acp/opus")


# alpha.62 (04 series doc 135 §4 B): what this host offers the engine beyond the visible stream. Only Claude Code (claude-acp)
# exposes an Agent tool for node-mode sub-agent dispatch; with agent False the engine runs declared-agent nodes inline at once
# (HOST_NO_AGENT_TOOL) instead of spawning and abandoning tickets. Decided from the model this turn actually runs on (doc 135
# §7 C4): the agent's .env flags are overlaid only while agent.py is imported, so reading them at call time would report
# Claude Code under a Codex agent.
def _host_tools(model: str | None = None) -> dict:
    provider = str(model) if model else _resolve_model()
    return {"agent": provider.startswith("claude-acp/")}


# ---------------------------------------------------------------------------
# Root agent
# ---------------------------------------------------------------------------

root_agent = LlmAgent(
    name=_AGENT_DIR.name,
    engine_backend='soulrun',
    model=_resolve_model(),
    # What other agents see when they message this one; say what this agent is for.
    description=_PROMPT_ASSET.description(_AGENT_DIR.name),
    instruction=_router_instruction,
    prompt_format="aisp_host",
    # Heartbeat: fires daily at 00:00 via soulbot scheduler. ~1 LLM call/day
    # (~30/month). Adjust cron for frequency control. When triggered, scheduler
    # sets origin_channel="heartbeat" in run_config.context; _router_instruction
    # detects this and loads the selected heartbeat program instead of preparing an engine turn through SoulRun.
    heartbeat={"cron": "0 0 * * *", "aisop": "heartbeat"},
    # Supply bounded history when Claude or Codex needs a new native session.
    include_contents="default" if _resolve_model().startswith(("claude-acp/", "codex-acp/")) else "current_turn",
)
