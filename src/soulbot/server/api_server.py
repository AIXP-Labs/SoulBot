"""FastAPI API Server for SoulBot agents.

Provides HTTP endpoints for running agents, managing sessions,
and serving the dev web UI.
"""

from __future__ import annotations

import base64
import binascii
import logging
import os
import shutil
import stat
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

# CRITICAL: import at module top, not inside handlers.
# sse_starlette monkey-patches uvicorn's Server.handle_exit on import
# (sse_starlette/sse.py:52-53) so SSE streams can cooperate with Ctrl+C.
# If imported lazily (first request), the patch runs AFTER uvicorn has
# already bound its signal handler to the original handle_exit — the
# patch never takes effect → Ctrl+C hangs on open SSE connections.
import sse_starlette.sse as _sse_starlette  # noqa: F401

from .. import __version__
from .._json import loads_strict
from ..agent_activity import AgentActivityRegistry, resolve_agent_activity
from ..agents.base_agent import BaseAgent
from ..bus.event_bus import EventBus
from ..observability.span_reader import read_spans_jsonl, sanitize_span_for_api
from ..privacy import public_exception_summary
from ..runners import Runner
from ..sessions.base_session_service import BaseSessionService
from .agent_loader import (
    AgentHostBindingRequiredError,
    AgentLoader,
    _ENV_OVERLAY_LOCK,
    agent_load_errors,
    load_error_record,
    validate_agent_registration,
)
from .app_state import ServerRuntime
from .env_secrets import atomic_write_text, mask_env_content, merge_redacted_env
from .lifecycle import (
    register_acp_pool_shutdown,
    register_cron_lifecycle,
    register_event_bus_owner,
    register_run_manager_lifecycle,
    run_blocking_to_completion,
)
from .middleware import (
    HostAuthorityMiddleware,
    RequestBodyLimitMiddleware,
    SecurityHeadersMiddleware,
    UnsafeOriginMiddleware,
    check_api_key,
    validate_api_key_config,
)
from .routes import (
    StoreRouteLimits,
    create_agent_router,
    create_engine_actions_router,
    create_engine_view_router,
    create_observability_router,
    create_runtime_service_routes,
    create_session_router,
    create_store_routes,
    create_system_router,
)
from .routes.models import (
    AddAispFromLibraryRequest as AddAispFromLibraryRequest,
    AddFromLibraryRequest as AddFromLibraryRequest,
    AddRepoRequest as AddRepoRequest,
    CreateAgentRequest as CreateAgentRequest,
    CreateSessionRequest as CreateSessionRequest,
    DeleteAisopRequest as DeleteAisopRequest,
    DownloadAispRequest as DownloadAispRequest,
    DownloadFromStoreRequest as DownloadFromStoreRequest,
    EnvUpdateRequest as EnvUpdateRequest,
    InstallAispRequest as InstallAispRequest,
    InstallFromStoreRequest as InstallFromStoreRequest,
    RemoveRepoRequest as RemoveRepoRequest,
    RunAgentRequest as RunAgentRequest,
)
from .routes.sessions import (
    _enqueue_session_stream_event as _enqueue_session_stream_event,
    _extract_message as _extract_route_message,
    _matches_session_stream as _matches_session_stream,
)
from .store_client import (
    MAX_STORE_LISTING_ITEMS,
    copy_local_package_dir,
    download_store_dir,
    fetch_json,
    fetch_text,
    github_urls,
    validate_github_repo,
    validate_package_name,
)

# ---------------------------------------------------------------------------
# Request / Response models
# ---------------------------------------------------------------------------

MAX_API_MESSAGE_BYTES = 100_000
MAX_API_MESSAGE_PARTS = 100
MAX_API_REQUEST_BYTES = 1024 * 1024
MAX_API_NAME_CHARS = 128
MAX_API_ID_CHARS = 256
MAX_API_PATH_CHARS = 1024
MAX_API_TITLE_CHARS = 500
MAX_API_REPO_CHARS = 256
MAX_SESSION_STREAM_QUEUE = 32
MAX_OBSERVABILITY_READ_BYTES = 8 * 1024 * 1024
MAX_OBSERVABILITY_SPANS = 10_000
MAX_STORE_REPOS = 50
MAX_STORE_REPOS_FILE_BYTES = 64 * 1024
MAX_STORE_CACHE_ENTRIES = 16
MAX_STORE_INFLIGHT_LISTINGS = 16
MAX_STORE_LISTING_SECONDS = 120.0
MAX_STORE_LOCAL_METADATA_BYTES = 1024 * 1024
MAX_STORE_NAME_CHARS = 256
MAX_STORE_VERSION_CHARS = 64
MAX_STORE_SUMMARY_CHARS = 1000
MAX_STORE_TAG_CHARS = 128
MAX_STORE_METADATA_LIST_ITEMS = 20
MAX_STORE_METADATA_LIST_ITEM_CHARS = 256
MAX_BLUEPRINT_SCAN_BYTES = 2 * 1024 * 1024
MAX_BLUEPRINT_SCAN_TOTAL_BYTES = 32 * 1024 * 1024
MAX_BLUEPRINT_SCAN_ENTRIES = 10_000
MAX_BLUEPRINT_SCAN_FILES = 2_000
MAX_BLUEPRINT_SCAN_CONCURRENCY = 4

