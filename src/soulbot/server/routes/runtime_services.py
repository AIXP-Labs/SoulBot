"""Schedule, message, and heartbeat routes with explicit service dependencies."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from ...messaging.message_entry import is_valid_message_id
from ...scheduler.heartbeat_store import MAX_HEARTBEAT_QUERY_OFFSET

_MESSAGE_STATUSES = frozenset({
    "pending",
    "processing",
    "delivered",
    "failed",
    "cancelled",
})


@dataclass(frozen=True, slots=True)
class RuntimeServiceRoutes:
    """Router plus lifecycle callbacks owned by its optional services."""

    router: APIRouter
    startup: tuple[Callable[[], Awaitable[None]], ...] = ()
    shutdown: tuple[Callable[[], Awaitable[None]], ...] = ()


def _validate_message_id(entry_id: str) -> None:
    if not is_valid_message_id(entry_id):
        raise HTTPException(
            400,
            "Invalid message id: must start with an alphanumeric and "
            "contain 1-64 chars of [A-Za-z0-9_.-]",
        )


def create_runtime_service_routes(
    *,
    schedule_service: Any | None,
    message_service: Any | None,
    heartbeat_store: Any | None,
    summarize_exception: Callable[[BaseException], str],
    logger: logging.Logger,
) -> RuntimeServiceRoutes:
    """Create optional operational routes without capturing application state."""
    router = APIRouter()
    startup: list[Callable[[], Awaitable[None]]] = []
    shutdown: list[Callable[[], Awaitable[None]]] = []

    if schedule_service is not None:

        @router.get("/schedule/list")
        async def schedule_list(status: str | None = None):
            return await asyncio.to_thread(schedule_service.list, status=status)

        @router.get("/schedule/{entry_id}")
        async def schedule_get(entry_id: str):
            try:
                return await asyncio.to_thread(schedule_service.get, id=entry_id)
            except ValueError:
                raise HTTPException(404, "Schedule entry not found") from None

        @router.post("/schedule/{entry_id}/cancel")
        async def schedule_cancel(entry_id: str):
            if entry_id.startswith("hb_"):
                raise HTTPException(
                    403,
                    "Heartbeat seeds cannot be cancelled via the web UI. "
                    "To disable heartbeat, remove the `heartbeat=` parameter "
                    "in the agent's agent.py.",
                )
            try:
                return await asyncio.to_thread(schedule_service.cancel, id=entry_id)
            except ValueError:
                raise HTTPException(404, "Schedule entry not found") from None

    if message_service is not None:

        @router.get("/message/list")
        async def message_list(
            status: str | None = None,
            from_agent: str | None = None,
            to_agent: str | None = None,
            parent_id: str | None = None,
            limit: int = Query(default=100, ge=1, le=1000),
        ):
            if status is not None and status not in _MESSAGE_STATUSES:
                raise HTTPException(
                    400,
                    f"Invalid status '{status}'. Allowed: {sorted(_MESSAGE_STATUSES)}",
                )
            if parent_id is not None:
                _validate_message_id(parent_id)
            return await asyncio.to_thread(
                message_service.list,
                status=status,
                from_agent=from_agent,
                to_agent=to_agent,
                parent_id=parent_id,
                limit=limit,
            )

        @router.get("/message/health")
        async def message_health():
            return await asyncio.to_thread(message_service.get_health)

        @router.get("/message/{entry_id}")
        async def message_get(entry_id: str):
            _validate_message_id(entry_id)
            entry = await asyncio.to_thread(message_service.get, id=entry_id)
            if not entry:
                raise HTTPException(404, f"Message {entry_id} not found")
            return entry

        @router.post("/message/{entry_id}/cancel")
        async def message_cancel(entry_id: str):
            _validate_message_id(entry_id)
            return await message_service.cancel(id=entry_id)

        async def restore_messages() -> None:
            try:
                count = await message_service.restore()
                if count:
                    logger.info(
                        "Restored %d pending agent message(s) on startup",
                        count,
                    )
            except Exception as exc:
                logger.warning(
                    "Failed to restore pending messages: %s",
                    summarize_exception(exc),
                )

        async def close_messages() -> None:
            try:
                await message_service.close(timeout=5.0)
            except Exception as exc:
                logger.warning(
                    "Failed to close message service cleanly: %s",
                    summarize_exception(exc),
                )

        startup.append(restore_messages)
        shutdown.append(close_messages)

    if heartbeat_store is not None:

        @router.get("/heartbeat/history")
        async def heartbeat_history(
            agent: str | None = None,
            limit: int = Query(default=50, ge=1, le=1000),
            offset: int = Query(
                default=0,
                ge=0,
                le=MAX_HEARTBEAT_QUERY_OFFSET,
            ),
        ):
            return await asyncio.to_thread(
                heartbeat_store.query,
                agent_name=agent,
                limit=limit,
                offset=offset,
            )

        @router.get("/heartbeat/count")
        async def heartbeat_count(agent: str | None = None):
            count = await asyncio.to_thread(
                heartbeat_store.count,
                agent_name=agent,
            )
            return {"count": count}

    return RuntimeServiceRoutes(
        router=router,
        startup=tuple(startup),
        shutdown=tuple(shutdown),
    )


__all__ = ["RuntimeServiceRoutes", "create_runtime_service_routes"]
