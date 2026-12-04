"""Cache backends — abstract interface + Memory (LRU/TTL) and File (JSON) implementations."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import tempfile
import time
from abc import ABC, abstractmethod
from collections import OrderedDict
from pathlib import Path
from typing import Any

from .._json import loads_strict

logger = logging.getLogger(__name__)

_MAX_FILE_CACHE_BYTES = 10 * 1024 * 1024
_MAX_FILE_CACHE_ENTRIES = 10_000


def _wall_time() -> float:
    return time.time()


def _monotonic() -> float:
    return time.monotonic()


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _normalize_ttl(value: object) -> float:
    """Normalize a TTL while preserving the documented <= 0 no-expiry rule."""
    number = _finite_number(value)
    if number is None:
        raise ValueError("ttl must be a finite number")
    return number


def _normalize_nonnegative_number(value: object, field_name: str) -> float:
    number = _finite_number(value)
    if number is None or number < 0:
        raise ValueError(f"{field_name} must be a finite non-negative number")
    return number


class CacheBackend(ABC):
    """Abstract cache backend with TTL support."""

    @abstractmethod
    async def get(self, key: str) -> Any | None:
        """Retrieve a value, returning ``None`` on miss or expiry."""
        ...

    @abstractmethod
    async def set(self, key: str, value: Any, ttl: int = 0) -> None:
        """Store a value.  *ttl* ≤ 0 means no expiration."""
        ...

    @abstractmethod
    async def delete(self, key: str) -> bool:
        """Delete a key.  Returns ``True`` if it existed."""
        ...

    @abstractmethod
    async def exists(self, key: str) -> bool:
        """Check whether a non-expired key exists."""
        ...


class MemoryCache(CacheBackend):
    """In-memory cache with LRU eviction and TTL expiration.

    Args:
        max_size: Maximum number of entries before LRU eviction.
    """

    def __init__(self, max_size: int = 10_000) -> None:
        if (
            isinstance(max_size, bool)
            or not isinstance(max_size, int)
            or max_size < 1
        ):
            raise ValueError("max_size must be an integer of at least 1")
        # key -> (value, deadline); deadline == 0 means "no expiry".
        self._data: OrderedDict[str, tuple[Any, float]] = OrderedDict()
        self._max_size = max_size

    async def get(self, key: str) -> Any | None:
        if key not in self._data:
            return None
        value, deadline = self._data[key]
        if deadline and _monotonic() >= deadline:
            del self._data[key]
            return None
        self._data.move_to_end(key)  # mark as recently used
        return value

    async def set(self, key: str, value: Any, ttl: int = 0) -> None:
        ttl_seconds = _normalize_ttl(ttl)
        deadline = _monotonic() + ttl_seconds if ttl_seconds > 0 else 0.0
        if key in self._data:
            self._data.move_to_end(key)
        self._data[key] = (value, deadline)
        # LRU eviction
        while len(self._data) > self._max_size:
            self._data.popitem(last=False)

    async def delete(self, key: str) -> bool:
        if key in self._data:
            del self._data[key]
            return True
        return False

    async def exists(self, key: str) -> bool:
        if key not in self._data:
            return False
        _, deadline = self._data[key]
        if deadline and _monotonic() >= deadline:
            del self._data[key]
            return False
        return True


class FileCache(CacheBackend):
    """JSON-file-backed cache with TTL support and write debounce.

    Each entry is stored as ``{"value": ..., "expire_at": ...}``.
    Expired entries are pruned on load.

    Args:
        path: Path to the JSON cache file.
        debounce_seconds: Minimum interval between disk writes.
            Multiple mutations within this window are coalesced into a
            single write.  Set to ``0`` to write immediately (default).
    """

    def __init__(self, path: str | Path, debounce_seconds: float = 0) -> None:
        debounce_seconds = _normalize_nonnegative_number(
            debounce_seconds,
            "debounce_seconds",
        )
        self._path = Path(path)
        self._data: dict[str, dict[str, Any]] = {}
        self._deadlines: dict[str, float] = {}
        self._debounce = debounce_seconds
        self._save_task: asyncio.Task[None] | None = None
        self._load()

    # ------------------------------------------------------------------
    # Persistence helpers
    # ------------------------------------------------------------------

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            if self._path.stat().st_size > _MAX_FILE_CACHE_BYTES:
                logger.warning("Ignoring oversized file cache: %s", self._path.name)
                return
            raw = loads_strict(self._path.read_text(encoding="utf-8"))
        except (ValueError, OSError, UnicodeDecodeError, RecursionError):
            logger.warning("Ignoring unreadable file cache: %s", self._path.name)
            return
        if not isinstance(raw, dict) or len(raw) > _MAX_FILE_CACHE_ENTRIES:
            logger.warning("Ignoring invalid file cache structure: %s", self._path.name)
            return
        now = _wall_time()
        monotonic_now = _monotonic()
        loaded: dict[str, dict[str, Any]] = {}
        deadlines: dict[str, float] = {}
        for key, entry in raw.items():
            if not isinstance(key, str) or not isinstance(entry, dict) or "value" not in entry:
                continue
            expire_at = entry.get("expire_at", 0)
            if (
                _finite_number(expire_at) is None
            ):
                continue
            if expire_at and expire_at <= now:
                continue
            loaded[key] = entry
            if expire_at:
                deadlines[key] = monotonic_now + (expire_at - now)
        self._data = loaded
        self._deadlines = deadlines

    @staticmethod
    def _serialize(data: dict[str, dict[str, Any]]) -> str:
        if len(data) > _MAX_FILE_CACHE_ENTRIES:
            raise ValueError(
                f"File cache exceeds the {_MAX_FILE_CACHE_ENTRIES}-entry limit"
            )
        try:
            content = json.dumps(data, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError, RecursionError) as exc:
            raise ValueError("File cache value is not JSON serializable") from exc
        if len(content.encode("utf-8")) > _MAX_FILE_CACHE_BYTES:
            raise ValueError(
                f"File cache exceeds the {_MAX_FILE_CACHE_BYTES}-byte limit"
            )
        return content

    def _save(self) -> None:
        """Write data to disk atomically (temp file + replace)."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        content = self._serialize(self._data)
        fd, tmp_path = tempfile.mkstemp(
            dir=str(self._path.parent), suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            Path(tmp_path).replace(self._path)
        except Exception:
            Path(tmp_path).unlink(missing_ok=True)
            raise

    def _schedule_save(self) -> None:
        """Persist data, respecting the debounce window.

        If ``debounce_seconds == 0`` the write happens immediately.
        Otherwise, a background task coalesces rapid successive mutations
        into a single disk write.
        """
        if self._debounce <= 0:
            self._save()
            return
        # If a debounced save is already pending, let it handle the write
        if self._save_task and not self._save_task.done():
            return
        save = self._debounced_save()
        try:
            self._save_task = asyncio.create_task(save)
            self._save_task.add_done_callback(self._consume_save_result)
        except RuntimeError:
            # No running event loop — fall back to immediate save
            save.close()
            self._save()
        except BaseException:
            # A custom task factory may reject task creation after receiving
            # the coroutine. Retain no un-awaited coroutine on that path.
            save.close()
            raise

    async def _debounced_save(self) -> None:
        """Wait for the debounce window, then write."""
        await asyncio.sleep(self._debounce)
        self._save()

    @staticmethod
    def _consume_save_result(task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        try:
            task.result()
        except Exception as exc:
            logger.error("Debounced file-cache save failed: %s", type(exc).__name__)

    async def flush(self) -> None:
        """Wait for a pending debounced write, or persist immediately."""
        task = self._save_task
        if task is not None and not task.done():
            try:
                await task
            except asyncio.CancelledError:
                self._save()
                current = asyncio.current_task()
                if current is not None and current.cancelling():
                    raise
            return
        self._save()

    # ------------------------------------------------------------------
    # CacheBackend interface
    # ------------------------------------------------------------------

    def _is_expired(self, key: str, entry: dict[str, Any]) -> bool:
        deadline = self._deadlines.get(key)
        if deadline is not None:
            return _monotonic() >= deadline
        expire_at = entry.get("expire_at", 0)
        return bool(expire_at and _wall_time() >= expire_at)

    def _remove_entry(self, key: str) -> None:
        del self._data[key]
        self._deadlines.pop(key, None)

    async def get(self, key: str) -> Any | None:
        entry = self._data.get(key)
        if not entry:
            return None
        if self._is_expired(key, entry):
            self._remove_entry(key)
            self._schedule_save()
            return None
        return entry["value"]

    async def set(self, key: str, value: Any, ttl: int = 0) -> None:
        ttl_seconds = _normalize_ttl(ttl)
        entry: dict[str, Any] = {"value": value}
        if ttl_seconds > 0:
            entry["expire_at"] = _wall_time() + ttl_seconds
        candidate = dict(self._data)
        candidate[key] = entry
        self._serialize(candidate)
        previous = self._data
        previous_deadline = self._deadlines.get(key)
        self._data = candidate
        if ttl_seconds > 0:
            self._deadlines[key] = _monotonic() + ttl_seconds
        else:
            self._deadlines.pop(key, None)
        try:
            self._schedule_save()
        except Exception:
            self._data = previous
            if previous_deadline is None:
                self._deadlines.pop(key, None)
            else:
                self._deadlines[key] = previous_deadline
            raise

    async def delete(self, key: str) -> bool:
        if key in self._data:
            self._remove_entry(key)
            self._schedule_save()
            return True
        return False

    async def exists(self, key: str) -> bool:
        entry = self._data.get(key)
        if not entry:
            return False
        if self._is_expired(key, entry):
            self._remove_entry(key)
            self._schedule_save()
            return False
        return True
