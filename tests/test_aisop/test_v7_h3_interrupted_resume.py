"""H3 (04 series doc 130 §4 / 131) and alpha.105 (doc 259): the host half of "an interrupted run is never silently superseded", per switch.

- SOULBOT_RESUME_INTERRUPTED_RUNS explicitly true: engine_hooks.scan_interrupted_runs_sync (inside create_app, before any request is
  served) marks every RUNNING engine run an earlier process left behind and lists the ones with a user id; build_interrupted_runs_resumer
  re-enters them through the run manager with the engine's own recovery prompt (H3 as before, the run context typed engine_recovery); a run
  whose supply wait is pending is handed to SupplyWaiter, a probe that died with the earlier process is booked as one failed probe first.
- =false: the scan opens a restart question per run (prepare_cache.open_restart_question) and re-enters nothing; build_startup_question_poster
  posts the menu references through Runner.post_host_message; a pending supply wait is suspended until the human answers again.
- the [RUN INTERRUPTED - RESUMED] / [RUN CANCELLED] blocks the older agent template rendered are SoulRun's now (docs/05SoulRun 80 C2)
  and tested there.
- 04 series doc 262 A2: the scan handles only the caches whose session this app's session journal holds as interrupted; the fixture runtime
  carries a seeded temp journal (tests/_journal_seed.py), the journal cases themselves are in tests/test_server/test_startup_scan_session_journal.py.
The engine half is tested in the engine's tests/test_alpha60_interrupted_runs.py and tests/test_alpha105_ask_before_resume.py. The scan cases
need the alpha.105 engine (SOULBOT_ENGINE_TEST_DIR; pytest.importorskip("lib.supply_flow"), doc 256 §8.3 skip policy).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests._journal_seed import _owned_journal_lifetime as _owned_journal_lifetime
from tests.helpers.engine_run_fixture import write_recovery_index

ROOT = Path(__file__).resolve().parents[2]
from tests.engine_root import engine_root  # noqa: E402 - docs/05SoulRun 80 C3
ENGINE = engine_root()   # SOULBOT_ENGINE_TEST_DIR, else the installed SoulRun's engine
TOOLS = ENGINE / "python_tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import prepare_cache as prepare  # noqa: E402

from soulbot import engine_hooks  # noqa: E402
from tests._journal_seed import journal_manager  # noqa: E402

CREATED_AT = "2026-09-16T08:28:39.000Z"          # every fixture cache was created by an earlier process (spec §4.3)
# 04 series doc 262 A2: the scan handles a RUNNING cache only when ITS session is journal-interrupted; the fixture's sessions are seeded
# into the runtime's (temp, in-memory) journal by default so every pre-A2 assertion below still describes the handled caches
FIXTURE_SESSIONS = ("s1", "s3", "s5", "s6", "s7", "s8", "s9")
INSTANCE_STARTED_AT = "2026-09-25T00:00:00.000Z"  # this instance started later than that
EARLIER_INSTANCE = "2026-09-16T08:00:00.000Z"     # an instance that started before the caches were created: none of them is its business


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _write(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _restart_menu_reference(cache: Path) -> str:
    public = cache / "_public"
    current = public / "menu.restart-1.txt"
    snapshot = public / f"menu.restart-1.{_sha(current)}.txt"
    assert snapshot.read_bytes() == current.read_bytes()
    return f"\u27e6engine:{cache.name}/{snapshot.name}\u27e7"


def _stop_record(state: str) -> dict:
    """alpha.104 (04 series doc 256 §2.1): a lifecycle stop record as lib/stop_flow.mark_stop writes it"""
    record = {"stop_id": "s-1", "state": state, "requested_at": "2026-09-25T09:59:00.000Z", "requested_by": "host", "phase": "request",
              "host_run_ids": ["run-1"], "error_code": "RUN_CANCELLED", "run_state_at_stop": "RUNNING", "node": "Start", "visit": 1,
              "gate_question_id": None, "gate_delivered_at_stop": None, "gate_presented_at_stop": None, "index_updated_at": "2026-09-25T09:58:58.120Z",
              "restops": 0, "restop_at": None, "reply": None, "replies_history": [], "machine_messages": [], "judge": None, "judge_seq": 0,
              "gate": None, "write_after_stop": None, "recovery_replays": 0, "last_bootstrap": None}
    if state == "HANDOVER":
        record["handover"] = {"started_at": "2026-09-25T10:00:00.000Z", "by": "human"}
    return record


def _supply_record(*, authorized_at: str | None = None, started_at: str | None = None) -> dict:
    """alpha.105 (interface_spec §1.3): an AUTHORIZED supply record written by the switch (mode true) whose first probe is overdue"""
    now = datetime.now(timezone.utc)
    authorized_at = authorized_at or _iso(now - timedelta(minutes=1))
    return {"state": "AUTHORIZED", "resume_mode": True, "since": "2026-09-16T08:27:21.000Z", "error_code": "ACP_PROMPT_INTERRUPTED",
            "kind": "session_limit", "text": "session limit; resets 2:50pm (America/New_York)", "reset_text": "2:50pm (America/New_York)",
            "reset_at": "2026-09-16T18:50:00.000Z", "attempts": 3, "progress_mark": {"completed": 0, "node": "Start", "visit": 1},
            "invocation_ids": ["inv"], "question_id": None, "stop_id": None, "opened_at": None, "authorized_at": authorized_at,
            "authorized_by": "switch", "authorizations": [{"at": authorized_at, "by": "switch", "question_id": None, "answer_text": None, "resume_at": "2026-09-16T18:50:00.000Z"}],
            "probe": {"attempts": 0, "next_at": _iso(now - timedelta(seconds=30)), "started_at": started_at, "last_error_code": None, "last_failed_at": None},
            "pending_notes": [], "resumed_at": None, "ended_at": None, "expired_at": None, "human_stop_ids": [], "restart_question_id": None}


def _engine_with_caches(tmp_path: Path, *, with_stopped: bool = False) -> Path:
    """A fake engine dir whose cache root holds: 1 RUNNING with a user id, 2 COMPLETED, 3 RUNNING without a user id, 4 heartbeat,
    7 RUNNING/u1 in an AUTHORIZED supply wait (the switch's, probe overdue), 8 like 7 with a probe still in flight when the earlier process
    died (probe.started_at set), 9 like 8 but authorized past the wait cap (alpha.105, spec §4.3); with_stopped (alpha.104, doc 256 H1) adds
    5 RUNNING/u1 stopped by the human (OPEN) and 6 RUNNING/u1 in a half-made handover. Every lifecycle carries created_at (before this instance)."""
    engine = tmp_path / "soulrun_aiap"
    root = engine / ".execution_cache"
    caches = [
        ("1", "RUNNING", {"channel": "web", "engine_run": True, "session_id": "s1", "user_id": "u1"}),
        ("2", "COMPLETED", {"channel": "web", "engine_run": True, "session_id": "s2", "user_id": "u1"}),
        ("3", "RUNNING", {"channel": "web", "engine_run": True, "session_id": "s3"}),
        ("4", "RUNNING", {"channel": "heartbeat", "engine_run": False, "session_id": "s4"}),
        ("7", "RUNNING", {"channel": "web", "engine_run": True, "session_id": "s7", "user_id": "u1", "supply": _supply_record()}),
        ("8", "RUNNING", {"channel": "web", "engine_run": True, "session_id": "s8", "user_id": "u1", "supply": _supply_record(started_at="2026-09-25T09:59:30.000Z")}),
        ("9", "RUNNING", {"channel": "web", "engine_run": True, "session_id": "s9", "user_id": "u1",
                          "supply": _supply_record(authorized_at="2026-09-16T08:00:00.000Z", started_at="2026-09-16T08:10:00.000Z")}),
    ]
    if with_stopped:
        caches += [
            ("5", "RUNNING", {"channel": "web", "engine_run": True, "session_id": "s5", "user_id": "u1", "stop": _stop_record("OPEN")}),
            ("6", "RUNNING", {"channel": "web", "engine_run": True, "session_id": "s6", "user_id": "u1", "stop": _stop_record("HANDOVER")}),
        ]
    for name, state, life in caches:
        write_recovery_index(root / name, session=life["session_id"], state=state,
                             started_at="2026-09-16T08:28:39.171Z", updated_at="2026-09-16T08:28:39.187Z")
        _write(root / name / "_host_lifecycle.json", {**life, "created_at": CREATED_AT})
        (root / name / "_public").mkdir(exist_ok=True)
    return engine


class _FakeRunner:
    """the runner's alpha.105 post_host_message (spec §2.3 d), recorded; raises for the sessions in fail_for"""

    def __init__(self, fail_for: set[str] = frozenset()) -> None:
        self.calls: list[dict] = []
        self.fail_for = set(fail_for)

    async def post_host_message(self, *, user_id, session_id, text, kind="engine"):
        if session_id in self.fail_for:
            raise RuntimeError("post failed (test)")
        self.calls.append({"user_id": user_id, "session_id": session_id, "text": text, "kind": kind})
        return SimpleNamespace(id=f"event-{len(self.calls)}",author="agentx", invocation_id=f"host-{kind}-{len(self.calls)}")


_FROM_ENGINES = object()   # agents_dir derived from the registry: the parent of the first engine dir (<tmp>), as create_app's would be
_SEEDED = object()         # doc 262 A2: a journal in which every fixture session is interrupted (the default); None = a runtime without a run manager


class _FakeRuntime:
    def __init__(self, instance_started_at_iso: str = INSTANCE_STARTED_AT, runner: _FakeRunner | None = None,
                 engine_dirs: dict[str, Path] | None = None, agents_dir=_FROM_ENGINES, run_manager=_SEEDED) -> None:
        self.runners = {"agentx": runner or _FakeRunner()}
        self.instance_started_at_iso = instance_started_at_iso
        self.startup_scan_done = False
        self.startup_scan: dict = {}
        self.resume_interrupted = None
        # doc 262 A2: what journal_interrupted_sessions reads - store / instance_id / stale_seconds of this app's run manager
        self.run_manager = journal_manager("agentx", *FIXTURE_SESSIONS) if run_manager is _SEEDED else run_manager
        if engine_dirs is not None:   # 04 series doc 262 A: the app's own registry; None = an older caller without one (nothing is scanned)
            self.engine_dirs = dict(engine_dirs)
            # doc 262 C as written: an engine is owned only under a known agents_dir; None here = the unverifiable case (skipped)
            self.agents_dir = next(iter(Path(p).parent for p in engine_dirs.values()), None) if agents_dir is _FROM_ENGINES else agents_dir

    def get_runner(self, app_name):
        return self.runners[app_name]

    def session_key(self, app_name, user_id, session_id):
        return (app_name, user_id, session_id)


class _FakeRunManager:
    def __init__(self, fail_for: set[str] = frozenset()) -> None:
        self.calls: list[dict] = []
        self.fail_for = set(fail_for)

    async def start_run(self, *, runner, key, message, source_channel, run_config):
        if key[2] in self.fail_for:
            raise RuntimeError("active run")
        self.calls.append({"runner": runner, "key": key, "message": message, "source_channel": source_channel, "context": dict(run_config.context)})
        return SimpleNamespace(run_id=f"run-{len(self.calls)}")

    async def get_active_run(self, key):   # alpha.105: the waiter asks before it probes
        return None

    async def get_run(self, run_id, *, key):
        return None


def _run(handler) -> None:
    asyncio.run(handler())


def _life(engine: Path, name: str) -> dict:
    return prepare._read_lifecycle(engine / ".execution_cache" / name)


def _index_sha(engine: Path, name: str) -> str:
    return _sha(engine / ".execution_cache" / name / "_index.json")


def _waiting_after_start(runtime, manager) -> list[str]:
    """SupplyWaiter.start() over the runtime's engines: the cache names it scheduled (snapshot before any task runs; then cancelled)"""
    from soulbot.supply_wait import SupplyWaiter  # noqa: PLC0415 - absent on a host before alpha.105

    async def run() -> list[str]:
        waiter = SupplyWaiter(runtime, manager, poll_seconds=0.05)
        await waiter.start()
        names = [w["cache_name"] for w in waiter.snapshot()["waiting"]]
        await waiter.shutdown()
        return names

    return asyncio.run(run())


def _unowned_cache_digest(cache):
    return {str(path.relative_to(cache)): _sha(path) for path in cache.rglob('*') if path.is_file()}


def test_startup_marks_every_interrupted_run_and_re_enters_the_ones_with_a_user(tmp_path, monkeypatch):
    """Explicit mode true: the sync scan marks and lists; the resumer re-enters cache 1 (H3 as before, typed engine_recovery); the runs
    in a supply wait (7, 8) go to the waiter, the one past the cap (9) is only marked and its notice is queued for the poster."""
    pytest.importorskip("lib.supply_flow")
    monkeypatch.setenv(prepare.RESUME_INTERRUPTED_ENV, 'true')
    monkeypatch.setenv("SOULBOT_SUPPLY_WAIT_MAX_SECONDS", "120")
    engine = _engine_with_caches(tmp_path)
    root = engine / ".execution_cache"
    unowned_before = _unowned_cache_digest(root / "3")
    before = {name: _index_sha(engine, name) for name in ("1", "2", "3", "4", "7", "8", "9")}
    life7_before = _life(engine, "7")
    # 04 series doc 262 A: the scan reads the runtime's own registry; the process registry (reference expansion) is never scanned - here it
    # names a directory that does not exist, which the report lists as foreign and nothing opens
    monkeypatch.setattr(engine_hooks, "_ENGINE_DIRS", {"agentx": tmp_path / "elsewhere" / "soulrun_aiap"})
    runtime, manager = _FakeRuntime(engine_dirs={"agentx": engine}), _FakeRunManager()
    scan_time = time.time()
    report = engine_hooks.scan_interrupted_runs_sync(runtime)
    assert runtime.startup_scan_done is True and runtime.startup_scan is report and manager.calls == []   # the sync part never starts a run
    assert report["mode"] == "auto" and runtime.resume_interrupted is True and report["at"] == INSTANCE_STARTED_AT
    assert report["engines"] == ["agentx"] and {"cache": None, "agent": "agentx", "reason": "foreign_engine_dir"} in report["skipped"]
    assert report["journal"] == {"agentx": {"status": "ok", "interrupted_sessions": len(FIXTURE_SESSIONS)}}   # doc 262 A2: every fixture session is journal-interrupted
    assert not [s for s in report["skipped"] if s.get("reason") in ("not_in_session_journal", "no_session_journal")]
    _run(engine_hooks.build_interrupted_runs_resumer(runtime, manager))
    assert len(manager.calls) == 1
    call = manager.calls[0]
    assert call["key"] == ("agentx", "u1", "s1") and call["runner"] is runtime.runners["agentx"] and call["source_channel"] == "engine_recovery"
    assert call["message"].startswith("[EXECUTE ENGINE RECOVERY]") and f"cache_dir: {root / '1'}" in call["message"]
    assert "HOST_RESTART" in call["message"] and call["context"] == {"channel": "web", "user_id": "u1", "type": "engine_recovery"}
    assert prepare.recovery_reentry_dir(call["message"], prepare.cache_root(engine)) == (root / "1").resolve()
    for name in ("1",):   # Only a proved owner can be marked or re-entered.
        life = _life(engine, name)
        assert life["interrupted_at"] and life["interrupted_reason"] == "host restart" and life.get("stop") is None
    assert _unowned_cache_digest(root / "3") == unowned_before
    assert "interrupted_at" not in _life(engine, "2")   # terminal
    assert "interrupted_at" not in _life(engine, "4")   # heartbeat
    assert report["resumed"][0]["cache"] == "1" and report["resumed"][0]["session_id"] == "s1" and report["to_resume"] == [] and report["unresumed"] == []
    assert {"cache": "3", "reason": "unproved_engine_user"} in report["skipped"] and {"cache": "9", "reason": "supply wait expired"} in report["skipped"]
    assert report["questions"] == [] and report["to_post"] == []
    # cache 7: not re-entered, untouched apart from the mark, handed to the waiter
    assert all(c["key"][2] != "s7" for c in manager.calls)
    life7 = _life(engine, "7")
    assert life7["interrupted_at"] and {k: v for k, v in life7.items() if k not in ("interrupted_at", "interrupted_reason")} == life7_before
    waits = {w["cache"]: w for w in report["to_wait"]}
    assert waits["7"]["next_probe_at"] == life7_before["supply"]["probe"]["next_at"] and waits["7"]["authorized_by"] == "switch" and waits["7"]["session_id"] == "s7"
    # cache 8: the probe that died with the earlier process is booked as one failed probe, then handed to the waiter with the new next_at
    assert all(c["key"][2] != "s8" for c in manager.calls)
    probe8 = _life(engine, "8")["supply"]["probe"]
    assert probe8["started_at"] is None and probe8["attempts"] == 1 and probe8["last_error_code"] == "HOST_RESTART" and probe8["last_failed_at"]
    next8 = datetime.fromisoformat(probe8["next_at"].replace("Z", "+00:00")).timestamp()
    assert 280 <= next8 - scan_time <= 320   # ~ scan time + 300 s: the switch's own first probe (+2 min) consumed the first backoff, the next is 5 min (§0.3, as S-21)
    assert waits["8"]["next_probe_at"] == probe8["next_at"] and set(waits) == {"7", "8"}
    # cache 9: the stale probe reached the cap - WAIT_EXPIRED, only marked, its notice queued for the poster
    assert all(c["key"][2] != "s9" for c in manager.calls)
    assert _life(engine, "9")["supply"]["state"] == "WAIT_EXPIRED" and _life(engine, "9")["supply"]["probe"]["next_at"] is None
    assert [n["cache"] for n in report["to_notify"]] == ["9"] and "不再自动探测" in report["to_notify"][0]["text"]
    _run(engine_hooks.build_startup_question_poster(runtime))
    runner = runtime.runners["agentx"]
    assert len(runner.calls) == 1 and runner.calls[0]["kind"] == "engine" and runner.calls[0]["user_id"] == "u1"
    assert runner.calls[0]["session_id"] == "s9" and "不再自动探测" in runner.calls[0]["text"] and report["notified"][0]["cache"] == "9"
    assert report["to_notify"] == [] and manager.calls[-1]["key"] == ("agentx", "u1", "s1")   # the poster starts no run
    for name in before:   # marking never changes a run; the scan holds no engine lock
        assert _index_sha(engine, name) == before[name] and json.loads((root / name / "_index.json").read_text(encoding="utf-8"))["run_state"] in ("RUNNING", "COMPLETED")
    # the waiter over the same engine schedules exactly the runs the scan handed over
    assert _waiting_after_start(runtime, _FakeRunManager()) == ["7", "8"]
    # the created-at guard: an instance started before the caches were created has nothing to re-enter
    earlier = _FakeRuntime(instance_started_at_iso=EARLIER_INSTANCE, engine_dirs={"agentx": engine})
    assert prepare.interrupted_runs(engine, created_before=EARLIER_INSTANCE) == []
    report2 = engine_hooks.scan_interrupted_runs_sync(earlier)
    assert report2["to_resume"] == [] and report2["to_wait"] == [] and report2["questions"] == [] and earlier.startup_scan_done is True
    _run(engine_hooks.build_interrupted_runs_resumer(earlier, manager))
    assert len(manager.calls) == 1


def test_startup_with_the_switch_off_asks_and_never_re_enters(tmp_path, monkeypatch):
    """mode false: the scan opens a restart question per run inside create_app (nothing re-entered), the poster delivers the menus at
    startup, a pending supply wait is suspended until the human re-authorizes (spec §0.3, §1.7 step 5)."""
    pytest.importorskip("lib.supply_flow")
    monkeypatch.setenv(prepare.RESUME_INTERRUPTED_ENV, "false")
    engine = _engine_with_caches(tmp_path)
    root = engine / ".execution_cache"
    unowned_before = _unowned_cache_digest(root / "3")
    before = {name: _index_sha(engine, name) for name in ("1", "2", "3", "4", "7", "8", "9")}
    untouched = {name: _sha(root / name / "_host_lifecycle.json") for name in ("2", "4")}
    runtime, manager = _FakeRuntime(engine_dirs={"agentx": engine}), _FakeRunManager()
    report = engine_hooks.scan_interrupted_runs_sync(runtime)
    assert runtime.startup_scan_done is True and report["mode"] == "ask" and runtime.resume_interrupted is False
    assert report["to_resume"] == [] and report["to_wait"] == [] and manager.calls == []
    assert sorted(q["cache"] for q in report["questions"]) == ["1", "7", "8", "9"] and sorted(p["cache"] for p in report["to_post"]) == ["1", "7", "8", "9"]
    assert {q["cache"]: q["supply_suspended"] for q in report["questions"]} == {"1": False, "7": True, "8": True, "9": True}
    _run(engine_hooks.build_startup_question_poster(runtime))
    _run(engine_hooks.build_interrupted_runs_resumer(runtime, manager))
    assert manager.calls == []   # nothing re-entered
    life1 = _life(engine, "1")
    assert life1["interrupted_at"] and life1["interrupted_reason"] == "host restart"
    assert life1["stop"]["requested_by"] == "restart" and life1["stop"]["state"] == "GATED" and life1["stop"]["gate"]["question_id"] == "restart-1"
    assert life1["stop"]["gate"]["source"] == "restart_doubt" and life1["stop"]["gate"]["delivered_at"]
    runner = runtime.runners["agentx"]
    posts = {c["session_id"]: c for c in runner.calls}
    assert posts["s1"] == {"user_id": "u1", "session_id": "s1",
                           "text": _restart_menu_reference(root / "1"), "kind": "engine"}
    assert (root / "1" / "_public" / "menu.restart-1.txt").is_file() and [p["cache"] for p in report["posted"] if p["cache"] == "1"] == ["1"]
    # Unknown ownership does not authorize any native write or new question.
    assert _unowned_cache_digest(root / "3") == unowned_before and "s3" not in posts
    assert {"cache": "3", "reason": "unproved_engine_user"} in report["skipped"]
    assert report["unposted"] == []
    # cache 7: asked too, its wait suspended (the switch's authorization was for "the supply returns", not for "the host restarted")
    life7 = _life(engine, "7")
    assert life7["stop"]["gate"]["question_id"] == "restart-1" and life7["supply"]["state"] == "AUTHORIZED"
    assert life7["supply"]["probe"]["next_at"] is None and life7["supply"]["restart_question_id"] == "restart-1" and life7["supply"]["authorized_by"] == "switch"
    assert "按设置在自动等待" in life7["stop"]["gate"]["explanation"] and posts["s7"]["text"] == _restart_menu_reference(root / "7")
    assert _waiting_after_start(runtime, _FakeRunManager()) == []   # start() returns before any listing in mode false
    # cache 8: the stale probe is cleared by the suspension without counting
    life8 = _life(engine, "8")
    assert life8["stop"]["gate"]["question_id"] == "restart-1" and life8["supply"]["probe"]["started_at"] is None
    assert life8["supply"]["probe"]["attempts"] == 0 and life8["supply"]["probe"]["next_at"] is None and life8["supply"]["restart_question_id"] == "restart-1"
    assert life8["supply"]["state"] == "AUTHORIZED" and _life(engine, "9")["supply"]["state"] == "AUTHORIZED"   # the cap is not applied in mode false
    for name, sha in untouched.items():   # terminal and heartbeat caches: untouched
        assert _sha(root / name / "_host_lifecycle.json") == sha and "interrupted_at" not in _life(engine, name)
    for name in before:   # no engine-lock write
        assert _index_sha(engine, name) == before[name]
    assert report["to_post"] == [] and sorted(p["cache"] for p in report["posted"]) == ["1", "7", "8", "9"] and report["to_notify"] == []
    # an instance that started before the caches were created asks nothing
    earlier = _FakeRuntime(instance_started_at_iso=EARLIER_INSTANCE, engine_dirs={"agentx": engine})
    report2 = engine_hooks.scan_interrupted_runs_sync(earlier)
    assert report2["questions"] == [] and report2["to_post"] == [] and report2["mode"] == "ask"
    # a second scan of this instance finds the questions open and re-posts nothing already delivered
    report3 = engine_hooks.scan_interrupted_runs_sync(_FakeRuntime(engine_dirs={"agentx": engine}))
    assert report3["questions"] == [] and report3["to_post"] == []
    assert _unowned_cache_digest(root / "3") == unowned_before


def test_startup_never_raises_when_the_run_manager_refuses(tmp_path, monkeypatch):
    pytest.importorskip("lib.supply_flow")
    monkeypatch.setenv(prepare.RESUME_INTERRUPTED_ENV, 'true')
    monkeypatch.setenv("SOULBOT_SUPPLY_WAIT_MAX_SECONDS", "120")
    engine = _engine_with_caches(tmp_path)
    runtime, manager = _FakeRuntime(engine_dirs={"agentx": engine, "ghost": tmp_path / "no-such-engine"}), _FakeRunManager(fail_for={"s1"})
    engine_hooks.scan_interrupted_runs_sync(runtime)   # an absent engine is logged, not raised
    _run(engine_hooks.build_interrupted_runs_resumer(runtime, manager))   # a refused run is logged, not raised
    assert manager.calls == [] and runtime.startup_scan_done is True
    assert runtime.startup_scan["unresumed"] == [{"cache": "1", "reason": "start_run failed"}] and runtime.startup_scan["resumed"] == []
    assert _life(engine, "1")["interrupted_at"]


def test_startup_never_raises_when_the_post_fails(tmp_path, monkeypatch):
    """mode false twin: a post that fails is logged; the question stays open on file for the human's first message"""
    pytest.importorskip("lib.supply_flow")
    monkeypatch.setenv(prepare.RESUME_INTERRUPTED_ENV, "false")
    engine = _engine_with_caches(tmp_path)
    runtime = _FakeRuntime(runner=_FakeRunner(fail_for={"s1"}), engine_dirs={"agentx": engine, "ghost": tmp_path / "no-such-engine"})
    engine_hooks.scan_interrupted_runs_sync(runtime)
    _run(engine_hooks.build_startup_question_poster(runtime))
    assert runtime.startup_scan_done is True
    assert {"cache": "1", "reason": "post failed"} in runtime.startup_scan["unposted"]
    life1 = _life(engine, "1")
    assert life1["stop"]["state"] == "GATED" and life1["stop"]["gate"]["question_id"] == "restart-1" and life1["stop"]["gate"]["delivered_at"] is None
    assert "s1" not in {c["session_id"] for c in runtime.runners["agentx"].calls}
    assert sorted(p["cache"] for p in runtime.startup_scan["posted"]) == ["7", "8", "9"]


def test_startup_skips_a_stopped_run_and_a_half_handover(tmp_path, monkeypatch):
    """alpha.104 (04 series doc 256 H1): a run the human stopped waits for the human's next message - the startup scan neither marks it
    interrupted nor re-enters it; a handover the process died in is healed by the scan (no new cache -> back to OPEN) and stays stopped.
    Cache 1 is still re-entered as before (mode true). Needs the alpha.105 engine's interrupted_runs (SOULBOT_ENGINE_TEST_DIR)."""
    pytest.importorskip("lib.supply_flow")
    monkeypatch.setenv(prepare.RESUME_INTERRUPTED_ENV, 'true')
    monkeypatch.setenv("SOULBOT_SUPPLY_WAIT_MAX_SECONDS", "120")
    engine = _engine_with_caches(tmp_path, with_stopped=True)
    root = engine / ".execution_cache"
    unowned_before = _unowned_cache_digest(root / "3")
    runtime, manager = _FakeRuntime(engine_dirs={"agentx": engine}), _FakeRunManager()
    engine_hooks.scan_interrupted_runs_sync(runtime)
    _run(engine_hooks.build_interrupted_runs_resumer(runtime, manager))
    assert [call["key"] for call in manager.calls] == [("agentx", "u1", "s1")]
    for name in ("5", "6"):
        life = prepare._read_lifecycle(root / name)
        assert "interrupted_at" not in life and life["stop"]["stop_id"] == "s-1" and life["stop"]["state"] == "OPEN"
        assert json.loads((root / name / "_index.json").read_text(encoding="utf-8"))["run_state"] == "RUNNING"
    assert prepare._read_lifecycle(root / "6")["stop"]["handover"] is None   # healed: no later cache carries superseded_from
    assert prepare._read_lifecycle(root / "1")["interrupted_at"]
    assert _unowned_cache_digest(root / "3") == unowned_before
    rows = {row["cache_name"]: row for row in prepare.interrupted_runs(engine)}
    assert {name: rows[name]["stopped"] for name in ("1", "3", "5", "6")} == {"1": False, "3": False, "5": True, "6": True}
    assert rows["5"]["question_open"] is False and rows["6"]["question_open"] is False and rows["5"]["question"] is None
    assert rows["7"]["supply_waiting"] is True and rows["7"]["stopped"] is False


def test_startup_with_the_switch_off_skips_a_stopped_run_and_a_half_handover(tmp_path, monkeypatch):
    """mode false twin: the human's own Stop already fences 5 and 6 - neither a question nor a post for them (spec §0.3); cache 1 is asked"""
    pytest.importorskip("lib.supply_flow")
    monkeypatch.setenv(prepare.RESUME_INTERRUPTED_ENV, "false")
    engine = _engine_with_caches(tmp_path, with_stopped=True)
    root = engine / ".execution_cache"
    runtime, manager = _FakeRuntime(engine_dirs={"agentx": engine}), _FakeRunManager()
    report = engine_hooks.scan_interrupted_runs_sync(runtime)
    _run(engine_hooks.build_startup_question_poster(runtime))
    _run(engine_hooks.build_interrupted_runs_resumer(runtime, manager))
    assert manager.calls == []
    life1 = _life(engine, "1")
    assert life1["stop"]["gate"]["question_id"] == "restart-1" and life1["stop"]["gate"]["delivered_at"]
    posts = {c["session_id"]: c["text"] for c in runtime.runners["agentx"].calls}
    assert posts["s1"] == _restart_menu_reference(root / "1") and "s5" not in posts and "s6" not in posts
    for name in ("5", "6"):
        life = prepare._read_lifecycle(root / name)
        assert life["stop"]["requested_by"] == "host" and life["stop"]["state"] == "OPEN" and life["stop"]["gate"] is None and "interrupted_at" not in life
        assert name not in {q["cache"] for q in report["questions"]} and name not in {p["cache"] for p in report["posted"]}
        assert all(s["reason"] == "ALREADY_OPEN" for s in report["skipped"] if s["cache"] == name)
    assert prepare._read_lifecycle(root / "6")["stop"]["handover"] is None


def test_startup_scan_without_an_engine_still_sets_the_flag(tmp_path, monkeypatch):
    """an app without an engine (create_app(agents={...}) in the server tests): the loop body never runs, the flag is still set"""
    runtime = _FakeRuntime(engine_dirs={})
    report = engine_hooks.scan_interrupted_runs_sync(runtime)
    assert runtime.startup_scan_done is True and report["mode"] is None and runtime.resume_interrupted is None
    assert report["to_resume"] == [] and report["to_post"] == [] and report["to_wait"] == [] and report["questions"] == []
    assert report["engines"] == [] and report["skipped"] == []
    _run(engine_hooks.build_startup_question_poster(runtime))
    _run(engine_hooks.build_interrupted_runs_resumer(runtime, _FakeRunManager()))


def test_startup_scan_reads_only_the_runtimes_own_registry(tmp_path, monkeypatch, caplog):
    """04 series doc 262 A + C (the alpha.105 incident, doc 261): a runtime without engine_dirs (an older caller) scans nothing and the report
    says so, whatever the process registry names; an engine outside runtime.agents_dir is skipped with a warning and never opened; the
    poster and the resumer act on no item of an engine the runtime does not own."""
    pytest.importorskip("lib.supply_flow")
    monkeypatch.setenv(prepare.RESUME_INTERRUPTED_ENV, 'true')
    monkeypatch.setenv("SOULBOT_SUPPLY_WAIT_MAX_SECONDS", "120")
    engine = _engine_with_caches(tmp_path)
    root = engine / ".execution_cache"
    before = {name: _sha(root / name / "_host_lifecycle.json") for name in ("1", "3", "7")}
    monkeypatch.setattr(engine_hooks, "_ENGINE_DIRS", {"agentx": engine})   # the process registry names it; the runtime does not
    bare = _FakeRuntime()   # no engine_dirs at all
    report = engine_hooks.scan_interrupted_runs_sync(bare)
    assert bare.startup_scan_done is True and report["mode"] is None and report["engines"] == [] and report["to_resume"] == []
    assert {"cache": None, "agent": None, "reason": "no_engine_registry"} in report["skipped"]
    assert {"cache": None, "agent": "agentx", "reason": "foreign_engine_dir"} in report["skipped"]
    assert {name: _sha(root / name / "_host_lifecycle.json") for name in before} == before   # nothing marked
    # C: the runtime knows its agents directory and the engine is not under it
    foreign = _FakeRuntime(engine_dirs={"agentx": engine})
    foreign.agents_dir = tmp_path / "another_app"
    with caplog.at_level(logging.WARNING, logger="soulbot.engine_hooks"):
        report = engine_hooks.scan_interrupted_runs_sync(foreign)
    assert report["engines"] == [] and report["to_resume"] == [] and report["skipped"] == [{"cache": None, "agent": "agentx", "reason": "foreign_engine_dir"}]
    assert any("not under this app's agents directory" in record.getMessage() for record in caplog.records)
    assert {name: _sha(root / name / "_host_lifecycle.json") for name in before} == before
    assert _waiting_after_start(foreign, _FakeRunManager()) == []   # the waiter applies the same guard
    # C as doc 262 writes it (review finding 4): a runtime that names the engine but carries no agents_dir cannot be checked - skipped, warned
    caplog.clear()
    unverifiable = _FakeRuntime(engine_dirs={"agentx": engine}, agents_dir=None)
    with caplog.at_level(logging.WARNING, logger="soulbot.engine_hooks"):
        report = engine_hooks.scan_interrupted_runs_sync(unverifiable)
    assert report["engines"] == [] and report["to_resume"] == [] and report["skipped"] == [{"cache": None, "agent": "agentx", "reason": "foreign_engine_dir"}]
    assert any("carries no agents directory" in record.getMessage() for record in caplog.records)
    assert {name: _sha(root / name / "_host_lifecycle.json") for name in before} == before
    assert _waiting_after_start(unverifiable, _FakeRunManager()) == []
    # the engine under the agents directory it belongs to: scanned as before
    own = _FakeRuntime(engine_dirs={"agentx": engine})
    own.agents_dir = tmp_path
    report = engine_hooks.scan_interrupted_runs_sync(own)
    assert report["engines"] == ["agentx"] and [i["cache"] for i in report["to_resume"]] == ["1"] and report["skipped"] == [{"cache": "3", "reason": "unproved_engine_user"}, {"cache": "9", "reason": "supply wait expired"}]
    # the poster and the resumer never act on an item of an engine the runtime does not own (a hand-edited report)
    manager = _FakeRunManager()
    own.engine_dirs = {}
    _run(engine_hooks.build_startup_question_poster(own))
    _run(engine_hooks.build_interrupted_runs_resumer(own, manager))
    assert manager.calls == [] and own.runners["agentx"].calls == []
    assert report["unresumed"] == [{"cache": "1", "reason": "foreign_engine_dir"}] and report["unposted"] == [{"cache": "9", "reason": "foreign_engine_dir"}]


# docs/05SoulRun 80 C2: the agent template is a SoulRun entry, the same file as the example agent's. The blocks the older
# template rendered itself ([RUN INTERRUPTED - RESUMED], [RUN CANCELLED] and [RUN INTERRUPTED - CONFIRM]) are SoulRun's now, tested in SoulRun case by case against the
# samples recorded from that template (SoulRun tests/test_text.py, tests/soulbot_samples.json). What the entry still decides
# itself is tested here, with its soulrun call recorded (tests/thin_entry.py).
