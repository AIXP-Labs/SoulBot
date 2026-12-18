"""SoulBot One-Click Launcher.

python -m pip install --upgrade -e ".[sqlite]"

Usage:
    python start.py                          # Default: web UI + examples/simple
    python start.py --agents-dir my_agents   # Custom agents directory
    python start.py --port 3000              # Custom port
    python start.py --on-port-conflict next  # Use a suggested free port
    python start.py --on-port-conflict replace
                                             # Replace a managed SoulBot
    python start.py --force-replace           # Allow verified hard fallback
    python start.py --host 0.0.0.0           # Listen on all interfaces
    python start.py --no-telegram             # Disable Telegram in Web mode
    python start.py --frontend-watch         # Watch frontend source (dev only)
    python start.py --bot-only agent_dir     # Telegram bot only
    python start.py --run agent_dir          # Terminal interactive mode
    python start.py --check                  # Check environment only

The launcher verifies this checkout and its critical runtime before starting,
and offers an editable-install repair when needed.
"""

import importlib.util
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------

DEFAULT_AGENTS_DIR = "examples/simple"
DEFAULT_AGENT_PATH = "examples/simple/Soul_Agent"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 2026
DEFAULT_REPLACE_TIMEOUT = 15.0
DEFAULT_FORCE_TIMEOUT = 5.0
SCRIPT_DIR = Path(__file__).resolve().parent
EXPECTED_SOULBOT_DIR = (SCRIPT_DIR / "src" / "soulbot").resolve()

_CORE_RUNTIME_MODULES = (
    "aiosqlite",
    "click",
    "dotenv",
    "fastapi",
    "mcp",
    "pydantic",
    "soulacp",
    "soulrun",
    "sse_starlette",
    "uvicorn",
    "yaml",
)
# Mirrored from soulbot.naming without importing candidate package code.
# tests/test_start.py locks these values to the runtime contract.
_AGENT_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,55}$")
_RESERVED_AGENT_NAMES = frozenset({"user"})
_PORT_CONFLICT_POLICIES = frozenset({"prompt", "next", "replace", "exit"})
_VERIFY_ENVIRONMENT_CODE = (
    "import start,sys;"
    "ready=(start._resolve_soulbot_dir()==start.EXPECTED_SOULBOT_DIR "
    "and start._runtime_dependency_issue() is None);"
    "sys.exit(0 if ready else 1)"
)

# LLM CLI tools and their check commands
LLM_TOOLS = [
    ("Claude ACP", "claude-agent-acp", 'npm install -g "@agentclientprotocol/claude-agent-acp@>=0.118.1"'),
    ("Codex ACP", "codex-acp", 'npm install -g "@agentclientprotocol/codex-acp@>=2.16.1"'),
    ("OpenCode", "opencode", "npm install -g opencode-ai"),
    ("Gemini CLI", "gemini", "npm install -g @google/gemini-cli"),
]


# ---------------------------------------------------------------------------
# Environment checks
# ---------------------------------------------------------------------------


def _check_python() -> bool:
    """Check Python version >= 3.11."""
    if sys.version_info >= (3, 11):
        print(f"  [OK] Python {sys.version.split()[0]}")
        return True
    print(f"  [!!] Python {sys.version.split()[0]} — requires 3.11+")
    return False


def _resolve_soulbot_dir() -> Path | None:
    """Locate the importable SoulBot package without executing its code."""
    try:
        spec = importlib.util.find_spec("soulbot")
    except Exception:
        # Third-party meta-path finders are extension code. A broken finder
        # must fail the package-identity check instead of bypassing startup.
        return None
    origin = getattr(spec, "origin", None) if spec is not None else None
    if not isinstance(origin, str) or not origin:
        return None
    try:
        return Path(origin).resolve().parent
    except (OSError, RuntimeError):
        return None


