"""Retention/rotation/compression unit tests."""
from __future__ import annotations

import gzip
import time

import pytest

from soulbot.observability.retention import (
    RetentionPolicy,
    load_retention_policy,
    run_retention_once_per_day,
)
from tools.cleanup_execution_cache import (
    SEC_PER_DAY,
    choose_archiver,
    cleanup_directory,
    compress_file,
    compress_old_files,
    delete_expired_archives,
    rotate_live_file,
)


class TestChooseArchiver:
    def test_returns_string(self):
        assert choose_archiver() in ("zstd", "gzip")


class TestCompressFile:
    def test_missing_file_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            compress_file(tmp_path / "nope.jsonl")

    def test_gzip_fallback_roundtrip(self, tmp_path, monkeypatch):
        """Force gzip path; ensure content is recoverable."""
        monkeypatch.setattr(
            "soulbot.observability.retention.shutil.which",
            lambda _: None,
        )
        p = tmp_path / "_spans.jsonl"
        # write_bytes to keep exact content (avoid Windows CRLF translation)
        p.write_bytes(b"line1\nline2\n")
        out = compress_file(p)
        assert out.suffix == ".gz"
        assert not p.exists()
        with gzip.open(out, "rb") as f:
            assert f.read() == b"line1\nline2\n"


class TestRotateLiveFile:
    def test_missing_file_returns_none(self, tmp_path):
        assert rotate_live_file(tmp_path / "missing.jsonl") is None

    def test_empty_file_returns_none(self, tmp_path):
        p = tmp_path / "_spans.jsonl"
        p.touch()
        assert rotate_live_file(p) is None

    def test_rotates_non_empty_file(self, tmp_path):
        p = tmp_path / "_spans.jsonl"
        p.write_text("a\n", encoding="utf-8")
        rotated = rotate_live_file(p, today="20260101")
        assert rotated == tmp_path / "_spans-20260101.jsonl"
        assert rotated.exists()
        assert rotated.read_text(encoding="utf-8") == "a\n"
        # Live file recreated empty so writer can resume
        assert p.exists()
        assert p.read_text(encoding="utf-8") == ""

    def test_uses_unique_archive_when_dated_file_exists(self, tmp_path):
        p = tmp_path / "_spans.jsonl"
        dated = tmp_path / "_spans-20260101.jsonl"
        dated.write_text("existing\n", encoding="utf-8")
        p.write_text("new\n", encoding="utf-8")
        rotated = rotate_live_file(p, today="20260101")
        assert rotated == tmp_path / "_spans-20260101-001.jsonl"
        assert dated.read_text(encoding="utf-8") == "existing\n"
        assert rotated.read_text(encoding="utf-8") == "new\n"

    def test_partial_tail_is_preserved_byte_for_byte(self, tmp_path):
        p = tmp_path / "_spans.jsonl"
        p.write_bytes(b'{"complete":true}\n{"partial":')

        rotated = rotate_live_file(p, today="20260101")

        assert rotated.read_bytes() == b'{"complete":true}\n{"partial":'
        assert p.read_bytes() == b""

    def test_windows_style_occupied_file_failure_preserves_live_file(
        self,
        tmp_path,
        monkeypatch,
    ):
        p = tmp_path / "_spans.jsonl"
        p.write_text("still-live\n", encoding="utf-8")

        def occupied(*args, **kwargs):
            raise PermissionError("occupied")

        monkeypatch.setattr("soulbot.observability.retention.os.replace", occupied)

        assert rotate_live_file(p, today="20260101") is None
        assert p.read_text(encoding="utf-8") == "still-live\n"


class TestCompressOldFiles:
    def test_compresses_only_old(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "soulbot.observability.retention.shutil.which",
            lambda _: None,
        )
        old = tmp_path / "_spans-20250101.jsonl"
        old.write_text("old", encoding="utf-8")
        # Set mtime to 10 days ago
        old_mtime = time.time() - 10 * SEC_PER_DAY
        import os
        os.utime(old, (old_mtime, old_mtime))

        fresh = tmp_path / "_spans-20260410.jsonl"
        fresh.write_text("fresh", encoding="utf-8")

        compressed = compress_old_files(tmp_path, compress_after_days=7)
        assert len(compressed) == 1
        assert compressed[0].suffix == ".gz"
        assert not old.exists()
        assert fresh.exists()


class TestDeleteExpiredArchives:
    def test_deletes_only_old_archives(self, tmp_path):
        import os

        old_archive = tmp_path / "_spans-20250101.jsonl.gz"
        old_archive.write_bytes(b"x")
        os.utime(old_archive, (time.time() - 40 * SEC_PER_DAY, time.time() - 40 * SEC_PER_DAY))

        recent = tmp_path / "_spans-20260401.jsonl.gz"
        recent.write_bytes(b"x")

        deleted = delete_expired_archives(tmp_path, delete_after_days=30)
        assert len(deleted) == 1
        assert not old_archive.exists()
        assert recent.exists()


class TestCleanupDirectory:
    def test_end_to_end(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "soulbot.observability.retention.shutil.which",
            lambda _: None,
        )
        # live spans with data → should rotate
        (tmp_path / "_spans.jsonl").write_bytes(b"span1\n")
        summary = cleanup_directory(tmp_path)
        assert len(summary["rotated"]) == 1
        # No other side effects for a fresh dir
        assert summary["compressed"] == []
        assert summary["deleted"] == []
        assert summary["before"]["bytes"] == len(b"span1\n")
        assert summary["after"]["bytes"] == len(b"span1\n")

    def test_total_byte_budget_deletes_oldest_archive_not_live_file(self, tmp_path):
        live = tmp_path / "_spans.jsonl"
        old = tmp_path / "_spans-20250101.jsonl.gz"
        recent = tmp_path / "_spans-20250102.jsonl.gz"
        live.write_bytes(b"l" * 8)
        old.write_bytes(b"o" * 8)
        recent.write_bytes(b"r" * 8)
        import os

        now = time.time()
        os.utime(old, (now - 2, now - 2))
        os.utime(recent, (now - 1, now - 1))

        summary = cleanup_directory(
            tmp_path,
            compress_after_days=3_000,
            delete_after_days=3_001,
            max_total_bytes=16,
        )

        assert live.exists()
        assert not old.exists()
        assert recent.exists()
        assert summary["over_budget_bytes"] == 0


class TestAutomaticRetentionPolicy:
    def test_default_is_disabled(self):
        assert load_retention_policy({}) == RetentionPolicy()

    def test_enabled_policy_is_strictly_validated(self):
        with pytest.raises(ValueError, match="must be less"):
            load_retention_policy({
                "SOULBOT_OTEL_RETENTION_ENABLED": "true",
                "SOULBOT_OTEL_COMPRESS_AFTER_DAYS": "30",
                "SOULBOT_OTEL_RETENTION_DAYS": "30",
            })

    def test_persistent_marker_allows_at_most_one_pass_per_day(self, tmp_path):
        policy = RetentionPolicy(
            enabled=True,
            compress_after_days=7,
            delete_after_days=30,
            max_total_bytes=1_000,
        )
        live = tmp_path / "_spans.jsonl"
        live.write_text("first\n", encoding="utf-8")

        first = run_retention_once_per_day(
            tmp_path,
            policy=policy,
            live_names=(live.name,),
            today="20260101",
        )
        live.write_text("second\n", encoding="utf-8")
        second = run_retention_once_per_day(
            tmp_path,
            policy=policy,
            live_names=(live.name,),
            today="20260101",
        )

        assert first is not None
        assert second is None
        assert live.read_text(encoding="utf-8") == "second\n"
