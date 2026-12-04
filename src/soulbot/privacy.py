"""Privacy-safe exception formatting for durable and user-visible surfaces."""

from __future__ import annotations

import hashlib
import re
import secrets
import urllib.parse

from soulacp.privacy import public_exception_summary as _public_exception_summary


_RUNTIME_REF_SALT = secrets.token_bytes(16)
_SECRET_TERMS = frozenset({
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASS",
    "PASSWD",
    "KEY",
    "CREDENTIAL",
    "CREDENTIALS",
    "AUTH",
    "AUTHORIZATION",
    "COOKIE",
})
_SECRET_KEY_PAIRS = frozenset({
    ("ACCESS", "KEY"),
    ("API", "KEY"),
    ("AUTH", "HEADER"),
    ("AUTHORIZATION", "HEADER"),
    ("PRIVATE", "KEY"),
    ("SIGNING", "KEY"),
})
_SECRET_SUFFIXES = (
    "_CONNECTION_STRING",
    "_DSN",
    "_HEADERS",
    "_DATABASE_URL",
    "_DATABASE_URI",
    "_DB_URL",
    "_BROKER_URL",
    "_MONGO_URI",
    "_MONGODB_URI",
    "_AMQP_URL",
)
_SECRET_EXACT_KEYS = frozenset({"DATABASE_URL", "REDIS_URL"})


def public_exception_summary(exc: BaseException) -> str:
    """Return an exception summary that never includes arbitrary message text."""
    return _public_exception_summary(exc)


def is_secret_key(key: str) -> bool:
    """Return whether a field name conventionally identifies a secret."""
    camel_split = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", key)
    normalized = re.sub(r"[^A-Za-z0-9]+", "_", camel_split).strip("_").upper()
    parts = [part for part in normalized.split("_") if part]
    if not parts:
        return False
    if parts[-1] in _SECRET_TERMS:
        return True
    if any(part in {"TOKEN", "SECRET", "PASSWORD"} for part in parts):
        return True
    if any(pair in _SECRET_KEY_PAIRS for pair in zip(parts, parts[1:], strict=False)):
        return True
    return normalized in _SECRET_EXACT_KEYS or normalized.endswith(_SECRET_SUFFIXES)


def is_credential_url(value: str) -> bool:
    """Recognize URL userinfo and named query/fragment credentials.

    Only conventional secret field names are inspected. Public paths and
    ordinary query/route fragments are not treated as credential values.
    ``parse_qsl`` decodes percent-encoded field names, never environment data.
    """
    candidate = value.strip().strip("'\"")
    if "://" not in candidate:
        return False
    try:
        parsed = urllib.parse.urlsplit(candidate)
    except ValueError:
        return False
    if parsed.username is not None or parsed.password is not None:
        return True
    for parameters in (parsed.query, parsed.fragment):
        for key, parameter in urllib.parse.parse_qsl(parameters, keep_blank_values=True):
            # A hash-router path is not an OAuth-style parameter name.
            if any(char in key for char in "/?#"):
                continue
            if parameter and is_secret_key(key):
                return True
    return False


def opaque_runtime_ref(value: object, *, digest_size: int = 6) -> str:
    """Return a stable, non-reversible reference valid for this process only."""
    if value is None or value == "":
        return ""
    if not 4 <= digest_size <= 32:
        raise ValueError("digest_size must be between 4 and 32")
    return hashlib.blake2s(
        str(value).encode("utf-8", "replace"),
        key=_RUNTIME_REF_SALT,
        digest_size=digest_size,
    ).hexdigest()


__all__ = [
    "is_credential_url",
    "is_secret_key",
    "opaque_runtime_ref",
    "public_exception_summary",
]
