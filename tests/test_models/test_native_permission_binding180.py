"""Application permission policy wiring, using only synthetic SDK clients."""
from __future__ import annotations

import copy
import json
import traceback
from functools import partial
from types import FunctionType
from dataclasses import dataclass, field
from typing import Any

import pytest

from soulbot.agents import LlmAgent
from soulbot.agents.invocation_context import InvocationContext
from soulbot.models import acp_llm as acp
from soulbot.models.llm_request import LlmRequest
from soulbot.sessions.session import Session


MODEL = "claude-acp/sonnet"
PRIVATE = "SYNTHETIC_PRIVATE_PERMISSION_CALLBACK"


class PrivateHandler:
    def __repr__(self):
        raise AssertionError("Private callback repr must not be evaluated")

    async def __call__(self, request):
        raise AssertionError("Configuration must not invoke the permission callback")


@pytest.fixture(autouse=True)
def isolated_configuration(monkeypatch, tmp_path):
    monkeypatch.setenv("ACP_CWD", str(tmp_path / "synthetic-cwd"))
    monkeypatch.setenv("ACP_INHERIT_PARENT_ENV", "false")


@pytest.fixture
def hook_sdk(monkeypatch):
    # Exercise the new constructor contract even with the unchanged 0.2.6 SDK.
    # No replacement adapter, subprocess, or transport is involved.
    base = acp.ACPConfig

    @dataclass
    class HookConfig(base):
        permission_handler: Any = field(default=None, repr=False)
        permission_handler_timeout: float = 30.0

    monkeypatch.setattr(acp, "ACPConfig", HookConfig)
    return HookConfig


def capture(handler=None, timeout=30.0):
    return acp.ACPSettingsSnapshot.capture(
        provider="claude", model=MODEL, extra_env={}, config_source="synthetic-test",
        native_permission_handler=handler, permission_handler_timeout=timeout,
    )


def request_for(snapshot):
    request = LlmRequest(model=snapshot.model)
    request._runtime_model_settings = snapshot
    request._required_native_permission_binding = snapshot._native_permission_binding
    return request


def test_none_keeps_original_identity_and_legacy_sdk_keywords(monkeypatch):
    first, second = capture(), capture()
    assert first.config_ref == second.config_ref
    assert first.ref_for("claude", MODEL) == second.ref_for("claude", MODEL)
    assert first._native_permission_binding is None
    base = acp.ACPConfig
    seen = []

    class LegacyConfig:
        __dataclass_fields__ = {
            key: value for key, value in base.__dataclass_fields__.items()
            if key not in {"permission_handler", "permission_handler_timeout"}
        }

        def __new__(cls, **kwargs):
            seen.append(kwargs)
            return base(**kwargs)

    monkeypatch.setattr(acp, "ACPConfig", LegacyConfig)
    first.build_config()
    assert len(seen) == 1
    assert "permission_handler" not in seen[0]
    assert "permission_handler_timeout" not in seen[0]


def test_explicit_policy_rejects_old_sdk_without_falling_back(monkeypatch):
    snapshot = capture(PrivateHandler())

    class LegacyConfig:
        __dataclass_fields__ = {}

        def __new__(cls, **kwargs):
            raise AssertionError("Unsupported SDK constructor must not be called")

    monkeypatch.setattr(acp, "ACPConfig", LegacyConfig)
    with pytest.raises(RuntimeError, match="does not support native permission handlers"):
        snapshot.build_config()


def test_binding_is_private_frozen_and_atomic_under_deepcopy(hook_sdk):
    handler = PrivateHandler()
    snapshot = capture(handler, 1.25)
    binding = snapshot._native_permission_binding
    assert binding is not None
    assert copy.deepcopy(binding) is binding
    assert copy.deepcopy(snapshot)._native_permission_binding is binding
    assert copy.deepcopy(request_for(snapshot))._required_native_permission_binding is binding
    with pytest.raises(AttributeError):
        binding.timeout = 9
    config = snapshot.build_config()
    assert config.permission_handler is handler
    assert config.permission_handler_timeout == 1.25
    assert "private native permission policy" in repr(binding)
    assert "native_permission" not in json.dumps(snapshot.model_dump(mode="json"))


