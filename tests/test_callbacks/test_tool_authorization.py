"""Explicit Host policies remain separate from ACP and legacy callbacks."""

import asyncio
from collections.abc import Mapping
import traceback

import pytest

from soulbot.callbacks.tool_authorization import (
    HostToolAuthorizationDenied,
    authorize_host_tools,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("decisions", [{"lookup": False}, {}, {"other": True}])
async def test_deny_or_missing_never_calls_legacy(decisions):
    calls = []

    def legacy(*args):
        calls.append(args)
        return {"result": "must not escape"}

    callback = authorize_host_tools(decisions, before_tool_callback=legacy)
    with pytest.raises(HostToolAuthorizationDenied, match="^Host tool authorization denied$"):
        await callback(object(), "lookup", {"approved": True})
    assert calls == []


@pytest.mark.parametrize("decisions", [None, [], [("lookup", True)], "lookup", 1])
def test_policy_must_be_mapping(decisions):
    with pytest.raises(TypeError):
        authorize_host_tools(decisions)


@pytest.mark.parametrize("value", [1, 0, "true", "false", None, [], {}])
def test_decisions_are_strict_bools(value):
    with pytest.raises(TypeError):
        authorize_host_tools({"lookup": value})


@pytest.mark.parametrize("name", [None, 1, "", " ", "\t"])
def test_invalid_names_are_rejected_without_normalizing(name):
    with pytest.raises(TypeError):
        authorize_host_tools({name: True})


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["LOOKUP", "Lookup", " lookup", "lookup ", "alias"])
async def test_names_are_exact(name):
    with pytest.raises(HostToolAuthorizationDenied):
        await authorize_host_tools({"lookup": True})(object(), name, {})


def test_bad_callback_rejected_at_construction():
    with pytest.raises(TypeError):
        authorize_host_tools({"lookup": True}, before_tool_callback={})


@pytest.mark.asyncio
async def test_allow_without_legacy_returns_none():
    assert await authorize_host_tools({"lookup": True})(object(), "lookup", {}) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("result", [None, {}, {"result": "cached"}])
async def test_legacy_value_and_argument_identity_preserved(asynchronous, result):
    ctx, args = object(), {"x": 2}
    seen = []

    def legacy(context, name, arguments):
        seen.append((context, name, arguments))
        return result

    async def async_legacy(context, name, arguments):
        return legacy(context, name, arguments)

    callback = authorize_host_tools(
        {"lookup": True}, before_tool_callback=async_legacy if asynchronous else legacy
    )
    assert await callback(ctx, "lookup", args) is result
    assert len(seen) == 1 and seen[0][0] is ctx and seen[0][2] is args


@pytest.mark.asyncio
async def test_snapshot_does_not_follow_caller_mutation():
    policy = {"lookup": False}
    callback = authorize_host_tools(policy)
    policy["lookup"] = True
    with pytest.raises(HostToolAuthorizationDenied):
        await callback(object(), "lookup", {})


@pytest.mark.asyncio
async def test_policy_does_not_read_context_or_model_control_fields():
    class NoStateAccess:
        def __getattr__(self, name):
            raise AssertionError("policy read context")

    with pytest.raises(HostToolAuthorizationDenied):
        await authorize_host_tools({"lookup": False})(
            NoStateAccess(), "lookup", {"approved": True, "policy": True}
        )


@pytest.mark.asyncio
async def test_exception_identity_and_cancellation_propagate():
    failure = RuntimeError("synthetic-private-error")

    async def failed(*_args):
        raise failure

    with pytest.raises(RuntimeError) as caught:
        await authorize_host_tools({"lookup": True}, before_tool_callback=failed)(
            object(), "lookup", {}
        )
    assert caught.value is failure

    async def cancelled(*_args):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await authorize_host_tools({"lookup": True}, before_tool_callback=cancelled)(
            object(), "lookup", {}
        )


def test_mapping_exception_is_not_exposed_by_configuration_error():
    class BrokenMapping(Mapping):
        def __iter__(self):
            raise RuntimeError("SYNTHETIC_PRIVATE_VALUE")

        def __len__(self):
            return 1

        def __getitem__(self, key):
            raise KeyError(key)

    with pytest.raises(TypeError) as caught:
        authorize_host_tools(BrokenMapping())
    text = "".join(traceback.format_exception(caught.value))
    assert "SYNTHETIC_PRIVATE_VALUE" not in text


@pytest.mark.asyncio
async def test_denial_does_not_expose_tool_name_or_arguments():
    marker = "SYNTHETIC_PRIVATE_ARGUMENT"
    with pytest.raises(HostToolAuthorizationDenied) as caught:
        await authorize_host_tools({})(object(), marker, {"credential": marker})
    assert str(caught.value) == "Host tool authorization denied"
    assert marker not in repr(caught.value)


@pytest.mark.asyncio
async def test_falsey_callable_keeps_legacy_skip_behavior():
    class DisabledCallback:
        def __bool__(self):
            return False

        def __call__(self, *args):
            raise AssertionError("disabled legacy callback was executed")

    callback = authorize_host_tools({"lookup": True}, before_tool_callback=DisabledCallback())
    assert await callback(object(), "lookup", {}) is None
