"""Agent lifecycle, environment, and local AIAP/AISP package routes."""

from __future__ import annotations

import asyncio
import logging
import stat
from collections.abc import Awaitable, Callable
from functools import wraps
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Response

from ...agent_activity import AgentBackgroundActiveError
from ...naming import is_valid_agent_name
from ...privacy import public_exception_summary
from ...templates import list_templates, scaffold_agent
from ..agent_loader import AgentHostBindingRequiredError, AgentLoader, load_error_record
from ..app_state import ServerRuntime
from ..env_secrets import MAX_ENV_FILE_BYTES, MAX_ENV_PROJECTION_BYTES
from ..store_client import StoreClientError, StoreValidationError
from .models import (
    AddAispFromLibraryRequest,
    AddFromLibraryRequest,
    CreateAgentRequest,
    DeleteAisopRequest,
    EnvUpdateRequest,
)


def _reject_symlink_path(root: Path, target: Path) -> None:
    try:
        relative = target.relative_to(root)
    except ValueError:
        raise HTTPException(400, "Path outside managed directory") from None
    components = [root]
    for part in relative.parts:
        components.append(components[-1] / part)
    for current in components:
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue  # A normal destination directory may be created on install.
        except OSError:
            raise HTTPException(400, "Managed path could not be inspected") from None
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0)
            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        ):
            raise HTTPException(400, "Symbolic-link paths are not supported")
    try:
        target.resolve(strict=False).relative_to(root.resolve(strict=False))
    except (OSError, RuntimeError, ValueError):
        raise HTTPException(400, "Resolved path leaves managed directory") from None


