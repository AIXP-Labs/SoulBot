"""Tests for FastAPI API Server."""

import asyncio
import base64
import json
from typing import ClassVar
from urllib.parse import quote
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx2 import ASGITransport, AsyncClient

from soulbot.agents import BaseAgent
from soulbot.bus.event_bus import EventBus
from soulbot.bus.events import BusEvent
from soulbot.events.event import Content, Event, Part, ProviderReasoningDelta
from soulbot.history import InMemoryChatHistoryService, SqliteChatHistoryService
from soulbot.models.base_llm import BaseLlm
from soulbot.models.acp_llm import ACPLlm
from soulbot.models.llm_request import LlmResponse
from soulbot.models.registry import ModelRegistry
from soulbot.runs import RunStatus, SessionKey, SessionRunManager, SQLiteRunStore
from soulbot.server.api_server import MAX_API_REQUEST_BYTES, create_app
from soulbot.sessions import DatabaseSessionService, InMemorySessionService

import importlib as _importlib
import shutil as _shutil
import sys as _sys
import time as _time
from datetime import datetime as _datetime, timedelta as _timedelta, timezone as _timezone
from pathlib import Path as _Path
from types import SimpleNamespace as _SimpleNamespace
from soulbot import engine_hooks as _engine_hooks
from soulbot.bus.events import AGENT_RESPONSE as _AGENT_RESPONSE
from tests._journal_seed import seed_interrupted_session as _seed_interrupted_session
from tests.test_aisop.test_execute_engine_v7_host_contract import ENGINE as _ENGINE, MINI_AIAP_MD as _MINI_AIAP_MD, MINI_PROGRAM as _MINI_PROGRAM



# ---------------------------------------------------------------------------
# Stub agent & mock LLM
# ---------------------------------------------------------------------------


class StubAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            content=Content(role="model", parts=[Part(text=f"Hello from {self.name}")]),
        )


class ContextAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        public_context = {
            key: ctx.run_config.context.get(key)
            for key in ("channel", "user_id")
        }
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            content=Content(
                role="model",
                parts=[Part(text=json.dumps(public_context, sort_keys=True))],
            ),
        )


class ExplodingAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        del ctx
        if False:
            yield
        raise RuntimeError("private failure detail")


class ReasoningAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            partial=True,
            reasoning=ProviderReasoningDelta(
                update_type="agent_thought_chunk",
                sequence=0,
                text="transient provider reasoning",
            ),
        )
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            content=Content(role="model", parts=[Part(text="final answer")]),
        )


class VerbatimStreamAgent(BaseAgent):
    reasoning_text: ClassVar[str] = "思考 | **raw**\r\n"
    chunks: ClassVar[tuple[str, ...]] = (
        "first\r\n",
        "第二段 | **markdown**\n",
        "final",
    )

    async def _run_async_impl(self, ctx):
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            partial=True,
            reasoning=ProviderReasoningDelta(
                update_type="agent_thought_chunk",
                sequence=0,
                text=self.reasoning_text,
            ),
        )
        for chunk in self.chunks:
            yield Event(
                author=self.name,
                invocation_id=ctx.invocation_id,
                partial=True,
                content=Content(role="model", parts=[Part(text=chunk)]),
            )
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            content=Content(
                role="model",
                parts=[Part(text="".join(self.chunks))],
            ),
        )


class MockLlm(BaseLlm):
    _responses: list[LlmResponse] = []

    @classmethod
    def set_responses(cls, responses):
        cls._responses = list(responses)

    @classmethod
    def supported_models(cls):
        return [r"mock-.*"]

    async def generate_content_async(self, llm_request, *, stream=False):
        if self._responses:
            yield self._responses.pop(0)
        else:
            yield LlmResponse(
                content=Content(role="model", parts=[Part(text="default")])
            )


@pytest.fixture(autouse=True)
def setup_mock():
    ModelRegistry.reset()
    ModelRegistry.register(r"mock-.*", MockLlm)
    yield
    ModelRegistry.reset()


@pytest.fixture(autouse=True)
async def owned_app_factory(monkeypatch):
    """Own default managers created by this test module without ASGI lifespan."""
    original = create_app
    owned = []

    def build(*args, **kwargs):
        app = original(*args, **kwargs)
        if kwargs.get("run_manager") is None:
            owned.append(app.state.soulbot_run_manager)
        return app

    # Only this test module's imported binding changes. Product create_app and
    # managers supplied by a caller retain their existing ownership.
    monkeypatch.setitem(globals(), "create_app", build)
    try:
        yield build
    finally:
        errors = []
        try:
            for manager in reversed(owned):
                try:
                    await manager.shutdown()
                except Exception as error:
                    errors.append(error)
            if errors:
                raise ExceptionGroup("Owned test apps failed to shut down", errors)
        finally:
            owned.clear()


@pytest.fixture
def service():
    return InMemorySessionService()


@pytest.fixture
def app(service):
    agents = {
        "greeter": StubAgent(name="greeter", description="A greeter agent"),
        "echo": StubAgent(name="echo", description="An echo agent"),
    }
    return create_app(agents=agents, session_service=service, dev_ui=False)


@pytest.fixture
async def client(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


# ---------------------------------------------------------------------------
# System endpoints
# ---------------------------------------------------------------------------


class TestSystemEndpoints:
    @pytest.mark.asyncio
    async def test_health(self, client):
        resp = await client.get("/health")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}

    @pytest.mark.asyncio
    async def test_version_uses_package_version(self, client):
        from soulbot import __version__

        resp = await client.get("/version")

        assert resp.status_code == 200
        assert resp.json()["version"] == __version__
        assert set(resp.json()) == {"version", "host_release"}
        assert resp.json()["host_release"]["state"] in {"unavailable", "recorded"}

    @pytest.mark.asyncio
    async def test_security_headers_are_applied(self, client):
        resp = await client.get("/health")

        assert resp.headers["x-content-type-options"] == "nosniff"
        assert resp.headers["x-frame-options"] == "DENY"
        assert resp.headers["referrer-policy"] == "no-referrer"
        csp = resp.headers["content-security-policy"]
        assert "object-src 'none'" in csp
        assert "script-src 'self';" in csp
        assert "script-src 'self' https://" not in csp
        assert "img-src 'self' data:;" in csp
        assert "cdn.jsdelivr.net" not in csp
        assert resp.headers["permissions-policy"] == (
            "camera=(), microphone=(), geolocation=()"
        )