logger = logging.getLogger(__name__)


def _validate_api_id(value: str, label: str) -> None:
    """Reject identifiers that cannot be represented by the HTTP API."""
    if not value or len(value) > MAX_API_ID_CHARS or not value.isprintable():
        raise HTTPException(
            400,
            f"Invalid {label}: must be 1-{MAX_API_ID_CHARS} printable characters",
        )
    if "/" in value:
        raise HTTPException(400, f"Invalid {label}: '/' is not allowed")


# ---------------------------------------------------------------------------
# Server factory
# ---------------------------------------------------------------------------


STATIC_DIR = Path(__file__).parent / "static"


def resolve_host_spans_file(agents_dir: str | Path | None) -> Path | None:
    """Snapshot the Host path outside any temporary Agent environment overlay."""
    with _ENV_OVERLAY_LOCK:
        configured = os.environ.get("SOULBOT_SPANS_FILE")
    if configured:
        return Path(configured).absolute()
    if agents_dir is not None:
        return Path(agents_dir).resolve() / "data" / "_spans.jsonl"
    return None


def create_app(
    *,
    agents_dir: str | Path | None = None,
    agents: dict[str, BaseAgent] | None = None,
    session_service: BaseSessionService | None = None,
    history_service: object | None = None,
    schedule_service: object | None = None,
    message_service: object | None = None,
    heartbeat_store: object | None = None,
    cli_name: str | None = None,
    dev_ui: bool = True,
    bus: EventBus | None = None,
    cmd_executor: object | None = None,
    cron: object | None = None,
    run_manager: object | None = None,
    close_run_manager_on_shutdown: bool = True,
    runtime_host: str | None = None,
    runtime_port: int | None = None,
    aiqp_host: object | None = None,
    agent_activity: AgentActivityRegistry | None = None,
    observability_spans_file: str | Path | None = None,
) -> FastAPI:
    """Create a FastAPI application wired with agent runners.

    Args:
        agents_dir: Directory to discover agents from.
        agents: Optional mutable ``{name: agent}`` runtime registry. It may be
            combined with *agents_dir* so CRUD endpoints can update the same
            registry used by schedulers and message dispatch. Registration
            names must match Agent.name; invalid entries are diagnosed by the
            loader, or rejected explicitly when no loader is configured.
        session_service: Session backend (defaults to DatabaseSessionService).
        history_service: Optional chat-history backend shared by every Runner.
        schedule_service: Optional ScheduleService for schedule query endpoints.
        agent_activity: Optional explicit activity owner. Known CLI schedule/message
            factories are joined automatically and must share the actual Agent registry.
        cli_name: CLI identity for session grouping.
        dev_ui: Whether to mount the dev web UI at ``/dev-ui``.
        observability_spans_file: Host path already selected by the launcher, if available.
    """
    app = FastAPI(title="SoulBot API Server", version=__version__)
    spans_file = (
        resolve_host_spans_file(agents_dir)
        if observability_spans_file is None
        else Path(observability_spans_file).absolute()
    )

    cors_origins = [
        origin.strip()
        for origin in os.environ.get(
            "SOULBOT_CORS_ORIGINS",
            "http://127.0.0.1:5173,http://localhost:5173",
        ).split(",")
        if origin.strip()
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=[
            "X-SoulBot-Scan-Metadata-Version",
            "X-SoulBot-Scan-Truncated",
            "X-SoulBot-Scan-Truncation-Reasons",
            "X-SoulBot-Run-Id",
        ],
    )

    expected_api_key = validate_api_key_config(os.environ.get("SOULBOT_API_KEY", ""))

    @app.middleware("http")
    async def api_key_auth(request: Request, call_next):
        """Protect every API surface when ``SOULBOT_API_KEY`` is configured."""
        if not expected_api_key or request.method == "OPTIONS":
            return await call_next(request)

        provided = request.headers.get("X-SoulBot-API-Key", "")
        if not provided:
            authorization = request.headers.get("Authorization", "")
            scheme, separator, value = authorization.partition(" ")
            if separator and scheme.lower() == "bearer":
                provided = value
            elif separator and scheme.lower() == "basic":
                try:
                    decoded = base64.b64decode(value, validate=True).decode("utf-8")
                    username, colon, password = decoded.partition(":")
                    if colon and username == "soulbot":
                        provided = password
                except (binascii.Error, UnicodeDecodeError, ValueError):
                    provided = ""
        if not check_api_key(provided, expected_api_key):
            return JSONResponse(
                status_code=401,
                content={"detail": "Invalid or missing API key"},
                headers={"WWW-Authenticate": 'Basic realm="SoulBot", Bearer'},
            )
        return await call_next(request)

    app.add_middleware(
        RequestBodyLimitMiddleware,
        max_body_bytes=MAX_API_REQUEST_BYTES,
    )
    app.add_middleware(UnsafeOriginMiddleware, allowed_origins=cors_origins,
                       bind_host=runtime_host, bind_port=runtime_port)
    allowed_hosts_raw = os.environ.get('SOULBOT_ALLOWED_HOSTS', '').strip()
    allowed_hosts = [value.strip() for value in allowed_hosts_raw.split(',')] if allowed_hosts_raw else None
    HostAuthorityMiddleware.validate_allowed_hosts(allowed_hosts)
    app.add_middleware(
        HostAuthorityMiddleware, bind_host=runtime_host, bind_port=runtime_port,
        allowed_hosts=allowed_hosts,
    )
    app.add_middleware(SecurityHeadersMiddleware)
    if aiqp_host is not None:
        from ..integrations.aiqp import AIQPOutputMiddleware

        app.add_middleware(AIQPOutputMiddleware)

    register_event_bus_owner(app, bus)
    register_cron_lifecycle(app, cron, schedule_service=schedule_service)

    # ---- Shared state ---------------------------------------------------
    if session_service is None:
        from ..sessions.constants import resolve_db_path
        from ..sessions.database_session_service import DatabaseSessionService
        session_service = DatabaseSessionService(resolve_db_path())
    svc = session_service

    if run_manager is None:
        from ..runs import SQLiteRunStore, SessionRunManager, resolve_run_db_path

        if agents_dir is not None:
            run_db_path: str | Path = resolve_run_db_path(agents_dir)
            enable_run_heartbeat = True
        else:
            session_db_path = getattr(svc, "db_path", ":memory:")
            if session_db_path == ":memory:":
                run_db_path = ":memory:"
            else:
                session_path = Path(session_db_path)
                run_db_path = session_path.with_name(
                    f"{session_path.stem}_runs{session_path.suffix or '.db'}"
                )
            enable_run_heartbeat = False
        retention_raw = os.environ.get("SOULBOT_RUN_RETENTION_DAYS", "30").strip()
        try:
            retention_days = int(retention_raw)
        except ValueError as exc:
            raise ValueError("SOULBOT_RUN_RETENTION_DAYS must be an integer") from exc
        run_manager = SessionRunManager(
            SQLiteRunStore(run_db_path),
            host=runtime_host,
            port=runtime_port,
            retention_days=retention_days,
            enable_heartbeat=enable_run_heartbeat,
        )
    register_run_manager_lifecycle(
        app,
        run_manager,
        close_on_shutdown=close_run_manager_on_shutdown,
    )

    # Resolve cli_name for runner app_name
    _cli_name = cli_name

    # Save for agent CRUD endpoints
    _agents_dir: Path | None = Path(agents_dir).resolve() if agents_dir else None
    # 04 series doc 262 A (the alpha.105 incident, 04 series doc 261): THIS app's engines, {runner name: engine dir}. The loader fills
    # it as it attaches the engine hooks; the startup scan / poster / resumer / supply waiter read it and never the process-global
    # engine_hooks._ENGINE_DIRS (engine_dir_for: reference expansion, the turn-time host text / timeline writes, the stop-action
    # routes - keyed by agent name, the same engine in a single-app process), which a test or another app in the same process may
    # have written.
    _engine_dirs: dict[str, Path] = {}
    _loader: AgentLoader | None = AgentLoader(_agents_dir, engine_dirs=_engine_dirs) if _agents_dir else None

    runners: dict[str, Runner] = {}

    # Collect all agents FIRST so every Runner gets the full registry
    # for peer-discovery via agents_registry (message.send to_agent list).
    _loaded_agents: dict[str, BaseAgent] = agents if agents is not None else {}
    supplied_names = set(_loaded_agents)
    for name, agent in list(_loaded_agents.items()):
        try:
            validate_agent_registration(name, agent)
            # Without a Loader there is no directory from which to attach a
            # binding. Only this Agent's explicit Host binding can admit it.
            if _loader is None and agent.engine_backend == 'soulrun' and agent._engine_data_root is None:
                raise AgentHostBindingRequiredError()
        except agent_load_errors() as exc:
            if _loader is None:
                raise
            _loaded_agents.pop(name)
            _loader.load_errors[name] = load_error_record(exc)
    if _loader is not None:
        # docs/05SoulRun 80 C1: an agent that cannot be loaded here (ENGINE_NAME_CLASH beside SoulRun agents, a broken
        # module, ...) is left out and its reason kept (GET /agents/load-errors); the host starts with the others.
        _loaded_agents.update(_loader.load_agents(skip=supplied_names))
        # agents handed in already loaded (the CLI loads them with its own AgentLoader before create_app): their engine is the
        # one under THIS app's agents directory, by the loader's own rule (engine_dir_of) - never looked up in the process registry
        from ..engine_hooks import engine_dir_of  # noqa: PLC0415 - avoid an import cycle at module load

        for name in list(_loaded_agents):
            if name in _engine_dirs:
                continue
            if _loaded_agents[name].engine_backend == 'soulrun':
                try:
                    _loaded_agents[name] = _loader.bind_engine(name, _loaded_agents[name])
                except agent_load_errors() as exc:      # C1: left out like an agent that could not be loaded
                    _loaded_agents.pop(name)
                    _loader.load_errors[name] = load_error_record(exc)
                continue
            try:
                engine_dir = engine_dir_of(_loader.get_agent_dir(name), backend=_loaded_agents[name].engine_backend)
            except (OSError, ValueError):   # a name the loader would not serve from this directory
                continue
            if engine_dir is not None:
                _engine_dirs[name] = engine_dir

    runtime = ServerRuntime(
        agents_dir=_agents_dir,
        loader=_loader,
        session_service=svc,
        cli_name=_cli_name,
        loaded_agents=_loaded_agents,
        runners=runners,
        bus=bus,
        cmd_executor=cmd_executor,
        history_service=history_service,
        run_manager=run_manager,
        runner_factory=Runner,
        aiqp_host=aiqp_host,
        engine_dirs=_engine_dirs,   # doc 262 A: the loader's dict itself, so create / reload / delete keep it current
    )
    runtime.agent_activity = resolve_agent_activity(
        _loaded_agents, agent_activity, schedule_service, message_service,
    )
    for name, agent in _loaded_agents.items():
        runtime.prepare_agent(agent)
        runners[name] = runtime.build_runner(name, agent)

    # Internal runtime references let other in-process entry points share the
    # exact registry instead of loading a second, stale copy of every Agent.
    app.state.soulbot_agents = _loaded_agents
    app.state.soulbot_runners = runners
    app.state.soulbot_runtime = runtime
    app.state.soulbot_run_manager = run_manager
    from ..engine_hooks import build_interrupted_runs_resumer, build_startup_question_poster, release_supply_waiter, scan_interrupted_runs_sync, set_supply_waiter  # noqa: PLC0415 - H3 (04 series doc 131) / alpha.105 (doc 259)
    from ..supply_wait import SupplyWaiter  # noqa: PLC0415

    # alpha.105 (04 series doc 259 §1, doc 258 §2): the cache part of the interrupted-run scan runs HERE, synchronously, before any
    # request can be served (create_app returns before uvicorn starts; the test suite's ASGITransport clients need no lifespan for it);
    # it considers only caches created before this instance started. What needs the event loop is a startup handler, which uvicorn
    # awaits before it listens: SOULBOT_RESUME_INTERRUPTED_RUNS=false posts the restart questions; =true re-enters the runs (H3 as
    # today) and the waiter takes over the runs whose supply wait was pending. All four read runtime.engine_dirs - THIS app's engines
    # under THIS agents directory (04 series doc 262 A + C) - never the process registry.
    # 04 series doc 262 A2: the scan's discovery source is THIS app's session journal (run_manager.store, the one the CLI built over
    # resolve_run_db_path(agents_dir) and handed in - or the one built above): a RUNNING cache is handled only when its session's latest
    # host run is journal-interrupted. The scan still runs HERE, before run_manager.start() (a startup handler) initialises the schema and
    # sweeps stale owners, so it reads the journal through the store's READ-ONLY preview (latest_session_runs_sync: the idempotent CREATE
    # TABLE IF NOT EXISTS first, then one SELECT) with the same instance id and stale window start() will use - the preview and the
    # sweep share one owner-liveness criterion (SQLiteRunStore._owner_row_is_dead), so what the scan handles is exactly what start()
    # then marks INTERRUPTED. No reordering: the journal is not written by the scan, and the session routes stay closed until it is done.
    scan_interrupted_runs_sync(runtime, log=logger)
    app.router.add_event_handler("startup", build_startup_question_poster(runtime, log=logger))                 # mode false: post the questions
    app.router.add_event_handler("startup", build_interrupted_runs_resumer(runtime, run_manager, log=logger))   # mode true: re-enter (H3)
    supply_waiter = SupplyWaiter(runtime, run_manager, log=logger)
    set_supply_waiter(supply_waiter)
    app.router.add_event_handler("startup", supply_waiter.start)
    on_shutdown = getattr(app.router, "on_shutdown", None)   # FastAPI's APIRouter still carries the deprecated handler lists; a plain Starlette Router does not
    if isinstance(on_shutdown, list):
        on_shutdown.insert(0, supply_waiter.shutdown)   # spec §2.6: before the run manager's shutdown, so no probe starts while runs are being cancelled
    else:
        app.router.add_event_handler("shutdown", supply_waiter.shutdown)   # registration order then (after the run manager's, as its own handler is added)

    def _release_supply_waiter() -> None:
        # 04 series doc 262 review (finding 3): engine_hooks._SUPPLY_WAITER is process-global and every create_app overwrites it; this
        # app's shutdown clears it only while it still holds THIS waiter (last, after the run manager's shutdown: the recovery /
        # question callbacks of the runs being cancelled see the waiter exactly as before)
        release_supply_waiter(supply_waiter)

    app.router.add_event_handler("shutdown", _release_supply_waiter)

    app.include_router(create_system_router(runtime=runtime, version_string=__version__))
    app.include_router(
        create_agent_router(
            runtime=runtime,
            run_blocking_to_completion=run_blocking_to_completion,
            scan_aisops=_scan_aisops,
            scan_aisps=_scan_aisps,
            read_managed_file_bytes=_read_managed_file_bytes,
            read_budget_error=_ManagedFileReadBudgetExceeded,
            atomic_write=atomic_write_text,
            mask_env=mask_env_content,
            merge_env=merge_redacted_env,
            copy_package_dir=copy_local_package_dir,
            validate_package_name=validate_package_name,
            remove_tree=lambda *args, **kwargs: shutil.rmtree(*args, **kwargs),
            max_scan_concurrency=MAX_BLUEPRINT_SCAN_CONCURRENCY,
        )
    )
    store_routes = create_store_routes(
        runtime=runtime,
        limits=StoreRouteLimits(
            cache_entries=MAX_STORE_CACHE_ENTRIES,
            inflight_listings=MAX_STORE_INFLIGHT_LISTINGS,
            listing_seconds=MAX_STORE_LISTING_SECONDS,
            listing_items=MAX_STORE_LISTING_ITEMS,
            repos=MAX_STORE_REPOS,
            repos_file_bytes=MAX_STORE_REPOS_FILE_BYTES,
            local_metadata_bytes=MAX_STORE_LOCAL_METADATA_BYTES,
            name_chars=MAX_STORE_NAME_CHARS,
            version_chars=MAX_STORE_VERSION_CHARS,
            summary_chars=MAX_STORE_SUMMARY_CHARS,
            tag_chars=MAX_STORE_TAG_CHARS,
            metadata_list_items=MAX_STORE_METADATA_LIST_ITEMS,
            metadata_list_item_chars=MAX_STORE_METADATA_LIST_ITEM_CHARS,
        ),
        run_blocking_to_completion=run_blocking_to_completion,
        atomic_write=atomic_write_text,
        fetch_json=fetch_json,
        fetch_text=fetch_text,
        download_store_dir=download_store_dir,
        copy_local_package_dir=copy_local_package_dir,
        github_urls=github_urls,
        validate_github_repo=validate_github_repo,
        validate_package_name=validate_package_name,
        loads_strict=loads_strict,
    )
    app.include_router(store_routes.router)
    for handler in store_routes.shutdown:
        app.router.add_event_handler("shutdown", handler)
    app.include_router(
        create_session_router(
            runtime=runtime,
            max_message_parts=MAX_API_MESSAGE_PARTS,
            max_message_bytes=MAX_API_MESSAGE_BYTES,
            max_stream_queue=MAX_SESSION_STREAM_QUEUE,
            logger=logger,
        )
    )
    # Optional host-owned interaction routes remain outside model tools.
    integration_router = getattr(aiqp_host, "http_router", None)
    if callable(integration_router):
        app.include_router(integration_router())

    runtime_service_routes = create_runtime_service_routes(
        schedule_service=schedule_service,
        message_service=message_service,
        heartbeat_store=heartbeat_store,
        summarize_exception=public_exception_summary,
        logger=logger,
    )
    app.include_router(runtime_service_routes.router)
    for handler in runtime_service_routes.startup:
        app.router.add_event_handler("startup", handler)
    for handler in runtime_service_routes.shutdown:
        app.router.add_event_handler("shutdown", handler)

    app.include_router(
        create_observability_router(
            agents_dir=_agents_dir,
            spans_file=spans_file,
            run_manager=run_manager,
            run_blocking_to_completion=run_blocking_to_completion,
            read_spans=read_spans_jsonl,
            sanitize_span=sanitize_span_for_api,
            summarize_exception=public_exception_summary,
            max_read_bytes=MAX_OBSERVABILITY_READ_BYTES,
            max_spans=MAX_OBSERVABILITY_SPANS,
        )
    )
    # Execute Engine B-mode view (04 series doc 01 §6.3 / doc 09 §2): read-only projection of
    # <agent>/soulrun_aiap/.execution_cache/<N>/{_index.json,_public/} for the Web UI.
    app.include_router(create_engine_view_router(agents_dir=_agents_dir, active_engine_dirs=_engine_dirs, runtime=runtime))
    # alpha.104 (04 series doc 256 H5): the one write the Web UI may do on a stopped engine run - end it (by the human).
    app.include_router(create_engine_actions_router(runtime=runtime))

    if dev_ui and STATIC_DIR.is_dir():
        @app.get("/")
        async def redirect_to_dev_ui():
            return RedirectResponse("/dev-ui/")

        app.mount(
            "/dev-ui",
            StaticFiles(directory=str(STATIC_DIR), html=True),
            name="dev-ui",
        )

    register_acp_pool_shutdown(app)
    return app


