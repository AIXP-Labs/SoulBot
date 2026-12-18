"""04 series doc 262 A2 (the user's decision of 2026-09-26 "a2", after the alpha.105 incident of doc 261): the discovery source of
interrupted engine runs at host startup is THIS app's own session journal (the run manager's SQLite session_runs / runtime_instances),
not "every RUNNING cache of the engine directory". A RUNNING cache is marked / asked / re-entered / probed ONLY when the session it is
bound to (its _index.json session_id = the host SessionKey.session_id; the lifecycle user_id = SessionKey.user_id) has, in the journal,
a latest host run that is interrupted: (a) already INTERRUPTED (RUNTIME_INTERRUPTED, SUPPLY_WAITING, SUPPLY_INTERRUPTED) or (b)
STARTING / RUNNING under a dead owner by the stale sweep's own criterion. Every other RUNNING cache is skipped before any write and
named in report["skipped"] (not_in_session_journal; no_session_journal for a runtime without a journal). A test process with an empty
temp journal can therefore never touch a production cache, wherever its registry points - the guarantee A2 buys on top of A / B / C.

Every engine and journal here is a temp copy / temp file / ":memory:"; nothing names the live agent. Needs the alpha.105 engine's
lib/supply_flow (SOULBOT_ENGINE_TEST_DIR; doc 256 §8.3 skip policy)."""
from __future__ import annotations

import importlib
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests._journal_seed import _owned_journal_lifetime as _owned_journal_lifetime
from tests.helpers.engine_run_fixture import write_recovery_index

from soulbot import engine_hooks
from soulbot.privacy import opaque_runtime_ref
from soulbot.runs import SQLiteRunStore, SessionRunManager
from soulbot.server.api_server import create_app
from soulbot.sessions import InMemorySessionService
from tests._journal_seed import (
    DEAD_OWNER, JournalRunManager, journal_manager, register_dead_instance, register_live_instance, seed_interrupted_session, seed_run,
)
from tests.test_aisop.test_v7_h3_interrupted_resume import (
    CREATED_AT, _FakeRunManager, _FakeRuntime, _life, _run, _sha, _supply_record, _waiting_after_start, _write,
)
from tests.test_server.test_api_server import _RecordingRunManager, _engine_app, _iso105
from tests.test_server.test_startup_scan_own_engines import _bytes, _untouched

RESUME_ENV = "SOULBOT_RESUME_INTERRUPTED_RUNS"
APP = "agentx"
HOOKS_LOG = "soulbot.engine_hooks"
WAIT_LOG = "soulbot.supply_wait"


@pytest.fixture(autouse=True)
def _alpha105_engine(monkeypatch):
    pytest.importorskip("lib.supply_flow")
    monkeypatch.setenv("SOULBOT_SUPPLY_WAIT_MAX_SECONDS", "120")


def _engine(tmp_path: Path, caches: dict[str, dict], *, sub: str = "") -> Path:
    """<tmp>[/sub]/soulrun_aiap with one RUNNING cache (created before this instance) per entry: {cache: lifecycle fields}"""
    engine = (tmp_path / sub if sub else tmp_path) / "soulrun_aiap"
    root = engine / ".execution_cache"
    for name, life in caches.items():
        write_recovery_index(root / name, session=life["session_id"], started_at="2026-09-16T08:28:39.171Z",
                             updated_at="2026-09-16T08:28:39.187Z")
        _write(root / name / "_host_lifecycle.json", {"channel": "web", "engine_run": True, "created_at": CREATED_AT, **life})
        (root / name / "_public").mkdir(exist_ok=True)
    return engine


def _cache(engine: Path, name: str) -> Path:
    return engine / ".execution_cache" / name


def _runtime(engine: Path, manager) -> _FakeRuntime:
    return _FakeRuntime(engine_dirs={APP: engine}, run_manager=manager)


def _skipped(report: dict, cache: str) -> list[dict]:
    return [s for s in report["skipped"] if s.get("cache") == cache]


def _warnings(caplog, text: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno == logging.WARNING and text in r.getMessage()]


