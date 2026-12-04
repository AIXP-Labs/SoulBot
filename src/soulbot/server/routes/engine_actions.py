"""Execute Engine actions the human takes on a stopped run (alpha.104, 04 series doc 256 H5). Writes go through the engine's own
stop_flow.end_stopped_run (engine lock inside); the read-only engine_view module stays read-only."""

from __future__ import annotations

import asyncio
import importlib
from pathlib import Path

from fastapi import APIRouter, HTTPException

from ... import engine_hooks
from ...engine_identity import EngineOwnershipError, engine_session_lock, host_cache_path_safe
from ...runs import ActiveRunError, RunDeletionCapacityError, RunDeletionReconciliationPendingError, TerminalReconciliationPendingError
from ..app_state import ServerRuntime

_UNSET = object()


def _identity_ok(index: dict, lifecycle: dict, session_id: str) -> bool:
    """The D1 identity check (engine_hooks._legacy_d1_callback): index and lifecycle agree on session and trace."""
    return bool(
        index.get("session_id") == lifecycle.get("session_id") == str(session_id)
        and index.get("trace_id")
        and index.get("trace_id") == lifecycle.get("trace_id")
    )


def _stop_modules():
    """(stop_state, stop_flow) of the attached engine; None for an engine without stop support (alpha.102 / alpha.103)."""
    try:
        return importlib.import_module("lib.stop_state"), importlib.import_module("lib.stop_flow")
    except ImportError:
        return None


def _stopped_engine_run(app_name: str, session_id: str, *, engine_dir=_UNSET, user_id=None, legacy_users=None, owner_app_name=None) -> tuple[Path, str] | None:
    """alpha.104 (doc 256 H5, Q15 甲): (cache_dir, stop_id) of the session's latest engine run when it is stopped by the human;
    None when the app has no engine, the session no cache, the identity check fails, the engine has no stop support, or no
    stop is open. Read-only."""
    if engine_dir is _UNSET:
        engine_dir = engine_hooks.engine_dir_for(app_name)
    if engine_dir is None:
        return None
    cache_dir, index = engine_hooks._latest_cache_for_session(engine_dir, session_id, user_id=user_id, legacy_users=legacy_users, app_name=owner_app_name)
    if cache_dir is None:
        return None
    modules = _stop_modules()
    if modules is None:
        return None
    try:
        prepare = importlib.import_module("prepare_cache")
    except ImportError:   # an engine dir without its python_tools on sys.path: nothing to probe, the delete goes on
        return None
    if not _identity_ok(index, prepare._read_lifecycle(cache_dir), session_id):
        return None
    status = modules[0].stop_status(cache_dir)
    if not status.get("open"):
        return None
    return cache_dir, str(status.get("stop_id"))


def _supply_status(stop_state, cache_dir: Path) -> dict | None:
    """alpha.105: the run's supply record as lib.stop_state.supply_status projects it (a read); None for an engine without it."""
    reader = getattr(stop_state, "supply_status", None)
    if reader is None:
        return None
    try:
        return reader(cache_dir)
    except Exception:  # noqa: BLE001 - a broken record never blocks the end action; the 409 below says the run is not stopped
        return None


def _end_stopped_engine_run(cache_dir: Path) -> dict:
    """stop_flow.end_stopped_run by the human (engine lock inside; idempotent on a terminal run)."""
    stop_flow = importlib.import_module("lib.stop_flow")
    return stop_flow.end_stopped_run(cache_dir, "human")


