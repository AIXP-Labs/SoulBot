"""Production middleware — rate limiting, API key auth, trace ID."""

from __future__ import annotations

import hmac
import ipaddress
import re
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Callable
from urllib.parse import urlsplit

from starlette.types import ASGIApp, Message, Receive, Scope, Send


class _RequestBodyTooLarge(Exception):
    pass


class RequestBodyLimitMiddleware:
    """Reject HTTP request bodies that exceed a fixed byte budget.

    Both declared ``Content-Length`` and streamed/chunked bodies are checked.
    The middleware is raw ASGI so the limit applies before request parsing.
    """

    def __init__(self, app: ASGIApp, max_body_bytes: int) -> None:
        if max_body_bytes <= 0:
            raise ValueError("max_body_bytes must be positive")
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        content_length = headers.get(b"content-length")
        if content_length is not None:
            try:
                declared_length = int(content_length)
            except ValueError:
                await self._send_error(scope, receive, send, 400, "Invalid Content-Length")
                return
            if declared_length < 0:
                await self._send_error(scope, receive, send, 400, "Invalid Content-Length")
                return
            if declared_length > self.max_body_bytes:
                await self._send_error(scope, receive, send, 413, "Request body too large")
                return

        received_bytes = 0
        response_started = False
        overflowed = False
        replacing_response = False
        replacement_body_sent = False
        replacement_body = b'{"detail":"Request body too large"}'

        async def limited_receive() -> Message:
            nonlocal overflowed, received_bytes
            message = await receive()
            if message["type"] == "http.request":
                received_bytes += len(message.get("body", b""))
                if received_bytes > self.max_body_bytes:
                    overflowed = True
                    raise _RequestBodyTooLarge
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal replacement_body_sent, replacing_response, response_started
            if overflowed:
                if message["type"] == "http.response.start":
                    replacing_response = True
                    response_started = True
                    await send({
                        "type": "http.response.start",
                        "status": 413,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (
                                b"content-length",
                                str(len(replacement_body)).encode("ascii"),
                            ),
                        ],
                    })
                    return
                if message["type"] == "http.response.body" and replacing_response:
                    if not replacement_body_sent:
                        replacement_body_sent = True
                        await send({
                            "type": "http.response.body",
                            "body": replacement_body,
                        })
                    return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except _RequestBodyTooLarge:
            if response_started:
                raise
            await self._send_error(scope, receive, send, 413, "Request body too large")

    @staticmethod
    async def _send_error(
        scope: Scope,
        receive: Receive,
        send: Send,
        status_code: int,
        detail: str,
    ) -> None:
        body = ('{"detail":"' + detail + '"}').encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": status_code,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        })
        await send({"type": "http.response.body", "body": body})


class SecurityHeadersMiddleware:
    """Attach browser hardening headers to every HTTP response."""

    _HEADERS = (
        (
            b"content-security-policy",
            b"default-src 'self'; base-uri 'none'; object-src 'none'; "
            b"frame-ancestors 'none'; form-action 'self'; "
            b"script-src 'self'; "
            b"style-src 'self' 'unsafe-inline'; "
            b"img-src 'self' data:; "
            b"font-src 'self' data:; "
            b"connect-src 'self'",
        ),
        (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
        (b"referrer-policy", b"no-referrer"),
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"DENY"),
    )

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                raw = message.get("headers", [])
                existing = {name.lower() for name, _ in raw}
                headers = list(raw)
                headers.extend(
                    (name, value)
                    for name, value in self._HEADERS
                    if name not in existing
                )
                content_type = next((value for name, value in raw if name.lower() == b"content-type"), b"")
                media_type = content_type.partition(b";")[0].strip().lower()
                if media_type == b"application/json" or media_type.endswith(b"+json"):
                    # JSON responses may contain private configuration or session data.
                    headers = [(name, value) for name, value in headers if name.lower() != b"cache-control"]
                    headers.append((b"cache-control", b"no-store"))
                elif media_type == b"text/html" and b"cache-control" not in existing:
                    # Revalidate the Dev UI entry page while allowing hashed static assets to cache.
                    headers.append((b"cache-control", b"no-cache"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


def _origin_identity(value: str) -> tuple[str, str, int] | None:
    """Parse an Origin authority without accepting opaque origins or URL paths."""
    if (not value or '?' in value or '#' in value
            or any(ord(char) <= 32 or ord(char) == 127 for char in value)):
        return None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.netloc.endswith(':') or parsed.path or parsed.query or parsed.fragment):
            return None
        host = _origin_host(parsed.hostname)
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == 'https' else 80)
        return (parsed.scheme, host, port) if host and 0 < port <= 65535 else None
    except (ValueError, UnicodeError):
        return None


