"""LlmAgent — an agent powered by a large language model."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
from contextlib import aclosing
from dataclasses import dataclass, field as dataclass_field
from typing import Any, AsyncGenerator, Awaitable, Callable, Literal, Optional, Union

from pydantic import Field, PrivateAttr, field_validator

from ..events.event import Content, Event, FunctionCall, FunctionResponse, Part
from ..events.event_actions import EventActions
from ..models.llm_request import GenerateContentConfig, LlmRequest, LlmResponse
from ..models.registry import ModelRegistry
from ..models.token_estimator import ConservativeTokenEstimator, TokenEstimator
from ..observability.agent_tool_metrics import record_agent_tool_internal_events
from ..observability.tool_execution import observe_tool_execution
from ..privacy import public_exception_summary
from ..sessions.state import State
from ..tools._result import normalize_tool_result
from ..tools.base_tool import BaseTool, WAIT_FOR_PREVIOUS_ARGUMENT
from ..tools.function_tool import FunctionTool
from .base_agent import BaseAgent, _invoke_callback, _maybe_await
from .invocation_context import HistoryTokenBudgetExceededError, InvocationContext
from .readonly_context import ReadonlyContext

logger = logging.getLogger(__name__)


class _ToolRaisedTimeoutError(Exception):
    """Distinguish a tool error from LlmAgent's execution deadline."""


class _InvalidCallbackResponseError(ValueError):
    """A callback returned a typed response that cannot be processed."""

    def __init__(self, callback_name: str, reason: str):
        self.callback_name = callback_name
        self.reason = reason
        super().__init__(f"{callback_name} returned {reason}")


@dataclass(slots=True)
class _ToolExecutionResult:
    """One tool outcome plus nested events produced before that outcome."""

    response: Any = None
    actions: Optional[EventActions] = None
    events: list[Event] = dataclass_field(default_factory=list)
    event_bytes: int = 0
    event_limit_exceeded: bool = False
    error: Exception | None = None
    sync_work_pending: bool = False


async def _invoke_tool_preserving_timeout(tool, *, args, tool_context):
    try:
        from ..integrations.aiqp import invoke_registered_tool

        return await invoke_registered_tool(tool, args=args, tool_context=tool_context)
    except asyncio.TimeoutError as exc:
        raise _ToolRaisedTimeoutError from exc


# Callback type aliases
InstructionProvider = Callable[
    [ReadonlyContext],
    str | Awaitable[str],
]
BeforeModelCallback = Callable[
    ...,
    Optional[LlmResponse] | Awaitable[Optional[LlmResponse]],
]
AfterModelCallback = BeforeModelCallback
OnModelErrorCallback = Callable[
    ...,
    Optional[LlmResponse] | Awaitable[Optional[LlmResponse]],
]
BeforeToolCallback = Callable[
    ...,
    Optional[dict] | Awaitable[Optional[dict]],
]
AfterToolCallback = BeforeToolCallback