def _extract_message(req: RunAgentRequest) -> str:
    """Compatibility wrapper for the Session router's canonical parser."""
    return _extract_route_message(
        req,
        max_parts=MAX_API_MESSAGE_PARTS,
        max_bytes=MAX_API_MESSAGE_BYTES,
    )


def _stat_is_reparse_point(file_stat: os.stat_result) -> bool:
    marker = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    attributes = getattr(file_stat, "st_file_attributes", 0)
    return bool(marker and attributes & marker)


def _path_is_link_like(path: Path) -> bool:
    try:
        file_stat = path.stat(follow_symlinks=False)
        return path.is_symlink() or _stat_is_reparse_point(file_stat)
    except OSError:
        return True


def _log_blueprint_scan_truncated(root: Path, limit_name: str) -> None:
    logger.warning(
        "Blueprint scan for %s reached the %s; results were truncated",
        root.name,
        limit_name,
    )


class _BlueprintScanList(list):
    """List-compatible scan result carrying non-breaking completeness metadata."""

    def __init__(self, values=()) -> None:
        super().__init__(values)
        self.truncation_reasons: set[str] = set()

    def mark_truncated(self, reason: str) -> None:
        self.truncation_reasons.add(reason)


class _ManagedFileReadBudgetExceeded(ValueError):
    """A managed file crossed the active bounded-read budget."""


