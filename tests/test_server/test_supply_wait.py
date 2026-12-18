"""alpha.105 (04 series doc 259; interface_spec §2.6): SupplyWaiter owns the probe schedule of every run whose lifecycle says
supply.state == AUTHORIZED and probe.next_at is set - whoever authorized it (the switch or the human). The schedule is derived from the
lifecycle, never from memory: start() scans the engines (created_before = the instance start), the loop re-reads before every decision, a
probe is a host run with the engine's own recovery prompt (source_channel supply_probe), and the waiter writes the lifecycle through exactly one
function, supply_flow.note_probe_end - after each probe run (the third outcome) and for a stale probe at step 1 (HOST_RESTART).
04 series doc 262 A2: start() schedules only the waits of sessions THIS app's session journal holds as interrupted; the fixture seeds every
cache's session into a temp in-memory journal (tests/_journal_seed.py); the journal cases are in test_startup_scan_session_journal.py.

Needs the alpha.105 engine's lib/supply_flow (SOULBOT_ENGINE_TEST_DIR; doc 256 §8.3 skip policy)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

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
from lib.run_store import read_text  # noqa: E402

from soulbot import engine_hooks  # noqa: E402
from soulbot import supply_wait  # noqa: E402
from soulbot.runs import RunStatus  # noqa: E402
from tests._journal_seed import JournalRunManager, seed_interrupted_sessions  # noqa: E402

supply_flow = pytest.importorskip("lib.supply_flow")
SupplyWaiter = pytest.importorskip("soulbot.supply_wait").SupplyWaiter

CREATED_AT = "2026-09-16T08:28:39.000Z"
STOP_OPEN = {"stop_id": "s-1", "state": "OPEN", "requested_at": "2026-09-25T09:59:00.000Z", "requested_by": "host", "phase": "request", "host_run_ids": ["run-1"],
             "error_code": "RUN_CANCELLED", "run_state_at_stop": "RUNNING", "node": "Start", "visit": 1, "gate_question_id": None, "gate_delivered_at_stop": None,
             "gate_presented_at_stop": None, "index_updated_at": "2026-09-25T09:58:58.120Z", "restops": 0, "restop_at": None, "reply": None, "replies_history": [],
             "machine_messages": [], "judge": None, "judge_seq": 0, "gate": None, "write_after_stop": None, "recovery_replays": 0, "last_bootstrap": None}


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _supply(*, state="AUTHORIZED", authorized_by="switch", next_at="past", started_at=None, authorized_at=None) -> dict:
    next_value = None if next_at is None else (_iso(_now() - timedelta(seconds=30)) if next_at == "past" else next_at)
    authorized_at = authorized_at or _iso(_now() - timedelta(minutes=1))
    return {"state": state, "resume_mode": authorized_by == "switch", "since": "2026-09-16T08:27:21.000Z", "error_code": "ACP_PROMPT_INTERRUPTED",
            "kind": "session_limit", "text": "session limit; resets 2:50pm (America/New_York)", "reset_text": None, "reset_at": None, "attempts": 3,
            "progress_mark": {"completed": 0, "node": "Start", "visit": 1}, "invocation_ids": ["inv"], "question_id": None if authorized_by == "switch" else "supply-1",
            "stop_id": None if authorized_by == "switch" else "s-1", "opened_at": None, "authorized_at": authorized_at, "authorized_by": authorized_by,
            "authorizations": [{"at": authorized_at, "by": authorized_by, "question_id": None, "answer_text": None, "resume_at": None}],
            "probe": {"attempts": 0, "next_at": next_value, "started_at": started_at, "last_error_code": None, "last_failed_at": None},
            "pending_notes": [], "resumed_at": None, "ended_at": None, "expired_at": None, "human_stop_ids": [], "restart_question_id": None}


def _engine(tmp_path: Path, caches: dict[str, dict]) -> Path:
    """a fake engine dir: {name: lifecycle} RUNNING caches at Start (visit 1), each with a session and (unless the lifecycle says otherwise) a user id"""
    engine = tmp_path / "soulrun_aiap"
    for name, life in caches.items():
        cache = engine / ".execution_cache" / name
        write_recovery_index(cache, session=life.get("session_id", f"s{name}"),
                             started_at="2026-09-16T08:28:39.171Z", updated_at="2026-09-16T08:28:39.187Z",
                             state=life.pop("_run_state", "RUNNING"))
        (cache / "_host_lifecycle.json").write_text(json.dumps({"channel": "web", "engine_run": True, "session_id": f"s{name}", "created_at": CREATED_AT, "user_id": "u1", **life},
                                                               ensure_ascii=False), encoding="utf-8")
    return engine


def _life(engine: Path, name: str = "1") -> dict:
    return json.loads(read_text(engine / ".execution_cache" / name / "_host_lifecycle.json"))


def _write_life(engine: Path, name: str, life: dict) -> None:
    (engine / ".execution_cache" / name / "_host_lifecycle.json").write_text(json.dumps(life, ensure_ascii=False), encoding="utf-8")


def _sha(engine: Path, name: str = "1") -> str:
    return hashlib.sha256((engine / ".execution_cache" / name / "_host_lifecycle.json").read_bytes()).hexdigest()


class _FakeRunner:
    def __init__(self) -> None:
        self.posts: list[dict] = []

    async def post_host_message(self, *, user_id, session_id, text, kind="engine"):
        self.posts.append({"user_id": user_id, "session_id": session_id, "text": text, "kind": kind})
        return SimpleNamespace(invocation_id=f"host-{kind}-{len(self.posts)}")


class _FakeRuntime:
    def __init__(self, *, resume_interrupted=True, instance_started_at_iso: str | None = None, engine_dirs: dict[str, Path] | None = None,
                 journal: tuple[str, ...] | None = ()) -> None:
        self.runner = _FakeRunner()
        self.runners = {"agentx": self.runner}
        self.resume_interrupted = resume_interrupted
        self.instance_started_at_iso = instance_started_at_iso or _iso(_now())
        self.startup_scan_done = True
        self.startup_scan: dict = {}
        # 04 series doc 262 A2: start() takes over only the waits of sessions THIS app's session journal holds as interrupted - a temp
        # in-memory journal seeded with `journal` (the fixture seeds every cache's session); None = a runtime without a run manager
        self.run_manager = None if journal is None else JournalRunManager()
        if journal:
            seed_interrupted_sessions(self.run_manager.store, "agentx", *journal)
        if engine_dirs is not None:   # 04 series doc 262 A: the app's own registry, the only one start() reads; None = an older caller without one
            self.engine_dirs = dict(engine_dirs)
            self.agents_dir = next(iter(Path(p).parent for p in engine_dirs.values()), None)   # doc 262 C: owned only under a known agents_dir

    def get_runner(self, app_name):
        return self.runners[app_name]

    def session_key(self, app_name, user_id, session_id):
        return (app_name, user_id, session_id)


class _FakeRunManager:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.records: dict[str, SimpleNamespace] = {}
        self.active = None

    async def start_run(self, *, runner, key, message, source_channel, run_config):
        record = SimpleNamespace(run_id=f"run-{len(self.calls) + 1}", status=RunStatus.RUNNING, error_code=None, key=key)
        self.records[record.run_id] = record
        self.calls.append({"runner": runner, "key": key, "message": message, "source_channel": source_channel, "context": dict(run_config.context),
                           "streaming": run_config.streaming, "record": record})
        return record

    async def get_active_run(self, key):
        return self.active

    async def get_run(self, run_id, *, key):
        return self.records.get(run_id)


async def _until(predicate, timeout: float = 3.0, what: str = "condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


@pytest.fixture
def waiting(tmp_path, monkeypatch):
    """a runtime + manager + waiter over one engine dir; the test writes the caches it needs before start()"""
    state = SimpleNamespace(runtime=_FakeRuntime(), manager=_FakeRunManager(), waiter=None, engine=None)

    def build(caches: dict[str, dict], **runtime_kw) -> SimpleNamespace:
        sessions = tuple(f"s{name}" for name in caches)   # doc 262 A2: every cache's session is journal-interrupted unless a test says otherwise
        state.engine = _engine(tmp_path, caches)
        if runtime_kw or sessions:
            state.runtime = _FakeRuntime(**dict(runtime_kw, journal=runtime_kw.get("journal", sessions)))
        state.runtime.engine_dirs = {"agentx": state.engine}   # doc 262 A: the runtime's own registry; engine_hooks._ENGINE_DIRS is never read by start()
        state.runtime.agents_dir = state.engine.parent          # doc 262 C: the agents directory the engine belongs to (create_app always sets one)
        state.waiter = SupplyWaiter(state.runtime, state.manager, poll_seconds=0.02)
        return state

    yield build   # every test shuts its waiter down in a finally block (the loop is the test's own)


def _cache(engine: Path, name: str = "1") -> Path:
    return engine / ".execution_cache" / name


@pytest.mark.parametrize(("step", "diagnostic"), [
    ("scan", "scan skipped"),
    ("shutdown", "waiter shutdown"),
    ("import", "engine modules missing"),
    ("loop", "loop ended"),
    ("notice", "could not be posted"),
    ("time", "unreadable probe time"),
])
async def test_waiter_diagnostics_omit_private_values(waiting, monkeypatch, caplog, step, diagnostic):
    marker = "SYNTHETIC_PRIVATE_DETAIL"
    s = waiting({"1": {"supply": _supply(next_at=marker)}})
    cache = _cache(s.engine)
    error = RuntimeError(marker)
    if step == "scan":
        monkeypatch.setattr(supply_wait, "_interrupted_rows", Mock(side_effect=error))
        await s.waiter.start()
    elif step == "shutdown":
        done = asyncio.get_running_loop().create_future()
        done.set_result(None)
        s.waiter._tasks[("agentx", "1")] = {"task": done}
        monkeypatch.setattr(supply_wait, "asyncio", SimpleNamespace(gather=AsyncMock(side_effect=error)))
        await s.waiter.shutdown()
    elif step == "notice":
        s.runtime.runner.post_host_message = AsyncMock(side_effect=error)
        await s.waiter._post_outcome_text("agentx", cache, _life(s.engine), {"public_text": "notice"})
    else:
        if step == "import":
            loader = Mock(side_effect=ImportError(marker))
            monkeypatch.setattr(supply_wait, "importlib", SimpleNamespace(import_module=loader))
        elif step == "loop":
            monkeypatch.setattr(prepare, "_read_lifecycle", Mock(side_effect=error))
        await s.waiter._wait_loop("agentx", cache, {})
    records = [r for r in caplog.records if diagnostic in r.getMessage()]
    assert len(records) == 1 and records[0].exc_info is None
    assert marker not in caplog.text and marker not in repr(records[0].args)
    assert not s.manager.calls


@pytest.mark.parametrize("authorized_by", ["switch", "human:supply-1"])
async def test_start_schedules_and_probes_with_the_recovery_prompt(waiting, authorized_by):
    s = waiting({"1": {"supply": _supply(authorized_by=authorized_by)}})
    sha = _sha(s.engine)
    try:
        await s.waiter.start()
        listed = s.waiter.snapshot()["waiting"]
        assert [(w["app_name"], w["cache_name"]) for w in listed] == [("agentx", "1")] and set(listed[0]) >= {"app_name", "cache_name", "next_at", "probing"}
        await _until(lambda: len(s.manager.calls) == 1, what="the probe run")
        call = s.manager.calls[0]
        assert call["key"] == ("agentx", "u1", "s1") and call["runner"] is s.runtime.runner and call["source_channel"] == "supply_probe" and call["streaming"] is True
        assert call["context"] == {"channel": "web", "user_id": "u1", "type": "supply_probe"}
        assert call["message"].startswith("[EXECUTE ENGINE RECOVERY]") and "SUPPLY_PROBE" in call["message"] and f"cache_dir: {_cache(s.engine)}" in call["message"]
        assert prepare.recovery_reentry_dir(call["message"], prepare.cache_root(s.engine)) == _cache(s.engine).resolve()
        assert _sha(s.engine) == sha   # the waiter itself wrote nothing
        assert s.waiter.snapshot()["waiting"][0]["probing"] is True
        # the engine's re-entry marked the probe inside the turn; the run then ended FAILED without closing the record: the third outcome
        life = _life(s.engine)
        life["supply"]["probe"]["started_at"] = _iso(_now())
        _write_life(s.engine, "1", life)
        call["record"].status = RunStatus.FAILED
        await _until(lambda: _life(s.engine)["supply"]["probe"]["attempts"] == 1, what="note_probe_end")
        probe = _life(s.engine)["supply"]["probe"]
        assert probe["started_at"] is None and probe["last_error_code"] == "PROBE_ENDED_FAILED" and probe["next_at"] > _iso(_now())
        assert _life(s.engine)["supply"]["state"] == "AUTHORIZED" and _life(s.engine)["supply"]["authorized_by"] == authorized_by
        await asyncio.sleep(0.3)
        assert len(s.manager.calls) == 1   # no second probe before next_at
        assert s.waiter.snapshot()["waiting"][0]["probing"] is False and s.runtime.runner.posts == []
    finally:
        await s.waiter.shutdown()
    assert s.waiter.snapshot()["waiting"] == []


async def test_no_probe_while_a_run_of_the_session_is_active(waiting):
    s = waiting({"1": {"supply": _supply()}})
    s.manager.active = SimpleNamespace(run_id="run-h", status=RunStatus.RUNNING)
    try:
        await s.waiter.start()
        await asyncio.sleep(0.3)
        assert s.manager.calls == [] and s.waiter.snapshot()["waiting"][0]["cache_name"] == "1"
        s.manager.active = None
        await _until(lambda: len(s.manager.calls) == 1, what="the probe after the human turn")
    finally:
        await s.waiter.shutdown()


async def test_a_human_stop_pauses_the_probing(waiting):
    s = waiting({"1": {"supply": _supply(), "stop": STOP_OPEN}})
    try:
        await s.waiter.start()
        await _until(lambda: s.waiter.snapshot()["waiting"] == [], what="the task to end on the open stop")
        assert s.manager.calls == []
    finally:
        await s.waiter.shutdown()


@pytest.mark.parametrize("state", ["RESUMED", "ENDED", "WAIT_EXPIRED"])
async def test_a_closed_or_expired_record_ends_the_task(waiting, state):
    life = {"supply": _supply(state=state, next_at=None)}
    s = waiting({"1": life})
    sha = _sha(s.engine)
    try:
        await s.waiter.start()
        assert s.waiter.snapshot()["waiting"] == []   # never scheduled by start(): not AUTHORIZED / no next_at
        s.waiter.schedule("agentx", _cache(s.engine))
        await _until(lambda: s.waiter.snapshot()["waiting"] == [], what="the task to end at step 1")
        assert s.manager.calls == [] and _sha(s.engine) == sha
    finally:
        await s.waiter.shutdown()


async def test_a_suspended_wait_is_never_probed(waiting):
    s = waiting({"1": {"supply": dict(_supply(next_at=None), restart_question_id="restart-1")}})
    try:
        await s.waiter.start()
        assert s.waiter.snapshot()["waiting"] == []
        s.waiter.schedule("agentx", _cache(s.engine), probe_now=True)
        await _until(lambda: s.waiter.snapshot()["waiting"] == [], what="the task to end at step 1")
        assert s.manager.calls == []
    finally:
        await s.waiter.shutdown()


async def test_a_wake_up_only_re_reads_next_at(waiting):
    s = waiting({"1": {"supply": _supply(next_at=_iso(_now() + timedelta(hours=1)))}})
    try:
        await s.waiter.start()
        assert [w["cache_name"] for w in s.waiter.snapshot()["waiting"]] == ["1"]
        s.waiter.schedule("agentx", _cache(s.engine), probe_now=True)   # a note during the wait wakes the loop; the engine alone decides when a probe is due
        await asyncio.sleep(0.3)
        assert s.manager.calls == [] and [w["cache_name"] for w in s.waiter.snapshot()["waiting"]] == ["1"] and s.waiter.snapshot()["waiting"][0]["probing"] is False
        s.waiter.schedule("agentx", _cache(s.engine))   # idempotent per cache
        assert len(s.waiter.snapshot()["waiting"]) == 1
        s.waiter.cancel("agentx", "1")
        await _until(lambda: s.waiter.snapshot()["waiting"] == [], what="cancel")
    finally:
        await s.waiter.shutdown()


async def test_no_user_id_no_probe(waiting):
    s = waiting({"1": {"supply": _supply(), "user_id": None}})
    try:
        await s.waiter.start()
        await asyncio.sleep(0.3)
        assert s.manager.calls == [] and s.waiter.snapshot()["waiting"] == []
    finally:
        await s.waiter.shutdown()


async def test_start_lists_with_the_instance_start_and_the_legacy_row_guard(waiting, monkeypatch):
    s = waiting({"1": {"supply": _supply()}, "2": {"supply": _supply()}})
    seen: list[dict] = []
    real = prepare.interrupted_runs

    def recording(engine_dir, **kw):
        seen.append(dict(kw))
        return real(engine_dir, **kw)

    monkeypatch.setattr(prepare, "interrupted_runs", recording)
    try:
        await s.waiter.start()
        assert seen == [{"created_before": s.runtime.instance_started_at_iso}]
        assert sorted(w["cache_name"] for w in s.waiter.snapshot()["waiting"]) == ["1", "2"]
        await s.waiter.shutdown()
        # a cache created after the instance start is never scheduled (journal-interrupted or not: the created-at guard stays in addition, doc 262 A2)
        early = _FakeRuntime(instance_started_at_iso="2026-09-16T08:00:00.000Z", engine_dirs={"agentx": s.engine}, journal=("s1", "s2"))
        waiter = SupplyWaiter(early, s.manager, poll_seconds=0.02)
        await waiter.start()
        assert waiter.snapshot()["waiting"] == []
        await waiter.shutdown()
        # an alpha.104 engine: no created_before keyword, rows without created_at - the guard reads started_at
        rows = [dict(cache_dir=str(_cache(s.engine, "1")), cache_name="1", session_id="s1", user_id="u1", node="Start", visit=1, started_at="2026-09-16T08:28:39.171Z",
                     last_turn_at=None, interrupted_at=None, stopped=False, supply_waiting=True, supply={"state": "AUTHORIZED", "next_probe_at": _iso(_now()), "probe_started_at": None}),
                dict(cache_dir=str(_cache(s.engine, "2")), cache_name="2", session_id="s2", user_id="u1", node="Start", visit=1, started_at=_iso(_now() + timedelta(hours=1)),
                     last_turn_at=None, interrupted_at=None, stopped=False, supply_waiting=True, supply={"state": "AUTHORIZED", "next_probe_at": _iso(_now()), "probe_started_at": None})]

        def legacy(engine_dir, **kw):
            if kw:
                raise TypeError("interrupted_runs() got an unexpected keyword argument 'created_before'")
            return rows

        monkeypatch.setattr(prepare, "interrupted_runs", legacy)
        waiter = SupplyWaiter(s.runtime, s.manager, poll_seconds=0.02)
        await waiter.start()
        assert [w["cache_name"] for w in waiter.snapshot()["waiting"]] == ["1"]
        await waiter.shutdown()
    finally:
        await s.waiter.shutdown()


async def test_start_reads_only_the_apps_own_engines(waiting, monkeypatch, tmp_path):
    """04 series doc 262 A + C (the alpha.105 incident, doc 261): start() lists runtime.engine_dirs only - an engine outside runtime.agents_dir
    is skipped with a warning, a runtime without the registry schedules nothing, and the process registry engine_hooks._ENGINE_DIRS is
    never read (here it names the engine while the runtime does not own it)"""
    s = waiting({"1": {"supply": _supply()}})
    sha = _sha(s.engine)
    monkeypatch.setattr(engine_hooks, "_ENGINE_DIRS", {"agentx": s.engine})
    try:
        s.runtime.agents_dir = tmp_path / "another_app"   # C: <tmp>/soulrun_aiap is not under this app's agents directory
        await s.waiter.start()
        assert s.waiter.snapshot()["waiting"] == [] and s.manager.calls == [] and _sha(s.engine) == sha
        bare = _FakeRuntime()   # no engine_dirs at all (an older caller): nothing scheduled, whatever the process registry names
        waiter = SupplyWaiter(bare, s.manager, poll_seconds=0.02)
        await waiter.start()
        assert waiter.snapshot()["waiting"] == [] and s.manager.calls == [] and _sha(s.engine) == sha
        await waiter.shutdown()
        s.runtime.agents_dir = None   # C as doc 262 writes it (review finding 4): no agents_dir to check against -> not owned, nothing scheduled
        await s.waiter.start()
        assert s.waiter.snapshot()["waiting"] == [] and s.manager.calls == [] and _sha(s.engine) == sha
        s.runtime.agents_dir = tmp_path   # the agents directory the engine belongs to: scheduled as before
        await s.waiter.start()
        assert [w["cache_name"] for w in s.waiter.snapshot()["waiting"]] == ["1"]
    finally:
        await s.waiter.shutdown()


async def test_mode_false_start_schedules_nothing_but_schedule_still_works(waiting):
    s = waiting({"1": {"supply": _supply(authorized_by="human:supply-1")}}, resume_interrupted=False)
    try:
        await s.waiter.start()
        assert s.waiter.snapshot()["waiting"] == [] and s.manager.calls == []
        s.waiter.schedule("agentx", _cache(s.engine))   # the human re-authorized through Q2r-s: the shortcut schedules directly
        await _until(lambda: len(s.manager.calls) == 1, what="the probe after a direct schedule")
        assert s.manager.calls[0]["source_channel"] == "supply_probe"
    finally:
        await s.waiter.shutdown()


async def test_a_stale_probe_is_booked_once_before_the_next_probe(waiting):
    s = waiting({"1": {"supply": _supply(started_at="2026-09-25T09:59:30.000Z")}})
    try:
        await s.waiter.start()
        assert [w["cache_name"] for w in s.waiter.snapshot()["waiting"]] == ["1"]
        await _until(lambda: _life(s.engine)["supply"]["probe"]["attempts"] == 1, what="note_probe_end(HOST_RESTART)")
        probe = _life(s.engine)["supply"]["probe"]
        assert probe["started_at"] is None and probe["last_error_code"] == "HOST_RESTART" and probe["next_at"] > _iso(_now())
        await asyncio.sleep(0.3)
        assert s.manager.calls == [] and _life(s.engine)["supply"]["probe"]["attempts"] == 1 and s.runtime.runner.posts == []
        assert [w["cache_name"] for w in s.waiter.snapshot()["waiting"]] == ["1"]
    finally:
        await s.waiter.shutdown()


async def test_a_stale_probe_at_the_cap_expires_the_wait_and_tells_the_human(waiting, monkeypatch):
    monkeypatch.setenv(supply_flow.SUPPLY_WAIT_MAX_ENV, "120")
    s = waiting({"1": {"supply": _supply(started_at="2026-09-25T09:59:30.000Z", authorized_at=_iso(_now() - timedelta(minutes=3)))}})
    try:
        await s.waiter.start()
        await _until(lambda: _life(s.engine)["supply"]["state"] == "WAIT_EXPIRED", what="the cap")
        await _until(lambda: len(s.runtime.runner.posts) == 1, what="the wait_expired notice")
        post = s.runtime.runner.posts[0]
        assert post["kind"] == "engine" and post["user_id"] == "u1" and post["session_id"] == "s1" and "不再自动探测" in post["text"]
        await _until(lambda: s.waiter.snapshot()["waiting"] == [], what="the task to end")
        assert s.manager.calls == [] and _life(s.engine)["supply"]["probe"]["next_at"] is None and _life(s.engine)["supply"]["probe"]["attempts"] == 1
    finally:
        await s.waiter.shutdown()


def _dying_runs(manager: _FakeRunManager, error_code: str = "AGENT_UNAVAILABLE") -> None:
    """every host run the fake manager starts dies at once (a bootstrap error): terminal, the engine never touched the record"""
    started = manager.start_run

    async def start_failed(**kw):
        record = await started(**kw)
        record.status = RunStatus.FAILED
        record.error_code = error_code
        return record

    manager.start_run = start_failed


async def test_probe_runs_that_never_reach_the_engine_are_booked_after_three(waiting):
    """review fix (an extension of spec §2.6): a probe run refused before prepare_execution_context leaves the record untouched (nothing for
    note_probe_end); after unaccounted_max such runs in a row the waiter books ONE failed probe (record_probe_failure) so the backoff and the
    cap apply - never an unbounded loop of failing host runs every unaccounted_seconds"""
    s = waiting({"1": {"supply": _supply()}})
    s.waiter = SupplyWaiter(s.runtime, s.manager, poll_seconds=0.02, unaccounted_seconds=0.05, unaccounted_max=3)
    _dying_runs(s.manager)
    try:
        await s.waiter.start()
        await _until(lambda: len(s.manager.calls) == 3, what="three unaccounted probe runs")
        await _until(lambda: _life(s.engine)["supply"]["probe"]["attempts"] == 1, what="the booked failure")
        probe = _life(s.engine)["supply"]["probe"]
        assert probe["last_error_code"] == "PROBE_UNACCOUNTED_FAILED" and probe["started_at"] is None and probe["next_at"] > _iso(_now())
        assert _life(s.engine)["supply"]["state"] == "AUTHORIZED" and _life(s.engine)["supply"]["invocation_ids"][-1] == "run-3"
        await asyncio.sleep(0.3)
        assert len(s.manager.calls) == 3 and s.runtime.runner.posts == []   # no fourth run before the new next_at
        assert [w["cache_name"] for w in s.waiter.snapshot()["waiting"]] == ["1"]
    finally:
        await s.waiter.shutdown()


async def test_unreached_probes_at_the_cap_expire_the_wait_and_tell_the_human(waiting, monkeypatch):
    monkeypatch.setenv(supply_flow.SUPPLY_WAIT_MAX_ENV, "120")
    s = waiting({"1": {"supply": _supply(authorized_at=_iso(_now() - timedelta(minutes=3)))}})
    s.waiter = SupplyWaiter(s.runtime, s.manager, poll_seconds=0.02, unaccounted_seconds=0.05, unaccounted_max=2)
    _dying_runs(s.manager)
    try:
        await s.waiter.start()
        await _until(lambda: _life(s.engine)["supply"]["state"] == "WAIT_EXPIRED", what="the cap")
        await _until(lambda: len(s.runtime.runner.posts) == 1, what="the wait_expired notice")
        post = s.runtime.runner.posts[0]
        assert post["kind"] == "engine" and post["session_id"] == "s1" and "不再自动探测" in post["text"]
        await _until(lambda: s.waiter.snapshot()["waiting"] == [], what="the task to end")
        assert len(s.manager.calls) == 2 and _life(s.engine)["supply"]["probe"]["next_at"] is None and _life(s.engine)["supply"]["probe"]["attempts"] == 1
    finally:
        await s.waiter.shutdown()


async def test_a_terminal_run_ends_the_task(waiting):
    s = waiting({"1": {"supply": _supply(), "_run_state": "ABANDONED"}})
    try:
        await s.waiter.start()
        s.waiter.schedule("agentx", _cache(s.engine))
        await _until(lambda: s.waiter.snapshot()["waiting"] == [], what="the task to end on a terminal run")
        assert s.manager.calls == []
    finally:
        await s.waiter.shutdown()