def test_mode_true_handles_the_journals_session_and_skips_the_other_cache_untouched(tmp_path, monkeypatch, caplog):
    """(1) journal: S1's latest run RUNNING under a dead owner -> cache 1 is marked and listed for the resumer; cache 2 (S2, no journal row)
    -> skipped not_in_session_journal, every file byte-identical, one WARNING; report["journal"] counts one interrupted session"""
    monkeypatch.setenv(RESUME_ENV, 'true')
    engine = _engine(tmp_path, {"1": {"session_id": "s1", "user_id": "u1"}, "2": {"session_id": "s2", "user_id": "u1"}})
    before = {name: _bytes(_cache(engine, name)) for name in ("1", "2")}
    runtime = _runtime(engine, journal_manager(APP, "s1"))
    with caplog.at_level(logging.INFO, logger=HOOKS_LOG):
        report = engine_hooks.scan_interrupted_runs_sync(runtime)
    assert runtime.startup_scan_done is True and report["mode"] == "auto" and report["engines"] == [APP]
    assert report["journal"] == {APP: {"status": "ok", "interrupted_sessions": 1}}
    assert [i["cache"] for i in report["to_resume"]] == ["1"] and report["to_resume"][0]["session_id"] == "s1" and report["to_resume"][0]["user_id"] == "u1"
    assert _life(engine, "1")["interrupted_at"] and _life(engine, "1")["interrupted_reason"] == "host restart" and _bytes(_cache(engine, "1")) != before["1"]
    assert _skipped(report, "2") == [{"cache": "2", "agent": APP, "session_id": "s2", "reason": "not_in_session_journal", "journal": None}]
    assert _skipped(report, "1") == [] and report["questions"] == [] and report["to_wait"] == []
    _untouched(_cache(engine, "2"), before["2"])
    warned = _warnings(caplog, f"engine run 2 (session {opaque_runtime_ref('s2')}")
    assert not _warnings(caplog, "engine run 2 (session s2")
    assert len(warned) == 1 and "not a journal-interrupted session" in warned[0].getMessage() and "nothing written" in warned[0].getMessage()
    assert not _warnings(caplog, "engine run 1 ")
    manager = _FakeRunManager()
    _run(engine_hooks.build_interrupted_runs_resumer(runtime, manager))
    assert [c["key"] for c in manager.calls] == [(APP, "u1", "s1")] and report["resumed"][0]["cache"] == "1" and report["unresumed"] == []
    _untouched(_cache(engine, "2"), before["2"])


@pytest.mark.parametrize('setting', ['false', None])
def test_mode_false_asks_the_journals_session_only(tmp_path, monkeypatch, setting):
    """(2) the same layout with the switch off: cache 1 gets the restart question (menu.restart-1.txt, to_post); cache 2 untouched - no menu,
    no interrupted_at, no stop record"""
    if setting is None:
        monkeypatch.delenv(RESUME_ENV, raising=False)
    else:
        monkeypatch.setenv(RESUME_ENV, setting)
    engine = _engine(tmp_path, {"1": {"session_id": "s1", "user_id": "u1"}, "2": {"session_id": "s2", "user_id": "u1"}})
    before2 = _bytes(_cache(engine, "2"))
    runtime = _runtime(engine, journal_manager(APP, "s1"))
    report = engine_hooks.scan_interrupted_runs_sync(runtime)
    assert report["mode"] == "ask" and runtime.resume_interrupted is False and report["to_resume"] == []
    assert [q["cache"] for q in report["questions"]] == ["1"] and [p["cache"] for p in report["to_post"]] == ["1"]
    life1 = _life(engine, "1")
    assert life1["interrupted_at"] and life1["stop"]["requested_by"] == "restart" and life1["stop"]["gate"]["question_id"] == "restart-1"
    assert (_cache(engine, "1") / "_public" / "menu.restart-1.txt").is_file()
    assert _skipped(report, "2")[0]["reason"] == "not_in_session_journal"
    _untouched(_cache(engine, "2"), before2)
    _run(engine_hooks.build_startup_question_poster(runtime))
    posts = {c["session_id"] for c in runtime.runners[APP].calls}
    assert posts == {"s1"} and [p["cache"] for p in report["posted"]] == ["1"] and report["unposted"] == []
    _untouched(_cache(engine, "2"), before2)


