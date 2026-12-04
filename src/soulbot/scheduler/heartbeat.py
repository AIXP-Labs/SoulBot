"""Heartbeat registration — seed CronTrigger for agents with heartbeat config."""

from __future__ import annotations

import logging
import hashlib
import json
import math
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..heartbeat_program import (
    HEARTBEAT_FILENAME,
    LEGACY_HEARTBEAT_FILENAME,
    heartbeat_path,
    read_heartbeat_program,
)
from ..privacy import public_exception_summary
from .triggers import CronTrigger

if TYPE_CHECKING:
    from .schedule_service import ScheduleService

logger = logging.getLogger(__name__)

HEARTBEAT_OWNER = "_soulbot_heartbeat_seed"
# The complete audited v2 program: only its empty recurring-task branch may
# bypass a model. Modified prompts, functions, tasks or unknown input fall back.
_EMPTY_PROGRAM_SHA256 = "1bb6dc673745616cc1be727d9314664cdd24976927b9d95914302143a8e44838"
# JSON-flow entry order is meaningful. The new complete standard document uses
# an insertion-order-preserving digest; legacy documents keep their old digest.
_EMPTY_AISP_PROGRAM_SHA256 = "b6b2249730212757a09d990fbf008586e32bf93148deede139cac181aa140b6a"


def is_host_heartbeat_seed(entry: Any, name: str | None = None) -> bool:
    """Recognize explicit ownership or the exact legacy host seed signature."""
    name = name or getattr(entry, "to_agent", "")
    task = getattr(entry, "task", None)
    if not isinstance(task, dict) or getattr(entry, "id", None) != f"hb_{name}" \
            or getattr(entry, "origin_channel", None) != "heartbeat" \
            or getattr(entry, "origin_user", "") or getattr(entry, "from_agent", None) != name \
            or getattr(entry, "to_agent", None) != name or getattr(entry, "aisop", None) != [] \
            or task.get("id") != f"hb_{name}" or task.get("message") != "heartbeat wakeup" \
            or set(task) - {"id", "message", HEARTBEAT_OWNER} \
            or not isinstance(getattr(entry, "trigger_config", None), dict) \
            or entry.trigger_config.get("type") != "cron":
        return False
    marker = task.get(HEARTBEAT_OWNER)
    return marker is None or (isinstance(marker, dict) and marker.get("schema") == "host.heartbeat_seed.v1"
                              and isinstance(marker.get("changes"), list)
                              and marker.get("status_before_disable", "active") in {"active", "paused", "completed"})


def empty_heartbeat_skip_reason(entry: Any, agent: Any, agents_dir: str | Path | None) -> str | None:
    """Return a deterministic skip only for the unchanged empty standard program."""
    config = getattr(agent, "heartbeat", None)
    if agents_dir is None or not is_host_heartbeat_seed(entry) or not isinstance(config, dict) \
            or config.get("aisop") != "heartbeat" or set(config) - {"cron", "aisop", "timezone"}:
        return None
    try:
        root = Path(agents_dir).resolve(strict=True)
        directory = root / entry.to_agent
        if _heartbeat_link(directory):
            return None
        directory.resolve(strict=True).relative_to(root)
        path = heartbeat_path(directory)
        if _heartbeat_link(path):
            return None
        path.resolve(strict=True).relative_to(root)
        selected = read_heartbeat_program(directory)
        if selected is None:
            return None
        selected_path, program = selected
        # Re-check the actual read's selection and boundary. This conservatively
        # refuses a raced selection; path checks are not a no-TOCTOU guarantee.
        if selected_path != path or _heartbeat_link(directory) or _heartbeat_link(selected_path):
            return None
        selected_path.resolve(strict=True).relative_to(root)
        if selected_path.name == HEARTBEAT_FILENAME:
            expected, sort_keys = _EMPTY_AISP_PROGRAM_SHA256, False
        elif selected_path.name == LEGACY_HEARTBEAT_FILENAME:
            expected, sort_keys = _EMPTY_PROGRAM_SHA256, True
        else:
            return None
        canonical = json.dumps(program, sort_keys=sort_keys, separators=(",", ":"),
                               ensure_ascii=False, allow_nan=False).encode("utf-8")
        if hashlib.sha256(canonical).hexdigest() == expected:
            return "host_empty_standard_heartbeat"
    except (OSError, UnicodeError, ValueError, RecursionError):
        pass
    return None


def _heartbeat_link(path: Path) -> bool:
    """Do not read a known linked standard asset for Host preflight."""
    return path.is_symlink() or bool(getattr(path, 'is_junction', lambda: False)())


