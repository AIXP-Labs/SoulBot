"""Native MCP bridge for host-executed SoulBot tools over ACP.

ACP agents such as Claude Code do not treat tool schemas embedded in user text
as trusted tool declarations.  This bridge advertises the schemas through the
agent's client-MCP channel, captures calls, and lets ``LlmAgent`` execute them
through SoulBot's existing callback, timeout, state, and audit machinery.
"""

from __future__ import annotations

import asyncio
import atexit
import copy
import hashlib
import json
import logging
import secrets
import socket
import threading
import time
import uuid
import weakref
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Sequence

import sse_starlette
import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ContentBlock, Tool as MCPTool
from sse_starlette.sse import AppStatus

from .._json import loads_strict
from ..tools.base_tool import WAIT_FOR_PREVIOUS_ARGUMENT

logger = logging.getLogger(__name__)

_MAX_CLIENTS = 1024
_MAX_TOOL_CALLS_PER_TURN = 64
_MAX_SESSION_BINDINGS_PER_CLIENT = 256
_MAX_TOOLS_PER_CLIENT = 256
_MAX_TOOL_SCHEMA_CHARS = 2 * 1024 * 1024
_MAX_MCP_HTTP_BODY_BYTES = 2 * 1024 * 1024
_MAX_MCP_HTTP_BODY_MESSAGES = 1024
_MAX_MCP_REQUEST_REPLAYS_PER_TURN = 128
_START_TIMEOUT_SECONDS = 10.0
_GRACEFUL_SHUTDOWN_SECONDS = 2.0
_SHUTDOWN_JOIN_SECONDS = 5.0
_TOKEN_CONTEXT: ContextVar[str | None] = ContextVar(
    "soulbot_acp_mcp_token",
    default=None,
)
_MCP_REQUEST_REF: ContextVar[str | None] = ContextVar(
    "soulbot_acp_mcp_request_ref",
    default=None,
)


def _ensure_multiloop_sse_runtime() -> None:
    """Reject the legacy process-global SSE shutdown event implementation."""
    if hasattr(AppStatus, "should_exit_event"):
        version = getattr(sse_starlette, "__version__", "unknown")
        raise RuntimeError(
            "SoulBot ACP MCP bridge requires sse-starlette>=3.4.6; "
            f"installed version {version} shares one shutdown event across event "
            "loops. Run: python -m pip install --upgrade -e ."
        )


