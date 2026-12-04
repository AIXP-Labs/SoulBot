"""Optional in-process AIQP attachment points, with no AIQP dependency.

Only a host object explicitly supplied to ``create_app`` or ``Runner`` enables
these hooks. A turn is task-local internal state, never a model argument or a
tool context capability. This is a development attachment, not a process or
multi-user security boundary.
"""

from __future__ import annotations

import inspect
from contextlib import contextmanager
from contextvars import ContextVar


_ACTIVE_TURN: ContextVar[object | None] = ContextVar("soulbot_aiqp_turn", default=None)
_SCOPE_TURN = "soulbot.aiqp.turn"


async def maybe_await(value):
    return await value if inspect.isawaitable(value) else value


def current_turn():
    return _ACTIVE_TURN.get()


@contextmanager
def activate_turn(turn):
    token = _ACTIVE_TURN.set(turn)
    try:
        yield turn
    finally:
        _ACTIVE_TURN.reset(token)


async def capture_http_turn(host, request, *, app_name, user_id, session_id):
    """Retain the actual parsed request body's original bytes before assembly."""
    if host is None:
        return None
    try:
        turn = await maybe_await(host.capture_transport(
            raw=await request.body(),
            transport="http_json",
            app_name=app_name,
            user_id=user_id,
            session_id=session_id,
            message_id=request.headers.get("X-AIQP-Message-Id"),
        ))
    except Exception as exc:
        _http_rejection(exc)
    request.scope[_SCOPE_TURN] = turn
    return turn


def _http_rejection(error):
    code = getattr(error, "code", None)
    if (type(code) is str and 0 < len(code) <= 128 and
            all(char in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_" for char in code)):
        from fastapi import HTTPException
        detail = {"code": code}
        state = getattr(error, "commit_state", None)
        if type(state) is str and state in {"committed", "not_committed", "unknown"}:
            detail["commit_state"] = state
        operation_id = getattr(error, "operation_id", None)
        if (type(operation_id) is str and len(operation_id) == 74 and
                operation_id.startswith("operation-") and
                all(char in "0123456789abcdef" for char in operation_id[10:])):
            detail["operation_id"] = operation_id
        # HTTP 409 rejects this model turn; it never means a prior source
        # transaction was rolled back. A lost commit ACK remains unknown.
        raise HTTPException(409, detail=detail) from None
    raise error


async def bind_http_model_input(turn, **kwargs):
    try:
        return await maybe_await(turn.bind_model_input(**kwargs))
    except Exception as exc:
        _http_rejection(exc)


async def bind_runner_turn(host, *, app_name, user_id, session_id, message):
    if host is None:
        return None
    turn = current_turn()
    if turn is None:
        turn = await maybe_await(host.capture_transport(
            raw=message.encode("utf-8"),
            transport="runner_text",
            app_name=app_name,
            user_id=user_id,
            session_id=session_id,
            message_id=None,
        ))
    await maybe_await(turn.bind_model_input(
        host=host,
        app_name=app_name,
        user_id=user_id,
        session_id=session_id,
        text=message,
    ))
    return turn


async def invoke_registered_tool(tool, *, args, tool_context):
    """Gate the actual object and callback-adjusted arguments at dispatch."""
    turn = current_turn()

    async def dispatch():
        return await tool.run_async(args=args, tool_context=tool_context)

    if turn is None:
        return await dispatch()
    return await maybe_await(turn.invoke_tool(
        tool=tool,
        args=args,
        call_id=tool_context.function_call_id,
        dispatch=dispatch,
    ))


class AIQPOutputMiddleware:
    """Observe actual ASGI body sends, not generated events or SSE yields.

    A returned ``send`` means the ASGI server accepted the bytes. It does not
    prove a network peer received them, rendered them, or read them. Failed
    sends may have partially affected an external transport.
    """

    def __init__(self, app):
        self.app = app
        self.max_input_bytes = 512 * 1024

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        if scope.get("method") == "POST" and scope.get("path") in {"/run", "/runs", "/run_sse"}:
            # Bound the managed entrance before framework JSON/Pydantic parsing.
            # ASGI body bytes are already HTTP transfer-decoded, not TCP bytes.
            chunks = []
            size = 0
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                body = bytes(message.get("body", b""))
                size += len(body)
                if size > self.max_input_bytes or len(chunks) >= 1024:
                    raw = b'{"detail":"AIQP managed input limit exceeded"}'
                    await send({"type": "http.response.start", "status": 413,
                                "headers": [(b"content-type", b"application/json")]})
                    await send({"type": "http.response.body", "body": raw})
                    return
                chunks.append(body)
                if not message.get("more_body", False):
                    break
            original_receive = receive
            replayed = False

            async def buffered_receive():
                nonlocal replayed
                if not replayed:
                    replayed = True
                    return {"type": "http.request", "body": b"".join(chunks), "more_body": False}
                return await original_receive()

            receive = buffered_receive
        response_status = None
        response_headers = ()

        async def observed_send(message):
            nonlocal response_status, response_headers
            turn = scope.get(_SCOPE_TURN)
            if message["type"] == "http.response.start":
                response_status = message["status"]
                response_headers = tuple(message.get("headers", ()))
                if turn is not None and hasattr(turn, "response_headers"):
                    supplied = await maybe_await(turn.response_headers())
                    if supplied:
                        allowed = {f"x-aiqp-{kind}-{field}".encode("ascii")
                                   for kind in ("source", "snapshot", "adoption")
                                   for field in ("id", "digest")}
                        if (type(supplied) not in (list, tuple) or len(supplied) > 6 or
                                any(type(pair) not in (list, tuple) or len(pair) != 2
                                    or pair[0] not in allowed or type(pair[1]) is not bytes
                                    or not 0 < len(pair[1]) <= 512
                                    or any(byte < 33 or byte > 126 for byte in pair[1])
                                    for pair in supplied) or
                                len({pair[0] for pair in supplied}) != len(supplied)):
                            raise ValueError("Invalid AIQP response headers")
                        reserved = {name.lower() for name, _ in supplied}
                        headers = [(name, value) for name, value in response_headers if name.lower() not in reserved]
                        response_headers = tuple(headers) + tuple(supplied)
                        message = {**message, "headers": list(response_headers)}
                await send(message)
                return
            if turn is None or message["type"] != "http.response.body":
                await send(message)
                return
            body = bytes(message.get("body", b""))
            more_body = bool(message.get("more_body", False))
            # The permit is local opaque state: model bytes cannot provide it.
            permit = await maybe_await(turn.before_send(
                body=body,
                more_body=more_body,
                status=response_status,
                headers=response_headers,
            ))
            try:
                await send(message)
            except BaseException as exc:
                await maybe_await(turn.send_failed(
                    permit=permit,
                    error_type=type(exc).__name__,
                ))
                raise
            await maybe_await(turn.after_send(permit=permit))

        await self.app(scope, receive, observed_send)