def register_heartbeats(
    agents: dict[str, Any],
    schedule_service: ScheduleService,
) -> tuple[int, list[str]]:
    """Scan agents for heartbeat config and register seed CronTriggers.

    Each agent with a ``heartbeat`` dict attribute gets a daily seed
    CronTrigger that kicks off the recursive OnceTrigger chain.

    Args:
        agents: ``{name: agent_instance}`` dict.
        schedule_service: The schedule service to register entries with.

    Returns:
        ``(registered_count, catch_up_ids)`` — number of new seeds registered,
        and list of entry IDs that need catch-up firing (missed seed).
        The caller must invoke ``schedule_service._on_fired(entry_id=id)``
        for each catch-up ID in an async context.
    """
    registered = 0
    catch_up_ids: list[str] = []

    for entry in list(schedule_service._entries.values()):
        if entry.to_agent not in agents and is_host_heartbeat_seed(entry):
            schedule_service._reconcile_heartbeat_seed(entry.to_agent, None, reason="agent_removed")

    for name, agent in agents.items():
        hb = getattr(agent, "heartbeat", None)
        if not hb or not isinstance(hb, dict):
            schedule_service._reconcile_heartbeat_seed(name, None)
            continue

        try:
            trigger_config = _cron_expr_to_config(hb.get("cron", "0 0 * * *"))
            trigger_config["timezone"] = hb.get("timezone") or "local"
            schedule_service._build_trigger(trigger_config)
        except (ValueError, TypeError) as exc:
            logger.warning(
                "Heartbeat registration failed for %s: %s",
                name,
                public_exception_summary(exc),
            )
            schedule_service._reconcile_heartbeat_seed(name, None, reason="invalid_configuration")
            continue

        created, current = schedule_service._reconcile_heartbeat_seed(name, trigger_config)
        registered += int(created)
        if not created and current is not None and current.status == "active" and _should_catch_up(current):
            catch_up_ids.append(current.id)

    return registered, catch_up_ids


def _should_catch_up(entry: Any, *, now: datetime | None = None) -> bool:
    """Coalesce missed slots into one catch-up using the actual Cron clock."""
    task = getattr(entry, "task", None)
    marker = task.get(HEARTBEAT_OWNER) if isinstance(task, dict) else None
    boundaries = [timestamp for value in (getattr(entry, "last_run", None),
                  getattr(entry, "created_at", None),
                  marker.get("effective_since") if isinstance(marker, dict) else None)
                  if (timestamp := _heartbeat_timestamp(value)) is not None]
    if not boundaries:
        return False  # No trustworthy activation boundary: wait for the next normal slot.
    config = getattr(entry, "trigger_config", None)
    config = config if isinstance(config, dict) else {"hour": 0, "minute": 0}
    trigger = CronTrigger(hour=config.get("hour"), minute=config.get("minute"),
                          day_of_week=config.get("day_of_week"), timezone=config.get("timezone") or "local")
    latest = trigger.previous_fire_time(now or datetime.now())
    return latest is not None and latest.timestamp() > max(boundaries)


def _heartbeat_timestamp(value: Any) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        timestamp = datetime.fromisoformat(value).timestamp()
        return timestamp if math.isfinite(timestamp) else None
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _same_heartbeat_clock(left: dict, right: dict) -> bool:
    """Compare normalized clocks; legacy None and explicit local are equivalent."""
    def clock(config):
        trigger = CronTrigger(hour=config.get("hour"), minute=config.get("minute"),
                              day_of_week=config.get("day_of_week"),
                              timezone=config.get("timezone") or "local")
        return (trigger.hour, trigger.minute, trigger._dow_set or set(range(7)), trigger.timezone)
    try:
        return clock(left) == clock(right)
    except (TypeError, ValueError):
        return False


def _cron_expr_to_config(expr: str) -> dict:
    """Convert a 5-field cron expression to a trigger config dict.

    ``"0 0 * * *"`` → ``{"type": "cron", "hour": 0, "minute": 0}``
    """
    if not isinstance(expr, str):
        raise ValueError("Heartbeat cron must be a string")
    parts = expr.strip().split()
    if len(parts) != 5:
        raise ValueError(f"Invalid cron expression: {expr}")

    minute, hour, day, month, dow = parts

    config: dict[str, Any] = {"type": "cron"}

    if minute != "*":
        config["minute"] = int(minute)
    if hour != "*":
        config["hour"] = int(hour)
    if day != "*":
        raise ValueError(
            f"CronTrigger does not support day-of-month field: {expr}. "
            "Use '* * * * *' format with only minute/hour/day_of_week."
        )
    if month != "*":
        raise ValueError(
            f"CronTrigger does not support month field: {expr}. "
            "Use '* * * * *' format with only minute/hour/day_of_week."
        )
    if dow != "*":
        config["day_of_week"] = dow  # keep str — CronTrigger expects str | None

    return config
