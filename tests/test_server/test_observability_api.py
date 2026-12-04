"""Tests for /observability/* endpoints.

Covers:
- GET /observability/health (file missing / empty / populated)
- GET /observability/traces (filter by status + limit)
- GET /observability/spans/{trace_id} (404 for unknown, sorted by start_time)
"""
from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from httpx2 import ASGITransport, AsyncClient

from soulbot.server import api_server
from soulbot.server.api_server import create_app


def _span(*, trace_id: str, span_id: str, name: str = "demo",
          start_ns: int = 1_000_000_000, duration_ns: int = 100_000_000,
          status: str = "OK", parent_id: str | None = None,
          attrs: dict | None = None, events: list | None = None) -> dict:
    return {
        "name": name,
        "context": {"trace_id": trace_id, "span_id": span_id},
        "parent_id": parent_id,
        "start_time": start_ns,
        "end_time": start_ns + duration_ns,
        "status": {"status_code": status, "description": ""},
        "attributes": attrs or {},
        "events": events or [],
    }


@pytest.fixture
def agents_dir(tmp_path: Path) -> Path:
    """Mimic real layout: tmp_path/data/_spans.jsonl + minimal agent."""
    (tmp_path / "data").mkdir()
    agent_dir = tmp_path / "demo_agent"
    agent_dir.mkdir()
    (agent_dir / "agent.py").write_text(
        'from soulbot.agents import LlmAgent\n'
        'root_agent = LlmAgent(name="demo_agent", model="test")\n',
        encoding="utf-8",
    )
    return tmp_path


@pytest.fixture
def client(agents_dir: Path) -> TestClient:
    app = create_app(agents_dir=agents_dir)
    return TestClient(app)


def _write_spans(agents_dir: Path, spans: list[dict]) -> Path:
    spans_file = agents_dir / "data" / "_spans.jsonl"
    spans_file.write_text(
        "\n".join(json.dumps(s) for s in spans) + "\n",
        encoding="utf-8",
    )
    return spans_file


def test_observability_reads_host_path_after_agent_environment_changes(agents_dir, monkeypatch):
    host_file = _write_spans(agents_dir, [_span(trace_id="host", span_id="host")])
    alternate_file = host_file.with_name("alternate.jsonl")
    alternate_file.write_text(
        json.dumps(_span(trace_id="alternate", span_id="alternate")) + "\n", encoding="utf-8"
    )
    monkeypatch.chdir(agents_dir)
    monkeypatch.setenv("SOULBOT_SPANS_FILE", "data/_spans.jsonl")
    app = create_app(agents_dir=agents_dir)
    explicit_app = create_app(agents_dir=agents_dir, observability_spans_file=alternate_file)

    monkeypatch.setenv("SOULBOT_SPANS_FILE", str(alternate_file))
    with TestClient(app) as client:
        assert client.get("/observability/health").json()["spans_file"] == "data/_spans.jsonl"
        assert [trace["trace_id"] for trace in client.get("/observability/traces").json()] == ["host"]
        assert client.get("/observability/spans/alternate").status_code == 404

    monkeypatch.setenv("SOULBOT_SPANS_FILE", str(host_file))
    with TestClient(explicit_app) as client:
        assert [trace["trace_id"] for trace in client.get("/observability/traces").json()] == ["alternate"]


# --- /observability/health ----------------------------------------------