@pytest.mark.parametrize("mode", ["true", "false"])
def test_a_journal_row_of_another_session_or_another_user_does_not_match(tmp_path, monkeypatch, mode):
    """(3) the journal holds S1 (user u1); cache 1 says session s3 -> skipped (no journal info for s3); cache 2 says session s1 but user u2
    -> skipped, the skipped entry shows the journal's latest run of s1 (user u1); nothing written in either mode"""
    monkeypatch.setenv(RESUME_ENV, mode)
    engine = _engine(tmp_path, {"1": {"session_id": "s3", "user_id": "u1"}, "2": {"session_id": "s1", "user_id": "u2"}})
    before = {name: _bytes(_cache(engine, name)) for name in ("1", "2")}
    runtime = _runtime(engine, journal_manager(APP, "s1"))
    report = engine_hooks.scan_interrupted_runs_sync(runtime)
    assert report["journal"] == {APP: {"status": "ok", "interrupted_sessions": 1}}
    assert report["to_resume"] == [] and report["questions"] == [] and report["to_post"] == [] and report["to_wait"] == []
    assert _skipped(report, "1") == [{"cache": "1", "agent": APP, "session_id": "s3", "reason": "not_in_session_journal", "journal": None}]
    (entry,) = _skipped(report, "2")
    assert entry["reason"] == "not_in_session_journal" and entry["session_id"] == "s1"
    assert entry["journal"]["session_user"] == "u1" and entry["journal"]["status"] == "RUNNING" and entry["journal"]["interrupted"] is True
    for name in ("1", "2"):
        _untouched(_cache(engine, name), before[name])


def test_a_session_whose_latest_run_completed_is_not_interrupted(tmp_path, monkeypatch):
    """(4) S1: an older run INTERRUPTED, a newer one COMPLETED; the cache still RUNNING -> skipped, journal shows COMPLETED"""
    monkeypatch.delenv(RESUME_ENV, raising=False)
    engine = _engine(tmp_path, {"1": {"session_id": "s1", "user_id": "u1"}})
    before = _bytes(_cache(engine, "1"))
    manager = JournalRunManager()
    now = time.time()
    register_dead_instance(manager.store, now=now)
    seed_run(manager.store, app=APP, user="u1", session="s1", status="INTERRUPTED", owner=DEAD_OWNER, error_code="RUNTIME_INTERRUPTED", started_at=now - 100)
    seed_run(manager.store, app=APP, user="u1", session="s1", status="COMPLETED", owner=DEAD_OWNER, started_at=now - 50)
    report = engine_hooks.scan_interrupted_runs_sync(_runtime(engine, manager))
    assert report["journal"] == {APP: {"status": "ok", "interrupted_sessions": 0}} and report["to_resume"] == []
    (entry,) = _skipped(report, "1")
    assert entry["reason"] == "not_in_session_journal" and entry["journal"]["status"] == "COMPLETED" and entry["journal"]["interrupted"] is False
    _untouched(_cache(engine, "1"), before)