def test_policy_has_fresh_identity_even_when_same_callable_is_reused():
    handler = PrivateHandler()
    first, second = capture(handler), capture(handler)
    assert first.config_ref != second.config_ref
    assert first._native_permission_binding is not second._native_permission_binding
    assert first._native_permission_binding.handler is second._native_permission_binding.handler


@pytest.mark.parametrize("invalid", [False, 0, -1, 301, float("nan"), float("inf"), "30", 10**1000],
                         ids=["false", "zero", "negative", "large", "nan", "infinite", "text", "overflow"])
def test_snapshot_rejects_invalid_explicit_timeout(invalid):
    with pytest.raises(TypeError, match="timeout must be within"):
        capture(PrivateHandler(), invalid)


def test_synchronous_callback_is_not_an_implicit_thread_or_boolean_policy():
    def synchronous(request):
        raise AssertionError("Must not invoke callbacks while validating")

    with pytest.raises(TypeError, match="must be asynchronous"):
        capture(synchronous)


def test_required_and_actual_binding_survive_request_clones():
    snapshot = capture(PrivateHandler())
    request = request_for(snapshot)
    adapter = acp.ACPLlm(model=MODEL)
    for clone in (request, request.model_copy(), request.model_copy(deep=True)):
        assert adapter._settings_for_request(clone)._native_permission_binding is (
            snapshot._native_permission_binding
        )
    assert "native_permission" not in json.dumps(request.model_dump(mode="json"))


@pytest.mark.parametrize(
    "mutation",
    ["none", "non_snapshot", "default_snapshot", "foreign_policy", "no_expected", "wrong_expected",
     "model", "provider", "adapter_model"],
)
def test_explicit_policy_rejects_snapshot_downgrade_or_identity_change(mutation):
    first = capture(PrivateHandler())
    request = request_for(first)
    adapter = acp.ACPLlm(model=MODEL)
    if mutation == "none":
        request._runtime_model_settings = None
    elif mutation == "non_snapshot":
        request._runtime_model_settings = object()
    elif mutation == "default_snapshot":
        request._runtime_model_settings = capture()
    elif mutation == "foreign_policy":
        request._runtime_model_settings = capture(PrivateHandler())
    elif mutation == "no_expected":
        request._required_native_permission_binding = None
    elif mutation == "wrong_expected":
        request._required_native_permission_binding = object()
    elif mutation == "model":
        request.model = "codex-acp/gpt-5.6-luna"
    elif mutation == "provider":
        request._runtime_model_settings = first.model_copy(update={"provider": "codex"})
    elif mutation == "adapter_model":
        adapter = acp.ACPLlm(model="claude-acp/opus")
    with pytest.raises(RuntimeError, match="Native permission policy binding mismatch"):
        adapter._settings_for_request(request)


def test_default_request_keeps_existing_snapshot_override_behavior():
    adapter = acp.ACPLlm(model=MODEL)
    snapshot = capture()
    request = LlmRequest(model="claude-acp/opus")
    request._runtime_model_settings = snapshot
    assert adapter._settings_for_request(request) is snapshot
    request._runtime_model_settings = None
    assert adapter._settings_for_request(request) is adapter._settings_snapshot


@pytest.mark.asyncio
async def test_policy_mismatch_fails_before_bridge_or_client_creation(monkeypatch):
    request = request_for(capture(PrivateHandler()))
    request._runtime_model_settings = None

    def forbidden_bridge():
        raise AssertionError("Mismatched policy must not start a bridge")

    monkeypatch.setattr(acp, "get_acp_tool_bridge", forbidden_bridge)
    adapter = acp.ACPLlm(model=MODEL)
    monkeypatch.setattr(acp.ACPLlm, "_get_pool_for", forbidden_bridge)
    with pytest.raises(RuntimeError, match="Native permission policy binding mismatch"):
        await anext(adapter.generate_content_async(request))


