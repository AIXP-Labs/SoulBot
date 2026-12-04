"""Explicit, bounded retention for local OTel JSONL files."""

from __future__ import annotations

import gzip
import logging
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

logger = logging.getLogger(__name__)

SEC_PER_DAY = 86_400
DEFAULT_COMPRESS_AFTER_DAYS = 7
DEFAULT_DELETE_AFTER_DAYS = 30
DEFAULT_MAX_TOTAL_BYTES = 1024 * 1024 * 1024
_MAX_RETENTION_DAYS = 3_650
_MAX_RETENTION_BYTES = 1024 * 1024 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    """Validated local retention policy; disabled unless explicitly enabled."""

    enabled: bool = False
    compress_after_days: int = DEFAULT_COMPRESS_AFTER_DAYS
    delete_after_days: int = DEFAULT_DELETE_AFTER_DAYS
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES


def _parse_bool_env(name: str, raw: str | None) -> bool:
    if raw is None:
        return False
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be true or false")


def _parse_bounded_int(
    env: Mapping[str, str],
    name: str,
    default: int,
    *,
    minimum: int,
    maximum: int,
) -> int:
    raw = env.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValueError(
            f"{name} must be an integer between {minimum} and {maximum}"
        ) from None
    if not minimum <= value <= maximum:
        raise ValueError(
            f"{name} must be an integer between {minimum} and {maximum}"
        )
    return value


def load_retention_policy(
    env: Mapping[str, str] | None = None,
) -> RetentionPolicy:
    """Load automatic-retention settings without enabling deletion by default."""
    source = os.environ if env is None else env
    enabled = _parse_bool_env(
        "SOULBOT_OTEL_RETENTION_ENABLED",
        source.get("SOULBOT_OTEL_RETENTION_ENABLED"),
    )
    if not enabled:
        return RetentionPolicy()

    compress_after_days = _parse_bounded_int(
        source,
        "SOULBOT_OTEL_COMPRESS_AFTER_DAYS",
        DEFAULT_COMPRESS_AFTER_DAYS,
        minimum=0,
        maximum=_MAX_RETENTION_DAYS,
    )
    delete_after_days = _parse_bounded_int(
        source,
        "SOULBOT_OTEL_RETENTION_DAYS",
        DEFAULT_DELETE_AFTER_DAYS,
        minimum=1,
        maximum=_MAX_RETENTION_DAYS,
    )
    if compress_after_days >= delete_after_days:
        raise ValueError(
            "SOULBOT_OTEL_COMPRESS_AFTER_DAYS must be less than "
            "SOULBOT_OTEL_RETENTION_DAYS"
        )
    max_total_bytes = _parse_bounded_int(
        source,
        "SOULBOT_OTEL_RETENTION_MAX_BYTES",
        DEFAULT_MAX_TOTAL_BYTES,
        minimum=1,
        maximum=_MAX_RETENTION_BYTES,
    )
    return RetentionPolicy(
        enabled=True,
        compress_after_days=compress_after_days,
        delete_after_days=delete_after_days,
        max_total_bytes=max_total_bytes,
    )


def choose_archiver() -> str:
    """Prefer the system zstd binary and always retain a gzip fallback."""
    return "zstd" if shutil.which("zstd") else "gzip"


def compress_file(path: Path) -> Path:
    """Atomically create one archive, deleting the source only after success."""
    if not path.exists():
        raise FileNotFoundError(path)

    archiver = choose_archiver()
    suffix = ".zst" if archiver == "zstd" else ".gz"
    output = path.with_suffix(path.suffix + suffix)
    temporary = output.with_name(f"{output.name}.{os.getpid()}.tmp")
    temporary.unlink(missing_ok=True)
    try:
        if archiver == "zstd":
            subprocess.run(
                ["zstd", "-q", "-f", str(path), "-o", str(temporary)],
                check=True,
            )
        else:
            with path.open("rb") as source, gzip.open(temporary, "wb") as target:
                shutil.copyfileobj(source, target)
        os.replace(temporary, output)
        path.unlink()
        return output
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _today() -> str:
    return time.strftime("%Y%m%d")


