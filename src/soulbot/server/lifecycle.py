"""Application lifecycle registration and cancellation-safe worker ownership."""

from __future__ import annotations

import asyncio
import logging
import inspect
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI

from ..privacy import public_exception_summary

logger = logging.getLogger(__name__)


async def run_blocking_to_completion(
    func,
    *args,
    operation_name: str,
    on_complete: Callable[[], None] | None = None,
    **kwargs,
) -> Any:
    """Keep an owned worker alive until its side-effect outcome is known."""
    operation = asyncio.create_task(asyncio.to_thread(func, *args, **kwargs))
    try:
        result = await asyncio.shield(operation)
    except asyncio.CancelledError:
        while not operation.done():
            try:
                await asyncio.shield(operation)
            except asyncio.CancelledError:
                continue
        try:
            result = operation.result()
        except Exception as exc:
            logger.warning(
                "Cancelled %s later failed: %s",
                operation_name,
                public_exception_summary(exc),
            )
        else:
            if on_complete is not None:
                on_complete()
        raise
    if on_complete is not None:
        on_complete()
    return result


def register_event_bus_owner(app: FastAPI, bus: Any | None) -> None:
    if bus is None:
        return

    async def bind_event_bus_loop() -> None:
        bus.bind_current_loop()

    app.router.add_event_handler("startup", bind_event_bus_loop)


def register_cron_lifecycle(
    app: FastAPI, cron: Any | None, *, schedule_service: Any | None = None,
) -> None:
    if cron is None and schedule_service is None:
        return

    async def start_cron() -> None:
        await cron.start()

    async def stop_cron() -> None:
        async def handoff() -> None:
            cancellation = None
            stages = (
                ('close schedule admission', getattr(schedule_service, 'begin_shutdown', None)),
                ('stop cron scheduler', getattr(cron, 'stop', None)),
                ('drain schedule metadata', getattr(schedule_service, 'drain_metadata', None)),
            )
            for name, operation in stages:
                if not callable(operation):
                    continue
                try:
                    result = operation()
                    if inspect.isawaitable(result):
                        result = await result
                    if name == 'drain schedule metadata' and isinstance(result, dict):
                        unfinished = result.get('unsettled_receiver_operations', 0)
                        failures = result.get('metadata_failures', 0)
                        if unfinished or failures:
                            logger.warning('Schedule shutdown observations: unfinished_receivers=%s metadata_failures=%s',
                                           unfinished, failures)
                except asyncio.CancelledError as exc:
                    cancellation = cancellation or exc
                except Exception as exc:
                    logger.warning('Failed to %s cleanly: %s', name, public_exception_summary(exc))
            if cancellation is not None:
                raise cancellation

        # Cancellation of the lifecycle waiter must not bypass the handoff
        # after bounded stop. Only this metadata operation is shielded, not
        # arbitrary user receivers or all application shutdown handlers.
        operation = handoff()
        try:
            owned = asyncio.create_task(operation)
        except BaseException:
            operation.close()
            raise
        cancellation = None
        while not owned.done():
            try:
                await asyncio.shield(owned)
            except asyncio.CancelledError as exc:
                cancellation = cancellation or exc
            except Exception:
                break
        try:
            owned.result()
        except BaseException as exc:
            if cancellation is not None:
                raise cancellation from exc
            raise
        if cancellation is not None:
            raise cancellation

    if cron is not None:
        app.router.add_event_handler("startup", start_cron)
    app.router.add_event_handler("shutdown", stop_cron)


def register_acp_pool_shutdown(app: FastAPI) -> None:
    async def close_acp_pools() -> None:
        from ..models.acp_llm import ACPLlm

        try:
            await ACPLlm.close_current_loop_pools()
        except Exception as exc:
            logger.warning(
                "Failed to close ACP pools cleanly: %s",
                public_exception_summary(exc),
            )

    app.router.add_event_handler("shutdown", close_acp_pools)


def register_run_manager_lifecycle(
    app: FastAPI,
    run_manager: Any,
    *,
    close_on_shutdown: bool,
) -> None:
    async def start_run_manager() -> None:
        await run_manager.start()

    app.router.add_event_handler("startup", start_run_manager)
    if close_on_shutdown:
        app.router.add_event_handler("shutdown", run_manager.shutdown)


__all__ = [
    "register_acp_pool_shutdown",
    "register_cron_lifecycle",
    "register_event_bus_owner",
    "register_run_manager_lifecycle",
    "run_blocking_to_completion",
]
