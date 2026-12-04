"""Tests for PluginRegistry add/start/stop/execute."""

import asyncio

import pytest

from soulbot.plugins.interface import PluginInterface, PluginStatus
from soulbot.plugins.registry import PluginRegistry


class EchoPlugin(PluginInterface):
    name = "echo"
    version = "1.0.0"

    async def execute(self, params):
        return {"echo": params}


class UpperPlugin(PluginInterface):
    name = "upper"
    version = "1.0.0"

    async def execute(self, params):
        return {"result": params.get("text", "").upper()}


class TestPluginRegistry:
    async def test_add_plugin(self):
        registry = PluginRegistry()
        p = EchoPlugin()
        registry.add_plugin(p)
        assert "echo" in registry.plugins
        assert p._registry is registry

    async def test_duplicate_plugin_name_is_rejected(self):
        registry = PluginRegistry()
        registry.add_plugin(EchoPlugin())

        with pytest.raises(ValueError, match="already registered"):
            registry.add_plugin(EchoPlugin())

    async def test_get_plugin(self):
        registry = PluginRegistry()
        p = EchoPlugin()
        registry.add_plugin(p)
        assert registry.get_plugin("echo") is p
        assert registry.get_plugin("nonexistent") is None

    async def test_remove_plugin(self):
        registry = PluginRegistry()
        plugin = EchoPlugin()
        registry.add_plugin(plugin)
        assert await registry.remove_plugin("echo") is True
        assert await registry.remove_plugin("echo") is False
        assert "echo" not in registry.plugins
        assert plugin._registry is None
        assert plugin._bus is None

    async def test_remove_rejects_plugin_with_registered_dependents(self):
        registry = PluginRegistry()
        base = EchoPlugin()
        dependent = UpperPlugin()
        dependent.dependencies = ["echo"]
        registry.add_plugin(base)
        registry.add_plugin(dependent)
        await registry.start_all()

        with pytest.raises(ValueError, match="required by: upper"):
            await registry.remove_plugin("echo")

        assert registry.get_plugin("echo") is base
        assert registry.get_plugin("upper") is dependent
        assert dependent.is_running

    async def test_stop_all_recovers_from_invalid_dependency_graph(self):
        registry = PluginRegistry()
        plugin = EchoPlugin()
        plugin.dependencies = ["missing"]
        registry.add_plugin(plugin)

        stopped = await registry.stop_all()

        assert stopped == ["echo"]
        assert plugin.status == PluginStatus.STOPPED

    async def test_remove_error_plugin_waits_for_background_cleanup(self):
        registry = PluginRegistry()
        plugin = EchoPlugin()
        registry.add_plugin(plugin)
        started = asyncio.Event()
        cleaned_up = asyncio.Event()

        async def worker():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned_up.set()

        plugin.start_background_task("worker", worker())
        await started.wait()
        plugin._status = PluginStatus.ERROR

        assert await registry.remove_plugin("echo") is True
        assert cleaned_up.is_set()
        assert plugin.status == PluginStatus.STOPPED

    async def test_cancelled_remove_still_cleans_up_and_detaches_plugin(self):
        class SlowStopPlugin(PluginInterface):
            name = "slow"

            def __init__(self):
                super().__init__()
                self.stop_started = asyncio.Event()
                self.cleaned_up = False

            async def on_stop(self):
                self.stop_started.set()
                await asyncio.Event().wait()

            async def cleanup(self):
                self.cleaned_up = True

        registry = PluginRegistry()
        plugin = SlowStopPlugin()
        registry.add_plugin(plugin)
        await registry.start_all()

        removal = asyncio.create_task(registry.remove_plugin("slow"))
        await plugin.stop_started.wait()
        removal.cancel()

        with pytest.raises(asyncio.CancelledError):
            await removal

        assert plugin.cleaned_up is True
        assert plugin._registry is None
        assert plugin._bus is None
        assert registry.get_plugin("slow") is None

    async def test_start_all(self):
        registry = PluginRegistry()
        registry.add_plugin(EchoPlugin())
        registry.add_plugin(UpperPlugin())

        started = await registry.start_all()
        assert set(started) == {"echo", "upper"}

        for name in started:
            assert registry.get_plugin(name).is_running

    async def test_concurrent_start_all_starts_plugin_once(self):
        class SlowPlugin(PluginInterface):
            name = "slow"

            def __init__(self):
                super().__init__()
                self.entered = asyncio.Event()
                self.release = asyncio.Event()
                self.starts = 0

            async def on_start(self):
                self.starts += 1
                self.entered.set()
                await self.release.wait()

        registry = PluginRegistry()
        plugin = SlowPlugin()
        registry.add_plugin(plugin)

        first = asyncio.create_task(registry.start_all())
        await plugin.entered.wait()
        second = asyncio.create_task(registry.start_all())
        await asyncio.sleep(0)

        assert plugin.starts == 1
        assert not second.done()

        plugin.release.set()
        assert await asyncio.gather(first, second) == [["slow"], ["slow"]]
        assert plugin.starts == 1

    async def test_stop_all_waits_for_start_all_transition(self):
        class SlowPlugin(PluginInterface):
            name = "slow"

            def __init__(self):
                super().__init__()
                self.entered = asyncio.Event()
                self.release = asyncio.Event()
                self.order = []

            async def on_start(self):
                self.order.append("start-enter")
                self.entered.set()
                await self.release.wait()
                self.order.append("start-exit")

            async def on_stop(self):
                self.order.append("stop")

        registry = PluginRegistry()
        plugin = SlowPlugin()
        registry.add_plugin(plugin)

        starting = asyncio.create_task(registry.start_all())
        await plugin.entered.wait()
        stopping = asyncio.create_task(registry.stop_all())
        await asyncio.sleep(0)

        assert plugin.order == ["start-enter"]
        assert not stopping.done()

        plugin.release.set()
        assert await starting == ["slow"]
        assert await stopping == ["slow"]
        assert plugin.order == ["start-enter", "start-exit", "stop"]
        assert plugin.status == PluginStatus.STOPPED

    async def test_add_plugin_rejects_graph_mutation_during_start(self):
        class SlowPlugin(PluginInterface):
            name = "slow"

            def __init__(self):
                super().__init__()
                self.entered = asyncio.Event()
                self.release = asyncio.Event()

            async def on_start(self):
                self.entered.set()
                await self.release.wait()

        registry = PluginRegistry()
        plugin = SlowPlugin()
        registry.add_plugin(plugin)
        starting = asyncio.create_task(registry.start_all())
        await plugin.entered.wait()

        with pytest.raises(RuntimeError, match="lifecycle operation 'start'"):
            registry.add_plugin(EchoPlugin())

        plugin.release.set()
        await starting
        assert set(registry.plugins) == {"slow"}

    async def test_stop_all(self):
        registry = PluginRegistry()
        registry.add_plugin(EchoPlugin())
        registry.add_plugin(UpperPlugin())
        await registry.start_all()

        stopped = await registry.stop_all()
        assert set(stopped) == {"echo", "upper"}

        for name in stopped:
            assert registry.get_plugin(name).status == PluginStatus.STOPPED

    async def test_stop_all_propagates_cancellation_after_stopping_others(self):
        attempts = []

        class CancellingPlugin(PluginInterface):
            name = "cancel"

            async def on_stop(self):
                attempts.append(self.name)
                raise asyncio.CancelledError

        class TrackedPlugin(PluginInterface):
            name = "tracked"
            dependencies = ["cancel"]

            async def on_stop(self):
                attempts.append(self.name)

        cancelling = CancellingPlugin()
        tracked = TrackedPlugin()
        registry = PluginRegistry()
        registry.add_plugin(cancelling)
        registry.add_plugin(tracked)
        await registry.start_all()

        with pytest.raises(asyncio.CancelledError):
            await registry.stop_all()

        assert attempts == ["tracked", "cancel"]
        assert tracked.status == PluginStatus.STOPPED
        assert cancelling.status == PluginStatus.ERROR

    async def test_execute(self):
        registry = PluginRegistry()
        registry.add_plugin(EchoPlugin())
        await registry.start_all()

        result = await registry.execute("echo", {"msg": "hi"})
        assert result == {"echo": {"msg": "hi"}}

    async def test_execute_not_found(self):
        registry = PluginRegistry()
        with pytest.raises(KeyError, match="Plugin not found"):
            await registry.execute("missing", {})

    async def test_execute_not_running(self):
        registry = PluginRegistry()
        registry.add_plugin(EchoPlugin())
        # Not started
        with pytest.raises(RuntimeError, match="not running"):
            await registry.execute("echo", {})
