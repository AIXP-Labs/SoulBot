"""Tests for plugin startup failure rollback."""

import asyncio

import pytest

from soulbot.bus.event_bus import EventBus
from soulbot.bus.events import BusEvent
from soulbot.plugins.interface import PluginInterface, PluginStatus
from soulbot.plugins.registry import PluginRegistry


class TestStartupRollback:
    async def test_third_plugin_fails_rolls_back_first_two(self):
        stop_order = []

        class GoodPlugin(PluginInterface):
            async def on_stop(self):
                stop_order.append(self.name)

        class BadPlugin(PluginInterface):
            async def on_start(self):
                raise RuntimeError("startup failed")

        p1 = GoodPlugin()
        p1.name = "p1"
        p1.dependencies = []

        p2 = GoodPlugin()
        p2.name = "p2"
        p2.dependencies = ["p1"]

        p3 = BadPlugin()
        p3.name = "p3"
        p3.dependencies = ["p2"]

        registry = PluginRegistry()
        registry.add_plugin(p1)
        registry.add_plugin(p2)
        registry.add_plugin(p3)

        with pytest.raises(RuntimeError, match="startup failed"):
            await registry.start_all()

        # p1 and p2 should have been stopped (reversed order)
        assert stop_order == ["p2", "p1"]
        assert p1.status == PluginStatus.STOPPED
        assert p2.status == PluginStatus.STOPPED
        assert p3.status == PluginStatus.ERROR

    async def test_first_plugin_fails_no_rollback_needed(self):
        class BadPlugin(PluginInterface):
            name = "bad"
            async def on_start(self):
                raise RuntimeError("fail")

        registry = PluginRegistry()
        registry.add_plugin(BadPlugin())

        with pytest.raises(RuntimeError):
            await registry.start_all()

    async def test_failed_start_and_rollback_remove_event_subscriptions(self):
        bus = EventBus()
        received = []

        class ListenerPlugin(PluginInterface):
            name = "listener"

            def get_supported_event_types(self):
                return ["probe"]

            async def handle_event(self, event):
                received.append((self.name, self.status, event.type))

        class BadPlugin(ListenerPlugin):
            name = "bad"
            dependencies = ["listener"]

            async def on_start(self):
                raise RuntimeError("fail")

        listener = ListenerPlugin()
        bad = BadPlugin()
        registry = PluginRegistry(bus)
        registry.add_plugin(listener)
        registry.add_plugin(bad)

        with pytest.raises(RuntimeError, match="fail"):
            await registry.start_all()

        assert listener.status == PluginStatus.STOPPED
        assert bad.status == PluginStatus.ERROR
        assert bus.get_stats()["exact_subscriptions"] == 0
        assert await bus.publish(BusEvent(type="probe")) == 0
        assert received == []

    async def test_failure_does_not_stop_plugin_running_before_this_start_call(self):
        class BadPlugin(PluginInterface):
            name = "bad"
            dependencies = ["good"]

            async def on_start(self):
                raise RuntimeError("fail")

        good = PluginInterface()
        good.name = "good"
        registry = PluginRegistry()
        registry.add_plugin(good)
        await registry.start_all()
        registry.add_plugin(BadPlugin())

        with pytest.raises(RuntimeError, match="fail"):
            await registry.start_all()

        assert good.status == PluginStatus.RUNNING

    async def test_started_event_failure_stops_current_plugin_once(self):
        class FailingStartedBus(EventBus):
            async def publish(self, event):
                if event.type == "plugin.started":
                    raise RuntimeError("publish failed")
                return await super().publish(event)

        stop_count = 0

        class TrackedPlugin(PluginInterface):
            name = "tracked"

            async def on_stop(self):
                nonlocal stop_count
                stop_count += 1

        plugin = TrackedPlugin()
        registry = PluginRegistry(FailingStartedBus())
        registry.add_plugin(plugin)

        with pytest.raises(RuntimeError, match="publish failed"):
            await registry.start_all()

        assert stop_count == 1
        assert plugin.status == PluginStatus.ERROR

    async def test_cancelled_start_rolls_back_resources_and_subscriptions(self):
        bus = EventBus()

        class GoodPlugin(PluginInterface):
            name = "good"

            def get_supported_event_types(self):
                return ["probe"]

        class SlowPlugin(PluginInterface):
            name = "slow"
            dependencies = ["good"]

            def __init__(self):
                super().__init__()
                self.entered = asyncio.Event()
                self.stop_count = 0

            async def on_start(self):
                self.entered.set()
                await asyncio.Event().wait()

            async def on_stop(self):
                self.stop_count += 1

        good = GoodPlugin()
        slow = SlowPlugin()
        registry = PluginRegistry(bus)
        registry.add_plugin(good)
        registry.add_plugin(slow)

        startup = asyncio.create_task(registry.start_all())
        await slow.entered.wait()
        startup.cancel()

        with pytest.raises(asyncio.CancelledError):
            await startup

        assert good.status == PluginStatus.STOPPED
        assert slow.status == PluginStatus.STOPPED
        assert slow.stop_count == 1
        assert bus.get_stats()["exact_subscriptions"] == 0

    async def test_rollback_handles_stop_errors(self):
        """Even if stop() fails during rollback, all plugins are attempted."""
        stop_attempts = []

        class HardStopPlugin(PluginInterface):
            async def on_stop(self):
                stop_attempts.append(self.name)
                raise RuntimeError("stop failed too")

        class BadPlugin(PluginInterface):
            async def on_start(self):
                raise RuntimeError("start failed")

        p1 = HardStopPlugin()
        p1.name = "p1"
        p1.dependencies = []

        p2 = HardStopPlugin()
        p2.name = "p2"
        p2.dependencies = ["p1"]

        p3 = BadPlugin()
        p3.name = "p3"
        p3.dependencies = ["p2"]

        registry = PluginRegistry()
        registry.add_plugin(p1)
        registry.add_plugin(p2)
        registry.add_plugin(p3)

        with pytest.raises(RuntimeError, match="start failed"):
            await registry.start_all()

        # Both should have been attempted despite errors
        assert set(stop_attempts) == {"p1", "p2"}
