"""ACP LLM adapter — connect to LLMs via CLI subprocess with connection pooling.

Uses the ACP (Agent Communication Protocol) JSON-RPC over stdio to communicate
with CLI tools (Claude Code, Gemini CLI, OpenCode, Cursor).  This allows using
subscription credentials without needing a separate API key.

Prerequisites (Claude):
    npm install -g @anthropic-ai/claude-code
    claude login

Usage::

    from soulbot.agents import LlmAgent
    agent = LlmAgent(name="my_agent", model="claude-acp/sonnet")
    agent = LlmAgent(name="my_agent", model="gemini-acp/pro")
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
import json
import logging
import math
import os
import re
import threading
import time
import uuid
from collections import deque
from contextlib import aclosing, asynccontextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from pathlib import Path
from types import CodeType, FunctionType, MethodType
from typing import Any, AsyncGenerator, ClassVar, Optional

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, SecretStr
from soulacp import (
    ACPConfig,
    ACPConnectionPool,
    ACPAuthenticationError,
    ACPPartialResponseError,
    ACPPoolAcquireTimeoutError,
    ACPPromptTimeoutError,
    ACPProtocolError,
    ACPRequestOutcomeUnknownError,
    ACPResumeError,
    ACPResponseError,
    ACPStreamTimeoutError,
    RPCError,
    is_context_overflow,
    resolve_client_class,
    resolve_provider,
)
from soulacp.config import FALLBACK_MAP
from soulacp.environment import (
    build_subprocess_environment,
    get_subprocess_environment_value,
    update_subprocess_environment,
)
from soulacp.privacy import public_exception_summary

from .._json import raw_decode_strict
from ..events.event import ExecutionActivity
from ..privacy import opaque_runtime_ref
from ._stream_trace_writer import submit_stream_trace, write_trace_payload
from .acp_tool_bridge import (
    ACPToolBridge,
    ACPToolCall,
    ACPToolResult,
    ACPToolSpec,
    acp_toolset_fingerprint,
    get_acp_tool_bridge,
    normalize_acp_tool_specs,
)
from .base_llm import BaseLlm
from .codex_config import CodexPermissionConfigError, CodexSessionConfigMixin
from .codex_private_runtime import RuntimeRefused as _PrivateRuntimeRefused
from .codex_request_binding import bind_request as _bind_codex_request
from .llm_request import LlmRequest, LlmResponse
from .aisp_prompt import is_aisp_request, prepare_payload, prompt_failure
from .quota_capture import maybe_capture_acp_payload
from .supply_signal import classify_supply

# --- OTel instrumentation (optional; soft-fail if observability extra not installed) ---
# Wraps ACPLlm.generate_content_async with span + metrics.
try:
    from opentelemetry import trace
    from opentelemetry.trace import Status, StatusCode

    from ..observability import semconv as sc
    from ..observability.acp_usage import (
        estimate_tokens,
        resolve_gen_ai_provider,
    )
    from ..observability.metrics import get_llm_histograms
    from ..observability.security import scan_for_injection

    _OTEL_AVAILABLE = True
    _otel_tracer = trace.get_tracer("soulbot.acp")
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

_CLAUDE_SYSTEM_PROMPT: ContextVar[str | None] = ContextVar(
    "soulbot_claude_system_prompt",
    default=None,
)

_AGENT_PROVIDER_ENV_KEYS = (
    "NODE_OPTIONS",
    "CLAUDE_CODE_EFFORT_LEVEL",
    "CLAUDE_CODE_DISABLE_ADAPTIVE_THINKING",
    "MAX_THINKING_TOKENS",
    "CLAUDE_MODEL_CONFIG",
    "CODEX_REASONING_EFFORT",
    "CODEX_SANDBOX_MODE",
    "CODEX_APPROVAL_POLICY",
    "CODEX_NETWORK_ACCESS",
    "OPENCODE_CONFIG_CONTENT",
    "OPENCODE_USE_ACP",
)
_CLAUDE_ADAPTIVE_MODEL_RE = re.compile(
    r"\b(opus|sonnet|fable)(?:[^0-9]*(\d+)(?:[-._](\d+))?)?\b",
    re.IGNORECASE,
)


class _ClaudeSystemPromptChanged(Exception):
    """Signal that an existing Claude session must rotate before prompting."""

# Auth error keywords → re-login commands per provider
# Bounded markers only. A bare "auth" matches "author"/"authorize" and a bare
# "expired" matches any stale-resource message, turning unrelated failures into
# login prompts.
_AUTH_KEYWORDS = (
    "authentication required",
    "authentication failed",
    "not authenticated",
    "unauthorized",
    "invalid api key",
    "invalid credentials",
    "session expired",
    "token expired",
    "credentials expired",
)

_ACP_TEXT_UPDATE_TYPES = frozenset(
    {
        "agent_message_chunk",
        "text_message_content",
        "content_block_delta",
        "agent_message_end",
        "session_end",
        "turn_end",
    }
)
_ACP_TOOL_UPDATE_TYPES = frozenset({"tool_call", "tool_call_update"})
_ACP_PLAN_UPDATE_TYPES = frozenset({"plan", "plan_update"})
_ACP_REASONING_UPDATE_TYPES = frozenset(
    {
        "agent_thought_chunk",
        "thought",
        "thought_chunk",
        "reasoning",
        "reasoning_update",
    }
)
_ACP_ACTIVITY_INTERVAL_SECONDS = 5.0
_ACP_STREAM_END = object()


_ACP_TOOL_LABEL_RES = (
    re.compile(r"python_tools[\\/](next_node|node_commit|gate_answer|prepare_cache|checkpoint_recovery)\.py"),
    re.compile(r"tool_dirs[\\/]([A-Za-z0-9_\-]{1,48})\.py"),
)


def _acp_tool_label(update: dict) -> str | None:
    """doc 59 A4: a content-free label for a tool activity — the engine tool or business script named in the ACP
    title, else the ACP tool kind (execute / read / edit / …); never the title itself, which can carry the payload."""
    title = update.get("title")
    if isinstance(title, str):
        for rx in _ACP_TOOL_LABEL_RES:
            m = rx.search(title)
            if m:
                return m.group(1)
    kind = update.get("kind")
    if isinstance(kind, str) and re.fullmatch(r"[a-z_]{1,32}", kind):
        return kind
    return None


def _sanitize_acp_activity(update: Any) -> ExecutionActivity | None:
    """Reduce a raw ACP update to a low-cardinality, content-free activity."""
    if not isinstance(update, dict):
        return None
    update_type = update.get("sessionUpdate")
    if (
        not isinstance(update_type, str)
        or not update_type
        or len(update_type) > 64
        or any(ch not in "abcdefghijklmnopqrstuvwxyz0123456789_" for ch in update_type)
        or update_type in _ACP_TEXT_UPDATE_TYPES
    ):
        return None
    if update_type in _ACP_TOOL_UPDATE_TYPES:
        kind = "tool"
    elif update_type in _ACP_PLAN_UPDATE_TYPES:
        kind = "plan"
    elif update_type in _ACP_REASONING_UPDATE_TYPES:
        kind = "reasoning"
    else:
        # Stable metadata updates are useful to soulacp internally but do not
        # tell a user that an agentic task is making work progress.
        return None
    return ExecutionActivity(kind=kind, update_type=update_type, label=_acp_tool_label(update) if kind == "tool" else None)


def _extract_acp_reasoning_text(update: Any) -> str | None:
    """Return text only from the standard ACP thought chunk shape."""
    if not isinstance(update, dict):
        return None
    if update.get("sessionUpdate") != "agent_thought_chunk":
        return None
    content = update.get("content")
    if not isinstance(content, dict) or content.get("type") != "text":
        return None
    text = content.get("text")
    if not isinstance(text, str) or not text:
        return None
    return text


def _stream_part(chunk: str, update_kind: str) -> Any:
    """Carry the ACP channel of a streamed chunk into the Part.

    ACP already distinguishes agent_thought_chunk from agent_message_chunk, and
    _query_stream_with_activity hands that distinction over as update_kind. Until
    v6.19.27 it was dropped one statement later: both channels became an
    identical Part(text=...), so persistence, the L2B observer and
    first_public_bytes could no longer tell reasoning from delivered message.
    Nothing here suppresses, filters, translates, reorders or rewrites a chunk -
    SHOW_THOUGHTS keeps forwarding every chunk unchanged. This only labels what
    is already being forwarded.
    """
    # Part is imported inside the streaming methods (see _generate), so resolve
    # it the same way rather than pulling a genai import to module scope.
    from ..events.event import Part

    if update_kind == "thought_text":
        return Part(text=chunk, thought=True)
    return Part(text=chunk)


def _extract_acp_message_text(update: Any) -> str | None:
    """Return one unmodified text delta from a SoulACP session update."""
    if not isinstance(update, dict):
        return None
    update_type = update.get("sessionUpdate")

    if update_type == "agent_message_chunk":
        content = update.get("content")
        if not isinstance(content, dict) or content.get("type") != "text":
            return None
        text = content.get("text")
        return text if isinstance(text, str) and text else None

    if update_type in {"text_message_content", "content_block_delta"}:
        text: Any = update.get("text")
        if text is None:
            content = update.get("content")
            if isinstance(content, str):
                text = content
            elif isinstance(content, dict):
                text = content.get("text")
        return text if isinstance(text, str) and text else None

    if update_type in {"agent_message_end", "session_end", "turn_end"}:
        content = update.get("content")
        if isinstance(content, str):
            return content or None
        if isinstance(content, dict) and content.get("type") == "text":
            text = content.get("text")
            return text if isinstance(text, str) and text else None
    return None


_STREAM_TRACE_DEFAULT = "data/_acp_stream_trace.jsonl"
_STREAM_TRACE_OFF = frozenset({"", "0", "off", "false", "no"})
_STREAM_TRACE_MAX_CHUNKS = 4000
_STREAM_TRACE_TAIL_CHUNKS = 128
_STREAM_SEPARATOR_RE = re.compile("[\u2501\u2550]{3,}|\u00b7{5}")


class _StreamBoundaryTrace:
    """Bounded boundary metadata and full-stream hashes, never retained content.

    The v1 prefix remains compatible. Additional fields distinguish a retained
    head/tail from complete counters and digests. Diagnostics never gate text.
    """

    def __init__(self, **context: str) -> None:
        raw = os.environ.get("SOULBOT_ACP_STREAM_TRACE", _STREAM_TRACE_DEFAULT)
        self._path = None if raw.strip().lower() in _STREAM_TRACE_OFF else Path(raw)
        self._correlation = {
            name + '_ref': opaque_runtime_ref(context.get(name, ''))
            for name in ('session', 'agent', 'provider_session', 'model', 'invocation', 'branch', 'root')
        }
        provider = context.get('provider', '')
        self._correlation['provider'] = provider if provider in FALLBACK_MAP else 'unknown'
        self._reset()

    def _reset(self) -> None:
        self._records: list[dict[str, Any]] = []
        self._tail: deque = deque(maxlen=_STREAM_TRACE_TAIL_CHUNKS)
        self._kinds: dict[str, int] = {}
        self._dropped = 0
        self._text_chars = 0
        self._total = 0
        self._message_chars = 0
        self._message_content = hashlib.sha256()
        self._message_boundaries = hashlib.sha256()
        self._metadata = hashlib.sha256()
        self._trace_id = uuid.uuid4().hex
        self._started_ns = time.time_ns()

    def note(self, kind: str, value: Any) -> None:
        if self._path is None or not isinstance(value, str) or kind not in {'message_text', 'thought_text'}:
            return
        self._kinds[kind] = self._kinds.get(kind, 0) + 1
        self._text_chars += len(value)
        self._total += 1
        record = {
            "k": kind,
            "n": len(value),
            "l": len(value) - len(value.lstrip("\r\n")),
            "t": len(value) - len(value.rstrip("\r\n")),
            "s": bool(_STREAM_SEPARATOR_RE.search(value)),
        }
        # Fixed-width metadata framing cannot be confused by different boundaries.
        self._metadata.update(bytes((1 if kind == 'message_text' else 2,)))
        for key in ('n', 'l', 't', 's'):
            self._metadata.update(int(record[key]).to_bytes(8, 'big'))
        if kind == 'message_text':
            self._message_chars += len(value)
            self._message_boundaries.update(len(value).to_bytes(8, 'big'))
            # Avoid a second chunk-sized allocation even for a very large delta.
            for offset in range(0, len(value), 4096):
                raw = value[offset:offset + 4096].encode('utf-8', 'surrogatepass')
                self._message_content.update(raw)
                self._message_boundaries.update(raw)
        if len(self._records) < _STREAM_TRACE_MAX_CHUNKS:
            self._records.append(record)
        else:
            self._dropped += 1
            self._tail.append({'seq': self._total, **record})

    def _snapshot(self, *, outcome: str = 'standalone') -> dict | None:
        if self._path is None or not self._kinds:
            return None
        tail = list(self._tail)
        payload = {
            "schema": "acp_stream_boundary.v1",
            "kinds": self._kinds,
            "text_chars": self._text_chars,
            "chunks_recorded": len(self._records),
            "chunks_dropped": self._dropped,
            "records": self._records,
            "extension_version": 2,
            "trace_id": self._trace_id,
            "correlation": self._correlation,
            "started_ns": self._started_ns,
            "finished_ns": time.time_ns(),
            "total_chunks": self._total,
            "message_chars": self._message_chars,
            "head_limit": _STREAM_TRACE_MAX_CHUNKS,
            "tail_limit": _STREAM_TRACE_TAIL_CHUNKS,
            "tail_records": tail,
            "chunks_without_boundary_record": self._dropped - len(tail),
            "capture_state": 'head_tail' if self._dropped else 'complete',
            "stream_outcome": outcome,
            "digest_encoding": 'utf-8/surrogatepass; boundary frames=uint64be character length + bytes; metadata=channel byte + uint64be n,l,t,s',
            "message_content_sha256": self._message_content.hexdigest(),
            "message_boundaries_sha256": self._message_boundaries.hexdigest(),
            "boundary_metadata_sha256": self._metadata.hexdigest(),
        }
        self._reset()
        return payload

    def flush(self) -> None:
        """Synchronous test/standalone hook; production uses the bounded writer."""
        payload = self._snapshot()
        if payload is not None and not write_trace_payload(self._path, payload):
            logger.warning('ACP boundary diagnostic write failed')

    def submit(self, *, outcome: str = 'interrupted') -> None:
        try:
            payload = self._snapshot(outcome=outcome)
            if payload is None:
                return
            submit_stream_trace(self._path, payload)
        except Exception:  # Diagnostics must not replace completion or cancellation.
            logger.warning('ACP boundary diagnostic submission failed')


class _ChannelRuns:
    """Accumulate stream chunks as contiguous same-channel runs, in arrival order.

    doc 293: the final response used to flatten both ACP channels into a single
    unflagged Part, so the split never reached the session store the engine observer
    reads. Runs keep the byte order of arrival - the partial-vs-final prefix
    reconciliation and the arrival-order contract test both depend on it - at 5 to 42
    parts per turn where one part per chunk would be 60 to 441.
    """

    # Keep original deltas; repeated += copied the entire accepted prefix.
    # Only final/error consumers read joined text, never the per-chunk path.
    __slots__ = ("_runs",)

    def __init__(self) -> None:
        self._runs: list[tuple[str, list[str]]] = []

    def add(self, kind: str, chunk: str) -> None:
        if not chunk:
            return
        if self._runs and self._runs[-1][0] == kind:
            self._runs[-1][1].append(chunk)
        else:
            self._runs.append((kind, [chunk]))

    def set_message(self, text: str) -> None:
        # Non-streaming replies arrive whole and carry no reasoning channel.
        self._runs = [("message_text", [text])] if text else []

    @property
    def text(self) -> str:
        # Both channels, so the OTel length and token counters stay comparable
        # with every measurement taken before this change.
        return "".join(chunk for _, chunks in self._runs for chunk in chunks)

    @property
    def message_text(self) -> str:
        return "".join(chunk for kind, chunks in self._runs if kind != "thought_text" for chunk in chunks)

    @property
    def runs(self) -> list[tuple[str, str]]:
        return [(kind, "".join(chunks)) for kind, chunks in self._runs]


def _engine_event_bridge(client, *, engine_agent_name='', engine_session_id='',
                         provider_session_id='', engine_policy_ref=None,
                         engine_run_binding=None):
    """Bind Engine evidence to the owned request, independent of text streaming."""
    events = None
    if engine_agent_name and engine_session_id and provider_session_id:
        from soulbot.engine_hooks import AgentToolReturnBridge
        events = AgentToolReturnBridge(engine_agent_name, engine_session_id, provider_session_id)
        events.policy_ref = engine_policy_ref
        events.codex_binding = engine_run_binding
    installed = []

    def detach():
        for setter in reversed(installed):
            try:
                setter(None)
            except Exception as exc:
                logger.warning('Engine event callback cleanup failed: %s', public_exception_summary(exc))

    try:
        for setter_name, handler in (
            ('set_native_task_callback', 'note_native_task'),
            ('set_codex_native_source_callback', 'note_codex_source'),
        ):
            setter = getattr(client, setter_name, None)
            if callable(setter):
                installed.append(setter)
                setter(getattr(events, handler) if events is not None else None)
    except BaseException:
        detach()
        raise
    return events, detach


async def _query_with_engine_events(client, prompt, **scope):
    events, detach = _engine_event_bridge(client, **scope)
    setter = getattr(client, 'set_update_callback', None)
    try:
        if callable(setter):
            setter(events.note if events is not None else None)
        return await client.query(prompt)
    finally:
        detach()
        if callable(setter):
            setter(None)


# Host-owned budgets cover raw callback channels, including thoughts that the
# connector deliberately excludes from its public message response counters.
_ACP_TYPED_TOTAL_CHUNKS = 65_536
_ACP_TYPED_TOTAL_BYTES = 10 * 1024 * 1024
_ACP_PENDING_EVENTS = 65_536
_ACP_PENDING_TEXT_BYTES = 10 * 1024 * 1024


class _ACPStreamBudgetExceeded(RuntimeError):
    def __init__(self, details: dict[str, Any]):
        super().__init__('ACP typed stream exceeded the Host response budget')
        self.details = details


class _ACPPoolCleanupPending(RuntimeError):
    def __init__(self):
        super().__init__('ACP pool cleanup is incomplete')


class _TypedStreamBudget:
    def __init__(self):
        self.chunks = 0
        self.bytes = 0
        self.message_chars = 0
        self.thought_chars = 0
        self.delivered_message_chars = 0
        self.delivered_thought_chars = 0

    def exceeded(self, limit: str) -> _ACPStreamBudgetExceeded:
        return _ACPStreamBudgetExceeded({
            'limit': limit, 'accepted_text_chunks': self.chunks,
            'accepted_text_bytes': self.bytes, 'accepted_message_chars': self.message_chars,
            'accepted_thought_chars': self.thought_chars,
            'max_text_chunks': _ACP_TYPED_TOTAL_CHUNKS, 'max_text_bytes': _ACP_TYPED_TOTAL_BYTES,
            'max_pending_events': _ACP_PENDING_EVENTS,
            'max_pending_text_bytes': _ACP_PENDING_TEXT_BYTES,
        })

    def admit(self, kind: str, text: str, *, pending_events: int = 0, pending_bytes: int = 0) -> int:
        size = len(text.encode('utf-8', errors='surrogatepass'))
        if self.chunks + 1 > _ACP_TYPED_TOTAL_CHUNKS:
            raise self.exceeded('total_text_chunks')
        if self.bytes + size > _ACP_TYPED_TOTAL_BYTES:
            raise self.exceeded('total_text_bytes')
        if pending_events >= _ACP_PENDING_EVENTS:
            raise self.exceeded('pending_events')
        if pending_bytes + size > _ACP_PENDING_TEXT_BYTES:
            raise self.exceeded('pending_text_bytes')
        self.chunks += 1
        self.bytes += size
        if kind == 'thought_text':
            self.thought_chars += len(text)
        else:
            self.message_chars += len(text)
        return size

    def delivered(self, kind: str, text: str) -> None:
        if kind == 'thought_text':
            self.delivered_thought_chars += len(text)
        else:
            self.delivered_message_chars += len(text)

    def finish_error(self, error: _ACPStreamBudgetExceeded) -> None:
        error.details.update(streamed_partial_chars=self.delivered_message_chars,
            partial_output_chars=self.delivered_message_chars,
            streamed_thought_chars=self.delivered_thought_chars)


async def _query_stream_with_activity(
    client: Any,
    prompt: str,
    *,
    engine_agent_name: str = '',
    engine_session_id: str = '',
    provider_session_id: str = '',
    engine_policy_ref: str | None = None,
    engine_run_binding: dict | None = None,
    trace_context: dict | None = None,
) -> AsyncGenerator[tuple[str, str | ExecutionActivity], None]:
    """Preserve ordered raw channels within an explicit Host memory budget."""
    set_callback = getattr(client, 'set_update_callback', None)
    has_update_callback = callable(set_callback)
    trace = _StreamBoundaryTrace(
        **{**(trace_context or {}), 'agent': engine_agent_name,
           'session': engine_session_id, 'provider_session': provider_session_id}
    )
    budget = _TypedStreamBudget()
    outcome = 'interrupted'
    if not has_update_callback:
        try:
            async with aclosing(client.query_stream(prompt)) as chunks:
                async for chunk in chunks:
                    budget.admit('message_text', chunk)
                    budget.delivered('message_text', chunk)
                    trace.note('message_text', chunk)
                    yield 'message_text', chunk
            outcome = 'completed'
        except _ACPStreamBudgetExceeded as exc:
            budget.finish_error(exc)
            raise
        finally:
            trace.submit(outcome=outcome)
        return

    # One reserved terminal slot cannot be consumed by text/activity. Callbacks
    # are synchronous and the connector swallows callback exceptions, so a
    # refusal must be queued and the owned pump cancelled explicitly.
    queue: asyncio.Queue[tuple[str, Any, int]] = asyncio.Queue(maxsize=_ACP_PENDING_EVENTS + 1)
    pending_bytes = 0
    terminal_queued = False
    budget_error: _ACPStreamBudgetExceeded | None = None
    pumps: list[asyncio.Task] = []
    loop = asyncio.get_running_loop()
    last_activity_at: dict[str, float] = {}
    agent_events, detach_engine_events = _engine_event_bridge(client,
        engine_agent_name=engine_agent_name, engine_session_id=engine_session_id,
        provider_session_id=provider_session_id, engine_policy_ref=engine_policy_ref,
        engine_run_binding=engine_run_binding)

    def terminal(kind: str, value: Any) -> None:
        nonlocal terminal_queued
        if not terminal_queued:
            terminal_queued = True
            queue.put_nowait((kind, value, 0))

    def cancel_pump() -> None:
        if pumps and not pumps[0].done():
            pumps[0].cancel()

    def refuse(exc: _ACPStreamBudgetExceeded) -> None:
        nonlocal budget_error
        if budget_error is None:
            budget_error = exc
            terminal('error', exc)
            # Deferred lookup also handles an eager task factory: ownership is
            # registered before the loop can run this cancellation callback.
            loop.call_soon(cancel_pump)

    def on_update(update: dict) -> None:
        nonlocal pending_bytes
        if budget_error is not None or terminal_queued:
            return
        if agent_events is not None:
            agent_events.note(update)
        activity = _sanitize_acp_activity(update)
        if activity is not None:
            now = time.monotonic()
            previous = last_activity_at.get(activity.kind)
            if previous is None or now - previous >= _ACP_ACTIVITY_INTERVAL_SECONDS:
                if queue.qsize() >= _ACP_PENDING_EVENTS:
                    refuse(budget.exceeded('pending_events'))
                    return
                queue.put_nowait(('activity', activity, 0))
                last_activity_at[activity.kind] = now
        message = _extract_acp_message_text(update)
        thought = None if message is not None else _extract_acp_reasoning_text(update)
        text = message if message is not None else thought
        if text is None:
            return
        kind = 'message_text' if message is not None else 'thought_text'
        try:
            size = budget.admit(kind, text, pending_events=queue.qsize(), pending_bytes=pending_bytes)
        except _ACPStreamBudgetExceeded as exc:
            refuse(exc)
            return
        pending_bytes += size
        queue.put_nowait((kind, text, size))

    async def drive_query() -> None:
        try:
            async with aclosing(client.query_stream(prompt)) as chunks:
                async for _ in chunks:
                    pass  # Callback forwarding is authoritative; do not duplicate it.
        except asyncio.CancelledError as exc:
            if budget_error is None:
                terminal('error', exc)
            raise
        except BaseException as exc:
            terminal('error', exc)
        else:
            terminal('end', _ACP_STREAM_END)

    pump: asyncio.Task | None = None
    try:
        set_callback(on_update)
        drive = drive_query()
        try:
            pump = asyncio.create_task(drive)
        except BaseException:
            drive.close()
            raise
        pumps.append(pump)
        while True:
            item_type, value, size = await queue.get()
            pending_bytes -= size
            if item_type == 'end':
                outcome = 'completed'
                break
            if item_type == 'error':
                if isinstance(value, _ACPStreamBudgetExceeded):
                    budget.finish_error(value)
                raise value
            if item_type != 'activity':
                budget.delivered(item_type, value)
            trace.note(item_type, value)
            yield item_type, value
    finally:
        trace.submit(outcome=outcome)
        detach_engine_events()
        try:
            set_callback(None)
        except Exception as exc:
            logger.warning('ACP update callback cleanup failed: %s', public_exception_summary(exc))
        if pump is not None:
            if not pump.done():
                pump.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await pump


_SAFE_POOL_STATE_FIELDS = (
    "closed",
    "idle",
    "active",
    "checking",
    "closing",
    "unreaped",
    "creating",
    "total_open",
    "total_reserved",
    "available_capacity",
    "waiting",
    "claimed_sessions",
    "keepalive_running",
    "oldest_idle_seconds",
    "oldest_connection_age_seconds",
)
_SAFE_POOL_COUNTER_FIELDS = (
    "acquisitions_total",
    "created_total",
    "created_by_reason",
    "creation_failures_total",
    "disconnect_failures_total",
    "cleanup_retries_total",
    "reused_total",
    "exact_session_hits",
    "cross_session_reuses",
    "fresh_total",
    "resume_attempts",
    "resume_successes",
    "resume_failures",
    "health_check_failures",
    "keepalive_runs",
    "keepalive_failures",
    "keepalive_loop_errors",
    "waiters_total",
    "acquire_timeouts_total",
    "waiters_cancelled_total",
    "capacity_rebalances_total",
    "peak_total_open",
    "peak_total_reserved",
    "evictions",
)
_SAFE_POOL_POLICY_FIELDS = (
    "pool_max_connections",
    "pool_acquire_timeout",
    "pool_idle_timeout",
    "pool_keepalive_interval",
    "pool_max_age",
    "pool_max_uses",
    "pool_cross_session_reuse",
    "startup_attempts",
)

_CREDENTIAL_IDENTITY_ENV_KEYS = (
    "ANTHROPIC_API_KEY",
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
    "GEMINI_API_KEY",
    "GEMINI_CLI_HOME",
    "GOOGLE_API_KEY",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "OPENAI_API_KEY",
    "OPENCODE_API_KEY",
    "XDG_CONFIG_HOME",
)

_CREDENTIAL_VALUE_ENV_KEYS = (
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENAI_API_KEY",
    "OPENCODE_API_KEY",
)

# Platform roots used by CLI profile defaults. These are identity inputs,
# not evidence that the provider authenticated or read any particular file.
_CREDENTIAL_DEFAULT_ROOT_ENV_KEYS = (
    "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
    "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
)
_CREDENTIAL_LAUNCH_ENV_KEYS = tuple(dict.fromkeys(
    (*_CREDENTIAL_IDENTITY_ENV_KEYS, *_CREDENTIAL_DEFAULT_ROOT_ENV_KEYS)
))


def _parse_bool_env(name: str, *, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(
        f"{name} must be one of: 1, 0, true, false, yes, no, on, off"
    )


def _ensure_acp_cwd(cwd: str | None) -> None:
    """Create the ACP working directory when it is missing.

    ``ACP_CWD`` names the directory the CLI subprocess is spawned in. When the
    host's data tree is cleaned (``data/acp_cwd`` removed with the rest of
    ``data/``) the setting still points at the old path and, on Windows, every
    spawn fails at once with ``NotADirectoryError`` (WinError 267) before the
    model runs a single token - 2026-09-16 21:10 production incident. The
    directory carries no state, so recreating it is always safe. A path that
    exists but is not a directory, or that cannot be created, is reported once
    per call as a warning naming the setting; the config is left unchanged so
    the failure stays visible instead of silently changing the CLI's root.
    """
    if not cwd:
        return
    path = Path(cwd)
    try:
        if path.is_dir():
            return
        path.mkdir(parents=True, exist_ok=True)
        logger.info("ACP_CWD created: the working directory did not exist")
    except OSError as exc:
        logger.warning(
            "ACP_CWD is not a usable directory (%s); CLI subprocess spawn will fail",
            type(exc).__name__,
        )


@dataclass(frozen=True, slots=True, repr=False)
class _NativePermissionBinding:
    """One private, construction-time application permission policy.

    Copying a request or an Agent must retain this identity and callback as one
    unit.  In particular, a callable object's deepcopy must not create a new
    policy behind an existing connection-pool key.
    """

    handler: Any
    timeout: float
    token: str

    def __repr__(self) -> str:
        return "<private native permission policy>"

    def __deepcopy__(self, memo):
        memo[id(self)] = self
        return self


def _validate_native_permission_handler(handler: Any) -> None:
    if handler is None:
        return

    def actual_async_function(candidate: Any) -> bool:
        if type(candidate) is MethodType:
            candidate = candidate.__func__
        return (
            type(candidate) is FunctionType
            and type(candidate.__code__) is CodeType
            and bool(candidate.__code__.co_flags & inspect.CO_COROUTINE)
        )

    try:
        implementation = handler
        while type(implementation) is partial:
            implementation = implementation.func
        valid = actual_async_function(implementation) or (
            callable(implementation)
            and actual_async_function(
                inspect.getattr_static(type(implementation), "__call__", None),
            )
        )
    except Exception:
        valid = False
    if not valid:
        # TypeError avoids wrapping the private callback in a Pydantic input
        # diagnostic.  Do not interpolate the callback or its exception here.
        raise TypeError("Native permission handler must be asynchronous")


def _validate_native_permission_timeout(timeout: Any) -> float:
    try:
        valid = (
            type(timeout) in (int, float)
            and math.isfinite(timeout)
            and 0 < timeout <= 300
        )
    except (OverflowError, TypeError, ValueError):
        valid = False
    if not valid:
        raise TypeError("Native permission handler timeout must be within (0, 300]")
    return float(timeout)


def _native_permission_binding(handler: Any, timeout: float) -> _NativePermissionBinding | None:
    _validate_native_permission_handler(handler)
    if handler is None:
        return None
    timeout = _validate_native_permission_timeout(timeout)
    return _NativePermissionBinding(handler, timeout, uuid.uuid4().hex)


class ACPSettingsSnapshot(BaseModel):
    """Immutable ACP policy captured while its owning Agent environment is active."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str
    model: str
    pool_size: int
    pool_max_connections: int
    pool_acquire_timeout: float
    pool_idle_timeout: float
    pool_keepalive_interval: float
    timeout_connect: float
    timeout_prompt: float
    timeout_stream: float
    pool_max_age: float
    pool_max_uses: int
    pool_cross_session_reuse: bool
    cwd: str
    inherit_parent_env: bool
    additional_directories: tuple[str, ...]
    mcp_servers_json: tuple[SecretStr, ...] = Field(repr=False, exclude=True)
    auto_approve_permissions: bool = True
    enable_fallback: bool = False
    max_retries: int = 3
    retry_base_delay: float = 1.0
    max_turns: int | None = None
    show_thoughts: bool = True
    extra_args: tuple[str, ...] = ()
    extra_env_items: tuple[tuple[str, SecretStr], ...] = Field(
        default=(),
        repr=False,
        exclude=True,
    )
    config_source: str = "adapter-construction"
    credential_source: str = "provider-cli-profile"
    credential_ref: str = Field(default="", repr=False)
    config_ref: str = ""
    _native_permission_binding: _NativePermissionBinding | None = PrivateAttr(default=None)

    @classmethod
    def capture(
        cls,
        *,
        provider: str,
        model: str,
        extra_env: dict[str, str] | None = None,
        config_source: str = "adapter-construction",
        native_permission_handler: Any = None,
        permission_handler_timeout: float = 30.0,
    ) -> "ACPSettingsSnapshot":
        binding = _native_permission_binding(
            native_permission_handler, permission_handler_timeout,
        )
        # Leave explicit values to SoulACP's Boolean parser.
        host_defaults: dict[str, Any] = {}
        if os.environ.get("ACP_AUTO_APPROVE") in (None, ""):
            host_defaults["auto_approve_permissions"] = False
        config = ACPConfig.from_env(
            provider=provider,
            model=model,
            extra_env=dict(extra_env or {}),
            **host_defaults,
        )
        _ensure_acp_cwd(config.cwd)
        mcp_servers_json = tuple(
            SecretStr(json.dumps(server, sort_keys=True, separators=(",", ":")))
            for server in config.mcp_servers
        )
        launch_env = dict(config.extra_env)
        # Capture empty values too. Missing controls stay missing in this
        # immutable mapping, rather than being re-read from a later import.
        for key in _AGENT_PROVIDER_ENV_KEYS:
            value = get_subprocess_environment_value(launch_env, key)
            if value is None:
                value = get_subprocess_environment_value(os.environ, key)
            if value is not None:
                update_subprocess_environment(launch_env, {key: value})
        default_environment = build_subprocess_environment(config.inherit_parent_env)
        for key in _CREDENTIAL_LAUNCH_ENV_KEYS:
            value = get_subprocess_environment_value(launch_env, key)
            if value is None:
                source = os.environ if key in _CREDENTIAL_IDENTITY_ENV_KEYS else default_environment
                value = get_subprocess_environment_value(source, key)
            if value is not None:
                update_subprocess_environment(launch_env, {key: value})
        # General HOME/platform roots do not mean environment/API authentication.
        credential_source = "environment" if any(
            get_subprocess_environment_value(launch_env, key) for key in _CREDENTIAL_IDENTITY_ENV_KEYS
        ) else "provider-cli-profile"
        # An API key that was absent when the Agent was loaded must not appear
        # later in an already captured CLI launch environment.
        for key in _CREDENTIAL_VALUE_ENV_KEYS:
            launch_env.setdefault(key, "")
        credential_ref = opaque_runtime_ref((
            "credential-env-v2", config.provider, config.cwd,
            tuple((key, get_subprocess_environment_value(launch_env, key))
                  for key in _CREDENTIAL_LAUNCH_ENV_KEYS),
        ), digest_size=12)
        extra_env_items = tuple(
            (key, SecretStr(value))
            for key, value in sorted(launch_env.items())
        )
        identity_material = (
            config.provider,
            config.model,
            config.pool_size,
            config.pool_max_connections,
            config.pool_acquire_timeout,
            config.pool_idle_timeout,
            config.pool_keepalive_interval,
            config.timeout_connect,
            config.timeout_prompt,
            config.timeout_stream,
            config.pool_max_age,
            config.pool_max_uses,
            config.pool_cross_session_reuse,
            config.cwd,
            config.inherit_parent_env,
            tuple(config.additional_directories),
            tuple(item.get_secret_value() for item in mcp_servers_json),
            config.auto_approve_permissions,
            config.enable_fallback,
            config.max_retries,
            config.retry_base_delay,
            config.max_turns,
            tuple(config.extra_args),
            tuple(
                (key, value.get_secret_value())
                for key, value in extra_env_items
            ),
            credential_ref,
        )
        if binding is not None:
            identity_material += (
                "native-permission-policy-v1", binding.token, binding.timeout,
            )
        config_ref = opaque_runtime_ref(identity_material, digest_size=12)
        snapshot = cls(
            provider=config.provider,
            model=config.model,
            pool_size=config.pool_size,
            pool_max_connections=config.pool_max_connections,
            pool_acquire_timeout=config.pool_acquire_timeout,
            pool_idle_timeout=config.pool_idle_timeout,
            pool_keepalive_interval=config.pool_keepalive_interval,
            timeout_connect=config.timeout_connect,
            timeout_prompt=config.timeout_prompt,
            timeout_stream=config.timeout_stream,
            pool_max_age=config.pool_max_age,
            pool_max_uses=config.pool_max_uses,
            pool_cross_session_reuse=config.pool_cross_session_reuse,
            cwd=config.cwd,
            inherit_parent_env=config.inherit_parent_env,
            additional_directories=tuple(config.additional_directories),
            mcp_servers_json=mcp_servers_json,
            auto_approve_permissions=config.auto_approve_permissions,
            enable_fallback=config.enable_fallback,
            max_retries=config.max_retries,
            retry_base_delay=config.retry_base_delay,
            max_turns=config.max_turns,
            show_thoughts=_parse_bool_env("SHOW_THOUGHTS", default=True),
            extra_args=tuple(config.extra_args),
            extra_env_items=extra_env_items,
            config_source=config_source,
            credential_source=credential_source,
            credential_ref=credential_ref,
            config_ref=config_ref,
        )
        snapshot._native_permission_binding = binding
        return snapshot

    def ref_for(self, provider: str, model: str) -> str:
        return opaque_runtime_ref(
            (self.config_ref, provider, model),
            digest_size=12,
        )

    def build_config(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
    ) -> ACPConfig:
        # The directory may have been removed after capture (a data-tree clean while
        # the host runs): re-create it for every config the pool spawns from.
        _ensure_acp_cwd(self.cwd)
        permission_kwargs: dict[str, Any] = {}
        binding = self._native_permission_binding
        if binding is not None:
            sdk_fields = getattr(ACPConfig, "__dataclass_fields__", {})
            if not {"permission_handler", "permission_handler_timeout"} <= sdk_fields.keys():
                raise RuntimeError("Installed SoulACP does not support native permission handlers")
            permission_kwargs = {
                "permission_handler": binding.handler,
                "permission_handler_timeout": binding.timeout,
            }
        return ACPConfig(
            provider=provider or self.provider,
            model=model or self.model,
            pool_size=self.pool_size,
            pool_max_connections=self.pool_max_connections,
            pool_acquire_timeout=self.pool_acquire_timeout,
            pool_idle_timeout=self.pool_idle_timeout,
            pool_keepalive_interval=self.pool_keepalive_interval,
            timeout_connect=self.timeout_connect,
            timeout_prompt=self.timeout_prompt,
            timeout_stream=self.timeout_stream,
            pool_max_age=self.pool_max_age,
            pool_max_uses=self.pool_max_uses,
            pool_cross_session_reuse=self.pool_cross_session_reuse,
            cwd=self.cwd,
            inherit_parent_env=self.inherit_parent_env,
            additional_directories=list(self.additional_directories),
            mcp_servers=[
                json.loads(item.get_secret_value())
                for item in self.mcp_servers_json
            ],
            auto_approve_permissions=self.auto_approve_permissions,
            enable_fallback=self.enable_fallback,
            max_retries=self.max_retries,
            retry_base_delay=self.retry_base_delay,
            max_turns=self.max_turns,
            extra_args=list(self.extra_args),
            extra_env={
                key: value.get_secret_value()
                for key, value in self.extra_env_items
            },
            **permission_kwargs,
        )


