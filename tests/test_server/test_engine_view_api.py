"""Tests for the read-only Execute Engine view routes (B mode, 04 series doc 09 §2).

GET /apps/{app}/users/{user}/sessions/{sid}/engine/runs
GET /apps/{app}/users/{user}/sessions/{sid}/engine/runs/{cache}/view[?since=etag]
"""
from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from soulbot.server.api_server import create_app as _create_app
from soulbot.server.routes.engine_view import _classify, create_engine_view_router

import hashlib
import shutil
from soulbot.server.routes.engine_view import _run_summary
import importlib as _importlib
import importlib.util as _importlib_util
from soulbot.server.routes import engine_view as _engine_view


SESSION = "sess-1"


def create_app(**kwargs):
    # Legacy synthetic caches omit lifecycle.user_id. Supply a real unique Host
    # Session as ownership proof; do not weaken production ownership checks or
    # fabricate a lifecycle that would invalidate the startup no-write controls.
    import asyncio
    from soulbot.sessions import InMemorySessionService
    service = InMemorySessionService()
    asyncio.run(service.create_session('demo_agent', 'u', agent_name='demo_agent', session_id=SESSION))
    return _create_app(session_service=service, **kwargs)



@contextmanager
def _view_clients_owner():
    clients = []
    managers = []

    def build(**kwargs):
        app = create_app(**kwargs)
        if kwargs.get("run_manager") is None:
            managers.append(app.state.soulbot_run_manager)
        client = TestClient(app)
        clients.append(client)
        return client

    try:
        yield build
    finally:
        errors = []
        try:
            for client in reversed(clients):
                try:
                    client.close()
                except Exception as error:
                    errors.append(error)

            async def close_managers():
                for manager in reversed(managers):
                    try:
                        await manager.shutdown()
                    except Exception as error:
                        errors.append(error)

            asyncio.run(close_managers())
            if errors:
                raise ExceptionGroup("Owned engine-view test objects failed to close", errors)
        finally:
            clients.clear()
            managers.clear()


@pytest.fixture
def owned_view_clients():
    with _view_clients_owner() as build:
        yield build


def _index(session_id: str = SESSION, run_state: str = "RUNNING", **over) -> dict:
    base = {
        "schema_version": 1, "engine_version": "7.0.0-alpha.3", "trace_id": "t-1-abc", "session_id": session_id,
        "program": {"name": "stock_analyzer", "entry_file": "main.aisop.json"},
        "started_at": "2026-09-06T04:00:00.000Z", "updated_at": "2026-09-06T04:05:00.000Z", "user_language": "zh",
        "catalog": [
            {"name": "Router.match", "kind": "engine", "ordinal": 0, "parent": None, "depth": 0, "task": None},
            {"name": "Start", "kind": "business", "ordinal": 1, "parent": None, "depth": 0, "task": "main"},
            {"name": "Mod", "kind": "business", "ordinal": 2, "parent": None, "depth": 0, "task": "main"},
            {"name": "Mod/helper.H1", "kind": "sub", "ordinal": 3, "parent": "Mod", "depth": 1, "task": "helper"},
        ],
        "current": {"name": "Mod/helper.H1", "visit": 1}, "completed": [{"name": "Router.match", "visit": 1}, {"name": "Start", "visit": 1}],
        "route": {"package": "soulbot_stock_analyzer_aiap", "decided_at": None, "snapshot": []},
        "call_stack": [{"parent": "Mod", "parent_visit": 1, "doc": "main.aisop.json", "task": "helper", "ns": "helper", "dir": "_Mod", "entered_at": "x", "order": 0}],
        "gate": {"state": "CLEAR", "question_id": None, "node": None, "source": None, "kind": None, "presented_at": None, "delivered_at": None, "answered_at": None,
                 "history": [{"question_id": "q001-abcd", "node": "Start", "source": "user_gate", "prompt_text": None, "presented_at": "x", "answered_at": None,
                              "resolution_kind": None, "answer_ref": "_gate.q001-abcd.json"},
                             {"question_id": "q001-abcd", "node": "Start", "source": "user_gate", "prompt_text": None, "presented_at": "x", "answered_at": "y",
                              "resolution_kind": "chosen", "answer_ref": "_gate.q001-abcd.json"}]},
        "nodes": {"Router.match": {"status": "COMMITTED", "elapsed_ms": 1000, "logical_tool_calls": 1, "sources_count": 0},
                  "Start": {"status": "DEGRADED", "elapsed_ms": 2000, "logical_tool_calls": 0, "sources_count": 0},
                  "Mod": {"status": "ACTIVE", "module": {"state": "OPEN", "status": None}},
                  "Mod/helper.H1": {"status": "ACTIVE"}},
        "anomalies_summary": [{"node": "Start", "code": "MODEL_ANOMALY", "text": "x"}],
        "accounting": None, "run_state": run_state, "status": run_state.lower(),
        "functional_execution_status": "UNVERIFIED", "failure_code": None, "terminal_reason": None,
    }
    base.update(over)
    return base


