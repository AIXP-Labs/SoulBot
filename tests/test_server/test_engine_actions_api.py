"""alpha.104 (04 series doc 256 H5, Q15 甲): the one write the Web UI may do on a stopped engine run - end it, by the human - and the
session delete guard, against the real engine (a copy of its python_tools under the app's engine dir, as create_app loads it).

POST   /apps/{app}/users/{user}/sessions/{sid}/engine/stopped/end
DELETE /apps/{app}/users/{user}/sessions/{sid}[?end_stopped=true]
The engine-backed cases skip without lib.stop_flow (doc 256 §8.3 skip policy: run with SOULBOT_ENGINE_TEST_DIR pointing at the stage).
"""
from __future__ import annotations

import asyncio
from collections.abc import Iterator
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from httpx2 import ASGITransport, AsyncClient

from soulbot.agents import BaseAgent
from soulbot.events import Event
from soulbot.runs import RunStatus, SQLiteRunStore, SessionRunManager
from soulbot.server.api_server import create_app
from soulbot.sessions import InMemorySessionService
from tests.test_aisop.test_execute_engine_v7_host_contract import (  # noqa: F401 - fixture re-export
    ENGINE, MINI_AIAP_MD, MINI_PROGRAM, _drive_running, _index, _sha, engine as engine)

from soulbot.agents.recovery import RecoveryRequest


APP, USER, SESSION = "demo_agent", "u", "s1"
BASE = f"/apps/{APP}/users/{USER}/sessions/{SESSION}"
END = f"{BASE}/engine/stopped/end"


@pytest.fixture(scope="module")
def stop_engine(engine):
    pytest.importorskip("lib.stop_flow")
    from lib import stop_flow, stop_state
    return SimpleNamespace(prepare=engine.prepare, core=engine.core, stop_flow=stop_flow, stop_state=stop_state)


@pytest.fixture
def agents_dir(tmp_path: Path, monkeypatch, stop_engine) -> Iterator[Path]:
    """<tmp>/demo_agent: agent.py + aiap/mini + the engine's governance files and a copy of its python_tools (attach_engine_hooks
    registers the engine dir only when python_tools/ exists; lib.stop_flow itself resolves to the engine imported first)."""
    from soulrun import _engine
    names = _engine.engine_names()
    modules = {name: value for name, value in sys.modules.items() if name.split('.', 1)[0] in names}
    checked = set(_engine._CHECKED)
    # Legacy attachment prepends this test's copied tools. Restore its path on
    # teardown so a later package-loader control cannot import the copy first.
    monkeypatch.setattr(sys, 'path', list(sys.path))
    agent = tmp_path / APP
    mini = agent / "aiap" / "mini"
    mini.mkdir(parents=True)
    (mini / "main.aisop.json").write_text(json.dumps(MINI_PROGRAM, ensure_ascii=False), encoding="utf-8")
    (mini / "AIAP.md").write_text(MINI_AIAP_MD, encoding="utf-8")
    (agent / "agent.py").write_text('from soulbot.agents import LlmAgent\nroot_agent = LlmAgent(name="demo_agent", model="test")\n', encoding="utf-8")
    eng = agent / "soulrun_aiap"
    shutil.copytree(ENGINE / "python_tools", eng / "python_tools", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ENGINE / "schemas", eng / "schemas")
    # A later isolated package-loader control may reload these copied modules.
    # Keep their declared contracts beside the copy instead of depending on a
    # module warmed earlier from the installed tree.
    if (ENGINE / "contracts").is_dir():
        shutil.copytree(ENGINE / "contracts", eng / "contracts")
    for name in ("main.aisop.json", "AIAP.md"):
        (eng / name).write_bytes((ENGINE / name).read_bytes())
    try:
        yield tmp_path
    finally:
        tools = (eng / 'python_tools').resolve()
        try:
            for name, value in list(sys.modules.items()):
                if name.split('.', 1)[0] not in names:
                    continue
                origin = getattr(value, '__file__', None)
                spec_origin = getattr(getattr(value, '__spec__', None), 'origin', None)
                if not origin or not spec_origin:
                    continue
                path = Path(origin).resolve()
                if path.is_relative_to(tools) and path == Path(spec_origin).resolve():
                    counterpart = ENGINE / 'python_tools' / path.relative_to(tools)
                    assert counterpart.is_file() and path.read_bytes() == counterpart.read_bytes()
                    if name in modules:
                        sys.modules[name] = modules[name]
                    else:
                        sys.modules.pop(name, None)
            # Unknown foreign origins remain untouched for the real loader to
            # reject; only restore absent slots or this case's verified copies.
            for name, value in modules.items():
                if name not in sys.modules:
                    sys.modules[name] = value
        finally:
            _engine._CHECKED.clear()
            _engine._CHECKED.update(checked)