def _origin_host(value: str) -> str:
    try:
        return ipaddress.ip_address(value).compressed.lower()
    except ValueError:
        # URL origins retain a DNS trailing dot. Folding it would silently
        # expand an explicitly configured UI origin into a different origin.
        return value.encode('idna').decode('ascii').lower()


def _authority_identity(value: str) -> tuple[str, int | None] | None:
    """Parse one exact HTTP Host authority, without DNS or forwarded headers."""
    identity = _origin_identity('http://' + value)
    if identity is None or any(char in value for char in ('*', '\\', ',')):
        return None
    try:
        parsed = urlsplit('http://' + value)
        host = identity[1]
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if len(host) > 253 or not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', part)
                                          for part in host.split('.')):
                return None
        return host, parsed.port
    except (ValueError, UnicodeError):
        return None


class HostAuthorityMiddleware:
    """Fence every HTTP method on a known loopback listener.

    Exact configured authorities support deliberate reverse proxies. Without
    them, known loopback binds accept only their local names and bound port;
    other binds retain the existing API-key/CORS contract. Forwarded headers
    never enlarge this boundary. No DNS resolution or wildcard is accepted.
    """

    def __init__(self, app: ASGIApp, *, bind_host: str | None = None,
                 bind_port: int | None = None, allowed_hosts: list[str] | None = None) -> None:
        self.app = app
        self.bind_host = bind_host
        self.bind_port = bind_port
        self.allowed = self.validate_allowed_hosts(allowed_hosts)

    @staticmethod
    def validate_allowed_hosts(values: list[str] | None) -> set[tuple[str, int | None]] | None:
        if values is None:
            return None
        parsed = [_authority_identity(value) for value in values]
        if not parsed or any(value is None for value in parsed):
            raise ValueError('SOULBOT_ALLOWED_HOSTS must contain exact host authorities without wildcards')
        return {value for value in parsed if value is not None}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] != 'http':
            await self.app(scope, receive, send)
            return
        server = scope.get('server')
        host = self.bind_host if self.bind_host is not None else (server[0] if server else None)
        port = self.bind_port if self.bind_port is not None else (server[1] if server else None)
        try:
            normalized = _origin_host(host) if isinstance(host, str) else None
        except (ValueError, UnicodeError):
            normalized = None
        local = normalized in {'127.0.0.1', '::1', 'localhost'}
        if self.allowed is None and not local:
            await self.app(scope, receive, send)
            return
        values = [value.decode('latin-1') for key, value in scope.get('headers', [])
                  if key.lower() == b'host']
        authority = _authority_identity(values[0]) if len(values) == 1 else None
        if authority is None:
            await RequestBodyLimitMiddleware._send_error(scope, receive, send, 400, 'Invalid Host authority')
            return
        request_port = authority[1] or (443 if scope.get('scheme') == 'https' else 80)
        if self.allowed is not None:
            trusted = (authority[0], request_port) in self.allowed or (authority[0], None) in self.allowed
        else:
            names = {normalized, 'localhost'}
            if normalized == 'localhost':
                names.update({'127.0.0.1', '::1'})
            trusted = authority[0] in names and isinstance(port, int) and request_port == port
        if not trusted:
            await RequestBodyLimitMiddleware._send_error(scope, receive, send, 403, 'Untrusted Host authority')
            return
        await self.app(scope, receive, send)