@pytest.fixture
def agents_dir(tmp_path: Path) -> Path:
    agent = tmp_path / "demo_agent"
    agent.mkdir()
    (agent / "agent.py").write_text(
        'from soulbot.agents import LlmAgent\nroot_agent = LlmAgent(name="demo_agent", model="test")\n', encoding="utf-8")
    cache = agent / "soulrun_aiap" / ".execution_cache" / "3"
    (cache / "_public").mkdir(parents=True)
    (cache / "_index.json").write_text(json.dumps(_index(), ensure_ascii=False), encoding="utf-8")
    blocks = {
        "plan.02.Start.v1.txt": "\n▶ NEXT-NODE PLAN — [2/4] Start\n",
        "node.02.Start.v1.txt": "\n■ NODE — [2/4] Start\n· Node State: DEGRADED\n",
        "plan.04.sub.helper.H1.v1.txt": "\n▹ SUB PLAN — [4/4] Mod/helper.H1\n",
        "menu.q001-abcd.txt": "▣ GATE — 需要你的决定\n",
        "final_answer.txt": "最终答案",
        "notes.md": "not a block",
    }
    for name, text in blocks.items():
        (cache / "_public" / name).write_bytes(text.encode("utf-8"))   # the engine writes bytes: no newline translation
    (cache / "_final_user_answer.txt").write_text("最终答案", encoding="utf-8")
    # a heartbeat directory (no index) and another session's run must not leak into the listing
    (agent / "soulrun_aiap" / ".execution_cache" / "2").mkdir()
    other = agent / "soulrun_aiap" / ".execution_cache" / "4"
    other.mkdir()
    (other / "_index.json").write_text(json.dumps(_index("sess-other", "COMPLETED")), encoding="utf-8")
    return tmp_path


@pytest.fixture
def client(agents_dir: Path) -> Iterator[TestClient]:
    with _view_clients_owner() as build:
        yield build(agents_dir=agents_dir)


@pytest.fixture
def fresh_view(tmp_path, owned_view_clients, monkeypatch):
    import secrets

    key = secrets.token_hex(32)
    monkeypatch.setenv("SOULBOT_API_KEY", key)
    for name in ("demo_agent", "other_agent"):
        agent = tmp_path / name
        agent.mkdir()
        (agent / "agent.py").write_text(
            f'from soulbot.agents import LlmAgent\nroot_agent = LlmAgent(name="{name}", model="test")\n',
            encoding="utf-8",
        )
    # Both agents share a session namespace. Only demo_agent owns SESSION.
    client = owned_view_clients(agents_dir=tmp_path, cli_name="demo_agent")
    client.headers["X-SoulBot-API-Key"] = key
    return client, tmp_path / "demo_agent", f"/apps/demo_agent/users/u/sessions/{SESSION}/engine/runs"


def test_new_session_lists_no_runs_without_creating_engine_data(fresh_view):
    client, agent, url = fresh_view
    before = set(agent.iterdir())
    assert not any((agent / name).exists() for name in _engine_view.ENGINE_SOURCES)
    response = client.get(url)
    assert response.status_code == 200
    assert response.json() == []
    assert set(agent.iterdir()) == before
    assert client.get(url + "/1/view").status_code == 404
    assert client.get(url + "/1/reports/" + "a" * 64).status_code == 404

    empty = agent / ".soulrun_cache"
    empty.mkdir()
    response = client.get(url)
    assert response.status_code == 200
    assert response.json() == []
    assert not list(empty.iterdir())


def test_new_session_requires_auth_and_matching_agent_user_session(fresh_view):
    client, agent, url = fresh_view
    assert client.get(url, headers={"X-SoulBot-API-Key": "wrong"}).status_code == 401
    for other in (url.replace("/u/", "/other/"), url.replace(SESSION, "missing"),
                  url.replace("demo_agent", "other_agent"), url.replace("demo_agent", "missing")):
        assert client.get(other).status_code == 404
    assert not any((agent / name).exists() for name in _engine_view.ENGINE_SOURCES)


@pytest.mark.parametrize("name", _engine_view.ENGINE_SOURCES)
def test_new_session_rejects_non_directory_engine_path(fresh_view, name):
    client, agent, url = fresh_view
    (agent / name).write_bytes(b"not a directory")
    assert client.get(url).status_code == 404
    assert (agent / name).read_bytes() == b"not a directory"


def test_new_session_without_host_store_still_rejects_missing_engine(tmp_path):
    from fastapi import FastAPI

    (tmp_path / "demo_agent").mkdir()
    app = FastAPI()
    app.include_router(create_engine_view_router(agents_dir=tmp_path))
    with TestClient(app) as client:
        assert client.get(f"/apps/demo_agent/users/u/sessions/{SESSION}/engine/runs").status_code == 404


def test_list_runs_filters_by_session_and_skips_heartbeat_dirs(client: TestClient):
    resp = client.get(f"/apps/demo_agent/users/u/sessions/{SESSION}/engine/runs")
    assert resp.status_code == 200
    runs = resp.json()
    assert [r["cache_name"] for r in runs] == ["3"]
    run = runs[0]
    assert run["run_state"] == "RUNNING" and run["program"]["name"] == "stock_analyzer" and run["route"] == "soulbot_stock_analyzer_aiap"
    assert run["current"] == {"name": "Mod/helper.H1", "visit": 1}
    tracks = run["counts"].pop("tracks")
    assert run["counts"] == {"catalog": 4, "completed": 2, "sub_nodes": 1, "anomalies": 1, "degraded": 1, "failed": 0}
    # doc 176: main, sub and engine nodes never share a count - planned so far / distinct committed
    assert tracks == {"main": {"planned": 2, "committed": 1}, "sub": {"planned": 1, "committed": 0}, "engine": {"planned": 1, "committed": 1}}
    assert client.get("/apps/demo_agent/users/u/sessions/nope/engine/runs").json() == []


