"""alpha.105 (04 series doc 259, spec §2.9): classify a model-supply interruption from the provider's error text WITHOUT
copying that text.

The raw provider message is only ever read in memory (acp_llm classifies it and never lets it travel with the response); this
module keeps that rule: ``classify_supply`` returns a ``supply_text`` RECONSTRUCTED from the regex matches - fixed words, a
clock time, an IANA zone, a three-digit status or an errno token - so no path, id or token of the provider text can reach the
engine's lifecycle record, the run event or the UI. Standard library only."""

from __future__ import annotations

import re

SUPPLY_KINDS = ("session_limit", "rate_limit", "overloaded", "server_error", "network", "auth")
_SESSION_LIMIT_RE = re.compile(r"hit your (?:session|usage|weekly|daily) limit|session limit|usage limit reached", re.I)
# the free part stops at "(" too (spec §2.9 wrote `[^\n·)]`, which swallowed the zone's opening bracket and lost its closing one),
# so the bracketed IANA zone is matched whole and the reset phrase reads `resets 2:50pm (America/New_York)`
_RESET_RE = re.compile(r"resets?\s+(?:at\s+|in\s+)?[^\n·()]{1,40}(?:\([A-Za-z][A-Za-z0-9_+\-]*(?:/[A-Za-z0-9_+\-]+)+\))?", re.I)
_RATE_RE = re.compile(r"rate limit|too many requests|\b429\b", re.I)
_OVERLOADED_RE = re.compile(r"overloaded|\b529\b", re.I)
_SERVER_RE = re.compile(r"\b5\d\d\b|internal server error|bad gateway|service unavailable|gateway timeout", re.I)
_NETWORK_RE = re.compile(r"ECONNRESET|ECONNREFUSED|ETIMEDOUT|ENOTFOUND|fetch failed|network error|socket hang up", re.I)
_AUTH_RE = re.compile(r"\b401\b|unauthori[sz]ed|invalid api key|authentication", re.I)
_RESET_TEXT_MAX = 60


def _token(regex: re.Pattern, text: str) -> str | None:
    """The fixed token a kind's regex matched: a status code when the text carries one (`overloaded_error 529` -> `529`), else
    the first matched word; None when nothing matched."""
    found = [m.group(0) for m in regex.finditer(text)]
    if not found:
        return None
    return next((t for t in found if t.isdigit()), found[0])


def _kind_text(kind: str, matched: str) -> str:
    """The reconstructed reason: the kind's plain name plus the fixed token the regex matched (never the provider sentence)."""
    return f"{kind.replace('_', ' ')}; {matched.strip()}"


def classify_supply(message: str | None, *, rpc_code: int | None = None) -> dict | None:
    """The supply signal of one provider error, or None when the text names no known supply condition.

    Returns ``{"supply_interruption": True, "supply_kind": <kind>, "supply_text": <reconstructed>, "supply_reset_text": <the reset
    phrase, <= 60 chars, or None>}``. ``rpc_code`` is accepted for callers that have it (the JSON-RPC code alone never decides a
    kind: -32603 carries every provider failure)."""
    text = message if isinstance(message, str) else ""
    if not text.strip():
        return None
    reset_match = _RESET_RE.search(text)
    reset_text = reset_match.group(0).strip()[:_RESET_TEXT_MAX] if reset_match else None
    if _SESSION_LIMIT_RE.search(text):
        kind = "session_limit"
        supply_text = "session limit" + (f"; {reset_text}" if reset_text else "")
    else:
        for kind, regex in (("rate_limit", _RATE_RE), ("overloaded", _OVERLOADED_RE), ("server_error", _SERVER_RE),
                            ("network", _NETWORK_RE), ("auth", _AUTH_RE)):
            token = _token(regex, text)
            if token is not None:
                supply_text = _kind_text(kind, token)
                break
        else:
            return None
    return {"supply_interruption": True, "supply_kind": kind, "supply_text": supply_text, "supply_reset_text": reset_text}


__all__ = ["SUPPLY_KINDS", "classify_supply"]