def test_a_supply_waiting_session_is_taken_over_in_mode_true_and_asked_in_mode_false(tmp_path, monkeypatch):
    """(5) S1's latest run INTERRUPTED with SUPPLY_WAITING (alpha.105: the runner ended the host run while the engine waits for its supply)
    and the cache holds an AUTHORIZED wait with a probe time: mode true -> to_wait and SupplyWaiter.start() schedules it; mode false ->
    the restart question with the wait suspended (existing behaviour kept)"""
    monkeypatch.setenv(RESUME_ENV, 'true')
    engine = _engine(tmp_path, {"1": {"session_id": "s1", "user_id": "u1", "supply": _supply_record()}}, sub="auto")
    runtime = _runtime(engine, journal_manager(APP, "s1", how="interrupted"))   # (a) with RUNTIME_INTERRUPTED: a graceful shutdown
    report = engine_hooks.scan_interrupted_runs_sync(runtime)
    assert report["journal"] == {APP: {"status": "ok", "interrupted_sessions": 1}}
    assert [w["cache"] for w in report["to_wait"]] == ["1"] and report["to_wait"][0]["session_id"] == "s1" and report["to_resume"] == []
    assert _life(engine, "1")["interrupted_at"] and _life(engine, "1")["supply"]["state"] == "AUTHORIZED" and _life(engine, "1")["supply"]["probe"]["next_at"]
    assert _waiting_after_start(runtime, _FakeRunManager()) == ["1"]
    # the journal row as alpha.105 writes it: INTERRUPTED / SUPPLY_WAITING (a) - the same takeover
    manager = JournalRunManager()
    seed_interrupted_session(manager.store, app=APP, user="u1", session="s1", how="interrupted", error_code="SUPPLY_WAITING")
    assert manager.store.interrupted_sessions_sync(APP, current_instance_id=manager.instance_id, stale_before=time.time() - 45)["s1"]["error_code"] == "SUPPLY_WAITING"
    engine_b = _engine(tmp_path, {"1": {"session_id": "s1", "user_id": "u1", "supply": _supply_record()}}, sub="auto_b")
    runtime_b = _runtime(engine_b, manager)
    report_b = engine_hooks.scan_interrupted_runs_sync(runtime_b)
    assert [w["cache"] for w in report_b["to_wait"]] == ["1"] and _waiting_after_start(runtime_b, _FakeRunManager()) == ["1"]
    # mode false: asked, the wait suspended until the human answers (spec §1.7 step 5)
    monkeypatch.setenv(RESUME_ENV, "false")
    engine_c = _engine(tmp_path, {"1": {"session_id": "s1", "user_id": "u1", "supply": _supply_record()}}, sub="ask")
    manager_c = JournalRunManager()
    seed_interrupted_session(manager_c.store, app=APP, user="u1", session="s1", how="interrupted", error_code="SUPPLY_WAITING")
    runtime_c = _runtime(engine_c, manager_c)
    report_c = engine_hooks.scan_interrupted_runs_sync(runtime_c)
    assert report_c["questions"] == [{"cache": "1", "question_id": "restart-1", "session_id": "s1", "supply_suspended": True}] and report_c["to_wait"] == []
    life = _life(engine_c, "1")
    assert life["stop"]["gate"]["question_id"] == "restart-1" and life["supply"]["state"] == "AUTHORIZED"
    assert life["supply"]["probe"]["next_at"] is None and life["supply"]["restart_question_id"] == "restart-1"
    assert _waiting_after_start(runtime_c, _FakeRunManager()) == []


def test_a_session_whose_owner_is_alive_is_not_interrupted(tmp_path, monkeypatch):
    """(6) S1's latest run RUNNING under ANOTHER instance that is alive (this process's pid, a fresh heartbeat) -> skipped; the skipped entry's
    journal info shows owner_dead False"""
    monkeypatch.delenv(RESUME_ENV, raising=False)
    engine = _engine(tmp_path, {"1": {"session_id": "s1", "user_id": "u1"}})
    before = _bytes(_cache(engine, "1"))
    manager = JournalRunManager()
    register_live_instance(manager.store, "other-live")
    seed_run(manager.store, app=APP, user="u1", session="s1", status="RUNNING", owner="other-live")
    report = engine_hooks.scan_interrupted_runs_sync(_runtime(engine, manager))
    assert report["journal"] == {APP: {"status": "ok", "interrupted_sessions": 0}} and report["to_resume"] == [] and report["questions"] == []
    (entry,) = _skipped(report, "1")
    assert entry["reason"] == "not_in_session_journal" and entry["journal"]["status"] == "RUNNING"
    assert entry["journal"]["owner_dead"] is False and entry["journal"]["owner_instance_id"] == "other-live" and entry["journal"]["interrupted"] is False
    _untouched(_cache(engine, "1"), before)