def create_agent_router(
    *,
    runtime: ServerRuntime,
    run_blocking_to_completion: Callable[..., Awaitable[Any]],
    scan_aisops: Callable[[Path], list[dict]],
    scan_aisps: Callable[[Path], list[dict]],
    read_managed_file_bytes: Callable[..., bytes],
    read_budget_error: type[BaseException],
    atomic_write: Callable[..., Any],
    mask_env: Callable[[str], tuple[str, list[str]]],
    merge_env: Callable[[str, str], str],
    copy_package_dir: Callable[..., Any],
    validate_package_name: Callable[[str, str], str],
    remove_tree: Callable[..., Any],
    max_scan_concurrency: int,
) -> APIRouter:
    """Build Agent routes with explicit filesystem and runtime dependencies."""
    router = APIRouter()
    scan_slots = asyncio.Semaphore(max_scan_concurrency)

    async def run_blueprint_scan(scanner, root: Path) -> list[dict]:
        async with scan_slots:
            return await run_blocking_to_completion(
                scanner,
                root,
                operation_name="Blueprint filesystem scan",
            )

    def set_blueprint_scan_headers(response: Response, results: list[dict]) -> None:
        reasons = sorted(getattr(results, "truncation_reasons", ()))
        response.headers["X-SoulBot-Scan-Metadata-Version"] = "1"
        response.headers["X-SoulBot-Scan-Truncated"] = (
            "true" if reasons else "false"
        )
        if reasons:
            response.headers["X-SoulBot-Scan-Truncation-Reasons"] = ",".join(reasons)

    def serialized_agent_mutation(handler):
        @wraps(handler)
        async def wrapped(*args, **kwargs):
            async with runtime.agent_mutation_lock:
                operation = asyncio.create_task(handler(*args, **kwargs))
                try:
                    return await asyncio.shield(operation)
                except asyncio.CancelledError:
                    while not operation.done():
                        try:
                            await asyncio.shield(operation)
                        except asyncio.CancelledError:
                            continue
                    try:
                        operation.result()
                    except Exception as exc:
                        logging.getLogger(__name__).warning(
                            "Cancelled Agent mutation later failed: %s",
                            public_exception_summary(exc),
                        )
                    raise

        return wrapped

    @router.get("/templates")
    async def get_templates():
        return list_templates()

    @router.get("/agents/load-errors")
    async def get_load_errors():
        """docs/05SoulRun 80 C1: the agents left out at startup, and why (no message text, no paths)."""
        errors = runtime.loader.load_errors if runtime.loader is not None else {}
        return {"agents": [{"name": name, **record} for name, record in sorted(errors.items())]}

    @router.post("/agents/create")
    @serialized_agent_mutation
    async def create_agent(req: CreateAgentRequest):
        if runtime.agents_dir is None:
            raise HTTPException(400, "Agent creation requires agents_dir mode")
        if not is_valid_agent_name(req.name):
            raise HTTPException(
                400,
                f"Invalid agent name '{req.name}': must match "
                "[A-Za-z][A-Za-z0-9_]{0,55} and must not be reserved",
            )
        if req.name in runtime.runners:
            raise HTTPException(409, f"Agent '{req.name}' already exists")
        try:
            target = await asyncio.to_thread(
                scaffold_agent,
                req.name,
                req.template,
                runtime.agents_dir,
            )
        except ValueError:
            raise HTTPException(400, "Invalid agent template") from None
        except FileExistsError:
            raise HTTPException(409, f"Agent '{req.name}' already exists") from None
        except Exception as exc:
            raise HTTPException(
                500,
                f"Failed to create agent: {public_exception_summary(exc)}",
            ) from None
        loader = runtime.loader or AgentLoader(runtime.agents_dir)
        try:
            # docs/05SoulRun 80 C1: a new agent that cannot be loaded leaves nothing of its import behind
            agent = await asyncio.to_thread(loader.try_load_agent, req.name)
            if agent is None:
                failure = loader.load_errors.pop(req.name, None) or {}
                await asyncio.to_thread(remove_tree, target, ignore_errors=True)
                code = f" ({failure['code']})" if failure.get("code") else ""
                raise HTTPException(500, f"Agent created but failed to load: {failure.get('error')}{code}")
            runtime.prepare_agent(agent)
            new_runner = runtime.build_runner(req.name, agent)
            runtime.loaded_agents[req.name] = agent
            runtime.runners[req.name] = new_runner
        except HTTPException:
            raise
        except Exception as exc:
            loader.clear_agent_cache(req.name)
            await asyncio.to_thread(remove_tree, target, ignore_errors=True)
            raise HTTPException(
                500,
                f"Agent created but failed to load: {public_exception_summary(exc)}",
            ) from None
        return {"name": req.name, "status": "created"}

    @router.delete("/agents/{agent_name}")
    @serialized_agent_mutation
    async def delete_agent(agent_name: str):
        if runtime.agents_dir is None:
            raise HTTPException(400, "Agent deletion requires agents_dir mode")
        if not is_valid_agent_name(agent_name):
            raise HTTPException(400, "Invalid agent name")
        if agent_name not in runtime.runners:
            raise HTTPException(404, f"Agent '{agent_name}' not found")
        try:
            with runtime.agent_activity.deletion(agent_name):
                return await delete_idle_agent(agent_name)
        except AgentBackgroundActiveError:
            raise HTTPException(409, detail={
                "code": "AGENT_RUN_ACTIVE", "agent_name": agent_name,
            }) from None

    async def delete_idle_agent(agent_name: str):
        """Both background admission and managed admission are fenced by caller."""
        if runtime.run_manager.has_local_run_for_agent(agent_name):
            raise HTTPException(
                409,
                detail={"code": "AGENT_RUN_ACTIVE", "agent_name": agent_name},
            )
        for active_run in await runtime.run_manager.list_active_runs():
            session = await runtime.session_service.get_session(
                active_run.session_app,
                active_run.session_user,
                active_run.session_id,
            )
            if session is not None and agent_name in {
                session.agent_name,
                session.last_agent,
            }:
                raise HTTPException(
                    409,
                    detail={
                        "code": "AGENT_RUN_ACTIVE",
                        "agent_name": agent_name,
                        "run_id": active_run.run_id,
                    },
                )
        agent_dir = runtime.agents_dir / agent_name
        agent_file = runtime.agents_dir / f"{agent_name}.py"
        existing_targets = [
            path
            for path in (agent_dir, agent_file)
            if path.exists() or path.is_symlink()
        ]
        if len(existing_targets) > 1:
            raise HTTPException(
                409,
                "Agent name is ambiguous on disk; remove either the package or single file",
            )
        if existing_targets:
            target = existing_targets[0]
            _reject_symlink_path(runtime.agents_dir, target)
            try:
                if target.is_dir():
                    await asyncio.to_thread(remove_tree, target)
                else:
                    await asyncio.to_thread(target.unlink)
            except OSError as exc:
                raise HTTPException(
                    500,
                    f"Failed to delete agent files: {public_exception_summary(exc)}",
                ) from None

        runtime.runners.pop(agent_name)
        runtime.loaded_agents.pop(agent_name, None)
        if runtime.loader:
            runtime.loader.clear_agent_cache(agent_name)
        return {"name": agent_name, "status": "deleted"}

    async def read_agent_env_content(env_file: Path, agent_root: Path) -> str | None:
        try:
            raw = await run_blocking_to_completion(
                read_managed_file_bytes,
                env_file,
                resolved_root=agent_root,
                max_bytes=MAX_ENV_FILE_BYTES,
                operation_name="Agent environment read",
            )
        except FileNotFoundError:
            return None
        except read_budget_error:
            raise HTTPException(
                413,
                f".env content exceeds {MAX_ENV_FILE_BYTES} bytes",
            ) from None
        except (RuntimeError, ValueError):
            raise HTTPException(400, "Unsafe .env file") from None
        except OSError as exc:
            raise HTTPException(
                500,
                f"Failed to read .env: {public_exception_summary(exc)}",
            ) from None
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(400, ".env file must be valid UTF-8") from None

    def validated_agent_env_path(agent_name: str) -> tuple[Path, Path]:
        if runtime.agents_dir is None:
            raise HTTPException(400, "Requires agents_dir mode")
        if not is_valid_agent_name(agent_name):
            raise HTTPException(400, "Invalid agent name")
        if agent_name not in runtime.runners:
            raise HTTPException(404, f"Agent '{agent_name}' not found")
        _reject_symlink_path(runtime.agents_dir, runtime.agents_dir / agent_name)
        agent_root = (runtime.agents_dir / agent_name).resolve()
        env_file = agent_root / ".env"
        if env_file.is_symlink():
            raise HTTPException(400, "Symbolic-link .env files are not supported")
        try:
            env_file.relative_to(agent_root)
        except ValueError:
            raise HTTPException(400, "Invalid env path") from None
        return agent_root, env_file

    @router.get("/agents/{agent_name}/env")
    async def get_agent_env(agent_name: str):
        agent_root, env_file = validated_agent_env_path(agent_name)
        if not agent_root.is_dir():
            return {
                "content": "", "exists": False, "redacted_keys": [],
                "supported": False, "layout": "single_file",
                "note": "This single-file Agent has no independent environment directory. "
                        "It uses inherited/shared settings; this editor does not change them.",
            }
        content = await read_agent_env_content(env_file, agent_root)
        if content is None:
            return {"content": "", "exists": False, "redacted_keys": [],
                    "supported": True, "layout": "directory"}
        try:
            masked, redacted_keys = mask_env(content)
        except ValueError:
            raise HTTPException(400, "Invalid or unsupported .env assignment syntax") from None
        return {
            "content": masked,
            "exists": True,
            "redacted_keys": redacted_keys,
            "supported": True,
            "layout": "directory",
        }

    @router.put("/agents/{agent_name}/env")
    async def update_agent_env(agent_name: str, req: EnvUpdateRequest):
        agent_root, env_file = validated_agent_env_path(agent_name)
        if len(req.content.encode("utf-8")) > MAX_ENV_PROJECTION_BYTES:
            raise HTTPException(
                413,
                f".env editor content exceeds {MAX_ENV_PROJECTION_BYTES} bytes",
            )
        async with runtime.agent_mutation_lock, runtime.env_write_lock:
            if agent_name not in runtime.runners:
                raise HTTPException(404, f"Agent '{agent_name}' not found")
            if not agent_root.is_dir():
                raise HTTPException(400, detail={
                    "code": "AGENT_ENV_UNSUPPORTED_LAYOUT",
                    "message": "This single-file Agent has no independent environment directory. "
                               "Shared settings are not changed by this endpoint.",
                })
            try:
                current = await read_agent_env_content(env_file, agent_root) or ""
                merged = merge_env(req.content, current)
            except HTTPException:
                raise
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from None
            except OSError as exc:
                raise HTTPException(
                    500,
                    f"Failed to read .env: {public_exception_summary(exc)}",
                ) from None
            merged_bytes = len(merged.encode("utf-8"))
            if merged_bytes > MAX_ENV_FILE_BYTES:
                raise HTTPException(
                    413,
                    f"Merged .env content exceeds {MAX_ENV_FILE_BYTES} bytes",
                )
            try:
                await run_blocking_to_completion(
                    atomic_write,
                    env_file,
                    merged,
                    operation_name="Agent environment write",
                )
            except OSError as exc:
                raise HTTPException(
                    500,
                    f"Failed to write .env: {public_exception_summary(exc)}",
                ) from None
        return {
            "name": agent_name,
            "status": "saved",
            "bytes": merged_bytes,
            "note": "Call POST /agents/{name}/reload to apply without restart",
        }

    @router.post("/agents/{agent_name}/reload")
    @serialized_agent_mutation
    async def reload_agent(agent_name: str):
        if runtime.agents_dir is None:
            raise HTTPException(400, "Requires agents_dir mode")
        if not is_valid_agent_name(agent_name):
            raise HTTPException(400, "Invalid agent name")
        if agent_name not in runtime.runners:
            raise HTTPException(404, f"Agent '{agent_name}' not found")
        if runtime.loader is None:
            raise HTTPException(500, "AgentLoader not initialized")
        staged = runtime.loader.begin_reload(agent_name)
        try:
            new_agent = await run_blocking_to_completion(
                staged.load, operation_name='Agent reload import',
            )
            runtime.prepare_agent(new_agent)
            new_runner = runtime.build_runner(agent_name, new_agent)
            async with staged.publication():
                staged.commit()
                runtime.loaded_agents[agent_name] = new_agent
                runtime.runners[agent_name] = new_runner
        except BaseException as exc:
            await run_blocking_to_completion(staged.rollback, operation_name='Agent reload rollback')
            if not isinstance(exc, Exception):
                raise
            if isinstance(exc, AgentHostBindingRequiredError):
                raise HTTPException(500, detail=load_error_record(exc)) from None
            raise HTTPException(
                500,
                f"Reload failed: {public_exception_summary(exc)}",
            ) from None
        return {
            "name": agent_name,
            "status": "reloaded",
            "model": getattr(new_agent, "model", ""),
        }

    def require_agent_root(agent_name: str) -> Path:
        if runtime.agents_dir is None:
            raise HTTPException(400, "Requires agents_dir mode")
        if agent_name not in runtime.runners:
            raise HTTPException(404, f"Agent '{agent_name}' not found")
        agent_dir = runtime.agents_dir / agent_name
        _reject_symlink_path(runtime.agents_dir, agent_dir)
        return agent_dir

    @router.get("/agents/{agent_name}/aisops")
    async def list_agent_aisops(agent_name: str, response: Response):
        agent_dir = require_agent_root(agent_name)
        aisop_dir = agent_dir / "aiap"
        _reject_symlink_path(agent_dir, aisop_dir)
        if not aisop_dir.is_dir():
            set_blueprint_scan_headers(response, [])
            return []
        results = await run_blueprint_scan(scan_aisops, aisop_dir)
        set_blueprint_scan_headers(response, results)
        return results

    @router.post("/agents/{agent_name}/aisops/delete")
    async def delete_agent_aisop(agent_name: str, req: DeleteAisopRequest):
        agent_dir_unresolved = require_agent_root(agent_name)
        runtime.require_resource_mutation(agent_name)
        p = req.path.replace("\\", "/")
        if not p.startswith("aiap/"):
            raise HTTPException(400, "Invalid path")
        if ".." in p:
            raise HTTPException(400, "Path traversal not allowed")
        agent_dir = agent_dir_unresolved.resolve()
        target = agent_dir_unresolved / p
        _reject_symlink_path(agent_dir, target)
        try:
            target.resolve().relative_to(agent_dir)
        except ValueError:
            raise HTTPException(400, "Path outside agent directory") from None
        async with runtime.package_mutation_lock, runtime.agent_mutation_lock:
            runtime.require_resource_mutation(agent_name)
            if agent_name not in runtime.runners:
                raise HTTPException(404, f"Agent '{agent_name}' not found")
            if p.endswith(".aisop.json"):
                if p.split("/")[-1] == "main.aisop.json":
                    raise HTTPException(
                        400,
                        "Cannot delete main.aisop.json (entry point)",
                    )
                if not target.is_file():
                    raise HTTPException(404, f"AISOP file not found: {req.path}")
                try:
                    await run_blocking_to_completion(
                        target.unlink,
                        operation_name="Agent AISOP file deletion",
                    )
                except OSError as exc:
                    raise HTTPException(
                        500,
                        f"Failed to delete AISOP file: {public_exception_summary(exc)}",
                    ) from None
                return {"path": req.path, "status": "deleted"}
            if not target.is_dir():
                raise HTTPException(404, f"AISOP group not found: {req.path}")
            try:
                await run_blocking_to_completion(
                    remove_tree,
                    target,
                    operation_name="Agent AISOP group deletion",
                )
            except OSError as exc:
                raise HTTPException(
                    500,
                    f"Failed to delete AISOP group: {public_exception_summary(exc)}",
                ) from None
            return {"path": req.path, "status": "deleted"}

    @router.get("/aisop-library")
    async def list_aiap_store(response: Response):
        if runtime.agents_dir is None:
            raise HTTPException(400, "Requires agents_dir mode")
        lib_dir = runtime.agents_dir / "aiap_store"
        _reject_symlink_path(runtime.agents_dir, lib_dir)
        if not lib_dir.is_dir():
            set_blueprint_scan_headers(response, [])
            return []
        results = await run_blueprint_scan(scan_aisops, lib_dir)
        set_blueprint_scan_headers(response, results)
        return results

    @router.post("/agents/{agent_name}/aisops/add-from-library")
    async def add_aisop_from_library(
        agent_name: str,
        req: AddFromLibraryRequest,
    ):
        require_agent_root(agent_name)
        runtime.require_resource_mutation(agent_name)
        assert runtime.agents_dir is not None
        suffix = "_aiap" if req.group.endswith("_aiap") else "_aisop"
        try:
            group = validate_package_name(req.group, suffix)
        except StoreValidationError as exc:
            raise HTTPException(400, str(exc)) from None
        async with runtime.package_mutation_lock, runtime.agent_mutation_lock:
            runtime.require_resource_mutation(agent_name)
            agent_dir = require_agent_root(agent_name)
            source_root = runtime.agents_dir / "aiap_store"
            _reject_symlink_path(runtime.agents_dir, source_root)
            dest_root = agent_dir / "aiap"
            _reject_symlink_path(agent_dir, dest_root)
            src, dest = source_root / group, dest_root / group
            if not src.is_dir():
                raise HTTPException(404, f"Library package '{group}' not found")
            if dest.exists():
                raise HTTPException(409, f"'{group}' already exists in this agent")
            try:
                await run_blocking_to_completion(
                    copy_package_dir,
                    src,
                    dest,
                    operation_name="Agent AIAP package installation",
                    allowed_source_root=source_root,
                    allowed_dest_root=dest_root,
                )
            except FileExistsError:
                raise HTTPException(
                    409,
                    f"'{group}' already exists in this agent",
                ) from None
            except StoreClientError as exc:
                raise HTTPException(400, str(exc)) from None
        return {"group": group, "status": "added"}

    @router.get("/agents/{agent_name}/aisps")
    async def list_agent_aisps(agent_name: str, response: Response):
        agent_dir = require_agent_root(agent_name)
        aisp_dir = agent_dir / "aisp"
        _reject_symlink_path(agent_dir, aisp_dir)
        if not aisp_dir.is_dir():
            set_blueprint_scan_headers(response, [])
            return []
        results = await run_blueprint_scan(scan_aisps, aisp_dir)
        set_blueprint_scan_headers(response, results)
        return results

    @router.post("/agents/{agent_name}/aisps/delete")
    async def delete_agent_aisp(agent_name: str, req: DeleteAisopRequest):
        agent_dir_unresolved = require_agent_root(agent_name)
        runtime.require_resource_mutation(agent_name)
        p = req.path.replace("\\", "/")
        if not p.startswith("aisp/"):
            raise HTTPException(400, "Invalid path")
        if ".." in p:
            raise HTTPException(400, "Path traversal not allowed")
        if not p.rstrip("/").endswith("_aisp"):
            raise HTTPException(
                400,
                "Only whole *_aisp skill folders can be deleted",
            )
        agent_dir = agent_dir_unresolved.resolve()
        target = agent_dir_unresolved / p
        _reject_symlink_path(agent_dir, target)
        try:
            target.resolve().relative_to(agent_dir)
        except ValueError:
            raise HTTPException(400, "Path outside agent directory") from None
        async with runtime.package_mutation_lock, runtime.agent_mutation_lock:
            runtime.require_resource_mutation(agent_name)
            if agent_name not in runtime.runners:
                raise HTTPException(404, f"Agent '{agent_name}' not found")
            if not target.is_dir():
                raise HTTPException(404, f"AISP skill not found: {req.path}")
            try:
                await run_blocking_to_completion(
                    remove_tree,
                    target,
                    operation_name="Agent AISP skill deletion",
                )
            except OSError as exc:
                raise HTTPException(
                    500,
                    f"Failed to delete AISP skill: {public_exception_summary(exc)}",
                ) from None
        return {"path": req.path, "status": "deleted"}

    @router.get("/aisp-library")
    async def list_aisp_store(response: Response):
        if runtime.agents_dir is None:
            raise HTTPException(400, "Requires agents_dir mode")
        lib_dir = runtime.agents_dir / "aisp_store"
        _reject_symlink_path(runtime.agents_dir, lib_dir)
        if not lib_dir.is_dir():
            set_blueprint_scan_headers(response, [])
            return []
        results = await run_blueprint_scan(scan_aisps, lib_dir)
        set_blueprint_scan_headers(response, results)
        return results

    @router.post("/agents/{agent_name}/aisps/add-from-library")
    async def add_aisp_from_library(
        agent_name: str,
        req: AddAispFromLibraryRequest,
    ):
        require_agent_root(agent_name)
        runtime.require_resource_mutation(agent_name)
        assert runtime.agents_dir is not None
        try:
            skill = validate_package_name(req.skill, "_aisp")
        except StoreValidationError as exc:
            raise HTTPException(400, str(exc)) from None
        async with runtime.package_mutation_lock, runtime.agent_mutation_lock:
            runtime.require_resource_mutation(agent_name)
            agent_dir = require_agent_root(agent_name)
            source_root = runtime.agents_dir / "aisp_store"
            _reject_symlink_path(runtime.agents_dir, source_root)
            dest_root = agent_dir / "aisp"
            _reject_symlink_path(agent_dir, dest_root)
            src, dest = source_root / skill, dest_root / skill
            if not src.is_dir():
                raise HTTPException(404, f"Library skill '{skill}' not found")
            if dest.exists():
                raise HTTPException(409, f"'{skill}' already exists in this agent")
            try:
                await run_blocking_to_completion(
                    copy_package_dir,
                    src,
                    dest,
                    operation_name="Agent AISP package installation",
                    allowed_source_root=source_root,
                    allowed_dest_root=dest_root,
                )
            except FileExistsError:
                raise HTTPException(
                    409,
                    f"'{skill}' already exists in this agent",
                ) from None
            except StoreClientError as exc:
                raise HTTPException(400, str(exc)) from None
        return {"skill": skill, "status": "added"}

    return router


__all__ = ["create_agent_router"]
