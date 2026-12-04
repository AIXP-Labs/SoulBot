"""04 series doc 262 (the alpha.105 production incident of doc 261): the startup scan, the question poster, the interrupted-runs resumer
and the supply waiter act on THIS app's engines only - ServerRuntime.engine_dirs, filled by create_app from its own agents directory -
never on the process-global engine_hooks._ENGINE_DIRS (reference expansion), which a test or a second app in the same process may have
written. The incident: a test registered the production agent's engine in the process registry, a later test's create_app(agents_dir=tmp)
scanned it with the switch off and opened a restart question on two runs the human had in flight.

Every engine here is a temp copy of the engine under test; nothing names the live agent. Needs the alpha.105 engine's lib/supply_flow
(SOULBOT_ENGINE_TEST_DIR; doc 256 §8.3 skip policy)."""
from __future__ import annotations

import hashlib
import importlib
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from soulbot import engine_hooks
from soulbot.server.api_server import create_app
from soulbot.sessions import InMemorySessionService
from soulbot.supply_wait import SupplyWaiter
from tests._journal_seed import JournalRunManager, journal_lifetime, seed_interrupted_session
from tests.test_aisop.test_v7_h3_interrupted_resume import _supply_record
from tests.test_server.test_api_server import _RecordingRunManager, _engine_app, _iso105, _life105

RESUME_ENV = "SOULBOT_RESUME_INTERRUPTED_RUNS"
ENGINE_DIRNAME = "soulrun_aiap"
FOREIGN = {"cache": None, "agent": "Soul_Agent", "reason": "foreign_engine_dir"}


def _manager(*sessions: str, store=None) -> _RecordingRunManager:
    """04 series doc 262 A2: a recording run manager whose temp journal holds the given sessions of demo_agent (user u1) as interrupted -
    the scan handles only their caches; the foreign engine's f1 is never seeded (and never scanned either)"""
    manager = _RecordingRunManager(store)
    for session in sessions:
        seed_interrupted_session(manager.store, app="demo_agent", user="u1", session=session)
    return manager


@pytest.fixture
def external_journal():
    """The test owns a journal used outside the fake app's lifespan."""
    with journal_lifetime():
        yield JournalRunManager().store


def _engine_of(agents_dir: Path, name: str = "demo_agent") -> Path:
    return (Path(agents_dir) / name / ENGINE_DIRNAME).resolve()