class _PrivateSubprocessEnvironment(dict[str, str]):
    """An effective child environment must never expand through debug repr."""

    def __init__(self, values=(), *, absent_credential_keys=()):
        super().__init__(values)
        self.absent_credential_keys = tuple(absent_credential_keys)

    def __repr__(self) -> str:
        return "<private materialized subprocess environment>"

    __str__ = __repr__

    def copy(self):
        return type(self)(self, absent_credential_keys=self.absent_credential_keys)


def _materialize_client_config(config: ACPConfig, snapshot: ACPSettingsSnapshot) -> ACPConfig:
    """Inherit once per physical client, then restore frozen control presence.

    The public snapshot and pool keep the user's inheritance policy. This
    derived config carries its complete effective launch environment, so the
    connector must not inherit it a second time at connect/resume. PATH, auth
    and other parent values still follow the original SDK environment policy.
    """
    environment = build_subprocess_environment(config.inherit_parent_env)
    update_subprocess_environment(environment, config.extra_env)
    captured = {key: value.get_secret_value() for key, value in snapshot.extra_env_items}
    controls = set((*_AGENT_PROVIDER_ENV_KEYS, *_CREDENTIAL_LAUNCH_ENV_KEYS))
    for key in tuple(environment):
        if (key.upper() if os.name == "nt" else key) in controls:
            environment.pop(key)
    update_subprocess_environment(environment, {
        key: captured[key] for key in controls if key in captured
    })
    # Host HTTP and Telegram credentials belong to SoulBot, even when an
    # explicit adapter configuration supplies them.
    for key in tuple(environment):
        name = key.upper() if os.name == "nt" else key
        if name in {"SOULBOT_API_KEY", "TELEGRAM_BOT_TOKEN"}:
            del environment[key]
    derived = replace(config, inherit_parent_env=False, extra_env=environment)
    # ACPConfig validates and copies mappings into an ordinary dict. Restore
    # the private repr only after that validation, keeping the same values.
    derived.extra_env = _PrivateSubprocessEnvironment(derived.extra_env,
        absent_credential_keys=tuple(key for key in _CREDENTIAL_LAUNCH_ENV_KEYS if key not in captured))
    return derived