@pytest.mark.parametrize("kind", ["fresh_file", "memory"])
def test_a_fresh_journal_skips_every_running_cache_without_an_exception(tmp_path, monkeypatch, kind):
    """(7) a journal whose tables do not exist yet (a fresh temp file, as create_app's own store before run_manager.start()) and ':memory:':
    no exception, every RUNNING cache skipped, startup_scan_done True, nothing written"""
    monkeypatch.delenv(RESUME_ENV, raising=False)
    engine = _engine(tmp_path, {"1": {"session_id": "s1", "user_id": "u1"}, "2": {"session_id": "s2", "user_id": "u1", "supply": _supply_record()}})
    before = {name: _bytes(_cache(engine, name)) for name in ("1", "2")}
    store = SQLiteRunStore(tmp_path / "data" / "soulbot_runs.db") if kind == "fresh_file" else SQLiteRunStore(":memory:")
    runtime = _runtime(engine, JournalRunManager(store))
    report = engine_hooks.scan_interrupted_runs_sync(runtime)
    assert runtime.startup_scan_done is True and report["engines"] == [APP] and report["journal"] == {APP: {"status": "ok", "interrupted_sessions": 0}}
    assert sorted(s["cache"] for s in report["skipped"]) == ["1", "2"] and all(s["reason"] == "not_in_session_journal" for s in report["skipped"])
    assert report["to_resume"] == [] and report["to_wait"] == [] and report["questions"] == [] and report["to_notify"] == []
    for name in ("1", "2"):
        _untouched(_cache(engine, name), before[name])
    assert _waiting_after_start(runtime, _FakeRunManager()) == []
    for name in ("1", "2"):
        _untouched(_cache(engine, name), before[name])
    store._close_sync()   # doc 262 A2 fix log R1-4: release the WAL handles before pytest prunes its basetemp on Windows


def test_a_runtime_without_a_run_manager_has_no_journal_and_touches_nothing(tmp_path, monkeypatch, caplog):
    """(8) a hand-built runtime without run_manager -> no_session_journal: every row skipped with that reason, nothing written, ONE warning
    from the scan (the per-row lines are INFO); the waiter warns per cache it would have probed and schedules nothing"""
    monkeypatch.setenv(RESUME_ENV, 'true')
    engine = _engine(tmp_path, {"1": {"session_id": "s1", "user_id": "u1"}, "2": {"session_id": "s2", "user_id": "u1", "supply": _supply_record()}})
    before = {name: _bytes(_cache(engine, name)) for name in ("1", "2")}
    runtime = _FakeRuntime(engine_dirs={APP: engine}, run_manager=None)
    with caplog.at_level(logging.INFO, logger=HOOKS_LOG):
        report = engine_hooks.scan_interrupted_runs_sync(runtime)
    assert runtime.startup_scan_done is True and report["journal"] == {APP: {"status": "no_session_journal", "interrupted_sessions": 0}}
    assert sorted((s["cache"], s["reason"], s["journal"]) for s in report["skipped"]) == [("1", "no_session_journal", None), ("2", "no_session_journal", None)]
    assert report["to_resume"] == [] and report["to_wait"] == [] and report["questions"] == []
    assert len(_warnings(caplog, "session journal")) == 1 and "no session journal" in _warnings(caplog, "session journal")[0].getMessage()
    for name in ("1", "2"):
        _untouched(_cache(engine, name), before[name])
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=WAIT_LOG):
        assert _waiting_after_start(runtime, _FakeRunManager()) == []
    assert len(_warnings(caplog, f"cache 2 (session {opaque_runtime_ref('s2')}) is waiting for its supply")) == 1
    assert not _warnings(caplog, "cache 2 (session s2)") and not _warnings(caplog, "cache 1 ")
    for name in ("1", "2"):
        _untouched(_cache(engine, name), before[name])