def _check_soulbot() -> bool:
    """Check that ``soulbot`` resolves to this repository checkout."""
    source_dir = _resolve_soulbot_dir()
    if source_dir is None:
        print("  [--] SoulBot not installed")
        return False
    if source_dir != EXPECTED_SOULBOT_DIR:
        print(f"  [!!] SoulBot resolves outside this checkout: {source_dir}")
        return False
    print(f"  [OK] SoulBot checkout source: {source_dir}")
    return True


def _runtime_dependency_issue() -> str | None:
    """Return one actionable core-runtime problem, if present."""
    missing = []
    for module_name in _CORE_RUNTIME_MODULES:
        try:
            available = importlib.util.find_spec(module_name) is not None
        except Exception:
            available = False
        if not available:
            missing.append(module_name)
    if missing:
        return f"missing core modules: {', '.join(missing)}"

    try:
        import sse_starlette
        from sse_starlette.sse import AppStatus
    except Exception as exc:
        return f"SSE runtime import failed ({type(exc).__name__})"
    if hasattr(AppStatus, "should_exit_event"):
        version = getattr(sse_starlette, "__version__", "unknown")
        return (
            f"sse-starlette {version} is not safe across SoulBot event loops; "
            "version 3.4.6 or newer is required"
        )
    return None


def _check_runtime_dependencies() -> bool:
    """Check core imports and the multi-event-loop SSE runtime contract."""
    issue = _runtime_dependency_issue()
    if issue is not None:
        print(f"  [!!] Runtime dependencies: {issue}")
        return False
    import sse_starlette

    version = getattr(sse_starlette, "__version__", "unknown")
    print(f"  [OK] Runtime dependencies (sse-starlette {version}, multi-loop safe)")
    return True


def _check_llm_tools() -> list[str]:
    """Ask the connector about its actual executable entry points."""
    try:
        from soulacp import (
            find_claude_binary, find_codex_binary, find_opencode_binary, find_gemini_binary,
        )
    except ImportError:
        print("  [--] SoulACP binary discovery is unavailable")
        return []
    finders = {
        "Claude ACP": find_claude_binary, "Codex ACP": find_codex_binary,
        "OpenCode": find_opencode_binary, "Gemini CLI": find_gemini_binary,
    }
    available = []
    for name, _cmd, install in LLM_TOOLS:
        try:
            binary = finders[name]()
        except Exception:
            binary = None
        if binary:
            print(f"  [OK] {name} ({Path(binary).name})")
            available.append(name)
        else:
            print(f"  [--] {name} — install: {install}")
    return available


def _check_agents_dir(agents_dir: str) -> bool:
    """Check for the same Agent shapes accepted by ``AgentLoader``."""
    root = Path(agents_dir)
    if not root.is_dir():
        print(f"  [!!] Agents directory not found: {agents_dir}")
        return False
    try:
        resolved_root = root.resolve()
        children = sorted(root.iterdir(), key=lambda child: child.name)
    except (OSError, RuntimeError):
        print(f"  [!!] Agents directory is not readable: {agents_dir}")
        return False

    agents = []
    for child in children:
        try:
            if child.is_symlink():
                continue
            candidate = child.stem if child.is_file() else child.name
            if (
                child.name.startswith(("_", "."))
                or _AGENT_NAME_RE.fullmatch(candidate) is None
                or candidate in _RESERVED_AGENT_NAMES
            ):
                continue
            child.resolve().relative_to(resolved_root)
            if child.is_dir() and (
                (child / "__init__.py").exists() or (child / "agent.py").exists()
            ):
                agents.append(child.name)
            elif child.is_file() and child.suffix == ".py":
                agents.append(child.stem)
        except (OSError, RuntimeError, ValueError):
            continue
    if agents:
        print(
            f"  [OK] Agents directory: {agents_dir} ({len(agents)} agent(s): {', '.join(agents)})"
        )
    else:
        print(f"  [!!] No agents found in: {agents_dir}")
    return bool(agents)