@pytest.fixture
def client(agents_dir: Path) -> Iterator[TestClient]:
    manager = SessionRunManager(SQLiteRunStore(":memory:"), enable_heartbeat=False)
    client = None
    try:
        app = create_app(agents_dir=agents_dir, session_service=InMemorySessionService(), dev_ui=False,
                         run_manager=manager)
        client = TestClient(app)
        assert client.post(f"/apps/{APP}/users/{USER}/sessions", json={"session_id": SESSION}).status_code == 200
        yield client
    finally:
        try:
            if client is not None:
                client.close()
        finally:
            asyncio.run(manager.shutdown())


def _running(stop_engine, agents_dir: Path, session: str = SESSION) -> Path:
    eng = agents_dir / APP / "soulrun_aiap"
    ctx = stop_engine.prepare.prepare_execution_context("请做 mini", engine_aiap_dir=eng, session_id=session, origin_channel="web", user_id=USER)
    cache_dir = Path(ctx["cache_dir"])
    assert _drive_running(stop_engine.core, cache_dir)["node"]["name"] == "Ask"
    return cache_dir


def _stopped(stop_engine, agents_dir: Path, session: str = SESSION) -> Path:
    cache_dir = _running(stop_engine, agents_dir, session)
    assert stop_engine.stop_flow.mark_stop(cache_dir, "run-1", "RUN_CANCELLED", "request")["action"] == "STOPPED"
    return cache_dir


def _lifecycle(cache_dir: Path) -> dict:
    return json.loads((cache_dir / "_host_lifecycle.json").read_text(encoding="utf-8"))


def test_end_stopped_run_ends_the_engine_run_by_the_human(client: TestClient, stop_engine, agents_dir: Path):
    cache_dir = _stopped(stop_engine, agents_dir)
    resp = client.post(END)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"status": "ENDED", "cache_name": cache_dir.name, "stop_id": "s-1", "run_state": "ABANDONED"}
    index = _index(cache_dir)
    assert index["run_state"] == "ABANDONED" and index["run_termination"]["kind"] == "human_termination" and index["run_termination"]["by"] == "human"
    assert index["run_termination"]["reason"] == "ended at stop s-1 by human via end_stopped_run" and index["host"]["entry_mode"] == "terminal"
    lifecycle = _lifecycle(cache_dir)
    assert lifecycle["stop"] is None and lifecycle["ended_at"] and lifecycle["entry_mode"] == "terminal"
    assert lifecycle["stops"][-1]["resolution"]["kind"] == "ended" and lifecycle["stops"][-1]["resolution"]["by"] == "human"
    assert stop_engine.stop_state.stop_status(cache_dir)["open"] is False
    # the run is no longer stopped: the second call is refused, and so is the engine's own end_stopped_run
    again = client.post(END)
    assert again.status_code == 409 and again.json()["detail"] == {"code": "RUN_NOT_STOPPED", "cache_name": cache_dir.name, "run_state": "ABANDONED"}
    assert stop_engine.stop_flow.end_stopped_run(cache_dir)["status"] == "NOT_STOPPED"
    # the engine view reports the ended run as not stopped
    run = client.get(f"{BASE}/engine/runs").json()[0]
    assert run["cache_name"] == cache_dir.name and run["run_state"] == "ABANDONED" and run["stopped"] is False and run["stop"] is None