@dataclass(frozen=True, slots=True)
class ACPToolSpec:
    """One validated MCP-facing tool declaration."""

    name: str
    description: str
    input_schema: dict[str, Any]
    result_match_ignored_arguments: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class ACPToolCall:
    """One MCP call captured for execution by ``LlmAgent``."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ACPToolResult:
    """A completed SoulBot tool result waiting for native MCP retrieval."""

    id: str
    name: str
    arguments: dict[str, Any]
    response: dict[str, Any]


@dataclass(slots=True)
class _ClientRegistration:
    tools: tuple[ACPToolSpec, ...]
    client_ref: weakref.ReferenceType[Any] | None
    calls: list[ACPToolCall] = field(default_factory=list)
    completed: list[ACPToolResult] = field(default_factory=list)
    delivered: list[ACPToolResult] = field(default_factory=list)
    responses_by_request: dict[str, dict[str, Any]] = field(default_factory=dict)
    session_by_call: dict[str, str] = field(default_factory=dict)
    primed_call_ids: set[str] = field(default_factory=set)
    active: bool = False
    last_used: float = field(default_factory=time.monotonic)
    lock: Any = field(default_factory=threading.RLock)


def normalize_acp_tool_specs(
    schemas: list[dict[str, Any]],
    host_tools: dict[str, Any] | None = None,
) -> tuple[ACPToolSpec, ...]:
    """Convert OpenAI-style function declarations into bounded MCP specs."""
    if len(schemas) > _MAX_TOOLS_PER_CLIENT:
        raise ValueError(f"ACP MCP tool count exceeds {_MAX_TOOLS_PER_CLIENT}")

    try:
        encoded = json.dumps(
            schemas,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("ACP MCP tool schemas must contain strict JSON values") from exc
    if len(encoded) > _MAX_TOOL_SCHEMA_CHARS:
        raise ValueError(f"ACP MCP tool schemas exceed {_MAX_TOOL_SCHEMA_CHARS} characters")

    specs: list[ACPToolSpec] = []
    names: set[str] = set()
    for index, schema in enumerate(schemas):
        if not isinstance(schema, dict) or schema.get("type") != "function":
            raise ValueError(f"ACP MCP tool schema {index} is not a function declaration")
        declaration = schema.get("function")
        if not isinstance(declaration, dict):
            raise ValueError(f"ACP MCP tool schema {index} has no function object")
        name = declaration.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"ACP MCP tool schema {index} has no valid name")
        if name in names:
            raise ValueError(f"Duplicate ACP MCP tool name: {name}")
        names.add(name)

        description = declaration.get("description", "")
        if not isinstance(description, str):
            raise ValueError(f"ACP MCP tool {name!r} has a non-string description")
        parameters = declaration.get("parameters", {"type": "object"})
        if not isinstance(parameters, dict):
            raise ValueError(f"ACP MCP tool {name!r} has a non-object parameter schema")
        ignored_arguments: frozenset[str] = frozenset()
        host_tool = host_tools.get(name) if host_tools is not None else None
        declares_parameter = getattr(host_tool, "declares_parameter", None)
        if callable(declares_parameter) and not declares_parameter(WAIT_FOR_PREVIOUS_ARGUMENT):
            ignored_arguments = frozenset({WAIT_FOR_PREVIOUS_ARGUMENT})
        specs.append(
            ACPToolSpec(
                name=name,
                description=description,
                input_schema=copy.deepcopy(parameters),
                result_match_ignored_arguments=ignored_arguments,
            )
        )
    return tuple(specs)


def acp_toolset_fingerprint(
    agent_name: str,
    specs: tuple[ACPToolSpec, ...],
    system_prompt: str = "",
) -> str:
    """Return an opaque pool discriminator for stable MCP capabilities.

    ``system_prompt`` remains accepted for call compatibility but is
    deliberately excluded: it is per-turn session metadata, not a physical
    client capability or pool dimension.
    """
    payload = {
        "agent": agent_name,
        "tools": [
            {
                "name": spec.name,
                "description": spec.description,
                "input_schema": spec.input_schema,
                "result_match_ignored_arguments": sorted(spec.result_match_ignored_arguments),
            }
            for spec in specs
        ],
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:24]


class _TokenAuthMiddleware:
    """Restrict the local MCP endpoint to registered bearer tokens."""

    def __init__(
        self, app: Any, bridge: "ACPToolBridge", stream_drain: asyncio.Event | None = None,
    ) -> None:
        self._app = app
        self._bridge = bridge
        self._stream_drain = stream_drain

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self._app(scope, receive, send)
            return

        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", [])
        }
        authorization = headers.get("authorization", "")
        prefix = "Bearer "
        token = authorization[len(prefix) :] if authorization.startswith(prefix) else ""
        if not token or not self._bridge.has_registration(token):
            await self._send_error(send, 401, b'{"error":"unauthorized"}')
            return

        context_token = _TOKEN_CONTEXT.set(token)
        try:
            bounded = await self._bounded_receive(
                scope,
                headers,
                receive,
                send,
            )
            if bounded is not None:
                bounded_receive, request_ref = bounded
                request_token = _MCP_REQUEST_REF.set(request_ref)
                try:
                    if (
                        self._stream_drain is not None
                        and scope.get("method") == "GET"
                        and "text/event-stream" in headers.get("accept", "")
                    ):
                        await self._serve_drainable_stream(scope, bounded_receive, send, self._stream_drain)
                    else:
                        await self._app(scope, bounded_receive, send)
                finally:
                    _MCP_REQUEST_REF.reset(request_token)
        finally:
            _TOKEN_CONTEXT.reset(context_token)

    async def _serve_drainable_stream(
        self, scope: dict, receive: Any, send: Any, stream_drain: asyncio.Event,
    ) -> None:
        """Give the owned MCP stream a local disconnect and a complete HTTP EOF."""
        drained = stream_started = response_finished = False

        async def receive_or_drain() -> dict:
            nonlocal drained
            if not stream_drain.is_set():
                async with asyncio.TaskGroup() as tasks:
                    incoming = tasks.create_task(receive())
                    closing = tasks.create_task(stream_drain.wait())
                    done, pending = await asyncio.wait(
                        (incoming, closing), return_when=asyncio.FIRST_COMPLETED,
                    )
                    for task in pending:
                        task.cancel()
                if incoming in done:
                    return incoming.result()
            drained = True
            return {"type": "http.disconnect"}

        async def watch_response(message: dict) -> None:
            nonlocal stream_started, response_finished
            await send(message)
            if message["type"] == "http.response.start":
                stream_started = any(
                    key.lower() == b"content-type" and value.split(b";", 1)[0].strip().lower() == b"text/event-stream"
                    for key, value in message.get("headers", [])
                )
            if message["type"] == "http.response.body":
                response_finished = not message.get("more_body", False)

        await self._app(scope, receive_or_drain, watch_response)
        if drained and stream_started and not response_finished:
            await send({"type": "http.response.body", "body": b"", "more_body": False})

    async def _bounded_receive(
        self,
        scope: dict,
        headers: dict[str, str],
        receive: Any,
        send: Any,
    ) -> tuple[Any, str | None] | None:
        """Buffer and bound authenticated MCP POST bodies before dispatch."""
        if scope.get("method", "").upper() != "POST":
            return receive, None

        content_length = headers.get("content-length")
        if content_length is not None:
            try:
                declared_length = int(content_length)
            except ValueError:
                await self._send_error(send, 400, b'{"error":"invalid_content_length"}')
                return None
            if declared_length < 0:
                await self._send_error(send, 400, b'{"error":"invalid_content_length"}')
                return None
            if declared_length > _MAX_MCP_HTTP_BODY_BYTES:
                await self._send_error(send, 413, b'{"error":"request_too_large"}')
                return None

        def disconnect_replay(first_message: dict[str, Any]) -> Any:
            disconnected = False

            async def replay_disconnect() -> dict[str, Any]:
                nonlocal disconnected
                if not disconnected:
                    disconnected = True
                    return first_message
                return await receive()

            return replay_disconnect

        body = bytearray()
        message_count = 0
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                return disconnect_replay(message), None
            if message.get("type") != "http.request":
                await self._send_error(send, 400, b'{"error":"invalid_request_body"}')
                return None

            message_count += 1
            chunk = message.get("body", b"")
            if not isinstance(chunk, bytes):
                await self._send_error(send, 400, b'{"error":"invalid_request_body"}')
                return None
            if (
                message_count > _MAX_MCP_HTTP_BODY_MESSAGES
                or len(body) + len(chunk) > _MAX_MCP_HTTP_BODY_BYTES
            ):
                await self._send_error(send, 413, b'{"error":"request_too_large"}')
                return None
            body.extend(chunk)
            if not message.get("more_body", False):
                break

        replayed = False

        async def replay_body() -> dict[str, Any]:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {
                    "type": "http.request",
                    "body": bytes(body),
                    "more_body": False,
                }
            return await receive()

        try:
            payload = loads_strict(bytes(body))
        except (RecursionError, TypeError, UnicodeError, ValueError):
            await self._send_error(send, 400, b'{"error":"invalid_json"}')
            return None
        return replay_body, self._request_ref_from_payload(payload)

    @staticmethod
    def _request_ref(body: bytes) -> str | None:
        """Hash one bounded JSON-RPC tool request for retry idempotency."""
        try:
            payload = loads_strict(body)
        except (RecursionError, TypeError, UnicodeError, ValueError):
            return None
        return _TokenAuthMiddleware._request_ref_from_payload(payload)

    @staticmethod
    def _request_ref_from_payload(payload: Any) -> str | None:
        if (
            not isinstance(payload, dict)
            or payload.get("method") != "tools/call"
            or "id" not in payload
        ):
            return None
        try:
            canonical = json.dumps(
                payload,
                ensure_ascii=True,
                separators=(",", ":"),
                sort_keys=True,
                allow_nan=False,
            ).encode("ascii")
        except (RecursionError, TypeError, ValueError):
            return None
        return hashlib.sha256(canonical).hexdigest()[:24]

    @staticmethod
    async def _send_error(send: Any, status: int, body: bytes) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


class _BridgeFastMCP(FastMCP):
    """FastMCP server whose tool catalog is selected by connection token."""

    def __init__(self, bridge: "ACPToolBridge") -> None:
        self._bridge = bridge
        super().__init__(
            "SoulBot host tools",
            instructions=getattr(bridge, "instructions", None) or (
                "These tools delegate execution to the SoulBot host. "
                "After a call is accepted, end the turn and wait for the host result."
            ),
            stateless_http=True,
            json_response=True,
            log_level="WARNING",
        )

    async def list_tools(self) -> list[MCPTool]:
        token = self._required_token()
        return [
            MCPTool(
                name=spec.name,
                description=spec.description,
                inputSchema=copy.deepcopy(spec.input_schema),
            )
            for spec in self._bridge.get_specs(token)
        ]

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
    ) -> Sequence[ContentBlock] | dict[str, Any]:
        token = self._required_token()
        try:
            return await self._bridge.dispatch_call(token, name, arguments)
        except (KeyError, RuntimeError, ValueError) as exc:
            raise ToolError(str(exc)) from exc

    @staticmethod
    def _required_token() -> str:
        token = _TOKEN_CONTEXT.get()
        if not token:
            raise ToolError("Missing SoulBot MCP client identity")
        return token


class _BridgeServer(uvicorn.Server):
    def __init__(self, config: uvicorn.Config, stream_drain: asyncio.Event) -> None:
        super().__init__(config)
        self._stream_drain = stream_drain

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        # This server runs off the main thread and has no process signal handler.
        self._stream_drain.set()
        await super().shutdown(sockets)


class ACPToolBridge:
    """Process-local MCP server and per-ACP-client call registry."""

    def __init__(self) -> None:
        self._registrations: dict[str, _ClientRegistration] = {}
        self._registry_lock = threading.RLock()
        self._start_lock = threading.Lock()
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._url: str | None = None
        self._shutdown_registered = False
        self._stopping = False

    async def ensure_started(self) -> str:
        """Start the loopback MCP server once and return its endpoint."""
        return await asyncio.to_thread(self._ensure_started_sync)

    def _ensure_started_sync(self) -> str:
        with self._start_lock:
            if self._stopping:
                raise RuntimeError("SoulBot ACP MCP bridge shutdown is incomplete; retry shutdown before restarting")
            if self._url is not None and self._thread is not None and self._thread.is_alive():
                return self._url

            _ensure_multiloop_sse_runtime()
            mcp = _BridgeFastMCP(self)
            stream_drain = asyncio.Event()
            app = _TokenAuthMiddleware(mcp.streamable_http_app(), self, stream_drain)
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", 0))
            sock.listen(128)
            port = int(sock.getsockname()[1])
            server = _BridgeServer(
                uvicorn.Config(
                    app,
                    log_level="warning",
                    access_log=False,
                    lifespan="on",
                    ws="none",
                    timeout_graceful_shutdown=_GRACEFUL_SHUTDOWN_SECONDS,
                ),
                stream_drain,
            )
            thread = threading.Thread(
                target=lambda: asyncio.run(server.serve(sockets=[sock])),
                name="soulbot-acp-mcp",
                daemon=True,
            )
            thread.start()

            deadline = time.monotonic() + _START_TIMEOUT_SECONDS
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.02)
            if not server.started:
                server.should_exit = True
                thread.join(timeout=1.0)
                sock.close()
                raise RuntimeError("SoulBot ACP MCP bridge failed to start")

            self._server = server
            self._thread = thread
            self._url = f"http://127.0.0.1:{port}/mcp"
            if not self._shutdown_registered:
                atexit.register(self.shutdown)
                self._shutdown_registered = True
            return self._url

    def register_client(
        self,
        specs: tuple[ACPToolSpec, ...],
        client: Any,
    ) -> str:
        """Register one physical ACP client and return its bearer token."""
        with self._registry_lock:
            self._prune_dead_locked()
            if len(self._registrations) >= _MAX_CLIENTS:
                raise RuntimeError("SoulBot ACP MCP client registry is full")
            token = secrets.token_urlsafe(32)
            while token in self._registrations:
                token = secrets.token_urlsafe(32)
            try:
                client_ref: weakref.ReferenceType[Any] | None = weakref.ref(client)
            except TypeError:
                client_ref = None
            self._registrations[token] = _ClientRegistration(
                tools=copy.deepcopy(specs),
                client_ref=client_ref,
            )
            return token

    def unregister_client(self, token: str) -> None:
        with self._registry_lock:
            self._registrations.pop(token, None)

    def server_definition(self, token: str) -> dict[str, Any]:
        """Return one ACP wire-shaped HTTP MCP server definition."""
        if not self._url:
            raise RuntimeError("SoulBot ACP MCP bridge is not running")
        return {
            "type": "http",
            "name": "soulbot_host_tools",
            "url": self._url,
            "headers": [
                {"name": "Authorization", "value": f"Bearer {token}"},
            ],
        }

    def has_registration(self, token: str) -> bool:
        with self._registry_lock:
            registration = self._registrations.get(token)
            if registration is None:
                return False
            if registration.client_ref is not None and registration.client_ref() is None:
                self._registrations.pop(token, None)
                return False
            return True

    def get_specs(self, token: str) -> tuple[ACPToolSpec, ...]:
        registration = self._get_registration(token)
        with registration.lock:
            registration.last_used = time.monotonic()
            return copy.deepcopy(registration.tools)

    def begin_capture(self, token: str) -> None:
        registration = self._get_registration(token)
        with registration.lock:
            if registration.active:
                raise RuntimeError("ACP MCP client already has an active prompt")
            registration.calls.clear()
            registration.completed.clear()
            registration.delivered.clear()
            registration.responses_by_request.clear()
            registration.active = True
            registration.last_used = time.monotonic()

    def has_captured_calls(self, token: str) -> bool:
        """Return whether native MCP selected a host tool in the active turn."""
        registration = self._get_registration(token)
        with registration.lock:
            return registration.active and bool(registration.calls)

    def finish_capture(self, token: str) -> list[ACPToolCall]:
        registration = self._get_registration(token)
        with registration.lock:
            calls = list(registration.calls)
            for call_id in registration.primed_call_ids:
                registration.session_by_call.pop(call_id, None)
            registration.calls.clear()
            registration.completed.clear()
            registration.delivered.clear()
            registration.responses_by_request.clear()
            registration.primed_call_ids.clear()
            registration.active = False
            registration.last_used = time.monotonic()
            return calls

    def abort_capture(self, token: str) -> None:
        registration = self._get_registration(token)
        with registration.lock:
            abandoned_call_ids = {
                call.id for call in registration.calls
            } | registration.primed_call_ids
            for call_id in abandoned_call_ids:
                registration.session_by_call.pop(call_id, None)
            registration.calls.clear()
            registration.completed.clear()
            registration.delivered.clear()
            registration.responses_by_request.clear()
            registration.primed_call_ids.clear()
            registration.active = False
            registration.last_used = time.monotonic()

    def capture_call(
        self,
        token: str,
        name: str,
        arguments: dict[str, Any],
    ) -> ACPToolCall:
        registration = self._get_registration(token)
        with registration.lock:
            if not registration.active:
                raise RuntimeError("SoulBot host is not accepting tool calls for this turn")
            if name not in {spec.name for spec in registration.tools}:
                raise KeyError(f"Unknown SoulBot host tool: {name}")
            if not isinstance(arguments, dict):
                raise ValueError("SoulBot host tool arguments must be an object")

            if len(registration.calls) >= _MAX_TOOL_CALLS_PER_TURN:
                raise RuntimeError(
                    f"SoulBot host tool call limit {_MAX_TOOL_CALLS_PER_TURN} exceeded"
                )
            call = ACPToolCall(
                id=str(uuid.uuid4()),
                name=name,
                arguments=copy.deepcopy(arguments),
            )
            registration.calls.append(call)
            client = registration.client_ref() if registration.client_ref is not None else None
            session_id = getattr(client, "session_id", None)
            if isinstance(session_id, str) and session_id:
                while len(registration.session_by_call) >= _MAX_SESSION_BINDINGS_PER_CLIENT:
                    oldest = next(iter(registration.session_by_call))
                    registration.session_by_call.pop(oldest, None)
                registration.session_by_call[call.id] = session_id
            registration.last_used = time.monotonic()
            return call

    def prime_results(self, token: str, results: list[ACPToolResult]) -> None:
        """Make completed host results retrievable during the active MCP turn."""
        registration = self._get_registration(token)
        with registration.lock:
            if not registration.active:
                raise RuntimeError("ACP MCP client has no active prompt")
            if len(results) > _MAX_TOOL_CALLS_PER_TURN:
                raise ValueError(
                    f"ACP MCP completed-result count exceeds {_MAX_TOOL_CALLS_PER_TURN}"
                )
            result_ids = [result.id for result in results]
            if len(result_ids) != len(set(result_ids)):
                raise ValueError("ACP MCP completed-result IDs must be unique")
            registration.completed = copy.deepcopy(results)
            registration.primed_call_ids = {result.id for result in results}
            registration.last_used = time.monotonic()

    def owns_session(self, session_id: str, *, client_matches) -> bool:
        """Check whether the requested scope still owns this native session."""
        with self._registry_lock:
            registrations = list(self._registrations.values())
        for registration in registrations:
            with registration.lock:
                client = registration.client_ref() if registration.client_ref is not None else None
                if (client is not None and client.session_id == session_id
                        and client.is_connected and client_matches(client)):
                    return True
        return False

    def find_session_id(self, results: list[ACPToolResult], *, client_matches=None) -> str | None:
        """Resolve completed call IDs to one exact ACP session, if still live."""
        if not results:
            return None
        call_ids = {result.id for result in results}
        if client_matches is not None and len(call_ids) != len(results):
            return None
        match = None
        with self._registry_lock:
            registrations = list(self._registrations.values())
        for registration in registrations:
            with registration.lock:
                if client_matches is not None:
                    client = registration.client_ref() if registration.client_ref is not None else None
                    if client is None or not client_matches(client):
                        continue
                sessions = {
                    registration.session_by_call[call_id]
                    for call_id in call_ids
                    if call_id in registration.session_by_call
                }
                if len(sessions) == 1 and all(
                    call_id in registration.session_by_call for call_id in call_ids
                ):
                    session_id = next(iter(sessions))
                    if client_matches is None:
                        return session_id
                    if client.session_id != session_id:
                        continue
                    if match is not None:
                        return None
                    match = session_id
        return match

    async def dispatch_call(self, token: str, name: str, arguments: dict[str, Any]):
        return self.handle_call(token, name, arguments)

    def handle_call(
        self,
        token: str,
        name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        """Return a cached result or capture a new host-execution request."""
        registration = self._get_registration(token)
        with registration.lock:
            if not registration.active:
                raise RuntimeError("SoulBot host is not accepting tool calls for this turn")
            spec = next(
                (spec for spec in registration.tools if spec.name == name),
                None,
            )
            if spec is None:
                raise KeyError(f"Unknown SoulBot host tool: {name}")
            if not isinstance(arguments, dict):
                raise ValueError("SoulBot host tool arguments must be an object")

            request_ref = _MCP_REQUEST_REF.get()
            if request_ref is not None:
                previous = registration.responses_by_request.get(request_ref)
                if previous is not None:
                    registration.last_used = time.monotonic()
                    return copy.deepcopy(previous)

            argument_key = self._argument_key(
                arguments,
                ignored=spec.result_match_ignored_arguments,
            )
            for index, completed in enumerate(registration.completed):
                if (
                    completed.name == name
                    and self._argument_key(
                        completed.arguments,
                        ignored=spec.result_match_ignored_arguments,
                    )
                    == argument_key
                ):
                    registration.completed.pop(index)
                    registration.delivered.append(completed)
                    registration.last_used = time.monotonic()
                    payload = self._completed_payload(
                        completed,
                        remaining=len(registration.completed),
                    )
                    self._remember_response(registration, request_ref, payload)
                    return payload
            # Retry the latest delivered result only after every matching queued
            # result has been consumed. This keeps retrieval idempotent without
            # collapsing two legitimate host calls that used identical arguments.
            for delivered in reversed(registration.delivered):
                if (
                    delivered.name == name
                    and self._argument_key(
                        delivered.arguments,
                        ignored=spec.result_match_ignored_arguments,
                    )
                    == argument_key
                ):
                    registration.last_used = time.monotonic()
                    payload = self._completed_payload(
                        delivered,
                        remaining=len(registration.completed),
                    )
                    self._remember_response(registration, request_ref, payload)
                    return payload

            call = self.capture_call(token, name, arguments)
            payload = {
                "soulbot_status": "accepted",
                "call_id": call.id,
                "message": (
                    "The SoulBot host accepted this tool request. End this turn now; "
                    "the next prompt will tell you when the result is ready to retrieve."
                ),
            }
            self._remember_response(registration, request_ref, payload)
            return payload

    @staticmethod
    def _remember_response(
        registration: _ClientRegistration,
        request_ref: str | None,
        payload: dict[str, Any],
    ) -> None:
        if request_ref is None:
            return
        while len(registration.responses_by_request) >= _MAX_MCP_REQUEST_REPLAYS_PER_TURN:
            oldest = next(iter(registration.responses_by_request))
            registration.responses_by_request.pop(oldest, None)
        registration.responses_by_request[request_ref] = copy.deepcopy(payload)

    @staticmethod
    def _completed_payload(
        completed: ACPToolResult,
        *,
        remaining: int,
    ) -> dict[str, Any]:
        return {
            "soulbot_status": "completed",
            "call_id": completed.id,
            "tool": completed.name,
            "result": copy.deepcopy(completed.response),
            "remaining_cached_results": remaining,
        }

    def shutdown(self) -> None:
        """Stop the owned server, retaining ownership if cleanup is incomplete."""
        with self._start_lock:
            server = self._server
            thread = self._thread
            self._stopping = True
            if server is not None:
                server.should_exit = True
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=_SHUTDOWN_JOIN_SECONDS)
            if thread is not None and thread.is_alive():
                raise RuntimeError("SoulBot ACP MCP bridge shutdown is incomplete; owned server thread is still running")
            self._server = None
            self._thread = None
            self._url = None
            with self._registry_lock:
                self._registrations.clear()
            self._stopping = False

    def _get_registration(self, token: str) -> _ClientRegistration:
        with self._registry_lock:
            registration = self._registrations.get(token)
            if registration is None:
                raise KeyError("Unknown SoulBot MCP client")
            if registration.client_ref is not None and registration.client_ref() is None:
                self._registrations.pop(token, None)
                raise KeyError("Expired SoulBot MCP client")
            return registration

    def _prune_dead_locked(self) -> None:
        dead = [
            token
            for token, registration in self._registrations.items()
            if registration.client_ref is not None and registration.client_ref() is None
        ]
        for token in dead:
            self._registrations.pop(token, None)

    @staticmethod
    def _argument_key(
        arguments: dict[str, Any],
        *,
        ignored: frozenset[str] = frozenset(),
    ) -> str:
        normalized = (
            {key: value for key, value in arguments.items() if key not in ignored}
            if ignored
            else arguments
        )
        try:
            return json.dumps(
                normalized,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
                allow_nan=False,
            )
        except (TypeError, ValueError) as exc:
            raise ValueError("SoulBot host tool arguments must be strict JSON") from exc


_BRIDGE = ACPToolBridge()


def get_acp_tool_bridge() -> ACPToolBridge:
    """Return the process-local ACP tool bridge."""
    return _BRIDGE


__all__ = [
    "ACPToolBridge",
    "ACPToolCall",
    "ACPToolResult",
    "ACPToolSpec",
    "acp_toolset_fingerprint",
    "get_acp_tool_bridge",
    "normalize_acp_tool_specs",
]