class LlmAgent(BaseAgent):
    """An agent driven by an LLM with optional tool-calling support.

    Attributes:
        model: Model identifier (for example, ``"claude-acp/sonnet"``).
        instruction: System instruction.  Supports ``{state_key}`` variable
            substitution from session state.  Can also be a callable that
            receives a detached :class:`ReadonlyContext` and returns a string
            synchronously or asynchronously.
        tools: List of tools (``BaseTool`` instances or plain functions).
        generate_content_config: Generation parameters.
        output_key: If set, the agent's final text response is written to
            ``session.state[output_key]`` automatically.
        include_contents: Controls which conversation events are sent to the LLM.

            - ``"default"`` — full history (with ``max_history_events`` sliding window).
            - ``"current_turn"`` — only events from the latest user message onward.
              **Recommended for ACP models** where the CLI subprocess maintains its
              own session memory; sending full history would duplicate context.
            - ``"none"`` — no conversation history (instruction + tools only).
    """

    model: str = ""
    native_permission_handler: Optional[Callable[[Any], Awaitable[Any]]] = Field(
        default=None, exclude=True, repr=False, frozen=True,
    )
    """Optional application-owned ACP decision handler; separate from Host tool authorization."""
    permission_handler_timeout: float = Field(
        default=30.0, gt=0, le=300, strict=True, exclude=True, repr=False, frozen=True,
    )
    instruction: Union[str, InstructionProvider] = ""
    prompt_format: Literal["text", "aisp_host"] = "text"
    tools: list[Any] = Field(default_factory=list)

    generate_content_config: Optional[GenerateContentConfig] = None
    include_contents: Literal["default", "current_turn", "none"] = "default"
    output_key: Optional[str] = None

    # Heartbeat configuration — None means disabled.
    # Example: {"cron": "0 0 * * *", "aisop": "heartbeat"}
    heartbeat: Optional[dict] = None

    # Callbacks
    before_model_callback: Optional[BeforeModelCallback] = Field(
        default=None, exclude=True
    )
    after_model_callback: Optional[AfterModelCallback] = Field(
        default=None, exclude=True
    )
    on_model_error_callback: Optional[OnModelErrorCallback] = Field(
        default=None, exclude=True
    )
    before_tool_callback: Optional[BeforeToolCallback] = Field(
        default=None, exclude=True
    )
    after_tool_callback: Optional[AfterToolCallback] = Field(
        default=None, exclude=True
    )
    _runtime_model_settings: Any = PrivateAttr(default=None)
    _history_token_estimator: TokenEstimator = PrivateAttr(
        default_factory=ConservativeTokenEstimator
    )

    @field_validator("native_permission_handler", mode="before")
    @classmethod
    def _validate_permission_handler_field(cls, value):
        from ..models.acp_llm import _validate_native_permission_handler

        _validate_native_permission_handler(value)
        return value

    @field_validator("permission_handler_timeout", mode="before")
    @classmethod
    def _validate_permission_timeout_field(cls, value):
        from ..models.acp_llm import _validate_native_permission_timeout

        return _validate_native_permission_timeout(value)

    def __setattr__(self, name: str, value) -> None:
        if name in {"native_permission_handler", "permission_handler_timeout"} and name in self.__dict__:
            # Pydantic's frozen-field error includes input_value repr. These
            # private application values instead get a fixed construction-only
            # error without inspecting either the old or the attempted value.
            raise TypeError("Native permission policy is construction-time only")
        super().__setattr__(name, value)

    def model_post_init(self, _context) -> None:
        """Normalize tools and wire up sub-agents."""
        self.tools = [self._ensure_tool(t) for t in self.tools]
        self._validate_transfer_contract()
        from ..models.acp_llm import ACPLlm, ACPSettingsSnapshot

        is_acp_model = any(
            re.fullmatch(pattern, self.model) for pattern in ACPLlm.supported_models()
        )
        if self.native_permission_handler is not None and not is_acp_model:
            raise TypeError("Native permission handler requires an ACP model")
        if is_acp_model:
            from soulacp import resolve_provider

            self._runtime_model_settings = ACPSettingsSnapshot.capture(
                provider=resolve_provider(self.model),
                model=self.model,
                extra_env=ACPLlm._build_extra_env(),
                config_source="agent-import",
                native_permission_handler=self.native_permission_handler,
                permission_handler_timeout=self.permission_handler_timeout,
            )
        super().model_post_init(_context)

    def _callback_event(
        self,
        ctx: InvocationContext,
        content: Content | None = None,
        *,
        stage: str,
    ) -> Event:
        """Apply output_key to a before-agent short-circuit response."""
        event = super()._callback_event(ctx, content, stage=stage)
        if stage == "before":
            self._apply_output_key(ctx, event)
        return event

    # ------------------------------------------------------------------
    # Core execution
    # ------------------------------------------------------------------

    async def _run_async_impl(
        self, ctx: InvocationContext
    ) -> AsyncGenerator[Event, None]:
        """LLM call loop: build request → call model → handle tool calls → repeat."""
        # Publish agent start
        await self._bus_publish(ctx, "agent.start", {"agent": self.name, "model": self.model})

        pending_command_response: Content | None = None
        while not ctx.end_invocation:
            if any(tool.has_pending_sync_work for tool in self.tools):
                ctx.end_invocation = True
                yield Event(
                    author=self.name,
                    invocation_id=ctx.invocation_id,
                    error_code="TOOL_EXECUTION_PENDING",
                    error_message="A previous synchronous tool is still running; no new work was started",
                )
                break
            ctx.increment_llm_call_count()

            # 1. Build LlmRequest
            # Keep legacy synchronous private overrides usable while the base
            # implementation supports asynchronous instruction providers.
            llm_request = await _maybe_await(self._build_request(ctx))
            command_response = pending_command_response
            pending_command_response = None
            llm_request._command_response = None
            if command_response is not None:
                # Mark this as a CMD step even when the history policy omits it.
                # The request's actual copy remains editable by model callbacks.
                command_response = (
                    llm_request.contents[-1]
                    if llm_request.contents and llm_request.contents[-1] == command_response
                    else Content(role="user")
                )

            llm_response: Optional[LlmResponse] = None
            response_source = "model"
            before_model_short_circuited = False

            # 2. before_model_callback
            if self.before_model_callback:
                try:
                    override = await _invoke_callback(
                        self.before_model_callback,
                        ctx,
                        llm_request,
                        state=ctx.session.state,
                        invocation_context=ctx,
                        result_validator=lambda result: (
                            self._validate_model_callback_response(
                                result,
                                callback_name="before_model_callback",
                            )
                        ),
                    )
                except _InvalidCallbackResponseError as exc:
                    yield await self._invalid_callback_response_event(ctx, exc)
                    break
                if self._has_pending_state(ctx):
                    yield self._model_callback_state_event(ctx)
                if override is not None:
                    llm_response = override
                    response_source = "before_model_callback"
                    before_model_short_circuited = True

            # 3. Call the model
            if not before_model_short_circuited:
                if command_response is not None:
                    llm_request._command_response = (
                        command_response.model_copy(deep=True)
                        if any(content is command_response for content in llm_request.contents)
                        else Content(role="user")
                    )
                await self._bus_publish(
                    ctx,
                    "llm.request",
                    {"model": llm_request.model or self.model},
                )

                llm = ModelRegistry.resolve(llm_request.model or self.model)
                _stream = ctx.run_config.streaming
                last_provider_response: LlmResponse | None = None
                contract_reason: str | None = None
                contract_response_type: str | None = None
                try:
                    async with asyncio.timeout(ctx.run_config.llm_timeout):
                        response_stream = llm.generate_content_async(
                            llm_request,
                            stream=_stream,
                        )
                        async with aclosing(response_stream) as responses:
                            async for resp in responses:
                                if not isinstance(resp, LlmResponse):
                                    contract_reason = "invalid_response_type"
                                    contract_response_type = type(resp).__name__
                                    break
                                last_provider_response = resp
                                if resp.partial:
                                    if not _stream:
                                        contract_reason = (
                                            "partial_in_non_streaming_mode"
                                        )
                                        break
                                    if llm_response is not None:
                                        contract_reason = "partial_after_final"
                                        break
                                    yield Event(
                                        author=self.name,
                                        invocation_id=ctx.invocation_id,
                                        branch=ctx.branch,
                                        content=resp.content,
                                        partial=True,
                                        activity=resp.activity,
                                        reasoning=resp.reasoning,
                                    )
                                    continue
                                if llm_response is not None:
                                    contract_reason = "multiple_final_responses"
                                    break
                                llm_response = resp
                except asyncio.TimeoutError:
                    _t = ctx.run_config.llm_timeout
                    timeout_details = {
                        "timeout_seconds": _t,
                        "request_may_have_started": True,
                    }
                    await self._bus_publish(
                        ctx,
                        "llm.error",
                        {"error": "TIMEOUT", "details": timeout_details},
                    )
                    yield Event(
                        author=self.name,
                        invocation_id=ctx.invocation_id,
                        branch=ctx.branch,
                        error_code="TIMEOUT",
                        error_message=f"LLM call timed out after {_t}s",
                        error_details=timeout_details,
                    )
                    break
                except Exception as model_error:
                    await self._bus_publish(
                        ctx,
                        "llm.error",
                        {
                            "error": "MODEL_EXCEPTION",
                            "error_kind": type(model_error).__name__,
                            "request_may_have_started": True,
                        },
                    )
                    if self.on_model_error_callback is None:
                        raise

                    callback_checkpoint = ctx.session.state._checkpoint()
                    previous_end_invocation = ctx.end_invocation
                    try:
                        override = await _invoke_callback(
                            self.on_model_error_callback,
                            ctx,
                            llm_request,
                            model_error,
                            state=ctx.session.state,
                            invocation_context=ctx,
                            result_validator=lambda result: (
                                self._validate_model_callback_response(
                                    result,
                                    callback_name="on_model_error_callback",
                                )
                            ),
                            state_checkpoint=callback_checkpoint,
                            previous_end_invocation=previous_end_invocation,
                        )
                    except _InvalidCallbackResponseError as exc:
                        yield await self._invalid_callback_response_event(ctx, exc)
                        break

                    if override is None:
                        # A no-op error callback is observational. Keep the
                        # original exception and failure state unchanged.
                        ctx.session.state._restore_checkpoint(callback_checkpoint)
                        ctx.end_invocation = previous_end_invocation
                        raise

                    if self._has_pending_state(ctx):
                        yield self._model_callback_state_event(ctx)
                    llm_response = override
                    response_source = "on_model_error_callback"

                if contract_reason is not None:
                    yield await self._invalid_model_response_event(
                        ctx,
                        reason=contract_reason,
                        streaming=_stream,
                        response_type=contract_response_type,
                    )
                    break

                # Preserve the partial-only classifier while enforcing exactly
                # one final provider response above.
                if llm_response is None and last_provider_response is not None:
                    llm_response = last_provider_response

                if llm_response is None:
                    await self._bus_publish(
                        ctx,
                        "llm.error",
                        {"error": "NO_RESPONSE", "source": "model"},
                    )
                    yield Event(
                        author=self.name,
                        invocation_id=ctx.invocation_id,
                        branch=ctx.branch,
                        error_code="NO_RESPONSE",
                        error_message="Model returned no response",
                    )
                    break

                # Structured provider error responses and partial-only streams
                # do not enter an after-model callback. A recovered exception
                # does: its override uses the normal response flow below.
                failure = await self._response_failure_event(
                    ctx,
                    llm_response,
                    response_source="model",
                    require_content=False,
                )
                if failure is not None:
                    yield failure
                    break

                await self._bus_publish(
                    ctx,
                    "llm.response",
                    {"model": self.model},
                )

                # 4. after_model_callback
                if self.after_model_callback:
                    try:
                        override = await _invoke_callback(
                            self.after_model_callback,
                            ctx,
                            llm_response,
                            state=ctx.session.state,
                            invocation_context=ctx,
                            result_validator=lambda result: (
                                self._validate_model_callback_response(
                                    result,
                                    callback_name="after_model_callback",
                                )
                            ),
                        )
                    except _InvalidCallbackResponseError as exc:
                        yield await self._invalid_callback_response_event(ctx, exc)
                        break
                    if self._has_pending_state(ctx):
                        yield self._model_callback_state_event(ctx)
                    if override is not None:
                        llm_response = override
                        response_source = "after_model_callback"

            assert llm_response is not None
            failure = await self._response_failure_event(
                ctx,
                llm_response,
                response_source=response_source,
                require_content=True,
            )
            if failure is not None:
                yield failure
                break

            # 5. Build the model event
            model_event = self._response_to_event(ctx, llm_response)

            # 6. Check for function calls
            function_calls = model_event.get_function_calls()
            if function_calls:
                # Yield the model's function call event
                yield model_event

                # Publish tool calls
                for fc in function_calls:
                    await self._bus_publish(ctx, "tool.call", {
                        "tool": fc.name, "args": fc.args,
                    })

                # Execute tools and build response event
                pre_response_events, tool_response_event = await self._handle_function_calls(
                    ctx, llm_request, function_calls
                )

                # Nested AgentTool audit events and per-tool state boundaries
                # must pass through workflow coordinators before Runner owns
                # persistence. Runner suppresses their user-facing delivery.
                for event in pre_response_events:
                    yield event

                # Publish tool results
                for part in (tool_response_event.content.parts if tool_response_event.content else []):
                    if part.function_response:
                        await self._bus_publish(ctx, "tool.result", {
                            "tool": part.function_response.name,
                            "response": part.function_response.response,
                        })

                if tool_response_event.actions.skip_summarization:
                    self._apply_output_key(ctx, tool_response_event)

                transfer_target = tool_response_event.actions.transfer_to_agent
                target_agent = None
                if transfer_target is not None:
                    target_agent = self._resolve_direct_transfer_target(
                        transfer_target
                    )
                    if target_agent is None:
                        # Invalid extension-provided control data must not be
                        # persisted as an executable transfer action.
                        tool_response_event.actions.transfer_to_agent = None

                yield tool_response_event

                # Check for transfer
                if transfer_target is not None:
                    if target_agent is None:
                        yield await self._invalid_transfer_event(
                            ctx,
                            transfer_target,
                        )
                        break
                    await self._bus_publish(ctx, "agent.transfer", {
                        "from": self.name, "to": transfer_target,
                    })
                    async with aclosing(target_agent.run_async(ctx)) as target_run:
                        async for event in target_run:
                            yield event
                    break

                if tool_response_event.actions.skip_summarization:
                    break

                # Loop continues — LLM will see tool results
                continue

            # 6.5 Check for SOULBOT_CMD (system tools)
            if ctx.cmd_executor:
                cmd_text = " ".join(
                    p.text for p in (
                        model_event.content.parts if model_event.content else []
                    ) if p.text
                )
                from ..commands.parser import parse_commands

                commands, cleaned = parse_commands(cmd_text)
                if commands:
                    # Strip CMD markers — user sees clean text
                    # Create new Content to avoid mutating the original LlmResponse
                    model_event.content = Content(
                        role=model_event.content.role,
                        parts=[Part(text=cleaned)],
                    )
                    yield model_event

                    # Inject routing info
                    self._inject_cmd_routing(ctx, commands)

                    # Execute commands
                    run_context = ctx.run_config.context or {}
                    _cmd_timeout = ctx.run_config.cmd_timeout
                    try:
                        _coro = ctx.cmd_executor.execute_all(
                            commands, context=run_context
                        )
                        if _cmd_timeout:
                            results = await asyncio.wait_for(_coro, timeout=_cmd_timeout)
                        else:
                            results = await _coro
                    except asyncio.TimeoutError:
                        logger.error("CMD execution timed out after %ss", _cmd_timeout)
                        results = [
                            {
                                "success": False,
                                "error": f"Timed out after {_cmd_timeout}s",
                                "outcome_unknown": True,
                            }
                            for _ in commands
                        ]
                    except Exception as exc:
                        error_summary = public_exception_summary(exc)
                        logger.error("CMD execution failed: %s", error_summary)
                        results = [
                            {"success": False, "error": error_summary}
                            for _ in commands
                        ]

                    # Build function_response event (same format as tool results)
                    cmd_parts: list[Part] = []
                    for cmd, result in zip(commands, results, strict=True):
                        if result.get("success"):
                            response_data = result.get("data", {})
                        else:
                            response_data = {
                                key: value
                                for key, value in result.items()
                                if key != "success"
                            }
                            response_data.setdefault("error", "Unknown error")
                        if not isinstance(response_data, dict):
                            response_data = {"result": response_data}
                        normalized = normalize_tool_result(
                            response_data,
                            max_chars=ctx.run_config.max_tool_result_chars,
                        )
                        if normalized.truncated:
                            logger.warning(
                                "CMD %s.%s result truncated from %d JSON characters",
                                cmd.service,
                                cmd.action,
                                normalized.original_chars,
                            )
                        cmd_parts.append(Part(
                            function_response=FunctionResponse(
                                name=f"{cmd.service}.{cmd.action}",
                                response=normalized.response,
                            )
                        ))

                    command_response = Content(role="user", parts=cmd_parts)
                    if self.prompt_format == "aisp_host":
                        pending_command_response = command_response.model_copy(deep=True)
                    cmd_response_event = Event(
                        author=self.name,
                        invocation_id=ctx.invocation_id,
                        branch=ctx.branch,
                        content=command_response,
                    )
                    yield cmd_response_event

                    # Publish CMD execution events
                    for cmd, result in zip(commands, results, strict=True):
                        await self._bus_publish(ctx, "cmd.executed", {
                            "service": cmd.service,
                            "action": cmd.action,
                            "success": result.get("success", False),
                        })

                    continue  # back to while — LLM sees function_response

            # 7. Final text response
            self._apply_output_key(ctx, model_event)
            yield model_event
            break

    # ------------------------------------------------------------------
    # Request building
    # ------------------------------------------------------------------

    async def _build_request(self, ctx: InvocationContext) -> LlmRequest:
        """Build the LlmRequest for this turn."""
        config = (
            self.generate_content_config.model_copy(deep=True)
            if self.generate_content_config is not None
            else GenerateContentConfig()
        )
        request = LlmRequest(
            model=self.model,
            config=config,
            prompt_format=self.prompt_format,
        )
        request._runtime_model_settings = self._runtime_model_settings
        request._required_native_permission_binding = getattr(
            self._runtime_model_settings, "_native_permission_binding", None,
        )
        request._input_token_limit = ctx.run_config.max_history_tokens
        request._input_token_estimator = self._history_token_estimator
        request._required_prompt_format = self.prompt_format

        # System instruction
        instruction = await _maybe_await(self._render_instruction(ctx))
        run_context = ctx.run_config.context if ctx.run_config else {}
        channel = (run_context or {}).get('origin_channel') or (run_context or {}).get('channel')
        if self.engine_backend == 'soulrun' and channel != 'heartbeat':
            from ..source_report_format import PRODUCER_CONSTRAINT
            if self.prompt_format == 'aisp_host':
                from ..host_prompt import merge_host_prompt

                instruction = merge_host_prompt(
                    instruction, framework_instructions=[PRODUCER_CONSTRAINT],
                )
            else:
                instruction = (instruction or '') + '\n\n' + PRODUCER_CONSTRAINT
        if instruction:
            request.system_instruction = instruction

        # Resolve tools before projecting history because their schema shares
        # the same input-token budget as instructions and conversation events.
        resolved_tools = self._resolve_tools()
        if resolved_tools:
            request.append_tools(resolved_tools)

        fixed_tokens = self._estimate_fixed_input_tokens(request)
        projection: dict[str, int] = {}

        # Conversation contents
        if self.include_contents == "current_turn":
            request.contents = self._build_current_turn_contents(
                ctx,
                fixed_tokens=fixed_tokens,
                projection_metadata=projection,
            )
        elif self.include_contents == "default":
            request.contents = self._build_contents(
                ctx,
                fixed_tokens=fixed_tokens,
                projection_metadata=projection,
            )
        else:
            self._ensure_fixed_input_within_budget(
                max_tokens=ctx.run_config.max_history_tokens,
                fixed_tokens=fixed_tokens,
            )
        if projection.get("omitted_events", 0) > 0:
            request.metadata["history_projection"] = projection

        # Propagate user context for downstream stores
        request.metadata["user_id"] = ctx.session.user_id

        # ModelRegistry caches adapters by model, so agent identity must travel
        # with each request rather than being stored on the shared adapter.
        request.metadata["agent_name"] = self.name

        # Propagate session_id so the invoke_agent span can set
        # gen_ai.conversation.id (OTel GenAI semconv for dashboard grouping)
        request.metadata["session_id"] = ctx.session.id
        # A native provider session belongs to the complete public namespace.
        request.metadata["app_name"] = ctx.session.app_name
        request.metadata["_session_lifecycle_id"] = ctx.session.lifecycle_id

        return request

    async def _render_instruction(self, ctx: InvocationContext) -> str:
        """Render the instruction, substituting {state_key} placeholders.

        Also auto-appends an ``[AVAILABLE AGENTS]`` block if the Runner
        supplied an ``agents_registry`` via ``run_config.context``. This
        lets the LLM know which peers it can dispatch to via
        ``SOULBOT_CMD service='message'`` — no need to hardcode names.
        """
        if callable(self.instruction):
            detached = ctx._isolated_for_extension(share_state=False)
            if self.engine_backend == "soulrun" and self._engine_data_root is not None:
                # An already-copied template may still infer human_turn from type.
                # Only this instruction snapshot needs the compatibility projection.
                detached.run_config.context["type"] = ctx.soulrun_origin_type
            instruction_ctx = ReadonlyContext(
                detached,
                agent_name=self.name,
            )
            raw = await _maybe_await(self.instruction(instruction_ctx))
            if not isinstance(raw, str):
                raise TypeError(
                    "instruction provider must return str, "
                    f"got {type(raw).__name__}"
                )
        else:
            raw = self.instruction

        if self.prompt_format == "aisp_host":
            from ..host_prompt import merge_host_prompt

            registry = (
                (ctx.run_config.context or {}).get("agents_registry")
                if ctx.run_config else None
            )
            peers = []
            if registry:
                for name, agent in sorted(registry.items()):
                    if name == self.name:
                        continue
                    description = getattr(agent, "description", "") or "(no description)"
                    peers.append({
                        "name": name,
                        "description": description.strip().split("\n", 1)[0][:200],
                    })
            return merge_host_prompt(raw, peers=peers)

        # Substitute {key} from session state in the raw part
        def _replace(match: re.Match) -> str:
            key = match.group(1)
            val = ctx.session.state.get(key)
            if val is not None:
                return str(val)
            return match.group(0)  # leave as-is if not found

        rendered = re.sub(r"\{(\w[\w:.]*)\}", _replace, raw) if raw else ""

        # Append peer-agent registry hint (if available). Skip self (the
        # agent would never send a message to itself — self-loop is
        # rejected by the framework anyway).
        registry = (
            (ctx.run_config.context or {}).get("agents_registry")
            if ctx.run_config else None
        )
        if registry:
            lines = ["\n\n[AVAILABLE AGENTS IN THIS INSTANCE]"]
            for name, ag in sorted(registry.items()):
                if name == self.name:
                    continue
                desc = getattr(ag, "description", "") or "(no description)"
                # Truncate description to one line for prompt economy
                desc_line = desc.strip().split("\n", 1)[0][:200]
                lines.append(f"- {name}: {desc_line}")
            if len(lines) > 1:  # at least one peer
                lines.append(
                    "Use these names as ``to_agent`` in SOULBOT_CMD message.send."
                )
                rendered = rendered + "\n".join(lines)

        return rendered

    def _build_contents(
        self,
        ctx: InvocationContext,
        *,
        fixed_tokens: int = 0,
        projection_metadata: dict[str, int] | None = None,
    ) -> list[Content]:
        """Collect conversation history from session events.

        Applies a turn-safe sliding-window target
        (``RunConfig.max_history_events``) without splitting tool
        call/response transactions.
        """
        claude_handoff = self.prompt_format == "aisp_host" and self.model.startswith("claude-acp/")
        events, visible_events, estimated_history_tokens = (
            self._project_visible_history(
                ctx,
                current_turn_only=False,
                fixed_tokens=fixed_tokens,
                claude_handoff=claude_handoff,
            )
        )
        self._update_history_projection_metadata(
            projection_metadata,
            visible_events=visible_events,
            included_events=len(events),
            estimated_history_tokens=estimated_history_tokens,
            fixed_tokens=fixed_tokens,
        )

        return [
            event.content.model_copy(deep=True)
            for event in events
            if event.content is not None
        ]

    def _claude_history_event(self, ctx: InvocationContext, event: Event) -> Event | None:
        """Project earlier public user/final text without carrying execution data."""
        from ..engine_hooks import ENGINE_REF_RE
        from ..l2_splitter import split_l2
        from ..outbound_engine_refs import expand_scoped
        from ..runners.text_fences import strip_text_fences
        from ..runs.models import SessionKey

        if event.synthetic or event.error_code or event.content is None:
            return None
        role = event.content.role
        is_user = role == "user" and event.author == "user"
        is_final = role == "model" and event.author == self.name and event.is_final_response()
        if not (is_user or is_final):
            return None

        text = "".join(
            part.text for part in event.content.parts
            if part.text and not part.thought and not part.function_call and not part.function_response
        )
        if is_final:
            text = split_l2(strip_text_fences(text.replace("\r\n", "\n"))).l1
            session = ctx.session
            if "⟦engine:" in text and event.engine_source is not None:
                try:
                    text = expand_scoped(
                        text, self._engine_data_root,
                        session_key=SessionKey(session.app_name, session.user_id, session.id),
                        engine_source=event.engine_source, final_answer_only=True,
                    )
                except (OSError, ValueError, RuntimeError):
                    pass  # Keep the public prose and discard the unreadable locator below.
        text = ENGINE_REF_RE.sub("", text).strip()
        if not text:
            return None
        return event.model_copy(update={"content": Content(role=role, parts=[Part(text=text)])})

    def _build_current_turn_contents(
        self,
        ctx: InvocationContext,
        *,
        fixed_tokens: int = 0,
        projection_metadata: dict[str, int] | None = None,
    ) -> list[Content]:
        """Only include events from the latest user message onward.

        Recommended for ACP models where the CLI subprocess maintains its
        own session memory (``session/prompt`` appends to the same conversation).
        Sending full history would duplicate what the CLI already knows,
        causing the prompt to grow quadratically and eventually hit
        "Prompt is too long" errors.

        Events included: latest user message + any tool_call / tool_response
        events from the current turn (same invocation).
        """
        turn_events, visible_events, estimated_history_tokens = (
            self._project_visible_history(
                ctx,
                current_turn_only=True,
                fixed_tokens=fixed_tokens,
            )
        )
        self._update_history_projection_metadata(
            projection_metadata,
            visible_events=visible_events,
            included_events=len(turn_events),
            estimated_history_tokens=estimated_history_tokens,
            fixed_tokens=fixed_tokens,
        )
        return [
            event.content.model_copy(deep=True)
            for event in turn_events
            if event.content is not None
        ]

    def _estimate_fixed_input_tokens(self, request: LlmRequest) -> int:
        """Estimate non-history prompt components with a safe fallback."""
        total = 0
        if request.system_instruction:
            total += self._estimate_text_tokens(request.system_instruction)
        tools_schema = request.get_tools_schema()
        if tools_schema:
            total += self._estimate_json_tokens(tools_schema)
        return total

    def _estimate_text_tokens(self, text: str) -> int:
        try:
            estimate = self._history_token_estimator.estimate_text(
                text,
                model=self.model,
            )
            if isinstance(estimate, bool) or not isinstance(estimate, int) or estimate < 0:
                raise ValueError("token estimate must be a non-negative integer")
            return estimate
        except Exception:
            return ConservativeTokenEstimator().estimate_text(text, model=self.model)

    def _estimate_json_tokens(self, value: Any) -> int:
        try:
            estimate = self._history_token_estimator.estimate_json(
                value,
                model=self.model,
            )
            if isinstance(estimate, bool) or not isinstance(estimate, int) or estimate < 0:
                raise ValueError("token estimate must be a non-negative integer")
            return estimate
        except Exception:
            return ConservativeTokenEstimator().estimate_json(value, model=self.model)

    def _estimate_event_tokens(self, event: Event) -> int:
        if event.content is None:
            return 0
        return self._estimate_json_tokens(event.content.model_dump(mode="json"))

    @staticmethod
    def _ensure_fixed_input_within_budget(
        *,
        max_tokens: int | None,
        fixed_tokens: int,
    ) -> None:
        if max_tokens not in (None, 0) and fixed_tokens > max_tokens:
            raise HistoryTokenBudgetExceededError(
                "fixed_input",
                requested=fixed_tokens,
                consumed=0,
                limit=max_tokens,
            )

    def _project_visible_history(
        self,
        ctx: InvocationContext,
        *,
        current_turn_only: bool,
        fixed_tokens: int,
        claude_handoff: bool = False,
    ) -> tuple[list[Event], int, int]:
        """Select a bounded, turn-safe suffix without copying all visible events."""
        max_tokens = ctx.run_config.max_history_tokens
        self._ensure_fixed_input_within_budget(
            max_tokens=max_tokens,
            fixed_tokens=fixed_tokens,
        )
        available_tokens = (
            None if max_tokens in (None, 0) else max_tokens - fixed_tokens
        )
        configured_event_limit = ctx.run_config.max_history_events
        max_events = (
            None
            if current_turn_only or configured_event_limit in (None, 0)
            else configured_event_limit
        )
        if claude_handoff:
            # The resolver imports Engine ownership, which loads the agent package.
            from ..outbound_engine_refs import MAX_HISTORY_FINAL_BYTES

            max_events = min(max_events or 100, 100)

        selected_turns: list[list[Event]] = []
        selected_events = 0
        selected_tokens = 0
        visible_events = 0
        pending_reversed: list[Event] = []
        pending_tokens = 0
        handoff_bytes = 0
        saw_user = False
        selection_closed = False

        def include_turn(turn: list[Event], turn_tokens: int) -> bool:
            nonlocal selected_events, selected_tokens
            newest = not selected_turns
            if available_tokens is not None and turn_tokens > available_tokens:
                if newest:
                    raise HistoryTokenBudgetExceededError(
                        "current_turn",
                        requested=turn_tokens,
                        consumed=fixed_tokens,
                        limit=max_tokens,
                    )
                return False
            if (
                available_tokens is not None
                and selected_tokens + turn_tokens > available_tokens
            ):
                return False
            if (
                max_events is not None
                and not newest
                and selected_events + len(turn) > max_events
            ):
                return False
            selected_turns.append(turn)
            selected_events += len(turn)
            selected_tokens += turn_tokens
            return True

        for event in reversed(ctx.session.events):
            if not self._event_is_model_visible(ctx, event):
                continue
            visible_events += 1
            if selection_closed:
                continue

            if claude_handoff and saw_user:
                if event.author != "user" and pending_reversed:
                    continue  # Keep only the last public answer of the preceding turn.
                candidate = self._claude_history_event(ctx, event)
                if candidate is None:
                    if event.author == "user":
                        selection_closed = True
                    continue
                event = candidate
                handoff_bytes += len(event.content.parts[0].text.encode("utf-8"))
                if handoff_bytes > MAX_HISTORY_FINAL_BYTES or selected_events + len(pending_reversed) >= max_events:
                    selection_closed = True
                    continue

            pending_reversed.append(event)
            pending_tokens += self._estimate_event_tokens(event)
            if event.author != "user":
                continue

            saw_user = True
            turn = list(reversed(pending_reversed))
            included = include_turn(turn, pending_tokens)
            pending_reversed = []
            pending_tokens = 0
            if current_turn_only or not included or (
                claude_handoff and (len(selected_turns) > 1 or event.synthetic)
            ):
                selection_closed = True

        if not selection_closed and pending_reversed and not claude_handoff:
            if not saw_user:
                if current_turn_only:
                    pending_reversed = []
                    pending_tokens = 0
                else:
                    if max_events is not None:
                        pending_reversed = pending_reversed[:max_events]
                    turn = list(reversed(pending_reversed))
                    pending_tokens = sum(
                        self._estimate_event_tokens(event)
                        for event in turn
                    )
                    include_turn(turn, pending_tokens)
            else:
                # Events before the oldest user event form a legacy prelude.
                include_turn(list(reversed(pending_reversed)), pending_tokens)

        selected_turns.reverse()
        selected = [event for turn in selected_turns for event in turn]
        return selected, visible_events, selected_tokens

    @classmethod
    def _event_is_model_visible(
        cls,
        ctx: InvocationContext,
        event: Event,
    ) -> bool:
        return (
            not event.internal
            and getattr(event, 'host_publication', None) is None
            and cls._branch_can_see_event(ctx.branch, event.branch)
            and cls._content_is_model_visible(event.content)
            and not event.partial
        )

    @staticmethod
    def _update_history_projection_metadata(
        metadata: dict[str, int] | None,
        *,
        visible_events: int,
        included_events: int,
        estimated_history_tokens: int,
        fixed_tokens: int,
    ) -> None:
        if metadata is None:
            return
        metadata.update(
            {
                "visible_events": visible_events,
                "included_events": included_events,
                "omitted_events": visible_events - included_events,
                "estimated_history_tokens": estimated_history_tokens,
                "estimated_fixed_tokens": fixed_tokens,
                "estimated_input_tokens": fixed_tokens + estimated_history_tokens,
            }
        )

    @staticmethod
    def _content_is_model_visible(content: Content | None) -> bool:
        """Exclude empty payloads that cannot contribute to a model prompt."""
        if content is None or not content.role or not content.parts:
            return False
        return any(
            part.text
            or part.function_call is not None
            or part.function_response is not None
            for part in content.parts
        )

    @staticmethod
    def _branch_can_see_event(
        current_branch: str | None,
        event_branch: str | None,
    ) -> bool:
        """Allow global, current, and ancestor events while hiding siblings."""
        if not current_branch or not event_branch:
            return True
        return (
            current_branch == event_branch
            or current_branch.startswith(f"{event_branch}.")
        )

    def _resolve_tools(self) -> list[BaseTool]:
        """Return the list of tools as BaseTool instances.

        Automatically injects :class:`TransferToAgentTool` when the agent
        has sub_agents that can be transferred to.
        """
        tools: list[BaseTool] = [t for t in self.tools if isinstance(t, BaseTool)]

        # Auto-inject TransferToAgentTool when sub_agents exist
        transfer_targets = self._get_transfer_targets()
        if transfer_targets:
            from ..tools.transfer_to_agent_tool import TransferToAgentTool

            tools.append(TransferToAgentTool(transfer_targets))

        return tools

    def _validate_transfer_contract(self) -> None:
        """Keep generated transfer schemas unique and framework-owned."""
        if not self.sub_agents:
            return

        names: set[str] = set()
        duplicates: set[str] = set()
        for sub in self.sub_agents:
            if sub.name in names:
                duplicates.add(sub.name)
            names.add(sub.name)
        if duplicates:
            duplicate_names = ", ".join(f"`{name}`" for name in sorted(duplicates))
            raise ValueError(
                "LlmAgent direct sub-agent names must be unique; duplicates: "
                f"{duplicate_names}"
            )

        from ..tools.transfer_to_agent_tool import TransferToAgentTool

        if any(tool.name == TransferToAgentTool.TOOL_NAME for tool in self.tools):
            raise ValueError(
                f"Tool name `{TransferToAgentTool.TOOL_NAME}` is reserved when "
                "an LlmAgent has sub_agents"
            )

    def _resolve_direct_transfer_target(self, target: object) -> BaseAgent | None:
        """Resolve one unambiguous, owned direct child by its declared name."""
        if not isinstance(target, str):
            return None
        matches = [
            sub
            for sub in self.sub_agents
            if sub is not self
            and sub.parent_agent is self
            and sub.name == target
        ]
        return matches[0] if len(matches) == 1 else None

    async def _invalid_transfer_event(
        self,
        ctx: InvocationContext,
        requested_target: object,
    ) -> Event:
        """Report invalid extension-provided transfer data without echoing it."""
        details = {
            "reason": "target_is_not_a_unique_owned_direct_sub_agent",
            "target_type": type(requested_target).__name__,
        }
        await self._bus_publish(
            ctx,
            "agent.transfer_rejected",
            {"agent": self.name, **details},
        )
        return Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            branch=ctx.branch,
            error_code="INVALID_AGENT_TRANSFER",
            error_message=(
                "Agent transfer target is not an available direct sub-agent"
            ),
            error_details=details,
        )

    def _get_transfer_targets(self) -> list[dict[str, str]]:
        """Compute the list of agents this agent can transfer to."""
        targets: list[dict[str, str]] = []
        # Sub-agents are always transferable
        for sub in self.sub_agents:
            targets.append({"name": sub.name, "description": sub.description})
        return targets

    # ------------------------------------------------------------------
    # CMD routing
    # ------------------------------------------------------------------

    def _inject_cmd_routing(
        self, ctx: InvocationContext, commands: list
    ) -> None:
        """Inject routing metadata for schedule / message commands.

        schedule.add — origin_channel / origin_user / from_agent / to_agent.
        message.send — from_agent plus origin routing identity.
        """
        run_context = ctx.run_config.context or {}
        for cmd in commands:
            if cmd.service == "schedule" and cmd.action == "add":
                # These fields are host-owned routing identity. LLM-provided
                # values must never be able to redirect a scheduled task into
                # another user's session or impersonate another sender.
                cmd.params["origin_channel"] = (
                    run_context.get("channel")
                    or run_context.get("origin_channel", "")
                )
                cmd.params["origin_user"] = (
                    run_context.get("user_id")
                    or run_context.get("origin_user", "")
                )
                cmd.params["from_agent"] = self.name
                cmd.params.setdefault(
                    "to_agent", cmd.params.get("to_agent", self.name),
                )
            elif cmd.service == "message" and cmd.action == "send":
                # All three values are host-owned. Preserve the initiating
                # user's session across agent-to-agent dispatch and reject
                # model attempts to spoof either sender or routing identity.
                cmd.params["from_agent"] = self.name
                cmd.params["origin_channel"] = (
                    run_context.get("channel")
                    or run_context.get("origin_channel", "")
                )
                cmd.params["origin_user"] = (
                    run_context.get("user_id")
                    or run_context.get("origin_user", "")
                )

    # ------------------------------------------------------------------
    # Tool execution
    # ------------------------------------------------------------------

    async def _handle_function_calls(
        self,
        ctx: InvocationContext,
        llm_request: LlmRequest,
        function_calls: list[FunctionCall],
    ) -> tuple[list[Event], Event]:
        """Execute calls and return ordered internal events plus one response.

        Independent calls retain SoulBot's historical parallel behavior.
        ``wait_for_previous=true`` and ``parallel_safe=False`` form barriers.
        State/event commits retain the model's declared function-call order,
        independent of task completion order.
        """
        ctx.reserve_tool_calls(len(function_calls))
        results: list[Any] = []
        parallel_wave: list[FunctionCall] = []
        parallel_slots = asyncio.Semaphore(ctx.run_config.max_parallel_tool_calls)
        blocked = False

        async def run_parallel_call(
            function_call: FunctionCall,
        ) -> _ToolExecutionResult:
            async with parallel_slots:
                return await self._run_single_tool(ctx, llm_request, function_call)

        async def flush_parallel_wave() -> None:
            if not parallel_wave:
                return
            wave_results = await asyncio.gather(
                *(
                    run_parallel_call(call)
                    for call in parallel_wave
                ),
                return_exceptions=True,
            )
            self._raise_tool_control_flow(wave_results)
            results.extend(wave_results)
            parallel_wave.clear()

        for function_call in function_calls:
            if blocked:
                results.append(_ToolExecutionResult(response={
                    "error": "Not executed: previous synchronous tool is still running",
                    "not_executed": True,
                }))
                continue
            if self._is_parallel_tool_call(llm_request, function_call):
                parallel_wave.append(function_call)
                continue

            await flush_parallel_wave()
            sequential_result = await asyncio.gather(
                self._run_single_tool(ctx, llm_request, function_call),
                return_exceptions=True,
            )
            self._raise_tool_control_flow(sequential_result)
            results.extend(sequential_result)
            if any(
                isinstance(result, _ToolExecutionResult) and result.sync_work_pending
                for result in sequential_result
            ):
                blocked = True
                ctx.end_invocation = True

        await flush_parallel_wave()

        pre_response_events: list[Event] = []
        parts: list[Part] = []
        actions = EventActions()

        for fc, result in zip(function_calls, results, strict=True):
            skip_summarization = False
            if isinstance(result, BaseException) and not isinstance(result, Exception):
                # Cancellation, KeyboardInterrupt and SystemExit are control
                # flow, not model-visible tool failures.
                raise result
            if isinstance(result, Exception):
                response_data = {"error": public_exception_summary(result)}
            else:
                assert isinstance(result, _ToolExecutionResult)
                pre_response_events.extend(result.events)
                record_agent_tool_internal_events(
                    len(result.events),
                    result.event_bytes,
                    limit_exceeded=result.event_limit_exceeded,
                )
                if result.error is not None:
                    response_data = {
                        "error": public_exception_summary(result.error),
                    }
                    # Artifact writes are external side effects. If the tool
                    # fails after a successful save, retain only that durable
                    # outcome; uncommitted State and control actions roll back.
                    result_actions = result.actions
                else:
                    response_data = result.response
                    result_actions = result.actions

                # State and artifact actions get an ordered, internal commit
                # boundary per tool. Control actions remain on the public
                # function-response event consumed by LlmAgent.
                if result_actions:
                    if result_actions.state_delta or result_actions.artifact_delta:
                        pre_response_events.append(
                            Event(
                                author=self.name,
                                invocation_id=ctx.invocation_id,
                                branch=ctx.branch,
                                internal=True,
                                actions=EventActions(
                                    state_delta=copy.deepcopy(
                                        result_actions.state_delta
                                    ),
                                    artifact_delta=dict(
                                        result_actions.artifact_delta
                                    ),
                                ),
                            )
                        )
                    if result_actions.transfer_to_agent is not None:
                        actions.transfer_to_agent = result_actions.transfer_to_agent
                    if result_actions.escalate is not None:
                        actions.escalate = result_actions.escalate
                    skip_summarization = bool(
                        result_actions.skip_summarization
                    )

            if not isinstance(response_data, dict):
                response_data = {"result": response_data}

            normalized = normalize_tool_result(
                response_data,
                max_chars=ctx.run_config.max_tool_result_chars,
            )
            if normalized.truncated:
                logger.warning(
                    "Tool '%s' result truncated from %d JSON characters",
                    fc.name,
                    normalized.original_chars,
                )

            parts.append(
                Part(
                    function_response=FunctionResponse(
                        name=fc.name, response=normalized.response, id=fc.id
                    )
                )
            )
            if skip_summarization and "error" not in normalized.response:
                actions.skip_summarization = True
                display_text = self._displayable_tool_result(
                    normalized.response
                )
                if display_text is not None:
                    parts.append(Part(text=display_text))

        return (
            pre_response_events,
            Event(
                author=self.name,
                invocation_id=ctx.invocation_id,
                branch=ctx.branch,
                content=Content(role="user", parts=parts),
                actions=actions,
            ),
        )

    @staticmethod
    def _raise_tool_control_flow(results: list[Any]) -> None:
        """Stop later waves after cancellation or process-level control flow."""
        for result in results:
            if isinstance(result, BaseException) and not isinstance(result, Exception):
                raise result

    @staticmethod
    def _displayable_tool_result(response: dict) -> str | None:
        """Render a bounded normalized result for skip-summarization output."""
        value: Any = response
        if len(response) == 1 and "result" in response:
            value = response["result"]
        elif len(response) == 1 and "response" in response:
            value = response["response"]
        if value is None or value == "":
            return None
        if isinstance(value, str):
            return value
        return json.dumps(
            value,
            ensure_ascii=False,
            separators=(",", ":"),
        )

    @staticmethod
    def _is_parallel_tool_call(
        llm_request: LlmRequest,
        function_call: FunctionCall,
    ) -> bool:
        tool = llm_request.tools_dict.get(function_call.name)
        if tool is None or not tool.parallel_safe:
            return False
        if tool.declares_parameter(WAIT_FOR_PREVIOUS_ARGUMENT):
            return True
        wait_for_previous = function_call.args.get(WAIT_FOR_PREVIOUS_ARGUMENT)
        # An invalid control value is handled as a sequential validation error,
        # preventing later side effects from overtaking the rejected call.
        if wait_for_previous is not None and not isinstance(wait_for_previous, bool):
            return False
        return wait_for_previous is not True

    async def _run_single_tool(
        self,
        ctx: InvocationContext,
        llm_request: LlmRequest,
        fc: FunctionCall,
    ) -> _ToolExecutionResult:
        """Execute one tool while retaining nested events on handled failure."""
        child_events = ctx.new_nested_event_collector()
        try:
            result = await self._run_single_tool_impl(
                ctx,
                llm_request,
                fc,
                child_events,
            )
        except Exception as exc:
            result = _ToolExecutionResult(error=exc)
        result.events = list(child_events.events)
        result.event_bytes = child_events.total_bytes
        result.event_limit_exceeded = child_events.limit_exceeded
        return result

    async def _run_single_tool_impl(
        self,
        ctx: InvocationContext,
        llm_request: LlmRequest,
        fc: FunctionCall,
        child_events,
    ) -> _ToolExecutionResult:
        """Implementation that lets observation see exceptions before capture."""
        tool = llm_request.tools_dict.get(fc.name)
        if any(t.has_pending_sync_work for t in llm_request.tools_dict.values()):
            ctx.end_invocation = True
            return _ToolExecutionResult(
                response={
                    "error": "Not executed: previous synchronous tool is still running",
                    "not_executed": True,
                },
                sync_work_pending=True,
            )
        if tool is None:
            return _ToolExecutionResult(
                response={"error": f"Unknown tool: {fc.name}"},
            )

        args = dict(fc.args)
        if not tool.declares_parameter(WAIT_FOR_PREVIOUS_ARGUMENT):
            wait_for_previous = args.pop(WAIT_FOR_PREVIOUS_ARGUMENT, None)
            if wait_for_previous is not None and not isinstance(
                wait_for_previous, bool
            ):
                return _ToolExecutionResult(
                    response={
                        "error": "wait_for_previous must be a boolean",
                    },
                )

        _tool_timeout = tool.timeout or ctx.run_config.tool_timeout
        with observe_tool_execution(
            tool_name=fc.name,
            agent_name=self.name,
            call_id=fc.id,
            parallel_safe=tool.parallel_safe,
            timeout=_tool_timeout,
        ) as observation:
            # Tool functions and callbacks receive one isolated InvocationContext,
            # not just a Context.state override. This closes the escape hatch
            # through ``tool_context.invocation_context.session.state`` and keeps
            # concurrent callbacks from mutating the live Session.
            isolated_state = State(copy.deepcopy(ctx.session.state.to_dict()))
            isolated_session = ctx.session.model_copy(
                update={
                    "state": isolated_state,
                    "events": copy.deepcopy(ctx.session.events),
                }
            )
            tool_invocation_ctx = ctx.model_copy(
                update={
                    "session": isolated_session,
                    # Tool code may inspect or locally tune invocation options,
                    # but it must not mutate the parent call's control limits or
                    # caller-owned context dictionary.
                    "run_config": self._tool_run_config(ctx),
                }
            )

            # Create a ToolContext before callbacks so their successful state
            # writes share the same transaction as the tool itself.
            from .context import CallbackContext, Context

            tool_ctx = Context(
                invocation_context=tool_invocation_ctx,
                agent_name=self.name,
                function_call_id=fc.id,
                event_collector=child_events,
            )
            callback_ctx = CallbackContext(
                tool_invocation_ctx,
                agent_name=self.name,
            )

            result: Any = None
            short_circuited = False

            # before_tool_callback
            if self.before_tool_callback:
                override = await _maybe_await(
                    self.before_tool_callback(
                        callback_ctx,
                        fc.name,
                        args,
                    )
                )
                if override is not None:
                    result = override
                    short_circuited = True

            # Execute the tool (with optional timeout). State remains isolated
            # until success. Artifact versions already saved by Context are
            # external facts and survive a later ordinary error or timeout.
            if not short_circuited:
                try:
                    if _tool_timeout:
                        result = await asyncio.wait_for(
                            _invoke_tool_preserving_timeout(
                                tool,
                                args=args,
                                tool_context=tool_ctx,
                            ),
                            timeout=_tool_timeout,
                        )
                    else:
                        result = await _invoke_tool_preserving_timeout(
                            tool,
                            args=args,
                            tool_context=tool_ctx,
                        )
                except _ToolRaisedTimeoutError as wrapped:
                    cause = wrapped.__cause__ or wrapped
                    artifact_actions = self._artifact_only_actions(tool_ctx.actions)
                    observation.finish(
                        "error",
                        error_type=type(cause).__name__,
                        outcome_unknown=artifact_actions is not None,
                    )
                    return _ToolExecutionResult(
                        actions=artifact_actions,
                        error=cause,
                    )
                except asyncio.TimeoutError:
                    artifact_actions = self._artifact_only_actions(tool_ctx.actions)
                    pending = tool.has_pending_sync_work
                    if pending:
                        ctx.end_invocation = True
                    observation.finish(
                        "timeout",
                        error_type="TimeoutError",
                        outcome_unknown=True,
                    )
                    return _ToolExecutionResult(
                        response={
                            "error": (
                                f"Tool '{fc.name}' timed out after "
                                f"{_tool_timeout}s"
                            ),
                            "outcome_unknown": True,
                        },
                        actions=artifact_actions,
                        sync_work_pending=pending,
                    )
                except Exception as exc:
                    artifact_actions = self._artifact_only_actions(tool_ctx.actions)
                    observation.finish(
                        "error",
                        error_type=type(exc).__name__,
                        outcome_unknown=artifact_actions is not None,
                    )
                    return _ToolExecutionResult(
                        actions=artifact_actions,
                        error=exc,
                    )

            try:
                # after_tool_callback
                if self.after_tool_callback:
                    override = await _maybe_await(
                        self.after_tool_callback(
                            callback_ctx,
                            fc.name,
                            result,
                        )
                    )
                    if override is not None:
                        result = override

                # Flush tool and callback state only after the whole success
                # path. An after-callback error therefore rolls State back
                # while artifact side effects retain their outcome record.
                tool_ctx.commit_state_delta()
            except Exception as exc:
                artifact_actions = self._artifact_only_actions(tool_ctx.actions)
                observation.finish(
                    "error",
                    error_type=type(exc).__name__,
                    outcome_unknown=artifact_actions is not None,
                )
                return _ToolExecutionResult(
                    actions=artifact_actions,
                    error=exc,
                )

            if tool_invocation_ctx.end_invocation:
                ctx.end_invocation = True
            observation.finish(
                "short_circuited" if short_circuited else "success"
            )
            return _ToolExecutionResult(
                response=result,
                actions=tool_ctx.actions,
            )

    @staticmethod
    def _artifact_only_actions(actions: EventActions) -> EventActions | None:
        """Detach durable artifact outcomes while rolling back other actions."""
        if not actions.artifact_delta:
            return None
        return EventActions(
            artifact_delta=copy.deepcopy(actions.artifact_delta),
        )

    @staticmethod
    def _tool_run_config(ctx: InvocationContext):
        """Copy per-tool controls without cloning the live Agent registry."""
        return ctx.run_config._detached_copy()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _require_llm_response(
        response: Any,
        *,
        callback_name: str,
    ) -> LlmResponse:
        """Reject callback values that cannot enter the model response flow."""
        if not isinstance(response, LlmResponse):
            raise TypeError(
                f"{callback_name} must return LlmResponse or None, "
                f"got {type(response).__name__}"
            )
        return response

    def _model_callback_state_event(self, ctx: InvocationContext) -> Event:
        """Give successful model-callback State writes an owned boundary."""
        event = Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            branch=ctx.branch,
            internal=True,
        )
        event.actions.state_delta.update(ctx.session.state.commit_delta())
        return event

    @classmethod
    def _validate_model_callback_response(
        cls,
        response: Any,
        *,
        callback_name: str,
    ) -> LlmResponse | None:
        """Reject incomplete callback responses inside their transaction."""
        if response is None:
            return None
        typed_response = cls._require_llm_response(
            response,
            callback_name=callback_name,
        )
        if typed_response.error_code:
            return typed_response
        if typed_response.partial:
            raise _InvalidCallbackResponseError(
                callback_name,
                "partial_response",
            )
        if (
            typed_response.content is None
            or not typed_response.content.parts
        ):
            raise _InvalidCallbackResponseError(
                callback_name,
                "empty_response",
            )
        return typed_response

    async def _invalid_callback_response_event(
        self,
        ctx: InvocationContext,
        error: _InvalidCallbackResponseError,
    ) -> Event:
        """Convert a rolled-back invalid callback result into one error event."""
        details = {
            "callback_stage": error.callback_name,
            "reason": error.reason,
        }
        await self._bus_publish(
            ctx,
            "llm.error",
            {
                "error": "INVALID_CALLBACK_RESPONSE",
                "details": details,
                "source": error.callback_name,
            },
        )
        return Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            branch=ctx.branch,
            error_code="INVALID_CALLBACK_RESPONSE",
            error_message=(
                f"{error.callback_name} returned "
                f"{error.reason.replace('_', ' ')}"
            ),
            error_details=details,
        )

    async def _invalid_model_response_event(
        self,
        ctx: InvocationContext,
        *,
        reason: str,
        streaming: bool,
        response_type: str | None = None,
    ) -> Event:
        """Build a privacy-safe failure for an adapter contract violation."""
        details: dict[str, object] = {
            "reason": reason,
            "streaming": streaming,
        }
        if response_type is not None:
            details["response_type"] = response_type
        await self._bus_publish(
            ctx,
            "llm.error",
            {"error": "INVALID_MODEL_RESPONSE", "details": details},
        )
        return Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            branch=ctx.branch,
            error_code="INVALID_MODEL_RESPONSE",
            error_message="Model adapter violated the response stream contract",
            error_details=details,
        )

    async def _response_failure_event(
        self,
        ctx: InvocationContext,
        response: LlmResponse,
        *,
        response_source: str,
        require_content: bool,
    ) -> Event | None:
        """Classify provider and callback failures before normal processing."""
        if response.error_code:
            await self._bus_publish(
                ctx,
                "llm.error",
                {
                    "error": response.error_code,
                    "message": response.error_message or "",
                    "details": response.error_details,
                    "source": response_source,
                },
            )
            return Event(
                author=self.name,
                invocation_id=ctx.invocation_id,
                branch=ctx.branch,
                error_code=response.error_code,
                error_message=response.error_message,
                error_details=dict(response.error_details),
                crash_zero_progress=response.crash_zero_progress,
            )

        if response.partial:
            is_callback = response_source != "model"
            error_code = (
                "INVALID_CALLBACK_RESPONSE"
                if is_callback
                else "INCOMPLETE_STREAM"
            )
            details = (
                {
                    "callback_stage": response_source,
                    "reason": "partial_response",
                }
                if is_callback
                else {
                    "streaming": bool(ctx.run_config.streaming),
                    "request_may_have_started": True,
                }
            )
            await self._bus_publish(
                ctx,
                "llm.error",
                {
                    "error": error_code,
                    "details": details,
                    "source": response_source,
                },
            )
            return Event(
                author=self.name,
                invocation_id=ctx.invocation_id,
                branch=ctx.branch,
                error_code=error_code,
                error_message=(
                    f"{response_source} returned a partial response"
                    if is_callback
                    else "Model stream ended without a final response"
                ),
                error_details=details,
            )

        if require_content and (
            response.content is None or not response.content.parts
        ):
            is_callback = response_source != "model"
            error_code = (
                "INVALID_CALLBACK_RESPONSE" if is_callback else "NO_RESPONSE"
            )
            details = (
                {
                    "callback_stage": response_source,
                    "reason": "empty_response",
                }
                if is_callback
                else {"request_may_have_started": True}
            )
            await self._bus_publish(
                ctx,
                "llm.error",
                {
                    "error": error_code,
                    "details": details,
                    "source": response_source,
                },
            )
            return Event(
                author=self.name,
                invocation_id=ctx.invocation_id,
                branch=ctx.branch,
                error_code=error_code,
                error_message=(
                    f"{response_source} returned an empty response"
                    if is_callback
                    else "Model returned no content"
                ),
                error_details=details,
            )

        return None

    def _response_to_event(
        self, ctx: InvocationContext, response: LlmResponse
    ) -> Event:
        """Convert an LlmResponse to an Event."""
        return Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            branch=ctx.branch,
            content=(
                response.content.model_copy(deep=True)
                if response.content is not None
                else None
            ),
            partial=response.partial,
            activity=(
                response.activity.model_copy(deep=True)
                if response.activity is not None
                else None
            ),
            reasoning=(
                response.reasoning.model_copy(deep=True)
                if response.reasoning is not None
                else None
            ),
            error_code=response.error_code,
            error_message=response.error_message,
            error_details=copy.deepcopy(response.error_details),
            crash_zero_progress=response.crash_zero_progress,
        )

    @staticmethod
    def _is_terminal(event: Event) -> bool:
        """Check if an event should end the loop."""
        if not event.content:
            return True
        return event.is_final_response()

    def _apply_output_key(self, ctx: InvocationContext, event: Event) -> None:
        """If output_key is set, save the final text to session state."""
        if (
            not self.output_key
            or not event.is_final_response()
            or not event.content
        ):
            return
        text_parts = [p.text for p in event.content.parts if p.text]
        if text_parts:
            value = " ".join(text_parts)
            # Apply immediately for direct Agent consumers and also attach the
            # mutation to the event so Runner/SessionService can persist it.
            ctx.session.state.apply_delta({self.output_key: value})
            event.actions.state_delta[self.output_key] = value

    @staticmethod
    def _ensure_tool(tool: Any) -> BaseTool:
        """Auto-wrap plain functions as FunctionTool."""
        if isinstance(tool, BaseTool):
            return tool
        if callable(tool):
            return FunctionTool(tool)
        raise TypeError(
            f"Expected BaseTool or callable, got {type(tool).__name__}"
        )

    @staticmethod
    async def _bus_publish(ctx: InvocationContext, event_type: str, data: dict) -> None:
        """Publish an event to the bus if available. No-op if bus is None."""
        if ctx.bus is None:
            return
        from ..bus.events import BusEvent

        await ctx.bus.publish(BusEvent(type=event_type, data=data, source="llm_agent"))