def test_view_orders_blocks_maps_ordinals_and_reports_etag(client: TestClient):
    resp = client.get(f"/apps/demo_agent/users/u/sessions/{SESSION}/engine/runs/3/view")
    assert resp.status_code == 200
    view = resp.json()
    assert view["unchanged"] is False and view["active"] is True and view["run"]["cache_name"] == "3"
    # an answered gate sits between its node's plan and commit blocks (plan -> gate -> node), carrying the history's outcome
    assert [(b["kind"], b["ordinal"], b["node"]) for b in view["blocks"]] == [
        ("plan", 2, "Start"), ("menu", 2, "Start"), ("node", 2, "Start"), ("plan", 4, "Mod/helper.H1"), ("final", None, None)]
    menu = next(b for b in view["blocks"] if b["kind"] == "menu")
    assert menu["question_id"] == "q001-abcd" and menu["file"] == "_public/menu.q001-abcd.txt" and menu["gate_state"] == "ANSWERED"
    node = next(b for b in view["blocks"] if b["kind"] == "node")
    assert node["text"].startswith("\n■ NODE") and len(node["sha256"]) == 64 and node["mtime"].endswith("Z") and node["truncated"] is False
    assert [c["status"] for c in view["catalog"]] == ["COMMITTED", "DEGRADED", "ACTIVE", "ACTIVE"] and view["catalog"][3]["depth"] == 1
    assert view["final_answer"] == "最终答案" and view["anomalies"][0]["code"] == "MODEL_ANOMALY" and len(view["call_stack"]) == 1
    again = client.get(f"/apps/demo_agent/users/u/sessions/{SESSION}/engine/runs/3/view", params={"since": view["etag"]}).json()
    assert again.pop("server_time").endswith("Z")   # doc 176: both shapes carry the server clock
    assert again == {"etag": view["etag"], "unchanged": True, "active": True}


def test_view_reports_the_run_clock_without_the_human_wait(client: TestClient, agents_dir: Path):
    """doc 176 §2.1: the Web bar shows the run total; gate waiting time is reported apart so the client can leave it out."""
    view = client.get(f"/apps/demo_agent/users/u/sessions/{SESSION}/engine/runs/3/view").json()
    assert view["server_time"].endswith("Z") and len(view["server_time"]) == 24
    assert view["run"]["timing"] == {"started_at": "2026-09-06T04:00:00.000Z", "ended_at": None, "wall_ms": None, "human_wait_ms": 0}
    cache = agents_dir / "demo_agent" / "soulrun_aiap" / ".execution_cache" / "3"
    index = _index(run_state="COMPLETED", accounting={"run_ended_at": "2026-09-06T04:15:11.000Z", "wall_ms": 911000, "human_wait_ms_total": 10595})
    index["nodes"]["Router.match"]["human_wait_ms"] = 4078
    index["nodes"]["Start"]["human_wait_ms"] = 6517
    index["nodes"]["Mod"]["human_wait_ms"] = None
    (cache / "_index.json").write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    timing = client.get(f"/apps/demo_agent/users/u/sessions/{SESSION}/engine/runs/3/view").json()["run"]["timing"]
    assert timing == {"started_at": "2026-09-06T04:00:00.000Z", "ended_at": "2026-09-06T04:15:11.000Z", "wall_ms": 911000, "human_wait_ms": 10595}


def test_a_revisited_node_is_one_committed_node_of_its_track(client: TestClient, agents_dir: Path):
    cache = agents_dir / "demo_agent" / "soulrun_aiap" / ".execution_cache" / "3"
    index = _index(completed=[{"name": "Router.match", "visit": 1}, {"name": "Start", "visit": 1}, {"name": "Start", "visit": 2}])
    (cache / "_index.json").write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    run = client.get(f"/apps/demo_agent/users/u/sessions/{SESSION}/engine/runs").json()[0]
    assert run["counts"]["completed"] == 3 and run["counts"]["tracks"]["main"] == {"planned": 2, "committed": 1}


def test_view_rejects_bad_names_and_foreign_sessions(client: TestClient, agents_dir: Path):
    assert client.get(f"/apps/demo_agent/users/u/sessions/{SESSION}/engine/runs/x/view").status_code == 400
    assert client.get(f"/apps/demo_agent/users/u/sessions/{SESSION}/engine/runs/99/view").status_code == 404
    assert client.get(f"/apps/demo_agent/users/u/sessions/{SESSION}/engine/runs/4/view").status_code == 404   # other session
    assert client.get(f"/apps/..%2Fdemo_agent/users/u/sessions/{SESSION}/engine/runs").status_code in (400, 404)
    assert client.get(f"/apps/no_such_agent/users/u/sessions/{SESSION}/engine/runs").status_code == 404
    (agents_dir / "demo_agent" / "soulrun_aiap" / ".execution_cache" / "3" / "_index.json").write_text("{not json", encoding="utf-8")
    assert client.get(f"/apps/demo_agent/users/u/sessions/{SESSION}/engine/runs/3/view").status_code == 404


def test_router_is_independently_constructible_and_classifies_block_names(tmp_path: Path):
    router = create_engine_view_router(agents_dir=tmp_path)
    assert [route.path for route in router.routes] == [
        "/apps/{app_name}/users/{user_id}/sessions/{session_id}/engine/runs",
        "/apps/{app_name}/users/{user_id}/sessions/{session_id}/engine/runs/{cache_name}/view",
        "/apps/{app_name}/users/{user_id}/sessions/{session_id}/engine/runs/{cache_name}/reports/{digest}",
    ]
    catalog = [{"name": "Router.match"}, {"name": "DelegateAnalysis"}, {"name": "DelegateAnalysis/analysis.Start"}]
    assert _classify("node.03.sub.analysis.Start.v1.txt", catalog) == {"kind": "sub", "ordinal": 3, "node": "DelegateAnalysis/analysis.Start", "visit": 1, "question_id": None}
    assert _classify("node.02.DelegateAnalysis.v2.txt", catalog) == {"kind": "node", "ordinal": 2, "node": "DelegateAnalysis", "visit": 2, "question_id": None}
    assert _classify("final_answer.txt", catalog) == {"kind": "final", "ordinal": None, "node": None, "visit": None, "question_id": None}
    # alpha.25 (doc 47): the ⏸ mid-state node info written at a gate pause sorts between the plan and the menu
    assert _classify("pause.02.DelegateAnalysis.q002-70ad2008.v1.txt", catalog) == {"kind": "pause", "ordinal": 2, "node": "DelegateAnalysis", "visit": 1, "question_id": "q002-70ad2008"}
    assert _classify("pause.03.sub.analysis.Start.q003-abcdef01.v2.txt", catalog) == {"kind": "pause", "ordinal": 3, "node": "DelegateAnalysis/analysis.Start", "visit": 2, "question_id": "q003-abcdef01"}
    from soulbot.server.routes.engine_view import _KIND_ORDER
    assert _KIND_ORDER["plan"] < _KIND_ORDER["pause"] < _KIND_ORDER["menu"] < _KIND_ORDER["node"]
    # alpha.27 (doc 53): the run-ended report is a public file too, sorted after the evidence block
    assert _classify("ended.txt", catalog) == {"kind": "ended", "ordinal": None, "node": None, "visit": None, "question_id": None}
    assert _KIND_ORDER["ended"] > _KIND_ORDER["evidence"]
    assert _classify("README.txt", catalog) is None and _classify("_index.json", catalog) is None
    assert create_engine_view_router(agents_dir=None).routes


