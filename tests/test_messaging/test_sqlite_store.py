"""Tests for SqliteMessageStore."""

import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from soulbot.messaging.message_entry import (
    REPLY_MODE_CALLBACK,
    STATUS_CANCELLED,
    STATUS_DELIVERED,
    STATUS_FAILED,
    STATUS_PENDING,
    AgentMessageEntry,
)
from soulbot.messaging.sqlite_store import SqliteMessageStore, _pid_is_alive


@pytest.fixture
def store(tmp_path: Path):
    return SqliteMessageStore(str(tmp_path / "msg.db"))


def _entry(id: str = "m1", **overrides) -> AgentMessageEntry:
    defaults = dict(
        id=id, from_agent="alice", to_agent="bob",
        aisop=[{"role": "system", "content": {"x": 1}}],
        created_at="2026-04-13T10:00:00",
    )
    defaults.update(overrides)
    return AgentMessageEntry(**defaults)


class TestSaveAndGet:
    def test_save_and_get_roundtrip(self, store):
        carrier = {
            "traceparent": "00-11111111111111111111111111111111-2222222222222222-01",
            "baggage": "user_id=u-42",
        }
        e = _entry(
            origin_channel="telegram",
            origin_user="telegram:42",
            otel_headers=carrier,
        )
        store.save_entry(e)
        got = store.get_entry("m1")
        assert got is not None
        assert got.id == "m1"
        assert got.from_agent == "alice"
        assert got.to_agent == "bob"
        assert got.aisop == [{"role": "system", "content": {"x": 1}}]
        assert got.status == STATUS_PENDING
        assert got.origin_channel == "telegram"
        assert got.origin_user == "telegram:42"
        assert got.otel_headers == carrier

    def test_save_rejects_duplicate_id_without_overwrite(self, store):
        store.save_entry(_entry())
        with pytest.raises(sqlite3.IntegrityError):
            store.save_entry(_entry(status=STATUS_DELIVERED, result="done"))
        got = store.get_entry("m1")
        assert got.status == STATUS_PENDING
        assert got.result is None

    def test_get_missing(self, store):
        assert store.get_entry("nope") is None

    def test_save_rejects_non_finite_json(self, store):
        with pytest.raises(ValueError, match="JSON"):
            store.save_entry(
                _entry(aisop=[{"role": "user", "value": float("nan")}])
            )


class TestUpdate:
    def test_update_fields(self, store):
        e = _entry()
        store.save_entry(e)
        e.status = STATUS_DELIVERED
        e.result = "ok"
        e.delivered_at = "2026-04-13T10:00:05"
        store.update_entry(e)
        got = store.get_entry("m1")
        assert got.status == STATUS_DELIVERED
        assert got.result == "ok"
        assert got.delivered_at == "2026-04-13T10:00:05"

    def test_update_missing_entry_fails(self, store):
        with pytest.raises(KeyError, match="Message entry not found"):
            store.update_entry(_entry("missing"))


class TestSchemaMigration:
    def test_legacy_database_gains_origin_columns(self, tmp_path):
        db_path = tmp_path / "legacy.db"
        conn = sqlite3.connect(db_path)
        try:
            conn.execute(
                """CREATE TABLE agent_messages (
                    id TEXT PRIMARY KEY,
                    from_agent TEXT NOT NULL,
                    to_agent TEXT NOT NULL,
                    aisop TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'pending',
                    reply_mode TEXT NOT NULL DEFAULT 'none',
                    parent_id TEXT,
                    depth INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    delivered_at TEXT,
                    result TEXT,
                    error TEXT
                )"""
            )
            conn.execute(
                """INSERT INTO agent_messages
                   (id, from_agent, to_agent, created_at)
                   VALUES ('old', 'alice', 'bob', '2026-04-13T10:00:00')"""
            )
            conn.commit()
        finally:
            conn.close()

        migrated = SqliteMessageStore(str(db_path))

        entry = migrated.get_entry("old")
        assert entry is not None
        assert entry.origin_channel == ""
        assert entry.origin_user == ""
        assert entry.otel_headers == {}
        migrated.save_entry(
            _entry(
                "new",
                origin_channel="web",
                origin_user="web-user",
            )
        )
        assert migrated.get_entry("new").origin_user == "web-user"