def _unique_rotated_path(live_path: Path, today: str) -> Path:
    base = live_path.with_name(f"{live_path.stem}-{today}{live_path.suffix}")
    if not base.exists():
        return base
    for sequence in range(1, 10_000):
        candidate = live_path.with_name(
            f"{live_path.stem}-{today}-{sequence:03d}{live_path.suffix}"
        )
        if not candidate.exists():
            return candidate
    raise RuntimeError("daily observability archive sequence exhausted")


def rotate_live_file(
    live_path: Path,
    *,
    today: str | None = None,
) -> Path | None:
    """Atomically detach a non-empty live file and recreate its append target."""
    try:
        if not live_path.exists() or live_path.stat().st_size == 0:
            return None
        rotated = _unique_rotated_path(live_path, today or _today())
        os.replace(live_path, rotated)
        live_path.touch(exist_ok=True)
        return rotated
    except OSError as exc:
        logger.warning(
            "OTel rotation skipped for occupied file %s: %s",
            live_path.name,
            type(exc).__name__,
        )
        return None


def compress_old_files(
    directory: Path,
    *,
    pattern: str = "_spans-*.jsonl",
    compress_after_days: int = DEFAULT_COMPRESS_AFTER_DAYS,
    now: float | None = None,
) -> list[Path]:
    """Compress eligible detached archives, isolating individual failures."""
    current_time = time.time() if now is None else now
    compressed: list[Path] = []
    for path in directory.glob(pattern):
        try:
            age_days = (current_time - path.stat().st_mtime) / SEC_PER_DAY
            if age_days <= compress_after_days:
                continue
            compressed.append(compress_file(path))
        except Exception as exc:
            logger.warning(
                "Failed to compress OTel archive %s: %s",
                path.name,
                type(exc).__name__,
            )
    return compressed


def delete_expired_archives(
    directory: Path,
    *,
    patterns: tuple[str, ...] = (
        "_spans-*.jsonl.zst",
        "_spans-*.jsonl.gz",
        "_events-*.jsonl.zst",
        "_events-*.jsonl.gz",
    ),
    delete_after_days: int = DEFAULT_DELETE_AFTER_DAYS,
    now: float | None = None,
) -> list[Path]:
    """Delete archives past the explicit age boundary."""
    current_time = time.time() if now is None else now
    deleted: list[Path] = []
    for pattern in patterns:
        for path in directory.glob(pattern):
            try:
                age_days = (current_time - path.stat().st_mtime) / SEC_PER_DAY
                if age_days <= delete_after_days:
                    continue
                path.unlink()
                deleted.append(path)
            except OSError as exc:
                logger.warning(
                    "Failed to delete OTel archive %s: %s",
                    path.name,
                    type(exc).__name__,
                )
    return deleted


def _archive_patterns(live_names: tuple[str, ...]) -> tuple[str, ...]:
    patterns: list[str] = []
    for name in live_names:
        path = Path(name)
        patterns.extend((
            f"{path.stem}-*{path.suffix}",
            f"{path.stem}-*{path.suffix}.gz",
            f"{path.stem}-*{path.suffix}.zst",
        ))
    return tuple(patterns)


def _matching_files(directory: Path, patterns: tuple[str, ...]) -> set[Path]:
    return {
        path
        for pattern in patterns
        for path in directory.glob(pattern)
        if path.is_file()
    }


def _size_snapshot(paths: set[Path]) -> dict[str, int]:
    sizes = []
    for path in paths:
        try:
            sizes.append(path.stat().st_size)
        except OSError:
            continue
    return {"files": len(sizes), "bytes": sum(sizes)}


def _enforce_total_bytes(
    directory: Path,
    *,
    live_names: tuple[str, ...],
    archive_patterns: tuple[str, ...],
    max_total_bytes: int,
) -> tuple[list[Path], int]:
    live_paths = {directory / name for name in live_names}
    archives = _matching_files(directory, archive_patterns)
    all_paths = archives | {path for path in live_paths if path.is_file()}
    sizes: dict[Path, int] = {}
    for path in all_paths:
        try:
            sizes[path] = path.stat().st_size
        except OSError:
            continue
    total = sum(sizes.values())
    deleted: list[Path] = []
    ordered_archives = sorted(
        archives,
        key=lambda path: (path.stat().st_mtime, path.name),
    )
    for path in ordered_archives:
        if total <= max_total_bytes:
            break
        try:
            size = sizes.get(path, path.stat().st_size)
            path.unlink()
            total -= size
            deleted.append(path)
        except OSError as exc:
            logger.warning(
                "Failed to enforce OTel byte budget for %s: %s",
                path.name,
                type(exc).__name__,
            )
    return deleted, max(0, total - max_total_bytes)


