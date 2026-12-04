import asyncio
import sqlite3
import time

import pytest

from soulbot.runs import (
    ActiveRunError,
    FunctionalStatus,
    RunStatus,
    SQLiteRunStore,
    SessionKey,
)
from soulbot.runs.models import RunIntegrityError
from soulbot.runs.sqlite_run_store import _pid_is_alive


@pytest.fixture
async def store(tmp_path):
    value = SQLiteRunStore(tmp_path / "runs.db")
    await value.initialize()
    await value.register_instance("instance", pid=123, host="test", port=None)
    yield value
    await value.close()


def test_pid_is_alive_for_current_process():
    import os

    assert _pid_is_alive(os.getpid()) is True


def test_pid_is_alive_tracks_child_process_lifecycle():
    import subprocess
    import sys

    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
    )
    try:
        assert _pid_is_alive(process.pid) is True
    finally:
        process.terminate()
        process.wait(timeout=10)
    assert _pid_is_alive(process.pid) is False


@pytest.mark.asyncio
async def test_schema_uses_wal_and_versioned_tables(store):
    connection = sqlite3.connect(store.db_path)
    try:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 3
        rows = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
        assert {row[0] for row in rows} >= {
            "session_runs",
            "session_run_events",
            "runtime_instances",
        }
    finally:
        connection.close()
    owned_connection = store._connection
    assert owned_connection is not None
    assert owned_connection.execute("PRAGMA synchronous").fetchone()[0] == 2
    assert owned_connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert owned_connection.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
    assert owned_connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