def _run_checks(config: dict) -> dict:
    """Run all environment checks. Returns results dict."""
    print()
    print("=" * 55)
    print("  SoulBot Environment Check")
    print("=" * 55)
    print()

    results = {
        "python": _check_python(),
        "soulbot": _check_soulbot(),
        "runtime": _check_runtime_dependencies(),
        "llm_tools": _check_llm_tools(),
    }

    agents_dir = config.get("agents_dir") or DEFAULT_AGENTS_DIR
    results["agents"] = _check_agents_dir(agents_dir)

    print()

    if _checks_passed(results):
        print("  All checks passed!")
    else:
        print("  Environment check failed:")
    if not results["python"]:
        print("  Python 3.11+ is required.")
    if not results["soulbot"]:
        print('  Run: python -m pip install --upgrade -e ".[sqlite]"')
    if not results["runtime"]:
        print('  Refresh dependencies: python -m pip install --upgrade -e ".[sqlite]"')
    if not results["llm_tools"]:
        print("  No LLM CLI tool found. Install at least one:")
        for name, _, install in LLM_TOOLS:
            print(f"    {install}")
    if not results["agents"]:
        print("  Supply an agents directory containing at least one agent.py file.")

    print()
    return results


def _checks_passed(results: dict) -> bool:
    """Return whether every requirement checked by ``--check`` is ready."""
    return (
        results.get("python") is True
        and results.get("soulbot") is True
        and results.get("runtime") is True
        and bool(results.get("llm_tools"))
        and results.get("agents") is True
    )


# ---------------------------------------------------------------------------
# Auto-install
# ---------------------------------------------------------------------------


def _check_and_install() -> bool:
    """Ensure this checkout and its core runtime are installed."""
    source_dir = _resolve_soulbot_dir()
    runtime_issue = _runtime_dependency_issue()
    if source_dir == EXPECTED_SOULBOT_DIR and runtime_issue is None:
        return True

    print()
    print("=" * 55)
    print("  SoulBot environment needs repair.")
    print("=" * 55)
    if source_dir is None:
        print("  SoulBot is not installed for this Python interpreter.")
    elif source_dir != EXPECTED_SOULBOT_DIR:
        print(f"  Another SoulBot package would be used: {source_dir}")
    if runtime_issue is not None:
        print(f"  Runtime dependency issue: {runtime_issue}")
    print()

    try:
        answer = input('  Repair now? (python -m pip install --upgrade -e ".[sqlite]") [Y/n]: ').strip()
    except (EOFError, KeyboardInterrupt):
        print("\n  Aborted.")
        return False

    if answer.lower() not in ("", "y", "yes"):
        print('  Aborted. Install manually: python -m pip install --upgrade -e ".[sqlite]"')
        return False

    print("\n  Repairing SoulBot installation...\n")
    ret = subprocess.call([sys.executable, "-m", "pip", "install", "--upgrade", "-e", ".[sqlite]"])
    if ret != 0:
        print("\n  Installation failed. Please fix errors above and retry.")
        return False

    verification = subprocess.call(
        [sys.executable, "-c", _VERIFY_ENVIRONMENT_CODE],
        cwd=str(SCRIPT_DIR),
    )
    if verification != 0:
        print(
            "\n  Installation finished, but a fresh Python process still does "
            "not resolve this checkout with a compatible runtime. Check "
            "PYTHONPATH and interpreter selection."
        )
        return False

    print("\n  Installation and fresh-process verification successful!\n")
    return True


# ---------------------------------------------------------------------------
# Argument parsing (lightweight, no external dependencies)
# ---------------------------------------------------------------------------


def _stdin_is_interactive() -> bool:
    try:
        return bool(sys.stdin.isatty())
    except (AttributeError, OSError):
        return False


