"""CommandExecutor — route and execute parsed commands."""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
from collections.abc import Iterable
from typing import Any

from .._async_worker import run_sync_callable
from ..observability.trace_carrier import normalize_trace_carrier
from ..privacy import public_exception_summary
from .parser import ParsedCommand

# --- OTel instrumentation (soft-fail; see acp_llm.py pattern) ---
# Carry W3C traceparent/tracestate/baggage
# across SOULBOT_CMD envelope so deferred consumers (schedule, message.send)
# can link back to the originating trace.
try:
    from opentelemetry import context as otel_context
    from opentelemetry import trace
    from opentelemetry.trace import Status, StatusCode

    from ..observability.trace_context import extract_to_context, inject_current

    _OTEL_AVAILABLE = True
    _otel_tracer = trace.get_tracer("soulbot.commands")
except ImportError:
    _OTEL_AVAILABLE = False
    _otel_tracer = None


class _NoopSpan:
    def set_attribute(self, *a, **kw): pass
    def set_status(self, *a, **kw): pass
    def add_event(self, *a, **kw): pass
    def record_exception(self, *a, **kw): pass


class _NoopSpanCM:
    def __enter__(self): return _NoopSpan()
    def __exit__(self, *a): return False


logger = logging.getLogger(__name__)


class _ServiceRaisedTimeoutError(Exception):
    """Distinguish a service error from CommandExecutor's own deadline."""


async def _invoke_service_method(method, params: dict[str, Any]) -> Any:
    """Invoke a service action without blocking the caller's event loop."""
    try:
        if inspect.iscoroutinefunction(method):
            return await method(**params)

        result = await run_sync_callable(
            method,
            operation_name="command service method",
            **params,
        )
        # Support decorators that hide an async function behind a sync wrapper.
        if inspect.isawaitable(result):
            return await result
        return result
    except asyncio.TimeoutError as exc:
        raise _ServiceRaisedTimeoutError from exc