@pytest.mark.asyncio
async def test_v1_run_journal_migrates_functional_columns_without_data_loss(tmp_path):
    path = tmp_path / "legacy-runs.db"
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE session_runs (
            run_id TEXT PRIMARY KEY,
            session_app TEXT NOT NULL,
            session_user TEXT NOT NULL,
            session_id TEXT NOT NULL,
            invocation_id TEXT,
            source_channel TEXT NOT NULL,
            owner_instance_id TEXT NOT NULL,
            status TEXT NOT NULL,
            started_at REAL NOT NULL,
            ended_at REAL,
            last_seq INTEGER NOT NULL DEFAULT 0,
            terminal_seq INTEGER,
            canonical_event_id TEXT,
            finalized_at REAL,
            error_code TEXT
        );
        INSERT INTO session_runs VALUES (
            'legacy', 'app', 'user', 'session', NULL, 'web', 'old-owner',
            'COMPLETED', 1.0, 2.0, 0, NULL, NULL, 2.0, NULL
        );
        PRAGMA user_version=1;
        """
    )
    connection.close()
    store = SQLiteRunStore(path)
    try:
        await store.initialize()
        record = await store.get_run("legacy")
        assert record is not None
        assert record.status is RunStatus.COMPLETED
        assert record.functional_status is None
        assert record.functional_error_code is None
        migrated = sqlite3.connect(path)
        try:
            columns = {
                row[1] for row in migrated.execute("PRAGMA table_info(session_runs)")
            }
            assert {"functional_status", "functional_error_code"} <= columns
            assert migrated.execute("PRAGMA user_version").fetchone()[0] == 3
        finally:
            migrated.close()
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_one_active_run_per_full_session_key(store):
    key = SessionKey("app", "user", "same")
    first = await store.create_run(
        run_id="run-1",
        key=key,
        source_channel="web",
        owner_instance_id="instance",
    )
    with pytest.raises(ActiveRunError) as raised:
        await store.create_run(
            run_id="run-2",
            key=key,
            source_channel="telegram",
            owner_instance_id="instance",
        )
    assert raised.value.record.run_id == first.run_id

    other = await store.create_run(
        run_id="run-3",
        key=SessionKey("app", "other-user", "same"),
        source_channel="web",
        owner_instance_id="instance",
    )
    assert other.run_id == "run-3"


@pytest.mark.asyncio
async def test_event_bytes_are_exact_and_invocation_cannot_drift(store):
    key = SessionKey("app", "user", "session")
    await store.create_run(
        run_id="run",
        key=key,
        source_channel="web",
        owner_instance_id="instance",
    )
    await store.mark_running("run", owner_instance_id="instance")
    payload = "{\"text\":\"中\\r\\nline\"}".encode()
    event = await store.append_event(
        "run",
        owner_instance_id="instance",
        event_id="event-1",
        invocation_id="invocation",
        event_json=payload,
    )

    assert event.seq == 1
    assert (await store.list_events("run", key=key))[0].event_json == payload
    with pytest.raises(RunIntegrityError, match="invocation_id"):
        await store.append_event(
            "run",
            owner_instance_id="instance",
            event_id="event-2",
            invocation_id="different",
            event_json=b"{}",
        )


@pytest.mark.asyncio
async def test_concurrent_append_assigns_contiguous_unique_sequences(store):
    key = SessionKey("app", "user", "concurrent")
    await store.create_run(
        run_id="concurrent-run",
        key=key,
        source_channel="web",
        owner_instance_id="instance",
    )

    written = await asyncio.gather(*(
        store.append_event(
            "concurrent-run",
            owner_instance_id="instance",
            event_id=f"event-{index}",
            invocation_id="invocation",
            event_json=f'{{"index":{index}}}'.encode(),
        )
        for index in range(100)
    ))

    assert sorted(event.seq for event in written) == list(range(1, 101))
    replay = await store.list_events("concurrent-run", key=key)
    assert [event.seq for event in replay] == list(range(1, 101))
    assert len({event.event_id for event in replay}) == 100


@pytest.mark.asyncio
async def test_terminal_event_is_finalized_without_rewriting_payload(store):
    key = SessionKey("app", "user", "session")
    await store.create_run(
        run_id="run",
        key=key,
        source_channel="web",
        owner_instance_id="instance",
    )
    event = await store.append_event(
        "run",
        owner_instance_id="instance",
        event_id="final",
        invocation_id="invocation",
        event_json=b'{"answer":true}',
    )
    record = await store.finalize_from_event(
        "run",
        owner_instance_id="instance",
        terminal_seq=event.seq,
        canonical_event_id=event.event_id,
        status=RunStatus.COMPLETED,
        functional_status=FunctionalStatus.FAIL,
        functional_error_code="ROUTER_BYPASS_DETECTED",
    )

    assert record.status is RunStatus.COMPLETED
    assert record.terminal_seq == 1
    assert record.canonical_event_id == "final"
    assert record.functional_status is FunctionalStatus.FAIL
    assert record.functional_error_code == "ROUTER_BYPASS_DETECTED"
    assert (await store.list_events("run", key=key))[0].event_json == b'{"answer":true}'


@pytest.mark.asyncio
async def test_active_session_cannot_be_deleted(store):
    key = SessionKey("app", "user", "session")
    await store.create_run(
        run_id="run",
        key=key,
        source_channel="web",
        owner_instance_id="instance",
    )
    with pytest.raises(ActiveRunError):
        await store.delete_session(key)

    await store.finish_run(
        "run",
        owner_instance_id="instance",
        status=RunStatus.CANCELLED,
    )
    assert await store.delete_session(key) == 1
    assert await store.get_run("run", key=key) is None


@pytest.mark.asyncio
async def test_session_delete_reports_cascaded_events_and_payload_bytes(store):
    key = SessionKey("app", "user", "delete-counts")
    payloads = (b'{"chunk":"one"}', "中文".encode())
    for index, payload in enumerate(payloads, start=1):
        run_id = f"run-{index}"
        await store.create_run(
            run_id=run_id,
            key=key,
            source_channel="web",
            owner_instance_id="instance",
        )
        await store.append_event(
            run_id,
            owner_instance_id="instance",
            event_id=f"event-{index}",
            invocation_id=f"invocation-{index}",
            event_json=payload,
        )
        await store.finish_run(
            run_id,
            owner_instance_id="instance",
            status=RunStatus.COMPLETED,
        )

    result = await store.delete_session_data(key)

    assert result.runs_deleted == 2
    assert result.run_events_deleted == 2
    assert result.event_payload_bytes_deleted == sum(map(len, payloads))
    assert await store.list_runs(key) == []


@pytest.mark.asyncio
async def test_retention_never_prunes_interrupted_runs(store):
    old = time.time() - 1000
    for run_id, status in (
        ("completed", RunStatus.COMPLETED),
        ("interrupted", RunStatus.INTERRUPTED),
    ):
        await store.create_run(
            run_id=run_id,
            key=SessionKey("app", "user", run_id),
            source_channel="web",
            owner_instance_id="instance",
            now=old,
        )
        await store.finish_run(
            run_id,
            owner_instance_id="instance",
            status=status,
            now=old,
        )

    assert await store.prune_terminal_runs(older_than=time.time()) == 1
    assert await store.get_run("completed") is None
    assert (await store.get_run("interrupted")).status is RunStatus.INTERRUPTED


@pytest.mark.asyncio
async def test_stats_expose_counts_without_database_path(store):
    key = SessionKey("app", "user", "session")
    await store.create_run(
        run_id="stats-run",
        key=key,
        source_channel="web",
        owner_instance_id="instance",
    )
    await store.append_event(
        "stats-run",
        owner_instance_id="instance",
        event_id="stats-event",
        invocation_id="stats-invocation",
        event_json=b'{}',
    )

    stats = await store.get_stats()

    assert stats["run_count"] == 1
    assert stats["event_count"] == 1
    assert stats["status_counts"]["RUNNING"] == 1
    assert stats["database_bytes"] > 0
    assert stats["database_bytes"] == sum(
        stats[name]
        for name in ("main_database_bytes", "wal_bytes", "shm_bytes")
    )
    assert stats["event_payload_bytes"] == 2
    assert stats["page_size"] > 0
    assert stats["page_count"] > 0
    assert stats["freelist_count"] >= 0
    assert stats["reclaimable_bytes"] == (
        stats["page_size"] * stats["freelist_count"]
    )
    assert "db_path" not in stats


@pytest.mark.asyncio
async def test_runtime_stats_use_heartbeat_freshness_and_prune_expired_leases(tmp_path):
    value = SQLiteRunStore(tmp_path / "runtime-stats.db")
    await value.initialize()
    try:
        await value.register_instance(
            "stale-free",
            pid=101,
            host="test",
            port=None,
            now=100.0,
        )
        await value.register_instance(
            "stale-owner",
            pid=102,
            host="test",
            port=None,
            now=100.0,
        )
        await value.register_instance(
            "fresh",
            pid=103,
            host="test",
            port=None,
            now=1000.0,
        )
        key = SessionKey("app", "user", "active")
        await value.create_run(
            run_id="active-run",
            key=key,
            source_channel="web",
            owner_instance_id="stale-owner",
            now=100.0,
        )

        before = await value.get_stats(active_after=500.0)
        first_prune = await value.prune_runtime_instances(older_than=500.0)
        retained = await value.get_stats(active_after=500.0)

        assert before["runtime_instance_count"] == 3
        assert before["open_runtime_instances"] == 3
        assert before["active_runtime_instances"] == 1
        assert before["stale_runtime_instances"] == 2
        assert first_prune == 1
        assert retained["runtime_instance_count"] == 2
        assert retained["stale_runtime_instances"] == 1

        await value.finish_run(
            "active-run",
            owner_instance_id="stale-owner",
            status=RunStatus.INTERRUPTED,
            now=200.0,
        )
        assert await value.prune_runtime_instances(older_than=500.0) == 1
        after = await value.get_stats(active_after=500.0)
        assert after["runtime_instance_count"] == 1
        assert after["active_runtime_instances"] == 1
        assert after["stale_runtime_instances"] == 0
    finally:
        await value.close()


@pytest.mark.asyncio
async def test_dead_owner_conflict_is_taken_over_inline(store):
    # doc 263: a crashed owner's orphan used to 409 the session until the next
    # restart's sweep; the sweep's dead-owner criteria now run at conflict time.
    key = SessionKey("app", "user", "orphaned")
    from tests._journal_seed import seed_run
    seed_run(store, run_id='run-orphan', app=key.app_name, user=key.user_id,
             session=key.session_id, owner='ghost-instance')
    orphan = await store.get_run('run-orphan')
    import time as _time
    await store.register_instance('live-instance', pid=123, host='test', port=None)
    record = await store.create_run(
        run_id="run-takeover",
        key=key,
        source_channel="web",
        owner_instance_id="live-instance",
        stale_before=_time.time() - 45.0,
    )
    assert record.run_id == "run-takeover"
    old = await store.get_run(orphan.run_id)
    assert old.status is RunStatus.INTERRUPTED
    assert old.error_code == "RUNTIME_INTERRUPTED"


@pytest.mark.asyncio
async def test_alive_owner_conflict_still_raises(store):
    import os as _os
    import socket as _socket
    import time as _time
    await store.register_instance(
        "alive-owner", pid=_os.getpid(), host=_socket.gethostname(), port=None
    )
    key = SessionKey("app", "user", "guarded")
    first = await store.create_run(
        run_id="run-live",
        key=key,
        source_channel="web",
        owner_instance_id="alive-owner",
    )
    await store.register_instance('other', pid=_os.getpid(), host=_socket.gethostname(), port=None)
    with pytest.raises(ActiveRunError) as raised:
        await store.create_run(
            run_id="run-blocked",
            key=key,
            source_channel="web",
            owner_instance_id="other",
            stale_before=_time.time() - 45.0,
        )
    assert raised.value.record.run_id == first.run_id