def test_end_stopped_run_refuses_an_unstopped_run(client: TestClient, stop_engine, agents_dir: Path):
    cache_dir = _running(stop_engine, agents_dir)
    index_sha, lifecycle_sha = _sha(cache_dir / "_index.json"), _sha(cache_dir / "_host_lifecycle.json")
    resp = client.post(END)
    assert resp.status_code == 409 and resp.json()["detail"] == {"code": "RUN_NOT_STOPPED", "cache_name": cache_dir.name, "run_state": "RUNNING"}
    assert _sha(cache_dir / "_index.json") == index_sha and _sha(cache_dir / "_host_lifecycle.json") == lifecycle_sha
    run = client.get(f"{BASE}/engine/runs").json()[0]
    assert run["stopped"] is False and run["stop"] is None


def test_end_stopped_run_refuses_an_identity_mismatch(client: TestClient, stop_engine, agents_dir: Path):
    cache_dir = _stopped(stop_engine, agents_dir)
    lifecycle_path = cache_dir / "_host_lifecycle.json"
    lifecycle = _lifecycle(cache_dir)
    lifecycle["trace_id"] = "t-forged"
    lifecycle_path.write_text(json.dumps(lifecycle, ensure_ascii=False), encoding="utf-8")
    index_sha, lifecycle_sha = _sha(cache_dir / "_index.json"), _sha(lifecycle_path)
    resp = client.post(END)
    assert resp.status_code == 409 and resp.json()["detail"] == {"code": "ENGINE_IDENTITY_MISMATCH", "cache_name": cache_dir.name}
    assert _sha(cache_dir / "_index.json") == index_sha and _sha(lifecycle_path) == lifecycle_sha and _index(cache_dir)["run_state"] == "RUNNING"


def test_end_stopped_run_404s_without_a_session_an_app_or_a_run(client: TestClient, stop_engine, agents_dir: Path):
    assert client.post(f"/apps/{APP}/users/{USER}/sessions/nope/engine/stopped/end").status_code == 404
    assert client.post(f"/apps/no_such_app/users/{USER}/sessions/{SESSION}/engine/stopped/end").status_code == 404
    resp = client.post(END)   # the session exists, no engine cache belongs to it
    assert resp.status_code == 404 and resp.json()["detail"]["code"] == "NO_ENGINE_RUN"
    # the stop question's menu is served by the read-only view for a stopped run (doc 256 H4): a sanity link between the two routes
    cache_dir = _stopped(stop_engine, agents_dir)
    run = client.get(f"{BASE}/engine/runs").json()[0]
    assert run["cache_name"] == cache_dir.name and run["stopped"] is True and run["stop"]["stop_id"] == "s-1" and run["stop"]["state"] == "OPEN"


