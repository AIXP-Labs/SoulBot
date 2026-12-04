"""Tests for EventBus exact, prefix, and wildcard subscriptions."""

import asyncio
import threading
from unittest.mock import MagicMock

import pytest

from soulbot.bus.events import BusEvent
from soulbot.bus.event_bus import EventBus


class TestExactSubscription:
    async def test_exact_match(self):
        bus = EventBus()
        received = []

        async def handler(event: BusEvent):
            received.append(event)

        bus.subscribe("agent.response", handler)
        await bus.publish(BusEvent(type="agent.response", data={"text": "hi"}))

        assert len(received) == 1
        assert received[0].data["text"] == "hi"

    async def test_no_match(self):
        bus = EventBus()
        received = []

        async def handler(event: BusEvent):
            received.append(event)

        bus.subscribe("agent.response", handler)
        await bus.publish(BusEvent(type="llm.request"))

        assert len(received) == 0

    async def test_multiple_handlers(self):
        bus = EventBus()
        results = []

        async def handler_a(event: BusEvent):
            results.append("a")

        async def handler_b(event: BusEvent):
            results.append("b")

        bus.subscribe("test.event", handler_a)
        bus.subscribe("test.event", handler_b)
        count = await bus.publish(BusEvent(type="test.event"))

        assert count == 2
        assert set(results) == {"a", "b"}

    async def test_returns_delivery_count(self):
        bus = EventBus()

        async def handler(event: BusEvent):
            pass

        bus.subscribe("x", handler)
        count = await bus.publish(BusEvent(type="x"))
        assert count == 1

    async def test_no_subscribers_returns_zero(self):
        bus = EventBus()
        count = await bus.publish(BusEvent(type="orphan.event"))
        assert count == 0


class TestPrefixSubscription:
    async def test_prefix_match(self):
        bus = EventBus()
        received = []

        async def handler(event: BusEvent):
            received.append(event.type)

        bus.subscribe("agent.*", handler)
        await bus.publish(BusEvent(type="agent.start"))
        await bus.publish(BusEvent(type="agent.response"))
        await bus.publish(BusEvent(type="llm.request"))

        assert received == ["agent.start", "agent.response"]

    async def test_deep_prefix_match(self):
        bus = EventBus()
        received = []

        async def handler(event: BusEvent):
            received.append(event.type)

        bus.subscribe("cron.*", handler)
        await bus.publish(BusEvent(type="cron.job.fired"))
        await bus.publish(BusEvent(type="cron.job.completed"))

        assert len(received) == 2

    async def test_prefix_no_partial_match(self):
        """'agent' prefix should not match 'agent_extra.something'."""
        bus = EventBus()
        received = []

        async def handler(event: BusEvent):
            received.append(event.type)

        bus.subscribe("agent.*", handler)
        # "agent" prefix only matches events starting with "agent."
        await bus.publish(BusEvent(type="agent_extra.event"))

        assert len(received) == 0


class TestWildcardSubscription:
    async def test_wildcard_receives_all(self):
        bus = EventBus()
        received = []

        async def handler(event: BusEvent):
            received.append(event.type)

        bus.subscribe("*", handler)
        await bus.publish(BusEvent(type="agent.start"))
        await bus.publish(BusEvent(type="llm.request"))
        await bus.publish(BusEvent(type="tool.call"))

        assert len(received) == 3

    async def test_mixed_subscriptions(self):
        """Exact + prefix + wildcard all receive the same event."""
        bus = EventBus()
        received = []

        async def exact(event: BusEvent):
            received.append("exact")

        async def prefix(event: BusEvent):
            received.append("prefix")

        async def wildcard(event: BusEvent):
            received.append("wildcard")

        bus.subscribe("agent.response", exact)
        bus.subscribe("agent.*", prefix)
        bus.subscribe("*", wildcard)

        count = await bus.publish(BusEvent(type="agent.response"))

        assert count == 3
        assert set(received) == {"exact", "prefix", "wildcard"}


class TestUnsubscribe:
    async def test_unsubscribe_exact(self):
        bus = EventBus()
        received = []

        async def handler(event: BusEvent):
            received.append(event)

        bus.subscribe("test", handler)
        assert bus.unsubscribe("test", handler) is True

        await bus.publish(BusEvent(type="test"))
        assert len(received) == 0

    async def test_unsubscribe_prefix(self):
        bus = EventBus()
        received = []

        async def handler(event: BusEvent):
            received.append(event)

        bus.subscribe("agent.*", handler)
        assert bus.unsubscribe("agent.*", handler) is True

        await bus.publish(BusEvent(type="agent.start"))
        assert len(received) == 0

    async def test_unsubscribe_wildcard(self):
        bus = EventBus()
        received = []

        async def handler(event: BusEvent):
            received.append(event)

        bus.subscribe("*", handler)
        assert bus.unsubscribe("*", handler) is True

        await bus.publish(BusEvent(type="anything"))
        assert len(received) == 0

    async def test_unsubscribe_not_found(self):
        bus = EventBus()

        async def handler(event: BusEvent):
            pass

        assert bus.unsubscribe("nonexistent", handler) is False

    @pytest.mark.parametrize("event_type", ["bound.event", "bound.*", "*"])
    async def test_unsubscribe_recreated_bound_method(self, event_type):
        bus = EventBus()

        class Receiver:
            async def handle(self, _event):
                pytest.fail("unsubscribed bound handler was still invoked")

        receiver = Receiver()
        bus.subscribe(event_type, receiver.handle)

        assert bus.unsubscribe(event_type, receiver.handle) is True
        assert await bus.publish(BusEvent(type="bound.event")) == 0


