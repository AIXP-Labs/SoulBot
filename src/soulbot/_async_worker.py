"""Cancellation-safe execution for synchronous callables."""

from __future__ import annotations

import asyncio
import inspect
import logging
import threading
from collections.abc import Callable
from concurrent.futures import CancelledError as FutureCancelledError
from concurrent.futures import Future
from typing import Any

from .privacy import public_exception_summary


logger = logging.getLogger(__name__)

_NOT_STARTED = object()
_detached_tasks: set[asyncio.Task[Any]] = set()
_detached_tasks_lock = threading.Lock()


def _consume_task(task: asyncio.Task[Any]) -> None:
    """Release one detached task after retrieving any terminal exception."""
    with _detached_tasks_lock:
        _detached_tasks.discard(task)
    if task.cancelled():
        return
    try:
        task.exception()
    except BaseException:
        # The thread-safe completion future reports the privacy-safe failure.
        pass


def _dispose_late_awaitable(result: object, operation_name: str) -> None:
    """Dispose an awaitable returned after its caller stopped waiting."""
    if not inspect.isawaitable(result):
        return

    if isinstance(result, asyncio.Future):
        if result.done() and not result.cancelled():
            try:
                result.exception()
            except BaseException:
                pass
        elif not result.done():
            try:
                result.get_loop().call_soon_threadsafe(result.cancel)
            except RuntimeError:
                pass
    else:
        close = getattr(result, "close", None)
        if callable(close):
            close()

    logger.warning(
        "Detached synchronous %s returned an awaitable after its caller "
        "stopped; awaitable was not executed",
        operation_name,
    )


def _observe_completion(
    completion: Future[Any],
    operation_name: str,
) -> None:
    """Observe a detached worker independently of its asyncio event loop."""
    try:
        result = completion.result()
    except FutureCancelledError:
        return
    except BaseException as exc:
        logger.warning(
            "Detached synchronous %s later failed: %s",
            operation_name,
            public_exception_summary(exc),
        )
        return
    if result is not _NOT_STARTED:
        _dispose_late_awaitable(result, operation_name)


async def run_sync_callable(
    func: Callable[..., Any],
    /,
    *args: Any,
    operation_name: str,
    **kwargs: Any,
) -> Any:
    """Run a sync callable and retain late outcomes after cancellation."""
    return await _run_sync_callable(func, args, kwargs, operation_name, None)


async def run_tracked_sync_callable(
    func: Callable[[], Any],
    /,
    *,
    operation_name: str,
    completion_callback: Callable[[Future[Any]], None] | None,
) -> Any:
    """Observe a no-argument wrapper without reserving application keywords."""
    return await _run_sync_callable(func, (), {}, operation_name, completion_callback)


async def _run_sync_callable(
    func: Callable[..., Any],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    operation_name: str,
    completion_callback: Callable[[Future[Any]], None] | None,
) -> Any:
    """Run a sync callable without losing late results after cancellation.

    Python cannot stop a running worker thread. If the caller is cancelled,
    this helper keeps the worker observable, closes a late coroutine result,
    and reports a late exception without exposing its message. Work that has
    not started is cancelled before the user callable is entered.
    """
    completion: Future[Any] = Future()
    if completion_callback is not None:
        completion_callback(completion)

    def invoke() -> Any:
        if not completion.set_running_or_notify_cancel():
            return _NOT_STARTED
        try:
            result = func(*args, **kwargs)
        except BaseException as exc:
            completion.set_exception(exc)
            raise
        completion.set_result(result)
        return result

    task = asyncio.create_task(
        asyncio.to_thread(invoke),
        name="soulbot-sync-call",
    )
    try:
        # asyncio.wait() leaves *task* running when this waiter is cancelled.
        # Unlike shield(), it does not create a wrapper future that Python 3.14
        # may log with the worker's raw exception and traceback.
        await asyncio.wait((task,))
        return task.result()
    except asyncio.CancelledError:
        with _detached_tasks_lock:
            _detached_tasks.add(task)
        task.add_done_callback(_consume_task)
        completion.add_done_callback(
            lambda completed: _observe_completion(completed, operation_name)
        )
        if completion.cancel():
            task.cancel()
        raise


__all__ = ["run_sync_callable", "run_tracked_sync_callable"]