class TestObservabilityHealth:
    def test_no_spans_file(self, client: TestClient):
        resp = client.get("/observability/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["exists"] is False
        assert body["spans_file"] == "data/_spans.jsonl"

    def test_with_spans(self, client: TestClient, agents_dir: Path):
        _write_spans(agents_dir, [
            _span(trace_id="t1", span_id="s1"),
            _span(trace_id="t1", span_id="s2", parent_id="s1"),
            _span(trace_id="t2", span_id="s3"),
        ])
        resp = client.get("/observability/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["exists"] is True
        assert body["spans_file"] == "data/_spans.jsonl"
        assert str(agents_dir) not in resp.text
        assert body["span_count"] == 3
        assert body["trace_count"] == 2
        assert body["size_bytes"] > 0


# --- /observability/traces ----------------------------------------------

class TestObservabilityTraces:
    def test_empty_when_no_file(self, client: TestClient):
        resp = client.get("/observability/traces")
        assert resp.status_code == 200
        assert resp.json() == []

    def test_aggregates_by_trace_id(self, client: TestClient, agents_dir: Path):
        _write_spans(agents_dir, [
            _span(trace_id="t1", span_id="root", name="invoke_agent",
                  attrs={"gen_ai.agent.name": "demo_agent",
                         "gen_ai.request.model": "claude-acp/sonnet-4.5"}),
            _span(trace_id="t1", span_id="child", parent_id="root",
                  name="command msg.send"),
            _span(trace_id="t2", span_id="other", name="invoke_agent"),
        ])
        resp = client.get("/observability/traces")
        traces = resp.json()
        assert len(traces) == 2
        t1 = next(t for t in traces if t["trace_id"] == "t1")
        assert t1["span_count"] == 2
        assert t1["root_name"] == "invoke_agent"
        assert "demo_agent" in t1["agents"]
        assert "claude-acp/sonnet-4.5" in t1["models"]

    def test_duration_covers_complete_trace_window(
        self, client: TestClient, agents_dir: Path,
    ):
        _write_spans(agents_dir, [
            _span(
                trace_id="t1", span_id="first", start_ns=1_000_000_000,
                duration_ns=100_000_000,
            ),
            _span(
                trace_id="t1", span_id="second", start_ns=1_900_000_000,
                duration_ns=100_000_000, parent_id="first",
            ),
        ])

        trace = client.get("/observability/traces").json()[0]

        assert trace["duration_ms"] == 1000.0

    def test_non_finite_timestamps_are_sanitized(
        self, client: TestClient, agents_dir: Path,
    ):
        span = _span(trace_id="nonfinite", span_id="s1")
        span["start_time"] = float("nan")
        span["end_time"] = float("inf")
        _write_spans(agents_dir, [span])

        traces_response = client.get("/observability/traces")
        spans_response = client.get("/observability/spans/nonfinite")

        assert traces_response.status_code == 200
        assert traces_response.json()[0]["duration_ms"] == 0.0
        assert spans_response.status_code == 200
        assert spans_response.json()[0]["start_time"] is None
        assert spans_response.json()[0]["end_time"] is None

    def test_extreme_timestamps_and_wrong_dimension_types_do_not_break_api(
        self,
        client: TestClient,
        agents_dir: Path,
    ):
        span = _span(trace_id="extreme", span_id="s1")
        span["start_time"] = -1e308
        span["end_time"] = 1e308
        span["attributes"] = {
            "gen_ai.agent.name": 7,
            "gen_ai.request.model": False,
        }
        _write_spans(agents_dir, [span])

        response = client.get("/observability/traces")

        assert response.status_code == 200
        trace = response.json()[0]
        assert trace["duration_ms"] == 0.0
        assert trace["agents"] == []
        assert trace["models"] == []

    def test_filter_by_status_error(self, client: TestClient, agents_dir: Path):
        _write_spans(agents_dir, [
            _span(trace_id="t-ok", span_id="s1", status="OK"),
            _span(trace_id="t-err", span_id="s2", status="ERROR"),
        ])
        resp = client.get("/observability/traces?status=ERROR")
        traces = resp.json()
        assert len(traces) == 1
        assert traces[0]["trace_id"] == "t-err"
        assert traces[0]["has_error"] is True

    def test_filter_by_status_ok(self, client: TestClient, agents_dir: Path):
        _write_spans(agents_dir, [
            _span(trace_id="t-ok", span_id="s1", status="OK"),
            _span(trace_id="t-err", span_id="s2", status="ERROR"),
        ])
        resp = client.get("/observability/traces?status=OK")
        traces = resp.json()
        assert len(traces) == 1
        assert traces[0]["trace_id"] == "t-ok"

    def test_limit(self, client: TestClient, agents_dir: Path):
        _write_spans(agents_dir, [
            _span(trace_id=f"t{i}", span_id=f"s{i}",
                  start_ns=1_000_000_000 + i * 1000)
            for i in range(20)
        ])
        resp = client.get("/observability/traces?limit=5")
        assert len(resp.json()) == 5

    @pytest.mark.asyncio
    async def test_cancelled_read_holds_cache_lock_until_worker_finishes(
        self,
        agents_dir: Path,
        monkeypatch,
    ):
        _write_spans(agents_dir, [_span(trace_id="t1", span_id="s1")])
        original_reader = api_server.read_spans_jsonl
        started = threading.Event()
        release = threading.Event()
        state_lock = threading.Lock()
        calls = 0
        active = 0
        peak_active = 0

        def blocked_reader(*args, **kwargs):
            nonlocal calls, active, peak_active
            with state_lock:
                calls += 1
                active += 1
                peak_active = max(peak_active, active)
                started.set()
            try:
                if not release.wait(timeout=2):
                    raise TimeoutError("test did not release span reader")
                return original_reader(*args, **kwargs)
            finally:
                with state_lock:
                    active -= 1

        monkeypatch.setattr(api_server, "read_spans_jsonl", blocked_reader)
        app = create_app(agents_dir=agents_dir, dev_ui=False)
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            first = asyncio.create_task(client.get("/observability/traces"))
            assert await asyncio.to_thread(started.wait, 1)
            first.cancel()
            second = asyncio.create_task(client.get("/observability/traces"))
            await asyncio.sleep(0.03)
            with state_lock:
                assert calls == 1
                assert active == 1
                assert peak_active == 1

            release.set()
            with pytest.raises(asyncio.CancelledError):
                await first
            response = await second

        assert response.status_code == 200
        assert calls == 2
        assert peak_active == 1


class TestACPConnectionPools:
    def test_returns_allowlisted_runtime_diagnostics(
        self, client: TestClient, monkeypatch
    ):
        from soulbot.models.acp_llm import ACPLlm

        expected = [{
            "pool_ref": "abc123",
            "provider": "claude",
            "model": "claude-acp/sonnet",
            "status": "ok",
            "state": {"active": 1},
            "counters": {"created_total": 2},
            "policy": {"pool_size": 5, "timeout_prompt": 21600},
        }]
        monkeypatch.setattr(
            ACPLlm,
            "get_pool_diagnostics",
            classmethod(lambda cls: expected),
        )

        resp = client.get("/observability/acp-pools")

        assert resp.status_code == 200
        assert resp.json() == expected


class TestSessionRunObservability:
    def test_returns_content_free_run_journal_health(self, client: TestClient):
        resp = client.get("/observability/session-runs")

        assert resp.status_code == 200
        payload = resp.json()
        assert payload["writer_mode"] == "cross_loop_serialized_connection"
        assert payload["write_queue_depth"] == 0
        assert payload["run_count"] == 0
        assert payload["event_count"] == 0
        assert "db_path" not in payload
        assert "session_id" not in payload


# --- /observability/spans/{trace_id} ------------------------------------

class TestObservabilitySpansByTrace:
    def test_404_when_no_file(self, client: TestClient):
        resp = client.get("/observability/spans/nonexistent")
        assert resp.status_code == 404

    def test_404_unknown_trace(self, client: TestClient, agents_dir: Path):
        _write_spans(agents_dir, [_span(trace_id="t1", span_id="s1")])
        resp = client.get("/observability/spans/unknown")
        assert resp.status_code == 404

    def test_returns_sorted_by_start_time(self, client: TestClient, agents_dir: Path):
        _write_spans(agents_dir, [
            _span(trace_id="t1", span_id="b", start_ns=2_000_000_000),
            _span(trace_id="t1", span_id="a", start_ns=1_000_000_000),
            _span(trace_id="t1", span_id="c", start_ns=3_000_000_000),
            _span(trace_id="other", span_id="x"),
        ])
        resp = client.get("/observability/spans/t1")
        spans = resp.json()
        assert len(spans) == 3
        assert [s["context"]["span_id"] for s in spans] == ["a", "b", "c"]

    def test_returns_events_intact(self, client: TestClient, agents_dir: Path):
        _write_spans(agents_dir, [
            _span(trace_id="t1", span_id="s1", events=[
                {"name": "security.injection.suspected",
                 "attributes": {"soulbot.security.preview": "..."}},
            ]),
        ])
        resp = client.get("/observability/spans/t1")
        spans = resp.json()
        assert spans[0]["events"][0]["name"] == "security.injection.suspected"
        assert "soulbot.security.preview" not in spans[0]["events"][0]["attributes"]
