"""CLI entry point for SoulBot.

After ``pip install -e .``, the ``soulbot`` command is available globally::

    soulbot run <agent_dir>            # Interactive terminal chat
    soulbot web --agents-dir .         # Dev UI + API server
    soulbot api-server --agents-dir .  # API server only (no UI)
    soulbot telegram <agent_dir>       # Run Telegram bot for an agent
    soulbot create <name>              # Scaffold a new agent project

Or run without installing::

    python -m soulbot <command>
"""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import socket
import sys
import tomllib
from contextlib import aclosing
from pathlib import Path

import click

from .privacy import public_exception_summary
from .input_origin import _interactive_run_config
from .server.config import load_dotenv
from .server.middleware import validate_api_key_config

logger = logging.getLogger(__name__)

# Provider-session reuse is scoped by Agent + user + SoulBot Session. Heartbeat
# keeps a distinct machine principal as defense in depth and for audit clarity.
_HEARTBEAT_RUNTIME_USER_ID = "__soulbot_heartbeat__"
_TELEGRAM_BRIDGE_CONFIG_KEYS = (
    "TELEGRAM_ALLOWED_USER_IDS",
    "TELEGRAM_ALLOW_ALL_USERS",
    "SOULBOT_TELEGRAM_SHARED_USER",
    "SOULBOT_TELEGRAM_MAX_TRACKED_USERS",
    "TELEGRAM_PROXY",
    "TELEGRAM_CONNECT_TIMEOUT_SECONDS",
    "TELEGRAM_READ_TIMEOUT_SECONDS",
    "TELEGRAM_STARTUP_RETRY_DELAYS_SECONDS",
)


def _configure_runtime_agents_dir(agents_dir: str | Path) -> Path:
    """Publish the authoritative runtime root for late-bound components.

    Diagnostics and subprocess tools need one stable data-directory anchor
    even when optional observability support is not installed.  The explicit
    CLI argument wins over an inherited value from a parent process or .env.
    """
    resolved = Path(agents_dir).resolve()
    os.environ["SOULBOT_AGENTS_DIR"] = str(resolved)
    return resolved


def _load_dotenv_checked(directory: str | Path) -> None:
    """Load one dotenv layer and present policy failures as CLI errors."""
    try:
        load_dotenv(str(directory))
    except ValueError as exc:
        raise click.ClickException(str(exc)) from None


def _source_checkout_root() -> Path | None:
    """Return a verified source root without treating install ancestors as one.

    The source layout and its own project marker must agree. Symlinked paths
    and markers are deliberately not implicit configuration authorities.
    """
    module_path = Path(__file__).absolute()
    if module_path.parts[-3:] != ("src", "soulbot", "cli.py"):
        return None
    try:
        if module_path.resolve(strict=True) != module_path:
            return None
        root = module_path.parents[2]
        marker = root / "pyproject.toml"
        if marker.resolve(strict=True) != marker:
            return None
        with marker.open("rb") as stream:
            project = tomllib.load(stream).get("project")
        if not isinstance(project, dict) or project.get("name") != "soulbot":
            return None
        return root
    except (OSError, ValueError):
        return None


def _load_dotenv_hierarchical(agents_dir: str | Path) -> None:
    """Load shared .env layers for a multi-agent process.

    ``load_dotenv()`` uses ``override=False``, so the FIRST loaded value
    wins. Order: shared ``agents_dir/.env`` then a verified SoulBot source
    checkout root. Installed packages do not search their ancestors or CWD.

    Used by ``web`` and ``api-server`` commands.  Agent-specific files are not
    loaded process-wide: ``AgentLoader`` overlays them only while importing
    that agent and then restores the environment.  Late-bound process settings
    must therefore live in the shared root file until they have a structured
    per-agent configuration surface.
    """
    agents_path = Path(agents_dir).resolve()

    # 1. agents_dir level (shared across agents)
    _load_dotenv_checked(agents_path)

    # 2. Verified source checkout only (most-general fallback).
    soulbot_root = _source_checkout_root()
    if soulbot_root is not None:
        _load_dotenv_checked(soulbot_root)


def _require_authenticated_remote_bind(host: str) -> None:
    """Reject remote API exposure unless an API key is configured."""
    normalized = host.strip().lower().strip("[]")
    if normalized in {"127.0.0.1", "localhost", "::1"}:
        return
    api_key = os.environ.get("SOULBOT_API_KEY", "")
    if not api_key:
        raise click.ClickException(
            "Refusing a non-loopback bind without SOULBOT_API_KEY. "
            "Set a strong API key or bind to 127.0.0.1."
        )
    try:
        validate_api_key_config(api_key)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from None


def _reserve_server_socket(host: str, port: int) -> socket.socket:
    """Bind the server socket before initializing runtime side effects.

    The same socket is passed to Uvicorn, which removes the check-then-bind
    race.  Windows uses exclusive address ownership so a second SoulBot
    process cannot attach to an existing listener through ``SO_REUSEADDR``.
    """
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    listen_socket = socket.socket(family=family, type=socket.SOCK_STREAM)
    try:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listen_socket.setsockopt(
                socket.SOL_SOCKET,
                socket.SO_EXCLUSIVEADDRUSE,
                1,
            )
        else:
            listen_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listen_socket.bind((host, port))
        listen_socket.set_inheritable(True)
        return listen_socket
    except OSError as exc:
        listen_socket.close()
        alternate_port = port + 1 if port < 65535 else port - 1
        unavailable_codes = {
            errno.EACCES,
            errno.EADDRINUSE,
            10013,  # WSAEACCES
            10048,  # WSAEADDRINUSE
        }
        if exc.errno in unavailable_codes:
            raise click.ClickException(
                f"Cannot bind SoulBot to http://{host}:{port}; the address "
                "is already in use or unavailable. No background services "
                f"were started. Use the existing service or pass --port "
                f"{alternate_port}."
            ) from None
        raise click.ClickException(
            f"Cannot bind SoulBot to http://{host}:{port} "
            f"({type(exc).__name__}). No background services were started."
        ) from None


def _build_prebound_uvicorn_server(config):
    """Create a Uvicorn server that logs externally supplied sockets.

    Uvicorn normally assumes a supervisor already logged a pre-bound socket.
    SoulBot owns that socket itself, so preserve the standard single-process
    startup message after the application lifespan has started successfully.
    """
    import uvicorn

    class _PreboundServer(uvicorn.Server):
        async def startup(self, sockets=None) -> None:
            await super().startup(sockets=sockets)
            if sockets is not None and self.started:
                self._log_started_message(sockets)

    return _PreboundServer(config)


