"""API-level tests for non-blocking and serialized Store operations."""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from httpx2 import ASGITransport, AsyncClient

from soulbot.agents import BaseAgent
from soulbot.server import api_server
from soulbot.server.api_server import create_app
from soulbot.sessions import InMemorySessionService


class _StoreAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        if False:
            yield ctx


def _make_app(tmp_path):
    (tmp_path / "greeter").mkdir(exist_ok=True)
    return create_app(
        agents_dir=tmp_path,
        agents={"greeter": _StoreAgent(name="greeter")},
        session_service=InMemorySessionService(),
        dev_ui=False,
    )


@pytest.mark.asyncio
async def test_default_repository_is_aixpstore(tmp_path):
    app = _make_app(tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.get("/aiap-store/repos")
        remove = await client.post(
            "/aiap-store/repos/remove", json={"repo": "AIXP-Labs/AIXPStore"},
        )

    assert response.json() == ["AIXP-Labs/AIXPStore"]
    assert remove.status_code == 400
    assert not (tmp_path / "aiap_store_repos.json").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("endpoint", "directory"),
    [("/aiap-store/programs", "aiap_store"), ("/aisp-store/skills", "aisp_store")],
)
async def test_default_repository_used_for_catalog(tmp_path, monkeypatch, endpoint, directory):
    requested = []

    def fake_fetch(url, **kwargs):
        requested.append(url)
        return []

    monkeypatch.setattr(api_server, "fetch_json", fake_fetch)
    app = _make_app(tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.get(endpoint)

    assert response.status_code == 200
    assert requested == [f"https://api.github.com/repos/AIXP-Labs/AIXPStore/contents/{directory}"]


@pytest.mark.asyncio
async def test_default_repository_keeps_custom_repositories(tmp_path):
    config = tmp_path / "aiap_store_repos.json"
    original = '["owner/custom"]\n'
    config.write_text(original, encoding="utf-8")
    app = _make_app(tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.get("/aiap-store/repos")

    assert response.json() == ["AIXP-Labs/AIXPStore", "owner/custom"]
    assert config.read_text(encoding="utf-8") == original


@pytest.mark.asyncio
async def test_listing_network_work_runs_off_event_loop(tmp_path, monkeypatch):
    event_loop_thread = threading.get_ident()
    worker_threads: list[int] = []

    def fake_fetch_json(*args, **kwargs):
        worker_threads.append(threading.get_ident())
        return []

    monkeypatch.setattr(api_server, "fetch_json", fake_fetch_json)
    app = _make_app(tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get("/aiap-store/programs?repo=owner/repo")

    assert response.status_code == 200
    assert response.json() == []
    assert worker_threads and worker_threads[0] != event_loop_thread


@pytest.mark.asyncio
async def test_invalid_repo_is_rejected_before_network(tmp_path, monkeypatch):
    def fail_fetch(*args, **kwargs):
        raise AssertionError("network must not be called")

    monkeypatch.setattr(api_server, "fetch_json", fail_fetch)
    app = _make_app(tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get("/aiap-store/programs?repo=owner/repo%3Fx=1")

    assert response.status_code == 400


@pytest.mark.asyncio
async def test_remote_unsafe_package_name_is_filtered(tmp_path, monkeypatch):
    monkeypatch.setattr(
        api_server,
        "fetch_json",
        lambda *a, **k: [{"type": "dir", "name": "../evil_aiap"}],
    )
    app = _make_app(tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get("/aiap-store/programs?repo=owner/repo")

    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.asyncio
async def test_nonfinite_remote_quality_score_is_not_exposed(tmp_path, monkeypatch):
    monkeypatch.setattr(
        api_server,
        "fetch_json",
        lambda *args, **kwargs: [{"type": "dir", "name": "demo_aiap"}],
    )
    monkeypatch.setattr(
        api_server,
        "fetch_text",
        lambda *args, **kwargs: "---\nquality:\n  weighted_score: .inf\n---\n",
    )
    app = _make_app(tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get("/aiap-store/programs?repo=owner/repo")

    assert response.status_code == 200
    assert response.json()[0]["quality_score"] == 0.0


@pytest.mark.asyncio
async def test_concurrent_download_is_serialized_and_not_overwritten(tmp_path, monkeypatch):
    calls = 0
    worker_threads: list[int] = []

    def fake_download(api_url, dest, *, allowed_root, overwrite, logger):
        nonlocal calls
        calls += 1
        worker_threads.append(threading.get_ident())
        time.sleep(0.05)
        dest.mkdir(parents=True)
        (dest / "main.aisop.json").write_text("[]", encoding="utf-8")
        return 1

    monkeypatch.setattr(api_server, "download_store_dir", fake_download)
    app = _make_app(tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        first, second = await asyncio.gather(
            client.post("/aiap-store/download", json={"program": "demo_aiap"}),
            client.post("/aiap-store/download", json={"program": "demo_aiap"}),
        )

    assert sorted([first.status_code, second.status_code]) == [200, 409]
    assert calls == 1
    assert worker_threads and worker_threads[0] != threading.get_ident()


@pytest.mark.asyncio
async def test_cancelled_download_holds_package_lock_until_worker_finishes(
    tmp_path,
    monkeypatch,
):
    download_started = threading.Event()
    allow_download = threading.Event()
    copy_started = threading.Event()

    def blocked_download(api_url, dest, *, allowed_root, overwrite, logger):
        download_started.set()
        if not allow_download.wait(timeout=2):
            raise TimeoutError("test did not release download")
        dest.mkdir(parents=True)
        (dest / "main.aisop.json").write_text("[]", encoding="utf-8")
        return 1

    def fake_copy(source, dest, *, allowed_source_root, allowed_dest_root):
        copy_started.set()
        dest.mkdir(parents=True)
        return 1

    source = tmp_path / "aiap_store" / "local_aiap"
    source.mkdir(parents=True)
    monkeypatch.setattr(api_server, "download_store_dir", blocked_download)
    monkeypatch.setattr(api_server, "copy_local_package_dir", fake_copy)
    app = _make_app(tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        download = asyncio.create_task(
            client.post("/aiap-store/download", json={"program": "remote_aiap"})
        )
        assert await asyncio.to_thread(download_started.wait, 1)
        download.cancel()
        install = asyncio.create_task(
            client.post(
                "/agents/greeter/aisops/add-from-library",
                json={"group": "local_aiap"},
            )
        )
        await asyncio.sleep(0.03)
        assert copy_started.is_set() is False

        allow_download.set()
        with pytest.raises(asyncio.CancelledError):
            await download
        installed = await install

    assert installed.status_code == 200
    assert copy_started.is_set()


@pytest.mark.asyncio
async def test_cancelled_listing_keeps_fetch_slot_until_worker_finishes(
    tmp_path,
    monkeypatch,
):
    loop = asyncio.get_running_loop()
    # The executor must be able to run a ninth fetch if the Store limit fails,
    # even when the test runner provides fewer threads by default.
    loop.set_default_executor(ThreadPoolExecutor(max_workers=9))
    lock = threading.Lock()
    all_slots_started = asyncio.Event()
    ninth_attempted = asyncio.Event()
    allow_fetches = threading.Event()
    active = 0
    peak_active = 0
    ninth_waited_for_slot = False

    class ObservedSemaphore(asyncio.Semaphore):
        attempts = 0

        async def acquire(self):
            nonlocal ninth_waited_for_slot
            self.attempts += 1
            if self.attempts == 9:
                ninth_waited_for_slot = self.locked()
                ninth_attempted.set()
            return await super().acquire()

    def blocked_fetch(*args, **kwargs):
        nonlocal active, peak_active
        with lock:
            active += 1
            peak_active = max(peak_active, active)
            if active == 8:
                loop.call_soon_threadsafe(all_slots_started.set)
        try:
            allow_fetches.wait()
            return []
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(api_server, "fetch_json", blocked_fetch)
    with monkeypatch.context() as setup:
        setup.setattr(asyncio, "Semaphore", ObservedSemaphore)
        app = _make_app(tmp_path)

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        requests = [
            asyncio.create_task(
                client.get(f"/aiap-store/programs?repo=owner/repo-{index}")
            )
            for index in range(8)
        ]
        try:
            await asyncio.wait_for(all_slots_started.wait(), timeout=5)
            requests[0].cancel()
            done, _ = await asyncio.wait({requests[0]}, timeout=5)
            assert requests[0] in done, 'cancelled listing did not return before its fetch'
            with pytest.raises(asyncio.CancelledError):
                await requests[0]

            requests.append(asyncio.create_task(
                client.get("/aiap-store/programs?repo=owner/repo-nine")
            ))
            await asyncio.wait_for(ninth_attempted.wait(), timeout=5)
            assert ninth_waited_for_slot
            with lock:
                assert active == peak_active == 8
            allow_fetches.set()
            responses = await asyncio.gather(*requests[1:])
        finally:
            allow_fetches.set()
            await asyncio.gather(*requests, return_exceptions=True)

    assert all(response.status_code == 200 for response in responses)
    assert peak_active == 8


@pytest.mark.asyncio
async def test_same_repo_listing_uses_one_shared_fetch(tmp_path, monkeypatch):
    fetch_started = threading.Event()
    allow_fetch = threading.Event()
    calls = 0

    def blocked_fetch(*args, **kwargs):
        nonlocal calls
        calls += 1
        fetch_started.set()
        if not allow_fetch.wait(timeout=2):
            raise TimeoutError("test did not release Store fetch")
        return []

    monkeypatch.setattr(api_server, "fetch_json", blocked_fetch)
    app = _make_app(tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        first = asyncio.create_task(
            client.get("/aiap-store/programs?repo=owner/shared")
        )
        assert await asyncio.to_thread(fetch_started.wait, 1)
        second = asyncio.create_task(
            client.get("/aiap-store/programs?repo=owner/shared")
        )
        await asyncio.sleep(0.03)

        assert calls == 1
        allow_fetch.set()
        responses = await asyncio.gather(first, second)

    assert [response.status_code for response in responses] == [200, 200]
    assert calls == 1


@pytest.mark.asyncio
async def test_cancelled_listing_does_not_cancel_shared_fetch(tmp_path, monkeypatch):
    fetch_started = threading.Event()
    allow_fetch = threading.Event()
    calls = 0

    def blocked_fetch(*args, **kwargs):
        nonlocal calls
        calls += 1
        fetch_started.set()
        if not allow_fetch.wait(timeout=2):
            raise TimeoutError("test did not release Store fetch")
        return []

    monkeypatch.setattr(api_server, "fetch_json", blocked_fetch)
    app = _make_app(tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        first = asyncio.create_task(
            client.get("/aiap-store/programs?repo=owner/shared")
        )
        assert await asyncio.to_thread(fetch_started.wait, 1)
        second = asyncio.create_task(
            client.get("/aiap-store/programs?repo=owner/shared")
        )
        first.cancel()
        await asyncio.sleep(0.03)

        assert calls == 1
        allow_fetch.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        response = await second

    assert response.status_code == 200
    assert response.json() == []
    assert calls == 1


@pytest.mark.asyncio
async def test_store_listing_cache_is_lru_bounded(tmp_path, monkeypatch):
    calls: dict[str, int] = {}

    def fake_fetch(url, *args, **kwargs):
        calls[url] = calls.get(url, 0) + 1
        return []

    monkeypatch.setattr(api_server, "MAX_STORE_CACHE_ENTRIES", 2)
    monkeypatch.setattr(api_server, "fetch_json", fake_fetch)
    app = _make_app(tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        for repo in ("owner/one", "owner/two", "owner/one", "owner/three", "owner/two"):
            response = await client.get(f"/aiap-store/programs?repo={repo}")
            assert response.status_code == 200

    one_url = api_server.github_urls("owner/one")[0]
    two_url = api_server.github_urls("owner/two")[0]
    three_url = api_server.github_urls("owner/three")[0]
    assert calls == {one_url: 1, two_url: 2, three_url: 1}


@pytest.mark.asyncio
async def test_store_listing_inflight_registry_is_bounded(tmp_path, monkeypatch):
    fetch_started = threading.Event()
    allow_fetch = threading.Event()

    def blocked_fetch(*args, **kwargs):
        fetch_started.set()
        if not allow_fetch.wait(timeout=2):
            raise TimeoutError("test did not release Store fetch")
        return []

    monkeypatch.setattr(api_server, "MAX_STORE_INFLIGHT_LISTINGS", 1)
    monkeypatch.setattr(api_server, "fetch_json", blocked_fetch)
    app = _make_app(tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        first = asyncio.create_task(
            client.get("/aiap-store/programs?repo=owner/one")
        )
        assert await asyncio.to_thread(fetch_started.wait, 1)
        overloaded = await client.get("/aiap-store/programs?repo=owner/two")
        allow_fetch.set()
        completed = await first

    assert overloaded.status_code == 503
    assert completed.status_code == 200


@pytest.mark.asyncio
async def test_store_listing_deadline_returns_before_blocking_worker_finishes(
    tmp_path,
    monkeypatch,
):
    from types import SimpleNamespace

    normal_listing_seconds = api_server.MAX_STORE_LISTING_SECONDS
    limits = SimpleNamespace()

    def mutable_test_limits(**values):
        # Only this test switches from injected timeout to normal recovery.
        vars(limits).update(values)
        return limits

    monkeypatch.setattr(api_server, "StoreRouteLimits", mutable_test_limits)
    loop = asyncio.get_running_loop()
    fetch_started = asyncio.Event()
    allow_fetch = threading.Event()
    fetch_finished = threading.Event()
    calls = 0

    def blocked_fetch(*args, **kwargs):
        nonlocal calls
        calls += 1
        loop.call_soon_threadsafe(fetch_started.set)
        try:
            if not allow_fetch.wait(timeout=30):
                raise TimeoutError("test did not release Store fetch")
            return []
        finally:
            fetch_finished.set()

    monkeypatch.setattr(api_server, "MAX_STORE_LISTING_SECONDS", 0.05)
    monkeypatch.setattr(api_server, "MAX_STORE_INFLIGHT_LISTINGS", 1)
    monkeypatch.setattr(api_server, "fetch_json", blocked_fetch)
    app = _make_app(tmp_path)
    response_statuses = asyncio.Queue()

    async def observe_completed_response(scope, receive, send):
        status = None

        async def observe(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                assert status is not None
                response_statuses.put_nowait(status)

        await app(scope, receive, observe)

    async with AsyncClient(
        transport=ASGITransport(app=observe_completed_response),
        base_url="http://test",
    ) as client:
        requests = []

        def start_listing(repo):
            requests.append(
                asyncio.create_task(client.get("/aiap-store/programs", params={"repo": repo}))
            )

        try:
            start_listing("owner/slow")
            await asyncio.wait_for(fetch_started.wait(), timeout=5)
            start_listing("owner/slow")

            # Check the completed response bodies while the worker is blocked.
            # HTTPX waits for the entire ASGI app, including middleware teardown.
            assert await asyncio.wait_for(response_statuses.get(), timeout=5) == 504
            assert await asyncio.wait_for(response_statuses.get(), timeout=5) == 504
            start_listing("owner/slow")
            assert await asyncio.wait_for(response_statuses.get(), timeout=5) == 504
            start_listing("owner/other")
            assert await asyncio.wait_for(response_statuses.get(), timeout=5) == 503
            assert calls == 1
            assert not fetch_finished.is_set()

            allow_fetch.set()
            limits.listing_seconds = normal_listing_seconds
            responses = await asyncio.wait_for(asyncio.gather(*requests), timeout=5)
            assert [response.status_code for response in responses] == [504, 504, 504, 503]

            for _ in range(50):
                replacement = await asyncio.wait_for(
                    client.get("/aiap-store/programs?repo=owner/other"),
                    timeout=1,
                )
                if replacement.status_code != 503:
                    break
                await asyncio.sleep(0.01)
        finally:
            allow_fetch.set()
            for request in requests:
                if not request.done():
                    request.cancel()
            await asyncio.gather(*requests, return_exceptions=True)

    assert replacement.status_code == 200
    assert calls == 2


@pytest.mark.asyncio
async def test_cache_invalidation_fences_out_older_listing_write(tmp_path, monkeypatch):
    fetch_started = threading.Event()
    replacement_fetch_started = threading.Event()
    allow_fetch = threading.Event()
    calls = 0

    def blocked_first_fetch(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            fetch_started.set()
            if not allow_fetch.wait(timeout=2):
                raise TimeoutError("test did not release Store fetch")
        else:
            replacement_fetch_started.set()
        return []

    def fake_download(api_url, dest, *, allowed_root, overwrite, logger):
        dest.mkdir(parents=True)
        (dest / "main.aisop.json").write_text("[{}]", encoding="utf-8")
        return 1

    monkeypatch.setattr(api_server, "fetch_json", blocked_first_fetch)
    monkeypatch.setattr(api_server, "download_store_dir", fake_download)
    app = _make_app(tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        listing = asyncio.create_task(
            client.get("/aiap-store/programs?repo=owner/repo")
        )
        assert await asyncio.to_thread(fetch_started.wait, 1)
        downloaded = await client.post(
            "/aiap-store/download",
            json={"program": "demo_aiap"},
        )
        second_request = asyncio.create_task(
            client.get("/aiap-store/programs?repo=owner/repo")
        )
        replacement_started = await asyncio.to_thread(
            replacement_fetch_started.wait,
            1,
        )
        allow_fetch.set()
        first_listing, second_listing = await asyncio.gather(
            listing,
            second_request,
        )

    assert downloaded.status_code == 200
    assert replacement_started is True
    assert first_listing.status_code == 200
    assert second_listing.status_code == 200
    assert calls == 2


@pytest.mark.asyncio
async def test_aiap_metadata_and_local_version_are_bounded_and_typed(
    tmp_path,
    monkeypatch,
):
    long_text = "x" * 5000
    tools = "\n".join(f"  - name: {long_text}" for _ in range(40))
    metadata = (
        "---\n"
        "name: [not, a, string]\n"
        "version: {not: scalar}\n"
        "pattern: true\n"
        f"summary: {long_text}\n"
        "trust_level:\n"
        "  level: [invalid]\n"
        "tools:\n"
        f"{tools}\n"
        "---\n"
    )
    local = tmp_path / "aiap_store" / "demo_aiap"
    local.mkdir(parents=True)
    (local / "agent_card.json").write_text("[]", encoding="utf-8")

    monkeypatch.setattr(
        api_server,
        "fetch_json",
        lambda *args, **kwargs: [{"type": "dir", "name": "demo_aiap"}],
    )
    monkeypatch.setattr(api_server, "fetch_text", lambda *args, **kwargs: metadata)
    app = _make_app(tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get("/aiap-store/programs?repo=owner/repo")

    assert response.status_code == 200
    program = response.json()[0]
    assert program["name"] == "demo_aiap"
    assert program["version"] == ""
    assert program["pattern"] == ""
    assert program["trust_level"] == ""
    assert program["local_version"] == ""
    assert len(program["summary"]) == api_server.MAX_STORE_SUMMARY_CHARS
    assert len(program["tools"]) == api_server.MAX_STORE_METADATA_LIST_ITEMS
    assert all(
        len(tool) == api_server.MAX_STORE_METADATA_LIST_ITEM_CHARS
        for tool in program["tools"]
    )


@pytest.mark.asyncio
async def test_existing_package_version_read_runs_off_event_loop(tmp_path, monkeypatch):
    event_loop_thread = threading.get_ident()
    worker_threads: list[int] = []
    local = tmp_path / "aiap_store" / "demo_aiap"
    local.mkdir(parents=True)
    (local / "agent_card.json").write_text(
        '{"version":"1.2.3"}',
        encoding="utf-8",
    )
    original_loads = api_server.loads_strict

    def observed_loads(value):
        worker_threads.append(threading.get_ident())
        return original_loads(value)

    monkeypatch.setattr(api_server, "loads_strict", observed_loads)
    app = _make_app(tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/aiap-store/download",
            json={"program": "demo_aiap"},
        )

    assert response.status_code == 409
    assert response.json()["detail"]["local_version"] == "1.2.3"
    assert worker_threads
    assert all(thread_id != event_loop_thread for thread_id in worker_threads)


@pytest.mark.asyncio
async def test_aisp_metadata_and_local_version_are_bounded_and_typed(
    tmp_path,
    monkeypatch,
):
    long_text = "y" * 5000
    local = tmp_path / "aisp_store" / "demo_aisp"
    local.mkdir(parents=True)
    (local / "aisp.aisop.json").write_text(
        '[{"content": []}]',
        encoding="utf-8",
    )

    def fake_fetch(url, *args, **kwargs):
        if url.endswith("/aisp_store"):
            return [{"type": "dir", "name": "demo_aisp"}]
        return [
            {
                "content": {
                    "name": ["invalid"],
                    "version": {"invalid": True},
                    "summary": long_text,
                    "protocol": False,
                }
            },
            {
                "content": {
                    "aisp_contract": {
                        "risk_level": ["invalid"],
                        "invocation": {
                            "when_to_use": [long_text] * 40 + [1, {}],
                        },
                    }
                }
            },
        ]

    monkeypatch.setattr(api_server, "fetch_json", fake_fetch)
    app = _make_app(tmp_path)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get("/aisp-store/skills?repo=owner/repo")

    assert response.status_code == 200
    skill = response.json()[0]
    assert skill["name"] == "demo_aisp"
    assert skill["version"] == ""
    assert skill["protocol"] == ""
    assert skill["risk_level"] == ""
    assert skill["local_version"] == ""
    assert len(skill["summary"]) == api_server.MAX_STORE_SUMMARY_CHARS
    assert len(skill["when_to_use"]) == api_server.MAX_STORE_METADATA_LIST_ITEMS
    assert all(
        len(item) == api_server.MAX_STORE_METADATA_LIST_ITEM_CHARS
        for item in skill["when_to_use"]
    )
