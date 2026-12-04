"""Resource-bound and cancellation tests for local blueprint listings."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

import pytest
from httpx2 import ASGITransport, AsyncClient

from soulbot.agents import BaseAgent
from soulbot.server import api_server
from soulbot.server.api_server import create_app
from soulbot.sessions import InMemorySessionService


class _ScannerAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        if False:
            yield ctx


def _write_aisop(path: Path, name: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps([{"role": "system", "content": {"name": name}}]),
        encoding="utf-8",
    )


def _make_app(tmp_path: Path):
    agent_dir = tmp_path / "scanner_agent"
    (agent_dir / "aiap").mkdir(parents=True, exist_ok=True)
    return create_app(
        agents_dir=tmp_path,
        agents={"scanner_agent": _ScannerAgent(name="scanner_agent")},
        session_service=InMemorySessionService(),
        dev_ui=False,
    )


def test_aisop_scan_caps_files_and_excludes_hidden_trees(tmp_path, monkeypatch):
    root = tmp_path / "aiap"
    for index in range(4):
        _write_aisop(root / f"{index}.aisop.json", f"visible-{index}")
    _write_aisop(root / ".cache" / "hidden.aisop.json", "hidden")
    monkeypatch.setattr(api_server, "MAX_BLUEPRINT_SCAN_FILES", 2)

    results = api_server._scan_aisops(root)

    assert len(results) == 2
    assert all(item["name"] != "hidden" for item in results)
    assert results.truncation_reasons == {"file-count-limit"}


def test_aisop_scan_caps_total_parsed_bytes(tmp_path, monkeypatch):
    root = tmp_path / "aiap"
    first = root / "a.aisop.json"
    second = root / "b.aisop.json"
    _write_aisop(first, "first")
    _write_aisop(second, "second")
    monkeypatch.setattr(
        api_server,
        "MAX_BLUEPRINT_SCAN_TOTAL_BYTES",
        first.stat().st_size,
    )

    results = api_server._scan_aisops(root)

    assert [item["name"] for item in results] == ["first"]
    assert results.truncation_reasons == {"cumulative-byte-limit"}


def test_aisop_scan_caps_directory_entries(tmp_path, monkeypatch):
    root = tmp_path / "aiap"
    for index in range(5):
        _write_aisop(root / f"{index}.aisop.json", f"item-{index}")
    monkeypatch.setattr(api_server, "MAX_BLUEPRINT_SCAN_ENTRIES", 2)

    results = api_server._scan_aisops(root)

    assert len(results) <= 2
    assert results.truncation_reasons == {"entry-count-limit"}


def test_bounded_blueprint_files_preserves_metadata_for_missing_root(tmp_path):
    results = api_server._bounded_blueprint_files(
        tmp_path / "missing",
        pattern="*.aisop.json",
        max_depth=None,
    )

    assert results == []
    assert results.truncation_reasons == set()


@pytest.mark.asyncio
async def test_blueprint_api_reports_versioned_truncation_headers(
    tmp_path,
    monkeypatch,
):
    root = tmp_path / "scanner_agent" / "aiap"
    for index in range(3):
        _write_aisop(root / f"{index}.aisop.json", f"item-{index}")
    monkeypatch.setattr(api_server, "MAX_BLUEPRINT_SCAN_FILES", 1)
    app = _make_app(tmp_path)

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get("/agents/scanner_agent/aisops")

    assert response.status_code == 200
    assert len(response.json()) == 1
    assert response.headers["x-soulbot-scan-metadata-version"] == "1"
    assert response.headers["x-soulbot-scan-truncated"] == "true"
    assert (
        response.headers["x-soulbot-scan-truncation-reasons"]
        == "file-count-limit"
    )


def test_aisop_scan_does_not_traverse_linked_directory(tmp_path):
    root = tmp_path / "aiap"
    root.mkdir()
    outside = tmp_path / "outside"
    _write_aisop(outside / "private.aisop.json", "private")
    try:
        (root / "linked").symlink_to(outside, target_is_directory=True)
    except (NotImplementedError, OSError):
        pytest.skip("directory symlinks are unavailable")

    assert api_server._scan_aisops(root) == []


@pytest.mark.asyncio
async def test_blueprint_scan_runs_off_event_loop(tmp_path, monkeypatch):
    started = threading.Event()
    release = threading.Event()
    worker_threads: list[int] = []

    def blocked_scan(root):
        worker_threads.append(threading.get_ident())
        started.set()
        if not release.wait(timeout=2):
            raise TimeoutError("test did not release scanner")
        return []

    monkeypatch.setattr(api_server, "_scan_aisops", blocked_scan)
    event_loop_thread = threading.get_ident()
    app = _make_app(tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        request = asyncio.create_task(
            client.get("/agents/scanner_agent/aisops")
        )
        assert await asyncio.to_thread(started.wait, 1)
        assert worker_threads == [worker_threads[0]]
        assert worker_threads[0] != event_loop_thread
        release.set()
        response = await request

    assert response.status_code == 200
    assert response.json() == []
    assert response.headers["x-soulbot-scan-truncated"] == "false"


@pytest.mark.asyncio
async def test_cancelled_scan_retains_concurrency_slot(tmp_path, monkeypatch):
    lock = threading.Lock()
    all_slots_started = threading.Event()
    release = threading.Event()
    active = 0
    peak_active = 0

    def blocked_scan(root):
        nonlocal active, peak_active
        with lock:
            active += 1
            peak_active = max(peak_active, active)
            if active == api_server.MAX_BLUEPRINT_SCAN_CONCURRENCY:
                all_slots_started.set()
        try:
            if not release.wait(timeout=2):
                raise TimeoutError("test did not release scanners")
            return []
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(api_server, "_scan_aisops", blocked_scan)
    app = _make_app(tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        requests = [
            asyncio.create_task(client.get("/agents/scanner_agent/aisops"))
            for _ in range(api_server.MAX_BLUEPRINT_SCAN_CONCURRENCY)
        ]
        assert await asyncio.to_thread(all_slots_started.wait, 1)
        requests[0].cancel()
        queued = asyncio.create_task(client.get("/agents/scanner_agent/aisops"))
        await asyncio.sleep(0.03)
        with lock:
            assert active == api_server.MAX_BLUEPRINT_SCAN_CONCURRENCY
            assert peak_active == api_server.MAX_BLUEPRINT_SCAN_CONCURRENCY

        release.set()
        with pytest.raises(asyncio.CancelledError):
            await requests[0]
        responses = await asyncio.gather(*requests[1:], queued)

    assert all(response.status_code == 200 for response in responses)
    assert peak_active == api_server.MAX_BLUEPRINT_SCAN_CONCURRENCY
