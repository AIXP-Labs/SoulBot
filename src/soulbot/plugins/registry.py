"""PluginRegistry — manages plugin lifecycle with topological ordering."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, AsyncIterator

from ..privacy import public_exception_summary
from .interface import PluginInterface, PluginStatus

if TYPE_CHECKING:
    from ..bus.event_bus import EventBus

logger = logging.getLogger(__name__)


class PluginRegistry:
    """Registry for managing plugins with dependency-ordered startup.

    Features:
    - Kahn topological sort for startup order
    - Dependency injection (EventBus)
    - Startup failure rollback
    - Cross-plugin execution
    """

    def __init__(self, bus: EventBus | None = None) -> None:
        self._plugins: dict[str, PluginInterface] = {}
        self._dependencies: dict[str, list[str]] = {}
        self._bus = bus
        self._call_stack: ContextVar[tuple[str, ...]] = ContextVar(
            f"soulbot_plugin_call_stack_{id(self)}",
            default=(),
        )
        self._subscriptions: dict[str, list[tuple[str, object]]] = {}
        self._lifecycle_lock = asyncio.Lock()
        self._lifecycle_owner: asyncio.Task[Any] | None = None
        self._lifecycle_operation: str | None = None

    @property
    def plugins(self) -> dict[str, PluginInterface]:
        """Return registered plugins."""
        return dict(self._plugins)

    def add_plugin(self, plugin_instance: PluginInterface) -> None:
        """Register a plugin instance and inject registry and bus references.

        Event subscriptions are attached by :meth:`start_all` only after the
        plugin reaches ``RUNNING``.  Registration alone must not make an
        inactive plugin visible to the event bus.
        """
        if not isinstance(plugin_instance, PluginInterface):
            raise TypeError("plugin_instance must implement PluginInterface")
        if self._lifecycle_operation is not None:
            raise RuntimeError(
                "Cannot add a plugin while registry lifecycle operation "
                f"'{self._lifecycle_operation}' is in progress"
            )
        if not plugin_instance.name or plugin_instance.name in self._plugins:
            raise ValueError(f"Plugin name is empty or already registered: {plugin_instance.name!r}")
        plugin_instance._registry = self
        plugin_instance._bus = self._bus
        self._plugins[plugin_instance.name] = plugin_instance
        self._dependencies[plugin_instance.name] = list(plugin_instance.dependencies)
        self._subscriptions[plugin_instance.name] = []

    async def remove_plugin(self, name: str) -> bool:
        """Remove a plugin, stopping it and unsubscribing from EventBus.

        Returns True if found and removed.
        """
        async with self._lifecycle_transition("remove"):
            return await self._remove_plugin_locked(name)

    async def _remove_plugin_locked(self, name: str) -> bool:
        """Remove one plugin while the registry lifecycle lock is held."""
        plugin = self._plugins.get(name)
        if plugin is None:
            return False

        dependents = sorted(
            plugin_name
            for plugin_name, dependencies in self._dependencies.items()
            if plugin_name != name and name in dependencies
        )
        if dependents:
            joined = ", ".join(dependents)
            raise ValueError(
                f"Cannot remove plugin '{name}'; required by: {joined}"
            )

        # Fence future event delivery before plugin-owned resources begin
        # shutting down. A delivery already snapshotted by EventBus may finish.
        self._unsubscribe_plugin(name)
        self._plugins.pop(name)
        self._dependencies.pop(name, None)
        self._subscriptions.pop(name, None)

        # ERROR/INITIALIZED plugins may still own partially-started resources
        # or retiring background tasks, so every non-stopped plugin is closed.
        cancellation: asyncio.CancelledError | None = None
        if plugin.status != PluginStatus.STOPPED:
            try:
                await plugin.stop()
            except asyncio.CancelledError as exc:
                cancellation = exc
                logger.info("Plugin %s removal stop was cancelled", name)
            except Exception as exc:
                logger.warning(
                    "Error stopping plugin %s during removal: %s",
                    name,
                    public_exception_summary(exc),
                )

        # Final cleanup
        try:
            await plugin.cleanup()
        except asyncio.CancelledError as exc:
            if cancellation is None:
                cancellation = exc
            logger.info("Plugin %s removal cleanup was cancelled", name)
        except Exception as exc:
            logger.warning(
                "Error cleaning up plugin %s: %s",
                name,
                public_exception_summary(exc),
            )

        plugin._registry = None
        plugin._bus = None

        if cancellation is not None:
            raise cancellation
        return True

    def get_plugin(self, name: str) -> PluginInterface | None:
        """Get a plugin by name."""
        return self._plugins.get(name)

    async def start_all(self) -> list[str]:
        """Start all plugins in topological order.

        If a plugin fails to start, all previously started plugins
        are stopped in reverse order (rollback).

        Returns:
            List of successfully started plugin names.

        Raises:
            Exception: Re-raises the original startup exception after rollback.
        """
        async with self._lifecycle_transition("start"):
            return await self._start_all_locked()

    async def _start_all_locked(self) -> list[str]:
        """Start all plugins while the registry lifecycle lock is held."""
        order = self._calculate_startup_order()
        started: list[str] = []
        started_now: list[str] = []

        for name in order:
            plugin = self._plugins[name]
            was_running = plugin.is_running
            try:
                await plugin.start()
                self._subscribe_plugin(name, plugin)
                if self._bus and not was_running:
                    from ..bus.events import BusEvent

                    await self._bus.publish(BusEvent(
                        type="plugin.started",
                        data={"name": name, "version": plugin.version},
                        source="registry",
                    ))
                started.append(name)
                if not was_running:
                    started_now.append(name)
            except BaseException as exc:
                error_summary = public_exception_summary(exc)
                if isinstance(exc, asyncio.CancelledError):
                    logger.info("Plugin %s startup was cancelled", name)
                else:
                    logger.error("Plugin %s failed to start: %s", name, error_summary)
                self._unsubscribe_plugin(name)
                try:
                    await plugin.stop()
                except BaseException as stop_exc:
                    logger.warning(
                        "Failed plugin %s cleanup failed: %s",
                        name,
                        public_exception_summary(stop_exc),
                    )
                if isinstance(exc, Exception):
                    plugin._status = PluginStatus.ERROR
                if self._bus and isinstance(exc, Exception):
                    from ..bus.events import BusEvent

                    try:
                        await self._bus.publish(BusEvent(
                            type="plugin.error",
                            data={"name": name, "error": error_summary},
                            source="registry",
                        ))
                    except BaseException as publish_exc:
                        logger.warning(
                            "Failed to publish plugin.error for %s: %s",
                            name,
                            public_exception_summary(publish_exc),
                        )
                # Rollback in reverse
                for rollback_name in reversed(started_now):
                    self._unsubscribe_plugin(rollback_name)
                    try:
                        await self._plugins[rollback_name].stop()
                    except BaseException as rollback_exc:
                        logger.warning(
                            "Plugin %s rollback failed: %s",
                            rollback_name,
                            public_exception_summary(rollback_exc),
                        )
                raise

        return started

    async def stop_all(self) -> list[str]:
        """Stop all running plugins in reverse topological order.

        Returns:
            List of successfully stopped plugin names.
        """
        async with self._lifecycle_transition("stop"):
            return await self._stop_all_locked()

    async def _stop_all_locked(self) -> list[str]:
        """Stop all plugins while the registry lifecycle lock is held."""
        try:
            order = self._calculate_startup_order()
        except ValueError as exc:
            # Shutdown must remain available for a registry whose graph was
            # invalid before startup (for example, an unknown dependency).
            logger.warning(
                "Invalid plugin dependency graph during shutdown; using "
                "reverse registration order: %s",
                public_exception_summary(exc),
            )
            order = list(self._plugins)
        stopped: list[str] = []
        cancellation: asyncio.CancelledError | None = None

        for name in reversed(order):
            plugin = self._plugins[name]
            self._unsubscribe_plugin(name)
            if plugin.status != PluginStatus.STOPPED:
                try:
                    await plugin.stop()
                    stopped.append(name)
                    if self._bus:
                        from ..bus.events import BusEvent

                        await self._bus.publish(BusEvent(
                            type="plugin.stopped",
                            data={"name": name},
                            source="registry",
                        ))
                except asyncio.CancelledError as exc:
                    if cancellation is None:
                        cancellation = exc
                    logger.info("Plugin %s stop was cancelled", name)
                except Exception as exc:
                    logger.error(
                        "Plugin %s stop error: %s",
                        name,
                        public_exception_summary(exc),
                    )

        if cancellation is not None:
            raise cancellation
        return stopped

    async def execute(self, plugin_name: str, params: dict[str, Any]) -> Any:
        """Execute a plugin's ``execute()`` method.

        Args:
            plugin_name: The target plugin name.
            params: Parameters passed to the plugin.

        Raises:
            KeyError: Plugin not found.
            RuntimeError: Plugin not running.
        """
        plugin = self._plugins.get(plugin_name)
        if plugin is None:
            raise KeyError(f"Plugin not found: {plugin_name}")
        if not plugin.is_running:
            raise RuntimeError(f"Plugin {plugin_name} is not running")
        call_stack = self._call_stack.get()
        if plugin_name in call_stack:
            call_path = " -> ".join((*call_stack, plugin_name))
            raise RuntimeError(f"Circular plugin call: {call_path}")
        token = self._call_stack.set((*call_stack, plugin_name))
        try:
            return await plugin.execute(params)
        finally:
            self._call_stack.reset(token)

    @asynccontextmanager
    async def _lifecycle_transition(
        self,
        operation: str,
    ) -> AsyncIterator[None]:
        """Serialize graph transitions and reject same-task lifecycle reentry."""
        current = asyncio.current_task()
        if current is not None and self._lifecycle_owner is current:
            raise RuntimeError(
                f"Cannot {operation} plugins while registry lifecycle operation "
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

    def _subscribe_plugin(
        self,
        name: str,
        plugin: PluginInterface,
    ) -> None:
        """Attach one stable handler per declared event while a plugin runs."""
        if self._bus is None or self._subscriptions.get(name):
            return

        subscriptions: list[tuple[str, object]] = []
        handler = plugin.handle_event
        seen: set[str] = set()
        try:
            for event_type in plugin.get_supported_event_types():
                if event_type in seen:
                    continue
                seen.add(event_type)
                self._bus.subscribe(event_type, handler)
                subscriptions.append((event_type, handler))
        except BaseException:
            for event_type, subscribed_handler in subscriptions:
                self._bus.unsubscribe(event_type, subscribed_handler)  # type: ignore[arg-type]
            raise
        self._subscriptions[name] = subscriptions

    def _unsubscribe_plugin(self, name: str) -> None:
        """Detach all subscriptions owned by one plugin, idempotently."""
        subscriptions = self._subscriptions.get(name, [])
        if self._bus:
            for event_type, handler in subscriptions:
                self._bus.unsubscribe(event_type, handler)  # type: ignore[arg-type]
        if name in self._subscriptions:
            self._subscriptions[name] = []

    def _calculate_startup_order(self) -> list[str]:
        """Kahn's algorithm for topological sort.

        Returns:
            Ordered list of plugin names.

        Raises:
            ValueError: Circular or missing dependency.
        """
        names = list(self._plugins.keys())
        in_degree: dict[str, int] = {n: 0 for n in names}
        adj: dict[str, list[str]] = {n: [] for n in names}

        for name, deps in self._dependencies.items():
            for dep in deps:
                if dep not in self._plugins:
                    raise ValueError(
                        f"Plugin '{name}' depends on unknown plugin '{dep}'"
                    )
                adj[dep].append(name)
                in_degree[name] += 1

        queue = deque(n for n in names if in_degree[n] == 0)
        result: list[str] = []

        while queue:
            node = queue.popleft()
            result.append(node)
            for neighbor in adj[node]:
                in_degree[neighbor] -= 1
                if in_degree[neighbor] == 0:
                    queue.append(neighbor)

        if len(result) != len(names):
            missing = set(names) - set(result)
            raise ValueError(f"Circular dependency detected: {missing}")

        return result
