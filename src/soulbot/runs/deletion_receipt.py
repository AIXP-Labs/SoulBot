"""Content-free evidence of a legal journal deletion, never execution work."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json

from .models import FunctionalStatus, RunStatus, SessionKey


# Schema-3's existing committed carrier is retained without DDL. Only this
# exact marker distinguishes a maintenance receipt from a Session deletion.
TERMINAL_PRUNE_MARKER = "terminal-prune.v1"


def session_key_hash(key: SessionKey) -> str:
    raw = json.dumps([key.app_name, key.user_id, key.session_id], ensure_ascii=True).encode()
    return hashlib.sha256(raw).hexdigest()


def terminal_signature(
    *, run_id: str, owner_instance_id: str, key: SessionKey,
    status: RunStatus, error_code: str | None, terminal_seq: int | None,
    canonical_event_id: str | None, functional_status: FunctionalStatus | None,
    functional_error_code: str | None,
    deletion_kind: str = "SESSION_DELETE",
) -> str:
    """Bind the exact terminal metadata without retaining even error text."""
    if deletion_kind not in {"SESSION_DELETE", "TERMINAL_PRUNE"}:
        raise ValueError("Unsupported journal deletion kind")
    raw = json.dumps(
        {
            "version": 1, "run_id": run_id, "owner": owner_instance_id,
            "session_key_hash": session_key_hash(key), "status": status.value,
            "error_code": error_code, "terminal_seq": terminal_seq,
            "canonical_event_id": canonical_event_id,
            "functional_status": functional_status.value if functional_status is not None else None,
            "functional_error_code": functional_error_code,
        }, sort_keys=True, ensure_ascii=True, separators=(",", ":"),
    ).encode()
    if deletion_kind == "TERMINAL_PRUNE":
        # Preserve the legacy Session signature bytes, but never let changing
        # the carrier marker relabel a Session deletion as a maintenance proof.
        raw = b"soulbot.terminal-prune.v1\0" + raw
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True, slots=True)
class RunDeletionReceipt:
    run_id: str
    owner_instance_id: str
    session_key_hash: str
    terminal_seq: int | None
    terminal_signature: str
    deleted_at: float
    receipt_version: int = 1
    deletion_kind: str = "SESSION_DELETE"


@dataclass(slots=True)
class DeletionReservationIntent:
    """Local metadata ownership; never permission to repeat a Session callback."""

    reservation_id: str
    owner_instance_id: str
    key: SessionKey
    phase: str = "RESERVING"
    row_signature: str | None = None


def reservation_signature(rows: list[tuple]) -> str:
    """Bind the original content-free reservation rows in stable Run-id order."""
    raw = json.dumps(sorted(rows), ensure_ascii=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()
