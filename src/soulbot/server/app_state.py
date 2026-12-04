"""Explicit runtime state shared by independently owned API routers."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from fastapi import HTTPException

from ..agent_activity import AgentActivityRegistry
from ..agents.base_agent import BaseAgent
from ..runners import Runner
from ..runs import SessionKey, SessionRunManager
from ..sessions.base_session_service import BaseSessionService
from .agent_loader import AgentLoader, validate_agent_registration


@dataclass(slots=True)
class ServerRuntime:
    """Mutable application registry and the locks that protect its transitions."""

    agents_dir: Path | None
    loader: AgentLoader | None
    session_service: BaseSessionService
    cli_name: str | None
    loaded_agents: dict[str, BaseAgent]
    runners: dict[str, Runner]
    bus: Any | None
    cmd_executor: Any | None
    history_service: Any | None
    run_manager: SessionRunManager
    runner_factory: Callable[..., Runner]
    aiqp_host: object | None = None
    package_mutation_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    agent_mutation_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    env_write_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    instance_started_at: float = field(default_factory=time.time)   # alpha.105: caches created after this are this instance's own runs
    startup_scan_done: bool = False                                 # alpha.105: set by the interrupted-runs scan; the session routes refuse new runs until then
    startup_scan: dict = field(default_factory=dict)                # alpha.105: the scan report ({"at", "mode", "engines", "journal", "questions", "skipped", "to_post", "to_resume", "to_wait", …}) for /system and tests; "journal" (doc 262 A2) = per engine how this app's session journal answered
    resume_interrupted: bool | None = None                          # alpha.105: the mode the scan ran in (prepare.resume_interrupted_enabled()); None without an engine
    # 04 series doc 262 A (the alpha.105 incident, doc 261): THIS app's engines, {runner name: <agents_dir>/<agent>/soulrun_aiap},
    # filled by create_app from its own agents directory (the loader as it attaches the hooks; pre-loaded agents by the same rule) and
    # kept by the loader on create / reload / delete. The startup scan, the question poster, the resumer and the supply waiter read
    # THIS registry only - never engine_hooks._ENGINE_DIRS, the process-global one behind engine_dir_for (reference expansion, the
    # turn-time host text / timeline writes, the stop-action routes; keyed by agent name, the same engine in a single-app process).
    engine_dirs: dict[str, Path] = field(default_factory=dict)
    agent_activity: AgentActivityRegistry = field(init=False)

    def __post_init__(self):
        self.agent_activity = AgentActivityRegistry(self.loaded_agents)

    @property
    def instance_started_at_iso(self) -> str:
        """alpha.105 (doc 259 spec §0.4): the instance start in the engine's now_iso() format, comparable as a string with the
        lifecycle created_at / index started_at stamps (the created-at guard of the startup scan and the supply waiter)."""
        return datetime.fromtimestamp(self.instance_started_at, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def validate_id(self, value: str, label: str, *, max_chars: int = 256) -> None:
        if not value or len(value) > max_chars or not value.isprintable():
            raise HTTPException(
                400,
                f"Invalid {label}: must be 1-{max_chars} printable characters",
            )
        if "/" in value:
            raise HTTPException(400, f"Invalid {label}: '/' is not allowed")

    def get_runner(self, app_name: str) -> Runner:
        self.validate_id(app_name, "app name")
        if app_name not in self.runners:
            raise HTTPException(404, f"App '{app_name}' not found")
        return self.runners[app_name]

    def resource_capabilities(self, app_name: str) -> dict[str, Any]:
        """Describe the managed entry layout, not merely a namesake asset folder."""
        self.get_runner(app_name)
        supported = False
        if self.agents_dir is not None:
            from ..naming import is_valid_agent_name

            if is_valid_agent_name(app_name):
                root = self.agents_dir / app_name
                has_directory_entry = any(
                    (root / entry).is_file() and not (root / entry).is_symlink()
                    for entry in ('agent.py', '__init__.py')
                )
                # Explicitly registered in-memory Agents may already own a
                # resource directory without a Python entry. Preserve that
                # supported layout while excluding a single-file entry whose
                # namesake directory holds only assets.
                single_file = self.agents_dir / (app_name + '.py')
                supported = root.is_dir() and not root.is_symlink() and (
                    has_directory_entry or not single_file.exists()
                )
        return {
            'resource_mutation': supported,
            **({} if supported else {'resource_mutation_note':
                'Resource changes require an Agent directory with agent.py or __init__.py. '
                'Single-file Agents are not moved or given a new resource directory by this interface.'}),
        }

    def require_resource_mutation(self, app_name: str) -> None:
        if self.agents_dir is None:
            raise HTTPException(400, 'Requires agents_dir mode')
        capabilities = self.resource_capabilities(app_name)
        if not capabilities['resource_mutation']:
            raise HTTPException(400, detail={
                'code': 'AGENT_RESOURCE_UNSUPPORTED_LAYOUT',
                'message': capabilities['resource_mutation_note'],
            })

    def prepare_agent(self, agent: BaseAgent) -> None:
        if self.history_service is None:
            return
        from ..tools.history_tool import inject_history_tool

        inject_history_tool(agent, self.history_service)

    def build_runner(self, name: str, agent: BaseAgent) -> Runner:
        validate_agent_registration(name, agent)
        integration = {"aiqp_host": self.aiqp_host} if self.aiqp_host is not None else {}
        return self.runner_factory(
            agent=agent,
            app_name=self.cli_name or name,
            session_service=self.session_service,
            bus=self.bus,
            cmd_executor=self.cmd_executor,
            history_service=self.history_service,
            agents_registry=self.loaded_agents,
            **integration,
        )

    async def get_routed_session(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
        *,
        metadata_only: bool = False,
    ):
        self.get_runner(app_name)
        self.validate_id(user_id, "user id")
        self.validate_id(session_id, "session id")
        reader = (
            self.session_service.get_session_metadata
            if metadata_only else self.session_service.get_session
        )
        session = await reader(
            self.cli_name or app_name,
            user_id,
            session_id,
        )
        if session is None:
            raise HTTPException(404, f"Session '{session_id}' not found")
        return session

    async def engine_session_users(self, app_name: str, user_id: str, session_id: str):
        self.get_runner(app_name)
        self.validate_id(user_id, "user id")
        self.validate_id(session_id, "session id")
        from ..engine_identity import session_users
        return await session_users(self.session_service, self.cli_name or app_name, session_id)

    def session_key(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
    ) -> SessionKey:
        return SessionKey(self.cli_name or app_name, user_id, session_id)


__all__ = ["ServerRuntime"]