class TestApplicationLifecycle:
    @pytest.mark.asyncio
    async def test_startup_binds_event_bus_before_first_worker_publish(self, service):
        bus = EventBus()
        lifecycle_app = create_app(
            agents={"greeter": StubAgent(name="greeter")},
            session_service=service,
            bus=bus,
            dev_ui=False,
        )

        async with lifecycle_app.router.lifespan_context(lifecycle_app):
            future = await asyncio.to_thread(
                bus.publish_background,
                BusEvent(type="worker.first"),
            )
            assert future is not None
            assert await asyncio.wrap_future(future) == 0

        assert bus.get_stats()["background_dropped"] == 0

    def test_explicit_registry_is_shared_with_runtime(self, service, tmp_path):
        registry = {"greeter": StubAgent(name="greeter")}
        history_service = MagicMock()
        history_service.app_name = "greeter"
        history_service.for_app.return_value = history_service

        runtime_app = create_app(
            agents_dir=tmp_path,
            agents=registry,
            session_service=service,
            history_service=history_service,
            dev_ui=False,
        )

        assert runtime_app.state.soulbot_agents is registry
        runner = runtime_app.state.soulbot_runners["greeter"]
        assert runner._agents_registry is registry
        assert runner._history_service is history_service

    @pytest.mark.asyncio
    async def test_cron_starts_and_stops_with_application(self, service):
        cron = MagicMock()
        cron.start = AsyncMock()
        cron.stop = AsyncMock()
        lifecycle_app = create_app(
            agents={"greeter": StubAgent(name="greeter")},
            session_service=service,
            cron=cron,
            dev_ui=False,
        )

        async with lifecycle_app.router.lifespan_context(lifecycle_app):
            cron.start.assert_awaited_once_with()
        cron.stop.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_active_runs_stop_before_acp_pools(self, service, monkeypatch):
        order: list[str] = []

        class RecordingRunManager:
            instance_id = "runtime"

            async def start(self):
                order.append("manager-start")

            async def shutdown(self):
                order.append("manager-stop")

        async def close_pools(_cls):
            order.append("acp-stop")

        monkeypatch.setattr(
            ACPLlm,
            "close_current_loop_pools",
            classmethod(close_pools),
        )
        lifecycle_app = create_app(
            agents={"greeter": StubAgent(name="greeter")},
            session_service=service,
            run_manager=RecordingRunManager(),
            dev_ui=False,
        )

        async with lifecycle_app.router.lifespan_context(lifecycle_app):
            pass

        assert order == ["manager-start", "manager-stop", "acp-stop"]


class TestRequestBodyLimit:
    @pytest.mark.asyncio
    async def test_rejects_declared_oversized_body(self, client):
        resp = await client.post(
            "/apps/greeter/users/u1/sessions",
            json={"state": {"blob": "x" * MAX_API_REQUEST_BYTES}},
        )

        assert resp.status_code == 413
        assert resp.json() == {"detail": "Request body too large"}

    @pytest.mark.asyncio
    async def test_rejects_streamed_oversized_body_without_content_length(self, client):
        async def chunks():
            yield b'{"app_name":"greeter","user_id":"u1","session_id":"s1","new_message":'
            yield b'"' + (b"x" * MAX_API_REQUEST_BYTES) + b'"}'

        resp = await client.post(
            "/run",
            content=chunks(),
            headers={"Content-Type": "application/json"},
        )

        assert resp.status_code == 413
        assert resp.json() == {"detail": "Request body too large"}


class TestAPIKeyAuthentication:
    @pytest.mark.asyncio
    async def test_configured_key_protects_api(self, service, monkeypatch):
        api_key = "test-secret-key-1234567890abcdef"
        monkeypatch.setenv("SOULBOT_API_KEY", api_key)
        protected_app = create_app(
            agents={"greeter": StubAgent(name="greeter")},
            session_service=service,
            dev_ui=False,
        )
        transport = ASGITransport(app=protected_app)
        async with AsyncClient(transport=transport, base_url="http://test") as secured:
            missing = await secured.get("/health")
            wrong = await secured.get(
                "/health", headers={"X-SoulBot-API-Key": "wrong"}
            )
            valid = await secured.get(
                "/health", headers={"Authorization": f"Bearer {api_key}"}
            )
            basic = base64.b64encode(f"soulbot:{api_key}".encode()).decode("ascii")
            browser = await secured.get(
                "/health", headers={"Authorization": f"Basic {basic}"}
            )
            wrong_user = base64.b64encode(f"admin:{api_key}".encode()).decode("ascii")
            wrong_basic = await secured.get(
                "/health", headers={"Authorization": f"Basic {wrong_user}"}
            )

        assert missing.status_code == 401
        assert wrong.status_code == 401
        assert valid.status_code == 200
        assert browser.status_code == 200
        assert wrong_basic.status_code == 401
        assert missing.headers["www-authenticate"].startswith("Basic")
        assert api_key not in missing.text

    @pytest.mark.asyncio
    async def test_malformed_basic_auth_fails_closed(self, service, monkeypatch):
        monkeypatch.setenv("SOULBOT_API_KEY", "test-secret-key-1234567890abcdef")
        protected_app = create_app(
            agents={"greeter": StubAgent(name="greeter")},
            session_service=service,
            dev_ui=False,
        )
        transport = ASGITransport(app=protected_app)
        async with AsyncClient(transport=transport, base_url="http://test") as secured:
            response = await secured.get(
                "/health", headers={"Authorization": "Basic not-base64!"}
            )

        assert response.status_code == 401

    def test_weak_configured_key_fails_app_startup(self, service, monkeypatch):
        monkeypatch.setenv("SOULBOT_API_KEY", "too-short")

        with pytest.raises(ValueError, match="at least 32"):
            create_app(
                agents={"greeter": StubAgent(name="greeter")},
                session_service=service,
                dev_ui=False,
            )

    @pytest.mark.asyncio
    async def test_default_cors_does_not_allow_arbitrary_origins(self, client):
        resp = await client.options(
            "/health",
            headers={
                "Origin": "https://attacker.example",
                "Access-Control-Request-Method": "GET",
            },
        )

        assert resp.headers.get("access-control-allow-origin") is None

    @pytest.mark.asyncio
    async def test_version(self, client):
        resp = await client.get("/version")
        assert resp.status_code == 200
        assert "version" in resp.json()

    @pytest.mark.asyncio
    async def test_list_apps(self, client):
        resp = await client.get("/list-apps")
        assert resp.status_code == 200
        apps = resp.json()
        assert "greeter" in apps
        assert "echo" in apps


# ---------------------------------------------------------------------------
# Agent info
# ---------------------------------------------------------------------------


class TestAgentInfo:
    @pytest.mark.asyncio
    async def test_get_app_info(self, client):
        resp = await client.get("/apps/greeter")
        assert resp.status_code == 200
        data = resp.json()
        assert data["name"] == "greeter"
        assert data["description"] == "A greeter agent"

    @pytest.mark.asyncio
    async def test_get_nonexistent_app(self, client):
        resp = await client.get("/apps/unknown")
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Session CRUD
# ---------------------------------------------------------------------------


