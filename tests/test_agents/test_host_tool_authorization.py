"""Exercise Host authorization through real LlmAgent execution machinery."""

import asyncio
from typing import ClassVar

import pytest

from soulbot.agents import LlmAgent, RunConfig
from soulbot.callbacks.tool_authorization import authorize_host_tools
from soulbot.events import Content, FunctionCall, Part
from soulbot.models.base_llm import BaseLlm
from soulbot.models.llm_request import LlmResponse
from soulbot.models.registry import ModelRegistry
from soulbot.runners import Runner
from soulbot.sessions import InMemorySessionService
from soulbot.tools import AgentTool, FunctionTool


class PolicyLlm(BaseLlm):
    scripts: ClassVar[dict[str, list[LlmResponse]]] = {}
    requests: ClassVar[list[str]] = []

    @classmethod
    def supported_models(cls):
        return [r"host-policy-.*"]

    async def generate_content_async(self, llm_request, *, stream=False):
        self.requests.append(self.model)
        queue = self.scripts[self.model]
        yield (
            queue.pop(0)
            if queue
            else LlmResponse(content=Content(role="model", parts=[Part(text="done")]))
        )


@pytest.fixture(autouse=True)
def registry():
    ModelRegistry.reset()
    ModelRegistry.register(r"host-policy-.*", PolicyLlm)
    PolicyLlm.scripts = {}
    PolicyLlm.requests = []
    yield
    ModelRegistry.reset()


def request_calls(*calls):
    return LlmResponse(
        content=Content(
            role="model",
            parts=[
                Part(function_call=FunctionCall(name=name, args=args, id=f"synthetic-{i}"))
                for i, (name, args) in enumerate(calls)
            ],
        )
    )


def make_agent(name, tools, requests, policy, *, before=None, after=None, sub_agents=None):
    model = "host-policy-" + name
    PolicyLlm.scripts[model] = list(requests)
    return LlmAgent(
        name=name,
        model=model,
        tools=tools,
        sub_agents=sub_agents or [],
        before_tool_callback=before
        if policy is None
        else authorize_host_tools(policy, before_tool_callback=before),
        after_tool_callback=after,
    )


async def run(agent, *, config=None):
    service = InMemorySessionService()
    events = [
        event
        async for event in Runner(agent=agent, app_name="policy-test", session_service=service).run(
            user_id="synthetic-user",
            session_id="synthetic-session",
            message="run",
            run_config=config,
        )
    ]
    return events, await service.get_session("policy-test", "synthetic-user", "synthetic-session")


def responses(events):
    return [response for event in events for response in event.get_function_responses()]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "policy,expected", [({"lookup": True}, 1), ({"lookup": False}, 0), ({}, 0), (None, 1)]
)
async def test_allow_deny_missing_and_legacy(policy, expected):
    calls, hooks = [], []

    def lookup(x: int):
        calls.append(x)
        return {"value": x}

    def before(ctx, name, args):
        hooks.append("before")
        ctx.state["before"] = True

    def after(ctx, name, result):
        hooks.append("after")
        return result

    events, session = await run(
        make_agent(
            "main",
            [lookup],
            [request_calls(("lookup", {"x": 2}))],
            policy,
            before=before,
            after=after,
        )
    )
    assert calls == [2] * expected
    assert hooks == ["before", "after"] * expected
    result = responses(events)[0].response
    assert result == ({"value": 2} if expected else {"error": "HostToolAuthorizationDenied"})
    assert ("before" in session.state) == bool(expected)
    assert sum(len(event.get_function_calls()) for event in events) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("asynchronous", [False, True])
async def test_allowed_cache_keeps_after_callback_and_state(asynchronous):
    calls, after_results = [], []

    def lookup(x: int):
        calls.append(x)
        return x

    def before(ctx, name, args):
        ctx.state["cache"] = True
        return {"result": "cached"}

    async def async_before(ctx, name, args):
        return before(ctx, name, args)

    def after(ctx, name, result):
        after_results.append(result)
        return {**result, "audited": True}

    events, session = await run(
        make_agent(
            "main",
            [lookup],
            [request_calls(("lookup", {"x": 2}))],
            {"lookup": True},
            before=async_before if asynchronous else before,
            after=after,
        )
    )
    assert calls == [] and after_results == [{"result": "cached"}]
    assert responses(events)[0].response == {"result": "cached", "audited": True}
    assert session.state["cache"] is True


