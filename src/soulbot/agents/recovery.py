"""Typed boundary between a Runner and an Agent-owned recovery policy."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Literal, Mapping


# alpha.105 (04 series doc 259, spec §2.1): "delivered" stamps the engine question the runner just posted; "ask" = a supply
# question was opened (mode false), "wait" = a supply wait is on by the switch (mode true), "hold" = a failed probe / re-entry
# while a wait is on (either mode). The runner never retries by itself on any of the three - the host supply waiter does.
RecoveryPhase = Literal["plan", "start", "complete", "cancel", "delivered"]
RecoveryAction = Literal["resume", "stop", "completed", "ask", "hold", "wait"]


@dataclass(frozen=True, slots=True)
class RecoveryRequest:
    """Privacy-safe recovery facts supplied by Runner infrastructure."""

    phase: RecoveryPhase
    session_id: str
    invocation_id: str
    error_code: str
    error_message: str = ""
    error_details: Mapping[str, Any] = field(default_factory=dict)
    recovery_token: str | None = None
    cancel_reason: str | None = None


@dataclass(frozen=True, slots=True)
class RecoveryDecision:
    """Agent-owned decision consumed mechanically by the Runner."""

    action: RecoveryAction
    reason: str
    failure_point_id: str | None = None
    recovery_token: str | None = None
    attempt: int = 0
    max_attempts: int = 3
    delay_seconds: float = 0.0
    prompt: str = ""
    question_id: str | None = None          # alpha.105: the engine question this decision opened / holds for; None for a mode-true wait
    public_text: str = ""                   # alpha.105: text the runner posts as the agent's visible reply (a ⟦engine:…⟧ reference or a notice); "" = post nothing
    next_probe_seconds: float | None = None # alpha.105 wait / hold: when the host may probe again; None = do not probe (question open, or the wait expired)
    supply: Mapping[str, Any] | None = None # alpha.105: stop_state.supply_status of the run (incl. authorized_by, resume_mode), for logs and the run event's error_details


RecoveryCallback = Callable[
    [RecoveryRequest],
    RecoveryDecision | Awaitable[RecoveryDecision],
]