class UnsafeOriginMiddleware:
    """Reject unsafe browser requests from an untrusted Origin.

    Trusted cross-origin UIs use explicit CORS origins; '*' does not disable
    this write boundary. Same-origin identity is checked against the transport
    endpoint (or explicit bind configuration), never a caller's Host alone.
    Non-browser clients without Origin/Fetch-Metadata keep their existing API
    authentication contract. This is independent from Engine business gates.
    """

    def __init__(self, app: ASGIApp, *, allowed_origins: list[str],
                 bind_host: str | None = None, bind_port: int | None = None) -> None:
        self.app = app
        self.allowed = {identity for value in allowed_origins
                        if (identity := _origin_identity(value)) is not None}
        self.bind_host = bind_host
        self.bind_port = bind_port

    def _trusted_bound_origin(self, scope: Scope, origin: tuple[str, str, int],
                              headers: list[tuple[bytes, bytes]]) -> bool:
        scheme = str(scope.get('scheme', 'http')).lower()
        hosts = [value.decode('latin-1') for key, value in headers if key.lower() == b'host']
        if len(hosts) != 1 or _origin_identity(scheme + '://' + hosts[0]) != origin:
            return False
        server = scope.get('server')
        host, port = server if server else (self.bind_host, self.bind_port)
        if not isinstance(host, str) or not isinstance(port, int):
            return False
        try:
            host = _origin_host(host)
        except (ValueError, UnicodeError):
            return False
        trusted_hosts = {host} - {'0.0.0.0', '::'}  # nosec B104: exclude wildcard origins; no socket is bound here
        if host in {'127.0.0.1', '::1', 'localhost'}:
            trusted_hosts.add('localhost')
        return origin[0] == scheme and origin[1] in trusted_hosts and origin[2] == port

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] != 'http' or scope['method'].upper() in {'GET', 'HEAD', 'OPTIONS'}:
            await self.app(scope, receive, send)
            return
        headers = scope.get('headers', [])
        origins = [value.decode('latin-1') for key, value in headers if key.lower() == b'origin']
        trusted = False
        if len(origins) == 1:
            origin = _origin_identity(origins[0])
            trusted = origin is not None and (
                origin in self.allowed or self._trusted_bound_origin(scope, origin, headers))
        elif not origins:
            sites = [value.decode('latin-1').lower() for key, value in headers
                     if key.lower() == b'sec-fetch-site']
            # A browser which omits Origin must still prove a same-origin
            # transport endpoint; an ordinary CLI supplies neither header.
            if not sites:
                trusted = True
            elif sites == ['same-origin']:
                hosts = [value.decode('latin-1') for key, value in headers if key.lower() == b'host']
                candidate = _origin_identity(str(scope.get('scheme', 'http')) + '://' + hosts[0]) if len(hosts) == 1 else None
                trusted = candidate is not None and self._trusted_bound_origin(scope, candidate, headers)
        if not trusted:
            body = b'{"detail":"Untrusted request origin"}'
            await send({'type': 'http.response.start', 'status': 403, 'headers': [
                (b'content-type', b'application/json'), (b'content-length', str(len(body)).encode())]})
            await send({'type': 'http.response.body', 'body': body})
            return
        await self.app(scope, receive, send)


# ======================================================================
# Rate Limiter
# ======================================================================