def _bounded_blueprint_files(
    root: Path,
    *,
    pattern: str,
    max_depth: int | None,
) -> _BlueprintScanList:
    """Enumerate blueprint files with bounded, non-link traversal."""
    if _path_is_link_like(root) or not root.is_dir():
        return _BlueprintScanList()
    try:
        resolved_root = root.resolve(strict=True)
    except (OSError, RuntimeError):
        return _BlueprintScanList()

    files = _BlueprintScanList()
    pending: list[tuple[Path, int]] = [(root, 0)]
    seen_dirs: set[Path] = set()
    entries_seen = 0

    while pending:
        current, depth = pending.pop()
        try:
            resolved_current = current.resolve(strict=True)
            resolved_current.relative_to(resolved_root)
        except (OSError, RuntimeError, ValueError):
            continue
        if resolved_current in seen_dirs:
            continue
        seen_dirs.add(resolved_current)

        child_dirs: list[Path] = []
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    entries_seen += 1
                    if entries_seen > MAX_BLUEPRINT_SCAN_ENTRIES:
                        _log_blueprint_scan_truncated(root, "entry count limit")
                        files.mark_truncated("entry-count-limit")
                        files.sort(key=lambda item: item[0])
                        return files
                    if entry.name.startswith("."):
                        continue

                    path = Path(entry.path)
                    try:
                        entry_stat = entry.stat(follow_symlinks=False)
                        if entry.is_symlink() or _stat_is_reparse_point(entry_stat):
                            continue
                        path.resolve(strict=True).relative_to(resolved_root)
                    except (OSError, RuntimeError, ValueError):
                        continue

                    if stat.S_ISDIR(entry_stat.st_mode):
                        if max_depth is None or depth < max_depth:
                            child_dirs.append(path)
                    elif (
                        stat.S_ISREG(entry_stat.st_mode)
                        and Path(entry.name).match(pattern)
                    ):
                        if len(files) >= MAX_BLUEPRINT_SCAN_FILES:
                            _log_blueprint_scan_truncated(root, "file count limit")
                            files.mark_truncated("file-count-limit")
                            files.sort(key=lambda item: item[0])
                            return files
                        files.append((path, entry_stat.st_size))
        except OSError as exc:
            logger.warning(
                "Skipping blueprint directory %s: %s",
                current.name,
                public_exception_summary(exc),
            )
            continue

        for child in sorted(child_dirs, reverse=True):
            pending.append((child, depth + 1))

    files.sort(key=lambda item: item[0])
    return files