def _load_managed_runtime(config: dict):
    """Return the live managed lease for this bind target, if any."""
    from soulbot.server.runtime_instance import (
        load_runtime_lease,
        lease_matches_process,
        pid_is_alive,
        recover_runtime_lease,
        release_runtime_lease,
        runtime_lease_path,
    )

    lease_path = runtime_lease_path(
        config["agents_dir"],
        config["host"],
        config["port"],
    )
    lease = load_runtime_lease(
        lease_path,
        agents_dir=config["agents_dir"],
        host=config["host"],
        port=config["port"],
    )
    if lease is None:
        if lease_path.exists() or lease_path.is_symlink():
            return None
        return recover_runtime_lease(config["agents_dir"], config["host"], config["port"])
    if pid_is_alive(lease.pid):
        return lease if lease_matches_process(lease) else None
    release_runtime_lease(lease)
    return None


def _prompt_port_conflict_action(
    *,
    port: int,
    suggested_port: int | None,
    managed_pid: int | None,
) -> str:
    """Prompt for one bounded, explicit port-conflict decision."""
    print()
    print(f"Port {port} is already in use.")
    if managed_pid is None:
        print("Owner: unknown or unmanaged process")
    else:
        print(f"Owner: managed SoulBot Web (PID {managed_pid})")
    print()
    if suggested_port is None:
        print("  1. No suggested port is currently available")
    elif managed_pid is None:
        print(f"  1. Start on suggested port {suggested_port}")
    else:
        print(
            f"  1. Start a parallel instance on port {suggested_port} "
            "(shared runtime)"
        )
    if managed_pid is None:
        print("  2. Replace existing SoulBot (unavailable: owner is unverified)")
    else:
        print(f"  2. Stop SoulBot PID {managed_pid} and reuse port {port}")
    print("  3. Exit safely (default)")
    print()

    for _ in range(3):
        try:
            choice = input("Select [1-3]: ").strip() or "3"
        except (EOFError, KeyboardInterrupt):
            print("\nSafe exit selected.")
            return "exit"
        if choice == "1" and suggested_port is not None:
            return "next"
        if choice == "2" and managed_pid is not None:
            return "replace"
        if choice == "3":
            return "exit"
        print("Invalid or unavailable selection; choose 1, 2, or 3.")
    print("Too many invalid selections; exiting safely.")
    return "exit"


def _wait_for_port_release(host: str, port: int, timeout: float) -> bool:
    from soulbot.server.runtime_instance import port_is_available

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if port_is_available(host, port):
            return True
        time.sleep(0.1)
    return port_is_available(host, port)


def _replace_managed_runtime(
    config: dict,
    lease,
    *,
    allow_force_prompt: bool,
) -> bool:
    """Cooperatively replace one lease-verified SoulBot Web instance."""
    from soulbot.server.runtime_instance import (
        force_terminate_runtime,
        lease_matches_process,
        request_runtime_shutdown,
    )

    if lease is None:
        print(
            "Error: the port owner is not a managed SoulBot instance; "
            "refusing to terminate an unverified process."
        )
        return False

    if not lease_matches_process(lease):
        print("Error: managed process identity changed; no shutdown request was sent.")
        return False

    print(f"Requesting graceful shutdown of SoulBot PID {lease.pid}...")
    try:
        request_runtime_shutdown(lease)
    except OSError as exc:
        print(f"Warning: graceful shutdown request failed ({type(exc).__name__}).")
    else:
        if _wait_for_port_release(
            config["host"],
            config["port"],
            DEFAULT_REPLACE_TIMEOUT,
        ):
            print(f"SoulBot PID {lease.pid} stopped; port {config['port']} is free.")
            return True

    force_replace = bool(config.get("force_replace"))
    if not force_replace and allow_force_prompt:
        try:
            confirmation = input(
                "Graceful shutdown timed out. To force termination, "
                f"type PID {lease.pid}: "
            ).strip()
        except (EOFError, KeyboardInterrupt):
            confirmation = ""
        force_replace = confirmation == str(lease.pid)

    if not force_replace:
        print(
            "Error: graceful replacement did not finish. The process was not "
            "forcefully terminated; use --force-replace for an explicit "
            "verified fallback."
        )
        return False
    if not lease_matches_process(lease):
        print(
            "Error: managed process identity changed or cannot be verified; "
            "refusing force termination."
        )
        return False

    print(f"Force terminating verified SoulBot PID {lease.pid}...")
    if not force_terminate_runtime(lease, timeout=DEFAULT_FORCE_TIMEOUT):
        print("Error: verified SoulBot process did not terminate.")
        return False
    if not _wait_for_port_release(
        config["host"],
        config["port"],
        DEFAULT_FORCE_TIMEOUT,
    ):
        print(f"Error: port {config['port']} was not released after termination.")
        return False
    print(f"Port {config['port']} is free.")
    return True