class TestSessionCRUD:
    @pytest.mark.asyncio
    async def test_create_session(self, client):
        resp = await client.post(
            "/apps/greeter/users/u1/sessions",
            json={},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert "id" in data
        assert data["app_name"] == "greeter"
        assert data["user_id"] == "u1"

    @pytest.mark.asyncio
    async def test_create_session_with_id(self, client):
        resp = await client.post(
            "/apps/greeter/users/u1/sessions",
            json={"session_id": "my-session"},
        )
        assert resp.status_code == 200
        assert resp.json()["id"] == "my-session"

    @pytest.mark.asyncio
    async def test_create_session_rejects_unaddressable_id(self, client):
        endpoint = "/apps/greeter/users/u1/sessions"

        rejected = await client.post(
            endpoint,
            json={"session_id": "group/one"},
        )
        listed = await client.get(endpoint)

        assert rejected.status_code == 400
        assert rejected.json() == {
            "detail": "Invalid session id: '/' is not allowed"
        }
        assert listed.json() == []

    @pytest.mark.asyncio
    async def test_encoded_session_id_remains_addressable(self, client):
        session_id = "space ?#%"
        endpoint = "/apps/greeter/users/u1/sessions"
        resource = f"{endpoint}/{quote(session_id, safe='')}"

        created = await client.post(endpoint, json={"session_id": session_id})
        fetched = await client.get(resource)
        deleted = await client.delete(resource)

        assert created.status_code == 200
        assert fetched.status_code == 200
        assert fetched.json()["id"] == session_id
        assert deleted.status_code == 200

    @pytest.mark.asyncio
    async def test_duplicate_session_returns_conflict(self, client):
        endpoint = "/apps/greeter/users/u1/sessions"
        first = await client.post(endpoint, json={"session_id": "same"})
        duplicate = await client.post(endpoint, json={"session_id": "same"})

        assert first.status_code == 200
        assert duplicate.status_code == 409
        assert duplicate.json() == {"detail": "Session 'same' already exists"}

    @pytest.mark.asyncio
    async def test_list_sessions(self, client):
        # Create two sessions
        await client.post("/apps/greeter/users/u1/sessions", json={"session_id": "s1"})
        await client.post("/apps/greeter/users/u1/sessions", json={"session_id": "s2"})

        resp = await client.get("/apps/greeter/users/u1/sessions")
        assert resp.status_code == 200
        sessions = resp.json()
        ids = [s["id"] for s in sessions]
        assert "s1" in ids
        assert "s2" in ids

    @pytest.mark.asyncio
    async def test_get_session(self, client):
        await client.post("/apps/greeter/users/u1/sessions", json={"session_id": "s1"})
        resp = await client.get("/apps/greeter/users/u1/sessions/s1")
        assert resp.status_code == 200
        data = resp.json()
        assert data["id"] == "s1"
        assert "state" in data
        assert "events" in data

    @pytest.mark.asyncio
    async def test_get_nonexistent_session(self, client):
        resp = await client.get("/apps/greeter/users/u1/sessions/nope")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_session_detail_remains_available_after_agent_switch(self, service):
        scoped_app = create_app(
            agents={
                "greeter": StubAgent(name="greeter"),
                "echo": StubAgent(name="echo"),
            },
            session_service=service,
            cli_name="shared-cli",
            dev_ui=False,
        )
        transport = ASGITransport(app=scoped_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            await client.post(
                "/apps/greeter/users/u1/sessions",
                json={"session_id": "shared"},
            )
            switched_agent = await client.get(
                "/apps/echo/users/u1/sessions/shared"
            )
            owner = await client.get(
                "/apps/greeter/users/u1/sessions/shared"
            )

        assert switched_agent.status_code == 200
        assert switched_agent.json()["agent_name"] == "greeter"
        assert owner.status_code == 200

    @pytest.mark.asyncio
    async def test_delete_session(self, client):
        await client.post("/apps/greeter/users/u1/sessions", json={"session_id": "s1"})
        resp = await client.delete("/apps/greeter/users/u1/sessions/s1")
        assert resp.status_code == 200
        assert resp.json() == {
            "status": "deleted",
            "session_deleted": 1,
            "session_events_deleted": 0,
            "runs_deleted": 0,
            "run_events_deleted": 0,
            "run_event_bytes_deleted": 0,
            "history_deleted": 0,
            "physical_reclaim_deferred": True,
        }

        resp = await client.get("/apps/greeter/users/u1/sessions/s1")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_session_delete_works_after_agent_switch(self, service):
        scoped_app = create_app(
            agents={
                "greeter": StubAgent(name="greeter"),
                "echo": StubAgent(name="echo"),
            },
            session_service=service,
            cli_name="shared-cli",
            dev_ui=False,
        )
        transport = ASGITransport(app=scoped_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            await client.post(
                "/apps/greeter/users/u1/sessions",
                json={"session_id": "shared"},
            )
            switched_agent = await client.delete(
                "/apps/echo/users/u1/sessions/shared"
            )
            owner = await client.get(
                "/apps/greeter/users/u1/sessions/shared"
            )

        assert switched_agent.status_code == 200
        assert owner.status_code == 404

    @pytest.mark.asyncio
    async def test_session_delete_cleans_shared_cli_history_across_agents(self, service):
        history = InMemoryChatHistoryService()
        await history.for_app("shared-cli").add_message("u1", "greeter", "shared", "user", "hello")
        await history.for_app("shared-cli").add_message("u1", "echo", "shared", "assistant", "world")
        scoped_app = create_app(
            agents={
                "greeter": StubAgent(name="greeter"),
                "echo": StubAgent(name="echo"),
            },
            session_service=service,
            history_service=history,
            cli_name="shared-cli",
            dev_ui=False,
        )
        transport = ASGITransport(app=scoped_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            await client.post(
                "/apps/greeter/users/u1/sessions",
                json={"session_id": "shared"},
            )
            response = await client.delete(
                "/apps/echo/users/u1/sessions/shared"
            )

        assert response.status_code == 200
        assert response.json()["history_deleted"] == 2
        assert await history.get_session_history("shared", user_id="u1") == []

    @pytest.mark.asyncio
    async def test_session_delete_does_not_cross_isolated_app_history(self, service):
        history = InMemoryChatHistoryService()
        await history.for_app("greeter").add_message("u1", "greeter", "same", "user", "first")
        await history.for_app("echo").add_message("u1", "echo", "same", "user", "second")
        scoped_app = create_app(
            agents={
                "greeter": StubAgent(name="greeter"),
                "echo": StubAgent(name="echo"),
            },
            session_service=service,
            history_service=history,
            dev_ui=False,
        )
        transport = ASGITransport(app=scoped_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            await client.post(
                "/apps/greeter/users/u1/sessions",
                json={"session_id": "same"},
            )
            await client.post(
                "/apps/echo/users/u1/sessions",
                json={"session_id": "same"},
            )
            response = await client.delete(
                "/apps/greeter/users/u1/sessions/same"
            )

        assert response.status_code == 200
        assert response.json()["history_deleted"] == 1
        remaining = await history.get_session_history("same", user_id="u1")
        assert [message.agent for message in remaining] == ["echo"]

    @pytest.mark.asyncio
    async def test_session_delete_retry_cleans_orphaned_run_after_store_failure(
        self,
        service,
        tmp_path,
        monkeypatch,
    ):
        store = SQLiteRunStore(tmp_path / "retry-runs.db")
        manager = SessionRunManager(store, enable_heartbeat=False)
        scoped_app = create_app(
            agents={"greeter": StubAgent(name="greeter")},
            session_service=service,
            run_manager=manager,
            close_run_manager_on_shutdown=False,
            dev_ui=False,
        )
        await manager.start()
        key = SessionKey("greeter", "u1", "retry")
        await store.create_run(
            run_id="orphan-once",
            key=key,
            source_channel="web",
            owner_instance_id=manager.instance_id,
        )
        await store.finish_run(
            "orphan-once",
            owner_instance_id=manager.instance_id,
            status=RunStatus.COMPLETED,
        )
        original_delete = store.delete_session_data
        attempts = 0

        async def fail_once(delete_key):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("injected run-store failure")
            return await original_delete(delete_key)

        monkeypatch.setattr(store, "delete_session_data", fail_once)
        transport = ASGITransport(app=scoped_app, raise_app_exceptions=False)
        try:
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                await client.post(
                    "/apps/greeter/users/u1/sessions",
                    json={"session_id": "retry"},
                )
                first = await client.delete(
                    "/apps/greeter/users/u1/sessions/retry"
                )
                second = await client.delete(
                    "/apps/greeter/users/u1/sessions/retry"
                )
                third = await client.delete(
                    "/apps/greeter/users/u1/sessions/retry"
                )
                remaining_run = await store.get_run("orphan-once", key=key)
        finally:
            await manager.shutdown()

        assert first.status_code == 500
        assert second.status_code == 200
        assert second.json()["session_deleted"] == 0
        assert second.json()["runs_deleted"] == 1
        assert third.status_code == 404
        assert remaining_run is None

    @pytest.mark.asyncio
    async def test_session_delete_cleans_all_three_sqlite_stores(self, tmp_path):
        sessions = DatabaseSessionService(str(tmp_path / "sessions.db"))
        history = SqliteChatHistoryService(str(tmp_path / "history.db"))
        store = SQLiteRunStore(tmp_path / "runs.db")
        manager = SessionRunManager(store, enable_heartbeat=False)
        scoped_app = create_app(
            agents={"greeter": StubAgent(name="greeter")},
            session_service=sessions,
            history_service=history,
            run_manager=manager,
            close_run_manager_on_shutdown=False,
            dev_ui=False,
        )
        key = SessionKey("greeter", "u1", "sqlite-delete")
        transport = ASGITransport(app=scoped_app)
        try:
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                await client.post(
                    "/apps/greeter/users/u1/sessions",
                    json={"session_id": "sqlite-delete"},
                )
                run = await client.post(
                    "/run",
                    json={
                        "app_name": "greeter",
                        "user_id": "u1",
                        "session_id": "sqlite-delete",
                        "new_message": {"parts": [{"text": "hello"}]},
                    },
                )
                deleted = await client.delete(
                    "/apps/greeter/users/u1/sessions/sqlite-delete"
                )

            report = deleted.json()
            assert run.status_code == 200
            assert deleted.status_code == 200
            assert report["session_deleted"] == 1
            assert report["session_events_deleted"] == 2
            assert report["runs_deleted"] == 1
            assert report["run_events_deleted"] >= 1
            assert report["run_event_bytes_deleted"] > 0
            assert report["history_deleted"] == 2
            assert await sessions.get_session("greeter", "u1", "sqlite-delete") is None
            assert await manager.list_runs(key) == []
            assert await history.get_session_history(
                "sqlite-delete",
                user_id="u1",
            ) == []
        finally:
            await manager.shutdown()

    @pytest.mark.asyncio
    async def test_session_delete_rejects_active_run(self, service):
        run_started = asyncio.Event()
        release_run = asyncio.Event()

        class BlockingAgent(BaseAgent):
            async def _run_async_impl(self, ctx):
                run_started.set()
                await release_run.wait()
                yield Event(
                    author=self.name,
                    content=Content(role="model", parts=[Part(text="done")]),
                )

        scoped_app = create_app(
            agents={"blocking": BlockingAgent(name="blocking")},
            session_service=service,
            dev_ui=False,
        )
        transport = ASGITransport(app=scoped_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            await client.post(
                "/apps/blocking/users/u1/sessions",
                json={"session_id": "shared"},
            )
            run_task = asyncio.create_task(client.post("/run", json={
                "app_name": "blocking",
                "user_id": "u1",
                "session_id": "shared",
                "new_message": {"parts": [{"text": "hold"}]},
            }))
            await asyncio.wait_for(run_started.wait(), timeout=1)
            delete_task = asyncio.create_task(
                client.delete("/apps/blocking/users/u1/sessions/shared")
            )
            delete_response = await asyncio.wait_for(delete_task, timeout=1)
            assert delete_response.status_code == 409
            assert delete_response.json()["detail"]["code"] == "SESSION_RUN_ACTIVE"

            release_run.set()
            run_response = await run_task

        assert run_response.status_code == 200

    @pytest.mark.asyncio
    async def test_create_session_with_title(self, client):
        """Session creation with title."""
        resp = await client.post(
            "/apps/greeter/users/u1/sessions",
            json={"session_id": "titled", "title": "My Chat"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["title"] == "My Chat"
        assert data["created_at"] > 0

    @pytest.mark.asyncio
    async def test_session_summary_has_title_and_created_at(self, client):
        """List sessions returns title + created_at."""
        await client.post(
            "/apps/greeter/users/u1/sessions",
            json={"session_id": "s1", "title": "First"},
        )
        resp = await client.get("/apps/greeter/users/u1/sessions")
        sessions = resp.json()
        assert len(sessions) >= 1
        s = sessions[0]
        assert "title" in s
        assert "created_at" in s

    @pytest.mark.asyncio
    async def test_session_detail_has_title_and_created_at(self, client):
        """Get session detail returns title + created_at."""
        await client.post(
            "/apps/greeter/users/u1/sessions",
            json={"session_id": "s1", "title": "Detail Test"},
        )
        resp = await client.get("/apps/greeter/users/u1/sessions/s1")
        data = resp.json()
        assert data["title"] == "Detail Test"
        assert data["created_at"] > 0

    @pytest.mark.asyncio
    async def test_run_auto_creates_titled_session(self, client):
        """Running against new session auto-generates title."""
        resp = await client.post("/run", json={
            "app_name": "greeter",
            "user_id": "u1",
            "session_id": "auto-title",
            "new_message": {"role": "user", "parts": [{"text": "Hello world"}]},
        })
        assert resp.status_code == 200

        resp = await client.get("/apps/greeter/users/u1/sessions/auto-title")
        data = resp.json()
        assert data["title"] == "Hello world"


# ---------------------------------------------------------------------------
# Run endpoints
# ---------------------------------------------------------------------------


class TestRunEndpoints:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("endpoint", ["/run", "/run_sse"])
    @pytest.mark.parametrize("field", ["user_id", "session_id"])
    async def test_run_rejects_unaddressable_identity(
        self,
        client,
        endpoint,
        field,
    ):
        request = {
            "app_name": "greeter",
            "user_id": "u1",
            "session_id": "s1",
            "new_message": {"parts": [{"text": "must not run"}]},
        }
        request[field] = "group/one"

        response = await client.post(endpoint, json=request)

        assert response.status_code == 400
        assert response.json() == {
            "detail": f"Invalid {field.replace('_', ' ')}: '/' is not allowed"
        }

    @pytest.mark.asyncio
    async def test_run_sync(self, client):
        resp = await client.post("/run", json={
            "app_name": "greeter",
            "user_id": "u1",
            "session_id": "s1",
            "new_message": {"role": "user", "parts": [{"text": "Hi"}]},
        })
        assert resp.status_code == 200
        events = resp.json()
        assert len(events) >= 1
        # Should contain greeter's response
        texts = []
        for e in events:
            for p in (e.get("content", {}) or {}).get("parts", []):
                if p.get("text"):
                    texts.append(p["text"])
        assert any("greeter" in t for t in texts)

    @pytest.mark.asyncio
    async def test_run_sync_nonexistent_app(self, client):
        resp = await client.post("/run", json={
            "app_name": "unknown",
            "user_id": "u1",
            "session_id": "s1",
            "new_message": {"role": "user", "parts": [{"text": "Hi"}]},
        })
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_run_can_switch_agent_without_losing_session(self, service):
        scoped_app = create_app(
            agents={
                "greeter": StubAgent(name="greeter"),
                "echo": StubAgent(name="echo"),
            },
            session_service=service,
            cli_name="shared-cli",
            dev_ui=False,
        )
        transport = ASGITransport(app=scoped_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            await client.post(
                "/apps/greeter/users/u1/sessions",
                json={"session_id": "shared"},
            )
            response = await client.post("/run", json={
                "app_name": "echo",
                "user_id": "u1",
                "session_id": "shared",
                "new_message": {"role": "user", "parts": [{"text": "Hi"}]},
            })
            owner = await client.get("/apps/greeter/users/u1/sessions/shared")

        assert response.status_code == 200
        assert owner.status_code == 200
        assert owner.json()["agent_name"] == "greeter"
        assert owner.json()["last_agent"] == "echo"
        assert len(owner.json()["events"]) == 2

    @pytest.mark.asyncio
    async def test_session_stream_route_requires_full_identity(self, service):
        from soulbot.bus import EventBus

        stream_app = create_app(
            agents={"greeter": StubAgent(name="greeter")},
            session_service=service,
            bus=EventBus(),
            dev_ui=False,
        )
        paths = stream_app.openapi()["paths"]

        assert (
            "/apps/{app_name}/users/{user_id}/sessions/{session_id}/events/stream"
            in paths
        )
        assert "/sessions/{session_id}/events/stream" not in paths

    @pytest.mark.asyncio
    async def test_run_injects_trusted_web_identity(self, service):
        context_app = create_app(
            agents={"context": ContextAgent(name="context")},
            session_service=service,
            dev_ui=False,
        )
        transport = ASGITransport(app=context_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post("/run", json={
                "app_name": "context",
                "user_id": "web-user",
                "session_id": "context-session",
                "new_message": {"role": "user", "parts": [{"text": "Hi"}]},
            })

        assert resp.status_code == 200
        parts = resp.json()[-1]["content"]["parts"]
        assert json.loads(parts[0]["text"]) == {
            "channel": "web",
            "user_id": "web-user",
        }

    @pytest.mark.asyncio
    async def test_run_sse(self, client):
        resp = await client.post("/run_sse", json={
            "app_name": "greeter",
            "user_id": "u1",
            "session_id": "s1",
            "new_message": {"role": "user", "parts": [{"text": "Hi"}]},
            "streaming": True,
        })
        assert resp.status_code == 200
        # SSE response should contain event data
        text = resp.text
        assert "data:" in text or "greeter" in text
        assert resp.headers["x-soulbot-run-id"]

    @pytest.mark.asyncio
    async def test_managed_run_api_replays_by_cursor_and_rejects_second_run(
        self,
        service,
    ):
        started = asyncio.Event()
        release = asyncio.Event()

        class BlockingAgent(BaseAgent):
            async def _run_async_impl(self, ctx):
                started.set()
                yield Event(
                    author=self.name,
                    content=Content(parts=[Part(text="first")]),
                    partial=True,
                )
                await release.wait()
                yield Event(
                    author=self.name,
                    content=Content(parts=[Part(text="first final")]),
                )

        managed_app = create_app(
            agents={"blocking": BlockingAgent(name="blocking")},
            session_service=service,
            dev_ui=False,
        )
        transport = ASGITransport(app=managed_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            await client.post(
                "/apps/blocking/users/u1/sessions",
                json={"session_id": "managed"},
            )
            created = await client.post("/runs", json={
                "app_name": "blocking",
                "user_id": "u1",
                "session_id": "managed",
                "new_message": {"parts": [{"text": "hold"}]},
            })
            await asyncio.wait_for(started.wait(), timeout=1)
            active = await client.get(
                "/apps/blocking/users/u1/sessions/managed/active-run"
            )
            conflict = await client.post("/runs", json={
                "app_name": "blocking",
                "user_id": "u1",
                "session_id": "managed",
                "new_message": {"parts": [{"text": "second"}]},
            })
            release.set()
            run_id = created.json()["run_id"]
            replay = await client.get(
                f"/apps/blocking/users/u1/sessions/managed/runs/{run_id}/events",
                params={"after_seq": 1},
            )
            cursor_conflict = await client.get(
                f"/apps/blocking/users/u1/sessions/managed/runs/{run_id}/events",
                params={"after_seq": 1},
                headers={"Last-Event-ID": "0"},
            )

        assert created.status_code == 202
        assert active.json()["run_id"] == run_id
        assert conflict.status_code == 409
        assert conflict.json()["detail"]["code"] == "SESSION_RUN_ACTIVE"
        ids = [
            line.removeprefix("id: ")
            for line in replay.text.splitlines()
            if line.startswith("id: ")
        ]
        assert ids == ["2"]
        assert "first final" in replay.text
        assert cursor_conflict.status_code == 400

    @pytest.mark.asyncio
    async def test_managed_run_cancel_is_explicit_and_idempotent(self, service):
        started = asyncio.Event()

        class BlockingAgent(BaseAgent):
            async def _run_async_impl(self, ctx):
                started.set()
                await asyncio.Event().wait()
                if False:
                    yield Event(author=self.name)

        managed_app = create_app(
            agents={"blocking": BlockingAgent(name="blocking")},
            session_service=service,
            dev_ui=False,
        )
        transport = ASGITransport(app=managed_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            await client.post(
                "/apps/blocking/users/u1/sessions",
                json={"session_id": "managed"},
            )
            created = await client.post("/runs", json={
                "app_name": "blocking",
                "user_id": "u1",
                "session_id": "managed",
                "new_message": {"parts": [{"text": "hold"}]},
            })
            await asyncio.wait_for(started.wait(), timeout=1)
            run_id = created.json()["run_id"]
            url = (
                "/apps/blocking/users/u1/sessions/managed/"
                f"runs/{run_id}/cancel"
            )
            cancelled = await client.post(url)
            repeated = await client.post(url)

        assert cancelled.json()["status"] == "CANCELLED"
        assert repeated.json()["status"] == "CANCELLED"

    @pytest.mark.asyncio
    async def test_run_sse_streams_and_persists_reasoning_in_event_order(
        self, service
    ):
        reasoning_app = create_app(
            agents={"reasoner": ReasoningAgent(name="reasoner")},
            session_service=service,
            dev_ui=False,
        )
        transport = ASGITransport(app=reasoning_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/run_sse", json={
                "app_name": "reasoner",
                "user_id": "u1",
                "session_id": "reasoning-session",
                "new_message": {"parts": [{"text": "Hi"}]},
            })
            history = await client.get(
                "/apps/reasoner/users/u1/sessions/reasoning-session"
            )

        assert response.status_code == 200
        assert '"reasoning":' in response.text
        assert "transient provider reasoning" in response.text
        assert "transient provider reasoning" in history.text
        assert "final answer" in history.text
        events = history.json()["events"]
        reasoning_index = next(i for i, event in enumerate(events) if event["reasoning"])
        final_index = next(
            i
            for i, event in enumerate(events)
            if any(
                part.get("text") == "final answer"
                for part in (event.get("content") or {}).get("parts", [])
            )
        )
        assert reasoning_index < final_index

    @pytest.mark.asyncio
    async def test_run_sse_json_round_trip_preserves_stream_text_exactly(self, service):
        verbatim_app = create_app(
            agents={"verbatim": VerbatimStreamAgent(name="verbatim")},
            session_service=service,
            dev_ui=False,
        )
        transport = ASGITransport(app=verbatim_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/run_sse", json={
                "app_name": "verbatim",
                "user_id": "u1",
                "session_id": "verbatim-session",
                "new_message": {"parts": [{"text": "go"}]},
            })

        payloads = [
            json.loads(line.removeprefix("data: "))
            for line in response.text.splitlines()
            if line.startswith("data: ")
        ]
        reasoning = [
            payload["reasoning"]["text"]
            for payload in payloads
            if payload.get("reasoning")
        ]
        partial_text = [
            part["text"]
            for payload in payloads
            if payload.get("partial") and payload.get("content")
            for part in payload["content"]["parts"]
            if part.get("text") is not None
        ]

        assert response.status_code == 200
        assert reasoning == [VerbatimStreamAgent.reasoning_text]
        assert partial_text == list(VerbatimStreamAgent.chunks)

    @pytest.mark.asyncio
    async def test_run_sse_converts_unexpected_failure_to_error_event(self, service):
        failure_app = create_app(
            agents={"broken": ExplodingAgent(name="broken")},
            session_service=service,
            dev_ui=False,
        )
        transport = ASGITransport(app=failure_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/run_sse", json={
                "app_name": "broken",
                "user_id": "u1",
                "session_id": "s1",
                "new_message": {"parts": [{"text": "Hi"}]},
            })

        assert response.status_code == 200
        payload = json.loads(response.text.split("data: ", 1)[1].splitlines()[0])
        assert payload["error_code"] == "RUN_FAILED"
        assert payload["error_message"] == "Agent execution failed: RuntimeError"
        assert "private failure detail" not in response.text

    @pytest.mark.asyncio
    async def test_run_creates_session(self, client):
        """Running against a new session_id should auto-create it."""
        resp = await client.post("/run", json={
            "app_name": "greeter",
            "user_id": "u1",
            "session_id": "auto-created",
            "new_message": {"role": "user", "parts": [{"text": "Hi"}]},
        })
        assert resp.status_code == 200

        # Session should now exist
        resp = await client.get("/apps/greeter/users/u1/sessions/auto-created")
        assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_run_empty_message(self, client):
        resp = await client.post("/run", json={
            "app_name": "greeter",
            "user_id": "u1",
            "session_id": "s1",
        })
        assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_run_rejects_malformed_message_parts(self, client):
        resp = await client.post("/run", json={
            "app_name": "greeter",
            "user_id": "u1",
            "session_id": "s1",
            "new_message": {"role": "user", "parts": "not-a-list"},
        })

        assert resp.status_code == 422
        assert resp.json()["detail"] == "new_message.parts must be a list"

    @pytest.mark.asyncio
    async def test_run_rejects_oversized_utf8_message(self, client):
        resp = await client.post("/run", json={
            "app_name": "greeter",
            "user_id": "u1",
            "session_id": "s1",
            "new_message": {"role": "user", "parts": [{"text": "界" * 33_334}]},
        })

        assert resp.status_code == 413
        assert "100000-byte limit" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_session_has_events_after_run(self, client):
        """After running, the session should contain the events."""
        await client.post("/run", json={
            "app_name": "greeter",
            "user_id": "u1",
            "session_id": "s1",
            "new_message": {"role": "user", "parts": [{"text": "Hi"}]},
        })

        resp = await client.get("/apps/greeter/users/u1/sessions/s1")
        data = resp.json()
        assert len(data["events"]) >= 2  # user + agent


# ---------------------------------------------------------------------------
# Dev UI
# ---------------------------------------------------------------------------


class TestDevUI:
    @pytest.mark.asyncio
    async def test_dev_ui_redirect(self, service):
        """When dev_ui=True, / should redirect to /dev-ui/."""
        agents = {"greeter": StubAgent(name="greeter")}
        app = create_app(agents=agents, session_service=service, dev_ui=True)
        transport = ASGITransport(app=app)
        async with AsyncClient(
            transport=transport, base_url="http://test", follow_redirects=False
        ) as c:
            resp = await c.get("/")
            assert resp.status_code in (301, 302, 307, 308)
            assert "/dev-ui" in resp.headers.get("location", "")

    @pytest.mark.asyncio
    async def test_dev_ui_serves_html(self, service):
        """Dev UI should serve the index.html file."""
        agents = {"greeter": StubAgent(name="greeter")}
        app = create_app(agents=agents, session_service=service, dev_ui=True)
        transport = ASGITransport(app=app)
        async with AsyncClient(
            transport=transport, base_url="http://test", follow_redirects=True
        ) as c:
            resp = await c.get("/dev-ui/")
            assert resp.status_code == 200
            assert "SoulBot" in resp.text


# ---------------------------------------------------------------------------
# Schedule endpoints
# ---------------------------------------------------------------------------


class _FakeScheduleService:
    """Minimal schedule service for API tests."""

    def __init__(self):
        self._entries = {
            "s1": {
                "id": "s1", "trigger_config": {"type": "interval", "minutes": 10},
                "task": {"message": "hello"}, "status": "active",
            },
            "s2": {
                "id": "s2", "trigger_config": {"type": "once", "delay": 60},
                "task": {"message": "world"}, "status": "completed",
            },
        }

    def list(self, status=None, **kwargs):
        entries = list(self._entries.values())
        if status:
            entries = [e for e in entries if e["status"] == status]
        return {"entries": entries, "count": len(entries)}

    def get(self, id, **kwargs):
        if id not in self._entries:
            raise ValueError(f"Schedule '{id}' not found")
        return self._entries[id]


class TestScheduleEndpoints:
    @pytest.fixture
    def sched_app(self, service):
        agents = {"greeter": StubAgent(name="greeter")}
        sched_svc = _FakeScheduleService()
        return create_app(
            agents=agents, session_service=service,
            schedule_service=sched_svc, dev_ui=False,
        )

    @pytest.fixture
    async def sched_client(self, sched_app):
        transport = ASGITransport(app=sched_app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c

    @pytest.mark.asyncio
    async def test_schedule_list_all(self, sched_client):
        resp = await sched_client.get("/schedule/list")
        assert resp.status_code == 200
        data = resp.json()
        assert data["count"] == 2

    @pytest.mark.asyncio
    async def test_schedule_list_filter(self, sched_client):
        resp = await sched_client.get("/schedule/list?status=active")
        assert resp.status_code == 200
        data = resp.json()
        assert data["count"] == 1
        assert data["entries"][0]["id"] == "s1"

    @pytest.mark.asyncio
    async def test_schedule_get(self, sched_client):
        resp = await sched_client.get("/schedule/s1")
        assert resp.status_code == 200
        data = resp.json()
        assert data["id"] == "s1"
        assert data["status"] == "active"

    @pytest.mark.asyncio
    async def test_schedule_get_not_found(self, sched_client):
        resp = await sched_client.get("/schedule/nonexistent")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_no_schedule_endpoints_without_service(self, client):
        """Without schedule_service, endpoints don't exist."""
        resp = await client.get("/schedule/list")
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Agent message endpoints
# ---------------------------------------------------------------------------


class _FakeMessageStore:
    def status_counts(self):
        return {
            "pending": 1,
            "processing": 0,
            "delivered": 2,
            "failed": 0,
            "cancelled": 0,
            "total": 3,
        }


class _FakeMessageService:
    def __init__(self):
        self._store = _FakeMessageStore()
        self._tasks = {}

    def list(self, **_kwargs):
        return {"entries": [{"id": "msg_1"}], "count": 1}

    def get(self, id, **_kwargs):
        return {"id": "msg_1", "status": "pending"} if id == "msg_1" else {}

    def get_health(self):
        return {
            "status": "ok",
            **self._store.status_counts(),
            "in_flight_tasks": 0,
        }

    async def cancel(self, id, **_kwargs):
        return {"entry_id": id, "status": "cancelled"}

    async def restore(self):
        return 0

    async def close(self, timeout=5.0):
        return None


class TestMessageEndpoints:
    @pytest.fixture
    def message_app(self, service):
        return create_app(
            agents={"greeter": StubAgent(name="greeter")},
            session_service=service,
            message_service=_FakeMessageService(),
            dev_ui=False,
        )

    @pytest.fixture
    async def message_client(self, message_app):
        transport = ASGITransport(app=message_app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client

    async def test_health_static_route_is_not_captured_as_message_id(
        self, message_client,
    ):
        response = await message_client.get("/message/health")

        assert response.status_code == 200
        assert response.json() == {
            "status": "ok",
            "pending": 1,
            "processing": 0,
            "delivered": 2,
            "failed": 0,
            "cancelled": 0,
            "total": 3,
            "in_flight_tasks": 0,
        }

    async def test_dynamic_message_route_still_resolves(self, message_client):
        response = await message_client.get("/message/msg_1")

        assert response.status_code == 200
        assert response.json()["id"] == "msg_1"

    async def test_dynamic_message_route_uses_core_id_contract(self, message_client):
        response = await message_client.get("/message/.hidden")

        assert response.status_code == 400
        assert "start with an alphanumeric" in response.json()["detail"]

    async def test_message_list_validates_parent_id(self, message_client):
        response = await message_client.get(
            "/message/list",
            params={"parent_id": ".hidden"},
        )

        assert response.status_code == 400


# ---------------------------------------------------------------------------
# Heartbeat endpoints
# ---------------------------------------------------------------------------


class _FakeHeartbeatStore:
    """Minimal heartbeat store for API tests."""

    def __init__(self):
        self._records = [
            {"id": 1, "agent_name": "a1", "entry_id": "hb_a1",
             "fired_at": "2025-01-01T00:00:00", "result": "ok", "skipped": 0},
        ]

    def query(self, agent_name=None, limit=50, offset=0):
        records = self._records
        if agent_name:
            records = [r for r in records if r["agent_name"] == agent_name]
        return records[offset:offset + limit]

    def count(self, agent_name=None):
        if agent_name:
            return sum(1 for r in self._records if r["agent_name"] == agent_name)
        return len(self._records)


class TestHeartbeatEndpoints:
    @pytest.fixture
    def hb_app(self, service):
        agents = {"greeter": StubAgent(name="greeter")}
        hb_store = _FakeHeartbeatStore()
        return create_app(
            agents=agents, session_service=service,
            heartbeat_store=hb_store, dev_ui=False,
        )

    @pytest.fixture
    async def hb_client(self, hb_app):
        transport = ASGITransport(app=hb_app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c

    @pytest.mark.asyncio
    async def test_heartbeat_history_endpoint(self, hb_client):
        """GET /heartbeat/history returns list."""
        resp = await hb_client.get("/heartbeat/history")
        assert resp.status_code == 200
        assert isinstance(resp.json(), list)

    @pytest.mark.asyncio
    async def test_heartbeat_count_endpoint(self, hb_client):
        """GET /heartbeat/count returns count dict."""
        resp = await hb_client.get("/heartbeat/count")
        assert resp.status_code == 200
        assert "count" in resp.json()

    @pytest.mark.asyncio
    async def test_heartbeat_history_with_params(self, hb_client):
        """GET /heartbeat/history respects limit/offset params."""
        resp = await hb_client.get("/heartbeat/history?limit=5&offset=0")
        assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_heartbeat_history_rejects_offset_outside_sqlite_range(
        self,
        hb_client,
    ):
        resp = await hb_client.get(f"/heartbeat/history?offset={10**100}")

        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# alpha.105 (04 series doc 259 / interface_spec §2.7): the interrupted-run scan runs inside create_app
# ---------------------------------------------------------------------------


_RESUME_ENV = "SOULBOT_RESUME_INTERRUPTED_RUNS"


def _iso105(dt) -> str:
    return dt.astimezone(_timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class _RecordingRunManager:
    """the run manager as the startup handlers see it: start_run is recorded, nothing runs; 04 series doc 262 A2: it carries a real,
    temp in-memory session journal (store / instance_id / stale_seconds are what the scan reads) - empty unless the test seeds it through
    tests/_journal_seed.py, and an empty journal makes the scan skip every RUNNING cache (not_in_session_journal)"""

    instance_id = "runtime"
    stale_seconds = 45.0

    def __init__(self, store: SQLiteRunStore | None = None) -> None:
        self.calls: list[dict] = []
        self.started = False
        self.stopped = False
        self._owns_store = store is None
        self.store = store if store is not None else SQLiteRunStore(":memory:")

    async def start(self):
        self.started = True

    async def shutdown(self):
        self.stopped = True
        if self._owns_store:
            await self.store.close()

    async def start_run(self, *, runner, key, message, source_channel, run_config):
        self.calls.append({"runner": runner, "key": key, "message": message, "source_channel": source_channel, "context": dict(run_config.context)})
        return _SimpleNamespace(run_id=f"run-{len(self.calls)}", status=RunStatus.RUNNING, error_code=None)

    async def get_active_run(self, key):
        return None

    async def get_run(self, run_id, *, key):
        return None

    async def list_active_runs(self):
        return []


def _engine_app(tmp_path, *, created: dict[str, str]) -> tuple:
    """<tmp>/demo_agent with the staged engine's python_tools + one RUNNING engine run per session in `created` (session -> lifecycle created_at)"""
    tools = str(_ENGINE / "python_tools")
    if tools not in _sys.path:
        _sys.path.insert(0, tools)
    pytest.importorskip("lib.supply_flow")
    agent = tmp_path / "demo_agent"
    mini = agent / "aiap" / "mini"
    mini.mkdir(parents=True)
    (mini / "main.aisop.json").write_text(json.dumps(_MINI_PROGRAM, ensure_ascii=False), encoding="utf-8")
    (mini / "AIAP.md").write_text(_MINI_AIAP_MD, encoding="utf-8")
    (agent / "agent.py").write_text('from soulbot.agents import LlmAgent\nroot_agent = LlmAgent(name="demo_agent", model="test")\n', encoding="utf-8")
    eng = agent / "soulrun_aiap"
    _shutil.copytree(_ENGINE / "python_tools", eng / "python_tools", ignore=_shutil.ignore_patterns("__pycache__"))
    _shutil.copytree(_ENGINE / "schemas", eng / "schemas")
    for name in ("main.aisop.json", "AIAP.md"):
        (eng / name).write_bytes((_ENGINE / name).read_bytes())
    prepare = _importlib.import_module("prepare_cache")
    core = _importlib.import_module("lib.engine_core")
    caches = {}
    for session, created_at in created.items():
        ctx = prepare.prepare_execution_context("请做 mini", engine_aiap_dir=eng, session_id=session, origin_channel="web", user_id="u1")
        cache = _Path(ctx["cache_dir"])
        core.serve(cache)   # RUNNING: Router.match served, the turn died there
        prepare._write_lifecycle(cache, created_at=created_at)
        caches[session] = cache
    return tmp_path, caches


def _life105(cache) -> dict:
    return json.loads((cache / "_host_lifecycle.json").read_text(encoding="utf-8"))


class TestAlpha105StartupScan:
    @pytest.mark.asyncio
    async def test_an_app_without_an_engine_is_ready_before_any_lifespan(self, service, monkeypatch, tmp_path):
        # 04 series doc 262 A: the scan reads runtime.engine_dirs (this app's, empty here), never the process registry - whatever it names
        monkeypatch.setattr(_engine_hooks, "_ENGINE_DIRS", {"ghost": tmp_path / "nowhere" / "soulrun_aiap"})
        app = create_app(agents={"greeter": StubAgent(name="greeter")}, session_service=service, dev_ui=False)
        runtime = app.state.soulbot_runtime
        assert runtime.engine_dirs == {} and runtime.startup_scan["engines"] == []
        assert runtime.startup_scan["skipped"] == [{"cache": None, "agent": "ghost", "reason": "foreign_engine_dir"}]   # named, never opened
        assert runtime.startup_scan_done is True and runtime.startup_scan["mode"] is None and runtime.resume_interrupted is None
        assert runtime.instance_started_at_iso.endswith("Z") and len(runtime.instance_started_at_iso) == 24 and runtime.instance_started_at <= _time.time()
        assert runtime.startup_scan["to_resume"] == [] and runtime.startup_scan["to_post"] == [] and runtime.startup_scan["to_wait"] == []
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:   # no lifespan: the gate is already open
            resp = await client.post("/run", json={"app_name": "greeter", "user_id": "u1", "session_id": "s1", "new_message": {"parts": [{"text": "hi"}]}})
        assert resp.status_code == 200, resp.text

    @pytest.mark.asyncio
    async def test_switch_off_asks_inside_create_app_and_posts_at_startup(self, service, tmp_path, monkeypatch):
        monkeypatch.setenv(_RESUME_ENV, "false")
        now = _datetime.now(_timezone.utc)
        agents_dir, caches = _engine_app(tmp_path, created={"s1": _iso105(now - _timedelta(minutes=5)), "s2": _iso105(now + _timedelta(hours=1))})
        manager = _RecordingRunManager()
        bus = EventBus()
        received: list[dict] = []

        async def on_response(event):
            received.append(dict(event.data))

        await service.create_session("demo_agent", "u1", agent_name="demo_agent", session_id="s1")
        _seed_interrupted_session(manager.store, app="demo_agent", user="u1", session="s1")   # doc 262 A2: s1's latest host run died with the previous instance
        app = create_app(agents_dir=agents_dir, session_service=service, bus=bus, dev_ui=False, run_manager=manager)
        runtime = app.state.soulbot_runtime
        report = runtime.startup_scan
        # 04 series doc 262 A: the loader registered THIS app's engine in the runtime's own registry; the scan read that and nothing else
        assert runtime.engine_dirs == {"demo_agent": (agents_dir / "demo_agent" / "soulrun_aiap").resolve()} and report["engines"] == ["demo_agent"]
        assert report["journal"] == {"demo_agent": {"status": "ok", "interrupted_sessions": 1}}   # doc 262 A2
        assert runtime.startup_scan_done is True and report["mode"] == "ask" and runtime.resume_interrupted is False
        life = _life105(caches["s1"])   # the question is on file right after create_app; nothing was posted or started yet
        assert life["stop"]["requested_by"] == "restart" and life["stop"]["gate"]["question_id"] == "restart-1" and life["stop"]["gate"]["delivered_at"] is None
        assert life["interrupted_at"] and life["interrupted_reason"] == "host restart"
        assert [q["cache"] for q in report["questions"]] == [caches["s1"].name] and [p["cache"] for p in report["to_post"]] == [caches["s1"].name]
        assert report["to_resume"] == [] and report["to_wait"] == [] and manager.calls == []
        own = _life105(caches["s2"])   # created by this instance (its created_at is after the instance start): never touched
        assert own.get("stop") is None and "interrupted_at" not in own and caches["s2"].name not in {q["cache"] for q in report["questions"]}
        bus.subscribe(_AGENT_RESPONSE, on_response)
        async with app.router.lifespan_context(app):
            pass
        assert [e["trigger_type"] for e in received] == ["engine"] and received[0]["session_id"] == "s1" and received[0]["user_id"] == "u1"
        assert "restart-1" in received[0]["text"] and received[0]["agent"] == "demo_agent"
        assert report["to_post"] == [] and [p["cache"] for p in report["posted"]] == [caches["s1"].name] and report["unposted"] == []
        assert _life105(caches["s1"])["stop"]["gate"]["delivered_at"] and manager.calls == [] and manager.started and manager.stopped
        session = await service.get_session("demo_agent", "u1", "s1")
        assert session.events[-1].author == "demo_agent" and session.events[-1].invocation_id.startswith("host-engine-")
        assert "restart-1" in "".join(part.text for part in session.events[-1].content.parts if part.text)

    @pytest.mark.asyncio
    async def test_switch_on_lists_inside_create_app_and_re_enters_at_startup(self, service, tmp_path, monkeypatch):
        monkeypatch.setenv(_RESUME_ENV, "true")
        now = _datetime.now(_timezone.utc)
        agents_dir, caches = _engine_app(tmp_path, created={"s1": _iso105(now - _timedelta(minutes=5)), "s2": _iso105(now + _timedelta(hours=1))})
        manager = _RecordingRunManager()
        _seed_interrupted_session(manager.store, app="demo_agent", user="u1", session="s1")   # doc 262 A2
        app = create_app(agents_dir=agents_dir, session_service=service, dev_ui=False, run_manager=manager)
        runtime = app.state.soulbot_runtime
        report = runtime.startup_scan
        assert runtime.engine_dirs == {"demo_agent": (agents_dir / "demo_agent" / "soulrun_aiap").resolve()} and report["engines"] == ["demo_agent"]   # doc 262 A
        assert report["journal"] == {"demo_agent": {"status": "ok", "interrupted_sessions": 1}}   # doc 262 A2
        assert runtime.startup_scan_done is True and report["mode"] == "auto" and runtime.resume_interrupted is True
        life = _life105(caches["s1"])
        assert life.get("stop") is None and life["interrupted_at"] and life["interrupted_reason"] == "host restart"   # marked, no question in mode true
        assert [i["cache"] for i in report["to_resume"]] == [caches["s1"].name] and report["questions"] == [] and report["to_post"] == [] and report["to_wait"] == []
        assert "interrupted_at" not in _life105(caches["s2"]) and manager.calls == []   # the sync part never starts a run
        async with app.router.lifespan_context(app):
            pass
        assert len(manager.calls) == 1
        call = manager.calls[0]
        assert call["source_channel"] == "engine_recovery" and call["context"] == {"channel": "web", "user_id": "u1", "type": "engine_recovery"}
        assert call["message"].startswith("[EXECUTE ENGINE RECOVERY]") and f"cache_dir: {caches['s1']}" in call["message"] and "HOST_RESTART" in call["message"]
        assert call["key"] == runtime.session_key("demo_agent", "u1", "s1") and call["runner"] is runtime.get_runner("demo_agent")
        assert report["to_resume"] == [] and [r["cache"] for r in report["resumed"]] == [caches["s1"].name] and report["unresumed"] == []
        assert _life105(caches["s1"]).get("stop") is None and "interrupted_at" not in _life105(caches["s2"])