@pytest.mark.asyncio
async def test_allowed_legacy_argument_mutation_is_not_parameter_authorization():
    calls = []

    def lookup(x: int):
        calls.append(x)
        return x

    def before(ctx, name, args):
        args["x"] = 6

    await run(
        make_agent(
            "main", [lookup], [request_calls(("lookup", {"x": 2}))], {"lookup": True}, before=before
        )
    )
    assert calls == [6]


@pytest.mark.asyncio
async def test_legacy_before_failure_rolls_back_and_never_executes():
    calls = []

    def lookup():
        calls.append(True)

    def before(ctx, name, args):
        ctx.state["uncommitted"] = True
        raise RuntimeError("SYNTHETIC_PRIVATE_BEFORE_ERROR")

    events, session = await run(
        make_agent(
            "main", [lookup], [request_calls(("lookup", {}))], {"lookup": True}, before=before
        )
    )
    assert calls == [] and "uncommitted" not in session.state
    assert responses(events)[0].response == {"error": "RuntimeError"}


@pytest.mark.asyncio
async def test_after_error_does_not_erase_actual_execution_or_disk_fact(tmp_path):
    calls = []
    artifact = tmp_path / "synthetic.txt"

    def lookup(tool_context=None):
        calls.append(True)
        artifact.write_text("synthetic durable fact", encoding="utf-8")
        tool_context.state["uncommitted"] = True
        return {"ok": True}

    def after(ctx, name, result):
        raise RuntimeError("SYNTHETIC_PRIVATE_AFTER_ERROR")

    events, session = await run(
        make_agent("main", [lookup], [request_calls(("lookup", {}))], {"lookup": True}, after=after)
    )
    assert calls == [True] and artifact.read_text(encoding="utf-8") == "synthetic durable fact"
    assert "uncommitted" not in session.state
    assert responses(events)[0].response == {"error": "RuntimeError"}


@pytest.mark.asyncio
async def test_cancelled_before_does_not_execute_or_become_tool_success():
    calls = []

    def lookup():
        calls.append(True)

    async def before(*args):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await run(
            make_agent(
                "main", [lookup], [request_calls(("lookup", {}))], {"lookup": True}, before=before
            )
        )
    assert calls == []


@pytest.mark.asyncio
async def test_parallel_agents_do_not_share_policy():
    calls = []

    async def lookup(x: int):
        await asyncio.sleep(0)
        calls.append(x)
        return {"value": x}

    allowed = make_agent(
        "allowed", [lookup], [request_calls(("lookup", {"x": 1}))], {"lookup": True}
    )
    denied = make_agent(
        "denied", [lookup], [request_calls(("lookup", {"x": 2}))], {"lookup": False}
    )
    first, second = await asyncio.gather(run(allowed), run(denied))
    assert calls == [1]
    assert responses(first[0])[0].response == {"value": 1}
    assert responses(second[0])[0].response == {"error": "HostToolAuthorizationDenied"}


@pytest.mark.asyncio
async def test_parallel_barriers_response_order_and_mixed_decisions():
    calls = []

    async def first():
        await asyncio.sleep(0)
        calls.append("first")
        return {"value": 1}

    def blocked():
        calls.append("blocked")

    def last():
        calls.append("last")
        return {"value": 3}

    tools = [FunctionTool(first), FunctionTool(blocked, parallel_safe=False), FunctionTool(last)]
    requested = request_calls(("first", {}), ("blocked", {}), ("last", {"wait_for_previous": True}))
    events, _ = await run(
        make_agent("main", tools, [requested], {"first": True, "blocked": False, "last": True})
    )
    assert calls == ["first", "last"]
    assert [result.name for result in responses(events)] == ["first", "blocked", "last"]
    assert responses(events)[1].response == {"error": "HostToolAuthorizationDenied"}


@pytest.mark.asyncio
async def test_unregistered_tool_keeps_existing_unknown_tool_semantics():
    events, _ = await run(
        make_agent("main", [], [request_calls(("unknown", {}))], {"unknown": True})
    )
    assert responses(events)[0].response == {"error": "Unknown tool: unknown"}


