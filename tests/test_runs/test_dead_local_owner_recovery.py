"""04 series doc 135 §7 C2: a killed local server (power cut, taskkill) is a dead owner at once, however fresh its last heartbeat.

register_instance stores the bind host (127.0.0.1 / 0.0.0.0), not socket.gethostname(), so the stale sweep and the create_run
take-over used to treat every local owner as remote and judge it by heartbeat age only. A restart within the 45 s window then
hit ActiveRunError and the H3 startup re-entry of an interrupted engine run failed (live probe cache/2, 2026-09-16).
"""
from __future__ import annotations

import subprocess
import sys
import time

import pytest

from soulbot.runs import ActiveRunError, RunStatus, SQLiteRunStore, SessionKey
from soulbot.runs.sqlite_run_store import _is_local_host, _pid_is_alive
from tests._journal_seed import seed_run


def _dead_pid() -> int:
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait(timeout=30)
    assert _pid_is_alive(process.pid) is False
    return process.pid


def test_bind_hosts_count_as_local():
    import socket

    local = socket.gethostname()
    for host in ("127.0.0.1", "0.0.0.0", "localhost", "::1", local):
        assert _is_local_host(host, local) is True
    assert _is_local_host("some-other-box", local) is False
    assert _is_local_host(None, local) is False


@pytest.mark.asyncio
async def test_dead_local_owner_is_swept_despite_a_fresh_heartbeat(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs.db")
    await store.initialize()
    try:
        now = time.time()
        await store.register_instance("old", pid=_dead_pid(), host="127.0.0.1", port=2034, now=now)   # heartbeat: right now
        key = SessionKey("app", "user", "session-cut")
        seed_run(store, run_id='r1', app=key.app_name, user=key.user_id, session=key.session_id, owner='old')
        run = await store.get_run('r1')
        import os
        await store.register_instance("new", pid=os.getpid(), host="127.0.0.1", port=2034, now=now)
        recovered = await store.recover_stale_runs(current_instance_id="new", stale_before=now - 45, now=now)
        assert recovered == 1
        record = await store.get_run(run.run_id, key=key)
        assert record.status is RunStatus.INTERRUPTED and record.error_code == "RUNTIME_INTERRUPTED"
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_create_run_takes_over_a_dead_local_owner_at_once(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs.db")
    await store.initialize()
    try:
        now = time.time()
        await store.register_instance("old", pid=_dead_pid(), host="0.0.0.0", port=2034, now=now)
        key = SessionKey("app", "user", "session-cut")
        seed_run(store, run_id='r1', app=key.app_name, user=key.user_id, session=key.session_id, owner='old')
        import os
        await store.register_instance("new", pid=os.getpid(), host="0.0.0.0", port=2034, now=now)
        taken = await store.create_run(run_id="r2", key=key, source_channel="engine_recovery", owner_instance_id="new",
                                       stale_before=now - 45)
        assert taken.run_id == "r2" and taken.status is RunStatus.STARTING
        assert (await store.get_run("r1", key=key)).status is RunStatus.INTERRUPTED
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_a_live_local_owner_with_a_fresh_heartbeat_still_blocks(tmp_path):
    import os

    store = SQLiteRunStore(tmp_path / "runs.db")
    await store.initialize()
    try:
        now = time.time()
        await store.register_instance("old", pid=os.getpid(), host="127.0.0.1", port=2034, now=now)
        key = SessionKey("app", "user", "session-live")
        run = await store.create_run(run_id="r1", key=key, source_channel="web", owner_instance_id="old")
        await store.mark_running(run.run_id, owner_instance_id="old")
        await store.register_instance('new', pid=os.getpid(), host='127.0.0.1', port=2035)
        assert await store.recover_stale_runs(current_instance_id="new", stale_before=now - 45, now=now) == 0
        with pytest.raises(ActiveRunError):
            await store.create_run(run_id="r2", key=key, source_channel="web", owner_instance_id="new", stale_before=now - 45)
    finally:
        await store.close()
