"""Tests for plugin lifecycle state transitions."""

import asyncio

import pytest

from soulbot.plugins.interface import PluginInterface, PluginStatus


class SimplePlugin(PluginInterface):
    name = "simple"
    version = "1.0.0"

    def __init__(self):
        super().__init__()
        self.started = False
        self.stopped = False

    async def on_start(self):
        self.started = True

    async def on_stop(self):
        self.stopped = True

    async def execute(self, params):
        return {"echo": params}


class TestPluginLifecycle:
    def test_background_coroutine_is_closed_when_no_loop_can_schedule_it(self):
        p = SimplePlugin()

        async def worker():
            return None

        coroutine = worker()
        with pytest.raises(RuntimeError, match="no running event loop"):
            p.start_background_task("worker", coroutine)

        assert coroutine.cr_frame is None

    def test_initial_status(self):
        p = SimplePlugin()
        assert p.status == PluginStatus.CREATED
        assert p.is_running is False

    def test_dependency_lists_are_isolated_per_instance(self):
        first = SimplePlugin()
        second = SimplePlugin()

        first.dependencies.append("runtime-only")

        assert first.dependencies == ["runtime-only"]
        assert second.dependencies == []
        assert SimplePlugin.dependencies == []

    async def test_initialize(self):
        p = SimplePlugin()
        await p.initialize({"key": "value"})
        assert p.status == PluginStatus.INITIALIZED

    async def test_start_from_created(self):
        """start() auto-calls initialize() if CREATED."""
        p = SimplePlugin()
        result = await p.start()
        assert result is True
        assert p.status == PluginStatus.RUNNING
        assert p.is_running is True
        assert p.started is True

    async def test_start_from_initialized(self):
        p = SimplePlugin()
        await p.initialize()
        assert p.status == PluginStatus.INITIALIZED
        await p.start()
        assert p.status == PluginStatus.RUNNING

    async def test_start_is_idempotent_while_running(self):
        class CountingPlugin(PluginInterface):
            name = "counting"

            def __init__(self):
                super().__init__()
                self.starts = 0

            async def on_start(self):
                self.starts += 1

        p = CountingPlugin()
        await p.start()
        await p.start()

        assert p.starts == 1

    async def test_concurrent_start_calls_are_serialized(self):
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

        plugin = SlowPlugin()
        first = asyncio.create_task(plugin.start())
        await plugin.entered.wait()
        second = asyncio.create_task(plugin.start())
        await asyncio.sleep(0)

        assert plugin.starts == 1
        assert not second.done()

        plugin.release.set()
        assert await asyncio.gather(first, second) == [True, True]
        assert plugin.starts == 1

    async def test_start_and_stop_calls_are_serialized(self):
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

        plugin = SlowPlugin()
        starting = asyncio.create_task(plugin.start())
        await plugin.entered.wait()
        stopping = asyncio.create_task(plugin.stop())
        await asyncio.sleep(0)

        assert plugin.order == ["start-enter"]
        assert not stopping.done()

        plugin.release.set()
        await asyncio.gather(starting, stopping)
        assert plugin.order == ["start-enter", "start-exit", "stop"]
        assert plugin.status == PluginStatus.STOPPED

    async def test_lifecycle_reentry_fails_without_deadlocking(self):
        class ReentrantPlugin(PluginInterface):
            name = "reentrant"

            async def on_start(self):
                await self.stop()

        plugin = ReentrantPlugin()

        with pytest.raises(RuntimeError, match="lifecycle operation 'start'"):
            await asyncio.wait_for(plugin.start(), timeout=0.5)

        assert plugin.status == PluginStatus.ERROR

    async def test_stop(self):
        p = SimplePlugin()
        await p.start()
        await p.stop()
        assert p.status == PluginStatus.STOPPED
        assert p.is_running is False
        assert p.stopped is True

    async def test_stop_is_idempotent(self):
        class CountingPlugin(PluginInterface):
            name = "counting"

            def __init__(self):
                super().__init__()
                self.stops = 0

            async def on_stop(self):
                self.stops += 1

        p = CountingPlugin()
        await p.start()
        await p.stop()
        await p.stop()

        assert p.stops == 1

    async def test_stop_failure_sets_error_status(self):
        class FailStopPlugin(PluginInterface):
            name = "fail_stop"

            async def on_stop(self):
                raise RuntimeError("controlled stop failure")

        p = FailStopPlugin()
        await p.start()

        with pytest.raises(RuntimeError, match="controlled stop failure"):
            await p.stop()

        assert p.status == PluginStatus.ERROR
        assert p.is_running is False

    async def test_stop_cancels_and_awaits_background_tasks(self):
        p = SimplePlugin()
        started = asyncio.Event()
        cleaned_up = asyncio.Event()

        async def worker():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned_up.set()

        p.start_background_task("worker", worker())
        await started.wait()

        await p.stop()

        assert cleaned_up.is_set()
        assert p._background_tasks == {}

    async def test_stop_is_bounded_for_task_that_suppresses_cancellation(self):
        class BoundedPlugin(SimplePlugin):
            name = "bounded"
            background_task_stop_timeout = 0.05

        p = BoundedPlugin()
        await p.start()
        started = asyncio.Event()
        cancellation_seen = asyncio.Event()
        release = asyncio.Event()

        async def stubborn_worker():
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancellation_seen.set()
                await release.wait()

        p.start_background_task("worker", stubborn_worker())
        task = p._background_tasks["worker"]
        await started.wait()

        try:
            await asyncio.wait_for(p.stop(), timeout=0.5)

            assert cancellation_seen.is_set()
            assert p.status == PluginStatus.STOPPED
            assert task in p._retiring_background_tasks
            with pytest.raises(RuntimeError, match="background tasks stopping"):
                await p.start()

            release.set()
            await asyncio.gather(task, return_exceptions=True)
            await asyncio.sleep(0)
            assert p._retiring_background_tasks == set()

            assert await p.start() is True
            assert p.status == PluginStatus.RUNNING
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            if p.status == PluginStatus.RUNNING:
                await p.stop()

    async def test_failed_background_task_is_observed_and_removed(self, caplog):
        p = SimplePlugin()

        async def fail():
            raise RuntimeError("private failure details")

        p.start_background_task("worker", fail())
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        assert p._background_tasks == {}
        assert "RuntimeError" in caplog.text
        assert "private failure details" not in caplog.text

    async def test_stop_awaits_replaced_background_task_cleanup(self):
        p = SimplePlugin()
        started = asyncio.Event()
        cleaned_up = asyncio.Event()

        async def old_worker():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0.01)
                cleaned_up.set()

        async def replacement():
            await asyncio.Event().wait()

        p.start_background_task("worker", old_worker())
        await started.wait()
        p.start_background_task("worker", replacement())

        await p.stop()

        assert cleaned_up.is_set()
        assert p._retiring_background_tasks == set()

    async def test_stop_awaits_explicitly_cancelled_background_task(self):
        p = SimplePlugin()
        started = asyncio.Event()
        cleaned_up = asyncio.Event()

        async def worker():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0.01)
                cleaned_up.set()

        p.start_background_task("worker", worker())
        await started.wait()
        assert p.stop_background_task("worker") is True

        await p.stop()

        assert cleaned_up.is_set()

    async def test_execute(self):
        p = SimplePlugin()
        await p.start()
        result = await p.execute({"msg": "hello"})
        assert result == {"echo": {"msg": "hello"}}

    async def test_execute_not_implemented(self):
        p = PluginInterface()
        with pytest.raises(NotImplementedError):
            await p.execute({})

    async def test_start_failure_sets_error(self):
        class FailPlugin(PluginInterface):
            name = "fail"

            async def on_start(self):
                raise RuntimeError("boom")

        p = FailPlugin()
        with pytest.raises(RuntimeError, match="boom"):
            await p.start()
        assert p.status == PluginStatus.ERROR

    async def test_cleanup(self):
        p = SimplePlugin()
        await p.start()
        await p.cleanup()  # should not raise

    def test_supported_actions_default(self):
        p = PluginInterface()
        assert p.get_supported_actions() == []

    def test_supported_event_types_default(self):
        p = PluginInterface()
        assert p.get_supported_event_types() == []
