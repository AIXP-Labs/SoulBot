"""State-free session list projections and scoped keyset pagination.

A cursor is a position, never an authorization token. Backends must always
apply the explicit app/user/agent scope in addition to its ordering key.
"""
from __future__ import annotations

import base64
from dataclasses import asdict, dataclass
import hashlib
import json
import math

from .session import Session

MAX_SESSION_PAGE_SIZE = 500
MAX_SESSION_CURSOR_CHARS = 4096


@dataclass(frozen=True)
class SessionSummary:
    id: str
    app_name: str
    user_id: str
    agent_name: str
    last_agent: str
    title: str
    created_at: float
    last_update_time: float

    @classmethod
    def from_session(cls, session: Session) -> SessionSummary:
        return cls(**{name: getattr(session, name) for name in cls.__dataclass_fields__})

    def as_dict(self) -> dict:
        return asdict(self)

    @property
    def order_key(self) -> tuple[float, float, str]:
        return self.last_update_time, self.created_at, self.id


@dataclass(frozen=True)
class SessionSummaryPage:
    items: list[SessionSummary]
    next_cursor: str | None = None


def _scope(app_name: str, user_id: str, agent_name: str) -> str:
    raw = json.dumps([app_name, user_id, agent_name], ensure_ascii=False).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def page_position(
    app_name: str, user_id: str, agent_name: str, *,
    limit: int | None, cursor: str | None,
) -> tuple[float, float, str] | None:
    if limit is not None and (type(limit) is not int or not 1 <= limit <= MAX_SESSION_PAGE_SIZE):
        raise ValueError('Session page limit must be between 1 and 500')
    if cursor is None:
        return None
    if limit is None:
        raise ValueError('Session cursor requires a page limit')
    if not isinstance(cursor, str) or not 0 < len(cursor) <= MAX_SESSION_CURSOR_CHARS:
        raise ValueError('Invalid session cursor')
    try:
        raw = base64.b64decode(cursor + '=' * (-len(cursor) % 4), altchars=b'-_', validate=True)
        value = json.loads(raw)
        if (not isinstance(value, list) or len(value) != 5
                or type(value[0]) is not int or value[0] != 1
                or value[1] != _scope(app_name, user_id, agent_name)
                or any(type(number) not in (int, float) or not math.isfinite(number) for number in value[2:4])
                or not isinstance(value[4], str) or not value[4]):
            raise ValueError
        return float(value[2]), float(value[3]), value[4]
    except (ValueError, TypeError, OverflowError, UnicodeError) as exc:
        raise ValueError('Invalid session cursor') from exc


def summary_page(
    items: list[SessionSummary], app_name: str, user_id: str, agent_name: str, *, limit: int | None,
) -> SessionSummaryPage:
    if limit is None or len(items) <= limit:
        return SessionSummaryPage(items)
    kept = items[:limit]
    last = kept[-1]
    value = [1, _scope(app_name, user_id, agent_name), *last.order_key]
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
    cursor = base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')
    if len(cursor) > MAX_SESSION_CURSOR_CHARS:
        raise ValueError('Session identity exceeds cursor capacity')
    return SessionSummaryPage(kept, cursor)