class _CredentialEnvironmentMixin:
    """Filter only captured absences at existing SDK env hooks, then delegate.

    The SDK minimal environment can reintroduce platform roots after physical
    client construction. No spawn, OTel or cancellation implementation lives
    here. Adapters without these hooks keep their existing launch behavior.
    """

    def _credential_spawn_environment(self, environment):
        absent = set(getattr(self.config.extra_env, "absent_credential_keys", ()))
        if not absent:
            return environment
        return _PrivateSubprocessEnvironment({key: value for key, value in environment.items()
            if (key.upper() if os.name == "nt" else key) not in absent}, absent_credential_keys=absent)

    async def _spawn_async_subprocess(self, cmd, env):
        return await super()._spawn_async_subprocess(cmd, self._credential_spawn_environment(env))

    async def _spawn_popen(self, cmd, env, kwargs):
        return await super()._spawn_popen(cmd, self._credential_spawn_environment(env), kwargs)


@dataclass(frozen=True, slots=True)
class _PoolDescriptor:
    provider: str
    model: str
    config_ref: str
    config_source: str
    credential_source: str



@dataclass(slots=True)
class _RetiringPool:
    pool: ACPConnectionPool
    owner_loop: asyncio.AbstractEventLoop | None
    descriptor: _PoolDescriptor | tuple[str, str] | None
    error_kind: str = ''


def _session_ref(session_id: str | None) -> str:
    """Return a stable, non-reversible per-process reference for a session id."""
    return opaque_runtime_ref(session_id)


def _acp_session_model_selection(client: Any) -> tuple[str | None, str]:
    """Read the ACP session's advertised model selection without guessing.

    ACP does not currently expose a response-model field. A session config
    option is therefore useful selection evidence, but it must remain distinct
    from ``gen_ai.response.model``.
    """
    options = getattr(client, "session_config_options", None)
    if not isinstance(options, list):
        return None, "not_advertised"
    model_option = next(
        (
            option
            for option in options
            if isinstance(option, dict)
            and option.get("type") == "select"
            and (
                option.get("category") == "model"
                or option.get("id") in {"model", "models"}
            )
        ),
        None,
    )
    if model_option is None:
        return None, "not_advertised"
    selected = model_option.get("currentValue")
    if not isinstance(selected, str) or not selected.strip():
        return None, "malformed"
    return selected.strip(), "advertised_selected"


_UNSCOPED_APP = object()