async def test_end_stopped_run_refuses_while_a_host_run_is_active():
    started = asyncio.Event()

    class BlockingAgent(BaseAgent):
        async def _run_async_impl(self, ctx):
            started.set()
            await asyncio.Event().wait()
            if False:
                yield Event(author=self.name)

    app = create_app(agents={"blocking": BlockingAgent(name="blocking")}, session_service=InMemorySessionService(), dev_ui=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/apps/blocking/users/u1/sessions", json={"session_id": "managed"})
            created = await client.post("/runs", json={"app_name": "blocking", "user_id": "u1", "session_id": "managed", "new_message": {"parts": [{"text": "hold"}]}})
            await asyncio.wait_for(started.wait(), timeout=1)
            run_id = created.json()["run_id"]
            refused = await client.post("/apps/blocking/users/u1/sessions/managed/engine/stopped/end")
            assert refused.status_code == 409
            assert refused.json()["detail"]["code"] == "SESSION_RUN_ACTIVE" and refused.json()["detail"]["run_id"] == run_id
            cancelled = await client.post(f"/apps/blocking/users/u1/sessions/managed/runs/{run_id}/cancel")
            assert cancelled.json()["status"] == "CANCELLED"
    finally:
        await app.state.soulbot_run_manager.shutdown()


def test_session_delete_confirms_a_stopped_run(client: TestClient, stop_engine, agents_dir: Path):
    cache_dir = _stopped(stop_engine, agents_dir)
    refused = client.delete(BASE)
    assert refused.status_code == 409 and refused.json()["detail"] == {"code": "SESSION_HAS_STOPPED_RUN", "cache_name": cache_dir.name, "stop_id": "s-1"}
    assert _index(cache_dir)["run_state"] == "RUNNING" and client.get(BASE).status_code == 200
    deleted = client.delete(BASE, params={"end_stopped": "true"})
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["status"] == "deleted" and deleted.json()["session_deleted"] == 1
    index = _index(cache_dir)
    assert index["run_state"] == "ABANDONED" and index["run_termination"]["by"] == "human"
    assert _lifecycle(cache_dir)["stops"][-1]["resolution"]["kind"] == "ended" and _lifecycle(cache_dir)["stop"] is None
    assert client.get(BASE).status_code == 404


def test_session_delete_never_ends_the_stopped_run_while_a_host_run_is_active(client: TestClient, stop_engine, agents_dir: Path, monkeypatch):
    """doc 256 §0.1 item 3: the off-loop end_stopped_run may only run while no on-loop lifecycle writer exists - an active host run is
    refused (SESSION_RUN_ACTIVE, the end route's own first check) before anything is ended, with or without ?end_stopped=true."""
    cache_dir = _stopped(stop_engine, agents_dir)
    active = SimpleNamespace(run_id="run-active", status=RunStatus.RUNNING)

    async def fake_active(self, key):
        return active

    monkeypatch.setattr(SessionRunManager, "get_active_run", fake_active)
    index_sha, lifecycle_sha = _sha(cache_dir / "_index.json"), _sha(cache_dir / "_host_lifecycle.json")
    for params in ({}, {"end_stopped": "true"}):
        refused = client.delete(BASE, params=params)
        assert refused.status_code == 409 and refused.json()["detail"] == {"code": "SESSION_RUN_ACTIVE", "run_id": "run-active", "status": "RUNNING"}
    assert _sha(cache_dir / "_index.json") == index_sha and _sha(cache_dir / "_host_lifecycle.json") == lifecycle_sha
    assert _index(cache_dir)["run_state"] == "RUNNING" and stop_engine.stop_state.stop_status(cache_dir)["open"] is True
    assert client.get(BASE).status_code == 200


def test_session_delete_without_a_stopped_run_is_unchanged(client: TestClient, stop_engine, agents_dir: Path):
    cache_dir = _running(stop_engine, agents_dir)   # RUNNING, not stopped: the delete of today
    deleted = client.delete(BASE)
    assert deleted.status_code == 200 and deleted.json()["status"] == "deleted" and deleted.json()["session_deleted"] == 1
    assert _index(cache_dir)["run_state"] == "RUNNING"


# --- alpha.105 (04 series doc 259 / interface_spec §2.10): ending an authorized supply wait, and a supply question, from the engine view ----------------

SESSION_LIMIT = {"supply_interruption": True, "supply_kind": "session_limit", "supply_text": "session limit; resets 2:50pm (America/New_York)",
                 "supply_reset_text": "resets 2:50pm (America/New_York)"}


def _asked(stop_engine, agents_dir: Path) -> Path:
    """a RUNNING run whose fourth plan opened supply-1 (mode false)"""
    pytest.importorskip("lib.supply_flow")
    cache_dir = _running(stop_engine, agents_dir)
    eng = agents_dir / APP / "soulrun_aiap"
    import checkpoint_recovery   # noqa: PLC0415 - the engine's own tool, on sys.path since the engine fixture
    decision = None
    for _ in range(4):
        decision = checkpoint_recovery.handle_runner_recovery(eng, RecoveryRequest(phase="plan", session_id=SESSION, invocation_id="inv", error_code="ACP_PROMPT_INTERRUPTED",
                                                                                   error_details=SESSION_LIMIT), resume_mode=False)
    assert decision["action"] == "ask" and decision["question_id"] == "supply-1", decision
    return cache_dir


def test_end_an_authorized_supply_wait_from_the_view(client: TestClient, stop_engine, agents_dir: Path):
    cache_dir = _asked(stop_engine, agents_dir)
    assert stop_engine.stop_flow.mark_stop_menu_delivered(cache_dir, "s-1")["status"] == "DELIVERED"
    eng = agents_dir / APP / "soulrun_aiap"
    ctx = stop_engine.prepare.prepare_execution_context("1", engine_aiap_dir=eng, session_id=SESSION, origin_channel="web", user_id=USER, host_turn_id="inv-2")
    assert ctx["entry_mode"] == "supply_wait" and _lifecycle(cache_dir)["supply"]["state"] == "AUTHORIZED" and _lifecycle(cache_dir)["stop"] is None
    run = client.get(f"{BASE}/engine/runs").json()[0]
    assert run["stopped"] is False and run["question"] is None and run["supply"]["state"] == "AUTHORIZED" and run["supply"]["authorized_by"] == "human:supply-1"
    resp = client.post(END)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"status": "ENDED", "cache_name": cache_dir.name, "stop_id": None, "run_state": "ABANDONED", "supply_state": "ENDED"}
    index = _index(cache_dir)
    assert index["run_state"] == "ABANDONED" and index["run_termination"]["kind"] == "human_termination" and index["run_termination"]["by"] == "human"
    lifecycle = _lifecycle(cache_dir)
    assert lifecycle["supply"] is None and lifecycle["supplies"][-1]["state"] == "ENDED" and lifecycle["supplies"][-1]["ended_at"] and lifecycle["entry_mode"] == "terminal"
    again = client.post(END)
    assert again.status_code == 409 and again.json()["detail"]["code"] == "RUN_NOT_STOPPED" and again.json()["detail"]["run_state"] == "ABANDONED"
    run = client.get(f"{BASE}/engine/runs").json()[0]
    assert run["run_state"] == "ABANDONED" and run["supply"] is None


