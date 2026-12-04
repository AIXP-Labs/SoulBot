"""Small system and Agent-description endpoints."""

from __future__ import annotations

from fastapi import APIRouter

from ...sessions.constants import cli_display_for_model, cli_display_name
from ...release_info import load_host_release
from ..app_state import ServerRuntime


def create_system_router(
    *,
    runtime: ServerRuntime,
    version_string: str,
) -> APIRouter:
    router = APIRouter()
    host_release = load_host_release()

    @router.get("/health")
    async def health():
        return {"status": "ok"}

    @router.get("/version")
    async def version():
        return {"version": version_string, "host_release": dict(host_release)}

    @router.get("/list-apps")
    async def list_apps():
        return list(runtime.runners.keys())

    @router.get("/cli-info")
    async def cli_info():
        # doc 133: cli_name keys sessions and may be "default_cli"; cli_display is the name the page shows (never "default").
        # doc 135 §7 C4: a loaded agent's resolved model names the real provider (its .env flags are not process-wide).
        models = (getattr(getattr(runner, "agent", None), "model", None) for runner in list(runtime.runners.values()))
        display = next((name for name in (cli_display_for_model(model) for model in models) if name), None)
        return {"cli_name": runtime.cli_name or "", "cli_display": display or cli_display_name(runtime.cli_name)}

    @router.get("/apps/{app_name}")
    async def get_app_info(app_name: str):
        agent = runtime.get_runner(app_name).agent
        return {
            "name": agent.name,
            "description": agent.description or "",
            "sub_agents": [child.name for child in (agent.sub_agents or [])],
            "capabilities": runtime.resource_capabilities(app_name),
        }

    return router


__all__ = ["create_system_router"]