def _resolve_port_conflict(config: dict) -> bool:
    """Resolve Web bind conflicts before printing the startup banner."""
    from soulbot.server.runtime_instance import (
        find_available_port,
        port_is_available,
    )

    host = config["host"]
    port = config["port"]
    if port_is_available(host, port):
        return True

    managed = _load_managed_runtime(config)
    suggested = find_available_port(host, port)
    interactive = _stdin_is_interactive()
    policy = config.get("port_conflict")
    if policy is None:
        policy = "prompt" if interactive else "exit"
    if policy == "prompt":
        if not interactive:
            print(
                f"Error: port {port} is occupied and no interactive terminal "
                "is available. Pass --on-port-conflict next, replace, or exit."
            )
            return False
        policy = _prompt_port_conflict_action(
            port=port,
            suggested_port=suggested,
            managed_pid=managed.pid if managed is not None else None,
        )

    if policy == "next":
        if suggested is None:
            print("Error: no suggested port was found within the search limit.")
            return False
        config["port"] = suggested
        config["port_reassigned"] = True
        if managed is not None and config.get("telegram") is not True:
            config["telegram"] = False
            print(
                "Telegram disabled for the parallel instance to prevent two "
                "pollers from using the same bot token."
            )
        if managed is not None:
            print(
                "Warning: the parallel instance shares agents_dir and durable "
                "runtime data; use it only for deliberate local debugging."
            )
        print(f"Using suggested port {suggested}.")
        return True
    if policy == "replace":
        return _replace_managed_runtime(
            config,
            managed,
            allow_force_prompt=interactive,
        )

    print("Safe exit selected; no background services were started.")
    return False


def _parse_args():
    """Parse command-line arguments without external dependencies."""
    args = sys.argv[1:]

    config = {
        "mode": "web",  # "web", "bot", "run", "check"
        "agents_dir": None,
        "agent_path": None,
        "host": DEFAULT_HOST,
        "port": DEFAULT_PORT,
        "frontend_watch": False,
        "telegram": None,
        "port_conflict": None,
        "force_replace": False,
    }

    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--bot-only":
            config["mode"] = "bot"
            if i + 1 < len(args) and not args[i + 1].startswith("--"):
                config["agent_path"] = args[i + 1]
                i += 1
        elif arg == "--run":
            config["mode"] = "run"
            if i + 1 < len(args) and not args[i + 1].startswith("--"):
                config["agent_path"] = args[i + 1]
                i += 1
        elif arg == "--check":
            config["mode"] = "check"
        elif arg == "--agents-dir" and i + 1 < len(args):
            config["agents_dir"] = args[i + 1]
            i += 1
        elif arg == "--host" and i + 1 < len(args):
            config["host"] = args[i + 1]
            i += 1
        elif arg == "--port" and i + 1 < len(args):
            try:
                config["port"] = int(args[i + 1])
            except ValueError:
                print(f"Error: invalid port number: {args[i + 1]}")
                sys.exit(1)
            if not 1 <= config["port"] <= 65535:
                print(f"Error: port must be between 1 and 65535: {config['port']}")
                sys.exit(1)
            i += 1
        elif arg == "--frontend-watch":
            config["frontend_watch"] = True
        elif arg == "--telegram":
            config["telegram"] = True
        elif arg == "--no-telegram":
            config["telegram"] = False
        elif arg == "--on-port-conflict" and i + 1 < len(args):
            policy = args[i + 1].strip().lower()
            if policy not in _PORT_CONFLICT_POLICIES:
                print(
                    "Error: --on-port-conflict must be one of: "
                    "prompt, next, replace, exit"
                )
                sys.exit(1)
            config["port_conflict"] = policy
            i += 1
        elif arg == "--force-replace":
            config["force_replace"] = True
        elif arg in ("-h", "--help"):
            print(__doc__)
            sys.exit(0)
        else:
            print(f"Unknown argument: {arg}")
            print("Run: python start.py --help")
            sys.exit(1)
        i += 1

    # Defaults
    if config["agents_dir"] is None and config["mode"] == "web":
        config["agents_dir"] = DEFAULT_AGENTS_DIR
    if config["agent_path"] is None and config["mode"] in ("bot", "run"):
        config["agent_path"] = DEFAULT_AGENT_PATH
    if config["force_replace"]:
        if config["port_conflict"] is None:
            config["port_conflict"] = "replace"
        elif config["port_conflict"] not in {"prompt", "replace"}:
            print(
                "Error: --force-replace requires --on-port-conflict "
                "prompt or replace"
            )
            sys.exit(1)

    return config


