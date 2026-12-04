"""PluginInterface — base class for all plugins."""

from __future__ import annotations

import asyncio
import logging
import math
from contextlib import asynccontextmanager
from enum import Enum
from typing import TYPE_CHECKING, Any, AsyncIterator, ClassVar

if TYPE_CHECKING:
    from ..bus.event_bus import EventBus
    from ..bus.events import BusEvent

logger = logging.getLogger(__name__)

DEFAULT_BACKGROUND_TASK_STOP_TIMEOUT: float = 5.0


class PluginStatus(Enum):
    """Plugin lifecycle status."""

    CREATED = "created"
    INITIALIZED = "initialized"
    RUNNING = "running"
    STOPPED = "stopped"
    ERROR = "error"


class PluginInterface:
    """Base class for all plugins.

    Plugins provide modular, lifecycle-managed components that can:
    - Subscribe to EventBus events
    - Communicate with other plugins via ``call()``
    - Publish events via ``emit()``
    - Run named background tasks
    """

    name: ClassVar[str] = "base_plugin"
    version: ClassVar[str] = "0.0.0"
    dependencies: ClassVar[list[str]] = []
    background_task_stop_timeout: ClassVar[float] = DEFAULT_BACKGROUND_TASK_STOP_TIMEOUT

    def __init__(self) -> None:
        # Decorators define dependencies at class level; each live plugin gets
        # its own copy so instance-level edits cannot mutate sibling plugins.
        self.dependencies = list(type(self).dependencies)
        self._status: PluginStatus = PluginStatus.CREATED
        self._registry: Any = None  # PluginRegistry (avoid circular import)
        self._bus: EventBus | None = None
        self._background_tasks: dict[str, asyncio.Task] = {}
        self._retiring_background_tasks: set[asyncio.Task] = set()
        self._call_stack: set[str] = set()
        self._lifecycle_lock = asyncio.Lock()
        self._lifecycle_owner: asyncio.Task[Any] | None = None
        self._lifecycle_operation: str | None = None

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def status(self) -> PluginStatus:
        return self._status

    @property
    def is_running(self) -> bool:
        return self._status == PluginStatus.RUNNING

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def initialize(self, config: dict[str, Any] | None = None) -> None:
        """Initialize with configuration. Called before ``start()``."""
        self._status = PluginStatus.INITIALIZED

    async def start(self) -> bool:
        """Start the plugin. Calls ``on_start()`` for subclass logic."""
        async with self._lifecycle_transition("start"):
            return await self._start_locked()

    async def _start_locked(self) -> bool:
        """Start this plugin while its lifecycle lock is held."""
        if self._status == PluginStatus.RUNNING:
            return True
        self._retiring_background_tasks = {
            task for task in self._retiring_background_tasks if not task.done()
        }
        if self._retiring_background_tasks:
            raise RuntimeError(f"Plugin {self.name} still has background tasks stopping")
        if self._status == PluginStatus.CREATED:
            await self.initialize()
        try:
            await self.on_start()
            self._status = PluginStatus.RUNNING
            return True
        except BaseException:
            self._status = PluginStatus.ERROR
            raise

    async def on_start(self) -> None:
        """Override in subclass: custom start logic."""
        pass

    async def stop(self) -> None:
        """Stop the plugin. Cancels background tasks, calls ``on_stop()``."""
        async with self._lifecycle_transition("stop"):
            await self._stop_locked()

    async def _stop_locked(self) -> None:
        """Stop this plugin while its lifecycle lock is held."""
        was_stopped = self._status == PluginStatus.STOPPED
        if was_stopped and not self._background_tasks and not self._retiring_background_tasks:
            return
        try:
            tasks = list(
                {
                    *self._background_tasks.values(),
                    *self._retiring_background_tasks,
                }
            )
            timeout = self._validated_background_stop_timeout() if tasks else None
            for task in tasks:
                task.cancel()
            self._background_tasks.clear()
            self._retiring_background_tasks.update(tasks)
            if tasks:
                assert timeout is not None
                done, pending = await asyncio.wait(tasks, timeout=timeout)
                if done:
                    await asyncio.gather(*done, return_exceptions=True)
                    self._retiring_background_tasks.difference_update(done)
                if pending:
                    logger.warning(
                        "Plugin %s stop timed out after %.1fs; %d background "
                        "task(s) are still stopping",
                        self.name,
                        timeout,
                        len(pending),
                    )
            if was_stopped:
                return
            await self.on_stop()
        except BaseException:
            self._status = PluginStatus.ERROR
            raise
        else:
            self._status = PluginStatus.STOPPED

    @asynccontextmanager
    async def _lifecycle_transition(
        self,
        operation: str,
    ) -> AsyncIterator[None]:
        """Serialize lifecycle hooks and fail fast on same-task reentry."""
        current = asyncio.current_task()
        if current is not None and self._lifecycle_owner is current:
            raise RuntimeError(
                f"Cannot {operation} plugin {self.name} while lifecycle operation "
                f"'{self._lifecycle_operation}' is in progress"
            )

        async with self._lifecycle_lock:
            self._lifecycle_owner = current
            self._lifecycle_operation = operation
            try:
                yield
            finally:
                self._lifecycle_operation = None
                self._lifecycle_owner = None

    async def on_stop(self) -> None:
        """Override in subclass: custom stop/cleanup logic."""
        pass

    async def execute(self, params: dict[str, Any]) -> Any:
        """Execute a plugin action. Must be overridden by subclass."""
        raise NotImplementedError(f"{self.name} does not implement execute()")

    async def cleanup(self) -> None:
        """Final cleanup when plugin is unloaded."""
        pass

    # ------------------------------------------------------------------
    # Capabilities
    # ------------------------------------------------------------------

    def get_supported_actions(self) -> list[str]:
        """Return list of action names this plugin supports."""
        return []

    def get_supported_event_types(self) -> list[str]:
        """Return list of event types this plugin subscribes to."""
        return []

    async def handle_event(self, event: BusEvent) -> None:
        """Handle an EventBus event. Override in subclass."""
        pass

    # ------------------------------------------------------------------
    # Cross-plugin communication
    # ------------------------------------------------------------------

    async def call(self, plugin_name: str, params: dict[str, Any]) -> Any:
        """Call another plugin's ``execute()`` via the registry.

        The registry execution boundary owns circular-call detection so direct
        and plugin-mediated calls share the same complete call path.
        """
        if self._registry is None:
            raise RuntimeError("Plugin not registered")
        return await self._registry.execute(plugin_name, params)

    async def emit(self, event_type: str, data: dict[str, Any] | None = None) -> int:
        """Publish an event via the EventBus."""
        if self._bus is None:
            return 0
        from ..bus.events import BusEvent

        return await self._bus.publish(BusEvent(type=event_type, data=data or {}, source=self.name))

    # ------------------------------------------------------------------
    # Background tasks
    # ------------------------------------------------------------------

    def start_background_task(self, name: str, coro) -> None:
        """Start a named background task. Replaces existing task with same name."""
        try:
            task = asyncio.create_task(coro)
        except BaseException:
            close = getattr(coro, "close", None)
            if callable(close):
                close()
            raise
        old_task = self._background_tasks.get(name)
        self._background_tasks[name] = task
        task.add_done_callback(lambda completed: self._background_task_done(name, completed))
        if old_task is not None:
            self._retiring_background_tasks.add(old_task)
            old_task.cancel()

    def stop_background_task(self, name: str) -> bool:
        """Stop a named background task. Returns True if found."""
        task = self._background_tasks.pop(name, None)
        if task is not None:
            self._retiring_background_tasks.add(task)
            task.cancel()
            return True
        return False

    def _background_task_done(self, name: str, task: asyncio.Task) -> None:
        self._retiring_background_tasks.discard(task)
        if self._background_tasks.get(name) is task:
            self._background_tasks.pop(name, None)
        if task.cancelled():
            return
        try:
            task.result()
        except Exception as exc:
            logger.error(
                "Plugin %s background task %s failed: %s",
                self.name,
                name,
                type(exc).__name__,
            )

    def _validated_background_stop_timeout(self) -> float:
        try:
            timeout = float(self.background_task_stop_timeout)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "Plugin background task stop timeout must be a positive finite number"
            ) from exc
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Plugin background task stop timeout must be a positive finite number")
        return timeout