class RateLimiter:
    """Sliding-window rate limiter keyed by client identifier (e.g. IP).

    Uses :class:`~collections.deque` per client so expired entries are
    drained from the left in O(k) (where *k* = number of expired) instead
    of rebuilding the entire list on every check.

    Args:
        max_requests: Maximum requests allowed per window.
        window_seconds: Window duration in seconds.
        clock: Monotonic clock override for deterministic tests.
    """

    def __init__(
        self,
        max_requests: int = 60,
        window_seconds: int = 60,
        clock: Callable[[], float] | None = None,
        max_clients: int = 10_000,
    ) -> None:
        if (
            isinstance(max_requests, bool)
            or not isinstance(max_requests, int)
            or max_requests < 1
        ):
            raise ValueError("max_requests must be positive")
        if (
            isinstance(window_seconds, bool)
            or not isinstance(window_seconds, int)
            or window_seconds < 1
        ):
            raise ValueError("window_seconds must be positive")
        if (
            isinstance(max_clients, bool)
            or not isinstance(max_clients, int)
            or max_clients < 1
        ):
            raise ValueError("max_clients must be positive")
        self._max = max_requests
        self._window = window_seconds
        self._max_clients = max_clients
        self._clock = clock or time.monotonic
        self._store: OrderedDict[str, deque[float]] = OrderedDict()

    def is_allowed(self, client_id: str) -> bool:
        """Check whether *client_id* may issue another request."""
        now = self._clock()
        timestamps = self._store.get(client_id)
        if timestamps is None:
            if len(self._store) >= self._max_clients:
                self._store.popitem(last=False)
            timestamps = deque()
            self._store[client_id] = timestamps
        self._store.move_to_end(client_id)
        cutoff = now - self._window
        # Drain expired entries from the left — O(k) amortised
        while timestamps and timestamps[0] < cutoff:
            timestamps.popleft()
        if len(timestamps) >= self._max:
            return False
        timestamps.append(now)
        return True

    @property
    def retry_after(self) -> int:
        """Seconds clients should wait before retrying."""
        return self._window

    def get_remaining(self, client_id: str) -> int:
        """Return the number of requests still allowed for *client_id*."""
        now = self._clock()
        timestamps = self._store.get(client_id)
        if not timestamps:
            return self._max
        cutoff = now - self._window
        # Count only non-expired entries
        active = sum(1 for t in timestamps if t >= cutoff)
        return max(0, self._max - active)


# ======================================================================
# API Key Authentication
# ======================================================================


MIN_API_KEY_LENGTH = 32
MAX_API_KEY_LENGTH = 4096


def validate_api_key_config(api_key: str) -> str:
    """Validate a configured server API key and return it unchanged.

    Authentication remains optional for loopback-only deployments, but a key
    that is configured must be long enough to be a meaningful remote boundary.
    Entropy heuristics are intentionally avoided because randomly generated
    base64, hex and password-manager values have different alphabets.
    """
    if not api_key:
        return ""
    if len(api_key) < MIN_API_KEY_LENGTH:
        raise ValueError(
            f"SOULBOT_API_KEY must contain at least {MIN_API_KEY_LENGTH} characters"
        )
    if len(api_key) > MAX_API_KEY_LENGTH:
        raise ValueError(
            f"SOULBOT_API_KEY must contain at most {MAX_API_KEY_LENGTH} characters"
        )
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in api_key):
        raise ValueError("SOULBOT_API_KEY must not contain whitespace or control characters")
    return api_key


def check_api_key(
    provided_key: str,
    expected_key: str | None = None,
) -> bool:
    """Validate an API key using constant-time comparison.

    If *expected_key* is ``None`` or empty, authentication is disabled
    (always returns ``True``).
    """
    if not expected_key:
        return True  # auth disabled
    return hmac.compare_digest(provided_key.encode(), expected_key.encode())


# ======================================================================
# Trace ID
# ======================================================================


def generate_trace_id(incoming: str | None = None) -> str:
    """Return *incoming* if provided, otherwise generate a new trace ID."""
    if incoming:
        return incoming
    return uuid.uuid4().hex[:8]
