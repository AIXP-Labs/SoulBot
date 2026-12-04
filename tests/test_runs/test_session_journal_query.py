"""04 series doc 262 A2 (the alpha.105 incident, doc 261): the read-only journal preview the host's startup scan runs BEFORE
run_manager.start() - SQLiteRunStore.latest_session_runs_sync / interrupted_sessions_sync (and their async twins).

A session is journal-interrupted when its latest run (a) is already INTERRUPTED or (b) is STARTING / RUNNING under another instance
whose owner is dead by EXACTLY the criterion of _recover_stale_runs_sync (one shared helper, _owner_row_is_dead): the sessions the
preview returns under (b) are the runs the sweep then marks. Every store here is a temp file or ":memory:"."""
from __future__ import annotations

import asyncio
import os
import sqlite3
import time

import pytest

from soulbot.runs import RunStatus, SQLiteRunStore
from tests._journal_seed import register_dead_instance, register_live_instance, seed_run
from tests.test_runs.test_dead_local_owner_recovery import _dead_pid

APP = "app"
NEW = "new"   # the instance whose scan / sweep is under test


@pytest.fixture
def owned_store():
    stores = []

    def create(path):
        store = SQLiteRunStore(path)
        stores.append(store)
        return store

    try:
        yield create
    finally:
        async def close_owned():
            errors = []
            for store in reversed(stores):
                try:
                    await store.close()
                except Exception as error:
                    errors.append(error)
            if errors:
                raise ExceptionGroup("Owned journal query test stores failed to close", errors)

        try:
            asyncio.run(close_owned())
        finally:
            stores.clear()