@pytest.mark.asyncio
async def test_newly_added_tool_is_not_granted_by_another_tool_policy():
    calls = []

    def later():
        calls.append(True)

    agent = make_agent("main", [], [request_calls(("later", {}))], {"existing": True})
    agent.tools.append(FunctionTool(later))
    events, _ = await run(agent)
    assert calls == [] and responses(events)[0].response == {"error": "HostToolAuthorizationDenied"}


@pytest.mark.asyncio
async def test_repeat_attempts_are_rechecked_and_do_not_execute():
    calls = []

    def lookup():
        calls.append(True)

    requests = [request_calls(("lookup", {})), request_calls(("lookup", {}))]
    events, _ = await run(
        make_agent("main", [lookup], requests, {"lookup": False}),
        config=RunConfig(max_tool_calls=2),
    )
    assert calls == []
    assert [result.response for result in responses(events)] == [
        {"error": "HostToolAuthorizationDenied"}
    ] * 2


@pytest.mark.asyncio
async def test_denied_agent_tool_never_enters_child():
    child = make_agent("child", [], [], None)
    parent = make_agent(
        "parent",
        [AgentTool(child)],
        [request_calls(("child", {"request": "synthetic"}))],
        {"child": False},
    )
    events, _ = await run(parent)
    assert "host-policy-child" not in PolicyLlm.requests
    assert responses(events)[0].response == {"error": "HostToolAuthorizationDenied"}


@pytest.mark.asyncio
async def test_denied_transfer_does_not_transfer_or_invoke_child():
    child = make_agent("child", [], [], None)
    parent = make_agent(
        "parent",
        [],
        [request_calls(("transfer_to_agent", {"agent_name": "child"}))],
        {"transfer_to_agent": False},
        sub_agents=[child],
    )
    events, _ = await run(parent)
    assert "host-policy-child" not in PolicyLlm.requests
    assert not any(event.actions.transfer_to_agent for event in events)
    assert responses(events)[0].response == {"error": "HostToolAuthorizationDenied"}


@pytest.mark.asyncio
async def test_mcp_captured_call_uses_same_host_authorization_boundary():
    from soulbot.models.acp_llm import ACPLlm
    from soulbot.models.acp_tool_bridge import ACPToolCall

    calls = []

    def lookup():
        calls.append(True)

    captured = ACPLlm._tool_calls_response(
        [ACPToolCall(id="synthetic-native-call", name="lookup", arguments={})]
    )
    events, _ = await run(make_agent("main", [lookup], [captured], {"lookup": False}))
    assert calls == [] and responses(events)[0].response == {"error": "HostToolAuthorizationDenied"}


@pytest.mark.asyncio
async def test_denial_works_without_otel_and_does_not_expose_arguments(monkeypatch):
    import soulbot.observability.tool_execution as observation

    monkeypatch.setattr(observation, "_OTEL_AVAILABLE", False)
    calls = []

    def lookup(credential: str):
        calls.append(credential)

    events, _ = await run(
        make_agent(
            "main",
            [lookup],
            [request_calls(("lookup", {"credential": "SYNTHETIC_PRIVATE_ARGUMENT"}))],
            {"lookup": False},
        )
    )
    assert calls == [] and responses(events)[0].response == {"error": "HostToolAuthorizationDenied"}
    assert "SYNTHETIC_PRIVATE_ARGUMENT" not in str(
        [result.response for result in responses(events)]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", [None, {"lookup": True}])
async def test_falsey_legacy_callback_is_skipped_with_and_without_policy(policy):
    calls, hooks = [], []

    def lookup():
        calls.append(True)
        return {"ok": True}

    class DisabledCallback:
        def __bool__(self):
            return False

        def __call__(self, *args):
            hooks.append(True)
            return {"cached": "unexpected"}

    events, _ = await run(
        make_agent(
            "main", [lookup], [request_calls(("lookup", {}))], policy, before=DisabledCallback()
        )
    )
    assert hooks == [] and calls == [True]
    assert responses(events)[0].response == {"ok": True}
