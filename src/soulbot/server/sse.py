"""SSE response ownership for resources acquired before body iteration."""

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing

from sse_starlette.sse import EventSourceResponse
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from ..runs import RunEventRecord, RunNotFoundError


class LifecycleEventSourceResponse(EventSourceResponse):
    """Release response resources even if headers fail or the body never starts.

    The callback is synchronous so cancellation cannot interrupt cleanup. It
    must be idempotent because body-iterator users may also release resources.
    """

    def __init__(self, *args, close: Callable[[], None], **kwargs):
        super().__init__(*args, **kwargs)
        self._close = close

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._close()


class RunJournalEventSourceResponse(EventSourceResponse):
    """Own the journal subscription from terminal prefetch through stream close."""

    def __init__(self, events: AsyncGenerator[RunEventRecord, None], *, run_id: str, terminal: bool) -> None:
        self._events = events
        self._run_id = run_id
        self._terminal = terminal
        self._first: RunEventRecord | None = None
        super().__init__(self._journal_body(), headers={"X-SoulBot-Run-Id": run_id})

    @staticmethod
    def _event(event: RunEventRecord) -> dict[str, str]:
        return {"id": str(event.seq), "data": event.event_json.decode("utf-8")}

    async def _journal_body(self):
        try:
            if self._first is not None:
                yield self._event(self._first)
            async for event in self._events:
                yield self._event(event)
        except RunNotFoundError:
            if not self._terminal:
                raise
            # The response has started. Record the missing suffix without
            # inventing a journal entry or a final Run result.
            yield {"comment": "RUN_JOURNAL_REMOVED"}
        except asyncio.CancelledError:
            return

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async with aclosing(self._events):
            if self._terminal and scope.get("method") != "HEAD":
                try:
                    self._first = await anext(self._events, None)
                except RunNotFoundError:
                    response = JSONResponse({"detail": f"Run '{self._run_id}' not found"}, status_code=404)
                    await response(scope, receive, send)
                    return
            await super().__call__(scope, receive, send)