def _provider_session_owner(
    agent_name: str,
    user_id: Any,
    soulbot_session_id: Any,
    *,
    app_name: Any = _UNSCOPED_APP,
    lifecycle_id: Any = "",
) -> str | None:
    """Return an opaque conversation owner; only omitted App retains the legacy API.

    A known App never reads or clears the ambiguous pre-App mapping. Explicitly
    incomplete scoped identities disable reuse instead of falling back to it.
    """
    if not isinstance(user_id, str) or not user_id:
        return None
    if app_name is not _UNSCOPED_APP:
        if any(not isinstance(value, str) or not value for value in
               (app_name, agent_name, soulbot_session_id)):
            return None
        identity = [app_name, agent_name, user_id, soulbot_session_id]
        version = "v2"
        if not isinstance(lifecycle_id, str):
            return None
        if lifecycle_id:
            try:
                valid = str(uuid.UUID(lifecycle_id)) == lifecycle_id
            except ValueError:
                valid = False
            if not valid:
                return None
            identity.append(lifecycle_id)
            version = "v3"
    elif lifecycle_id != "":
        # A generation requires its complete App scope, never a legacy key.
        return None
    elif not isinstance(soulbot_session_id, str) or not soulbot_session_id:
        # Compatibility for direct ACPLlm callers that predate conversation
        # metadata. Runner-backed requests always take the isolated path below.
        return f"{agent_name}:{user_id}" if agent_name else user_id
    else:
        identity = [agent_name, user_id, soulbot_session_id]
        version = "v1"
    canonical = json.dumps(
        identity,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    try:
        encoded = canonical.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return f"soulbot-session:{version}:{hashlib.sha256(encoded).hexdigest()}"


def _pool_ref(pool_key: str) -> str:
    """Return a process-local opaque reference for a pool registry key."""
    return opaque_runtime_ref(pool_key)


def _structured_acp_failure(
    exc: BaseException,
    *,
    provider: str,
    model: str,
    prompt_started: bool = False,
) -> tuple[str, str, dict[str, Any], bool] | None:
    """Map soulacp lifecycle exceptions to safe, non-replayable outcomes.

    The returned boolean controls whether provider fallback is allowed. Response
    lifecycle failures may have executed tools or other side effects, so they
    fail closed instead of replaying the prompt against another provider.
    """
    details: dict[str, Any] = {
        "provider": provider,
        "model": model,
    }
    try:
        partial_output = getattr(exc, "partial_output", "")
    except Exception:
        partial_output = None  # An unreadable outcome must not authorize replay.
    if isinstance(partial_output, str):
        details["partial_output_chars"] = len(partial_output)

    if isinstance(exc, _ACPStreamBudgetExceeded):
        details.update(exc.details, error_class='host_typed_stream_budget', request_may_have_started=True)
        return ('ACP_RESPONSE_BUDGET_EXCEEDED',
            'ACP typed stream exceeded the Host response budget; request was not replayed', details, False)

    if isinstance(exc, _ACPPoolCleanupPending):
        details.update(error_class='pool_cleanup_pending', request_may_have_started=False)
        return ('ACP_POOL_CLEANUP_PENDING', 'ACP pool cleanup is incomplete; retry cleanup before requesting a new transport',
            details, False)

    if isinstance(exc, ACPAuthenticationError):
        details.update(
            error_class="explicit_authentication_failed",
            request_may_have_started=prompt_started,
        )
        return (
            "ACP_AUTHENTICATION_FAILED",
            "Explicit ACP authentication failed; automatic retry and fallback are disabled",
            details,
            False,
        )

    if (
        isinstance(exc, ACPPoolAcquireTimeoutError)
        and not prompt_started
        and isinstance(partial_output, str)
        and not partial_output
    ):
        details.update(
            timeout_seconds=float(exc.timeout),
            request_may_have_started=False,
        )
        stats = exc.stats if isinstance(exc.stats, dict) else {}
        for key in (
            "idle",
            "active",
            "creating",
            "total_open",
            "total_reserved",
            "max_connections",
            "available_capacity",
            "waiting",
            "claimed_sessions",
        ):
            value = stats.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                details[key] = value

        available_capacity = details.get("available_capacity")
        if available_capacity is None:
            total_reserved = details.get("total_reserved")
            max_connections = details.get("max_connections")
            if isinstance(total_reserved, (int, float)) and isinstance(
                max_connections, (int, float)
            ):
                available_capacity = max(0, max_connections - total_reserved)
                details["available_capacity"] = available_capacity

        claimed_sessions = details.get("claimed_sessions", 0)
        if (
            isinstance(available_capacity, (int, float))
            and available_capacity > 0
            and isinstance(claimed_sessions, (int, float))
            and claimed_sessions > 0
        ):
            details["wait_reason"] = "session_contention"
            message = (
                f"ACP Provider session remained busy for {exc.timeout:g}s; "
                "request was not sent"
            )
        elif available_capacity == 0:
            details["wait_reason"] = "physical_capacity"
            message = (
                f"ACP connection pool capacity wait exceeded {exc.timeout:g}s; "
                "request was not sent"
            )
        else:
            details["wait_reason"] = "pool_wait"
            message = (
                f"ACP connection pool wait exceeded {exc.timeout:g}s; "
                "request was not sent"
            )
        return (
            "ACP_POOL_ACQUIRE_TIMEOUT",
            message,
            details,
            True,
        )

    if isinstance(exc, ACPPromptTimeoutError):
        details.update(
            error_class="prompt_deadline_exceeded",
            timeout_seconds=float(exc.timeout),
            request_may_have_started=True,
        )
        return (
            "ACP_PROMPT_TIMEOUT",
            f"ACP prompt deadline exceeded {exc.timeout:g}s; request was not replayed",
            details,
            False,
        )

    if isinstance(exc, ACPStreamTimeoutError):
        details.update(
            error_class="stream_inactivity_timeout",
            timeout_seconds=float(exc.timeout),
            request_may_have_started=True,
        )
        return (
            "ACP_STREAM_TIMEOUT",
            f"ACP stream had no activity for {exc.timeout:g}s; request was not replayed",
            details,
            False,
        )

    if isinstance(exc, ACPRequestOutcomeUnknownError):
        details.update(
            error_class="transport_outcome_unknown",
            request_may_have_started=True,
            recovery_action="continue_same_session",
        )
        return (
            "ACP_OUTCOME_UNKNOWN",
            "ACP transport failed after the request may have started. The request was "
            "not replayed because writes may already have completed; inspect task "
            "state, then continue in the same SoulBot session.",
            details,
            False,
        )

    if isinstance(exc, ACPPartialResponseError):
        details.update(
            error_class="partial_response_interrupted",
            request_may_have_started=True,
        )
        return (
            "ACP_PARTIAL_RESPONSE",
            "ACP response failed after partial output; request was not replayed",
            details,
            False,
        )

    if isinstance(exc, CodexPermissionConfigError):
        details.update(
            error_class="permission_configuration",
            permission_state=exc.permission_state,
            request_may_have_started=False,
        )
        return (
            exc.public_code,
            "Codex permission settings are unsupported or unconfirmed; no prompt was sent",
            details,
            False,
        )

    if isinstance(exc, ACPProtocolError):
        details.update(
            error_class="protocol_lifecycle_error",
            request_may_have_started=True,
        )
        return (
            "ACP_PROTOCOL_ERROR",
            "ACP returned an invalid response lifecycle; request was not replayed",
            details,
            False,
        )

    if (
        prompt_started
        or not isinstance(partial_output, str)
        or partial_output
        or isinstance(exc, ACPResponseError)
    ) and not (isinstance(exc, RPCError) and exc.method == "session/prompt"):
        # Entering the connector prompt method is conservative phase evidence.
        # No visible text does not prove that a native tool has not already run.
        details.update(
            error_class="transport_outcome_unknown",
            request_may_have_started=True,
            recovery_action="continue_same_session",
        )
        return (
            "ACP_OUTCOME_UNKNOWN",
            "ACP prompt outcome is unknown. The request was not replayed because writes "
            "may already have completed; inspect task state before continuing.",
            details,
            False,
        )

    return None


def _fallback_failure_response(
    exc: Exception, *, provider: str, model: str, prompt_started: bool,
    phase: str, streamed_partial_chars: int = 0,
) -> LlmResponse:
    """Keep the actual fallback attempt's public lifecycle outcome authoritative."""
    structured = _structured_acp_failure(
        exc, provider=provider, model=model, prompt_started=prompt_started,
    )
    if structured is not None:
        code, message, details, _ = structured
    elif isinstance(exc, RPCError) and exc.method == "session/prompt":
        # Match the primary adapter's prompt-RPC boundary without replaying it.
        # No provider text or partial body is copied into durable error details.
        try:
            partial = getattr(exc, "partial_output", "")
        except Exception:
            partial = None
        code, message = "ACP_PROMPT_INTERRUPTED", public_exception_summary(exc)
        details = {"provider": provider, "model": model,
            "error_class": "prompt_rpc_error", "rpc_error_code": exc.code,
            "rpc_method": "session/prompt", "request_may_have_started": True,
            "recovery_action": "inspect_task_state_before_continuing"}
        if isinstance(partial, str):
            details["partial_output_chars"] = len(partial)
        signal = classify_supply(getattr(exc, "message", None), rpc_code=exc.code)
        if signal:
            details.update(signal)
    else:
        # Only known pre-prompt failures reach this branch. Unknown/partial
        # prompt outcomes have already failed closed in the common classifier.
        code, message = "ACP_ERROR", public_exception_summary(exc)
        details = {"provider": provider, "model": model,
            "error_class": "pre_prompt_failure", "request_may_have_started": False,
            "partial_output_chars": 0}
    details = {**details, "attempt": "fallback", "phase": phase,
        "streamed_partial_chars": streamed_partial_chars}
    return LlmResponse(error_code=code, error_message=message, error_details=details)


_RELOGIN_COMMANDS = {
    "claude": "claude login",
    "gemini": "gemini auth",
    "opencode": "opencode auth login",
    "openclaw": "openclaw login",
    "cursor": "cursor login",
}


def _enrich_auth_error(error_msg: str, model: str, classify_text: str | None = None) -> str:
    """Append a re-login hint if the error looks like an auth failure.

    ``classify_text`` carries the raw provider message when ``error_msg`` is the
    privacy-formatted form. Classification must never depend on text that
    redaction can empty out.
    """
    lower = (classify_text if classify_text is not None else error_msg).lower()
    if not any(kw in lower for kw in _AUTH_KEYWORDS):
        return error_msg
    try:
        cmd = _RELOGIN_COMMANDS.get(resolve_provider(model))
    except Exception:
        cmd = None
    if not cmd:
        # An unrecognised model must not be handed someone else's login command.
        return f"{error_msg}  [Hint: authentication may have expired — re-authenticate with your provider CLI]"
    return f"{error_msg}  [Hint: authentication may have expired. Run `{cmd}` to re-authenticate]"


def _error_kind(exc: BaseException) -> str:
    """Low-cardinality classification safe to record in telemetry.

    Provider message text is read here but never returned — only the bucket.
    """
    if is_context_overflow(exc):
        return "context_overflow"
    if any(kw in (getattr(exc, "message", "") or "").lower() for kw in _AUTH_KEYWORDS):
        return "auth"
    code = getattr(exc, "code", None)
    if isinstance(code, int) and not isinstance(code, bool):
        return f"rpc{code}"
    return type(exc).__name__


def _extract_function_call(text: str) -> dict | None:
    """Extract a ``{"function_call": ...}`` JSON object from *text*.

    Uses a find-then-parse strategy: locate ``"function_call"`` in the text,
    walk back to the enclosing ``{``, then let Python's JSON decoder consume
    exactly one object. The decoder handles braces inside strings and rejects
    duplicate keys and non-standard numeric constants.
    """
    marker = '"function_call"'
    idx = text.find(marker)
    if idx == -1:
        return None

    # Walk backward to find the opening brace
    start = text.rfind("{", 0, idx)
    if start == -1:
        return None

    try:
        obj, _ = raw_decode_strict(text, start)
    except (RecursionError, TypeError, ValueError):
        return None
    if not isinstance(obj, dict):
        return None
    function_call = obj.get("function_call")
    if not isinstance(function_call, dict) or not isinstance(
        function_call.get("name"),
        str,
    ):
        return None
    arguments = function_call.get("arguments", function_call.get("args", {}))
    if not isinstance(arguments, dict):
        return None
    if (
        "arguments" in function_call
        and "args" in function_call
        and function_call["arguments"] != function_call["args"]
    ):
        return None
    return obj


def _with_claude_system_prompt(
    params: dict[str, Any],
    system_prompt: str,
) -> dict[str, Any]:
    """Add Claude Agent ACP's trusted session-level system prompt metadata."""
    if not system_prompt:
        return params
    normalized = copy.deepcopy(params)
    meta = normalized.get("_meta")
    if not isinstance(meta, dict):
        meta = {}
        normalized["_meta"] = meta
    meta["systemPrompt"] = {
        "type": "preset",
        "preset": "claude_code",
        "append": system_prompt,
    }
    return normalized


def _with_codex_system_prompt(params: dict[str, Any], system_prompt: str) -> dict[str, Any]:
    """Carry stable Host policy in Codex's advertised append-instruction role."""
    if type(system_prompt) is not str or not system_prompt:
        raise ACPProtocolError("Codex Host policy must be non-empty text")
    normalized = copy.deepcopy(params)
    normalized["systemPrompt"] = {
        "mode": "append",
        "content": [{"type": "text", "text": system_prompt}],
    }
    return normalized


def _require_codex_host_result_owner(
    bridge: ACPToolBridge,
    client: Any,
    session_id: str | None,
    results: list[ACPToolResult],
) -> None:
    """A cached Host result belongs to its exact native client and session."""
    if not results:
        return
    if not isinstance(session_id, str) or not session_id or client.session_id != session_id:
        raise ACPProtocolError("Codex Host results lost their native session")
    token = getattr(client, "_soulbot_mcp_token", None)
    if not isinstance(token, str) or not token:
        raise ACPProtocolError("Codex Host results lost their native registration")
    try:
        registration = bridge._get_registration(token)
    except (KeyError, RuntimeError):
        raise ACPProtocolError("Codex Host results lost their native registration") from None
    with registration.lock:
        if registration.client_ref is None or registration.client_ref() is not client:
            raise ACPProtocolError("Codex Host result registration owner changed")
        ids = [row.id for row in results]
        if len(ids) != len(set(ids)) or any(
            registration.session_by_call.get(call_id) != session_id for call_id in ids
        ):
            raise ACPProtocolError("Codex Host results belong to a different native client")


def _snapshot_extra_env_value(
    snapshot: ACPSettingsSnapshot | None,
    name: str,
) -> str | None:
    if snapshot is None:
        return None
    return next(
        (
            value.get_secret_value()
            for key, value in snapshot.extra_env_items
            if key == name
        ),
        None,
    )


def _claude_model_supports_adaptive_thinking(model: str) -> bool:
    match = _CLAUDE_ADAPTIVE_MODEL_RE.search(model)
    if match is None:
        return False
    if match.group(2) is None:
        return True
    version = (int(match.group(2)), int(match.group(3) or 0))
    return version >= (4, 6)


def _claude_reasoning_session_options(
    model: str,
    snapshot: ACPSettingsSnapshot | None,
) -> dict[str, Any] | None:
    """Request Claude's public reasoning summary when Provider policy allows."""
    if snapshot is None:
        return None

    raw_budget = _snapshot_extra_env_value(snapshot, "MAX_THINKING_TOKENS")
    if raw_budget is not None:
        try:
            budget = int(raw_budget)
        except ValueError:
            return None
        if budget <= 0:
            return None
        return {
            "type": "enabled",
            "budgetTokens": budget,
            "display": "summarized",
        }

    disable_adaptive = _snapshot_extra_env_value(
        snapshot,
        "CLAUDE_CODE_DISABLE_ADAPTIVE_THINKING",
    )
    if (disable_adaptive or "").strip().lower() in {"1", "true", "yes", "on"}:
        return None
    if not _claude_model_supports_adaptive_thinking(model):
        return None
    return {"type": "adaptive", "display": "summarized"}


def _with_claude_reasoning_display(
    params: dict[str, Any],
    thinking: dict[str, Any],
) -> dict[str, Any]:
    """Merge public reasoning display metadata without mutating caller input."""
    normalized = copy.deepcopy(params)
    meta = normalized.setdefault("_meta", {})
    if not isinstance(meta, dict):
        meta = {}
        normalized["_meta"] = meta
    claude_code = meta.setdefault("claudeCode", {})
    if not isinstance(claude_code, dict):
        claude_code = {}
        meta["claudeCode"] = claude_code
    options = claude_code.setdefault("options", {})
    if not isinstance(options, dict):
        options = {}
        claude_code["options"] = options
    existing = options.get("thinking")
    if isinstance(existing, dict) and existing.get("type") in {
        "adaptive",
        "enabled",
    }:
        options["thinking"] = {**existing, "display": "summarized"}
    else:
        options["thinking"] = copy.deepcopy(thinking)
    return normalized


def _claude_system_prompt_ref(system_prompt: str) -> str:
    """Return a non-reversible equality token for client-local policy state."""
    return hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()[:24]


def _engine_turn_policy(system_prompt: str, *, prompt_format: str = 'text') -> tuple[str | None, str]:
    """Exclude only validated clock/turn values, not arbitrary trusted instructions."""
    if prompt_format == 'aisp_host':
        from .aisp_prompt import policy_fingerprint
        return policy_fingerprint(system_prompt, _engine_turn_policy)
    blocks = []
    normalized = system_prompt
    for name in ('CURRENT TIME', 'EXECUTION CONTEXT'):
        matches = list(re.finditer(r'(?m)^\[' + name + r'\]\n(.*?)(?=\n\n|\Z)', system_prompt, re.S))
        if len(matches) != 1:
            return None, ''
        match = matches[0]
        body = match.group(1)
        if name == 'CURRENT TIME':
            try:
                datetime.fromisoformat(body)
            except ValueError:
                return None, ''
            replacement = '[CURRENT TIME]\n<runtime-clock>'
        else:
            rows = body.splitlines()
            pairs = [line.split(': ', 1) for line in rows]
            if any(len(pair) != 2 or not pair[1] for pair in pairs):
                return None, ''
            fields = dict(pairs)
            allowed = {'turn_id', 'cache_dir', 'cache_name', 'trace_id', 'session_id',
                       'origin_channel', 'entry_mode', 'user_language', 'requested_model'}
            if len(fields) != len(pairs) or not set(fields) <= allowed \
                    or not {'turn_id', 'cache_dir', 'cache_name', 'trace_id', 'session_id'} <= set(fields):
                return None, ''
            replacement = '[EXECUTION CONTEXT]\n' + '\n'.join(
                key + ': ' + ('<runtime-turn>' if key in {'turn_id', 'entry_mode'} else value)
                for key, value in pairs)
        blocks.append(match.group(0))
        normalized = normalized.replace(match.group(0), replacement, 1)
    if '[LOADED AISOP: engine_node.aisop.json]' in system_prompt:
        try:
            from soulrun import host as soulrun_host
            projection = soulrun_host.project_slim_policy(normalized, cache_dir=fields['cache_dir'],
                                                         entry_mode=fields.get('entry_mode'))
            if not isinstance(projection, dict) or not isinstance(projection.get('policy_text'), str) \
                    or not isinstance(projection.get('runtime_fragment'), str) \
                    or not re.fullmatch(r'[0-9a-f]{64}', str(projection.get('source_digest') or '')):
                return None, ''
            normalized = projection['policy_text']
            blocks.append(projection['runtime_fragment'])
        except Exception:
            return None, ''
    if '[EXECUTE ENGINE ENTRY]\n' not in system_prompt:
        return None, ''
    return hashlib.sha256(normalized.encode()).hexdigest(), '\n\n'.join(blocks)


@asynccontextmanager
async def _claude_system_prompt_scope(system_prompt: str | None):
    """Bind trusted Claude session metadata to the current async task."""
    token = _CLAUDE_SYSTEM_PROMPT.set(system_prompt)
    try:
        yield
    finally:
        _CLAUDE_SYSTEM_PROMPT.reset(token)


async def _ensure_claude_system_prompt(
    client: Any,
    session_id: str | None,
    system_prompt: str,
    *,
    preserve_session: bool = False,
    engine_policy_ref: str | None = None,
    source_policy_ref: str | None = None,
) -> None:
    """Require one Claude session to carry the current trusted policy.

    Claude Agent ACP accepts system metadata on ``session/resume`` but does not
    apply a changed append policy to the existing conversation. A normal turn
    must therefore rotate. A host-tool result turn preserves its exact session
    so cached MCP results cannot be detached from the call that produced them.
    """
    desired_ref = _claude_system_prompt_ref(system_prompt)
    if engine_policy_ref:
        actual_policy = source_policy_ref or _engine_turn_policy(system_prompt)[0]
        if actual_policy != engine_policy_ref:
            raise _ClaudeSystemPromptChanged
    if getattr(client, "_soulbot_system_prompt_ref", None) == desired_ref:
        return
    if preserve_session:
        if source_policy_ref is not None:
            raise ACPProtocolError("Trusted Host policy changed while native tool results are pending")
        return
    if engine_policy_ref:
        return  # Verified same-run native proof; only clock/turn values differ.
    if not isinstance(session_id, str) or not session_id:
        raise ACPProtocolError(
            "Claude session did not expose an ID for trusted system metadata"
        )
    raise _ClaudeSystemPromptChanged


def _guard_aisp_source(prepared, request):
    prepared.assert_source_unchanged(request)
    prepared.enforce_budget(request)


def _record_aisp_dispatch(prepared, request, span, provider_session_id):
    """Record the immutable adapter handoff, never a receipt of model execution."""
    if prepared is None:
        return
    _guard_aisp_source(prepared, request)
    attributes = prepared.measurement_attributes()
    attributes["soulbot.prompt.input_token_limit"] = getattr(request, "_input_token_limit", None) or 0
    attributes["soulbot.prompt.provider_session_ref"] = _session_ref(provider_session_id)
    span.add_event("soulbot.prompt.dispatch", attributes=attributes)


class ACPLlm(BaseLlm):
    """Adapter for LLMs via ACP CLI subprocesses with connection pooling.

    Supports multiple providers:
    - Claude (claude-acp/*) — via claude-code-acp CLI
    - Gemini (gemini-acp/*) — via gemini CLI
    - OpenCode (opencode-acp/*) — via opencode CLI
    - OpenClaw (openclaw/*) — via openclaw CLI (gateway-backed)
    - Cursor (cursor-cli/*) — via cursor-agent CLI (non-pooled)
    """

    _pools: ClassVar[dict[str, ACPConnectionPool]] = {}
    _pool_loops: ClassVar[
        dict[str, asyncio.AbstractEventLoop | None]
    ] = {}
    _pool_descriptors: ClassVar[dict[str, _PoolDescriptor | tuple[str, str]]] = {}
    _retiring_pools: ClassVar[dict[tuple[str, int], _RetiringPool]] = {}
    _pool_lock: ClassVar[threading.RLock] = threading.RLock()
    _provider_session_store: ClassVar[Optional[Any]] = None
    _settings_snapshot: ACPSettingsSnapshot = PrivateAttr()

    def model_post_init(self, _context: Any) -> None:
        provider = resolve_provider(self.model)
        self._settings_snapshot = ACPSettingsSnapshot.capture(
            provider=provider,
            model=self.model,
            extra_env=self._build_extra_env(),
        )

    def _settings_for_request(self, request: LlmRequest) -> ACPSettingsSnapshot:
        snapshot = getattr(request, "_runtime_model_settings", None)
        required = getattr(request, "_required_native_permission_binding", None)
        actual = (
            snapshot._native_permission_binding
            if isinstance(snapshot, ACPSettingsSnapshot)
            else None
        )
        if required is not None or actual is not None:
            if (
                not isinstance(snapshot, ACPSettingsSnapshot)
                or required is None
                or actual is not required
                or request.model != snapshot.model
                or self.model != snapshot.model
            ):
                raise RuntimeError("Native permission policy binding mismatch")
            try:
                provider_matches = resolve_provider(request.model) == snapshot.provider
            except Exception:
                provider_matches = False
            if not provider_matches:
                raise RuntimeError("Native permission policy binding mismatch")
        if isinstance(snapshot, ACPSettingsSnapshot):
            return snapshot
        return self._settings_snapshot

    @classmethod
    async def rotate_provider_session(
        cls,
        *,
        agent_name: str,
        user_id: Any,
        soulbot_session_id: Any,
        model: str,
        app_name: Any = _UNSCOPED_APP,
        lifecycle_id: Any = "",
    ) -> bool:
        """doc 18 H1: forget the stored provider session of one SoulBot conversation so the next prompt
        opens a fresh CLI session (empty context). Returns True when a store entry was cleared."""
        if not isinstance(model, str) or not any(
            re.fullmatch(pattern, model) for pattern in cls.supported_models()
        ):
            return False
        store = cls._provider_session_store
        owner = _provider_session_owner(agent_name, user_id, soulbot_session_id,
                                        app_name=app_name, lifecycle_id=lifecycle_id)
        if store is None or not owner:
            return False
        await store.clear(owner, resolve_provider(model))
        return True

    @classmethod
    async def retire_session_bindings(
        cls, *, app_name: str, user_id: str, soulbot_session_id: str,
        lifecycle_id: str, agent_names: set[str],
    ) -> bool:
        """Retire only one deleted Host generation; no native files are removed.

        Callers hold the registration/deletion fence. A lost clear response is
        accepted only after a public Store read confirms the mapping is absent.
        """
        from ..provider_session_lifecycle import retire_bindings

        store = cls._provider_session_store
        if store is None:
            return False
        owners = {_provider_session_owner(name, user_id, soulbot_session_id,
                    app_name=app_name, lifecycle_id=lifecycle_id) for name in agent_names}
        if not owners or None in owners:
            from ..provider_session_lifecycle import ProviderSessionRetirementError

            raise ProviderSessionRetirementError("Invalid provider conversation scope")
        await retire_bindings(store, owners=owners, providers=tuple(FALLBACK_MAP))
        return True

    @classmethod
    def set_provider_session_store(cls, store: Any) -> None:
        """Inject a ProviderSessionStore for ACP session reuse."""
        cls._provider_session_store = store

    @classmethod
    def supported_models(cls) -> list[str]:
        return [
            r"claude-acp/.*",
            r"codex-acp/.*",
            r"gemini-acp/.*",
            r"opencode-acp/.*",
            r"openclaw/.*",
            r"cursor-cli/.*",
        ]

    async def generate_content_async(
        self, llm_request: LlmRequest, *, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        from ..agents.invocation_context import HistoryTokenBudgetExceededError
        from ..events.event import Content

        # Set True on fatal subprocess exit (V8 OOM) so the final yield reports
        # ACP_CRASH and an optional Agent-owned recovery policy can decide what
        # to do. Ordinary Agents surface the terminal error unchanged.
        crashed = False
        # Track output progress across attempts.
        # A crash with ZERO progress (instant subprocess death, chunks=0) signals a
        # broken environment or a user killing children (Ctrl+C) — NOT a mid-run OOM
        # worth treating as mid-run progress. The flag remains structured evidence
        # for recovery policies and terminal diagnostics.
        progress_chars = 0
        source_request = llm_request
        # Reject an explicit policy mismatch before starting a bridge. Keep the
        # default settings selection at its original prepared-request boundary.
        candidate_snapshot = getattr(llm_request, "_runtime_model_settings", None)
        if getattr(llm_request, "_required_native_permission_binding", None) is not None or (
            isinstance(candidate_snapshot, ACPSettingsSnapshot)
            and candidate_snapshot._native_permission_binding is not None
        ):
            self._settings_for_request(llm_request)
        try:
            structured_prompt = is_aisp_request(llm_request)
        except Exception as exc:
            failure = prompt_failure(exc)
            if failure is None:
                raise
            yield failure
            return
        provider = resolve_provider(self.model)
        tool_schemas = (
            llm_request.get_tools_schema()
            if provider != "openclaw"
            else []
        )
        run_tools = None
        if provider == "codex" and structured_prompt and not tool_schemas:
            from . import soulrun_mcp
            try:
                run_tools = soulrun_mcp.for_request(llm_request, self.model, self._settings_for_request(llm_request))
            except Exception as exc:
                yield prompt_failure(exc) or LlmResponse(
                    error_code="ACP_PROTOCOL_ERROR", error_message="Unverified SoulRun tool binding",
                    error_details={"provider": provider, "request_may_have_started": False},
                )
                return
            if run_tools is not None:
                spec = run_tools.spec
                tool_schemas = [{"type": "function", "function": {
                    "name": spec.name, "description": spec.description, "parameters": spec.input_schema,
                }}]
        codex_native_host_tools = provider == "codex" and structured_prompt and bool(tool_schemas)
        native_host_tools = bool(tool_schemas) and (provider == "claude" or codex_native_host_tools)
        tool_bridge: ACPToolBridge | None = None
        tool_specs: tuple[ACPToolSpec, ...] = ()
        prepared = None
        if structured_prompt:
            prepare_options = {
                "skip_tools": provider == "openclaw" or native_host_tools,
                "bridge_tools": native_host_tools,
                "trusted_system_prompt": provider == "claude" or codex_native_host_tools,
                "model": self.model,
                "tool_schemas": tool_schemas,
            }
            if run_tools is not None:
                prepare_options["soulrun_transport"] = True
            try:
                prepared = prepare_payload(llm_request,
                    latest_user_only=provider == "claude" or codex_native_host_tools, **prepare_options)
                llm_request = prepared.binding_request(source_request)
            except Exception as exc:
                failure = prompt_failure(exc)
                if failure is None:
                    raise
                yield failure
                return
        if native_host_tools:
            if run_tools is not None:
                tool_specs = (run_tools.spec,)
                tool_bridge = soulrun_mcp.BRIDGE
            else:
                tool_specs = normalize_acp_tool_specs(
                    tool_schemas,
                    llm_request.tools_dict,
                )
                tool_bridge = get_acp_tool_bridge()
            await tool_bridge.ensure_started()

        skip_tools = provider == "openclaw" or tool_bridge is not None
        trusted_system_prompt = codex_native_host_tools or (
            provider == "claude" and bool(llm_request.system_instruction or tool_bridge is not None)
        )
        prompt = prepared.query if prepared is not None else self._build_prompt(
            llm_request,
            skip_tools=skip_tools,
            bridge_tools=tool_bridge is not None,
            trusted_system_prompt=trusted_system_prompt,
            # ACP session/prompt is one user-content channel, not a role-aware
            # history API. Claude keeps history in its provider session; sending
            # old role labels here would turn them into untrusted current text.
            latest_user_only=provider == "claude" or codex_native_host_tools,
        )
        completed_tool_results = (
            (prepared.native_results() if prepared is not None else self._latest_tool_results(llm_request))
            if tool_bridge is not None
            else []
        )
        request_agent_name = str(
            llm_request.metadata.get("agent_name")
            or getattr(self, "agent_name", "")
            or ""
        )
        settings_snapshot = self._settings_for_request(llm_request)
        codex_scope = None
        try:
            if codex_native_host_tools:
                codex_scope = (
                    id(asyncio.get_running_loop()), self.model,
                    settings_snapshot.ref_for(provider, self.model),
                    acp_toolset_fingerprint(request_agent_name, tool_specs),
                    prepared.trusted_sha256,
                )
                pool = self._get_codex_host_pool(
                    model=self.model,
                    agent_name=request_agent_name,
                    specs=tool_specs,
                    system_prompt=prepared.trusted_system,
                    bridge=tool_bridge,
                    settings_snapshot=settings_snapshot,
                    session_scope=codex_scope,
                )
            elif provider == "claude" and (
                trusted_system_prompt
                or _claude_reasoning_session_options(
                    self.model,
                    settings_snapshot,
                )
                is not None
            ):
                pool = self._get_claude_pool(
                    provider=provider,
                    model=self.model,
                    agent_name=request_agent_name,
                    specs=tool_specs,
                    system_prompt=(prepared.trusted_system if prepared is not None
                                   else llm_request.system_instruction or ""),
                    bridge=tool_bridge,
                    settings_snapshot=settings_snapshot,
                )
            else:
                pool = self._get_pool(settings_snapshot=settings_snapshot)
        except _ACPPoolCleanupPending as exc:
            code, message, details, _ = _structured_acp_failure(
                exc, provider=provider, model=self.model, prompt_started=False)
            yield LlmResponse(error_code=code, error_message=message, error_details=details)
            return

        def matches_codex_scope(client):
            return getattr(client, "_soulbot_codex_host_session_scope", None) == codex_scope

        claude_cached_results = provider == "claude" and prepared is not None and bool(completed_tool_results)
        session_id = None
        if codex_native_host_tools:
            session_id = tool_bridge.find_session_id(completed_tool_results, client_matches=matches_codex_scope)
        elif claude_cached_results:
            session_id = tool_bridge.find_session_id(completed_tool_results, client_matches=lambda _: True)
        elif tool_bridge is not None:
            session_id = tool_bridge.find_session_id(completed_tool_results)
        if codex_native_host_tools and completed_tool_results and session_id is None:
            yield LlmResponse(error_code="ACP_PROTOCOL_ERROR",
                error_message="Codex Host results lack their original policy and client",
                error_details={"provider": provider, "model": self.model,
                               "request_may_have_started": False})
            return

        if claude_cached_results and session_id is None:
            yield LlmResponse(error_code="ACP_PROTOCOL_ERROR",
                error_message="Claude Host results lack their original client and session",
                error_details={"provider": provider, "model": self.model,
                               "request_may_have_started": False})
            return

        user_id = llm_request.metadata.get("user_id")
        store = self._provider_session_store
        scoped_user = _provider_session_owner(
            request_agent_name, user_id, llm_request.metadata.get("session_id"),
            app_name=llm_request.metadata.get("app_name", _UNSCOPED_APP),
            lifecycle_id=llm_request.metadata.get("_session_lifecycle_id", ""),
        )
        restored_from_store = False
        if session_id is None and store and scoped_user:
            try:
                stored_sid = await store.get_session_id(scoped_user, provider)
                if stored_sid and (not codex_native_host_tools or tool_bridge.owns_session(
                    stored_sid, client_matches=matches_codex_scope
                )):
                    session_id = stored_sid
                    restored_from_store = True
            except Exception as exc:
                logger.warning("Provider session store lookup failed: %s", public_exception_summary(exc))

        if codex_native_host_tools and session_id is None:
            # A new native policy session receives the framework's bounded conversation.
            try:
                _guard_aisp_source(prepared, source_request)
                prepared = prepare_payload(source_request, latest_user_only=False,
                    history_text_only=True, **prepare_options)
                llm_request = prepared.binding_request(source_request)
                prompt = prepared.query
            except Exception as exc:
                failure = prompt_failure(exc)
                if failure is None:
                    raise
                yield failure
                return

        # --- OTel: start outer span (soft-noop if observability extra not installed) ---
        # Wrap the whole ACP call with a span; measure pool queue,
        # session rotation, retry events, TTFT for streaming, output length.
        # gen_ai.conversation.id maps to SoulBot session_id
        # (populated by llm_agent.py _build_request metadata).
        _conversation_id = llm_request.metadata.get("session_id", "")
        trusted_system_text = (
            (prepared.trusted_system if prepared is not None else llm_request.system_instruction or "")
            if trusted_system_prompt else ""
        )
        estimated_input_tokens = prepared.estimated_tokens if prepared is not None else estimate_tokens(prompt) + estimate_tokens(
            trusted_system_text
        )
        estimate_scope = (
            "current_prompt_plus_trusted_system_instruction_no_session_history"
            if trusted_system_text
            else "current_prompt_no_session_history"
        )
        if prepared is not None:
            estimate_scope = "prepared_aisp_query_plus_trusted_policy_and_known_native_material_no_session_history"

        _attrs: dict = {
            sc.GEN_AI_OPERATION_NAME: "invoke_agent",
            sc.GEN_AI_AGENT_NAME: request_agent_name,
            sc.GEN_AI_PROVIDER_NAME: resolve_gen_ai_provider(provider),
            sc.GEN_AI_REQUEST_MODEL: self.model,
            sc.ACP_PROVIDER_NAME: provider,
            sc.ACP_PROMPT_LENGTH_CHARS: len(prompt),
            sc.ACP_SYSTEM_INSTRUCTION_LENGTH_CHARS: len(trusted_system_text),
            sc.ACP_INPUT_TOKEN_ESTIMATE_SCOPE: estimate_scope,
            sc.SOULBOT_STREAMING: stream,
            sc.GEN_AI_USAGE_INPUT_TOKENS: estimated_input_tokens,
        }
        if _conversation_id:
            _attrs[sc.GEN_AI_CONVERSATION_ID] = opaque_runtime_ref(_conversation_id)
        if prepared is not None:
            _attrs.update(prepared.measurement_attributes())

        _span_cm = (
            _otel_tracer.start_as_current_span(
                f"invoke_agent stream {self.model}" if stream
                else f"invoke_agent {self.model}",
                attributes=_attrs,
            )
            if _OTEL_AVAILABLE
            else _NoopSpanCM()
        )

        with _span_cm as span:
            t_total_start = time.perf_counter()

            # --- Prompt injection scan (observability-only, no blocking) ---
            # Scan final prompt for known attack patterns; emit span event for
            # alert_tailer to pick up. AlwaysKeepCriticalSampler ensures the
            # invoke_agent span is retained even under head sampling (via the
            # span event; separately, security.* prefix critical rule covers
            # dedicated security spans).
            if _OTEL_AVAILABLE:
                _injection_matches = scan_for_injection(prompt)
                if _injection_matches:
                    span.add_event(
                        "security.injection.suspected",
                        attributes={
                            "soulbot.security.agent": request_agent_name,
                            "soulbot.security.matched_patterns": _injection_matches[:3],
                            "soulbot.security.matched_pattern_count": len(
                                _injection_matches
                            ),
                        },
                    )

            if _OTEL_AVAILABLE:
                span.set_attribute(sc.ACP_SESSION_RESTORED_FROM_STORE, restored_from_store)

            # Use config retries + catch TimeoutError + exponential backoff
            max_attempts = pool._config.max_retries
            base_delay = pool._config.retry_base_delay
            primary_err: Exception | None = None
            terminal_error_code: str | None = None
            terminal_error_message: str | None = None
            terminal_error_details: dict[str, Any] = {}
            allow_fallback = True

            system_prompt_rotated = False
            resume_reset = False  # alpha.105: the stored CLI session could not be resumed and was dropped once

            # One extra slot is reserved exclusively for a trusted-policy
            # rotation. Normal transport retries still stop at max_attempts.
            for attempt in range(1, max_attempts + 2):
                prompt_started = False
                try:
                    # --- OTel: measure pool.acquire queue time ---
                    t_acquire_start = time.perf_counter()
                    async with (
                        _claude_system_prompt_scope(
                            trusted_system_text
                            if trusted_system_prompt and provider == "claude"
                            else None
                        ),
                        pool.acquire(session_id=session_id) as (client, sid),
                    ):
                        if prepared is not None:
                            _guard_aisp_source(prepared, source_request)
                        if codex_native_host_tools and completed_tool_results:
                            _require_codex_host_result_owner(
                                tool_bridge, client, sid, completed_tool_results
                            )
                        if claude_cached_results and (sid != session_id or tool_bridge.find_session_id(
                            completed_tool_results, client_matches=lambda owner: owner is client,
                        ) != sid):
                            yield LlmResponse(error_code="ACP_PROTOCOL_ERROR",
                                error_message="Claude Host results lost their original client and session",
                                error_details={"provider": provider, "model": self.model,
                                               "request_may_have_started": False})
                            return
                        queue_time = time.perf_counter() - t_acquire_start
                        if _OTEL_AVAILABLE:
                            span.set_attribute(sc.ACP_POOL_QUEUE_TIME_S, round(queue_time, 4))
                            span.set_attribute(sc.ACP_POOL_ATTEMPT, attempt)
                            span.set_attribute(sc.ACP_SESSION_ID, _session_ref(sid))
                            selected_model, selection_status = (
                                _acp_session_model_selection(client)
                            )
                            span.set_attribute(
                                sc.ACP_SESSION_MODEL_SELECTION_STATUS,
                                selection_status,
                            )
                            if selected_model is not None:
                                span.set_attribute(
                                    sc.ACP_SESSION_MODEL_SELECTED,
                                    selected_model,
                                )

                        query_prompt = prompt
                        private_binding = None
                        if provider == 'codex':
                            private_binding = await _bind_codex_request(client, llm_request,
                                **({'source_guard': partial(_guard_aisp_source, prepared, source_request)}
                                   if prepared is not None else {}))
                        policy_ref, runtime_blocks = (
                            (prepared.policy_ref, '') if prepared is not None
                            else _engine_turn_policy(llm_request.system_instruction or ''))
                        if trusted_system_prompt and provider == "claude":
                            from soulbot.engine_hooks import native_parent_policy
                            native_policy = native_parent_policy(request_agent_name,
                                str(llm_request.metadata.get('session_id') or ''), str(sid or ''))
                            await _ensure_claude_system_prompt(
                                client,
                                sid,
                                trusted_system_text,
                                preserve_session=bool(completed_tool_results),
                                **({'engine_policy_ref': native_policy} if native_policy else {}),
                                **({'source_policy_ref': prepared.policy_ref} if prepared is not None else {}),
                            )
                            if native_policy and prepared is None:
                                query_prompt = '[HOST CURRENT ENGINE TURN]\n' + runtime_blocks + '\n\n' + prompt

                        if provider == "claude" and prepared is not None and not claude_cached_results and sid != session_id:
                            # A fresh native session has no conversation memory.
                            # Keep the warm query if only the added history exceeds the final budget.
                            try:
                                with_history = prepare_payload(source_request, history_text_only=True, **prepare_options)
                            except HistoryTokenBudgetExceededError:
                                pass
                            else:
                                prepared = with_history
                                query_prompt = prepared.query
                                estimated_input_tokens = prepared.estimated_tokens
                                if _OTEL_AVAILABLE:
                                    span.set_attributes(prepared.measurement_attributes())
                                    span.set_attribute(sc.ACP_PROMPT_LENGTH_CHARS, len(query_prompt))
                                    span.set_attribute(sc.GEN_AI_USAGE_INPUT_TOKENS, estimated_input_tokens)

                        # Detect session change (resume failed)
                        if session_id and sid != session_id:
                            logger.info(
                                "ACP session changed: %s -> %s (resume failed)",
                                _session_ref(session_id), _session_ref(sid),
                            )
                            if _OTEL_AVAILABLE:
                                span.set_attribute(sc.ACP_SESSION_ROTATED, True)
                                span.add_event(
                                    "acp.session.rotated",
                                    {
                                        "old_session_ref": _session_ref(session_id),
                                        "new_session_ref": _session_ref(sid),
                                    },
                                )

                        # Save the actual session_id back
                        # Store under the conversation-scoped key (see above).
                        if store and scoped_user and sid:
                            try:
                                await store.set_session_id(scoped_user, provider, sid)
                            except Exception as exc:
                                logger.warning(
                                    "Provider session store update failed: %s",
                                    public_exception_summary(exc),
                                )

                        output_runs = _ChannelRuns()
                        if prepared is not None:
                            prepared.assert_source_unchanged(source_request)
                            prepared.enforce_budget(source_request)
                        ttft: float | None = None
                        activity_count = 0

                        if tool_bridge is not None:
                            bridge_token = getattr(client, "_soulbot_mcp_token", None)
                            if not isinstance(bridge_token, str) or not bridge_token:
                                raise RuntimeError(
                                    "ACP MCP bridge client is missing its registration token"
                                )
                            tool_bridge.begin_capture(bridge_token)
                            try:
                                if run_tools is not None:
                                    soulrun_mcp.begin(run_tools, client, bridge_token, sid)
                                if completed_tool_results:
                                    tool_bridge.prime_results(
                                        bridge_token,
                                        completed_tool_results,
                                    )
                                if stream:
                                    ttft_recorded = False
                                    t_stream_start_ns = time.time_ns()
                                    _record_aisp_dispatch(prepared, source_request, span, sid)
                                    prompt_started = True
                                    async with aclosing(
                                        _query_stream_with_activity(
                                            client,
                                            query_prompt,
                                            engine_agent_name=request_agent_name,
                                            engine_session_id=str(llm_request.metadata.get('session_id') or ''),
                                            provider_session_id=str(sid or ''),
                                            engine_policy_ref=policy_ref,
                                            engine_run_binding=private_binding,
                                            trace_context={'provider': provider, 'model': self.model},
                                        )
                                    ) as updates:
                                        async for update_kind, update in updates:
                                            if update_kind == "activity":
                                                activity_count += 1
                                                if _OTEL_AVAILABLE:
                                                    span.set_attribute(
                                                        "acp.activity.count",
                                                        activity_count,
                                                    )
                                                    span.set_attribute(
                                                        "acp.activity.last_kind",
                                                        update.kind,
                                                    )
                                                yield LlmResponse(
                                                    activity=update,
                                                    partial=True,
                                                )
                                                continue
                                            if (
                                                update_kind == "thought_text"
                                                and not settings_snapshot.show_thoughts
                                            ):
                                                continue
                                            chunk = update
                                            if not ttft_recorded:
                                                ttft = max(
                                                    (
                                                        time.time_ns()
                                                        - t_stream_start_ns
                                                    )
                                                    / 1e9,
                                                    1e-9,
                                                )
                                                if _OTEL_AVAILABLE:
                                                    span.set_attribute(
                                                        sc.GEN_AI_SERVER_TTFT,
                                                        ttft,
                                                    )
                                                ttft_recorded = True
                                            output_runs.add(update_kind, chunk)
                                            progress_chars += len(chunk)
                                            yield LlmResponse(
                                                content=Content(
                                                    role="model",
                                                    parts=[_stream_part(chunk, update_kind)],
                                                ),
                                                partial=True,
                                            )
                                else:
                                    _record_aisp_dispatch(prepared, source_request, span, sid)
                                    prompt_started = True
                                    output_runs.set_message(await _query_with_engine_events(client, query_prompt,
                                        engine_agent_name=request_agent_name,
                                        engine_session_id=str(llm_request.metadata.get('session_id') or ''),
                                        provider_session_id=str(sid or ''), engine_policy_ref=policy_ref,
                                        engine_run_binding=private_binding))
                            except BaseException:
                                tool_bridge.abort_capture(bridge_token)
                                raise
                            finally:
                                if run_tools is not None:
                                    try:
                                        await soulrun_mcp.end(run_tools, client)
                                    except asyncio.CancelledError:
                                        tool_bridge.abort_capture(bridge_token)
                                        raise
                            captured_calls = tool_bridge.finish_capture(bridge_token)
                            if captured_calls:
                                yield self._tool_calls_response(captured_calls)
                            else:
                                final = self._parse_channel_response(
                                    output_runs,
                                    allow_text_function_calls=not codex_native_host_tools,
                                )
                                final.partial = False
                                yield final
                        elif stream:
                            ttft_recorded = False
                            # OTel span timestamps use wall-clock nanoseconds.
                            # Use the same clock domain so TTFT cannot exceed
                            # the finished span due to cross-clock drift.
                            t_stream_start_ns = time.time_ns()
                            _record_aisp_dispatch(prepared, source_request, span, sid)
                            prompt_started = True
                            async with aclosing(
                                _query_stream_with_activity(
                                    client,
                                    query_prompt,
                                    engine_agent_name=request_agent_name,
                                    engine_session_id=str(llm_request.metadata.get('session_id') or ''),
                                    provider_session_id=str(sid or ''),
                                    engine_policy_ref=policy_ref,
                                    engine_run_binding=private_binding,
                                    trace_context={'provider': provider, 'model': self.model},
                                )
                            ) as updates:
                                async for update_kind, update in updates:
                                    if update_kind == "activity":
                                        activity_count += 1
                                        if _OTEL_AVAILABLE:
                                            span.set_attribute(
                                                "acp.activity.count",
                                                activity_count,
                                            )
                                            span.set_attribute(
                                                "acp.activity.last_kind",
                                                update.kind,
                                            )
                                        yield LlmResponse(
                                            activity=update,
                                            partial=True,
                                        )
                                        continue
                                    if (
                                        update_kind == "thought_text"
                                        and not settings_snapshot.show_thoughts
                                    ):
                                        continue
                                    chunk = update
                                    if not ttft_recorded:
                                        ttft = max(
                                            (time.time_ns() - t_stream_start_ns) / 1e9,
                                            1e-9,
                                        )
                                        if _OTEL_AVAILABLE:
                                            span.set_attribute(
                                                sc.GEN_AI_SERVER_TTFT,
                                                ttft,
                                            )
                                        ttft_recorded = True
                                    output_runs.add(update_kind, chunk)
                                    progress_chars += len(chunk)
                                    yield LlmResponse(
                                        content=Content(
                                            role="model",
                                            parts=[_stream_part(chunk, update_kind)],
                                        ),
                                        partial=True,
                                    )
                            # Parse the final accumulated text for function_call
                            final = self._parse_channel_response(output_runs)
                            final.partial = False
                            yield final
                        else:
                            _record_aisp_dispatch(prepared, source_request, span, sid)
                            prompt_started = True
                            output_runs.set_message(await _query_with_engine_events(client, query_prompt,
                                engine_agent_name=request_agent_name,
                                engine_session_id=str(llm_request.metadata.get('session_id') or ''),
                                provider_session_id=str(sid or ''), engine_policy_ref=policy_ref,
                                engine_run_binding=private_binding))
                            yield self._parse_channel_response(output_runs)

                        # --- OTel: record output + metrics ---
                        if _OTEL_AVAILABLE:
                            output_text = output_runs.text
                            span.set_attribute(sc.ACP_OUTPUT_LENGTH_CHARS, len(output_text))
                            span.set_attribute(
                                sc.GEN_AI_USAGE_OUTPUT_TOKENS, estimate_tokens(output_text)
                            )
                            span.set_status(Status(StatusCode.OK))

                            total_duration = time.perf_counter() - t_total_start
                            labels = {
                                sc.GEN_AI_OPERATION_NAME: "invoke_agent",
                                sc.GEN_AI_PROVIDER_NAME: resolve_gen_ai_provider(provider),
                                sc.ACP_PROVIDER_NAME: provider,
                                sc.GEN_AI_REQUEST_MODEL: self.model,
                            }
                            try:
                                hist = get_llm_histograms()
                                hist.duration.record(total_duration, attributes=labels)
                                hist.acp_pool_queue_time.record(queue_time, attributes=labels)
                                if stream and ttft is not None:
                                    hist.acp_subprocess_ttft.record(ttft, attributes=labels)
                                hist.estimated_token_usage.record(
                                    estimated_input_tokens,
                                    attributes={**labels, sc.METRIC_TOKEN_TYPE: "input"},
                                )
                                hist.estimated_token_usage.record(
                                    estimate_tokens(output_text),
                                    attributes={**labels, sc.METRIC_TOKEN_TYPE: "output"},
                                )
                            except Exception as metric_err:
                                # Metrics recording must never break main pipeline
                                logger.debug(
                                    "OTel metric record failed: %s",
                                    public_exception_summary(metric_err),
                                )

                    return  # success — exit (inside span context, auto-finalizes)
                except _PrivateRuntimeRefused as exc:
                    terminal_error_code = 'ACP_PROTOCOL_ERROR'
                    terminal_error_message = 'Codex private request binding refused'
                    terminal_error_details = {'provider': provider, 'model': self.model,
                        'request_may_have_started': False}
                    allow_fallback = False
                    primary_err = exc
                    break
                except _ClaudeSystemPromptChanged:
                    if system_prompt_rotated or claude_cached_results:
                        terminal_error_code = "ACP_PROTOCOL_ERROR"
                        terminal_error_message = (
                            "Claude session could not apply trusted system metadata"
                        )
                        terminal_error_details = {
                            "provider": provider,
                            "model": self.model,
                            "request_may_have_started": False,
                        }
                        allow_fallback = False
                        primary_err = ACPProtocolError(terminal_error_message)
                        break
                    system_prompt_rotated = True
                    old_session_ref = _session_ref(session_id)
                    session_id = None
                    prompt = prepared.query if prepared is not None else self._build_prompt(
                        llm_request,
                        skip_tools=skip_tools,
                        bridge_tools=tool_bridge is not None,
                        trusted_system_prompt=trusted_system_prompt,
                        latest_user_only=True,
                    )
                    if store and scoped_user:
                        try:
                            await store.clear(scoped_user, provider)
                        except Exception as exc:
                            logger.warning(
                                "Provider session store clear failed during "
                                "trusted-policy rotation: %s",
                                public_exception_summary(exc),
                            )
                    logger.info(
                        "Claude trusted system metadata changed; rotating session=%s",
                        old_session_ref,
                    )
                    if _OTEL_AVAILABLE:
                        estimated_input_tokens = prepared.estimated_tokens if prepared is not None else estimate_tokens(prompt) + estimate_tokens(
                            trusted_system_text
                        )
                        span.set_attribute(sc.ACP_PROMPT_LENGTH_CHARS, len(prompt))
                        span.set_attribute(
                            sc.GEN_AI_USAGE_INPUT_TOKENS,
                            estimated_input_tokens,
                        )
                        span.set_attribute(sc.ACP_SESSION_ROTATED, True)
                        span.add_event(
                            "acp.session.rotated.system_prompt",
                            {"old_session_ref": old_session_ref},
                        )
                    continue
                except Exception as exc:
                    failure = prompt_failure(exc) if structured_prompt else None
                    if failure is not None:
                        yield failure
                        return
                    structured = _structured_acp_failure(
                        exc,
                        provider=provider,
                        model=self.model,
                        prompt_started=prompt_started,
                    )
                    if structured is not None:
                        (
                            terminal_error_code,
                            terminal_error_message,
                            terminal_error_details,
                            allow_fallback,
                        ) = structured
                        primary_err = exc
                        if _OTEL_AVAILABLE:
                            span.set_attribute("acp.error.code", terminal_error_code)
                            event_attrs = {
                                "code": terminal_error_code,
                                "request_may_have_started": terminal_error_details.get(
                                    "request_may_have_started", False
                                ),
                                "partial_output_chars": terminal_error_details.get(
                                    "partial_output_chars", 0
                                ),
                            }
                            if "timeout_seconds" in terminal_error_details:
                                event_attrs["timeout_seconds"] = terminal_error_details[
                                    "timeout_seconds"
                                ]
                            span.add_event("acp.terminal.error", event_attrs)
                            span.set_status(Status(StatusCode.ERROR))
                        logger.warning(
                            "ACP terminal error (%s): %s",
                            terminal_error_code,
                            terminal_error_message,
                        )
                        break

                    if isinstance(exc, (ConnectionError, asyncio.TimeoutError)):
                        ce = exc
                        # --- OTel: record retry as span event ---
                        if _OTEL_AVAILABLE:
                            span.add_event(
                                "acp.retry",
                                {
                                    "attempt": attempt,
                                    "error.type": type(ce).__name__,
                                    "error.kind": _error_kind(ce),
                                },
                            )
                        if attempt < max_attempts:
                            delay = min(base_delay * (2 ** (attempt - 1)), 30.0)
                            logger.warning(
                                "ACP error (attempt %d/%d), retrying in %.1fs: %s",
                                attempt, max_attempts, delay,
                                public_exception_summary(ce),
                            )
                            # Do NOT clear session_id — the
                            # session is user-controlled, the program must not spawn a new
                            # one. pool.acquire resumes the SAME session on a fresh subprocess;
                            # if resume keeps failing, the exhausted path below marks the
                            # failure as ACP_CRASH for the optional Agent recovery policy.
                            await asyncio.sleep(delay)
                            continue
                        # Last attempt exhausted: classify the dead connection as ACP_CRASH.
                        crashed = True
                        primary_err = ce
                        break
                    if isinstance(exc, ACPResumeError):
                        # alpha.105 (doc 259, isolated acceptance finding): the stored CLI session cannot
                        # be resumed - its only prompt never reached the CLI (a supply error answered the
                        # first prompt of a fresh session), or its transcript is gone after a power loss.
                        # soulacp raises this from pool.acquire, before the prompt is sent, so replaying is
                        # safe: forget the session under the key the lookup used and retry this very
                        # prompt once in a fresh session (soulacp's own ACPSession does the same). The
                        # engine's recovery prompt is self-sufficient, so a re-entry that lands here keeps
                        # the recovery chain alive instead of ending the run FAILED / ACP_ERROR, a code the
                        # runner cannot recover and the engine never sees.
                        if claude_cached_results or (codex_native_host_tools and completed_tool_results):
                            primary_err = ACPProtocolError(
                                f"{'Claude' if claude_cached_results else 'Codex'} Host results lost their original session"
                            )
                            terminal_error_code = "ACP_PROTOCOL_ERROR"
                            terminal_error_message = str(primary_err)
                            terminal_error_details = {"provider": provider, "model": self.model,
                                                      "request_may_have_started": False}
                            allow_fallback = False
                            break
                        if not resume_reset and attempt < max_attempts + 1:
                            if codex_native_host_tools:
                                try:
                                    _guard_aisp_source(prepared, source_request)
                                    prepared = prepare_payload(source_request, latest_user_only=False,
                                        history_text_only=True, **prepare_options)
                                    prompt = prepared.query
                                except Exception as history_error:
                                    failure = prompt_failure(history_error)
                                    if failure is None:
                                        raise
                                    yield failure
                                    return
                                if _OTEL_AVAILABLE:
                                    span.set_attributes(prepared.measurement_attributes())
                                    span.set_attribute(sc.ACP_PROMPT_LENGTH_CHARS, len(prompt))
                                    span.set_attribute(sc.GEN_AI_USAGE_INPUT_TOKENS, prepared.estimated_tokens)
                            resume_reset = True
                            old_session_ref = _session_ref(session_id)
                            session_id = None
                            if store and scoped_user:
                                try:
                                    await store.clear(scoped_user, provider)
                                except Exception as clear_exc:
                                    logger.warning(
                                        "Provider session store clear failed after a resume failure: %s",
                                        public_exception_summary(clear_exc),
                                    )
                            logger.warning(
                                "Stored provider session %s cannot be resumed; "
                                "retrying the same prompt in a fresh session",
                                old_session_ref,
                            )
                            if _OTEL_AVAILABLE:
                                span.set_attribute(sc.ACP_SESSION_ROTATED, True)
                                span.add_event(
                                    "acp.session.rotated.resume_failed",
                                    {"old_session_ref": old_session_ref},
                                )
                            continue
                        primary_err = exc
                        break
                    # RPCError.__str__ is privacy-redacted — the provider text
                    # survives only on .message. Classify on the raw attribute;
                    # str(exc) leaves the keyword branch below unreachable. This
                    # stays local: it must not travel with the response.
                    err_text = (getattr(exc, "message", "") or str(exc)).lower()
                    # One-shot armed diagnostic (disarmed unless an operator
                    # set SOULBOT_QUOTA_CAPTURE_FILE); scrubs before writing
                    # and never raises.
                    maybe_capture_acp_payload(exc, provider=provider, model=self.model)
                    # --- Enrich span when this is a structured RPCError ---
                    # Structured, low-cardinality provenance only (code, method,
                    # elapsed, error kind). Message and stderr text are excluded
                    # by design — spans are durable and re-exported.
                    if isinstance(exc, RPCError):
                        if _OTEL_AVAILABLE:
                            if exc.code is not None:
                                span.set_attribute("acp.rpc.code", exc.code)
                            if exc.method:
                                span.set_attribute("acp.rpc.method", exc.method)
                            if exc.elapsed_ms is not None:
                                span.set_attribute("acp.rpc.elapsed_ms", exc.elapsed_ms)
                            if exc.stderr_tail:
                                # Count only. stderr carries provider paths and
                                # tool output; spans are durable and re-exported,
                                # so the text belongs in a controlled diagnostic
                                # channel instead.
                                span.set_attribute(
                                    "acp.rpc.stderr_line_count", len(exc.stderr_tail)
                                )
                            span.add_event(
                                "acp.rpc.error",
                                {
                                    "code": exc.code if exc.code is not None else 0,
                                    "method": exc.method or "",
                                    "kind": _error_kind(exc),
                                },
                            )
                        # Fatal subprocess exit (V8 OOM) —
                        # re-sending the same giant prompt just re-OOMs, and the session
                        # is user-controlled (cannot rotate). Stop in-layer retry, mark
                        # crash, and hand the structured signal to the optional
                        # Agent-owned recovery policy instead of replaying in this layer.
                        if exc._is_fatal_subprocess_exit():
                            logger.error(
                                "ACP fatal subprocess exit (no in-layer retry, "
                                "delegating recovery decision): %s",
                                public_exception_summary(exc),
                            )
                            allow_fallback = False
                            crashed = True
                            primary_err = exc
                            break
                        # Retry transient JSON-RPC codes (-32603, -32000~-32099)
                        # *unless* it is a context overflow — that needs
                        # session rotation, handled below.
                        if (
                            attempt < max_attempts
                            and exc.is_retryable
                            and not is_context_overflow(exc)
                        ):
                            delay = min(base_delay * (2 ** (attempt - 1)), 30.0)
                            logger.warning(
                                "ACP RPC retryable (attempt %d/%d, code=%s), retrying in %.1fs: %s",
                                attempt, max_attempts, exc.code, delay,
                                public_exception_summary(exc),
                            )
                            # Keep session_id (do NOT clear) —
                            # session is user-controlled; pool.acquire resumes it.
                            await asyncio.sleep(delay)
                            continue
                    # Overflow markers do not prove pre-dispatch rejection. The
                    # connector has no prompt idempotency key, so an issued
                    # prompt is never rotated and resent merely on that text.
                    # v2.3: auth error detection for downstream alert / span_status
                    if _OTEL_AVAILABLE and any(
                        kw in err_text for kw in _AUTH_KEYWORDS
                    ):
                        span.set_attribute(sc.ACP_AUTH_ERROR_DETECTED, True)
                        span.add_event(
                            "acp.auth.error_detected",
                            {"error.kind": _error_kind(exc)},
                        )
                    if isinstance(exc, RPCError) and exc.method == "session/prompt":
                        terminal_error_code = "ACP_PROMPT_INTERRUPTED"
                        terminal_error_message = public_exception_summary(exc)
                        terminal_error_details = {
                            "provider": provider,
                            "model": self.model,
                            "error_class": "prompt_rpc_error",
                            "rpc_error_code": exc.code,
                            "rpc_method": "session/prompt",
                            "request_may_have_started": True,
                            "recovery_action": "engine_native_resume",
                        }
                        if exc.elapsed_ms is not None:
                            terminal_error_details["elapsed_ms"] = round(
                                float(exc.elapsed_ms)
                            )
                        signal = classify_supply(getattr(exc, "message", None), rpc_code=exc.code)   # alpha.105: a redacted, reconstructed supply signal (never raw provider text)
                        if signal:
                            terminal_error_details.update(signal)
                        allow_fallback = False
                    primary_err = exc
                    break

        # Attempt fallback if enabled
        config = self._get_config(settings_snapshot=settings_snapshot)
        fallback_model = FALLBACK_MAP.get(config.provider)
        # A cross-provider fallback cannot preserve a trusted system role or
        # native MCP call identity/result affinity. Such turns fail closed
        # instead of silently changing policy or replaying pseudo tool calls.
        if (
            allow_fallback
            and config.enable_fallback
            and fallback_model
            and not tool_schemas
            and not llm_request.system_instruction
            ):
            logger.warning(
                "Primary %s failed (%s), falling back to %s",
                config.provider,
                public_exception_summary(primary_err) if primary_err else "unknown",
                fallback_model,
            )
            primary_cause = {
                "provider": config.provider, "model": self.model,
                "error_code": terminal_error_code or ("ACP_CRASH" if crashed else "ACP_ERROR"),
                "request_may_have_started": terminal_error_details.get("request_may_have_started", False),
            }
            for key in ("error_class", "partial_output_chars", "rpc_error_code", "rpc_method"):
                if key in terminal_error_details:
                    primary_cause[key] = terminal_error_details[key]
            fallback_streamed_chars = 0
            try:
                async with aclosing(
                    self._query_fallback(
                        prompt,
                        fallback_model,
                        stream,
                        settings_snapshot=settings_snapshot,
                    )
                ) as fallback_responses:
                    async for resp in fallback_responses:
                        if resp.partial and resp.content:
                            fallback_streamed_chars += sum(
                                len(part.text or "") for part in resp.content.parts if not part.thought
                            )
                        if resp.error_code:
                            resp.error_details = {**resp.error_details, "primary_cause": primary_cause}
                        yield resp
                return
            except Exception as fallback_err:
                logger.error(
                    "Fallback also failed: %s",
                    public_exception_summary(fallback_err),
                )
                # An unexpected/custom fallback generator has no trustworthy
                # pre-dispatch proof. Never downgrade it to the primary's old
                # "not sent" result, even if it emitted no visible text.
                failure = _fallback_failure_response(
                    fallback_err, provider=resolve_provider(fallback_model),
                    model=fallback_model, prompt_started=True, phase="unknown",
                    streamed_partial_chars=fallback_streamed_chars,
                )
                failure.error_details = {**failure.error_details, "primary_cause": primary_cause}
                yield failure
                return

        # This string reaches Event, session persistence and the API/SSE surface,
        # so it is always redacted regardless of any diagnostic opt-in. Provider
        # text is classified in memory above and never travels with the response.
        error_msg = terminal_error_message or (
            public_exception_summary(primary_err) if primary_err is not None
            else "ACP failed without a captured exception"
        )
        if terminal_error_message is None:
            error_msg = _enrich_auth_error(
                error_msg, self.model,
                classify_text=(getattr(primary_err, "message", "") or error_msg),
            )
        logger.error("ACP error: %s", error_msg)
        # Signal fatal crashes distinctly; only Agents with an explicit recovery
        # callback may consume ACP_CRASH, while ordinary Agents receive it directly.
        yield LlmResponse(
            error_code=terminal_error_code or ("ACP_CRASH" if crashed else "ACP_ERROR"),
            error_message=error_msg,
            error_details=terminal_error_details,
            crash_zero_progress=(crashed and progress_chars == 0),
        )

    # ------------------------------------------------------------------
    # Fallback
    # ------------------------------------------------------------------

    async def _query_fallback(
        self,
        prompt: str,
        fallback_model: str,
        stream: bool,
        *,
        settings_snapshot: ACPSettingsSnapshot,
    ) -> AsyncGenerator[LlmResponse, None]:
        """Execute a query using a fallback model."""
        from ..events.event import Content

        provider = resolve_provider(fallback_model)
        prompt_started = False
        fallback_runs = _ChannelRuns()
        try:
            pool = self._get_pool_for(
                provider, fallback_model, settings_snapshot=settings_snapshot,
            )
            async with pool.acquire() as (client, sid):
                if stream:
                    prompt_started = True
                    async with aclosing(
                        _query_stream_with_activity(
                            client, prompt, provider_session_id=str(sid or ''),
                            trace_context={'provider': provider, 'model': fallback_model},
                        )
                    ) as updates:
                        async for update_kind, update in updates:
                            if update_kind == "activity":
                                yield LlmResponse(activity=update, partial=True)
                                continue
                            if (
                                update_kind == "thought_text"
                                and not settings_snapshot.show_thoughts
                            ):
                                continue
                            chunk = update
                            fallback_runs.add(update_kind, chunk)
                            yield LlmResponse(
                                content=Content(role="model", parts=[_stream_part(chunk, update_kind)]),
                                partial=True,
                            )
                    final = self._parse_channel_response(fallback_runs)
                    final.partial = False
                    yield final
                else:
                    prompt_started = True
                    fallback_runs.set_message(await client.query(prompt))
                    yield self._parse_channel_response(fallback_runs)
        except Exception as exc:
            yield _fallback_failure_response(
                exc, provider=provider, model=fallback_model, prompt_started=prompt_started,
                phase="prompt" if prompt_started else "acquire",
                streamed_partial_chars=len(fallback_runs.message_text) if stream else 0,
            )

    # ------------------------------------------------------------------
    # Pool management
    # ------------------------------------------------------------------

    def _get_pool(
        self,
        *,
        settings_snapshot: ACPSettingsSnapshot | None = None,
    ) -> ACPConnectionPool:
        """Get or create a connection pool for the current provider."""
        provider = resolve_provider(self.model)
        return self._get_pool_for(
            provider,
            self.model,
            settings_snapshot=settings_snapshot or self._settings_snapshot,
        )

    @classmethod
    def _get_codex_host_pool(
        cls,
        *,
        model: str,
        agent_name: str,
        specs: tuple[ACPToolSpec, ...],
        system_prompt: str,
        bridge: ACPToolBridge,
        settings_snapshot: ACPSettingsSnapshot | None = None,
        session_scope: tuple[int, str, str, str, str] | None = None,
    ) -> ACPConnectionPool:
        """Use real Codex MCP tools under one stable, native Host policy."""
        if not specs or not isinstance(bridge, ACPToolBridge):
            raise ACPProtocolError("Codex Host tools require a registered bridge")
        if type(system_prompt) is not str or not system_prompt:
            raise ACPProtocolError("Codex Host tools require stable trusted policy")
        policy_ref = hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()
        discriminator = acp_toolset_fingerprint(agent_name, specs)
        client_class = resolve_client_class("codex")

        class SoulBotCodexHostClient(
            CodexSessionConfigMixin, _CredentialEnvironmentMixin, client_class
        ):
            async def _rpc(self, method, params, *args, **kwargs):
                session_method = method in {"session/new", "session/load", "session/resume"}
                if session_method:
                    if self.supports_session_capability("systemPrompt") is not True:
                        raise ACPProtocolError("Codex did not advertise trusted system instructions")
                    params = _with_codex_system_prompt(params, system_prompt)
                if method == "session/prompt" and getattr(
                    self, "_soulbot_codex_host_policy_ref", None
                ) != policy_ref:
                    raise ACPProtocolError("Codex session lacks the current trusted Host policy")
                result = await super()._rpc(method, params, *args, **kwargs)
                if session_method:
                    self._soulbot_codex_host_policy_ref = policy_ref
                return result

        from . import soulrun_mcp
        synchronous = bridge is soulrun_mcp.BRIDGE
        if synchronous:
            discriminator = "engine-" + discriminator

        class SoulRunClient(soulrun_mcp.ClientMixin, SoulBotCodexHostClient):
            pass

        def bridged_client_factory(config: ACPConfig):
            if synchronous:
                if config.permission_handler or config.auto_approve_permissions or config.enable_fallback or config.mcp_servers:
                    raise ACPProtocolError("Incompatible scoped tool settings")
                client = SoulRunClient(config)
                config.permission_handler = client._soulrun_permission
            else:
                client = SoulBotCodexHostClient(config)
            client._soulbot_codex_host_session_scope = session_scope
            token = bridge.register_client(specs, client)
            try:
                config.mcp_servers = [
                    *copy.deepcopy(config.mcp_servers),
                    bridge.server_definition(token),
                ]
                client._soulbot_mcp_token = token
            except BaseException:
                bridge.unregister_client(token)
                raise
            return client

        return cls._get_pool_for(
            "codex",
            model,
            pool_discriminator=f"codex-native-host-{discriminator}:{policy_ref}",
            client_factory=bridged_client_factory,
            settings_snapshot=settings_snapshot,
        )

    @classmethod
    def _get_claude_pool(
        cls,
        *,
        provider: str,
        model: str,
        agent_name: str,
        specs: tuple[ACPToolSpec, ...],
        system_prompt: str,
        bridge: ACPToolBridge | None,
        settings_snapshot: ACPSettingsSnapshot | None = None,
    ) -> ACPConnectionPool:
        """Return a Claude pool with trusted system metadata and optional MCP."""
        discriminator = acp_toolset_fingerprint(
            agent_name,
            specs,
        )
        from soulbot.engine_hooks import engine_dir_for
        native_tasks = engine_dir_for(agent_name) is not None
        if native_tasks:
            discriminator = f"{discriminator}:sdk-task-events-v1"
        reasoning_options = _claude_reasoning_session_options(
            model,
            settings_snapshot,
        )
        if reasoning_options is not None:
            discriminator = f"{discriminator}:reasoning-summary-v1"
        client_class = resolve_client_class(provider)

        class SoulBotBridgedClient(_CredentialEnvironmentMixin, client_class):
            def set_native_task_callback(self, callback):
                self._soulbot_native_task_callback = callback

            async def _dispatch(self, message):
                if message.get('method') != '_claude/sdkMessage':
                    return await super()._dispatch(message)
                params = message.get('params')
                callback = getattr(self, '_soulbot_native_task_callback', None)
                if native_tasks and self._connected and message.get('jsonrpc') == '2.0' \
                        and 'id' not in message and isinstance(params, dict) \
                        and params.get('sessionId') == self.session_id and callable(callback):
                    callback(params)

            async def _rpc(self, method, params, *args, **kwargs):
                session_method = method in {
                    "session/new",
                    "session/load",
                    "session/resume",
                }
                if session_method and native_tasks:
                    params = copy.deepcopy(params)
                    params['_meta'] = dict(params.get('_meta') or {})
                    claude = dict(params['_meta'].get('claudeCode') or {})
                    params['_meta']['claudeCode'] = claude
                    claude['emitRawSDKMessages'] = [
                        dict(type='system', subtype='task_started'),
                        dict(type='system', subtype='task_notification'),
                    ]
                current_prompt = _CLAUDE_SYSTEM_PROMPT.get()
                if session_method and current_prompt is not None:
                    params = _with_claude_system_prompt(params, current_prompt)
                if session_method and reasoning_options is not None:
                    params = _with_claude_reasoning_display(
                        params,
                        reasoning_options,
                    )
                result = await super()._rpc(method, params, *args, **kwargs)
                if session_method and current_prompt is not None:
                    setattr(
                        self,
                        "_soulbot_system_prompt_ref",
                        _claude_system_prompt_ref(current_prompt),
                    )
                return result

        client_factory: Any = SoulBotBridgedClient
        if bridge is not None:
            def bridged_client_factory(config: ACPConfig):
                client = SoulBotBridgedClient(config)
                token = bridge.register_client(specs, client)
                try:
                    config.mcp_servers = [
                        *copy.deepcopy(config.mcp_servers),
                        bridge.server_definition(token),
                    ]
                    setattr(client, "_soulbot_mcp_token", token)
                except BaseException:
                    bridge.unregister_client(token)
                    raise
                return client

            client_factory = bridged_client_factory

        return cls._get_pool_for(
            provider,
            model,
            pool_discriminator=f"claude-session-{discriminator}",
            client_factory=client_factory,
            settings_snapshot=settings_snapshot,
        )

    @staticmethod
    def _build_extra_env() -> dict[str, str]:
        """Freeze documented non-credential Provider controls per Agent."""
        return {
            key: os.environ[key]
            for key in _AGENT_PROVIDER_ENV_KEYS
            if key in os.environ
        }

    def _get_config(
        self,
        *,
        settings_snapshot: ACPSettingsSnapshot | None = None,
    ) -> ACPConfig:
        """Get config for the current model."""
        return (settings_snapshot or self._settings_snapshot).build_config(
            provider=resolve_provider(self.model),
            model=self.model,
        )

    @classmethod
    def _get_pool_for(
        cls,
        provider: str,
        model: str,
        *,
        pool_discriminator: str = "",
        client_factory: Any = None,
        settings_snapshot: ACPSettingsSnapshot | None = None,
    ) -> ACPConnectionPool:
        """Get or create a pool for a specific provider+model.

        Pools are isolated per event loop: soulacp's CLI subprocesses
        bind stdin/stdout to the spawning loop, so reusing a client
        across loops raises "Future attached to a different loop".
        SoulBot runs Telegram bot in a background thread (its own loop)
        and Web UI on uvicorn's loop, so per-loop isolation is required.
        """
        try:
            owner_loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
            loop_id = id(owner_loop)
        except RuntimeError:
            owner_loop = None
            loop_id = 0  # no running loop (sync tests) — single-loop fallback
        snapshot = settings_snapshot or ACPSettingsSnapshot.capture(
            provider=provider,
            model=model,
            extra_env=cls._build_extra_env(),
            config_source="pool-call",
        )
        config_ref = snapshot.ref_for(provider, model)
        pool_key = f"{loop_id}:{provider}:{model}:{config_ref}"
        if pool_discriminator:
            pool_key = f"{pool_key}:{pool_discriminator}"
        with cls._pool_lock:
            if any(key == pool_key for key, _ in cls._retiring_pools):
                raise _ACPPoolCleanupPending()
            existing = cls._pools.get(pool_key)
            if existing is not None:
                return existing
            config = snapshot.build_config(provider=provider, model=model)
            factory = client_factory or resolve_client_class(provider)
            if provider == "codex" and client_factory is None:
                class SoulBotConfiguredCodexClient(CodexSessionConfigMixin, _CredentialEnvironmentMixin, factory):
                    pass

                factory = SoulBotConfiguredCodexClient
            elif client_factory is None and provider != "cursor-cli":
                class SoulBotConfiguredProviderClient(_CredentialEnvironmentMixin, factory):
                    pass

                factory = SoulBotConfiguredProviderClient
            def scoped_client_factory(client_config: ACPConfig):
                return factory(_materialize_client_config(client_config, snapshot))

            pool = ACPConnectionPool(config, scoped_client_factory)
            pool.start_keepalive()
            cls._pools[pool_key] = pool
            cls._pool_loops[pool_key] = owner_loop
            cls._pool_descriptors[pool_key] = _PoolDescriptor(
                provider=provider,
                model=model,
                config_ref=config_ref,
                config_source=snapshot.config_source,
                credential_source=snapshot.credential_source,
            )
            return pool

    @classmethod
    async def _close_detached_pools(cls, entries: list[tuple[str, ACPConnectionPool]]) -> int:
        """Finish every cleanup; publish results before restoring cancellation."""
        if not entries:
            return 0

        async def _close_all() -> list[Any]:
            return await asyncio.gather(*(pool.close_all() for _, pool in entries), return_exceptions=True)

        closing = _close_all()
        try:
            close_task = asyncio.create_task(closing)
        except BaseException as exc:
            closing.close()
            with cls._pool_lock:
                for key, pool in entries:
                    retired = cls._retiring_pools.get((key, id(pool)))
                    if retired is not None and retired.pool is pool:
                        retired.error_kind = type(exc).__name__
            raise
        cancellation: asyncio.CancelledError | None = None
        while not close_task.done():
            try:
                await asyncio.shield(close_task)
            except asyncio.CancelledError as exc:
                if cancellation is None:
                    cancellation = exc
        results = close_task.result()
        failed = 0
        for (pool_key, pool), result in zip(entries, results, strict=True):
            with cls._pool_lock:
                retired_key = (pool_key, id(pool))
                retired = cls._retiring_pools.get(retired_key)
                if isinstance(result, BaseException):
                    failed += 1
                    if retired is not None and retired.pool is pool:
                        retired.error_kind = type(result).__name__
                elif retired is not None and retired.pool is pool:
                    cls._retiring_pools.pop(retired_key)
            if isinstance(result, BaseException):
                logger.warning('ACP pool close failed (pool=%s, error=%s)', _pool_ref(pool_key), type(result).__name__)
        if cancellation is not None:
            raise cancellation
        return failed

    @classmethod
    def _retire_active_pools(cls, keys: list[str]) -> None:
        # Caller holds _pool_lock. Physical identity prevents an overlapping
        # cleanup from removing another transport under the same logical key.
        for key in keys:
            pool = cls._pools.pop(key)
            cls._retiring_pools[(key, id(pool))] = _RetiringPool(
                pool, cls._pool_loops.pop(key, None), cls._pool_descriptors.pop(key, None))

    @classmethod
    async def close_current_loop_pools(cls) -> None:
        """Close/retry only the caller loop's active and retiring pools."""
        loop = asyncio.get_running_loop()
        key_prefix = f'{id(loop)}:'
        with cls._pool_lock:
            keys = [key for key in cls._pools if cls._pool_loops.get(key) is loop
                or (key not in cls._pool_loops and key.startswith(key_prefix))]
            cls._retire_active_pools(keys)
            entries = [(key, retired.pool) for (key, _), retired in cls._retiring_pools.items()
                if retired.owner_loop is loop or (retired.owner_loop is None and key.startswith(key_prefix))]
        await cls._close_detached_pools(entries)
        with cls._pool_lock:
            pending = any(retired.owner_loop is loop or (retired.owner_loop is None and key.startswith(key_prefix))
                for (key, _), retired in cls._retiring_pools.items())
        if pending:
            raise _ACPPoolCleanupPending()

    @classmethod
    async def close_all_pools(cls) -> None:
        """Retain incomplete physical cleanup across process-teardown retries."""
        with cls._pool_lock:
            cls._retire_active_pools(list(cls._pools))
            entries = [(key, retired.pool) for (key, _), retired in cls._retiring_pools.items()]
        await cls._close_detached_pools(entries)
        with cls._pool_lock:
            pending = bool(cls._retiring_pools)
        if pending:
            raise _ACPPoolCleanupPending()

    @classmethod
    def get_pool_diagnostics(cls) -> list[dict[str, Any]]:
        """Return an allowlisted runtime snapshot of every live ACP pool.

        Registry keys, loop identifiers, session IDs, subprocess environments,
        credentials, and exception messages are intentionally excluded.
        """
        diagnostics: list[dict[str, Any]] = []
        with cls._pool_lock:
            pools = [(key, pool, cls._pool_descriptors.get(key), '', '') for key, pool in cls._pools.items()]
            pools += [(key, retired.pool, retired.descriptor, 'retiring', retired.error_kind)
                for (key, _), retired in cls._retiring_pools.items()]
        for pool_key, pool, descriptor, lifecycle_state, cleanup_error in pools:
            config_ref = ""
            config_source = "legacy"
            credential_source = "unknown"
            if isinstance(descriptor, _PoolDescriptor):
                provider = descriptor.provider
                model = descriptor.model
                config_ref = descriptor.config_ref
                config_source = descriptor.config_source
                credential_source = descriptor.credential_source
            elif descriptor is not None:
                provider, model = descriptor
            else:
                parts = pool_key.split(":", 2)
                provider = parts[1] if len(parts) == 3 else "unknown"
                model = parts[2] if len(parts) == 3 else "unknown"
            try:
                snapshot = pool.get_stats()
            except Exception as exc:
                diagnostics.append(
                    {
                        "pool_ref": _pool_ref(pool_key),
                        "provider": provider,
                        "model": model,
                        "config_ref": config_ref,
                        "config_source": config_source,
                        "auth_source": credential_source,
                        "status": "unavailable",
                        "error_kind": type(exc).__name__,
                    }
                )
                continue

            state = {
                key: snapshot[key]
                for key in _SAFE_POOL_STATE_FIELDS
                if key in snapshot
            }
            counters = {
                key: snapshot[key]
                for key in _SAFE_POOL_COUNTER_FIELDS
                if key in snapshot
            }
            raw_policy = snapshot.get("policy")
            policy = {
                key: raw_policy[key]
                for key in _SAFE_POOL_POLICY_FIELDS
                if isinstance(raw_policy, dict) and key in raw_policy
            }
            if "max_pool_size" in snapshot:
                policy["pool_size"] = snapshot["max_pool_size"]

            config = getattr(pool, "_config", None)
            for key in (
                "timeout_connect",
                "timeout_prompt",
                "timeout_stream",
                "max_retries",
            ):
                value = getattr(config, key, None)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    policy[key] = value

            diagnostics.append(
                {
                    "pool_ref": _pool_ref(pool_key),
                    "provider": provider,
                    "model": model,
                    "config_ref": config_ref,
                    "config_source": config_source,
                    "auth_source": credential_source,
                    "status": "ok",
                    "state": state,
                    "counters": counters,
                    "policy": policy,
                }
            )

        for diagnostic, (_, _, _, lifecycle_state, cleanup_error) in zip(diagnostics, pools, strict=True):
            if lifecycle_state:
                diagnostic['lifecycle_state'] = lifecycle_state
                diagnostic['cleanup_error_kind'] = cleanup_error
                diagnostic['status'] = 'cleanup_pending'
        diagnostics.sort(
            key=lambda item: (
                str(item.get("provider", "")),
                str(item.get("model", "")),
                str(item.get("pool_ref", "")),
            )
        )
        return diagnostics

    # ------------------------------------------------------------------
    # Prompt building
    # ------------------------------------------------------------------

    @staticmethod
    def _build_prompt(
        llm_request: LlmRequest,
        *,
        skip_tools: bool = False,
        bridge_tools: bool = False,
        trusted_system_prompt: bool = False,
        latest_user_only: bool = False,
    ) -> str:
        """Convert LlmRequest to a plain text prompt for ACP.

        Args:
            llm_request: The request to convert.
            skip_tools: If True, omit tool schemas from the prompt.
                OpenClaw has its own tools via Gateway, so injecting
                SoulBot tool schemas would cause conflicts.
            bridge_tools: If True, omit synthetic call/result transcript text.
                Native MCP carries declarations and cached results instead.
            trusted_system_prompt: If True, omit the system instruction here.
                The ACP session metadata carries it as a trusted instruction.
            latest_user_only: If True, include only the latest textual user
                content. Claude ACP uses this for every Session prompt, including
                after trusted-policy rotation, so old role history is never
                forged inside a new user message.
        """
        if is_aisp_request(llm_request):
            return prepare_payload(llm_request, skip_tools=skip_tools, bridge_tools=bridge_tools,
                trusted_system_prompt=trusted_system_prompt, latest_user_only=latest_user_only).query
        parts: list[str] = []

        # System instruction
        if (
            llm_request.system_instruction
            and not bridge_tools
            and not trusted_system_prompt
        ):
            parts.append(llm_request.system_instruction)

        # Tool schemas (embed as instructions)
        tools_schema = llm_request.get_tools_schema() if not skip_tools else None
        if tools_schema:
            tool_desc = json.dumps(tools_schema, ensure_ascii=False, indent=2)
            parts.append(
                "You have access to the following tools. "
                "When you need to call a tool, respond with EXACTLY this JSON format "
                "on a single line:\n"
                '{"function_call": {"name": "tool_name", "arguments": {...}}}\n\n'
                f"Available tools:\n{tool_desc}"
            )

        # Conversation contents
        bridge_result_ready = bridge_tools and any(
            part.function_response is not None
            for content in llm_request.contents
            for part in content.parts
        )
        contents = llm_request.contents
        if latest_user_only:
            contents = next(
                (
                    [content]
                    for content in reversed(llm_request.contents)
                    if content.role == "user"
                    and any(part.text for part in content.parts)
                ),
                [],
            )
        for content in contents:
            if bridge_tools and any(
                part.function_call or part.function_response
                for part in content.parts
            ):
                continue
            role = content.role
            for part in content.parts:
                if part.text:
                    if role == "user":
                        parts.append(f"User: {part.text}")
                    else:
                        parts.append(f"Assistant: {part.text}")
                if part.function_call:
                    parts.append(
                        f'Assistant called tool: {part.function_call.name}'
                        f'({json.dumps(part.function_call.args)})'
                    )
                if part.function_response:
                    parts.append(
                        f'Authoritative SoulBot host tool result '
                        f'({part.function_response.name}): '
                        f'{json.dumps(part.function_response.response)}'
                    )

        if bridge_result_ready:
            parts.append(
                "SoulBot host status: the previous host-tool execution is complete. "
                "Call every previously accepted MCP tool once with exactly its original "
                "arguments to retrieve all cached authoritative results. Continue until "
                "remaining_cached_results is zero, then answer the original user request. "
                "Do not repeat the work after retrieving a result."
            )

        return "\n\n".join(parts)

    # ------------------------------------------------------------------
    # Response parsing — extract function_call from text
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_channel_response(
        runs: "_ChannelRuns", *, allow_text_function_calls: bool = True
    ) -> LlmResponse:
        """Build the final response from channel runs, preserving arrival order."""
        # doc 293: the function_call scan runs over the MESSAGE channel only. It used
        # to scan the merged text, so a function_call JSON appearing in reasoning -
        # the model thinking about a call rather than making one - was extracted and
        # dispatched as a real tool call.
        from ..events.event import Content, Part

        if allow_text_function_calls:
            parsed = ACPLlm._parse_response(runs.message_text)
            if parsed.content and parsed.content.parts:
                if parsed.content.parts[0].function_call is not None:
                    return parsed
        parts = [_stream_part(text, kind) for kind, text in runs.runs if text]
        if not parts:
            parts = [Part(text="")]
        return LlmResponse(content=Content(role="model", parts=parts))

    @staticmethod
    def _parse_response(text: str) -> LlmResponse:
        """Parse LLM text response, extracting function_call JSON if present.

        If the text contains a ``{"function_call": {"name": ..., "arguments": ...}}``
        JSON object, it is extracted and returned as a ``Part(function_call=...)``.
        Otherwise the full text is returned as ``Part(text=...)``.
        """
        from ..events.event import Content, FunctionCall, Part

        parsed = _extract_function_call(text)
        if parsed:
            fc_data = parsed["function_call"]
            fc = FunctionCall(
                name=fc_data["name"],
                args=fc_data.get("arguments", fc_data.get("args", {})),
            )
            return LlmResponse(
                content=Content(role="model", parts=[Part(function_call=fc)])
            )

        return LlmResponse(
            content=Content(role="model", parts=[Part(text=text)])
        )

    @staticmethod
    def _tool_calls_response(calls: list[ACPToolCall]) -> LlmResponse:
        """Convert MCP-captured calls into SoulBot's normal host-tool contract."""
        from ..events.event import Content, FunctionCall, Part

        return LlmResponse(
            content=Content(
                role="model",
                parts=[
                    Part(
                        function_call=FunctionCall(
                            id=call.id,
                            name=call.name,
                            args=call.arguments,
                        )
                    )
                    for call in calls
                ],
            )
        )

    @staticmethod
    def _latest_tool_results(llm_request: LlmRequest) -> list[ACPToolResult]:
        """Extract only the trailing tool-result wave from a host request."""
        if not llm_request.contents:
            return []
        trailing = llm_request.contents[-1]
        responses = [
            part.function_response
            for part in trailing.parts
            if part.function_response is not None
        ]
        if not responses:
            return []

        calls_by_id: dict[str, Any] = {}
        calls_by_name: dict[str, list[Any]] = {}
        for content in llm_request.contents:
            for part in content.parts:
                call = part.function_call
                if call is None:
                    continue
                calls_by_id[call.id] = call
                calls_by_name.setdefault(call.name, []).append(call)

        results: list[ACPToolResult] = []
        for response in responses:
            call = calls_by_id.get(response.id)
            if call is None:
                named = calls_by_name.get(response.name, [])
                call = named[-1] if named else None
            if call is None:
                continue
            results.append(
                ACPToolResult(
                    id=response.id or call.id,
                    name=response.name,
                    arguments=copy.deepcopy(call.args),
                    response=copy.deepcopy(response.response),
                )
            )
        return results

