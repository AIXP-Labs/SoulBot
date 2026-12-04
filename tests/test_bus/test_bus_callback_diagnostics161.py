"""Callback diagnostics must not render arguments or disrupt other deliveries."""

from functools import partial
import logging

import pytest

from soulbot.bus.event_bus import EventBus
from soulbot.bus.events import BusEvent


SENTINEL = "SYNTHETIC_PRIVATE_CALLBACK_ARGUMENT_161"


@pytest.mark.parametrize("mode", ["publish", "replay"])
@pytest.mark.parametrize("filter_failure", [False, True], ids=["handler-failure", "filter-failure"])
async def test_partial_diagnostic_does_not_include_bound_arguments(mode, filter_failure, caplog):
    bus = EventBus(history_size=2)
    if mode == "replay":
        await bus.publish(BusEvent(type="synthetic", data={"private": SENTINEL}))
    received = []

    async def failed(secret, event, *, credential):
        received.append(event.type)
        raise ValueError(SENTINEL)

    def failed_filter(event):
        raise LookupError(SENTINEL)

    handler = partial(failed, SENTINEL, credential=SENTINEL)
    with caplog.at_level(logging.WARNING, logger="soulbot.bus.event_bus"):
        if mode == "publish":
            bus.subscribe("synthetic", handler, filter_func=failed_filter if filter_failure else None)
            assert await bus.publish(BusEvent(type="synthetic", data={"private": SENTINEL})) == 0
        else:
            assert await bus.replay(handler) == 0

    letters = bus.get_dead_letters()
    assert len(letters) == 1
    assert letters[0].handler_name == "partial:failed"
    assert letters[0].event.data == {}
    assert SENTINEL not in letters[0].handler_name
    assert SENTINEL not in caplog.text
    assert received == ([] if mode == "publish" and filter_failure else ["synthetic"])


@pytest.mark.parametrize("mode", ["publish", "replay"])
@pytest.mark.parametrize("handler_fails", [False, True], ids=["successful-callable", "failing-callable"])
async def test_unreadable_callable_metadata_never_blocks_deliveries(mode, handler_fails):
    calls = []
    metadata_calls = []

    class Callback:
        @property
        def __name__(self):
            metadata_calls.append("name")
            raise LookupError(SENTINEL)

        def __repr__(self):
            metadata_calls.append("repr")
            raise ValueError(SENTINEL)

        def __str__(self):
            metadata_calls.append("str")
            raise RuntimeError(SENTINEL)

        async def __call__(self, event):
            calls.append("callback")
            if handler_fails:
                raise ValueError("synthetic handler failure")

    async def healthy(event):
        calls.append("healthy")

    bus = EventBus(history_size=2)
    if mode == "publish":
        bus.subscribe("synthetic", Callback())
        bus.subscribe("synthetic", healthy)
        count = await bus.publish(BusEvent(type="synthetic"))
        assert calls == ["callback", "healthy"]
        assert count == (1 if handler_fails else 2)
    else:
        await bus.publish(BusEvent(type="synthetic"))
        assert await bus.replay(Callback()) == (0 if handler_fails else 1)
        assert await bus.replay(healthy) == 1
        assert calls == ["callback", "healthy"]

    assert metadata_calls == []
    assert bus.get_stats()["failed"] == int(handler_fails)
    if handler_fails:
        assert bus.get_dead_letters()[0].handler_name == "callable"


@pytest.mark.parametrize("mode", ["publish", "replay"])
async def test_named_callable_with_broken_string_representation_is_still_invoked(mode):
    received = []

    class NamedCallback:
        __name__ = "named_callback"

        def __str__(self):
            raise ValueError(SENTINEL)

        async def __call__(self, event):
            received.append(event.type)

    bus = EventBus(history_size=2)
    if mode == "publish":
        bus.subscribe("synthetic", NamedCallback())
        count = await bus.publish(BusEvent(type="synthetic"))
    else:
        await bus.publish(BusEvent(type="synthetic"))
        count = await bus.replay(NamedCallback())

    assert count == 1
    assert received == ["synthetic"]
    assert bus.get_stats()["failed"] == 0


@pytest.mark.parametrize("function_name", ["bad name " + SENTINEL, "A" * 129, "秘密", "<lambda>"])
async def test_function_diagnostic_names_are_bounded_identifiers(function_name, caplog):
    async def failed(event):
        raise ValueError("synthetic handler failure")

    failed.__name__ = function_name
    bus = EventBus()
    bus.subscribe("synthetic", failed)
    with caplog.at_level(logging.WARNING, logger="soulbot.bus.event_bus"):
        await bus.publish(BusEvent(type="synthetic"))

    assert bus.get_dead_letters()[0].handler_name == ("<lambda>" if function_name == "<lambda>" else "callable")
    assert SENTINEL not in caplog.text


async def test_bound_method_keeps_ordinary_name_and_healthy_filter_peer_runs():
    calls = []

    class Service:
        async def failed_method(self, event):
            raise ValueError("synthetic handler failure")

    async def healthy(event):
        calls.append(event.type)

    def broken_filter(event):
        raise LookupError("synthetic filter failure")

    bus = EventBus()
    bus.subscribe("synthetic", Service().failed_method)
    bus.subscribe("synthetic", healthy, filter_func=broken_filter)
    bus.subscribe("synthetic", healthy)

    assert await bus.publish(BusEvent(type="synthetic")) == 1
    assert calls == ["synthetic"]
    assert [entry.handler_name for entry in bus.get_dead_letters()] == ["healthy", "failed_method"]
    assert bus.get_stats()["failed"] == 2
