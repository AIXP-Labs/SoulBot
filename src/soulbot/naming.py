"""Shared public naming contracts."""

from __future__ import annotations

import re


AGENT_NAME_PATTERN = r"[A-Za-z][A-Za-z0-9_]{0,55}"
AGENT_NAME_RE = re.compile(rf"^{AGENT_NAME_PATTERN}$")
RUNTIME_AGENT_NAME_PATTERN = r"[A-Za-z][A-Za-z0-9_-]{0,55}"
RUNTIME_AGENT_NAME_RE = re.compile(rf"^{RUNTIME_AGENT_NAME_PATTERN}$")
RESERVED_AGENT_NAMES = frozenset({"user"})


def is_valid_agent_name(name: object) -> bool:
    """Return whether *name* satisfies the filesystem/API contract."""
    return (
        isinstance(name, str)
        and AGENT_NAME_RE.fullmatch(name) is not None
        and name not in RESERVED_AGENT_NAMES
    )


def validate_agent_name(name: object) -> str:
    """Validate and return one filesystem/API Agent name."""
    if not isinstance(name, str) or AGENT_NAME_RE.fullmatch(name) is None:
        raise ValueError(
            "Invalid agent name: expected a letter followed by up to "
            "55 letters, digits, or underscores"
        )
    if name in RESERVED_AGENT_NAMES:
        raise ValueError(
            f"Invalid agent name '{name}': reserved for end-user events"
        )
    return name


def validate_runtime_agent_name(name: object) -> str:
    """Validate an Agent routing identifier, retaining legacy hyphens."""
    if (
        not isinstance(name, str)
        or RUNTIME_AGENT_NAME_RE.fullmatch(name) is None
    ):
        raise ValueError(
            "Invalid agent name: expected a letter followed by up to "
            "55 letters, digits, underscores, or hyphens"
        )
    if name in RESERVED_AGENT_NAMES:
        raise ValueError(
            f"Invalid agent name '{name}': reserved for end-user events"
        )
    return name