def cleanup_directory(
    directory: Path,
    *,
    live_names: tuple[str, ...] = ("_spans.jsonl", "_events.jsonl"),
    compress_after_days: int = DEFAULT_COMPRESS_AFTER_DAYS,
    delete_after_days: int = DEFAULT_DELETE_AFTER_DAYS,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> dict[str, Any]:
    """Run one bounded pass and return content-free file/byte statistics."""
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    archive_patterns = _archive_patterns(live_names)
    tracked_patterns = (*archive_patterns, *live_names)
    before_paths = _matching_files(root, tuple(tracked_patterns))
    summary: dict[str, Any] = {
        "before": _size_snapshot(before_paths),
        "rotated": [],
        "compressed": [],
        "deleted": [],
        "over_budget_bytes": 0,
    }

    for name in live_names:
        rotated = rotate_live_file(root / name)
        if rotated is not None:
            summary["rotated"].append(str(rotated))

    for name in live_names:
        live = Path(name)
        summary["compressed"].extend(
            str(path)
            for path in compress_old_files(
                root,
                pattern=f"{live.stem}-*{live.suffix}",
                compress_after_days=compress_after_days,
            )
        )

    compressed_patterns = tuple(
        pattern
        for pattern in archive_patterns
        if pattern.endswith((".gz", ".zst"))
    )
    summary["deleted"].extend(
        str(path)
        for path in delete_expired_archives(
            root,
            patterns=compressed_patterns,
            delete_after_days=delete_after_days,
        )
    )
    budget_deleted, over_budget = _enforce_total_bytes(
        root,
        live_names=live_names,
        archive_patterns=archive_patterns,
        max_total_bytes=max_total_bytes,
    )
    summary["deleted"].extend(str(path) for path in budget_deleted)
    summary["over_budget_bytes"] = over_budget
    after_paths = _matching_files(root, tuple(tracked_patterns))
    summary["after"] = _size_snapshot(after_paths)
    return summary


def run_retention_once_per_day(
    directory: Path,
    *,
    policy: RetentionPolicy,
    live_names: tuple[str, ...] = ("_spans.jsonl", "_events.jsonl"),
    today: str | None = None,
) -> dict[str, Any] | None:
    """Claim a persistent day marker and run at most one enabled cleanup pass."""
    if not policy.enabled:
        return None
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    day = today or _today()
    marker = root / f".soulbot-otel-retention-{day}.done"
    try:
        descriptor = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return None
    try:
        os.write(descriptor, b"retention-v1\n")
    finally:
        os.close(descriptor)

    try:
        summary = cleanup_directory(
            root,
            live_names=live_names,
            compress_after_days=policy.compress_after_days,
            delete_after_days=policy.delete_after_days,
            max_total_bytes=policy.max_total_bytes,
        )
        logger.info(
            "OTel retention completed: files_before=%d bytes_before=%d "
            "rotated=%d compressed=%d deleted=%d files_after=%d "
            "bytes_after=%d over_budget_bytes=%d",
            summary["before"]["files"],
            summary["before"]["bytes"],
            len(summary["rotated"]),
            len(summary["compressed"]),
            len(summary["deleted"]),
            summary["after"]["files"],
            summary["after"]["bytes"],
            summary["over_budget_bytes"],
        )
        return summary
    except Exception as exc:
        logger.warning("OTel retention failed: %s", type(exc).__name__)
        return None


__all__ = [
    "DEFAULT_COMPRESS_AFTER_DAYS",
    "DEFAULT_DELETE_AFTER_DAYS",
    "DEFAULT_MAX_TOTAL_BYTES",
    "SEC_PER_DAY",
    "RetentionPolicy",
    "choose_archiver",
    "cleanup_directory",
    "compress_file",
    "compress_old_files",
    "delete_expired_archives",
    "load_retention_policy",
    "rotate_live_file",
    "run_retention_once_per_day",
]