def _bytes(cache: Path) -> dict[str, str]:
    """sha256 of every file of a cache dir - the proof that nothing wrote into it (no interrupted_at, no stop record, no menu)"""
    return {str(p.relative_to(cache)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(cache.rglob("*")) if p.is_file()}


def _untouched(cache: Path, before: dict[str, str]) -> None:
    assert _bytes(cache) == before
    life = _life105(cache)
    assert "interrupted_at" not in life and life.get("stop") is None and not (cache / "_public" / "menu.restart-1.txt").exists()


def _apps(tmp_path: Path, *, foreign_supply_wait: bool = False) -> tuple[Path, Path, Path, Path]:
    """<tmp>/own/demo_agent (cache s1 RUNNING, created 5 min ago) and <tmp>/foreign/demo_agent (cache f1 RUNNING, created 5 min ago;
    with foreign_supply_wait in an AUTHORIZED supply wait whose probe is overdue - what the waiter would schedule and probe if it looked)"""
    past = _iso105(datetime.now(timezone.utc) - timedelta(minutes=5))
    own_dir, own = _engine_app(tmp_path / "own", created={"s1": past})
    foreign_dir, foreign = _engine_app(tmp_path / "foreign", created={"f1": past})
    if foreign_supply_wait:
        importlib.import_module("prepare_cache")._write_lifecycle(foreign["f1"], supply=_supply_record())
    return own_dir, own["s1"], foreign_dir, foreign["f1"]


@pytest.mark.asyncio
async def test_create_app_scans_only_its_own_engine_while_the_process_registry_holds_a_foreign_one(tmp_path, monkeypatch, caplog):
    """(1) mode true: the scan report names the foreign engine as skipped (foreign_engine_dir), its cache bytes never change, the resumer
    re-enters only this app's run and the waiter schedules nothing of the foreign engine (whose overdue supply wait it would otherwise probe)"""
    monkeypatch.setenv(RESUME_ENV, "true")
    monkeypatch.setenv("SOULBOT_SUPPLY_WAIT_MAX_SECONDS", "120")
    own_dir, own_cache, foreign_dir, foreign_cache = _apps(tmp_path, foreign_supply_wait=True)
    foreign_engine = _engine_of(foreign_dir)
    foreign_before = _bytes(foreign_cache)
    monkeypatch.setattr(engine_hooks, "_ENGINE_DIRS", {"Soul_Agent": foreign_engine})   # the leak of doc 261: another agent's engine, registered by an earlier test
    manager = _manager("s1")
    with caplog.at_level(logging.WARNING, logger="soulbot.engine_hooks"):
        app = create_app(agents_dir=own_dir, session_service=InMemorySessionService(), dev_ui=False, run_manager=manager)
    runtime = app.state.soulbot_runtime
    report = runtime.startup_scan
    assert runtime.engine_dirs == {"demo_agent": _engine_of(own_dir)} and report["engines"] == ["demo_agent"] and report["mode"] == "auto"
    assert FOREIGN in report["skipped"] and any("did not load" in record.getMessage() for record in caplog.records)
    assert [i["cache"] for i in report["to_resume"]] == [own_cache.name] and {Path(i["engine_dir"]) for i in report["to_resume"]} == {_engine_of(own_dir)}
    assert report["to_wait"] == [] and report["to_notify"] == [] and report["questions"] == [] and manager.calls == []
    assert _life105(own_cache)["interrupted_at"] and _life105(own_cache)["interrupted_reason"] == "host restart"
    _untouched(foreign_cache, foreign_before)   # not marked, not asked, its stale wait not booked
    async with app.router.lifespan_context(app):   # the resumer and the waiter run at startup
        waiting = engine_hooks._SUPPLY_WAITER.snapshot()["waiting"]
    assert waiting == []
    assert [c["key"] for c in manager.calls] == [runtime.session_key("demo_agent", "u1", "s1")]
    assert manager.calls[0]["source_channel"] == "engine_recovery" and f"cache_dir: {own_cache}" in manager.calls[0]["message"]
    assert [r["cache"] for r in report["resumed"]] == [own_cache.name] and report["unresumed"] == []
    _untouched(foreign_cache, foreign_before)   # neither the resumer nor the waiter touched it
    assert engine_hooks._ENGINE_DIRS == {"Soul_Agent": foreign_engine, "demo_agent": _engine_of(own_dir)}   # the process registry still serves reference expansion


@pytest.mark.asyncio
async def test_two_apps_in_one_process_each_scan_only_their_own_engine(tmp_path, monkeypatch, caplog, external_journal):
    """(2) two apps built in one process: each runtime's registry, scan and re-entry cover its own engine only, although the process
    registry names one engine under the same agent name for both; plus C by hand: a foreign entry in a runtime's own registry is
    skipped with a warning by the scan and by the waiter, its caches untouched"""
    monkeypatch.setenv(RESUME_ENV, "true")
    past = _iso105(datetime.now(timezone.utc) - timedelta(minutes=5))
    dir_a, caches_a = _engine_app(tmp_path / "app_a", created={"a1": past})
    dir_b, caches_b = _engine_app(tmp_path / "app_b", created={"b1": past})
    cache_a, cache_b = caches_a["a1"], caches_b["b1"]
    b_before = _bytes(cache_b)
    manager_a, manager_b = _manager("a1"), _manager("b1", store=external_journal)   # doc 262 A2: each app's journal holds its own session
    app_a = create_app(agents_dir=dir_a, session_service=InMemorySessionService(), dev_ui=False, run_manager=manager_a)
    runtime_a = app_a.state.soulbot_runtime
    assert runtime_a.engine_dirs == {"demo_agent": _engine_of(dir_a)} and runtime_a.startup_scan["engines"] == ["demo_agent"]
    assert [i["cache"] for i in runtime_a.startup_scan["to_resume"]] == [cache_a.name] and runtime_a.startup_scan["skipped"] == []
    _untouched(cache_b, b_before)   # app A never looked at B's engine
    a_after_own_scan = _bytes(cache_a)
    app_b = create_app(agents_dir=dir_b, session_service=InMemorySessionService(), dev_ui=False, run_manager=manager_b)
    runtime_b = app_b.state.soulbot_runtime
    assert runtime_b.engine_dirs == {"demo_agent": _engine_of(dir_b)} and runtime_b.startup_scan["engines"] == ["demo_agent"]
    assert [i["cache"] for i in runtime_b.startup_scan["to_resume"]] == [cache_b.name] and runtime_b.startup_scan["skipped"] == []
    assert _bytes(cache_a) == a_after_own_scan   # app B never looked at A's engine
    assert engine_hooks._ENGINE_DIRS["demo_agent"] == _engine_of(dir_b) and runtime_a.engine_dirs["demo_agent"] == _engine_of(dir_a)   # the process registry holds the last one; each app its own
    async with app_a.router.lifespan_context(app_a):
        pass
    async with app_b.router.lifespan_context(app_b):
        pass
    assert [f"cache_dir: {cache_a}" in c["message"] for c in manager_a.calls] == [True]
    assert [f"cache_dir: {cache_b}" in c["message"] for c in manager_b.calls] == [True]
    # C by hand: an engine outside this app's agents directory, in its own registry
    a_before = _bytes(cache_a)
    runtime_b.engine_dirs["ghost"] = _engine_of(dir_a)
    with caplog.at_level(logging.WARNING, logger="soulbot.engine_hooks"):
        report = engine_hooks.scan_interrupted_runs_sync(runtime_b)
    assert report["engines"] == ["demo_agent"] and {"cache": None, "agent": "ghost", "reason": "foreign_engine_dir"} in report["skipped"]
    assert [i["cache"] for i in report["to_resume"]] == [cache_b.name]
    assert any("not under this app's agents directory" in record.getMessage() for record in caplog.records)
    assert _bytes(cache_a) == a_before
    caplog.clear()
    waiter = SupplyWaiter(runtime_b, manager_b, poll_seconds=0.02)
    with caplog.at_level(logging.WARNING, logger="soulbot.engine_hooks"):
        await waiter.start()
    assert waiter.snapshot()["waiting"] == [] and _bytes(cache_a) == a_before
    assert any("not under this app's agents directory" in record.getMessage() for record in caplog.records)
    await waiter.shutdown()


@pytest.mark.asyncio
async def test_agents_loaded_before_create_app_still_register_their_engine(tmp_path, monkeypatch, external_journal):
    """the production path (cli.py serve): the CLI loads the agents with its own AgentLoader and hands them to create_app(agents=…,
    agents_dir=…) - the app's loader skips them, so their engine is derived by the same rule from THIS agents directory; the registry
    then follows the loader on reload / clear"""
    from soulbot.server.agent_loader import AgentLoader

    monkeypatch.setenv(RESUME_ENV, "true")
    own_dir, own_cache, _foreign_dir, _foreign_cache = _apps(tmp_path)
    preloader = AgentLoader(own_dir)
    preloaded = {"demo_agent": preloader.load_agent("demo_agent")}
    assert preloader.engine_dirs == {"demo_agent": _engine_of(own_dir)}   # the loader's own registry, filled as it attached the hooks
    manager = _manager("s1", store=external_journal)
    app = create_app(agents_dir=own_dir, agents=preloaded, session_service=InMemorySessionService(), dev_ui=False, run_manager=manager)
    runtime = app.state.soulbot_runtime
    assert runtime.loaded_agents["demo_agent"] is preloaded["demo_agent"] and runtime.loader.engine_dirs is runtime.engine_dirs
    assert runtime.engine_dirs == {"demo_agent": _engine_of(own_dir)} and runtime.startup_scan["engines"] == ["demo_agent"]
    assert [i["cache"] for i in runtime.startup_scan["to_resume"]] == [own_cache.name]
    runtime.loader.clear_agent_cache("demo_agent")   # delete / the first half of reload
    assert runtime.engine_dirs == {}
    runtime.loader.load_agent("demo_agent")           # the second half of reload
    assert runtime.engine_dirs == {"demo_agent": _engine_of(own_dir)}


@pytest.mark.asyncio
async def test_shutdown_releases_only_this_apps_supply_waiter(tmp_path, monkeypatch):
    """doc 262 review (finding 3): engine_hooks._SUPPLY_WAITER is process-global and every create_app overwrites it; an app's shutdown
    clears the slot only while it still holds THAT app's waiter, so a later app's waiter survives an earlier app's shutdown and the
    slot is empty once the last app is down (no waiter of a dead app is left for the recovery / question callbacks)"""
    monkeypatch.setenv(RESUME_ENV, "true")
    dir_a, _ = _engine_app(tmp_path / "app_a", created={})
    dir_b, _ = _engine_app(tmp_path / "app_b", created={})
    app_a = create_app(agents_dir=dir_a, session_service=InMemorySessionService(), dev_ui=False, run_manager=_RecordingRunManager())
    waiter_a = engine_hooks._SUPPLY_WAITER
    assert isinstance(waiter_a, SupplyWaiter) and waiter_a.runtime is app_a.state.soulbot_runtime
    app_b = create_app(agents_dir=dir_b, session_service=InMemorySessionService(), dev_ui=False, run_manager=_RecordingRunManager())
    waiter_b = engine_hooks._SUPPLY_WAITER
    assert isinstance(waiter_b, SupplyWaiter) and waiter_b is not waiter_a and waiter_b.runtime is app_b.state.soulbot_runtime
    async with app_a.router.lifespan_context(app_a):
        pass
    assert engine_hooks._SUPPLY_WAITER is waiter_b   # A's shutdown did not clear B's waiter
    async with app_b.router.lifespan_context(app_b):
        assert engine_hooks._SUPPLY_WAITER is waiter_b
    assert engine_hooks._SUPPLY_WAITER is None       # the last app down leaves no waiter behind


@pytest.mark.asyncio
async def test_switch_off_create_app_never_opens_a_question_on_a_foreign_engine(tmp_path, monkeypatch):
    """(3) the incident replayed with the fix: SOULBOT_RESUME_INTERRUPTED_RUNS=false + create_app(agents_dir=tmp) while the process registry
    holds a foreign engine with a RUNNING run - this app's run is asked, the foreign run is neither marked nor asked nor posted to"""
    monkeypatch.setenv(RESUME_ENV, "false")
    own_dir, own_cache, foreign_dir, foreign_cache = _apps(tmp_path)
    foreign_before = _bytes(foreign_cache)
    monkeypatch.setattr(engine_hooks, "_ENGINE_DIRS", {"Soul_Agent": _engine_of(foreign_dir)})
    service = InMemorySessionService()
    await service.create_session("demo_agent", "u1", agent_name="demo_agent", session_id="s1")
    manager = _manager("s1")
    app = create_app(agents_dir=own_dir, session_service=service, dev_ui=False, run_manager=manager)
    runtime = app.state.soulbot_runtime
    report = runtime.startup_scan
    assert report["mode"] == "ask" and runtime.resume_interrupted is False and report["engines"] == ["demo_agent"] and FOREIGN in report["skipped"]
    assert [q["cache"] for q in report["questions"]] == [own_cache.name] and [p["cache"] for p in report["to_post"]] == [own_cache.name]
    own = _life105(own_cache)
    assert own["stop"]["requested_by"] == "restart" and own["stop"]["gate"]["question_id"] == "restart-1" and (own_cache / "_public" / "menu.restart-1.txt").is_file()
    _untouched(foreign_cache, foreign_before)
    async with app.router.lifespan_context(app):
        pass
    assert [p["cache"] for p in report["posted"]] == [own_cache.name] and report["unposted"] == [] and manager.calls == []
    assert _life105(own_cache)["stop"]["gate"]["delivered_at"]
    _untouched(foreign_cache, foreign_before)   # the poster wrote no delivery stamp there either