def _build_sse_noise_filter() -> logging.Filter:
    """Log filter factory referenced by uvicorn's log_config (see web command).

    Suppresses uvicorn's "ASGI callable returned without completing response"
    ERROR that fires on shutdown for long-lived SSE connections. sse-starlette
    never sends ``http.response.end`` (streaming has no "complete" state), so
    uvicorn's response-completion check always triggers on shutdown. Cosmetic-
    only; the actual shutdown is clean.

    Defined at module level so dictConfig can resolve it via ``"()": "...".``
    """
    class _SseShutdownNoise(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            return (
                "returned without completing response"
                not in record.getMessage()
            )
    return _SseShutdownNoise()


@click.group()
def main():
    """SoulBot - AI Agent Framework CLI."""
    pass


# ---------------------------------------------------------------------------
# soulbotrun
# ---------------------------------------------------------------------------


@main.command()
@click.argument("agent_path")
def run(agent_path: str):
    """Run an agent interactively in the terminal.

    AGENT_PATH can be:
    - A directory containing agent.py (or __init__.py with root_agent)
    - A path like agents_dir/agent_name
    """
    agent_dir = Path(agent_path).resolve()

    # Load per-agent .env first (override=False), then agents_dir/.env as fallback
    _load_dotenv_checked(agent_dir)

    # Determine agents_dir and agent_name
    if (agent_dir / "agent.py").exists() or (agent_dir / "__init__.py").exists():
        agents_dir = agent_dir.parent
        agent_name = agent_dir.name
    elif agent_dir.is_file() and agent_dir.suffix == ".py":
        agents_dir = agent_dir.parent
        agent_name = agent_dir.stem
    else:
        click.echo(f"Error: Cannot find agent at '{agent_path}'", err=True)
        sys.exit(1)

    _configure_runtime_agents_dir(agents_dir)

    # Load shared .env from agents_dir (agent-level already loaded above)
    _load_dotenv_checked(agents_dir)

    from .server.agent_loader import AgentLoader
    from .runners import Runner
    from .sessions import DatabaseSessionService
    from .sessions.constants import resolve_cli_name, resolve_db_path

    cli_name = resolve_cli_name()
    db_path = resolve_db_path(str(agents_dir))

    try:
        loader = AgentLoader(agents_dir)
        agent = loader.load_agent(agent_name)
    except (FileNotFoundError, AttributeError, TypeError) as e:
        click.echo(f"Error loading agent: {public_exception_summary(e)}", err=True)
        sys.exit(1)

    click.echo(f"Agent: {agent.name}")
    click.echo(f"Description: {agent.description or '(none)'}")
    click.echo("Type 'quit' or 'exit' to stop.\n")

    svc = DatabaseSessionService(db_path)
    history_service = _build_history_service(str(agents_dir))
    _setup_provider_session_store()
    _inject_history_tool(agent, history_service)

    # Wire up schedule + SOULBOT_CMD pipeline
    bus, cmd_executor, cron, _sched_svc, hb_store, _msg_svc = _build_schedule_pipeline(
        agents={agent.name: agent}, session_service=svc,
        agents_dir=str(agents_dir), cli_name=cli_name,
        history_service=history_service,
    )

    runner = Runner(
        agent=agent, app_name=cli_name, session_service=svc,
        bus=bus, cmd_executor=cmd_executor,
        history_service=history_service,
        agents_registry={agent.name: agent},  # single-agent run
    )

    async def _chat_session():
        import uuid
        from datetime import datetime
        from .sessions.constants import DEFAULT_USER_ID

        user_id = DEFAULT_USER_ID

        # Auto-resume: current agent's most recent session
        sessions = await svc.list_sessions(cli_name, user_id, agent_name=agent.name)

        if sessions:
            last = sessions[0]  # ORDER BY last_update_time DESC
            dt = datetime.fromtimestamp(last.last_update_time).strftime("%m-%d %H:%M")
            title_display = last.title or last.id[:8]
            agent_info = f" ({last.last_agent})" if last.last_agent else ""
            click.echo(f"Resuming: [{dt}] {title_display}{agent_info}")
            session_id = last.id
        else:
            session_id = str(uuid.uuid4())
            click.echo("Starting new session.")
            # Offer to import history
            try:
                count = await history_service.for_app(cli_name).count(user_id, agent.name)
                if count > 0:
                    answer = await asyncio.to_thread(
                        input,
                        f"Found {count} messages with {agent.name}. "
                        "Import recent history? [y/N]: ",
                    )
                    if answer.strip().lower() == "y":
                        from .history import import_history_to_session
                        session = await svc.create_session(
                            cli_name, user_id, agent_name=agent.name,
                            session_id=session_id,
                        )
                        imported = await import_history_to_session(
                            history_service, svc, session,
                            user_id, agent.name,
                        )
                        click.echo(f"Imported {imported} messages.")
            except (EOFError, KeyboardInterrupt):
                pass

        while True:
            try:
                user_input = await asyncio.to_thread(input, "You: ")
            except (EOFError, KeyboardInterrupt):
                click.echo("\nBye!")
                break

            if user_input.strip().lower() in ("quit", "exit"):
                click.echo("Bye!")
                break

            if not user_input.strip():
                continue

            try:
                _streaming = False
                async for event in runner.run(
                    user_id=user_id,
                    session_id=session_id,
                    message=user_input,
                    run_config=(
                        _interactive_run_config(
                            runner, user_id=user_id, session_id=session_id,
                            context={"channel": "cli", "user_id": user_id},
                        )
                        if sys.stdin is not None and sys.stdin.isatty() else None
                    ),
                ):
                    if event.partial:
                        # Streaming: print chunks without newline
                        if event.content and event.content.parts:
                            for part in event.content.parts:
                                if part.text:
                                    if not _streaming:
                                        sys.stdout.write(f"[{event.author}]: ")
                                        _streaming = True
                                    sys.stdout.write(part.text)
                                    sys.stdout.flush()
                        continue
                    if _streaming:
                        sys.stdout.write("\n")
                        sys.stdout.flush()
                        _streaming = False
                        continue  # skip final event — text already streamed
                    if event.content and event.content.parts:
                        for part in event.content.parts:
                            if part.text:
                                click.echo(f"[{event.author}]: {part.text}")
                            if part.function_call:
                                click.echo(
                                    f"[{event.author}]: calling {part.function_call.name}"
                                    f"({part.function_call.args})"
                                )
                            if part.function_response:
                                click.echo(
                                    f"[{event.author}]: {part.function_response.name} "
                                    f"→ {part.function_response.response}"
                                )
            except Exception as e:
                click.echo(f"Error: {public_exception_summary(e)}", err=True)

    async def chat_loop():
        try:
            await cron.start()
            if _msg_svc is not None:
                restored_messages = await _msg_svc.restore()
                if restored_messages:
                    click.echo(
                        f"Restored {restored_messages} pending agent message(s)"
                    )
            await _chat_session()
        finally:
            try:
                await cron.stop()
            finally:
                try:
                    if _msg_svc is not None:
                        await _msg_svc.close()
                finally:
                    from .models.acp_llm import ACPLlm

                    await ACPLlm.close_current_loop_pools()

    asyncio.run(chat_loop())


# ---------------------------------------------------------------------------
# Frontend auto-build
# ---------------------------------------------------------------------------


def _auto_build_frontend(*, watch: bool = False) -> None:
    """Rebuild and watch frontend assets only when explicitly requested.

    This helper never installs packages.  Normal Web startup serves the
    committed static assets without inspecting or modifying frontend sources.
    """
    if not watch:
        return

    import atexit
    import shutil
    import subprocess

    from .server.api_server import STATIC_DIR

    frontend_dir = STATIC_DIR.parent.parent.parent.parent / "frontend"
    if not (frontend_dir / "package.json").is_file():
        return

    src_dir = frontend_dir / "src"
    if not src_dir.is_dir():
        return

    # Compare newest source mtime vs newest build mtime
    src_exts = {".vue", ".ts", ".js", ".css", ".html"}
    src_newest = 0.0
    for f in src_dir.rglob("*"):
        if f.is_file() and f.suffix in src_exts:
            src_newest = max(src_newest, f.stat().st_mtime)

    build_newest = 0.0
    if STATIC_DIR.is_dir():
        for f in STATIC_DIR.rglob("*"):
            if f.is_file():
                build_newest = max(build_newest, f.stat().st_mtime)

    needs_build = src_newest > build_newest or build_newest == 0.0

    node_modules = frontend_dir / "node_modules"
    if not node_modules.is_dir():
        click.echo(
            "Warning: Frontend dependencies are not installed; serving the "
            "existing static UI. Run 'npm --prefix frontend ci' before "
            "rebuilding or enabling --frontend-watch.",
            err=True,
        )
        return

    if needs_build:
        click.echo("Frontend source changed, auto-rebuilding...")
        npm = shutil.which("npm")
        if npm is None:
            click.echo("Warning: npm not found, skipping frontend build", err=True)
            return
        try:
            subprocess.run(
                [npm, "run", "build"],
                cwd=str(frontend_dir),
                check=True,
            )
            click.echo("Frontend rebuild complete.")
        except subprocess.CalledProcessError as e:
            click.echo(f"Warning: Frontend build failed (exit {e.returncode})", err=True)
            return
        except FileNotFoundError:
            click.echo("Warning: npm not found, skipping frontend build", err=True)
            return

    node = shutil.which("node")
    vite_entry = node_modules / "vite" / "bin" / "vite.js"
    if node is None or not vite_entry.is_file():
        click.echo(
            "Warning: Local Vite is unavailable; frontend watch was not started",
            err=True,
        )
        return

    try:
        proc = subprocess.Popen(
            [node, str(vite_entry), "build", "--watch"],
            cwd=str(frontend_dir),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        click.echo(
            "Warning: Node.js is unavailable; frontend watch was not started",
            err=True,
        )
        return

    def _stop_watcher() -> None:
        if proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)

    atexit.register(_stop_watcher)


# ---------------------------------------------------------------------------
# soulbotweb
# ---------------------------------------------------------------------------


@main.command()
@click.option("--agents-dir", required=True, help="Directory containing agent modules")
@click.option("--host", default="127.0.0.1", help="Bind host")
@click.option("--port", default=2026, type=click.IntRange(1, 65535), help="Bind port")
@click.option("--telegram/--no-telegram", default=None,
              help="Enable/disable Telegram bot (auto-detected from TELEGRAM_BOT_TOKEN)")
@click.option(
    "--frontend-watch/--no-frontend-watch",
    default=False,
    envvar="SOULBOT_FRONTEND_WATCH",
    show_default=True,
    help="Watch and rebuild frontend sources (source checkouts only)",
)
@click.option(
    "--launcher-lease",
    type=click.Path(path_type=Path),
    hidden=True,
)
@click.option("--launcher-token", hidden=True)
def web(
    agents_dir: str,
    host: str,
    port: int,
    telegram: bool | None,
    frontend_watch: bool,
    launcher_lease: Path | None,
    launcher_token: str | None,
):
    """Start the dev web UI with API server."""
    _configure_runtime_agents_dir(agents_dir)
    _load_dotenv_hierarchical(agents_dir)
    _require_authenticated_remote_bind(host)

    import uvicorn
    from .server.api_server import create_app
    from .sessions import DatabaseSessionService
    from .sessions.constants import resolve_cli_name, resolve_db_path

    _listen_socket = _reserve_server_socket(host, port)
    _runtime_lease = None
    _runtime_cleanup = None
    _runtime_watcher_stop = None
    _runtime_watcher = None
    _runtime_shutdown_requested = None
    _runtime_server_holder = {}
    if (launcher_lease is None) != (launcher_token is None):
        _listen_socket.close()
        raise click.ClickException(
            "Managed launcher state requires both lease and token"
        )
    if launcher_lease is not None and launcher_token is not None:
        import atexit
        import threading

        from .server.runtime_instance import (
            publish_runtime_lease,
            release_runtime_lease,
            start_shutdown_watcher,
        )

        try:
            _runtime_lease = publish_runtime_lease(
                launcher_lease,
                token=launcher_token,
                agents_dir=agents_dir,
                host=host,
                port=port,
            )
        except (OSError, ValueError) as exc:
            _listen_socket.close()
            raise click.ClickException(
                "Cannot initialize managed launcher state "
                f"({type(exc).__name__})"
            ) from None

        def _cleanup_runtime_lease() -> None:
            release_runtime_lease(_runtime_lease)

        _runtime_cleanup = _cleanup_runtime_lease
        atexit.register(_runtime_cleanup)
        _runtime_shutdown_requested = threading.Event()

        def _request_runtime_shutdown() -> None:
            _runtime_shutdown_requested.set()
            server = _runtime_server_holder.get("server")
            if server is not None:
                server.should_exit = True

        _runtime_watcher_stop, _runtime_watcher = start_shutdown_watcher(
            _runtime_lease,
            _request_runtime_shutdown,
        )
    cli_name = resolve_cli_name()
    db_path = resolve_db_path(agents_dir)

    web_svc = DatabaseSessionService(db_path)
    observability_spans_file = _init_observability(agents_dir)
    _setup_provider_session_store()

    # Wire up schedule + SOULBOT_CMD pipeline for web API
    from .server.agent_loader import AgentLoader as _WebLoader
    _web_loader = _WebLoader(agents_dir)
    # docs/05SoulRun 80 C1: an agent that cannot be loaded is left out (SoulRun agents first; see AgentLoader.load_agents)
    _web_agents = _web_loader.load_agents()
    _web_history = _build_history_service(agents_dir)
    for _a in _web_agents.values():
        _inject_history_tool(_a, _web_history)

    web_bus, web_cmd_executor, web_cron, sched_svc, active_hb_store, web_msg_svc = _build_schedule_pipeline(
        agents=_web_agents, session_service=web_svc,
        agents_dir=agents_dir, cli_name=cli_name,
        history_service=_web_history,
    )

    from .runs import SQLiteRunStore, SessionRunManager, resolve_run_db_path

    _retention_raw = os.environ.get("SOULBOT_RUN_RETENTION_DAYS", "30").strip()
    try:
        _run_retention_days = int(_retention_raw)
    except ValueError:
        raise click.ClickException(
            "SOULBOT_RUN_RETENTION_DAYS must be a non-negative integer"
        ) from None
    if _run_retention_days < 0:
        raise click.ClickException(
            "SOULBOT_RUN_RETENTION_DAYS must be a non-negative integer"
        )
    _run_manager = SessionRunManager(
        SQLiteRunStore(resolve_run_db_path(agents_dir)),
        host=host,
        port=port,
        retention_days=_run_retention_days,
    )

    # Auto-start Telegram bot(s)
    # Scan agents, group by TELEGRAM_BOT_TOKEN, start one bridge per token.
    # Agents without a token fall into the root token (from agents_dir/.env).
    _telegram_bridges = []
    if telegram is not False:
        try:
            from .connect.telegram import TelegramBridge
            from .runners import Runner
            from .sessions import DatabaseSessionService

            root_token = _web_loader._root_env.get("TELEGRAM_BOT_TOKEN", "").strip()
            token_groups = _scan_telegram_tokens(_web_loader, root_token)

            enable_tg = telegram if telegram is not None else bool(token_groups)

            if enable_tg and token_groups:
                # Share the web pipeline (bus / cmd_executor / cron /
                # schedule_service) across all Telegram bridges. One cron
                # means no double-fire; one schedule_service means web
                # and telegram see the same in-memory entries. FastAPI's
                # main event loop is the sole CronScheduler owner; Telegram
                # bridges must not start its task from their private loops.
                for token, agent_names in token_groups.items():
                    telegram_config_env = _resolve_telegram_bridge_config_env(
                        _web_loader,
                        agent_names,
                    )
                    svc = DatabaseSessionService(db_path)
                    agents = []
                    for name in agent_names:
                        agent = _web_agents.get(name)
                        if agent is not None:
                            agents.append(agent)
                    if not agents:
                        continue

                    tg_history = _web_history

                    # Shared registry for all agents in this Telegram bridge
                    # The shared registry is live: Runner snapshots the current
                    # Agent at the start of each turn, so API hot reloads also
                    # take effect in already-running Telegram bridges.
                    tg_agents_registry = _web_agents
                    if len(agents) == 1:
                        # Single agent → direct binding
                        agent = agents[0]
                        runner = Runner(
                            agent=agent, app_name=cli_name,
                            session_service=svc,
                            bus=web_bus, cmd_executor=web_cmd_executor,
                            history_service=tg_history,
                            agents_registry=tg_agents_registry,
                        )
                        bridge = TelegramBridge(
                            runner=runner, bot_token=token,
                            session_service=svc, bus=web_bus,
                            history_service=tg_history,
                            config_env=telegram_config_env,
                            run_manager=_run_manager,
                        )
                        bridge.start_in_thread()
                        _telegram_bridges.append(bridge)
                        click.echo(
                            f"Telegram Bot starting in background for agent: {agent.name}"
                        )
                    else:
                        # Multi-agent → routing mode
                        runners = {}
                        for agent in agents:
                            runners[agent.name] = Runner(
                                agent=agent, app_name=cli_name,
                                session_service=svc,
                                bus=web_bus, cmd_executor=web_cmd_executor,
                                history_service=tg_history,
                                agents_registry=tg_agents_registry,
                            )
                        first_name = agents[0].name
                        bridge = TelegramBridge(
                            runner=runners[first_name],
                            bot_token=token,
                            session_service=svc,
                            runners=runners,
                            default_agent=first_name,
                            bus=web_bus,
                            history_service=tg_history,
                            config_env=telegram_config_env,
                            run_manager=_run_manager,
                        )
                        bridge.start_in_thread()
                        _telegram_bridges.append(bridge)
                        names = ", ".join(runners.keys())
                        click.echo(
                            f"Telegram Bot starting in background (multi-agent): {names}"
                        )
            elif telegram is True:
                click.echo(
                    "Warning: --telegram enabled but no TELEGRAM_BOT_TOKEN found",
                    err=True,
                )
        except ImportError:
            if telegram is True:
                click.echo(
                    "Warning: python-telegram-bot not installed. "
                    "Install with: pip install 'python-telegram-bot>=20.0'",
                    err=True,
                )
        except Exception as e:
            click.echo(
                f"Warning: Failed to start Telegram bot: {public_exception_summary(e)}",
                err=True,
            )

    # Create heartbeat store for web API (fallback if no Telegram pipeline)
    if active_hb_store is None:
        from .scheduler.heartbeat_store import HeartbeatStore as _HBStore
        _data_dir = Path(agents_dir) / "data" if agents_dir else Path(".")
        _data_dir.mkdir(exist_ok=True)
        active_hb_store = _HBStore(str(_data_dir / "heartbeat.db"))

    app = create_app(
        agents_dir=agents_dir, dev_ui=True,
        agents=_web_agents,
        session_service=web_svc,
        history_service=_web_history,
        observability_spans_file=observability_spans_file,
        schedule_service=sched_svc,
        message_service=web_msg_svc,
        heartbeat_store=active_hb_store,
        cli_name=cli_name,
        bus=web_bus, cmd_executor=web_cmd_executor,
        cron=web_cron,
        run_manager=_run_manager,
        close_run_manager_on_shutdown=True,
        runtime_host=host,
        runtime_port=port,
    )

    # Frontend source inspection, build and watch are all opt-in so normal Web
    # startup remains read-only with respect to the frontend workspace.
    _auto_build_frontend(watch=frontend_watch)

    click.echo(f"Starting SoulBot Dev UI at http://{host}:{port}")
    click.echo(f"Agents directory: {Path(agents_dir).resolve()}")

    # Suppress uvicorn's "ASGI callable returned without completing response"
    # on shutdown. This fires for long-lived SSE connections because
    # sse-starlette's EventSourceResponse never sends http.response.end
    # (streaming responses don't have a "complete" state). Source:
    # uvicorn/protocols/http/h11_impl.py:423. Cosmetic-only; the actual
    # shutdown is clean.
    #
    # We inject the filter via uvicorn's log_config rather than calling
    # addFilter on the module-level logger, so the filter is attached to
    # the handler itself — which means it runs regardless of which logger
    # emits the record (uvicorn.error, uvicorn, etc.) and survives any
    # logging reconfiguration inside uvicorn.
    from uvicorn.config import LOGGING_CONFIG as _UV_LOGGING_CONFIG
    import copy as _copy
    _log_config = _copy.deepcopy(_UV_LOGGING_CONFIG)
    # Register a filter instance factory; attach it to both "default"
    # (stderr) and "access" (stdout) handlers — belt-and-suspenders so
    # the noise is caught regardless of which logger emits the record.
    _log_config.setdefault("filters", {})["sse_shutdown_noise"] = {
        "()": __name__ + "._build_sse_noise_filter",
    }
    for _h in ("default", "access"):
        _log_config["handlers"][_h].setdefault("filters", []).append(
            "sse_shutdown_noise",
        )

    # timeout_graceful_shutdown: safety net for long-lived SSE connections.
    # After 5s, uvicorn force-closes remaining connections instead of
    # waiting indefinitely.
    #
    # access_log=False: suppress per-request access logs (would otherwise
    # spam INFO lines for every SSE poll / static asset / session query).
    # Server lifecycle (startup/shutdown) and errors/warnings are still
    # logged via the "default" handler on uvicorn / uvicorn.error loggers.
    # Use the Config/Server form (equivalent to
    # uvicorn.run) so we can expose `server.should_exit` to the Runner — uvicorn
    # captures Ctrl+C and defers it; the Runner's checkpoint-recovery wait checks
    # this flag and stops an Engine-authorized resume instead of fighting the user.
    _uv_config = uvicorn.Config(
        app,
        host=host,
        port=port,
        timeout_graceful_shutdown=5,
        log_config=_log_config,
        access_log=False,
    )
    _uv_server = _build_prebound_uvicorn_server(_uv_config)
    _runtime_server_holder["server"] = _uv_server
    if (
        _runtime_shutdown_requested is not None
        and _runtime_shutdown_requested.is_set()
    ):
        _uv_server.should_exit = True
    from .runners import runner as _runner_mod
    _previous_shutdown_check = _runner_mod.set_shutdown_check(
        lambda: _uv_server.should_exit
    )
    try:
        _uv_server.run(sockets=[_listen_socket])
    finally:
        for _bridge in _telegram_bridges:
            try:
                _bridge.stop()
            except Exception as exc:
                logger.warning(
                    "Failed to stop Telegram bridge cleanly: %s",
                    public_exception_summary(exc),
                )
        try:
            asyncio.run(_run_manager.shutdown())
        except Exception as exc:
            logger.warning(
                "Failed to stop Session run manager cleanly: %s",
                public_exception_summary(exc),
            )
        _runner_mod.set_shutdown_check(_previous_shutdown_check)
        _listen_socket.close()
        if _runtime_watcher_stop is not None:
            _runtime_watcher_stop.set()
        if _runtime_watcher is not None:
            _runtime_watcher.join(timeout=1)
        if _runtime_cleanup is not None:
            _runtime_cleanup()
            atexit.unregister(_runtime_cleanup)


# ---------------------------------------------------------------------------
# soulbotapi_server
# ---------------------------------------------------------------------------


@main.command()
@click.option("--agents-dir", required=True, help="Directory containing agent modules")
@click.option("--host", default="127.0.0.1", help="Bind host")
@click.option("--port", default=2026, type=click.IntRange(1, 65535), help="Bind port")
def api_server(agents_dir: str, host: str, port: int):
    """Start the API server (no dev UI)."""
    _configure_runtime_agents_dir(agents_dir)
    _load_dotenv_hierarchical(agents_dir)
    _require_authenticated_remote_bind(host)

    import uvicorn
    from .server.api_server import create_app
    from .server.agent_loader import AgentLoader
    from .sessions import DatabaseSessionService
    from .sessions.constants import resolve_cli_name, resolve_db_path

    _listen_socket = _reserve_server_socket(host, port)
    cli_name = resolve_cli_name()
    db_path = resolve_db_path(agents_dir)
    observability_spans_file = _init_observability(agents_dir)
    _setup_provider_session_store()

    svc = DatabaseSessionService(db_path)
    history_service = _build_history_service(agents_dir)
    loader = AgentLoader(agents_dir)
    agents = loader.load_agents()   # docs/05SoulRun 80 C1: an agent that cannot be loaded is left out, its reason kept
    for agent in agents.values():
        _inject_history_tool(agent, history_service)

    bus, cmd_executor, cron, schedule_service, heartbeat_store, message_service = (
        _build_schedule_pipeline(
            agents=agents,
            session_service=svc,
            agents_dir=agents_dir,
            cli_name=cli_name,
            history_service=history_service,
        )
    )
    app = create_app(
        agents_dir=agents_dir,
        agents=agents,
        session_service=svc,
        history_service=history_service,
        observability_spans_file=observability_spans_file,
        schedule_service=schedule_service,
        message_service=message_service,
        heartbeat_store=heartbeat_store,
        cli_name=cli_name,
        dev_ui=False,
        bus=bus,
        cmd_executor=cmd_executor,
        cron=cron,
    )
    click.echo(f"Starting SoulBot API Server at http://{host}:{port}")
    # Like Web mode, avoid access logs containing session identifiers or query strings.
    _uv_server = _build_prebound_uvicorn_server(
        uvicorn.Config(app, host=host, port=port, access_log=False)
    )
    from .runners import runner as _runner_mod
    _previous_shutdown_check = _runner_mod.set_shutdown_check(
        lambda: _uv_server.should_exit
    )
    try:
        _uv_server.run(sockets=[_listen_socket])
    finally:
        _runner_mod.set_shutdown_check(_previous_shutdown_check)
        _listen_socket.close()


# ---------------------------------------------------------------------------
# soulbot telegram
# ---------------------------------------------------------------------------


@main.command()
@click.argument("agent_path")
def telegram(agent_path: str):
    """Run a Telegram bot for an agent (Long Polling).

    AGENT_PATH is a directory containing agent.py and .env with TELEGRAM_BOT_TOKEN.
    """
    import os

    agent_dir = Path(agent_path).resolve()
    _load_dotenv_checked(agent_dir)

    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not bot_token:
        click.echo(
            "Error: TELEGRAM_BOT_TOKEN not set. "
            "Add it to your agent's .env file.",
            err=True,
        )
        sys.exit(1)

    # Determine agents_dir and agent_name
    if (agent_dir / "agent.py").exists() or (agent_dir / "__init__.py").exists():
        agents_dir = agent_dir.parent
        agent_name = agent_dir.name
    else:
        click.echo(f"Error: Cannot find agent at '{agent_path}'", err=True)
        sys.exit(1)

    _configure_runtime_agents_dir(agents_dir)

    # Load shared .env from agents_dir (agent-level already loaded above)
    _load_dotenv_checked(agents_dir)

    try:
        from .connect.telegram import TelegramBridge
    except ImportError:
        click.echo(
            "Error: python-telegram-bot is required. "
            "Install with: pip install 'python-telegram-bot>=20.0'",
            err=True,
        )
        sys.exit(1)

    from .server.agent_loader import AgentLoader
    from .runners import Runner
    from .sessions import DatabaseSessionService
    from .sessions.constants import resolve_cli_name, resolve_db_path
    from .runs import SQLiteRunStore, SessionRunManager, resolve_run_db_path

    cli_name = resolve_cli_name()
    db_path = resolve_db_path(str(agents_dir))

    try:
        loader = AgentLoader(agents_dir)
        agent = loader.load_agent(agent_name)
    except (FileNotFoundError, AttributeError, TypeError) as e:
        click.echo(f"Error loading agent: {public_exception_summary(e)}", err=True)
        sys.exit(1)

    # Enable logging so users can see activity
    import logging
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    click.echo(f"Agent: {agent.name}")
    click.echo(f"Model: {agent.model or 'default'}")
    click.echo("Starting Telegram Bot (Long Polling)...")

    svc = DatabaseSessionService(db_path)
    tg_history = _build_history_service(str(agents_dir))
    _setup_provider_session_store()
    _inject_history_tool(agent, tg_history)

    # Wire up the schedule pipeline
    bus, cmd_executor, cron, sched_svc, hb_store, _msg_svc = _build_schedule_pipeline(
        agents={agent.name: agent}, session_service=svc,
        agents_dir=str(agents_dir), cli_name=cli_name,
        history_service=tg_history,
    )

    runner = Runner(
        agent=agent, app_name=cli_name, session_service=svc,
        bus=bus, cmd_executor=cmd_executor,
        history_service=tg_history,
        agents_registry={agent.name: agent},
    )
    _retention_raw = os.environ.get("SOULBOT_RUN_RETENTION_DAYS", "30").strip()
    try:
        _run_retention_days = int(_retention_raw)
    except ValueError:
        raise click.ClickException(
            "SOULBOT_RUN_RETENTION_DAYS must be a non-negative integer"
        ) from None
    if _run_retention_days < 0:
        raise click.ClickException(
            "SOULBOT_RUN_RETENTION_DAYS must be a non-negative integer"
        )
    run_manager = SessionRunManager(
        SQLiteRunStore(resolve_run_db_path(agents_dir)),
        retention_days=_run_retention_days,
    )
    _startup_callbacks = [cron.start, run_manager.start]
    _shutdown_callbacks = [cron.stop, run_manager.shutdown]
    if _msg_svc is not None:
        _startup_callbacks.append(_msg_svc.restore)
        _shutdown_callbacks.append(_msg_svc.close)
    bridge = TelegramBridge(
        runner=runner, bot_token=bot_token, session_service=svc,
        bus=bus, on_startup=_startup_callbacks,
        on_shutdown=_shutdown_callbacks,
        history_service=tg_history,
        run_manager=run_manager,
    )

    # The supervised bridge retries transient bootstrap failures while this
    # Telegram-only command waits for it. Web mode uses the same supervisor but
    # does not wait, so its HTTP service starts independently.
    bridge.start_in_thread()
    try:
        while bridge.wait(timeout=1):
            pass
        if bridge.connection_state == "OFFLINE":
            raise click.ClickException(
                "Telegram Bot could not connect after the configured startup retries"
            )
    except KeyboardInterrupt:
        bridge.stop()
        click.echo("\nTelegram Bot stopped.")


# ---------------------------------------------------------------------------
# soulbot create
# ---------------------------------------------------------------------------


@main.command()
@click.argument("name")
@click.option("--template", "-t", default="basic",
              type=click.Choice(["basic"]),
              help="Agent template: basic (SoulRun Agent skeleton; empty AIAP/AISP indexes)")
@click.option("--output-dir", default=".", help="Where to create the agent directory")
def create(name: str, template: str, output_dir: str):
    """Scaffold a new agent project from template."""
    from soulbot.templates import scaffold_agent

    try:
        target = scaffold_agent(name, template, Path(output_dir))
    except ValueError as exc:
        click.echo(f"Error: {public_exception_summary(exc)}", err=True)
        sys.exit(1)
    except FileExistsError as exc:
        click.echo(f"Error: {public_exception_summary(exc)}", err=True)
        sys.exit(1)
    except Exception as exc:
        click.echo(f"Error creating agent: {public_exception_summary(exc)}", err=True)
        sys.exit(1)

    click.echo(f"Created agent project: {target} (template: {template})")
    click.echo(f"\nRun it with: python -m soulbot run {target}")


# ---------------------------------------------------------------------------
# History service + provider session store factory
# ---------------------------------------------------------------------------


def _build_history_service(agents_dir: str | None = None):
    """Create a SqliteChatHistoryService in agents_dir/data/.

    Returns a :class:`SqliteChatHistoryService` instance.
    """
    from pathlib import Path
    from .history import SqliteChatHistoryService

    if agents_dir:
        data_dir = Path(agents_dir) / "data"
        data_dir.mkdir(exist_ok=True)
        db_path = str(data_dir / "soulbot_history.db")
    else:
        db_path = "soulbot_history.db"
    return SqliteChatHistoryService(db_path)


def _inject_history_tool(agent, history_service) -> None:
    """Add search_history tool to *agent*.

    Skips agents without a ``tools`` attribute (e.g. SequentialAgent).
    """
    from .tools.history_tool import inject_history_tool

    inject_history_tool(agent, history_service)


def _init_observability(agents_dir: str | None) -> Path | None:
    """Initialize OTel observability with spans file under {agents_dir}/data/.

    Soft-fail if the ``observability`` extras (opentelemetry-* packages) are
    not installed — SoulBot continues to run without OTel in that case.
    Invalid OTel runtime settings fail startup with an actionable CLI error.
    Mirrors the location pattern used by ``_build_history_service`` so spans
    sit next to ``soulbot_history.db``.

    Resolution order for spans file path:
        1. ``SOULBOT_SPANS_FILE`` env var (highest priority)
        2. ``{agents_dir}/data/_spans.jsonl`` (this function's default)
        3. ``data/_spans.jsonl`` (otel_setup module default)

    Returns the selected Host path for the API reader. Registers ``atexit``
    shutdown so spans flush on Ctrl+C / normal exit.
    """
    import atexit

    from .server.agent_loader import _ENV_OVERLAY_LOCK
    from .server.api_server import resolve_host_spans_file

    try:
        from .observability import init_otel, shutdown_otel
    except ImportError:
        click.echo(
            "OTel observability skipped — install with: "
            "pip install -e \".[observability]\""
        )
        return resolve_host_spans_file(agents_dir)

    data_dir = Path(agents_dir) / "data" if agents_dir else None
    if data_dir is not None:
        data_dir.mkdir(exist_ok=True)
    with _ENV_OVERLAY_LOCK:
        spans_file = resolve_host_spans_file(agents_dir)
        try:
            init_otel(spans_file=str(spans_file) if spans_file is not None else None)
        except ValueError as exc:
            raise click.ClickException(
                f"Invalid observability configuration: {exc}"
            ) from None
    atexit.register(shutdown_otel, timeout_millis=5000)

    # doc 292: park the ACP stream-boundary trace beside the spans file so the
    # two diagnostics live together. Set SOULBOT_ACP_STREAM_TRACE=0 to disable.
    if data_dir is not None:
        os.environ.setdefault(
            "SOULBOT_ACP_STREAM_TRACE", str(data_dir / "_acp_stream_trace.jsonl")
        )

    # Enable ACP subprocess OTel context propagation by default
    # when OTel is initialized. Users can still override to 0 via env var to
    # opt out (e.g. for perf-sensitive non-observability runs).
    os.environ.setdefault("SOULBOT_OTEL_PROPAGATE_ACP", "1")

    click.echo("OTel observability enabled")
    return spans_file


def _setup_provider_session_store() -> None:
    """Create and inject ProviderSessionStore into ACPLlm for session reuse."""
    from soulacp import ProviderSessionStore
    from .models.acp_llm import ACPLlm

    prov_store = ProviderSessionStore()
    ACPLlm.set_provider_session_store(prov_store)


# ---------------------------------------------------------------------------
# Schedule pipeline wiring
# ---------------------------------------------------------------------------


def _build_schedule_pipeline(
    agents: dict,
    session_service: "object",
    agents_dir: str | None = None,
    cli_name: str | None = None,
    history_service: "object | None" = None,
) -> tuple:
    """Create EventBus + CronScheduler + CommandExecutor + ScheduleService + HeartbeatStore.

    Args:
        agents_dir: Base directory for schedule store file.
        cli_name: CLI name to use as app_name in Runners.

    Returns ``(bus, cmd_executor, cron, schedule_service, heartbeat_store, message_service)``
    ready to inject into Runner, TelegramBridge, and the API server.
    The two background services expose one registry-bound activity owner so
    create_app can fence their admission against Agent resource deletion.
    """
    from .bus.event_bus import EventBus
    from .commands.executor import CommandExecutor
    from .messaging import AgentMessageService, SqliteMessageStore
    from .scheduler.cron import CronScheduler
    from .scheduler.heartbeat_store import HeartbeatStore
    from .scheduler.schedule_service import ScheduleService
    from .scheduler.sqlite_store import SqliteScheduleStore
    from .sessions.constants import DEFAULT_USER_ID

    bus = EventBus()
    cron = CronScheduler(bus=bus)
    cmd_executor = CommandExecutor()

    # Resolve schedule store path — SQLite in data/ directory
    if agents_dir:
        data_dir = Path(agents_dir) / "data"
        data_dir.mkdir(exist_ok=True)
        sched_db_path = str(data_dir / "soulbot_schedules.db")
        # Old JSON path for migration
        old_json = str(Path(agents_dir).resolve() / ".soulbot_schedules.json")
    else:
        sched_db_path = "soulbot_schedules.db"
        old_json = ".soulbot_schedules.json"

    sched_store = SqliteScheduleStore(sched_db_path, migrate_json=old_json)

    # Heartbeat store — independent SQLite for heartbeat execution history
    hb_db_path = str(Path(sched_db_path).parent / "heartbeat.db") if agents_dir else "heartbeat.db"
    heartbeat_store = HeartbeatStore(hb_db_path)

    # runner_factory: (agent_name, message, context) -> AsyncGenerator[Event]
    # Lazily captures runners dict; runners must be created before first cron fire.
    _runners: dict = {}

    async def runner_factory(agent_name, message, context):
        from .runners import Runner

        agent = agents.get(agent_name)
        if not agent:
            _runners.pop(agent_name, None)
            return
        runner = _runners.get(agent_name)
        if runner is None or runner.agent is not agent:
            runner = Runner(
                agent=agent,
                app_name=cli_name or agent.name,
                session_service=session_service,
                bus=bus,
                cmd_executor=cmd_executor,
                history_service=history_service,
                agents_registry=agents,  # full registry for peer discovery
            )
            _runners[agent_name] = runner

        from .input_origin import run_config_from_host_context

        is_heartbeat = (
            isinstance(context, dict)
            and context.get("origin_channel") == "heartbeat"
        )
        if is_heartbeat:
            # Provider sessions are scoped by Agent + user + SoulBot Session.
            # Keep a distinct machine principal as defense in depth so a
            # heartbeat cannot inherit interactive identity if metadata is lost.
            _user_id = _HEARTBEAT_RUNTIME_USER_ID
            _session_id = f"heartbeat_{agent_name}"
        else:
            # User-originated schedules and agent messages return to that user's
            # most recent Session for the target Agent.
            _session_id = f"sched_{agent_name}"  # fallback
            _user_id = DEFAULT_USER_ID
            if isinstance(context, dict):
                candidate_user = context.get("origin_user")
                if isinstance(candidate_user, str) and candidate_user:
                    _user_id = candidate_user
            try:
                _all_sessions = await session_service.list_all_sessions(
                    cli_name or agent_name, _user_id,
                )
                if _all_sessions:
                    _matching_sessions = [
                        session for session in _all_sessions
                        if (session.last_agent or session.agent_name) == agent_name
                    ]
                    if _matching_sessions:
                        _session_id = _matching_sessions[0].id
                else:
                    # Compatibility for third-party backends that still inherit
                    # BaseSessionService.list_all_sessions()'s empty default.
                    _sessions = await session_service.list_sessions(
                        cli_name or agent_name, _user_id, agent_name=agent_name,
                    )
                    if _sessions:
                        _session_id = _sessions[0].id
            except Exception as exc:
                logger.debug(
                    "Failed to resolve recent session; using fallback: %s",
                    public_exception_summary(exc),
                )

        run = runner.run(
            user_id=_user_id,
            session_id=_session_id,
            message=message,
            run_config=run_config_from_host_context(context),
        )
        async with aclosing(run) as events:
            async for event in events:
                yield event

    from .agent_activity import AgentActivityRegistry, BackgroundRunnerFactory
    runner_factory = BackgroundRunnerFactory(runner_factory, AgentActivityRegistry(agents),
                                            on_missing=lambda name: _runners.pop(name, None))

    from .scheduler.heartbeat import empty_heartbeat_skip_reason

    schedule_service = ScheduleService(
        cron=cron, bus=bus, runner_factory=runner_factory,
        store=sched_store,
        heartbeat_store=heartbeat_store,
        heartbeat_preflight=lambda entry: empty_heartbeat_skip_reason(entry, agents.get(entry.to_agent), agents_dir),
    )
    cmd_executor.register_service(
        "schedule",
        schedule_service,
        actions={"add", "list", "get", "cancel", "pause", "resume", "modify"},
    )

    # Agent-to-agent messaging — shares runner_factory with schedule.
    # Disable via SOULBOT_ENABLE_MESSAGING=false for hardened deployments.
    import os as _os
    _enable_msg = _os.environ.get("SOULBOT_ENABLE_MESSAGING", "true").lower()
    message_service = None
    if _enable_msg in ("true", "1", "yes", "on"):
        msg_db_path = (
            str(Path(sched_db_path).parent / "soulbot_messages.db")
            if agents_dir else "soulbot_messages.db"
        )
        msg_store = SqliteMessageStore(msg_db_path)
        message_service = AgentMessageService(
            bus=bus,
            runner_factory=runner_factory,
            store=msg_store,
            is_known_agent=lambda name: name in agents,
        )
        cmd_executor.register_service(
            "message",
            message_service,
            actions={"send", "list", "get", "cancel"},
        )
    else:
        click.echo("Agent messaging disabled (SOULBOT_ENABLE_MESSAGING=false)")

    # On-demand function loading for AISOP flows
    from .commands.flow_service import FlowService
    cmd_executor.register_service(
        "flow",
        FlowService(agent_dir=agents_dir),
        actions={"load_functions"},
    )

    # Retention cron (daily 03:00 local). cleanup() is sync;
    # cron framework supports sync callables. Time-zone note: cron fires at
    # local time, cleanup() computes UTC cutoff — harmless at 30-day
    # granularity. Unify to UTC if RETENTION_DAYS drops below 1 day.
    if message_service is not None:
        from .scheduler.triggers import CronTrigger as _CronTrigger
        cron.add_job(
            "msg_cleanup_daily",
            message_service.cleanup,
            _CronTrigger(hour=3, minute=0),
            replace_existing=True,
        )

    # Restore persisted tasks (cron.start deferred to on_startup)
    restored = schedule_service.restore()
    if restored:
        click.echo(f"Restored {restored} scheduled tasks")

    # Register heartbeat seeds for agents with heartbeat config
    from .scheduler.heartbeat import register_heartbeats

    hb_count, catch_up_ids = register_heartbeats(agents, schedule_service)
    if hb_count:
        click.echo(f"Registered {hb_count} heartbeat seeds")

    # Wrap cron.start + catch-up into a single startup coroutine
    _original_cron_start = cron.start

    if catch_up_ids:
        click.echo(f"Heartbeat catch-up: {len(catch_up_ids)} missed seed(s) will fire on startup")
        pending_catch_ups = list(dict.fromkeys(catch_up_ids))
        catch_up_lock = asyncio.Lock()

        async def _cron_start_with_catch_up():
            await _original_cron_start()
            # FastAPI lifecycle and an embedding host can race to start the
            # same scheduler.  Consume each durable catch-up only after it
            # succeeds so concurrent or repeated start() calls cannot fire it
            # twice, while a failed item remains retryable.
            async with catch_up_lock:
                while pending_catch_ups:
                    entry_id = pending_catch_ups[0]
                    logger.info("Firing heartbeat catch-up: %s", entry_id)
                    await schedule_service.fire_now(entry_id=entry_id)
                    pending_catch_ups.pop(0)

        cron.start = _cron_start_with_catch_up  # type: ignore[assignment]

    return bus, cmd_executor, cron, schedule_service, heartbeat_store, message_service


# ---------------------------------------------------------------------------
# Telegram token scanning
# ---------------------------------------------------------------------------


def _scan_telegram_tokens(
    loader, root_token: str = "",
) -> dict[str, list[str]]:
    """Scan all agents and group by TELEGRAM_BOT_TOKEN.

    Reads tokens directly from the AgentLoader env cache — no agent
    modules are loaded and no ``os.environ`` manipulation is needed.

    Args:
        loader: An AgentLoader instance (provides ``get_agent_env``).
        root_token: The root-level shared bot token.

    Rules:
        - Agent env has its own token (different from root) → grouped by that token
        - Agent env has no token or same as root → falls into root_token group
        - If no root_token and agent has no token → agent is skipped

    Returns:
        ``{token: [agent_name, ...]}``
    """
    token_groups: dict[str, list[str]] = {}
    no_token_names: list[str] = []

    for name in loader.list_agents():
        env = loader.get_agent_env(name)
        agent_token = env.get("TELEGRAM_BOT_TOKEN", "").strip()

        if agent_token and agent_token != root_token:
            # Agent has its own independent token
            token_groups.setdefault(agent_token, []).append(name)
        else:
            # No token, or same as root → shared bot candidate
            no_token_names.append(name)

    # Agents without their own token go into root_token group
    if root_token and no_token_names:
        token_groups.setdefault(root_token, []).extend(no_token_names)

    return token_groups


def _resolve_telegram_bridge_config_env(
    loader,
    agent_names: list[str],
) -> dict[str, str]:
    """Resolve one explicit access policy for agents sharing a bot token.

    Agent environments are intentionally scoped during import, so Web mode
    must pass Telegram access settings to the bridge instead of relying on
    process-wide ``os.environ``. Agents sharing one token also share one bot
    identity and therefore must agree on the access policy.
    """
    if not agent_names:
        raise ValueError("Telegram token group must contain at least one agent")

    from .connect.telegram import _parse_env_flag

    policies: list[tuple[str, dict[str, str]]] = []
    for name in agent_names:
        env = loader.get_agent_env(name)
        policy = {
            key: env.get(key, "").strip()
            for key in _TELEGRAM_BRIDGE_CONFIG_KEYS
        }
        # Treat a missing value and explicit false as the same access policy.
        allow_all_key = "TELEGRAM_ALLOW_ALL_USERS"
        if policy[allow_all_key]:
            allow_all = _parse_env_flag(allow_all_key, config_env=policy)
            policy[allow_all_key] = "true" if allow_all else ""
        policies.append((name, policy))

    baseline = policies[0][1]
    conflicting_keys = sorted(
        key
        for key in _TELEGRAM_BRIDGE_CONFIG_KEYS
        if len({policy[key] for _name, policy in policies}) > 1
    )
    if conflicting_keys:
        names = ", ".join(name for name, _policy in policies)
        keys = ", ".join(conflicting_keys)
        raise ValueError(
            "Agents sharing one TELEGRAM_BOT_TOKEN must use identical "
            f"Telegram access settings ({keys}); agents: {names}"
        )

    return {key: value for key, value in baseline.items() if value}
