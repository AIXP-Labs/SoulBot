"""EventBus — async publish/subscribe with exact, prefix, and wildcard matching."""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from collections import deque
from concurrent.futures import Future as ConcurrentFuture
from dataclasses import dataclass, field
from functools import lru_cache, partial
from types import BuiltinFunctionType, FunctionType, MethodType
from typing import Awaitable, Callable

from ..privacy import public_exception_summary
from .events import BusEvent

logger = logging.getLogger(__name__)

Handler = Callable[[BusEvent], Awaitable[None]]
_CALLBACK_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")


def _callback_name(handler: Handler) -> str:
    """Return a bounded identity without rendering callback objects or arguments.

    Only builtin function/method metadata is read. Arbitrary callable objects
    can implement failing or content-bearing __name__/__str__/__repr__, so
    their diagnostic name is deliberately generic. Partial arguments are never
    inspected, including when their underlying function cannot be named.
    """
    prefix = ""
    try:
        for _ in range(4):
            if type(handler) is not partial:
                break
            prefix = "partial:"
            handler = handler.func
        if type(handler) is MethodType:
            handler = handler.__func__
        if type(handler) in (FunctionType, BuiltinFunctionType):
            name = handler.__name__
            if type(name) is str and (name == "<lambda>" or _CALLBACK_NAME_RE.fullmatch(name)):
                return prefix + name
    except Exception:  # noqa: BLE001 - diagnostics must not disrupt independent deliveries
        pass
    return prefix + "callable"


@dataclass
class Subscription:
    """A single handler registration."""

    handler: Handler
    priority: int = 0
    filter_func: Callable[[BusEvent], bool] | None = None
    loop: asyncio.AbstractEventLoop | None = field(default=None, repr=False)


@dataclass
class DeadLetterEntry:
    """Record of a failed event delivery."""

    event: BusEvent
    handler_name: str
    error: str
    timestamp: float = field(default_factory=time.time)