def _normalize_command_timeout(value: object) -> float | None:
    """Validate the reserved per-command timeout before creating a coroutine."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("timeout must be a finite number greater than zero")
    try:
        timeout = float(value)
    except (OverflowError, TypeError, ValueError):
        raise ValueError("timeout must be a finite number greater than zero") from None
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be a finite number greater than zero")
    return timeout


def _accepts_keyword(method: object, name: str) -> bool:
    """Return whether a callable can receive one host-injected keyword."""
    try:
        parameters = inspect.signature(method).parameters
    except (TypeError, ValueError):
        return False
    parameter = parameters.get(name)
    if parameter is not None and parameter.kind is not inspect.Parameter.POSITIONAL_ONLY:
        return True
    return any(
        item.kind is inspect.Parameter.VAR_KEYWORD
        for item in parameters.values()
    )


class CommandExecutor:
    """Route commands to registered service objects.

    Services are plain Python objects whose methods serve as actions.
    Both sync and async methods are supported.

    Usage::

        executor = CommandExecutor()
        executor.register_service("math", MathService())
        result = await executor.execute(ParsedCommand(
            service="math", action="add", params={"a": 1, "b": 2}, raw="..."
        ))
    """

    def __init__(self) -> None:
        self._services: dict[str, object] = {}
        self._service_actions: dict[str, frozenset[str] | None] = {}

    def register_service(
        self,
        name: str,
        service: object,
        *,
        actions: Iterable[str] | None = None,
    ) -> None:
        """Register a service and optionally restrict its command actions.

        Without an explicit allowlist, callable public attributes remain
        available for backward compatibility.  Private and dunder attributes
        are never command actions.
        """
        allowed: frozenset[str] | None = None
        if actions is not None:
            allowed = frozenset(actions)
            if not allowed:
                raise ValueError("Service actions allowlist cannot be empty")
            for action in allowed:
                method = getattr(service, action, None)
                if action.startswith("_") or method is None or not callable(method):
                    raise ValueError(
                        f"Invalid command action for service '{name}': {action!r}"
                    )
        self._services[name] = service
        self._service_actions[name] = allowed

    def unregister_service(self, name: str) -> bool:
        """Remove a service. Returns True if found."""
        removed = self._services.pop(name, None) is not None
        self._service_actions.pop(name, None)
        return removed

    @property
    def services(self) -> list[str]:
        """Return registered service names."""
        return list(self._services.keys())

    async def execute(
        self,
        cmd: ParsedCommand,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute a single command.

        Returns:
            ``{"success": True, "data": ...}`` or
            ``{"success": False, "error": "..."}``
        """
        # --- OTel: hydrate context from envelope or snapshot current ---
        # Two paths:
        #   (a) envelope already carries otel_headers (deferred consumer case —
        #       schedule worker, replay) → extract into a fresh ctx and attach.
        #   (b) no headers yet (direct in-process dispatch) → snapshot current
        #       OTel context into cmd.otel_headers so any service that persists
        #       the envelope (schedule.add, message.send) preserves the trace.
        try:
            cmd.otel_headers = normalize_trace_carrier(cmd.otel_headers)
        except ValueError:
            # Trace metadata is optional infrastructure. Drop an invalid or
            # oversized carrier instead of letting it break the command.
            logger.warning("Discarding invalid command trace carrier")
            cmd.otel_headers = {}

        attach_token = None
        if _OTEL_AVAILABLE:
            if cmd.otel_headers:
                ctx = extract_to_context(cmd.otel_headers)
                attach_token = otel_context.attach(ctx)
            else:
                inject_current(cmd.otel_headers)
                try:
                    cmd.otel_headers = normalize_trace_carrier(cmd.otel_headers)
                except ValueError:
                    logger.warning("Discarding oversized generated trace carrier")
                    cmd.otel_headers = {}

        span_cm = (
            _otel_tracer.start_as_current_span(
                f"command {cmd.service}.{cmd.action}",
                attributes={
                    "soulbot.command.service": cmd.service,
                    "soulbot.command.action": cmd.action,
                },
            )
            if _OTEL_AVAILABLE
            else _NoopSpanCM()
        )

        try:
            with span_cm as span:
                service = self._services.get(cmd.service)
                if service is None:
                    err = f"Unknown service: {cmd.service}"
                    if _OTEL_AVAILABLE:
                        span.set_status(Status(StatusCode.ERROR, err))
                    return {"success": False, "error": err}

                allowed = self._service_actions.get(cmd.service)
                if cmd.action.startswith("_") or (
                    allowed is not None and cmd.action not in allowed
                ):
                    method = None
                else:
                    method = getattr(service, cmd.action, None)
                if method is None or not callable(method):
                    err = f"Unknown action: {cmd.service}.{cmd.action}"
                    if _OTEL_AVAILABLE:
                        span.set_status(Status(StatusCode.ERROR, err))
                    return {"success": False, "error": err}

                # Pop framework-level params before forwarding to service method
                params = dict(cmd.params)
                raw_timeout = params.pop("timeout", None)
                # The carrier is host-owned. A model cannot inject a forged
                # parent span through the command payload.
                params.pop("otel_headers", None)
                try:
                    timeout = _normalize_command_timeout(raw_timeout)
                except ValueError:
                    err = "Invalid timeout: expected a finite number greater than zero"
                    if _OTEL_AVAILABLE:
                        span.set_status(Status(StatusCode.ERROR, "invalid timeout"))
                    return {"success": False, "error": err}
                if cmd.otel_headers and _accepts_keyword(method, "otel_headers"):
                    params["otel_headers"] = dict(cmd.otel_headers)

                try:
                    invocation = _invoke_service_method(method, params)
                    if timeout is not None:
                        result = await asyncio.wait_for(invocation, timeout=timeout)
                    else:
                        result = await invocation
                    if _OTEL_AVAILABLE:
                        span.set_status(Status(StatusCode.OK))
                    return {"success": True, "data": result}
                except _ServiceRaisedTimeoutError as wrapped:
                    exc = wrapped.__cause__ or wrapped
                    error_summary = public_exception_summary(exc)
                    logger.warning(
                        "Command %s.%s failed: %s",
                        cmd.service,
                        cmd.action,
                        error_summary,
                    )
                    if _OTEL_AVAILABLE:
                        span.add_event(
                            "command.error",
                            {"error.type": type(exc).__name__},
                        )
                        span.set_status(Status(StatusCode.ERROR))
                    return {"success": False, "error": error_summary}
                except asyncio.TimeoutError:
                    logger.warning(
                        "Command %s.%s timed out after %ss",
                        cmd.service, cmd.action, timeout,
                    )
                    if _OTEL_AVAILABLE:
                        span.set_status(Status(StatusCode.ERROR, "timeout"))
                    return {
                        "success": False,
                        "error": f"Timed out after {timeout}s",
                        "outcome_unknown": True,
                    }
                except Exception as exc:
                    error_summary = public_exception_summary(exc)
                    logger.warning(
                        "Command %s.%s failed: %s",
                        cmd.service,
                        cmd.action,
                        error_summary,
                    )
                    if _OTEL_AVAILABLE:
                        span.add_event(
                            "command.error",
                            {"error.type": type(exc).__name__},
                        )
                        span.set_status(Status(StatusCode.ERROR))
                    return {"success": False, "error": error_summary}
        finally:
            if attach_token is not None:
                otel_context.detach(attach_token)

    async def execute_all(
        self,
        commands: list[ParsedCommand],
        context: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Execute a batch of commands sequentially.

        Applies security rules:
        - Blocks nested scheduling (schedule commands from scheduled context).

        Returns:
            List of result dicts, one per command.
        """
        results: list[dict[str, Any]] = []
        for cmd in commands:
            # Security: block nested scheduling (unless explicitly allowed)
            if (
                context
                and context.get("type") == "scheduled"
                and cmd.service == "schedule"
                and not context.get("allow_nested_schedule", False)
            ):
                results.append({
                    "success": False,
                    "error": "Nested scheduling blocked",
                })
                continue
            # Heartbeat chain preservation: auto-inject origin_channel
            # so LLM doesn't need to remember to include it in SOULBOT_CMD
            if (
                context
                and context.get("origin_channel") == "heartbeat"
                and cmd.service == "schedule"
                and cmd.action == "add"
            ):
                cmd.params.setdefault("origin_channel", "heartbeat")
                cmd.params.setdefault("to_agent", context.get("to_agent", ""))

            # Agent Message — sender-spoofing protection policy:
            #
            #   LAYER 1 (trusted source): LlmAgent._inject_cmd_routing already
            #   sets params["from_agent"] = self.name BEFORE execute_all runs.
            #   That is the authoritative identity for user-initiated chats.
            #
            #   LAYER 2 (chain anti-spoofing): when the command itself is
            #   running INSIDE a message dispatch (context.type == "message"),
            #   we force params["from_agent"] to context.to_agent — this
            #   prevents a receiver agent from pretending a downstream
            #   message came from someone else.
            #
            # NOTE on parent_id / depth (changed in fix-008):
            #   We do NOT auto-propagate parent_id+depth from the dispatch
            #   context anymore. Each LLM-initiated message.send is a NEW
            #   root (depth=0) by default — multi-round agent debates need
            #   this. The framework still maintains chain semantics for
            #   true callbacks: ``message_service._dispatch`` explicitly
            #   sets parent_id+depth+1 when synthesizing the callback
            #   message (``_build_callback_aisop``). LLM-initiated sends
            #   that happen to occur during a callback's processing are
            #   independent new roots, not chain continuations.
            #   Loop protection still applies via Layer 1 self-loop reject
            #   + per-sender rate limit (10/s default).
            #
            # If from_agent cannot be derived, reject.
            if (
                context is not None
                and cmd.service == "message"
                and cmd.action == "send"
            ):
                if context.get("type") == "message":
                    # Chained dispatch context: override LLM-supplied
                    # from_agent with the actual executing agent (anti-
                    # spoofing). Do NOT touch parent_id/depth — they stay
                    # at whatever the LLM (usually nothing) supplied so
                    # this send becomes a new root (depth=0).
                    executing_agent = (
                        context.get("to_agent") or context.get("from_agent", "")
                    )
                    if executing_agent:
                        cmd.params["from_agent"] = executing_agent
                # Routing identity is host-owned. Overwrite model-provided
                # values so chained messages remain in the initiating user's
                # session and cannot be redirected to another user's context.
                cmd.params["origin_channel"] = (
                    context.get("channel")
                    or context.get("origin_channel", "")
                )
                cmd.params["origin_user"] = (
                    context.get("user_id")
                    or context.get("origin_user", "")
                )
                # Final safety: if nobody populated from_agent, reject.
                if not cmd.params.get("from_agent"):
                    results.append({
                        "success": False,
                        "error": (
                            "message.send blocked: no executing-agent "
                            "identity available. Either run inside an "
                            "LlmAgent (auto-injects from self.name) or a "
                            "message dispatch (populates context.to_agent)."
                        ),
                    })
                    continue

            result = await self.execute(cmd, context)
            results.append(result)
        return results