def _read_managed_file_bytes(
    path: Path,
    *,
    resolved_root: Path,
    max_bytes: int,
) -> bytes:
    initial_stat = path.stat(follow_symlinks=False)
    if path.is_symlink() or _stat_is_reparse_point(initial_stat):
        raise ValueError("Link-like managed files are not supported")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        opened_stat = os.fstat(descriptor)
        current_stat = path.stat(follow_symlinks=False)
        if (
            _stat_is_reparse_point(current_stat)
            or not stat.S_ISREG(opened_stat.st_mode)
            or not stat.S_ISREG(current_stat.st_mode)
            or not os.path.samestat(opened_stat, current_stat)
        ):
            raise ValueError("Managed file changed during inspection")
        path.resolve(strict=True).relative_to(resolved_root)
        with os.fdopen(descriptor, "rb") as handle:
            descriptor = -1
            data = handle.read(max_bytes + 1)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if len(data) > max_bytes:
        raise _ManagedFileReadBudgetExceeded
    return data


def _scan_aisps(root: Path) -> list[dict]:
    """Scan a directory for AISP skills (*_aisp/aisp.aisop.json, one level).

    Lenient like _scan_aisops (malformed file -> warn + skip) — the UI listing
    favours availability; strict conformance stays with aisp_list.py (the
    spec-normative registry generator). ``_shared/`` carries no aisp.aisop.json
    and is naturally excluded.
    """
    results = _BlueprintScanList()
    if _path_is_link_like(root):
        return results
    try:
        resolved_root = root.resolve(strict=True)
    except (OSError, RuntimeError):
        return results

    total_bytes = 0
    candidates = _bounded_blueprint_files(
        root,
        pattern="aisp.aisop.json",
        max_depth=1,
    )
    results.truncation_reasons.update(candidates.truncation_reasons)
    for f, declared_size in candidates:
        d = f.parent
        if d.parent.resolve(strict=False) != resolved_root or not d.name.endswith("_aisp"):
            continue
        if declared_size > MAX_BLUEPRINT_SCAN_BYTES:
            logger.warning("Skipping AISP %s: file exceeds scan size limit", f.name)
            results.mark_truncated("file-size-limit")
            continue
        remaining = MAX_BLUEPRINT_SCAN_TOTAL_BYTES - total_bytes
        if remaining <= 0 or declared_size > remaining:
            _log_blueprint_scan_truncated(root, "cumulative byte limit")
            results.mark_truncated("cumulative-byte-limit")
            break
        try:
            raw = _read_managed_file_bytes(
                f,
                resolved_root=resolved_root,
                max_bytes=min(MAX_BLUEPRINT_SCAN_BYTES, remaining),
            )
            total_bytes += len(raw)
            data = loads_strict(raw.decode("utf-8-sig"))
            if (
                not isinstance(data, list)
                or not data
                or not isinstance(data[0], dict)
                or not isinstance(data[0].get("content"), dict)
            ):
                raise ValueError("AISP file has an invalid document structure")
            sys_content = data[0]["content"]
            contract = {}
            if isinstance(data, list) and len(data) > 1:
                if not isinstance(data[1], dict) or not isinstance(data[1].get("content"), dict):
                    raise ValueError("AISP user content must be an object")
                contract = data[1]["content"].get("aisp_contract", {}) or {}
                if not isinstance(contract, dict):
                    raise ValueError("AISP contract must be an object")
            invocation = contract.get("invocation", {}) or {}
            if not isinstance(invocation, dict):
                raise ValueError("AISP invocation must be an object")
        except _ManagedFileReadBudgetExceeded:
            _log_blueprint_scan_truncated(root, "cumulative byte limit")
            results.mark_truncated("cumulative-byte-limit")
            break
        except Exception as exc:
            logger.warning(
                "Skipping AISP %s: %s",
                f.name,
                public_exception_summary(exc),
            )
            continue
        when_to_use = invocation.get("when_to_use", [])
        results.append({
            "id": d.name,
            "path": f"{root.name}/{d.name}",
            "name": sys_content.get("name") if isinstance(sys_content.get("name"), str) else d.name,
            "version": sys_content.get("version") if isinstance(sys_content.get("version"), str) else "",
            "summary": sys_content.get("summary") if isinstance(sys_content.get("summary"), str) else "",
            "protocol": sys_content.get("protocol") if isinstance(sys_content.get("protocol"), str) else "",
            "risk_level": contract.get("risk_level") if isinstance(contract.get("risk_level"), str) else "",
            "when_to_use": when_to_use if isinstance(when_to_use, list) else [],
        })
    return results


