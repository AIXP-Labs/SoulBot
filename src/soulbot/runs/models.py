"""Typed records and errors for durable Session runs."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import StrEnum


class RunStatus(StrEnum):
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    INTERRUPTED = "INTERRUPTED"

    @property
    def terminal(self) -> bool:
        return self in {
            RunStatus.COMPLETED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
            RunStatus.INTERRUPTED,
        }


class FunctionalStatus(StrEnum):
    PASS = "PASS"
    PARTIAL = "PARTIAL"
    DEGRADED = "DEGRADED"
    FAIL = "FAIL"
    WAITING_USER = "WAITING_USER"
    UNVERIFIED = "UNVERIFIED"


ENGINE_FUNCTIONAL_OUTCOME_STATE_KEY = "__soulbot_engine_functional_outcome__"


ACTIVE_RUN_STATUSES = (RunStatus.STARTING, RunStatus.RUNNING)
TERMINAL_RUN_STATUSES = (
    RunStatus.COMPLETED,
    RunStatus.FAILED,
    RunStatus.CANCELLED,
    RunStatus.INTERRUPTED,
)


@dataclass(frozen=True, slots=True)
class SessionKey:
    app_name: str
    user_id: str
    session_id: str


@dataclass(frozen=True, slots=True)
class RunRecord:
    run_id: str
    session_app: str
    session_user: str
    session_id: str
    invocation_id: str | None
    source_channel: str
    owner_instance_id: str
    status: RunStatus
    started_at: float
    ended_at: float | None
    last_seq: int
    terminal_seq: int | None
    canonical_event_id: str | None
    finalized_at: float | None
    error_code: str | None
    functional_status: FunctionalStatus | None = None
    functional_error_code: str | None = None

    @property
    def key(self) -> SessionKey:
        return SessionKey(self.session_app, self.session_user, self.session_id)

    def to_dict(self) -> dict:
        value = asdict(self)
        value["status"] = self.status.value
        if self.functional_status is not None:
            value["functional_status"] = self.functional_status.value
        return value


@dataclass(frozen=True, slots=True)
class RunEventRecord:
    run_id: str
    seq: int
    event_id: str
    event_json: bytes
    created_at: float


@dataclass(frozen=True, slots=True)
class RunJournalDeleteResult:
    """Content-free counts from one Session journal deletion."""

    runs_deleted: int
    run_events_deleted: int
    event_payload_bytes_deleted: int


class RunStoreError(RuntimeError):
    """Base class for run-journal contract failures."""


class ActiveRunError(RunStoreError):
    def __init__(self, record: RunRecord) -> None:
        self.record = record
        super().__init__(f"Session already has active run {record.run_id}")


class RunNotFoundError(RunStoreError):
    pass


class RunOwnershipError(RunStoreError):
    pass


class RunIntegrityError(RunStoreError):
    pass


class TerminalReconciliationPendingError(RunStoreError):
    code = "RUN_TERMINAL_RECONCILIATION_PENDING"


class RunDeletionCapacityError(RunStoreError):
    code = "RUN_DELETION_RECEIPT_CAPACITY"


class RunDeletionReconciliationPendingError(RunStoreError):
    code = "RUN_DELETION_RECONCILIATION_PENDING"


__all__ = [
    "ACTIVE_RUN_STATUSES",
    "TERMINAL_RUN_STATUSES",
    "ActiveRunError",
    "ENGINE_FUNCTIONAL_OUTCOME_STATE_KEY",
    "FunctionalStatus",
    "RunEventRecord",
    "RunIntegrityError",
    "RunDeletionCapacityError",
    "RunDeletionReconciliationPendingError",
    "RunJournalDeleteResult",
    "RunNotFoundError",
    "RunOwnershipError",
    "RunRecord",
    "RunStatus",
    "RunStoreError",
    "SessionKey",
    "TerminalReconciliationPendingError",
]
