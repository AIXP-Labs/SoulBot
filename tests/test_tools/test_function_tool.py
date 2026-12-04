"""Tests for BaseTool and FunctionTool."""

from __future__ import annotations

import asyncio
import gc
import threading
from typing import Annotated, Literal

import pytest
from pydantic import BaseModel

from soulbot.tools import FunctionTool


class _Payload(BaseModel):
    value: int


class TestFunctionTool:
    def test_from_simple_function(self):
        def greet(name: str) -> str:
            """Greet a person."""
            return f"Hello, {name}!"

        tool = FunctionTool(greet)
        assert tool.name == "greet"
        assert tool.description == "Greet a person."

    def test_execution_metadata_is_explicit_and_validated(self):
        def lookup() -> str:
            return "ok"

        tool = FunctionTool(lookup, timeout=2, parallel_safe=False)

        assert tool.timeout == 2.0
        assert tool.parallel_safe is False

    @pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan"), True])
    def test_invalid_per_tool_timeout_is_rejected(self, timeout):
        with pytest.raises(ValueError):
            FunctionTool(lambda: None, timeout=timeout)

    def test_non_boolean_parallel_safe_is_rejected(self):
        with pytest.raises(TypeError):
            FunctionTool(lambda: None, parallel_safe="yes")

    def test_schema_generation(self):
        def add(a: int, b: int) -> int:
            """Add two numbers."""
            return a + b

        tool = FunctionTool(add)
        decl = tool.get_declaration()
        assert decl["name"] == "add"
        assert decl["description"] == "Add two numbers."
        params = decl["parameters"]
        assert params["type"] == "object"
        assert "a" in params["properties"]
        assert "b" in params["properties"]
        assert params["properties"]["a"]["type"] == "integer"
        assert params["properties"]["b"]["type"] == "integer"
        assert set(params["required"]) == {"a", "b"}

    def test_schema_optional_param(self):
        def search(query: str, limit: int = 10) -> list:
            """Search for items."""
            return []

        tool = FunctionTool(search)
        decl = tool.get_declaration()
        params = decl["parameters"]
        assert params["required"] == ["query"]
        assert "limit" in params["properties"]

    def test_schema_resolves_postponed_pep604_annotations(self):
        def search(query: str, limit: int | None = None) -> list[str]:
            """Search for items."""
            return []

        params = FunctionTool(search).get_declaration()["parameters"]

        assert params["properties"]["query"] == {"type": "string"}
        assert params["properties"]["limit"] == {
            "anyOf": [{"type": "integer"}, {"type": "null"}]
        }
        assert params["required"] == ["query"]

    @pytest.mark.asyncio
    async def test_literal_and_nullable_schema_match_strict_runtime(self):
        def select(mode: Literal["safe", "read"], value: str | None):
            return {"mode": mode, "value": value}

        tool = FunctionTool(select)
        props = tool.get_declaration()["parameters"]["properties"]
        assert props["mode"]["enum"] == ["safe", "read"]
        assert props["value"] == {"anyOf": [{"type": "string"}, {"type": "null"}]}
        assert await tool.run_async(args={"mode": "read", "value": None}, tool_context=None) == {
            "mode": "read", "value": None,
        }
        assert "error" in await tool.run_async(
            args={"mode": "write", "value": None}, tool_context=None
        )
        assert "error" in await tool.run_async(
            args={"mode": "safe", "value": 123}, tool_context=None
        )

    @pytest.mark.asyncio
    async def test_unsafe_sync_worker_retains_barrier_until_real_completion(self):
        release = threading.Event()
        entered = threading.Event()
        calls = []

        def work():
            calls.append("entered")
            entered.set()
            assert release.wait(3)
            return "done"

        tool = FunctionTool(work, parallel_safe=False)
        task = asyncio.create_task(tool.run_async(args={}, tool_context=None))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert tool.has_pending_sync_work
            with pytest.raises(RuntimeError, match="still pending"):
                await tool.run_async(args={}, tool_context=None)
            assert calls == ["entered"]
        finally:
            release.set()
            await asyncio.to_thread(lambda: None)
            for _ in range(100):
                if not tool.has_pending_sync_work:
                    break
                await asyncio.sleep(0.01)
        assert not tool.has_pending_sync_work
        assert await tool.run_async(args={}, tool_context=None) == "done"

    @pytest.mark.asyncio
    async def test_sync_worker_can_use_internal_observer_names_as_tool_parameters(self):
        def echo(operation_name: str, completion_callback: str):
            return operation_name + completion_callback

        assert await FunctionTool(echo, parallel_safe=False).run_async(
            args={"operation_name": "one", "completion_callback": "two"}, tool_context=None
        ) == "onetwo"

    def test_schema_various_types(self):
        def func(
            name: str,
            count: int,
            ratio: float,
            flag: bool,
            tags: list[str],
            data: dict,
        ):
            """Multi-type function."""
            pass

        tool = FunctionTool(func)
        decl = tool.get_declaration()
        props = decl["parameters"]["properties"]
        assert props["name"]["type"] == "string"
        assert props["count"]["type"] == "integer"
        assert props["ratio"]["type"] == "number"
        assert props["flag"]["type"] == "boolean"
        assert props["tags"]["type"] == "array"
        assert props["data"]["type"] == "object"

    def test_schema_ignores_tool_context(self):
        def my_tool(query: str, tool_context=None):
            """A tool that accepts context."""
            return query

        tool = FunctionTool(my_tool)
        decl = tool.get_declaration()
        assert "tool_context" not in decl["parameters"]["properties"]

    @pytest.mark.asyncio
    async def test_run_sync_function(self):
        def multiply(a: int, b: int) -> int:
            """Multiply."""
            return a * b

        tool = FunctionTool(multiply)
        result = await tool.run_async(args={"a": 3, "b": 7}, tool_context=None)
        assert result == 21

    @pytest.mark.asyncio
    async def test_sync_function_runs_off_event_loop_thread(self):
        caller_thread = threading.get_ident()

        def current_thread() -> int:
            """Return the worker thread identity."""
            return threading.get_ident()

        result = await FunctionTool(current_thread).run_async(
            args={}, tool_context=None,
        )

        assert result != caller_thread

    @pytest.mark.asyncio
    async def test_cancelled_sync_wrapper_closes_late_coroutine(self, recwarn):
        started = threading.Event()
        release = threading.Event()
        returned = threading.Event()

        async def late_result() -> str:
            return "unused"

        def wrapper():
            started.set()
            release.wait(2)
            result = late_result()
            returned.set()
            return result

        task = asyncio.create_task(
            FunctionTool(wrapper).run_async(args={}, tool_context=None)
        )
        assert await asyncio.to_thread(started.wait, 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        release.set()
        assert await asyncio.to_thread(returned.wait, 2)
        await asyncio.sleep(0.05)
        gc.collect()

        assert not [
            warning
            for warning in recwarn
            if issubclass(warning.category, RuntimeWarning)
            and "was never awaited" in str(warning.message)
        ]

    @pytest.mark.asyncio
    async def test_run_async_function(self):
        async def async_add(a: int, b: int) -> int:
            """Async add."""
            return a + b

        tool = FunctionTool(async_add)
        result = await tool.run_async(args={"a": 5, "b": 3}, tool_context=None)
        assert result == 8

    @pytest.mark.asyncio
    async def test_missing_mandatory_arg(self):
        def greet(name: str) -> str:
            """Greet."""
            return f"Hi {name}"

        tool = FunctionTool(greet)
        result = await tool.run_async(args={}, tool_context=None)
        assert isinstance(result, dict)
        assert "error" in result
        assert "name" in result["error"]

    @pytest.mark.asyncio
    async def test_extra_args_filtered(self):
        def echo(msg: str) -> str:
            """Echo."""
            return msg

        tool = FunctionTool(echo)
        result = await tool.run_async(
            args={"msg": "hello", "extra": "ignored"}, tool_context=None
        )
        assert result == "hello"

    @pytest.mark.asyncio
    async def test_tool_context_injection(self):
        def stateful_tool(x: int, tool_context=None) -> dict:
            """Tool that uses context."""
            return {"x": x, "has_ctx": tool_context is not None}

        tool = FunctionTool(stateful_tool)
        result = await tool.run_async(
            args={"x": 42}, tool_context="fake_ctx"
        )
        assert result == {"x": 42, "has_ctx": True}

    @pytest.mark.asyncio
    async def test_postponed_pydantic_annotation_is_converted(self):
        def read(payload: _Payload) -> int:
            """Read a payload."""
            return payload.value

        result = await FunctionTool(read).run_async(
            args={"payload": {"value": 7}}, tool_context=None,
        )

        assert result == 7

    @pytest.mark.asyncio
    async def test_invalid_pydantic_argument_does_not_bypass_model(self):
        called = False

        def read(payload: _Payload) -> int:
            nonlocal called
            called = True
            return payload.value

        result = await FunctionTool(read).run_async(
            args={"payload": {"value": "not-an-integer"}},
            tool_context=None,
        )

        assert result == {
            "error": "Invalid value for parameter 'payload' "
            "(1 validation error(s))"
        }
        assert called is False

    @pytest.mark.asyncio
    async def test_invalid_primitive_argument_is_rejected_before_call(self):
        called = False

        def read(count: int) -> int:
            nonlocal called
            called = True
            return count

        result = await FunctionTool(read).run_async(
            args={"count": "7"},
            tool_context=None,
        )

        assert result == {
            "error": "Invalid value for parameter 'count' "
            "(1 validation error(s))"
        }
        assert called is False

    @pytest.mark.asyncio
    async def test_invalid_nested_collection_is_rejected_before_call(self):
        called = False

        def total(values: list[int]) -> int:
            nonlocal called
            called = True
            return sum(values)

        result = await FunctionTool(total).run_async(
            args={"values": [1, "2"]},
            tool_context=None,
        )

        assert result["error"].startswith("Invalid value for parameter 'values'")
        assert called is False

    @pytest.mark.asyncio
    async def test_non_mapping_pydantic_argument_does_not_bypass_model(self):
        called = False

        def read(payload: _Payload) -> int:
            nonlocal called
            called = True
            return payload.value

        result = await FunctionTool(read).run_async(
            args={"payload": "not-a-model"},
            tool_context=None,
        )

        assert result == {
            "error": "Invalid value for parameter 'payload' "
            "(1 validation error(s))"
        }
        assert called is False

    @pytest.mark.asyncio
    async def test_optional_pydantic_argument_accepts_none(self):
        def read(payload: _Payload | None) -> int | None:
            return payload.value if payload else None

        result = await FunctionTool(read).run_async(
            args={"payload": None},
            tool_context=None,
        )

        assert result is None

    @pytest.mark.asyncio
    async def test_annotated_pydantic_argument_is_converted(self):
        def read(payload: Annotated[_Payload, "tool payload"]) -> int:
            return payload.value

        tool = FunctionTool(read)
        result = await tool.run_async(
            args={"payload": {"value": 9}},
            tool_context=None,
        )

        assert result == 9
        assert tool.get_declaration()["parameters"]["properties"]["payload"][
            "type"
        ] == "object"

    def test_auto_wrap_callable(self):
        """Ensure FunctionTool works with callable objects."""
        class MyCallable:
            def __call__(self, x: int) -> int:
                """Double the value."""
                return x * 2

        tool = FunctionTool(MyCallable())
        assert tool.name == "MyCallable"