@pytest.mark.asyncio
async def test_incident_replay_an_empty_journal_never_touches_a_running_cache(tmp_path, monkeypatch):
    """(9) the guarantee A2 buys: an app built by create_app on a temp agents_dir whose OWN engine holds two RUNNING caches created before the
    instance, with an EMPTY temp journal - switch off: no cache marked, no question opened, bytes identical, two not_in_session_journal
    entries, nothing posted at startup; switch on: nothing re-entered, the waiter's snapshot empty (one cache even holds an overdue
    AUTHORIZED supply wait it would otherwise probe)"""
    prepare = importlib.import_module("prepare_cache")
    past = _iso105(datetime.now(timezone.utc) - timedelta(minutes=5))
    monkeypatch.setenv(RESUME_ENV, "false")
    own_dir, caches = _engine_app(tmp_path / "ask", created={"s1": past, "s2": past})
    before = {s: _bytes(c) for s, c in caches.items()}
    service = InMemorySessionService()
    await service.create_session("demo_agent", "u1", agent_name="demo_agent", session_id="s1")
    manager = _RecordingRunManager()   # an empty temp journal: nothing of this app's sessions is interrupted
    app = create_app(agents_dir=own_dir, session_service=service, dev_ui=False, run_manager=manager)
    runtime = app.state.soulbot_runtime
    report = runtime.startup_scan
    assert report["mode"] == "ask" and report["engines"] == ["demo_agent"] and report["journal"] == {"demo_agent": {"status": "ok", "interrupted_sessions": 0}}
    assert report["questions"] == [] and report["to_post"] == [] and report["to_resume"] == [] and report["to_wait"] == []
    assert sorted((s["cache"], s["session_id"], s["reason"], s["journal"]) for s in report["skipped"]) == sorted(
        (caches[s].name, s, "not_in_session_journal", None) for s in ("s1", "s2"))
    for s, cache in caches.items():
        _untouched(cache, before[s])
    async with app.router.lifespan_context(app):   # the poster / resumer / waiter run at startup
        waiting = engine_hooks._SUPPLY_WAITER.snapshot()["waiting"]
    assert waiting == [] and manager.calls == [] and report["posted"] == [] and report["unposted"] == [] and report["resumed"] == []
    for s, cache in caches.items():
        _untouched(cache, before[s])
    # switch on
    monkeypatch.setenv(RESUME_ENV, "true")
    own_dir, caches = _engine_app(tmp_path / "auto", created={"s1": past, "s2": past})
    prepare._write_lifecycle(caches["s2"], supply=_supply_record())   # an overdue AUTHORIZED wait: the waiter would schedule and probe it
    before = {s: _bytes(c) for s, c in caches.items()}
    manager = _RecordingRunManager()
    app = create_app(agents_dir=own_dir, session_service=InMemorySessionService(), dev_ui=False, run_manager=manager)
    runtime = app.state.soulbot_runtime
    report = runtime.startup_scan
    assert report["mode"] == "auto" and report["to_resume"] == [] and report["to_wait"] == [] and report["to_notify"] == []
    assert sorted(s["cache"] for s in report["skipped"]) == sorted(c.name for c in caches.values()) and all(s["reason"] == "not_in_session_journal" for s in report["skipped"])
    for s, cache in caches.items():
        _untouched(cache, before[s])
    async with app.router.lifespan_context(app):
        waiting = engine_hooks._SUPPLY_WAITER.snapshot()["waiting"]
    assert waiting == [] and manager.calls == [] and report["resumed"] == [] and report["unresumed"] == []
    for s, cache in caches.items():
        _untouched(cache, before[s])


@pytest.mark.asyncio
async def test_create_apps_own_fresh_journal_file_skips_every_running_cache(tmp_path, monkeypatch):
    """(7 through create_app) no run manager handed in: create_app builds SQLiteRunStore(resolve_run_db_path(agents_dir)) - a fresh file under
    <agents_dir>/data whose tables do not exist yet (the same construction as cli.py serve) - and the scan reads it without an exception"""
    monkeypatch.setenv(RESUME_ENV, "false")
    past = _iso105(datetime.now(timezone.utc) - timedelta(minutes=5))
    own_dir, caches = _engine_app(tmp_path, created={"s1": past})
    before = _bytes(caches["s1"])
    assert not (own_dir / "data" / "soulbot_runs.db").exists()
    app = create_app(agents_dir=own_dir, session_service=InMemorySessionService(), dev_ui=False)
    runtime = app.state.soulbot_runtime
    assert isinstance(runtime.run_manager, SessionRunManager) and Path(runtime.run_manager.store.db_path).resolve() == (own_dir / "data" / "soulbot_runs.db").resolve()
    assert runtime.startup_scan_done is True and runtime.startup_scan["journal"] == {"demo_agent": {"status": "ok", "interrupted_sessions": 0}}
    assert [s["reason"] for s in runtime.startup_scan["skipped"]] == ["not_in_session_journal"] and runtime.startup_scan["questions"] == []
    _untouched(caches["s1"], before)
    await runtime.run_manager.store.close()


