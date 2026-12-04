"""Low-cardinality metrics for invocation resource-budget decisions."""

from __future__ import annotations

from functools import lru_cache
from typing import Any, NamedTuple

from . import semconv as sc

try:
    from opentelemetry import metrics
except ImportError:  # pragma: no cover - minimal installation
    metrics = None  # type: ignore[assignment]


class InvocationBudgetMetrics(NamedTuple):
    decisions: Any
    requested: Any
    consumed: Any
    limit: Any


@lru_cache(maxsize=1)
def get_invocation_budget_metrics() -> InvocationBudgetMetrics | None:
    """Return lazily-created instruments, or ``None`` without OTel API."""
    if metrics is None:
        return None
    meter = metrics.get_meter("soulbot.invocation")
    return InvocationBudgetMetrics(
        decisions=meter.create_counter(
            name=sc.METRIC_INVOCATION_BUDGET_DECISIONS,
            unit="{decision}",
            description="Invocation budget reservation decisions.",
        ),
        requested=meter.create_histogram(
            name=sc.METRIC_INVOCATION_BUDGET_REQUESTED,
            unit="{item}",
            description="Items requested in one invocation budget decision.",
        ),
        consumed=meter.create_histogram(
            name=sc.METRIC_INVOCATION_BUDGET_CONSUMED,
            unit="{item}",
            description="Items consumed after an invocation budget decision.",
        ),
        limit=meter.create_histogram(
            name=sc.METRIC_INVOCATION_BUDGET_LIMIT,
            unit="{item}",
            description="Configured invocation budget limit.",
        ),
    )


def record_invocation_budget_decision(
    *,
    resource: str,
    outcome: str,
    requested: int,
    consumed: int,
    limit: int,
) -> None:
    """Record aggregate values without names, arguments, or identifiers."""
    instruments = get_invocation_budget_metrics()
    if instruments is None:
        return
    attributes = {
        sc.SOULBOT_INVOCATION_BUDGET_RESOURCE: resource,
        sc.SOULBOT_INVOCATION_BUDGET_OUTCOME: outcome,
    }
    try:
        instruments.decisions.add(1, attributes=attributes)
        instruments.requested.record(requested, attributes=attributes)
        instruments.consumed.record(consumed, attributes=attributes)
        instruments.limit.record(limit, attributes=attributes)
    except Exception:
        return


__all__ = [
    "InvocationBudgetMetrics",
    "get_invocation_budget_metrics",
    "record_invocation_budget_decision",
]
