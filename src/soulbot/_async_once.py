"""Cross-event-loop asynchronous initialization helpers."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable
from concurrent.futures import Future


class CrossLoopAsyncOnce:
    """Run one async initializer once, even when callers use different loops.

    ``asyncio.Lock`` cannot coordinate services shared by FastAPI and connector
    threads because each thread owns a different event loop.  A concurrent
    future provides a thread-safe completion signal that each caller can wrap
    in its own loop.
    """

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._future: Future[None] | None = None

    async def run(self, initializer: Callable[[], Awaitable[None]]) -> None:
        """Run *initializer* once and propagate its result to every caller.

        A failed or cancelled attempt is not cached, so a later caller can
        retry initialization.  Cancelling a waiter does not cancel the shared
        completion future or the owner performing the initialization.
        """
        with self._guard:
            future = self._future
            if future is None:
                future = Future()
                self._future = future
                owner = True
            else:
                owner = False

        if not owner:
            await asyncio.shield(asyncio.wrap_future(future))
            return

        try:
            await initializer()
        except BaseException as exc:
            future.set_exception(exc)
            with self._guard:
                if self._future is future:
                    self._future = None
            raise
        else:
            future.set_result(None)