def test_pool_policy_isolation_and_every_client_config_copy_retains_handler(monkeypatch, hook_sdk):
    handler = PrivateHandler()
    first, second = capture(handler, 2), capture(handler, 2)
    created = []

    class Client:
        def __init__(self, config):
            self.config = config

    class Pool:
        def __init__(self, config, factory):
            self.config, self.factory = config, factory
            created.append(self)

        def start_keepalive(self):
            pass

        def get_stats(self):
            return {"active": 0}

    monkeypatch.setattr(acp, "ACPConnectionPool", Pool)
    monkeypatch.setattr(acp, "resolve_client_class", lambda provider: Client)
    for name in ("_pools", "_pool_loops", "_pool_descriptors", "_retiring_pools"):
        monkeypatch.setattr(acp.ACPLlm, name, {})
    one = acp.ACPLlm._get_pool_for("claude", MODEL, settings_snapshot=first)
    again = acp.ACPLlm._get_pool_for("claude", MODEL, settings_snapshot=first)
    other = acp.ACPLlm._get_pool_for("claude", MODEL, settings_snapshot=second)
    assert one is again and one is not other and len(created) == 2
    for pool in created:
        client = pool.factory(pool.config)
        assert client.config.permission_handler is handler
        assert client.config.permission_handler_timeout == 2.0
    # The actual SDK pool also uses dataclasses.replace when freezing config.
    from soulacp.pool import ACPConnectionPool

    real_pool = ACPConnectionPool(first.build_config(), Client)
    assert real_pool._config.permission_handler is handler
    assert real_pool._config.permission_handler_timeout == 2.0
    assert PRIVATE not in json.dumps(acp.ACPLlm.get_pool_diagnostics())


@pytest.mark.asyncio
async def test_agent_capture_request_and_tree_clone_do_not_disclose_or_invoke_policy(hook_sdk):
    handler = PrivateHandler()
    agent = LlmAgent(
        name="synthetic", model=MODEL, native_permission_handler=handler,
        permission_handler_timeout=2.5,
    )
    ctx = InvocationContext(agent=agent, session=Session())
    request = await agent._build_request(ctx)
    binding = agent._runtime_model_settings._native_permission_binding
    assert request._required_native_permission_binding is binding
    assert acp.ACPLlm(model=MODEL)._settings_for_request(request) is agent._runtime_model_settings
    tree = InvocationContext._agent_tree_snapshot(agent)
    assert tree._runtime_model_settings._native_permission_binding is binding
    for clone in (agent.model_copy(), agent.model_copy(deep=True), tree):
        cfg = clone._runtime_model_settings.build_config()
        assert cfg.permission_handler is handler
    assert agent.model == request.model == MODEL
    for obj in (agent, request, agent._runtime_model_settings):
        assert PRIVATE not in repr(obj)
        dumped = json.dumps(obj.model_dump(mode="json"))
        assert "native_permission_handler" not in dumped
        assert "permission_handler_timeout" not in dumped
    with pytest.raises(TypeError, match="construction-time only"):
        agent.native_permission_handler = None
    with pytest.raises(TypeError, match="construction-time only"):
        agent.permission_handler_timeout = 4


@pytest.mark.parametrize("invalid", [False, 0, -1, 301, float("nan"), float("inf"), "30", 10**1000],
                         ids=["false", "zero", "negative", "large", "nan", "infinite", "text", "overflow"])
def test_agent_timeout_is_strict_and_bounded(invalid):
    with pytest.raises(TypeError, match="timeout must be within"):
        LlmAgent(name="synthetic", model=MODEL, permission_handler_timeout=invalid)


def test_handler_on_non_acp_model_is_an_explicit_configuration_error():
    with pytest.raises(TypeError, match="requires an ACP model"):
        LlmAgent(name="synthetic", model="synthetic-offline", native_permission_handler=PrivateHandler())


class PrivateNonCallable:
    def __repr__(self):
        return PRIVATE


class HostileInspection:
    touched = []

    def __repr__(self):
        return PRIVATE

    def __getattribute__(self, name):
        if name in {"__call__", "__name__", "__code__"}:
            type(self).touched.append(name)
            raise RuntimeError(PRIVATE)
        return super().__getattribute__(name)

    async def __call__(self, request):
        raise AssertionError("Invalid handler must not run")