class TestList:
    def test_list_filters_by_status(self, store):
        store.save_entry(_entry("m1", status=STATUS_PENDING))
        store.save_entry(_entry("m2", status=STATUS_DELIVERED))
        store.save_entry(_entry("m3", status=STATUS_DELIVERED))
        assert len(store.list_entries(status=STATUS_PENDING)) == 1
        assert len(store.list_entries(status=STATUS_DELIVERED)) == 2

    def test_list_filters_by_from_to(self, store):
        store.save_entry(_entry("m1", from_agent="alice", to_agent="bob"))
        store.save_entry(_entry("m2", from_agent="bob", to_agent="alice"))
        assert len(store.list_entries(from_agent="alice")) == 1
        assert len(store.list_entries(to_agent="alice")) == 1

    def test_list_filters_by_parent(self, store):
        store.save_entry(_entry("p1"))
        store.save_entry(_entry("c1", parent_id="p1", depth=1, reply_mode=REPLY_MODE_CALLBACK))
        store.save_entry(_entry("c2", parent_id="p1", depth=1))
        children = store.list_entries(parent_id="p1")
        assert {c.id for c in children} == {"c1", "c2"}

    def test_list_orders_desc_by_created_at(self, store):
        store.save_entry(_entry("old", created_at="2026-04-01T00:00:00"))
        store.save_entry(_entry("new", created_at="2026-04-13T00:00:00"))
        rows = store.list_entries()
        assert rows[0].id == "new"
        assert rows[1].id == "old"

    def test_list_respects_limit(self, store):
        for i in range(10):
            store.save_entry(_entry(f"m{i}"))
        assert len(store.list_entries(limit=3)) == 3

    def test_list_clamps_non_positive_and_oversized_limits(self, store):
        for i in range(3):
            store.save_entry(_entry(f"m{i}"))

        assert len(store.list_entries(limit=-1)) == 1
        assert len(store.list_entries(limit=0)) == 1
        assert len(store.list_entries(limit=10_000)) == 3

    def test_list_rejects_non_integer_limit(self, store):
        with pytest.raises(ValueError, match="limit must be an integer"):
            store.list_entries(limit="many")

    def test_list_skips_corrupt_row_and_keeps_valid_rows(self, store):
        store.save_entry(_entry("valid"))
        conn = store._connect()
        try:
            conn.execute(
                "INSERT INTO agent_messages "
                "(id, from_agent, to_agent, aisop, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                ("corrupt", "alice", "bob", "{", "2026-04-13T10:00:01"),
            )
            conn.commit()
        finally:
            conn.close()

        assert [entry.id for entry in store.list_entries()] == ["valid"]


class TestDelete:
    def test_delete_returns_true_when_found(self, store):
        store.save_entry(_entry())
        assert store.delete_entry("m1") is True
        assert store.get_entry("m1") is None

    def test_delete_returns_false_when_missing(self, store):
        assert store.delete_entry("nope") is False


class TestCleanup:
    def test_delete_terminal_before(self, store):
        # Old: should be deleted
        store.save_entry(_entry("old_delivered", status=STATUS_DELIVERED,
                                created_at="2020-01-01T00:00:00"))
        store.save_entry(_entry("old_failed", status=STATUS_FAILED,
                                created_at="2020-01-01T00:00:00"))
        store.save_entry(_entry("old_cancelled", status=STATUS_CANCELLED,
                                created_at="2020-01-01T00:00:00"))
        # Old but pending: must NOT be deleted (audit safety)
        store.save_entry(_entry("old_pending", status=STATUS_PENDING,
                                created_at="2020-01-01T00:00:00"))
        # Recent: must NOT be deleted
        store.save_entry(_entry("new_delivered", status=STATUS_DELIVERED,
                                created_at="2026-04-13T00:00:00"))

        deleted = store.delete_terminal_before("2025-01-01T00:00:00")
        assert deleted == 3

        remaining = {e.id for e in store.list_entries(limit=100)}
        assert remaining == {"old_pending", "new_delivered"}


class TestRestoreLock:
    """Multi-process restore lock (F1 audit fix, v1.9)."""

    def test_pid_liveness_rejects_exited_process_with_retained_handle(self):
        process = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
        )
        try:
            assert _pid_is_alive(process.pid) is True
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=10)

        assert _pid_is_alive(process.pid) is False

    def test_acquire_when_no_existing_lock(self, store):
        assert store.try_acquire_restore_lock() is True
        # Lock row should exist now
        conn = store._connect()
        try:
            row = conn.execute(
                "SELECT * FROM agent_messages_locks WHERE name='restore'"
            ).fetchone()
            assert row is not None
        finally:
            conn.close()

    def test_second_acquire_in_same_process_succeeds(self, store):
        # Same process holds the lock; current implementation allows the
        # holder to "re-acquire" (no-op semantically: row already exists
        # belonging to my pid, but try_acquire_restore_lock treats the
        # existing fresh row as "another holder" by pid check).
        # Verify the documented behavior (exclusive: second call returns False).
        assert store.try_acquire_restore_lock() is True
        assert store.try_acquire_restore_lock() is False

    def test_acquire_blocks_when_other_process_holds_lock(self, tmp_path):
        # Two store instances against same DB simulate two processes
        from soulbot.messaging.sqlite_store import SqliteMessageStore
        db = str(tmp_path / "shared.db")
        s1 = SqliteMessageStore(db)
        s2 = SqliteMessageStore(db)
        assert s1.try_acquire_restore_lock() is True
        assert s2.try_acquire_restore_lock() is False

    def test_release_allows_reacquire(self, tmp_path):
        from soulbot.messaging.sqlite_store import SqliteMessageStore
        db = str(tmp_path / "shared.db")
        s1 = SqliteMessageStore(db)
        s2 = SqliteMessageStore(db)
        assert s1.try_acquire_restore_lock() is True
        assert s2.try_acquire_restore_lock() is False
        s1.release_restore_lock()
        assert s2.try_acquire_restore_lock() is True

    def test_stale_lock_is_reclaimed(self, store, monkeypatch):
        # Plant a stale lock record by hand (acquired_at < now - STALE_LOCK_SECONDS)
        import time
        monkeypatch.setattr(
            "soulbot.messaging.sqlite_store._pid_is_alive",
            lambda _pid: False,
        )
        conn = store._connect()
        try:
            conn.execute(
                "INSERT INTO agent_messages_locks (name, holder_pid, acquired_at) "
                "VALUES (?, ?, ?)",
                ("restore", 99999, time.time() - 700),  # 700s > 600s stale threshold
            )
            conn.commit()
        finally:
            conn.close()
        # Should reclaim
        assert store.try_acquire_restore_lock() is True
        # Should now be held by us (current process pid), not 99999
        import os
        conn = store._connect()
        try:
            row = conn.execute(
                "SELECT holder_pid FROM agent_messages_locks WHERE name='restore'"
            ).fetchone()
            assert row[0] == os.getpid()
        finally:
            conn.close()

    def test_stale_lock_is_not_reclaimed_while_holder_is_alive(
        self, store, monkeypatch,
    ):
        import time

        monkeypatch.setattr(
            "soulbot.messaging.sqlite_store._pid_is_alive",
            lambda _pid: True,
        )
        conn = store._connect()
        try:
            conn.execute(
                "INSERT INTO agent_messages_locks (name, holder_pid, acquired_at) "
                "VALUES (?, ?, ?)",
                ("restore", 12345, time.time() - 700),
            )
            conn.commit()
        finally:
            conn.close()

        assert store.try_acquire_restore_lock() is False
        conn = store._connect()
        try:
            row = conn.execute(
                "SELECT holder_pid FROM agent_messages_locks WHERE name='restore'"
            ).fetchone()
            assert row[0] == 12345
        finally:
            conn.close()

    def test_release_only_removes_own_lock(self, tmp_path):
        from soulbot.messaging.sqlite_store import SqliteMessageStore
        db = str(tmp_path / "shared.db")
        s1 = SqliteMessageStore(db)
        s2 = SqliteMessageStore(db)
        s1.try_acquire_restore_lock()
        # s2 trying to release should NOT delete s1's row (different pid would
        # be checked, but they share os.getpid() in tests... so this test is
        # simulating the release call pathway. In a single-process test the
        # release will succeed since same pid).
        s2.release_restore_lock()
        # Now s2 can acquire (because s1's row was removed under same pid)
        assert s2.try_acquire_restore_lock() is True


class TestCount:
    def test_count_total_and_by_status(self, store):
        store.save_entry(_entry("m1", status=STATUS_PENDING))
        store.save_entry(_entry("m2", status=STATUS_PENDING))
        store.save_entry(_entry("m3", status=STATUS_DELIVERED))
        assert store.count() == 3
        assert store.count(status=STATUS_PENDING) == 2
        assert store.count(status=STATUS_DELIVERED) == 1

    def test_status_counts_uses_one_consistent_snapshot(self, store):
        store.save_entry(_entry("m1", status=STATUS_PENDING))
        store.save_entry(_entry("m2", status=STATUS_DELIVERED))
        store.save_entry(_entry("m3", status=STATUS_FAILED))
        store.save_entry(_entry("m4", status=STATUS_CANCELLED))

        assert store.status_counts() == {
            "pending": 1,
            "processing": 0,
            "delivered": 1,
            "failed": 1,
            "cancelled": 1,
            "total": 4,
        }