# ---------------------------------------------------------------------------
# Launch
# ---------------------------------------------------------------------------


def _launch(config: dict):
    """Build and execute the soulbot CLI command."""
    mode = config["mode"]

    # Validate paths before probing ports or creating runtime control state.
    check_path = config["agent_path"] if mode in ("bot", "run") else config["agents_dir"]
    if not os.path.exists(check_path):
        print(f"Error: path not found: {check_path}")
        sys.exit(1)

    if mode == "web":
        if not _resolve_port_conflict(config):
            sys.exit(1)
        from soulbot.server.runtime_instance import runtime_lease_path

        launcher_token = secrets.token_hex(16)
        launcher_lease = runtime_lease_path(
            config["agents_dir"],
            config["host"],
            config["port"],
        )
        cmd = [
            sys.executable,
            "-m",
            "soulbot",
            "web",
            "--agents-dir",
            str(Path(config["agents_dir"]).resolve()),
            "--host",
            config["host"],
            "--port",
            str(config["port"]),
            "--launcher-lease",
            str(launcher_lease),
            "--launcher-token",
            launcher_token,
        ]
        if config.get("frontend_watch"):
            cmd.append("--frontend-watch")
        if config.get("telegram") is True:
            cmd.append("--telegram")
        elif config.get("telegram") is False:
            cmd.append("--no-telegram")
    elif mode == "bot":
        cmd = [sys.executable, "-m", "soulbot", "telegram", config["agent_path"]]
    else:
        cmd = [sys.executable, "-m", "soulbot", "run", config["agent_path"]]

    print()
    print("=" * 55)
    print("  SoulBot Starting...")
    print(f"  Mode: {mode.upper()}")
    if mode == "web":
        print(f"  Agents: {config['agents_dir']}")
        print(f"  URL: http://{config['host']}:{config['port']}")
        if config.get("frontend_watch"):
            print("  Frontend watch: enabled")
        if config.get("telegram") is False:
            print("  Telegram: disabled")
    else:
        print(f"  Agent: {config['agent_path']}")
    print("-" * 55)
    print("  Tip: python start.py --help for more options")
    print("=" * 55)
    print()
    sys.stdout.flush()
    sys.stderr.flush()

    try:
        sys.exit(subprocess.call(cmd))
    except KeyboardInterrupt:
        print("\nSoulBot stopped.")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main():
    # Change to script directory (so relative paths work)
    os.chdir(os.path.dirname(os.path.abspath(__file__)))

    config = _parse_args()

    # Check-only mode
    if config["mode"] == "check":
        results = _run_checks(config)
        sys.exit(0 if _checks_passed(results) else 1)

    if not _check_and_install():
        sys.exit(1)

    _launch(config)


if __name__ == "__main__":
    main()