def test_invalid_callback_never_exposes_private_repr(caplog):
    with pytest.raises(TypeError, match="must be asynchronous") as caught:
        LlmAgent(name="synthetic", model=MODEL, native_permission_handler=PrivateNonCallable())
    assert PRIVATE not in "".join(traceback.format_exception(caught.value))
    assert PRIVATE not in caplog.text


def test_genuine_async_callable_does_not_execute_hostile_inspection_properties(caplog):
    HostileInspection.touched.clear()
    handler = HostileInspection()
    agent = LlmAgent(name="synthetic", model=MODEL, native_permission_handler=handler)
    assert agent._runtime_model_settings._native_permission_binding.handler is handler
    assert not HostileInspection.touched
    assert PRIVATE not in repr(agent)
    assert PRIVATE not in json.dumps(agent.model_dump(mode="json"))
    assert PRIVATE not in caplog.text


@pytest.mark.parametrize("variant", ["attributes", "fake-class", "metaclass", "descriptor"])
def test_synchronous_callable_cannot_spoof_async_policy_type(variant, caplog):
    async def genuine(request):
        raise AssertionError("Must not execute callbacks while validating")

    calls = []

    class Spoof:
        __name__ = "synthetic_async_spoof"
        __code__ = genuine.__code__
        __defaults__ = None
        __kwdefaults__ = None
        __annotations__ = {}

        def __call__(self, request):
            calls.append(True)
            raise RuntimeError(PRIVATE)

    if variant == "fake-class":
        class ClassSpoof(Spoof):
            @property
            def __class__(self):
                return FunctionType
        value = ClassSpoof()
    elif variant == "metaclass":
        class Meta(type):
            def __getattribute__(cls, name):
                if name == "__call__":
                    calls.append(True)
                    return genuine
                return super().__getattribute__(name)
        class MetaSpoof(metaclass=Meta):
            def __call__(self, request):
                calls.append(True)
                raise RuntimeError(PRIVATE)
        value = MetaSpoof()
    elif variant == "descriptor":
        class Descriptor:
            @property
            def __call__(self):
                calls.append(True)
                return genuine
        value = Descriptor()
    else:
        value = Spoof()
    with pytest.raises(TypeError, match="must be asynchronous") as caught:
        LlmAgent(name="synthetic", model=MODEL, native_permission_handler=value)
    assert not calls
    assert PRIVATE not in "".join(traceback.format_exception(caught.value))
    assert PRIVATE not in caplog.text


@pytest.mark.parametrize("kind", ["function", "method", "partial", "callable"])
def test_genuine_async_policy_shapes_remain_supported(kind):
    async def handler(request):
        raise AssertionError("Must not execute callbacks while validating")

    class Handler:
        async def method(self, request):
            raise AssertionError("Must not execute callbacks while validating")

        async def __call__(self, request):
            raise AssertionError("Must not execute callbacks while validating")

    selected = {"function": handler, "method": Handler().method,
                "partial": partial(handler), "callable": Handler()}[kind]
    agent = LlmAgent(name="synthetic", model=MODEL, native_permission_handler=selected)
    assert agent._runtime_model_settings._native_permission_binding.handler is selected


def test_private_timeout_and_frozen_assignment_have_fixed_errors(caplog):
    handler = PrivateHandler()
    with pytest.raises(TypeError, match="timeout must be within") as caught:
        LlmAgent(name="synthetic", model=MODEL, native_permission_handler=handler,
                 permission_handler_timeout=PRIVATE)
    assert PRIVATE not in "".join(traceback.format_exception(caught.value))
    agent = LlmAgent(name="synthetic", model=MODEL, native_permission_handler=handler)
    for name in ("native_permission_handler", "permission_handler_timeout"):
        with pytest.raises(TypeError, match="construction-time only") as caught:
            setattr(agent, name, PrivateNonCallable())
        assert PRIVATE not in "".join(traceback.format_exception(caught.value))
    assert PRIVATE not in repr(agent)
    assert PRIVATE not in json.dumps(agent.model_dump(mode="json"))
    assert PRIVATE not in caplog.text
