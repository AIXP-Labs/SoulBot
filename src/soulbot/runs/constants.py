"""Paths and defaults for durable Session run journals."""

from __future__ import annotations

from pathlib import Path


RUN_DB_FILENAME = "soulbot_runs.db"
DEFAULT_RUN_RETENTION_DAYS = 30
DEFAULT_RUNTIME_HEARTBEAT_SECONDS = 10.0
DEFAULT_RUNTIME_STALE_SECONDS = 45.0


def resolve_run_db_path(agents_dir: str | Path) -> Path:
    """Return the run-journal path owned by one Agents runtime root."""
    root = Path(agents_dir).expanduser().resolve()
    data_dir = (root / "data").resolve()
    data_dir.relative_to(root)
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / RUN_DB_FILENAME


__all__ = [
    "DEFAULT_RUN_RETENTION_DAYS",
    "DEFAULT_RUNTIME_HEARTBEAT_SECONDS",
    "DEFAULT_RUNTIME_STALE_SECONDS",
    "RUN_DB_FILENAME",
    "resolve_run_db_path",
]