class TestBackgroundPublishing:
    def test_closed_event_loops_do_not_accumulate(self):
        bus = EventBus()

        for _ in range(5):
            asyncio.run(bus.publish(BusEvent(type="temporary.loop")))

        assert bus.get_stats()["known_loops"] == 0

    def test_without_running_loop_does_not_create_coroutine(self):
        bus = EventBus()
        publish = MagicMock()
        bus.publish = publish

        task = bus.publish_background(BusEvent(type="startup.restore"))

        assert task is None
        publish.assert_not_called()
        assert bus.get_stats()["background_dropped"] == 1

    async def test_schedules_publish_on_running_loop(self):
        bus = EventBus()
        received: list[BusEvent] = []

        async def handler(event: BusEvent):
            received.append(event)

        bus.subscribe("startup.restore", handler)
        task = bus.publish_background(BusEvent(type="startup.restore"))

        assert task is not None
        assert await task == 1
        assert [event.type for event in received] == ["startup.restore"]

    async def test_closes_publication_when_task_factory_rejects_it(self):
        bus = EventBus()
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        captured = []

        def reject_task(_loop, coroutine, **_kwargs):
            captured.append(coroutine)
            raise RuntimeError("task factory rejected publication")

        loop.set_task_factory(reject_task)
        try:
            with pytest.raises(RuntimeError, match="task factory rejected"):
                bus.publish_background(BusEvent(type="startup.restore"))
        finally:
            loop.set_task_factory(original_factory)

        assert len(captured) == 1
        assert captured[0].cr_frame is None

    async def test_worker_thread_dispatches_through_known_loop(self):
        bus = EventBus()
        received: list[BusEvent] = []

        async def handler(event: BusEvent):
            received.append(event)

        bus.subscribe("schedule.created", handler)

        future = await asyncio.to_thread(
            bus.publish_background,
            BusEvent(type="schedule.created"),
        )

        assert future is not None
        assert await asyncio.wrap_future(future) == 1
        assert [event.type for event in received] == ["schedule.created"]
        assert bus.get_stats()["background_dropped"] == 0

    async def test_worker_thread_closes_coroutine_if_known_loop_stops(
        self,
        monkeypatch,
    ):
        bus = EventBus()

        async def handler(event: BusEvent):
            raise AssertionError("handler must not run")

        bus.subscribe("schedule.created", handler)
        captured = []

        def reject_schedule(coroutine, loop):
            captured.append(coroutine)
            raise RuntimeError("loop stopped during scheduling")

        monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", reject_schedule)

        future = await asyncio.to_thread(
            bus.publish_background,
            BusEvent(type="schedule.created"),
        )

        assert future is None
        assert len(captured) == 1
        assert captured[0].cr_frame is None
        assert bus.get_stats()["background_dropped"] == 1


class TestCrossLoopDelivery:
    async def test_handler_runs_on_subscribing_event_loop(self):
        bus = EventBus()
        ready = threading.Event()
        owner_thread_ids: list[int] = []
        loop_holder: list[asyncio.AbstractEventLoop] = []

        async def handler(event: BusEvent):
            owner_thread_ids.append(threading.get_ident())

        def loop_worker() -> None:
            loop = asyncio.new_event_loop()
            loop_holder.append(loop)
            asyncio.set_event_loop(loop)

            def subscribe() -> None:
                bus.subscribe("cross.loop", handler)
                ready.set()

            loop.call_soon(subscribe)
            loop.run_forever()
            loop.close()

        thread = threading.Thread(target=loop_worker, name="event-bus-test")
        thread.start()
        try:
            assert await asyncio.to_thread(ready.wait, 2)
            count = await bus.publish(BusEvent(type="cross.loop"))

            assert count == 1
            assert owner_thread_ids == [thread.ident]
        finally:
            bus.unsubscribe("cross.loop", handler)
            if loop_holder and not loop_holder[0].is_closed():
                loop_holder[0].call_soon_threadsafe(loop_holder[0].stop)
            await asyncio.to_thread(thread.join, 2)
            assert not thread.is_alive()

    async def test_failed_cross_loop_schedule_closes_unscheduled_coroutine(
        self,
        monkeypatch,
    ):
        bus = EventBus(dead_letter_size=1)

        async def handler(event: BusEvent):
            raise AssertionError("handler must not run")

        bus.subscribe("cross.loop.race", handler)
        owner_loop = MagicMock()
        owner_loop.is_closed.return_value = False
        owner_loop.is_running.return_value = True
        bus._exact["cross.loop.race"][0].loop = owner_loop
        captured = []

        def reject_schedule(coroutine, loop):
            captured.append(coroutine)
            assert loop is owner_loop
            raise RuntimeError("owner loop closed during scheduling")

        monkeypatch.setattr(
            asyncio,
            "run_coroutine_threadsafe",
            reject_schedule,
        )

        delivered = await bus.publish(BusEvent(type="cross.loop.race"))

        assert delivered == 0
        assert len(captured) == 1
        assert captured[0].cr_frame is None
        assert bus.get_stats()["failed"] == 1