def test_a_fresh_journal_file_and_memory_answer_empty_without_an_exception(tmp_path, owned_store):
    """create_app scans before run_manager.start() initialised the schema: the preview creates the tables itself (idempotent) and answers
    with an empty dict for a journal file that does not exist yet and for ':memory:'"""
    path = tmp_path / "data" / "soulbot_runs.db"
    store = owned_store(path)
    assert store.interrupted_sessions_sync(APP, current_instance_id=NEW, stale_before=time.time() - 45) == {}
    assert store.latest_session_runs_sync(APP, current_instance_id=NEW, stale_before=time.time() - 45) == {}
    assert path.is_file()
    connection = sqlite3.connect(path)
    try:
        assert {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")} >= {"session_runs", "runtime_instances"}
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 3
    finally:
        connection.close()
    memory = owned_store(":memory:")
    assert memory.interrupted_sessions_sync(APP, current_instance_id=NEW, stale_before=0) == {}
    assert memory.latest_session_runs_sync(APP, current_instance_id=NEW, stale_before=0) == {}
    memory._initialize_sync()   # a second initialisation (run_manager.start()) is a no-op on the same connection
    assert memory.interrupted_sessions_sync(APP, current_instance_id=NEW, stale_before=0) == {}


def _matrix(store: SQLiteRunStore, now: float) -> dict[str, str]:
    """every owner state the sweep distinguishes, one session each: {session: run_id}"""
    register_dead_instance(store, "stopped", now=now)                                                  # stopped_at set
    register_live_instance(store, "deadpid", now=now, pid=_dead_pid(), host="127.0.0.1")              # local, pid dead, heartbeat fresh
    register_live_instance(store, "remote-stale", now=now - 100, pid=4242, host="remote-box.invalid")   # remote, heartbeat older than stale_before
    register_live_instance(store, "remote-fresh", now=now, pid=4242, host="remote-box.invalid")         # remote, heartbeat fresh
    register_live_instance(store, "local-alive", now=now - 1000, pid=os.getpid(), host="127.0.0.1")   # local, pid alive, heartbeat old
    register_live_instance(store, NEW, now=now, pid=os.getpid(), host="127.0.0.1")                    # this instance
    runs = {
        "s-stopped": seed_run(store, app=APP, user="u1", session="s-stopped", status="RUNNING", owner="stopped", started_at=now - 10),
        "s-deadpid": seed_run(store, app=APP, user="u1", session="s-deadpid", status="RUNNING", owner="deadpid", started_at=now - 10),
        "s-remote-stale": seed_run(store, app=APP, user="u1", session="s-remote-stale", status="STARTING", owner="remote-stale", started_at=now - 10),
        "s-remote-fresh": seed_run(store, app=APP, user="u1", session="s-remote-fresh", status="RUNNING", owner="remote-fresh", started_at=now - 10),
        "s-local-alive": seed_run(store, app=APP, user="u1", session="s-local-alive", status="RUNNING", owner="local-alive", started_at=now - 10),
        "s-unknown": seed_run(store, app=APP, user="u1", session="s-unknown", status="RUNNING", owner="never-registered", started_at=now - 10),
        "s-own": seed_run(store, app=APP, user="u1", session="s-own", status="RUNNING", owner=NEW, started_at=now - 10),
        "s-done": seed_run(store, app=APP, user="u1", session="s-done", status="COMPLETED", owner="stopped", started_at=now - 10),
        "s-already": seed_run(store, app=APP, user="u1", session="s-already", status="INTERRUPTED", owner="stopped", error_code="SUPPLY_WAITING", started_at=now - 10),
        "s-failed": seed_run(store, app=APP, user="u1", session="s-failed", status="FAILED", owner="never-registered", started_at=now - 10),
        "s-cancelled": seed_run(store, app=APP, user="u1", session="s-cancelled", status="CANCELLED", owner="stopped", started_at=now - 10),
        "other-app": seed_run(store, app="other", user="u1", session="s-elsewhere", status="RUNNING", owner="stopped", started_at=now - 10),
    }
    return runs


def test_interrupted_sessions_agree_with_the_stale_sweep(tmp_path, owned_store):
    """the set of sessions the preview returns under (b) == the runs _recover_stale_runs_sync marks INTERRUPTED on the same data, with the
    same current instance and stale window; (a) sessions are returned too; a live owner (fresh remote heartbeat, or a local pid that is
    alive however old its heartbeat) and this instance's own run are neither returned nor marked"""
    store = owned_store(tmp_path / "runs.db")
    now = time.time()
    stale_before = now - 45
    runs = _matrix(store, now)
    latest = store.latest_session_runs_sync(APP, current_instance_id=NEW, stale_before=stale_before)
    assert set(latest) == {s for s in runs if s != "other-app"}   # another app's rows are invisible
    interrupted = store.interrupted_sessions_sync(APP, current_instance_id=NEW, stale_before=stale_before)
    assert set(interrupted) == {"s-stopped", "s-deadpid", "s-remote-stale", "s-unknown", "s-already"}
    assert all(info["interrupted"] for info in interrupted.values()) and interrupted == {s: i for s, i in latest.items() if i["interrupted"]}
    b_set = {s for s, i in interrupted.items() if i["status"] in ("STARTING", "RUNNING")}
    assert b_set == {"s-stopped", "s-deadpid", "s-remote-stale", "s-unknown"} and interrupted["s-already"]["error_code"] == "SUPPLY_WAITING"
    assert {s: latest[s]["owner_dead"] for s in ("s-remote-fresh", "s-local-alive", "s-own", "s-done", "s-stopped")} == {
        "s-remote-fresh": False, "s-local-alive": False, "s-own": False, "s-done": True, "s-stopped": True}
    assert latest["s-done"]["interrupted"] is False and latest["s-done"]["status"] == "COMPLETED"   # dead owner, terminal run: not interrupted
    for session, info in latest.items():
        assert info["run_id"] == runs[session] and info["session_user"] == "u1" and info["started_at"] == pytest.approx(now - 10)
        assert set(info) == {"session_user", "run_id", "status", "error_code", "owner_instance_id", "started_at", "owner_dead", "interrupted"}
    # the sweep marks exactly the (b) set - and one run of the other app, which the app-scoped preview never showed
    marked = store._recover_stale_runs_sync(NEW, stale_before, now)
    assert marked == len(b_set) + 1
    for session, run_id in runs.items():
        record = store._get_run_sync(run_id, None)
        if session in b_set or session == "other-app":
            assert record.status is RunStatus.INTERRUPTED and record.error_code == "RUNTIME_INTERRUPTED", session
        elif session in ("s-remote-fresh", "s-local-alive", "s-own"):
            assert record.status is RunStatus.RUNNING, session
    # after the sweep the same sessions are interrupted, now all by (a)
    after = store.interrupted_sessions_sync(APP, current_instance_id=NEW, stale_before=stale_before)
    assert set(after) == set(interrupted) and all(i["status"] == "INTERRUPTED" for i in after.values())
    assert {s: after[s]["error_code"] for s in b_set} == {s: "RUNTIME_INTERRUPTED" for s in b_set}
    again = store.latest_session_runs_sync(APP, current_instance_id=NEW, stale_before=stale_before)
    assert {s: again[s]["interrupted"] for s in ("s-remote-fresh", "s-local-alive", "s-own", "s-done", "s-failed", "s-cancelled")} == {
        "s-remote-fresh": False, "s-local-alive": False, "s-own": False, "s-done": False, "s-failed": False, "s-cancelled": False}


def test_only_the_latest_run_of_a_session_counts_whichever_user_it_is_under(tmp_path, owned_store):
    store = owned_store(tmp_path / "runs.db")
    now = time.time()
    register_dead_instance(store, "old", now=now)
    # s1: an older run INTERRUPTED, a newer one COMPLETED -> not interrupted
    seed_run(store, app=APP, user="u1", session="s1", status="INTERRUPTED", owner="old", error_code="RUNTIME_INTERRUPTED", started_at=now - 100)
    seed_run(store, app=APP, user="u1", session="s1", status="COMPLETED", owner="old", started_at=now - 50)
    # s2: the other way round -> interrupted
    seed_run(store, app=APP, user="u1", session="s2", status="COMPLETED", owner="old", started_at=now - 100)
    seed_run(store, app=APP, user="u1", session="s2", status="RUNNING", owner="old", started_at=now - 50)
    # s3: rows under two users; the latest run overall (u2, COMPLETED) decides and names its user
    seed_run(store, app=APP, user="u1", session="s3", status="INTERRUPTED", owner="old", error_code="RUNTIME_INTERRUPTED", started_at=now - 100)
    seed_run(store, app=APP, user="u2", session="s3", status="COMPLETED", owner="old", started_at=now - 50)
    # s4: two runs started in the same second - the later row (rowid) is the latest
    seed_run(store, app=APP, user="u1", session="s4", status="COMPLETED", owner="old", started_at=now - 20)
    seed_run(store, app=APP, user="u1", session="s4", status="INTERRUPTED", owner="old", error_code="SUPPLY_INTERRUPTED", started_at=now - 20)
    latest = store.latest_session_runs_sync(APP, current_instance_id=NEW, stale_before=now - 45)
    assert {s: (i["status"], i["interrupted"]) for s, i in latest.items()} == {
        "s1": ("COMPLETED", False), "s2": ("RUNNING", True), "s3": ("COMPLETED", False), "s4": ("INTERRUPTED", True)}
    assert latest["s3"]["session_user"] == "u2" and latest["s4"]["error_code"] == "SUPPLY_INTERRUPTED"
    assert set(store.interrupted_sessions_sync(APP, current_instance_id=NEW, stale_before=now - 45)) == {"s2", "s4"}
    assert store.interrupted_sessions_sync("other", current_instance_id=NEW, stale_before=now - 45) == {}


@pytest.mark.asyncio
async def test_the_async_twins_return_the_same_answer(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs.db")
    await store.initialize()
    try:
        now = time.time()
        register_dead_instance(store, "old", now=now)
        seed_run(store, app=APP, user="u1", session="s1", status="RUNNING", owner="old", started_at=now - 10)
        seed_run(store, app=APP, user="u1", session="s2", status="COMPLETED", owner="old", started_at=now - 10)
        sync_latest = store.latest_session_runs_sync(APP, current_instance_id=NEW, stale_before=now - 45)
        sync_interrupted = store.interrupted_sessions_sync(APP, current_instance_id=NEW, stale_before=now - 45)
        assert await store.latest_session_runs(APP, current_instance_id=NEW, stale_before=now - 45) == sync_latest
        assert await store.interrupted_sessions(APP, current_instance_id=NEW, stale_before=now - 45) == sync_interrupted == {"s1": sync_latest["s1"]}
    finally:
        await store.close()
    with pytest.raises(RuntimeError):   # a closed store raises (the scan's helper turns that into no_session_journal)
        store.interrupted_sessions_sync(APP, current_instance_id=NEW, stale_before=now - 45)
