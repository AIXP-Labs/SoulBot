"""Short Session/History commit admission, separate from whole-turn execution.

Official SQLite backends share 256 persistent stripe locks beside the Session
DB. No history body or transaction receipt is stored in those files. Bare
History APIs remain caller-owned; Runner uses the Session-qualified entry point.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import inspect
from pathlib import Path
from typing import TypeVar


_T = TypeVar('_T')


@dataclass
class _Admission:
    namespace: object
    stripe: int
    task: asyncio.Task
    active: bool = True


_held: ContextVar[tuple[_Admission, ...]] = ContextVar('session_history_commits', default=())


@asynccontextmanager
async def history_commit_lock(
    namespace: object, db_path: Path | None, app_name: str, user_id: str, session_id: str,
) -> AsyncIterator[None]:
    # Lazy imports keep Session service imports independent of RunManager.
    from ..runs.lifecycle_lock import _stripe, session_lifecycle_lock
    from ..runs.models import SessionKey

    key = SessionKey(app_name, user_id, session_id)
    stripe = _stripe(key)
    task = asyncio.current_task()
    if task is None:
        raise RuntimeError('Session History admission requires an asyncio task')
    for owner in _held.get():
        if owner.active and owner.namespace == namespace and owner.stripe == stripe:
            if owner.task is not task:
                raise RuntimeError('A child task cannot inherit Session History admission')
            yield
            return
    async with session_lifecycle_lock(namespace, db_path, key):
        owner = _Admission(namespace, stripe, task)
        token = _held.set((*_held.get(), owner))
        try:
            yield
        finally:
            owner.active = False
            _held.reset(token)


async def drain_history_commit(write: Callable[[], Awaitable[_T]]) -> _T:
    """Do not release admission while a cancelled caller's writer can commit."""
    operation = write()
    try:
        task = asyncio.ensure_future(operation)
    except BaseException:
        if inspect.iscoroutine(operation):
            operation.close()
        raise
    cancellation = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            cancellation = cancellation or exc
        except Exception:
            # The writer has settled. Preserve an earlier caller cancellation
            # so Runner's best-effort storage warning cannot turn it into success.
            break
    try:
        result = task.result()
    except Exception as exc:
        if cancellation is not None:
            raise cancellation from exc
        raise
    if cancellation is not None:
        raise cancellation
    return result
