"""Trigger types for the CronScheduler."""

from __future__ import annotations

import logging
import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone as _utc_timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger(__name__)


def _coerce_finite_number(value: Any, field_name: str) -> float:
    """Return a finite float while rejecting booleans and empty strings."""
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a finite number")
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):
        raise ValueError(f"{field_name} must be a finite number") from None
    if not math.isfinite(number):
        raise ValueError(f"{field_name} must be a finite number")
    return number


def _coerce_optional_int(
    value: Any,
    field_name: str,
    *,
    minimum: int,
    maximum: int,
) -> int | None:
    """Normalize an optional integer-like value and enforce its range."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be an integer")
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise ValueError(f"{field_name} must be an integer")
        result = int(value)
    else:
        try:
            result = int(value)
        except (TypeError, ValueError):
            raise ValueError(f"{field_name} must be an integer") from None
        if isinstance(value, str) and value.strip() != str(result):
            # Accept ordinary integer strings (including leading zeroes), but
            # reject values such as "1.0" that int() cannot represent exactly.
            stripped = value.strip()
            if not stripped or not stripped.lstrip("+-").isdigit():
                raise ValueError(f"{field_name} must be an integer")
    if not minimum <= result <= maximum:
        raise ValueError(f"{field_name} must be between {minimum} and {maximum}")
    return result


class BaseTrigger(ABC):
    """Base class for schedule triggers."""

    @abstractmethod
    def next_fire_time(self, now: datetime) -> datetime | None:
        """Calculate the next fire time from *now*.

        Returns ``None`` if the trigger will never fire again.
        """
        ...

    def mark_fired(self, fire_time: float) -> None:
        """Notify the trigger that it has been executed.

        Subclasses override this to update internal state (e.g. last-fire
        timestamp) instead of having the scheduler mutate private attributes.
        """


@dataclass
class IntervalTrigger(BaseTrigger):
    """Fire at fixed intervals.

    At least one of *seconds*, *minutes*, or *hours* must be positive.
    """

    seconds: float | int | str = 0
    minutes: float | int | str = 0
    hours: float | int | str = 0
    _interval: float = field(init=False, repr=False)
    _last_fire: float | None = field(init=False, default=None, repr=False)

    def __post_init__(self) -> None:
        seconds = _coerce_finite_number(self.seconds, "seconds")
        minutes = _coerce_finite_number(self.minutes, "minutes")
        hours = _coerce_finite_number(self.hours, "hours")
        if seconds < 0 or minutes < 0 or hours < 0:
            raise ValueError("Interval values must be non-negative")
        self.seconds = seconds
        self.minutes = minutes
        self.hours = hours
        self._interval = seconds + minutes * 60 + hours * 3600
        if self._interval <= 0:
            raise ValueError("Interval must be positive")

    @property
    def interval(self) -> float:
        return self._interval

    def next_fire_time(self, now: datetime) -> datetime:
        if self._last_fire is None:
            return now  # fire immediately the first time
        return datetime.fromtimestamp(self._last_fire + self._interval)

    def mark_fired(self, fire_time: float) -> None:
        self._last_fire = fire_time


@dataclass
class CronTrigger(BaseTrigger):
    """Fire at specific times (minute-level precision).

    Attributes:
        minute: 0–59 or None (any minute).
        hour: 0–23 or None (any hour).
        day_of_week: e.g. ``"mon"``, ``"mon-fri"``, ``"0-4"``,
            ``"mon,wed,fri"`` or None (any day).
    """

    minute: int | str | None = None
    hour: int | str | None = None
    day_of_week: str | int | None = None
    timezone: str | None = None
    _dow_set: set[int] | None = field(init=False, default=None, repr=False)
    _zone: Any = field(init=False, default=None, repr=False)

    def __post_init__(self) -> None:
        if self.timezone is not None:
            if not isinstance(self.timezone, str) or not self.timezone:
                raise ValueError("Cron timezone must be 'local' or an IANA zone name")
            if self.timezone != "local":
                try:
                    self._zone = ZoneInfo(self.timezone)
                except (ZoneInfoNotFoundError, ValueError) as exc:
                    raise ValueError(f"Unknown Cron timezone: {self.timezone}") from exc
        self.minute = _coerce_optional_int(
            self.minute, "minute", minimum=0, maximum=59,
        )
        self.hour = _coerce_optional_int(
            self.hour, "hour", minimum=0, maximum=23,
        )
        if self.day_of_week is not None:
            if isinstance(self.day_of_week, bool):
                raise ValueError("day_of_week must be a day specification")
            self.day_of_week = str(self.day_of_week).strip()
            if not self.day_of_week:
                raise ValueError("day_of_week must not be empty")
            self._dow_set = self._parse_day_of_week(self.day_of_week)

    def next_fire_time(self, now: datetime) -> datetime | None:
        """Search minute-by-minute from *now + 1 min*, up to 7 days.

        Returns ``None`` if no matching time is found within the window,
        which causes the scheduler to mark the job as completed.
        """
        if self.timezone is not None:
            return self._zoned_fire_time(now, direction=1)
        candidate = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
        limit = now + timedelta(days=7)

        while candidate <= limit:
            if self._matches(candidate):
                return candidate
            candidate += timedelta(minutes=1)

        logger.warning(
            "CronTrigger: no match found within 7-day window "
            "(minute=%s, hour=%s, dow=%s). Check your cron configuration.",
            self.minute,
            self.hour,
            self.day_of_week,
        )
        return None

    def previous_fire_time(self, now: datetime) -> datetime | None:
        """Return the latest due slot, including this minute, with bounded work."""
        if self.timezone is not None:
            return self._zoned_fire_time(now, direction=-1)
        candidate = now.replace(second=0, microsecond=0)
        for _ in range(8 * 24 * 60 + 1):
            if self._matches(candidate):
                return candidate
            candidate -= timedelta(minutes=1)
        return None

    def _zoned_fire_time(self, now: datetime, *, direction: int) -> datetime | None:
        """Scan real UTC minutes: missing wall times do not fire; folds fire once.

        The bound allows a weekly slot skipped by a DST gap. Neither bound
        depends on how long the host was offline. Explicit zones return UTC
        instants so the scheduler never compares ambiguous local wall times.
        """
        candidate = datetime.fromtimestamp(now.timestamp(), _utc_timezone.utc).replace(second=0, microsecond=0)
        if direction > 0:
            candidate += timedelta(minutes=1)
        for _ in range(16 * 24 * 60 + 1):
            local = candidate.astimezone(self._zone) if self._zone is not None else datetime.fromtimestamp(candidate.timestamp())
            if local.fold == 0 and self._matches(local):
                return candidate
            candidate += timedelta(minutes=direction)
        raise ValueError("No Cron slot found within the bounded timezone search window")

    def _matches(self, dt: datetime) -> bool:
        if self.minute is not None and dt.minute != self.minute:
            return False
        if self.hour is not None and dt.hour != self.hour:
            return False
        if self._dow_set is not None and dt.weekday() not in self._dow_set:
            return False
        return True

    @staticmethod
    def _parse_day_of_week(spec: str) -> set[int]:
        """Parse day-of-week specification.

        Supports: ``"mon"``, ``"mon-fri"``, ``"0-4"``, ``"mon,wed,fri"``
        Monday = 0, Sunday = 6.
        """
        day_map = {
            "mon": 0, "tue": 1, "wed": 2, "thu": 3,
            "fri": 4, "sat": 5, "sun": 6,
        }
        def resolve_day(token: str) -> int:
            token = token.strip().lower()
            if token in day_map:
                return day_map[token]
            if token.isdigit():
                value = int(token)
                if 0 <= value <= 6:
                    return value
            raise ValueError(f"Invalid day_of_week token: {token or '<empty>'}")

        if not isinstance(spec, str) or not spec.strip():
            raise ValueError("day_of_week must be a non-empty string")

        result: set[int] = set()
        for part in spec.lower().split(","):
            part = part.strip()
            if "-" in part:
                if part.count("-") != 1:
                    raise ValueError(f"Invalid day_of_week range: {part}")
                start_s, end_s = part.split("-", 1)
                start = resolve_day(start_s)
                end = resolve_day(end_s)
                if start > end:
                    raise ValueError(f"day_of_week range must be ascending: {part}")
                result.update(range(start, end + 1))
            else:
                result.add(resolve_day(part))
        return result


@dataclass
class OnceTrigger(BaseTrigger):
    """Fire exactly once.

    Specify either *delay* (seconds from now) or *run_at* (absolute time).
    """

    delay: float | int | str | None = None
    run_at: datetime | None = None
    _fired: bool = field(init=False, default=False, repr=False)

    def __post_init__(self) -> None:
        if self.delay is None and self.run_at is None:
            raise ValueError("Must specify either delay or run_at")
        if self.delay is not None and self.run_at is not None:
            raise ValueError("Specify only one of delay or run_at")
        if self.delay is not None:
            delay = _coerce_finite_number(self.delay, "delay")
            if delay < 0:
                raise ValueError("delay must be non-negative")
            self.delay = delay
        if self.run_at is not None:
            if not isinstance(self.run_at, datetime):
                raise ValueError("run_at must be a datetime")
            if self.run_at.tzinfo is not None:
                # CronScheduler uses a local naive clock. Convert an aware
                # timestamp to the equivalent local wall time at the boundary.
                self.run_at = self.run_at.astimezone().replace(tzinfo=None)

    @property
    def fired(self) -> bool:
        return self._fired

    def next_fire_time(self, now: datetime) -> datetime | None:
        if self._fired:
            return None
        if self.run_at:
            return self.run_at
        if self.delay is None:
            raise RuntimeError("OnceTrigger requires delay or run_at")
        return now + timedelta(seconds=self.delay)

    def mark_fired(self, fire_time: float) -> None:
        self._fired = True