def test_end_a_supply_question_from_the_view(client: TestClient, stop_engine, agents_dir: Path):
    cache_dir = _asked(stop_engine, agents_dir)
    run = client.get(f"{BASE}/engine/runs").json()[0]
    assert run["stopped"] is True and run["question"]["question_id"] == "supply-1" and run["question"]["source"] == "supply_doubt" and run["supply"]["state"] == "ASKED"
    resp = client.post(END)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ENDED" and body["stop_id"] == "s-1" and body["run_state"] == "ABANDONED" and body["cache_name"] == cache_dir.name
    lifecycle = _lifecycle(cache_dir)
    assert lifecycle["stop"] is None and lifecycle["stops"][-1]["resolution"]["kind"] == "ended" and lifecycle["supply"] is None
    assert lifecycle["supplies"][-1]["state"] == "ENDED" and _index(cache_dir)["run_state"] == "ABANDONED"
    assert stop_engine.stop_state.supply_status(cache_dir) is None and stop_engine.stop_state.stop_status(cache_dir)["open"] is False


def test_end_refuses_a_running_run_without_a_wait(client: TestClient, stop_engine, agents_dir: Path):
    pytest.importorskip("lib.supply_flow")
    cache_dir = _running(stop_engine, agents_dir)
    resp = client.post(END)
    assert resp.status_code == 409 and resp.json()["detail"] == {"code": "RUN_NOT_STOPPED", "cache_name": cache_dir.name, "run_state": "RUNNING"}