class EventBus:
    """Async event bus with exact, prefix, and wildcard subscriptions.

    Features:
    - **Exact match**: ``subscribe("agent.response", handler)``
    - **Prefix match**: ``subscribe("agent.*", handler)`` matches all ``agent.xxx``
    - **Wildcard**: ``subscribe("*", handler)`` receives every event
    - **Priority**: Higher-priority matching handlers are scheduled first;
      handlers still run concurrently, rather than forming a serial barrier
    - **Dead letter queue**: Failed deliveries are recorded
    - **Replay**: Historical events can be replayed to new handlers
    """

    def __init__(
        self,
        history_size: int = 0,
        dead_letter_size: int = 500,
        *,
        retain_dead_letter_data: bool = False,
    ) -> None:
        if history_size < 0:
            raise ValueError("history_size must be non-negative")
        if dead_letter_size < 0:
            raise ValueError("dead_letter_size must be non-negative")
        # Exact match: event_type -> [Subscription]
        self._exact: dict[str, list[Subscription]] = {}
        # Prefix match: prefix -> [Subscription]  (e.g. "agent" matches "agent.response")
        self._prefix: dict[str, list[Subscription]] = {}
        # Wildcard: [Subscription]
        self._wildcard: list[Subscription] = []

        self._history: deque[BusEvent] = deque(maxlen=history_size)
        self._dead_letters: deque[DeadLetterEntry] = deque(maxlen=dead_letter_size)
        self._retain_dead_letter_data = retain_dead_letter_data

        self._published_count = 0
        self._delivered_count = 0
        self._failed_count = 0
        self._background_dropped_count = 0
        self._known_loops: set[asyncio.AbstractEventLoop] = set()

        # The web server and Telegram may publish from different threads and
        # event loops.  A regular lock protects only short synchronous state
        # snapshots; handlers always run after it is released.
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    # Subscribe / Unsubscribe
    # ------------------------------------------------------------------

    def subscribe(
        self,
        event_type: str,
        handler: Handler,
        *,
        priority: int = 0,
        filter_func: Callable[[BusEvent], bool] | None = None,
    ) -> str:
        """Subscribe a handler to an event type.

        Thread-safe via internal lock (synchronous callers may use this
        directly; the lock is acquired in :meth:`publish` and other async
        paths).

        Args:
            event_type: Exact type (``"agent.response"``),
                prefix (``"agent.*"``), or wildcard (``"*"``).
            handler: Async callable receiving a :class:`BusEvent`.
            priority: Higher values execute first.
            filter_func: Optional predicate; handler only invoked when True.

        Returns:
            Subscription ID string.
        """
        try:
            owner_loop = asyncio.get_running_loop()
        except RuntimeError:
            owner_loop = None
        sub = Subscription(
            handler=handler,
            priority=priority,
            filter_func=filter_func,
            loop=owner_loop,
        )

        with self._lock:
            if owner_loop is not None:
                self._remember_loop_locked(owner_loop)
            if event_type == "*":
                self._wildcard.append(sub)
                self._wildcard.sort(key=lambda s: s.priority, reverse=True)
            elif event_type.endswith(".*"):
                prefix = event_type[:-2]
                self._prefix.setdefault(prefix, []).append(sub)
                self._prefix[prefix].sort(key=lambda s: s.priority, reverse=True)
            else:
                self._exact.setdefault(event_type, []).append(sub)
                self._exact[event_type].sort(key=lambda s: s.priority, reverse=True)

        return f"{event_type}:{id(handler)}"

    def unsubscribe(self, event_type: str, handler: Handler) -> bool:
        """Remove a handler subscription.

        Returns:
            True if the handler was found and removed.
        """
        with self._lock:
            if event_type == "*":
                before = len(self._wildcard)
                self._wildcard = [
                    s for s in self._wildcard if not self._same_handler(s.handler, handler)
                ]
                return len(self._wildcard) < before

            if event_type.endswith(".*"):
                prefix = event_type[:-2]
                subs = self._prefix.get(prefix)
                if subs is None:
                    return False
                before = len(subs)
                self._prefix[prefix] = [
                    s for s in subs if not self._same_handler(s.handler, handler)
                ]
                if not self._prefix[prefix]:
                    del self._prefix[prefix]
                return len(self._prefix.get(prefix, [])) < before

            subs = self._exact.get(event_type)
            if subs is None:
                return False
            before = len(subs)
            self._exact[event_type] = [
                s for s in subs if not self._same_handler(s.handler, handler)
            ]
            if not self._exact[event_type]:
                del self._exact[event_type]
            return len(self._exact.get(event_type, [])) < before

    # ------------------------------------------------------------------
    # Publish
    # ------------------------------------------------------------------

    def bind_current_loop(self) -> asyncio.AbstractEventLoop:
        """Register the caller's running loop as a cross-thread dispatcher.

        Frameworks commonly construct subscriptions before their runtime loop
        exists. Startup hooks should bind the loop explicitly so the first
        worker-thread publication is not dropped while waiting for an earlier
        in-loop publish to discover it implicitly.
        """
        loop = asyncio.get_running_loop()
        with self._lock:
            self._remember_loop_locked(loop)
        return loop

    async def publish(self, event: BusEvent) -> int:
        """Publish an event to all matching subscribers.

        Subscriber lists are snapshot under lock to prevent races with
        concurrent ``subscribe`` / ``unsubscribe`` calls.  Handlers are
        invoked **outside** the lock so they cannot deadlock the bus.

        Returns:
            Number of handlers that received the event successfully.
        """
        current_loop = asyncio.get_running_loop()

        # Snapshot subscriber lists under a cross-thread lock.
        with self._lock:
            self._remember_loop_locked(current_loop)
            self._published_count += 1
            if self._history.maxlen:
                self._history.append(event)
            subscribers: list[Subscription] = []

            # 1. Exact match
            subscribers.extend(self._exact.get(event.type, []))

            # 2. Prefix match — cached prefix extraction avoids repeated
            #    split/join on the same event type (e.g. "agent.response")
            for prefix in self._extract_prefixes(event.type):
                subs = self._prefix.get(prefix)
                if subs:
                    subscribers.extend(subs)

            # 3. Wildcard
            subscribers.extend(self._wildcard)
            # Priority applies to the union of matching subscription kinds.
            # Stable ties retain the existing matching/registration order.
            subscribers.sort(key=lambda sub: sub.priority, reverse=True)

        # Apply filter + invoke concurrently (outside lock)
        handler_infos: list[tuple[Subscription, str]] = []
        for sub in subscribers:
            name = "callable"
            try:
                name = _callback_name(sub.handler)
                if sub.filter_func and not sub.filter_func(event):
                    continue
            except Exception as exc:
                self._record_failure(event, name, exc)
                continue
            handler_infos.append((sub, name))

        if not handler_infos:
            return 0

        tasks = [self._invoke_subscription(sub, event) for sub, _ in handler_infos]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        delivered = 0
        for (_, handler_name), result in zip(handler_infos, results, strict=True):
            if isinstance(result, BaseException):
                self._record_failure(event, handler_name, result)
            else:
                delivered += 1
                with self._lock:
                    self._delivered_count += 1

        return delivered

    def publish_background(
        self,
        event: BusEvent,
    ) -> asyncio.Task[int] | ConcurrentFuture[int] | None:
        """Schedule a publish without requiring the caller to own an event loop.

        Synchronous command and API service methods run in worker threads. If
        the caller has no loop, dispatch through any live loop previously seen
        by this bus. Subscriber callbacks are still forwarded to the loop that
        owned their subscription by :meth:`_invoke_subscription`.
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop is not None:
            with self._lock:
                self._remember_loop_locked(loop)
            publication = self.publish(event)
            try:
                task = loop.create_task(publication)
            except BaseException:
                # A custom task factory may reject creation. The coroutine was
                # already constructed, so close it before preserving the error.
                publication.close()
                raise
            task.add_done_callback(self._observe_publish_task)
            return task

        for target_loop in self._live_known_loops():
            publication = self.publish(event)
            try:
                future = asyncio.run_coroutine_threadsafe(publication, target_loop)
            except RuntimeError:
                # The target can stop after the live-loop snapshot. Close the
                # unscheduled coroutine and try another known loop.
                publication.close()
                continue
            future.add_done_callback(self._observe_publish_task)
            return future

        with self._lock:
            self._background_dropped_count += 1
        return None

    # ------------------------------------------------------------------
    # Replay
    # ------------------------------------------------------------------

    async def replay(
        self,
        handler: Handler,
        event_type: str | None = None,
        last_n: int | None = None,
    ) -> int:
        """Replay historical events to a handler.

        Args:
            handler: Async callable to receive replayed events.
            event_type: Only replay events of this type (exact match).
            last_n: Only replay the last *n* matching events.

        Returns:
            Number of events successfully replayed.
        """
        with self._lock:
            events = list(self._history)
        if event_type:
            events = [e for e in events if e.type == event_type]
        if last_n:
            events = events[-last_n:]

        count = 0
        for event in events:
            handler_name = "callable"
            try:
                handler_name = _callback_name(handler)
                await self._safe_invoke(handler, event)
                count += 1
            except Exception as exc:
                self._record_failure(event, handler_name, exc)
        return count

    # ------------------------------------------------------------------
    # Stats & Dead Letters
    # ------------------------------------------------------------------

    def get_stats(self) -> dict:
        """Return bus statistics."""
        with self._lock:
            self._prune_known_loops_locked()
            return {
                "published": self._published_count,
                "delivered": self._delivered_count,
                "failed": self._failed_count,
                "background_dropped": self._background_dropped_count,
                "known_loops": len(self._known_loops),
                "history_size": len(self._history),
                "dead_letter_size": len(self._dead_letters),
                "exact_subscriptions": sum(len(v) for v in self._exact.values()),
                "prefix_subscriptions": sum(len(v) for v in self._prefix.values()),
                "wildcard_subscriptions": len(self._wildcard),
            }

    def get_dead_letters(self, last_n: int | None = None) -> list[DeadLetterEntry]:
        """Return dead letter entries."""
        with self._lock:
            entries = list(self._dead_letters)
        if last_n:
            entries = entries[-last_n:]
        return entries

    def clear_dead_letters(self) -> int:
        """Clear all dead letters, returning the count cleared."""
        with self._lock:
            count = len(self._dead_letters)
            self._dead_letters.clear()
            return count

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    @staticmethod
    async def _safe_invoke(handler: Handler, event: BusEvent) -> None:
        """Invoke handler, letting exceptions propagate for gather."""
        await handler(event)

    @staticmethod
    def _same_handler(left: Handler, right: Handler) -> bool:
        """Match stable callable identity, including recreated bound methods."""
        if left is right:
            return True
        return (
            getattr(left, "__self__", None) is getattr(right, "__self__", None)
            and getattr(left, "__func__", None) is getattr(right, "__func__", None)
            and getattr(left, "__func__", None) is not None
        )

    async def _invoke_subscription(
        self,
        subscription: Subscription,
        event: BusEvent,
    ) -> None:
        """Run a handler on the event loop that owned its subscription."""
        current_loop = asyncio.get_running_loop()
        owner_loop = subscription.loop
        if owner_loop is None or owner_loop is current_loop:
            await self._safe_invoke(subscription.handler, event)
            return
        if owner_loop.is_closed() or not owner_loop.is_running():
            raise RuntimeError("EventBus subscriber event loop is not running")
        invocation = self._safe_invoke(subscription.handler, event)
        try:
            future = asyncio.run_coroutine_threadsafe(invocation, owner_loop)
        except BaseException:
            # The owner loop can close after the state checks above but before
            # call_soon_threadsafe() accepts the callback.  Explicitly close
            # the never-scheduled coroutine so this race cannot emit a
            # "coroutine was never awaited" warning during shutdown.
            invocation.close()
            raise
        await asyncio.wrap_future(future)

    def _record_failure(
        self,
        event: BusEvent,
        handler_name: str,
        exc: BaseException,
    ) -> None:
        error_summary = public_exception_summary(exc)
        with self._lock:
            self._failed_count += 1
            self._dead_letters.append(
                DeadLetterEntry(
                    event=(
                        event
                        if self._retain_dead_letter_data
                        else event.model_copy(update={"data": {}})
                    ),
                    handler_name=handler_name,
                    error=error_summary,
                )
            )
        logger.warning(
            "EventBus: handler %s failed for %s: %s",
            handler_name,
            event.type,
            error_summary,
        )

    def _live_known_loops(self) -> tuple[asyncio.AbstractEventLoop, ...]:
        """Return running dispatch loops and discard loops already closed."""
        with self._lock:
            self._prune_known_loops_locked()
            return tuple(loop for loop in self._known_loops if loop.is_running())

    def _remember_loop_locked(self, loop: asyncio.AbstractEventLoop) -> None:
        """Remember one loop without retaining every closed predecessor."""
        self._prune_known_loops_locked()
        self._known_loops.add(loop)

    def _prune_known_loops_locked(self) -> None:
        self._known_loops = {loop for loop in self._known_loops if not loop.is_closed()}

    @staticmethod
    def _observe_publish_task(
        future: asyncio.Future[int] | ConcurrentFuture[int],
    ) -> None:
        if future.cancelled():
            return
        try:
            future.result()
        except Exception as exc:
            logger.warning(
                "EventBus background publish failed: %s",
                public_exception_summary(exc),
            )

    @staticmethod
    @lru_cache(maxsize=256)
    def _extract_prefixes(event_type: str) -> tuple[str, ...]:
        """Return all prefix segments for *event_type* (longest first).

        Cached so repeated publishes of the same event type avoid re-splitting.
        Example: ``"a.b.c"`` → ``("a.b", "a")``.
        """
        parts = event_type.split(".")
        return tuple(".".join(parts[:i]) for i in range(len(parts) - 1, 0, -1))
