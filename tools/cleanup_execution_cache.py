"""Manual CLI for SoulBot OTel JSONL rotation and retention."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from soulbot.observability.retention import (
    DEFAULT_COMPRESS_AFTER_DAYS,
    DEFAULT_DELETE_AFTER_DAYS,
    DEFAULT_MAX_TOTAL_BYTES,
    SEC_PER_DAY,
    choose_archiver,
    cleanup_directory,
    compress_file,
    compress_old_files,
    delete_expired_archives,
    rotate_live_file,
)

logger = logging.getLogger(__name__)


def _cli() -> None:
    parser = argparse.ArgumentParser(
        description="Rotate, compress, and expire SoulBot observability files."
    )
    parser.add_argument("directory", type=Path, help="observability directory")
    parser.add_argument(
        "--compress-after-days",
        type=int,
        default=DEFAULT_COMPRESS_AFTER_DAYS,
    )
    parser.add_argument(
        "--delete-after-days",
        type=int,
        default=DEFAULT_DELETE_AFTER_DAYS,
    )
    parser.add_argument(
        "--max-total-bytes",
        type=int,
        default=DEFAULT_MAX_TOTAL_BYTES,
    )
    args = parser.parse_args()

    if args.compress_after_days < 0:
        parser.error("--compress-after-days must be non-negative")
    if args.delete_after_days <= args.compress_after_days:
        parser.error("--delete-after-days must exceed --compress-after-days")
    if args.max_total_bytes <= 0:
        parser.error("--max-total-bytes must be positive")

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    summary = cleanup_directory(
        args.directory,
        compress_after_days=args.compress_after_days,
        delete_after_days=args.delete_after_days,
        max_total_bytes=args.max_total_bytes,
    )
    logger.info(
        "rotated=%d compressed=%d deleted=%d bytes_before=%d bytes_after=%d",
        len(summary["rotated"]),
        len(summary["compressed"]),
        len(summary["deleted"]),
        summary["before"]["bytes"],
        summary["after"]["bytes"],
    )


if __name__ == "__main__":  # pragma: no cover
    _cli()


__all__ = [
    "SEC_PER_DAY",
    "choose_archiver",
    "cleanup_directory",
    "compress_file",
    "compress_old_files",
    "delete_expired_archives",
    "rotate_live_file",
]
