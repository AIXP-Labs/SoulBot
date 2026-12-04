"""Session constants for the SoulBot framework."""

import os

# Single-user mode: all channels share the same user identity.
DEFAULT_USER_ID = "default"

# Default data directory and DB file name.
DEFAULT_DB_DIR = "data"
DEFAULT_DB_NAME = "soulbot_sessions.db"


def resolve_cli_name() -> str:
    """Resolve CLI_NAME from environment.

    Priority:
    1. Explicit ``CLI_NAME`` env var.
    2. Inferred from ``*_CLI=true`` flags.
    3. Fallback to ``"default_cli"``.
    """
    name = os.getenv("CLI_NAME", "").strip()
    if name:
        return name
    if os.getenv("CLAUDE_CLI", "").lower() in ("true", "1"):
        return "claude_cli"
    if os.getenv("CODEX_CLI", "").lower() in ("true", "1"):
        return "codex_cli"
    if os.getenv("OPENCODE_CLI", "").lower() in ("true", "1"):
        return "opencode_cli"
    if os.getenv("GEMINI_CLI", "").lower() in ("true", "1"):
        return "gemini_cli"
    if os.getenv("OPENCLAW_CLI", "").lower() in ("true", "1"):
        return "openclaw_cli"
    return "default_cli"


CLI_DISPLAY_NAMES = {
    "claude_cli": "Claude Code",
    "codex_cli": "Codex",
    "opencode_cli": "OpenCode",
    "gemini_cli": "Gemini CLI",
    "openclaw_cli": "OpenClaw",
}


_PROVIDER_DISPLAY = {"claude-acp": "Claude Code", "codex-acp": "Codex", "opencode-acp": "OpenCode", "gemini-acp": "Gemini CLI",
                     "openclaw-acp": "OpenClaw"}


def cli_display_for_model(model: str | None) -> str | None:
    """04 series doc 135 §7 C4: the product name from an agent's resolved model ("codex-acp/gpt-5.6" -> Codex). The agent's
    .env flags are overlaid only while the agent is imported, so the process environment may not carry them; the loaded
    agent's model string is what the turn really runs on. None for an unknown provider prefix."""
    prefix = str(model or "").split("/", 1)[0].strip().lower()
    return _PROVIDER_DISPLAY.get(prefix)


def cli_display_name(cli_name: str | None = None) -> str:
    """The CLI's human-facing name (04 series doc 133): never "default". ``cli_name`` is the session namespace from
    resolve_cli_name(); "default_cli" / "" mean no ``*_CLI`` flag was set, in which case the effective provider is the same
    one the agent bootstrap picks (CODEX > OPENCODE > GEMINI > OPENCLAW > CLAUDE), so the display resolves that way."""
    name = (cli_name or "").strip()
    if name and name != "default_cli":
        base = name[:-4] if name.endswith("_cli") else name
        return CLI_DISPLAY_NAMES.get(name, base.replace("_", " ").title())
    for flag, key in (("CODEX_CLI", "codex_cli"), ("OPENCODE_CLI", "opencode_cli"), ("GEMINI_CLI", "gemini_cli"), ("OPENCLAW_CLI", "openclaw_cli")):
        if os.getenv(flag, "").lower() in ("true", "1"):
            return CLI_DISPLAY_NAMES[key]
    return CLI_DISPLAY_NAMES["claude_cli"]


def resolve_db_path(agents_dir: str | None = None) -> str:
    """Resolve the session DB path: ``agents_dir/data/soulbot_sessions.db``.

    Creates the ``data/`` directory if it does not exist.
    Falls back to CWD when *agents_dir* is ``None`` (useful for tests).
    """
    from pathlib import Path

    base = Path(agents_dir) if agents_dir else Path.cwd()
    data_dir = base / DEFAULT_DB_DIR
    data_dir.mkdir(exist_ok=True)
    return str(data_dir / DEFAULT_DB_NAME)