def _scan_aisops(aisop_dir: Path, pattern: str = "*.aisop.json") -> list[dict]:
    """Scan a directory for AISOP files and extract summaries.

    Skips dot-prefixed subdirectories (``.version_history``,
    ``.execution_cache``, ``.pipeline_cache`` …) since these contain
    historical/cache snapshots that should not appear in the AIAP listing
    and may contain stale or partially-written files. Reads with
    ``utf-8-sig`` so BOM-prefixed files (common when AISOP is hand-edited
    on Windows) decode cleanly.
    """
    results = _BlueprintScanList()
    if _path_is_link_like(aisop_dir):
        return results
    try:
        resolved_root = aisop_dir.resolve(strict=True)
    except (OSError, RuntimeError):
        return results

    total_bytes = 0
    candidates = _bounded_blueprint_files(
        aisop_dir,
        pattern=pattern,
        max_depth=None,
    )
    results.truncation_reasons.update(candidates.truncation_reasons)
    for f, declared_size in candidates:
        if declared_size > MAX_BLUEPRINT_SCAN_BYTES:
            logger.warning("Skipping AISOP %s: file exceeds scan size limit", f.name)
            results.mark_truncated("file-size-limit")
            continue
        remaining = MAX_BLUEPRINT_SCAN_TOTAL_BYTES - total_bytes
        if remaining <= 0 or declared_size > remaining:
            _log_blueprint_scan_truncated(aisop_dir, "cumulative byte limit")
            results.mark_truncated("cumulative-byte-limit")
            break
        rel = f.relative_to(aisop_dir.parent)
        # Determine group: if file is nested in a subfolder under aisop/
        parts = rel.parts  # e.g. ("aiap", "sub_group", "main.aisop.json")
        group = parts[1] if len(parts) > 2 else None

        try:
            raw = _read_managed_file_bytes(
                f,
                resolved_root=resolved_root,
                max_bytes=min(MAX_BLUEPRINT_SCAN_BYTES, remaining),
            )
            total_bytes += len(raw)
            data = loads_strict(raw.decode("utf-8-sig"))
            if isinstance(data, list):
                if (
                    not data
                    or not isinstance(data[0], dict)
                    or not isinstance(data[0].get("content"), dict)
                ):
                    raise ValueError("AISOP file has an invalid document structure")
                sys_content = data[0]["content"]
            elif isinstance(data, dict):
                if data.get("status") == "non_executable_example":
                    continue
                sys_content = data
            else:
                raise ValueError("AISOP root must be an object or message list")
        except _ManagedFileReadBudgetExceeded:
            _log_blueprint_scan_truncated(aisop_dir, "cumulative byte limit")
            results.mark_truncated("cumulative-byte-limit")
            break
        except Exception as exc:
            logger.warning(
                "Skipping AISOP %s: %s",
                f.name,
                public_exception_summary(exc),
            )
            continue

        # Normalize tools to a flat list of names. The engine's tools
        # declaration evolved from ["shell", ...] (strings) to
        # [{"name": "shell", "annotations": {...}}, ...] (objects); the UI
        # expects string[]. Accept BOTH shapes so the list never breaks.
        raw_tools = sys_content.get("tools", []) or []
        if not isinstance(raw_tools, list):
            raw_tools = []
        tools = [
            t.get("name", "") if isinstance(t, dict) else t
            for t in raw_tools
            if isinstance(t, str) or (isinstance(t, dict) and isinstance(t.get("name"), str))
        ]

        results.append({
            "path": str(rel).replace("\\", "/"),
            "group": group,
            "name": sys_content.get("name") if isinstance(sys_content.get("name"), str) else f.stem,
            "version": sys_content.get("version") if isinstance(sys_content.get("version"), str) else "",
            "summary": sys_content.get("summary") if isinstance(sys_content.get("summary"), str) else "",
            "protocol": sys_content.get("protocol") if isinstance(sys_content.get("protocol"), str) else "",
            "tools": tools,
        })

    return results