def create_engine_actions_router(*, runtime: ServerRuntime) -> APIRouter:
    """Build the stopped-run action routes against one explicit application runtime."""
    router = APIRouter()

    async def end_idle_run(app_name: str, user_id: str, session_id: str):
        """Recheck identity and end natively while the host Session fence is held."""
        await runtime.get_routed_session(app_name, user_id, session_id, metadata_only=True)
        engine_dir = runtime.engine_dirs.get(app_name)
        if engine_dir is None:
            # Explicit Host bindings belong to the actual Agent admitted to this runtime.
            agent = runtime.loaded_agents.get(app_name)
            engine_dir = agent._engine_data_root if agent is not None else None
        elif runtime.agents_dir is not None and not engine_hooks.is_own_engine_dir(engine_dir, runtime.agents_dir):
            raise HTTPException(404, detail={"code": "NO_ENGINE_RUN"})
        if engine_dir is None:
            raise HTTPException(404, f"no Execute Engine for app '{app_name}'")
        if not host_cache_path_safe(engine_dir, engine_dir, directory=True):
            raise HTTPException(404, detail={"code": "NO_ENGINE_RUN"})
        async with (engine_session_lock(engine_dir, session_id),
                    runtime.session_service.session_membership_lock(runtime.cli_name or app_name, session_id)):
            await runtime.get_routed_session(app_name, user_id, session_id, metadata_only=True)
            legacy_users = await runtime.engine_session_users(app_name, user_id, session_id)
            cache_dir, index = engine_hooks._latest_cache_for_session(engine_dir, session_id, user_id=user_id, legacy_users=legacy_users, app_name=runtime.cli_name or app_name)
            if cache_dir is None:
                raise HTTPException(404, detail={"code": "NO_ENGINE_RUN"})
            prepare = importlib.import_module("prepare_cache")
            if not _identity_ok(index, prepare._read_lifecycle(cache_dir), session_id):
                raise HTTPException(409, detail={"code": "ENGINE_IDENTITY_MISMATCH", "cache_name": cache_dir.name})
            modules = _stop_modules()
            if modules is None:
                raise HTTPException(409, detail={"code": "ENGINE_HAS_NO_STOP_SUPPORT"})
            stop_state, stop_flow = modules
            status = stop_state.stop_status(cache_dir)
            if not status["open"]:
                # alpha.105 (doc 259 §2.10): no stop is open but the run waits for its supply (AUTHORIZED / WAIT_EXPIRED, either mode):
                # the engine view's 结束这一场 ends the wait by the human through the engine's own end_wait (terminate + close the record)
                supply = _supply_status(stop_state, cache_dir)
                if supply and supply.get("state") in getattr(stop_state, "SUPPLY_WAITING_STATES", ("AUTHORIZED", "WAIT_EXPIRED")):
                    supply_flow = importlib.import_module("lib.supply_flow")
                    result = await asyncio.to_thread(supply_flow.end_wait, cache_dir, by="human")
                    return {
                        "status": result["status"],
                        "cache_name": cache_dir.name,
                        "stop_id": None,
                        "run_state": result.get("run_state"),
                        "supply_state": "ENDED",
                    }
                raise HTTPException(
                    409,
                    detail={"code": "RUN_NOT_STOPPED", "cache_name": cache_dir.name, "run_state": index.get("run_state")},
                )
            # Registration is fenced across the whole native action. The callback
            # and its worker must settle before cancellation releases that fence.
            result = await asyncio.to_thread(stop_flow.end_stopped_run, cache_dir, "human")
            if result.get("status") == "NOT_STOPPED":   # lost race: the stop was resolved between the read and the write
                raise HTTPException(
                    409,
                    detail={"code": "RUN_NOT_STOPPED", "cache_name": cache_dir.name, "run_state": result.get("run_state")},
                )
            return {
                "status": result["status"],
                "cache_name": cache_dir.name,
                "stop_id": result.get("stop_id"),
                "run_state": result.get("run_state"),
            }

    @router.post("/apps/{app_name}/users/{user_id}/sessions/{session_id}/engine/stopped/end")
    async def end_stopped_run(app_name: str, user_id: str, session_id: str):
        """End a stopped Engine run only while this Session has no active host Run."""
        runtime.get_runner(app_name)
        runtime.validate_id(user_id, "user id")
        runtime.validate_id(session_id, "session id")
        key = runtime.session_key(app_name, user_id, session_id)
        try:
            return await runtime.run_manager.run_session_action(
                key, action=lambda: end_idle_run(app_name, user_id, session_id),
            )
        except ActiveRunError as exc:
            raise HTTPException(
                409, detail={"code": "SESSION_RUN_ACTIVE", "run_id": exc.record.run_id,
                             "status": exc.record.status.value},
            ) from None
        except EngineOwnershipError:
            raise HTTPException(404, detail={"code": "NO_ENGINE_RUN"}) from None
        except (TerminalReconciliationPendingError, RunDeletionCapacityError, RunDeletionReconciliationPendingError) as exc:
            raise HTTPException(503, detail={"code": exc.code}) from None

    return router


__all__ = ["create_engine_actions_router"]