# --- alpha.22 (04 series doc 44): evidence ledger projection + evidence block kind -----------------------------------------


def _chained(events: list[dict]) -> list[dict]:
    out, prev = [], "GENESIS"
    for n, event in enumerate(events, start=1):
        e = dict(event, sequence=n, prev_hash=prev)
        e["entry_hash"] = hashlib.sha256(json.dumps(e, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        out.append(e)
        prev = e["entry_hash"]
    return out


def test_view_projects_a_verified_evidence_ledger_and_the_evidence_block(client: TestClient, agents_dir: Path):
    cache = agents_dir / "demo_agent" / "soulrun_aiap" / ".execution_cache" / "3"
    events = _chained([
        {"kind": "commit", "at": "2026-09-11T01:00:55Z", "node": "Router.match", "visit": 1, "revision": 0, "status": "PASS",
         "tool_calls": [], "artifacts": [], "sources": []},
        {"kind": "commit", "at": "2026-09-11T01:02:00Z", "node": "Start", "visit": 1, "revision": 0, "status": "PASS",
         "tool_calls": [{"tool": "python_tool_run", "process": True, "verified_by": "engine"}, {"tool": "file_system", "process": False}],
         "artifacts": [], "sources": []},
        {"kind": "final", "at": "2026-09-11T01:32:38Z", "final_answer_sha256": "a" * 64, "run_state": "COMPLETED"},
    ])
    (cache / "_evidence.json").write_text(json.dumps(events, ensure_ascii=False), encoding="utf-8")
    (cache / "_public" / "evidence.txt").write_bytes("\n▤ EVIDENCE — 2 nodes · 1/1 process outputs engine-hashed\n· Align Axiom 0: Human Sovereignty and Wellbeing.\n".encode("utf-8"))
    index = _index(run_state="COMPLETED", accounting={"evidence_events": 3, "evidence_ledger_sha256": events[-1]["entry_hash"],
                                                     "evidence_process_calls": 1, "evidence_process_verified": 1, "evidence_artifacts": 0,
                                                     "evidence_sources": 0, "evidence_governance_match": True, "wall_ms": 1})
    (cache / "_index.json").write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    body = client.get(f"/apps/demo_agent/users/u/sessions/{SESSION}/engine/runs/3/view").json()
    ev = body["evidence"]
    assert ev["ok"] is True and ev["errors"] == [] and ev["events_total"] == 3
    assert ev["summary"] == {"evidence_events": 3, "evidence_ledger_sha256": events[-1]["entry_hash"], "evidence_process_calls": 1,
                             "evidence_process_verified": 1, "evidence_artifacts": 0, "evidence_sources": 0, "evidence_governance_match": True}
    assert [e["kind"] for e in ev["tail"]] == ["commit", "commit", "final"]
    assert ev["tail"][1] == {"sequence": 2, "kind": "commit", "node": "Start", "at": "2026-09-11T01:02:00Z", "entry_hash": events[1]["entry_hash"],
                             "question_id": None, "status": "PASS", "tool_calls": 2, "process_verified": 1}
    kinds = [b["kind"] for b in body["blocks"]]
    assert kinds[-2:] == ["final", "evidence"]                     # the evidence block sorts after the final answer
    assert body["blocks"][-1]["file"] == "_public/evidence.txt" and body["blocks"][-1]["text"].startswith("\n▤ EVIDENCE")
    # tampering is detected by the server's own re-check, whatever the engine's accounting says
    events[1]["node"] = "Forged"
    (cache / "_evidence.json").write_text(json.dumps(events, ensure_ascii=False), encoding="utf-8")
    body = client.get(f"/apps/demo_agent/users/u/sessions/{SESSION}/engine/runs/3/view").json()
    assert body["evidence"]["ok"] is False and any("entry_hash" in e for e in body["evidence"]["errors"])


def test_view_without_a_ledger_reports_no_evidence(client: TestClient):
    body = client.get(f"/apps/demo_agent/users/u/sessions/{SESSION}/engine/runs/3/view").json()
    assert body["evidence"] is None
    assert _classify("evidence.txt", []) == {"kind": "evidence", "ordinal": None, "node": None, "visit": None, "question_id": None}


# --- alpha.104 (04 series doc 256 H4): the stop state of a run, read through the engine's own lib/stop_state.py, loaded by path ------------


ROOT = Path(__file__).resolve().parents[2]
from tests.engine_root import engine_root  # noqa: E402 - docs/05SoulRun 80 C3
ENGINE = engine_root()   # SOULBOT_ENGINE_TEST_DIR, else the installed SoulRun's engine
STOP_STATE = ENGINE / "python_tools" / "lib" / "stop_state.py"
REQUESTED_AT = "2026-09-25T09:59:00.000Z"
RUNS_URL = f"/apps/demo_agent/users/u/sessions/{SESSION}/engine/runs"
VIEW_URL = f"{RUNS_URL}/3/view"


def _stop_record(state: str = "GATED") -> dict:
    """a lifecycle stop record as lib/stop_flow.mark_stop plus a rule-opened stop question write it (interface_spec §2.1 / §2.7)"""
    record = {"stop_id": "s-1", "state": state, "requested_at": REQUESTED_AT, "requested_by": "host", "phase": "request", "host_run_ids": ["run-1"],
              "error_code": "RUN_CANCELLED", "run_state_at_stop": "RUNNING", "node": "Start", "visit": 1, "gate_question_id": None,
              "gate_delivered_at_stop": None, "gate_presented_at_stop": None, "index_updated_at": "2026-09-25T09:58:58.120Z", "restops": 0,
              "restop_at": None, "reply": {"text": "7", "sha256": "0" * 64, "received_at": REQUESTED_AT, "host_turn": {}}, "replies_history": [],
              "machine_messages": [], "judge": None, "judge_seq": 0, "write_after_stop": None, "recovery_replays": 0, "last_bootstrap": None,
              "gate": {"question_id": "stop-1", "node": "Start", "source": "resume_doubt", "question": "这是接着上一场，还是一个新任务？",
                       "options": [{"kind": "execute", "label": "继续上一场", "intent": "continue_run", "aliases": ["继续"], "note": "n"},
                                   {"kind": "cancel", "label": "结束上一场", "intent": "end_run", "aliases": ["结束"], "note": "n"}],
                       "closing": "引擎不会自己修改任何东西；沉默不构成授权。", "recommendation": "none", "advice": "由你决定。", "explanation": "e",
                       "resume_boundary": "b", "form": "two", "opened_by": "rule:bare_number", "opened_at": REQUESTED_AT, "delivered_at": None,
                       "pending_message": "7", "pending_sha256": "0" * 64, "invalid_answers": [], "state": "WAITING", "answer": None}}
    return record


def _resolved(kind: str) -> dict:
    record = _stop_record("GATED")
    record["gate"]["state"] = "ANSWERED"
    record["resolution"] = {"kind": kind, "by": "human", "at": REQUESTED_AT, "rule": None, "judge_id": None, "question_id": "stop-1", "superseded_by": None, "note": None}
    return {"session_id": SESSION, "trace_id": "t-1-abc", "stop": None, "stops": [record]}


def _with_stop_question(agents_dir: Path) -> Path:
    cache = agents_dir / "demo_agent" / "soulrun_aiap" / ".execution_cache" / "3"
    (cache / "_public" / "menu.stop-1.txt").write_bytes("\n▣ 续跑问题 — stop-1\n· question_id: stop-1 · node: Start · source: resume_doubt\n".encode("utf-8"))
    (cache / "_host_lifecycle.json").write_text(json.dumps({"session_id": SESSION, "trace_id": "t-1-abc", "stop": _stop_record("GATED")}, ensure_ascii=False), encoding="utf-8")
    return cache


def test_run_summary_carries_the_stop(agents_dir: Path):
    cache = agents_dir / "demo_agent" / "soulrun_aiap" / ".execution_cache" / "3"
    plain = _run_summary(cache, _index())
    assert plain["stopped"] is False and plain["stop"] is None
    status = {"open": True, "stop_id": "s-1", "state": "GATED", "recorded_state": "GATED", "judge_id": None, "decision": None,
              "gate": {"question_id": "stop-1", "state": "WAITING", "delivered_at": None, "form": "two", "opened_by": "rule:bare_number"},
              "gate_delivered": False, "run_state_at_stop": "RUNNING", "requested_at": REQUESTED_AT, "node": "Start", "visit": 1, "restops": 0,
              "host_run_ids": ["run-1"], "write_after_stop": None, "machine_messages": 0, "resolved": []}
    stopped = _run_summary(cache, _index(), status)
    assert stopped["stopped"] is True
    assert stopped["stop"] == {"stop_id": "s-1", "state": "GATED", "requested_at": REQUESTED_AT, "question_id": "stop-1", "gate_delivered": False}
    assert set(stopped) == set(plain) and list(stopped).index("stopped") == list(stopped).index("gate") + 1   # after "gate"
    assert _run_summary(cache, _index(), {"open": False, "stop_id": None, "state": None, "gate": None, "resolved": []})["stopped"] is False


def test_view_shows_the_stop_question_and_never_writes(agents_dir: Path, owned_view_clients):
    if not STOP_STATE.is_file():
        pytest.skip(f"engine without lib/stop_state.py: {ENGINE}")
    # Load the ordinary synthetic Agent before adding this view-only module.
    # A directory containing only stop_state.py cannot execute an Engine.
    client = owned_view_clients(agents_dir=agents_dir)
    target = agents_dir / "demo_agent" / "soulrun_aiap" / "python_tools" / "lib"
    target.mkdir(parents=True)
    shutil.copy(STOP_STATE, target / "stop_state.py")   # the view loads THIS app's module by path, never through sys.path
    cache = _with_stop_question(agents_dir)
    lifecycle = cache / "_host_lifecycle.json"
    sha = hashlib.sha256(lifecycle.read_bytes()).hexdigest()
    run = client.get(RUNS_URL).json()[0]
    assert run["stopped"] is True and run["run_state"] == "RUNNING"
    assert run["stop"] == {"stop_id": "s-1", "state": "GATED", "requested_at": REQUESTED_AT, "question_id": "stop-1", "gate_delivered": False}
    view = client.get(VIEW_URL).json()
    assert view["run"]["stopped"] is True and view["active"] is True
    menu = next(b for b in view["blocks"] if b["question_id"] == "stop-1")
    assert menu["kind"] == "menu" and menu["file"] == "_public/menu.stop-1.txt" and menu["gate_state"] == "WAITING_USER"
    assert menu["node"] == "Start" and menu["ordinal"] is None and menu["text"].startswith("\n▣ 续跑问题")
    assert next(b for b in view["blocks"] if b["question_id"] == "q001-abcd")["gate_state"] == "ANSWERED"   # the engine gate history is untouched
    stopped_etag = view["etag"]
    again = client.get(VIEW_URL, params={"since": stopped_etag}).json()
    assert again["unchanged"] is True and hashlib.sha256(lifecycle.read_bytes()).hexdigest() == sha   # two reads, no write
    # resolved: the question was answered (continue / new task) or the run ended by the human; the etag moves with the stop state
    for kind, expected in (("continue", "ANSWERED"), ("new_task", "ANSWERED"), ("end_run", "TERMINATED"), ("ended", "TERMINATED"),
                           ("run_terminal", "TERMINATED"), ("cancel_word", "TERMINATED")):
        lifecycle.write_text(json.dumps(_resolved(kind), ensure_ascii=False), encoding="utf-8")
        view = client.get(VIEW_URL).json()
        assert view["run"]["stopped"] is False and view["run"]["stop"] is None and view["etag"] != stopped_etag, kind
        assert next(b for b in view["blocks"] if b["question_id"] == "stop-1")["gate_state"] == expected, kind
    assert client.get(RUNS_URL).json()[0]["stopped"] is False
    assert hashlib.sha256(lifecycle.read_bytes()).hexdigest() == hashlib.sha256(json.dumps(_resolved("cancel_word"), ensure_ascii=False).encode("utf-8")).hexdigest()


def test_view_without_a_stop_module_reports_not_stopped(client: TestClient, agents_dir: Path):
    """an engine without lib/stop_state.py (alpha.103): the stop record is invisible and the stop menu is a resolved block"""
    _with_stop_question(agents_dir)
    run = client.get(RUNS_URL).json()[0]
    assert run["stopped"] is False and run["stop"] is None
    view = client.get(VIEW_URL).json()
    assert view["run"]["stopped"] is False and next(b for b in view["blocks"] if b["question_id"] == "stop-1")["gate_state"] == "RESOLVED"


# --- alpha.105 (04 series doc 259 / interface_spec §2.10): the open question (any source) and the supply wait, through the engine's read module ----------


OPENED_AT = "2026-09-25T18:29:17.400Z"
RESET_AT = "2026-09-25T18:50:00.000Z"
RESUME_ENV = "SOULBOT_RESUME_INTERRUPTED_RUNS"


def _supply_question_stop(*, delivered_at: str | None = None) -> dict:
    """the stop record a supply question opens (interface_spec §1.5): requested_by supply, a two-option gate with source supply_doubt"""
    record = _stop_record("GATED")
    record.update({"requested_by": "supply", "phase": "supply", "host_run_ids": [], "invocation_ids": ["e-1"], "error_code": "ACP_PROMPT_INTERRUPTED",
                   "wait_since": "2026-09-25T18:27:21.000Z", "reply": None, "node": "Mod/helper.H1"})
    record["gate"].update({"question_id": "supply-1", "node": "Mod/helper.H1", "source": "supply_doubt", "opened_by": "supply:ACP_PROMPT_INTERRUPTED",
                           "opened_at": OPENED_AT, "delivered_at": delivered_at, "pending_message": "",
                           "question": "模型供给中断（session limit; resets 2:50pm (America/New_York)），这一场停在 Mod/helper.H1（第 4/4 步），已自动重试 3 次未成功，预计 14:50 恢复。恢复后是否继续这一场？"})
    return record


def _supply_record(state: str = "ASKED", *, authorized_by: str | None = None, resume_mode: bool = False) -> dict:
    """a lifecycle supply record in the §1.3 shape"""
    authorized = state != "ASKED"
    return {"state": state, "resume_mode": resume_mode, "since": "2026-09-25T18:27:21.000Z", "error_code": "ACP_PROMPT_INTERRUPTED", "kind": "session_limit",
            "text": "session limit; resets 2:50pm (America/New_York)", "reset_text": "2:50pm (America/New_York)", "reset_at": RESET_AT, "attempts": 3,
            "progress_mark": {"completed": 2, "node": "Mod/helper.H1", "visit": 1}, "invocation_ids": ["e-1"], "question_id": "supply-1", "stop_id": "s-1",
            "opened_at": OPENED_AT, "authorized_at": OPENED_AT if authorized else None, "authorized_by": authorized_by,
            "authorizations": [{"at": OPENED_AT, "by": authorized_by, "question_id": "supply-1", "answer_text": "1", "resume_at": RESET_AT}] if authorized else [],
            "probe": {"attempts": 0, "next_at": "2026-09-25T18:50:30.000Z" if authorized else None, "started_at": None, "last_error_code": None, "last_failed_at": None},
            "pending_notes": [], "resumed_at": None, "ended_at": None, "expired_at": None, "human_stop_ids": [], "restart_question_id": None}


def _supply_status_view(state: str = "ASKED", **over) -> dict:
    """lib.stop_state.supply_status's 19-key projection of _supply_record"""
    record = _supply_record(state, **over)
    return {"state": record["state"], "since": record["since"], "kind": record["kind"], "text": record["text"], "error_code": record["error_code"],
            "reset_at": record["reset_at"], "attempts": record["attempts"], "question_id": record["question_id"], "progress_mark": record["progress_mark"],
            "restart_question_id": None, "authorized_at": record["authorized_at"], "authorized_by": record["authorized_by"], "resume_mode": record["resume_mode"],
            "probe": record["probe"], "resumed_at": None, "ended_at": None, "expired_at": None, "pending_notes": 0, "history": 0}


def _with_supply_question(agents_dir: Path) -> Path:
    cache = agents_dir / "demo_agent" / "soulrun_aiap" / ".execution_cache" / "3"
    (cache / "_public" / "menu.supply-1.txt").write_bytes("\n▣ GATE — 需要你的决定 / your decision is required\n· question_id: supply-1 · node: Mod/helper.H1 · source: supply_doubt\n".encode("utf-8"))
    (cache / "_host_lifecycle.json").write_text(json.dumps({"session_id": SESSION, "trace_id": "t-1-abc", "stop": _supply_question_stop(), "supply": _supply_record()},
                                                           ensure_ascii=False), encoding="utf-8")
    return cache


def _answered_lifecycle(kind: str, *, supply_state: str = "AUTHORIZED", authorized_by: str | None = "human:supply-1") -> dict:
    record = _supply_question_stop(delivered_at=OPENED_AT)
    record["gate"]["state"] = "ANSWERED"
    record["resolution"] = {"kind": kind, "by": "human", "at": OPENED_AT, "rule": None, "judge_id": None, "question_id": "supply-1", "superseded_by": None,
                            "note": "已授权继续", "resume_when_supply_returns": True, "resume_at": RESET_AT}
    return {"session_id": SESSION, "trace_id": "t-1-abc", "stop": None, "stops": [record], "supply": _supply_record(supply_state, authorized_by=authorized_by)}


def _load_stop_state_by_path(path: Path):
    spec = _importlib_util.spec_from_file_location(f"probe_stop_state_{abs(hash(str(path)))}", path)
    module = _importlib_util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_run_summary_carries_the_question_and_the_supply(agents_dir: Path):
    cache = agents_dir / "demo_agent" / "soulrun_aiap" / ".execution_cache" / "3"
    plain = _run_summary(cache, _index())
    assert plain["question"] is None and plain["supply"] is None and plain["resume_mode"] is None
    status = {"open": True, "stop_id": "s-1", "state": "GATED", "recorded_state": "GATED", "judge_id": None, "decision": None,
              "gate": {"question_id": "supply-1", "state": "WAITING", "delivered_at": None, "form": "two", "opened_by": "supply:ACP_PROMPT_INTERRUPTED",
                       "source": "supply_doubt", "opened_at": OPENED_AT},
              "gate_delivered": False, "run_state_at_stop": "RUNNING", "requested_at": OPENED_AT, "node": "Mod/helper.H1", "visit": 1, "restops": 0,
              "host_run_ids": [], "write_after_stop": None, "machine_messages": 0, "resolved": [], "requested_by": "supply",
              "wait_since": "2026-09-25T18:27:21.000Z", "question_source": "supply_doubt"}
    supply = _supply_status_view()
    asked = _run_summary(cache, _index(), status, supply=supply, resume_mode=False)
    assert asked["stopped"] is True and asked["stop"]["question_id"] == "supply-1"
    assert asked["question"] == {"question_id": "supply-1", "source": "supply_doubt", "state": "WAITING", "delivered_at": None, "opened_at": OPENED_AT, "menu_file": "menu.supply-1.txt"}
    assert asked["supply"] == supply and asked["resume_mode"] is False
    keys = list(asked)
    assert keys.index("question") == keys.index("stop") + 1 and keys.index("supply") == keys.index("question") + 1 and "resume_mode" in keys
    closed = {"open": False, "stop_id": None, "state": None, "gate": None, "resolved": [], "requested_by": None, "wait_since": None, "question_source": None}
    waiting = _run_summary(cache, _index(), closed, supply=_supply_status_view("AUTHORIZED", authorized_by="switch", resume_mode=True), resume_mode=True)
    assert waiting["question"] is None and waiting["stopped"] is False and waiting["resume_mode"] is True
    assert waiting["supply"]["state"] == "AUTHORIZED" and waiting["supply"]["authorized_by"] == "switch" and waiting["supply"]["resume_mode"] is True   # passed through


def test_view_shows_the_supply_question_the_wait_and_never_writes(agents_dir: Path, monkeypatch, owned_view_clients):
    if not STOP_STATE.is_file():
        pytest.skip(f"engine without lib/stop_state.py: {ENGINE}")
    if not hasattr(_load_stop_state_by_path(STOP_STATE), "supply_status"):
        pytest.skip(f"engine without supply_status (alpha.104): {ENGINE}")
    target = agents_dir / "demo_agent" / "soulrun_aiap" / "python_tools" / "lib"
    target.mkdir(parents=True)
    shutil.copy(STOP_STATE, target / "stop_state.py")   # the view loads THIS app's module by path, never through sys.path
    monkeypatch.syspath_prepend(str(ENGINE / "python_tools"))   # the switch is read through the engine's own reader
    monkeypatch.setenv(RESUME_ENV, "false")
    client = owned_view_clients(agents_dir=agents_dir)
    # 04 series doc 262 (the incident of doc 261 started in this very test): the startup scan of create_app covered THIS app's engine only
    runtime = client.app.state.soulbot_runtime
    assert runtime.engine_dirs == {"demo_agent": (agents_dir / "demo_agent" / "soulrun_aiap").resolve()} and runtime.startup_scan["engines"] == ["demo_agent"]
    # doc 262 A2: this app's session journal is the fresh, empty one under <agents_dir>/data - so the fixture's RUNNING cache 3 (which the
    # scan of the incident asked a restart question) is skipped, and not a byte of it is written (no lifecycle, no menu, no mark)
    skipped = [s for s in runtime.startup_scan["skipped"] if s.get("cache") == "3"]
    assert [s["reason"] for s in skipped] == ["not_in_session_journal"] and skipped[0]["session_id"] == SESSION and skipped[0]["journal"] is None
    assert runtime.startup_scan["journal"] == {"demo_agent": {"status": "ok", "interrupted_sessions": 0}} and runtime.startup_scan["questions"] == []
    assert not (agents_dir / "demo_agent" / "soulrun_aiap" / ".execution_cache" / "3" / "_host_lifecycle.json").exists()
    assert not (agents_dir / "demo_agent" / "soulrun_aiap" / ".execution_cache" / "3" / "_public" / "menu.restart-1.txt").exists()
    cache = _with_supply_question(agents_dir)
    lifecycle = cache / "_host_lifecycle.json"
    sha = hashlib.sha256(lifecycle.read_bytes()).hexdigest()
    run = client.get(RUNS_URL).json()[0]
    assert run["stopped"] is True and run["run_state"] == "RUNNING" and run["stop"]["question_id"] == "supply-1"
    assert run["question"] == {"question_id": "supply-1", "source": "supply_doubt", "state": "WAITING", "delivered_at": None, "opened_at": OPENED_AT, "menu_file": "menu.supply-1.txt"}
    assert run["supply"]["state"] == "ASKED" and run["supply"]["question_id"] == "supply-1" and run["supply"]["reset_at"] == RESET_AT
    assert run["supply"]["authorized_by"] is None and run["supply"]["resume_mode"] is False and run["resume_mode"] is False
    view = client.get(VIEW_URL).json()
    assert view["run"]["question"]["question_id"] == "supply-1" and view["run"]["supply"]["state"] == "ASKED"
    menu = next(b for b in view["blocks"] if b["question_id"] == "supply-1")
    assert menu["kind"] == "menu" and menu["file"] == "_public/menu.supply-1.txt" and menu["gate_state"] == "WAITING_USER" and menu["node"] == "Mod/helper.H1"
    asked_etag = view["etag"]
    again = client.get(VIEW_URL, params={"since": asked_etag}).json()
    assert again["unchanged"] is True and hashlib.sha256(lifecycle.read_bytes()).hexdigest() == sha   # two reads, no write
    # the human said continue: the question is resolved, the wait is authorized; the switch flipped meanwhile shows as the mode now
    lifecycle.write_text(json.dumps(_answered_lifecycle("continue"), ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv(RESUME_ENV, "true")
    run = client.get(RUNS_URL).json()[0]
    assert run["stopped"] is False and run["stop"] is None and run["question"] is None and run["resume_mode"] is True
    assert run["supply"]["state"] == "AUTHORIZED" and run["supply"]["authorized_by"] == "human:supply-1" and run["supply"]["resume_mode"] is False
    assert run["supply"]["probe"]["next_at"] == "2026-09-25T18:50:30.000Z" and run["supply"]["history"] == 0
    view = client.get(VIEW_URL).json()
    assert next(b for b in view["blocks"] if b["question_id"] == "supply-1")["gate_state"] == "ANSWERED" and view["etag"] != asked_etag
    authorized_etag = view["etag"]
    # the switch's own wait (mode true): no question ever, the record says who authorized
    lifecycle.write_text(json.dumps({"session_id": SESSION, "trace_id": "t-1-abc", "supply": _supply_record("AUTHORIZED", authorized_by="switch", resume_mode=True)}, ensure_ascii=False), encoding="utf-8")
    run = client.get(RUNS_URL).json()[0]
    assert run["question"] is None and run["supply"]["authorized_by"] == "switch" and run["supply"]["resume_mode"] is True and run["supply"]["question_id"] == "supply-1"
    assert client.get(VIEW_URL).json()["etag"] not in (asked_etag, authorized_etag)
    # ended by the human: the menu block reads TERMINATED
    ended = _answered_lifecycle("end_run", supply_state="ENDED")
    lifecycle.write_text(json.dumps(ended, ensure_ascii=False), encoding="utf-8")
    view = client.get(VIEW_URL).json()
    assert next(b for b in view["blocks"] if b["question_id"] == "supply-1")["gate_state"] == "TERMINATED" and view["run"]["supply"]["state"] == "ENDED"
    assert hashlib.sha256(lifecycle.read_bytes()).hexdigest() == hashlib.sha256(json.dumps(ended, ensure_ascii=False).encode("utf-8")).hexdigest()


def test_run_summary_resume_mode_is_none_without_the_engine_reader(agents_dir: Path, monkeypatch, owned_view_clients):
    real = _importlib.import_module

    def failing(name, *args, **kwargs):
        if name == "prepare_cache":
            raise ImportError("no engine on this host")
        return real(name, *args, **kwargs)

    monkeypatch.setattr(_engine_view.importlib, "import_module", failing)
    assert _engine_view._resume_mode() is None
    client = owned_view_clients(agents_dir=agents_dir)
    run = client.get(RUNS_URL).json()[0]
    assert run["resume_mode"] is None and run["question"] is None
    monkeypatch.setattr(_engine_view.importlib, "import_module", real)
    monkeypatch.syspath_prepend(str(ENGINE / "python_tools"))
    for raw, expected in (("false", False), ("true", True), ("0", False)):
        monkeypatch.setenv(RESUME_ENV, raw)
        assert _engine_view._resume_mode() is expected, raw


def test_view_without_supply_status_reports_no_supply(agents_dir: Path, owned_view_clients):
    """an engine whose lib/stop_state.py has no supply_status (alpha.104): the wait is invisible, the question too"""
    target = agents_dir / "demo_agent" / "soulrun_aiap" / "python_tools" / "lib"
    target.mkdir(parents=True)
    (target / "stop_state.py").write_text(
        'OPEN_STATES = ("OPEN", "JUDGING", "GATED", "HANDOVER")\n'
        'def stop_status(cache_dir):\n'
        '    return {"open": False, "stop_id": None, "state": None, "gate": None, "gate_delivered": False, "resolved": []}\n', encoding="utf-8")
    client = owned_view_clients(agents_dir=agents_dir)
    _with_supply_question(agents_dir)
    run = client.get(RUNS_URL).json()[0]
    assert run["supply"] is None and run["question"] is None and run["stopped"] is False
    assert next(b for b in client.get(VIEW_URL).json()["blocks"] if b["question_id"] == "supply-1")["gate_state"] == "RESOLVED"