async def test_the_waiter_schedules_only_journal_interrupted_sessions(tmp_path, monkeypatch, caplog):
    """(10) SupplyWaiter.start(): two caches in an AUTHORIZED wait with an overdue probe; only the one whose session the journal holds as
    interrupted is scheduled; the other is skipped with one WARNING and its lifecycle sha unchanged"""
    from soulbot.supply_wait import SupplyWaiter  # noqa: PLC0415

    monkeypatch.delenv(RESUME_ENV, raising=False)
    engine = _engine(tmp_path, {"1": {"session_id": "s1", "user_id": "u1", "supply": _supply_record()},
                                "2": {"session_id": "s2", "user_id": "u1", "supply": _supply_record()}})
    sha2 = _sha(_cache(engine, "2") / "_host_lifecycle.json")
    runtime = _runtime(engine, journal_manager(APP, "s1"))
    runtime.resume_interrupted = True
    waiter = SupplyWaiter(runtime, _FakeRunManager(), poll_seconds=0.05)
    with caplog.at_level(logging.WARNING, logger=WAIT_LOG):
        await waiter.start()
    try:
        assert [(w["app_name"], w["cache_name"]) for w in waiter.snapshot()["waiting"]] == [(APP, "1")]
        warned = _warnings(caplog, f"cache 2 (session {opaque_runtime_ref('s2')}) is waiting for its supply")
        assert not _warnings(caplog, "cache 2 (session s2)")
        assert len(warned) == 1 and "not a journal-interrupted session" in warned[0].getMessage() and not _warnings(caplog, "cache 1 ")
        assert _sha(_cache(engine, "2") / "_host_lifecycle.json") == sha2
    finally:
        await waiter.shutdown()
    assert _sha(_cache(engine, "2") / "_host_lifecycle.json") == sha2


def test_the_journal_app_name_is_the_one_the_runtime_stamps_on_host_runs(tmp_path, monkeypatch):
    """the journal's session_app is what runtime.session_key writes: ServerRuntime uses cli_name when the CLI set one (cli.py serve), else the
    agent name - the helper asks the store for exactly that name"""
    monkeypatch.setenv(RESUME_ENV, 'true')
    engine = _engine(tmp_path, {"1": {"session_id": "s1", "user_id": "u1"}})
    manager = JournalRunManager()
    seed_interrupted_session(manager.store, app="claude_cli", user="u1", session="s1")   # the run journal of a served app: session_app = CLI_NAME
    runtime = _runtime(engine, manager)
    report = engine_hooks.scan_interrupted_runs_sync(runtime)
    assert report["journal"] == {APP: {"status": "ok", "interrupted_sessions": 0}} and _skipped(report, "1")[0]["reason"] == "not_in_session_journal"
    runtime = _runtime(engine, manager)
    runtime.cli_name = "claude_cli"
    sessions, status, latest = engine_hooks.journal_interrupted_sessions(runtime, APP)
    assert status == "ok" and set(sessions) == {"s1"} and latest["s1"]["session_user"] == "u1"
    report = engine_hooks.scan_interrupted_runs_sync(runtime)
    assert report["journal"] == {APP: {"status": "ok", "interrupted_sessions": 1}} and [i["cache"] for i in report["to_resume"]] == ["1"]


def test_journal_session_matches_and_a_failing_journal_query(tmp_path, monkeypatch, caplog):
    """the membership rule as written: a session id present and interrupted, and the users equal when both are on record; a store whose
    query raises answers no_session_journal (one warning) and the scan writes nothing"""
    sessions = {"s1": {"session_user": "u1", "interrupted": True}, "s2": {"session_user": None, "interrupted": True}}
    assert engine_hooks.journal_session_matches(sessions, "s1", "u1") is True
    assert engine_hooks.journal_session_matches(sessions, "s1", None) is True      # the lifecycle recorded no user: the session decides
    assert engine_hooks.journal_session_matches(sessions, "s2", "u9") is True      # the journal names no user (never in practice): the session decides
    assert engine_hooks.journal_session_matches(sessions, "s1", "u2") is False
    assert engine_hooks.journal_session_matches(sessions, "s3", "u1") is False
    assert engine_hooks.journal_session_matches(sessions, None, "u1") is False
    assert engine_hooks.journal_session_matches(None, "s1", "u1") is False and engine_hooks.journal_session_matches({}, "s1", "u1") is False
    monkeypatch.delenv(RESUME_ENV, raising=False)
    engine = _engine(tmp_path, {"1": {"session_id": "s1", "user_id": "u1"}})
    before = _bytes(_cache(engine, "1"))

    class _BrokenStore:
        def latest_session_runs_sync(self, app_name, *, current_instance_id, stale_before):
            raise RuntimeError("journal unreadable (test)")

    runtime = _runtime(engine, JournalRunManager(_BrokenStore()))
    with caplog.at_level(logging.WARNING, logger=HOOKS_LOG):
        report = engine_hooks.scan_interrupted_runs_sync(runtime)
    assert report["journal"] == {APP: {"status": "no_session_journal", "interrupted_sessions": 0}} and _skipped(report, "1")[0]["reason"] == "no_session_journal"
    assert len(_warnings(caplog, "could not be read")) == 1 and report["to_resume"] == []
    _untouched(_cache(engine, "1"), before)

    # doc 262 A2 fix log R1-2: an answer of the wrong shape (not {session_id: {...}}) is a broken journal too - no_session_journal, one
    # warning, nothing written; never an exception out of the scan
    class _MalformedStore:
        def latest_session_runs_sync(self, app_name, *, current_instance_id, stale_before):
            return {"s1": "RUNNING"}

    caplog.clear()
    runtime = _runtime(engine, JournalRunManager(_MalformedStore()))
    with caplog.at_level(logging.WARNING, logger=HOOKS_LOG):
        report = engine_hooks.scan_interrupted_runs_sync(runtime)
    assert runtime.startup_scan_done is True and report["journal"] == {APP: {"status": "no_session_journal", "interrupted_sessions": 0}}
    assert _skipped(report, "1") == [{"cache": "1", "agent": APP, "session_id": "s1", "reason": "no_session_journal", "journal": None}]
    assert len(_warnings(caplog, "could not be read")) == 1 and report["to_resume"] == [] and report["questions"] == []
    _untouched(_cache(engine, "1"), before)


@pytest.mark.parametrize(("field", "value", "reason"), [
    ("engine_version", "1.0.3", "RUN_ENGINE_VERSION_MISMATCH"),
    ("engine_build_sha256", "f" * 64, "RUN_ENGINE_BUILD_MISMATCH"),
    ("engine_build_sha256", None, "RUN_ENGINE_BUILD_UNBOUND"),
])
@pytest.mark.parametrize("waiting", [False, True])
def test_startup_blocks_foreign_questions_and_waits(tmp_path, monkeypatch, field, value, reason, waiting):
    """A matching journal cannot transfer a pending question or probe to another engine build."""
    monkeypatch.setenv(RESUME_ENV, "true" if waiting else "false")
    life = {"session_id": "s1", "user_id": "u1"}
    if waiting:
        life["supply"] = _supply_record()
    engine = _engine(tmp_path, {"1": life})
    cache = _cache(engine, "1")
    manager = journal_manager(APP, "s1")
    if not waiting:
        prior = _runtime(engine, manager)
        assert len(engine_hooks.scan_interrupted_runs_sync(prior)["to_post"]) == 1
    path = cache / "_index.json"
    index = json.loads(path.read_bytes())
    if value is None:
        index.pop(field)
    else:
        index[field] = value
    _write(path, index)
    before = _bytes(cache)
    runtime = _runtime(engine, manager)
    report = engine_hooks.scan_interrupted_runs_sync(runtime)
    assert _skipped(report, "1") == [{"cache": "1", "reason": reason}]
    assert not any(report[key] for key in ("to_post", "to_resume", "to_wait", "to_notify", "questions"))
    _run(engine_hooks.build_startup_question_poster(runtime))
    assert not runtime.runners[APP].calls
    assert _waiting_after_start(runtime, _FakeRunManager()) == []
    assert _bytes(cache) == before
