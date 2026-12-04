"""Domain router factories remain independently constructible."""

from __future__ import annotations

import logging
from pathlib import Path

from soulbot.agents import BaseAgent
from soulbot.events import Event
from soulbot.runners import Runner
from soulbot.runs import SQLiteRunStore, SessionRunManager
from soulbot.server.app_state import ServerRuntime
from soulbot.server.routes import (
    StoreRouteLimits,
    create_agent_router,
    create_session_router,
    create_store_routes,
    create_system_router,
)
from soulbot.sessions import InMemorySessionService

import json
from types import SimpleNamespace
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from soulbot.bus.events import AGENT_RESPONSE



class _Agent(BaseAgent):
    async def _run_async_impl(self, ctx):
        yield Event(author=self.name)


def _runtime(tmp_path: Path) -> ServerRuntime:
    agent = _Agent(name="agent")
    service = InMemorySessionService()
    runners: dict[str, Runner] = {}
    agents = {"agent": agent}
    runtime = ServerRuntime(
        agents_dir=tmp_path,
        loader=None,
        session_service=service,
        cli_name=None,
        loaded_agents=agents,
        runners=runners,
        bus=None,
        cmd_executor=None,
        history_service=None,
        run_manager=SessionRunManager(
            SQLiteRunStore(":memory:"),
            enable_heartbeat=False,
        ),
        runner_factory=Runner,
    )
    runners["agent"] = runtime.build_runner("agent", agent)
    runtime.startup_scan_done = True   # alpha.105 (doc 259 §2.8): a hand-built runtime never ran the interrupted-run scan; the routes refuse new runs until it did
    return runtime


async def _run_blocking(func, *args, on_complete=None, **kwargs):
    kwargs.pop("operation_name", None)
    result = func(*args, **kwargs)
    if on_complete is not None:
        on_complete()
    return result


def _paths(router) -> set[str]:
    return {route.path for route in router.routes}


def test_system_session_and_agent_routers_build_with_explicit_dependencies(tmp_path):
    runtime = _runtime(tmp_path)

    system = create_system_router(runtime=runtime, version_string="test")
    sessions = create_session_router(
        runtime=runtime,
        max_message_parts=10,
        max_message_bytes=1000,
        max_stream_queue=4,
        logger=logging.getLogger(__name__),
    )
    agents = create_agent_router(
        runtime=runtime,
        run_blocking_to_completion=_run_blocking,
        scan_aisops=lambda _root: [],
        scan_aisps=lambda _root: [],
        read_managed_file_bytes=lambda *_args, **_kwargs: b"",
        read_budget_error=ValueError,
        atomic_write=lambda *_args, **_kwargs: None,
        mask_env=lambda value: (value, []),
        merge_env=lambda update, _current: update,
        copy_package_dir=lambda *_args, **_kwargs: None,
        validate_package_name=lambda value, _suffix: value,
        remove_tree=lambda *_args, **_kwargs: None,
        max_scan_concurrency=1,
    )

    assert "/health" in _paths(system)
    assert "/run_sse" in _paths(sessions)
    assert "/agents/{agent_name}/reload" in _paths(agents)


def test_store_router_owns_routes_and_shutdown_callback(tmp_path):
    runtime = _runtime(tmp_path)
    routes = create_store_routes(
        runtime=runtime,
        limits=StoreRouteLimits(
            cache_entries=2,
            inflight_listings=2,
            listing_seconds=1,
            listing_items=10,
            repos=5,
            repos_file_bytes=1024,
            local_metadata_bytes=1024,
            name_chars=64,
            version_chars=32,
            summary_chars=128,
            tag_chars=32,
            metadata_list_items=5,
            metadata_list_item_chars=32,
        ),
        run_blocking_to_completion=_run_blocking,
        atomic_write=lambda *_args, **_kwargs: None,
        fetch_json=lambda *_args, **_kwargs: [],
        fetch_text=lambda *_args, **_kwargs: "",
        download_store_dir=lambda *_args, **_kwargs: 0,
        copy_local_package_dir=lambda *_args, **_kwargs: None,
        github_urls=lambda repo, store_dir="aiap_store": (repo, repo, repo),
        validate_github_repo=lambda value: value,
        validate_package_name=lambda value, _suffix: value,
        loads_strict=lambda _value: {},
    )

    assert "/aiap-store/programs" in _paths(routes.router)
    assert "/aisp-store/install" in _paths(routes.router)
    assert len(routes.shutdown) == 1


def test_engine_actions_router_builds_with_the_runtime(tmp_path):
    """alpha.104 (04 series doc 256 H5): the one write the Web UI may do on a stopped engine run has its own router."""
    from soulbot.server.routes import create_engine_actions_router   # noqa: PLC0415 - absent on a host before alpha.104

    router = create_engine_actions_router(runtime=_runtime(tmp_path))
    assert "/apps/{app_name}/users/{user_id}/sessions/{session_id}/engine/stopped/end" in _paths(router)


# --- alpha.105 (04 series doc 259 / interface_spec §2.8): the readiness gate and the session stream's trigger types --------------------------------



_RUN_BODY = {"app_name": "agent", "user_id": "u1", "session_id": "s1", "new_message": {"parts": [{"text": "hi"}]}}


def _session_app(runtime) -> FastAPI:
    app = FastAPI()
    app.include_router(create_session_router(runtime=runtime, max_message_parts=10, max_message_bytes=1000, max_stream_queue=4, logger=logging.getLogger(__name__)))
    return app


async def test_start_managed_run_refuses_until_the_startup_scan_is_done(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        runtime.startup_scan_done = False
        app = _session_app(runtime)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for path in ("/run", "/runs", "/run_sse"):
                resp = await client.post(path, json=_RUN_BODY)
                assert resp.status_code == 503 and resp.json()["detail"] == {"code": "STARTUP_SCAN_PENDING"}, path
            assert await runtime.session_service.get_session("agent", "u1", "s1") is None   # nothing was created
            runtime.startup_scan_done = True
            resp = await client.post("/run", json=_RUN_BODY)
            assert resp.status_code == 200, resp.text
    finally:
        await runtime.run_manager.shutdown()


class _FakeBus:
    def __init__(self) -> None:
        self.handlers: dict[str, object] = {}
        self.unsubscribed: list[str] = []

    def subscribe(self, event_type, handler, **_kwargs):
        self.handlers[event_type] = handler
        return "sub-1"

    def unsubscribe(self, event_type, handler):
        self.unsubscribed.append(event_type)


async def test_session_events_stream_forwards_texts_but_user_turns_are_metadata_only(tmp_path):
    runtime = _runtime(tmp_path)
    bus = _FakeBus()
    runtime.bus = bus
    await runtime.session_service.create_session("agent", "u1", agent_name="agent", session_id="s1")
    router = create_session_router(runtime=runtime, max_message_parts=10, max_message_bytes=1000, max_stream_queue=8, logger=logging.getLogger(__name__))
    endpoint = next(route.endpoint for route in router.routes if route.path.endswith("/events/stream"))
    response = await endpoint(app_name="agent", user_id="u1", session_id="s1")
    handler = bus.handlers[AGENT_RESPONSE]
    for n, trigger_type in enumerate(("engine", "supply_probe", "engine_recovery", "user", "scheduled", "message", "other")):
        await handler(SimpleNamespace(data={"agent": "agent", "text": f"t{n}", "app_name": "agent", "user_id": "u1", "session_id": "s1", "session_owner": "agent",
                                            "trigger_type": trigger_type}, timestamp=float(n)))
    await handler(SimpleNamespace(data={"agent": "agent", "text": "elsewhere", "app_name": "agent", "user_id": "u1", "session_id": "s2", "trigger_type": "engine"}, timestamp=9.0))
    got = []
    async for item in response.body_iterator:
        got.append(json.loads(item["data"]))
        if len(got) == 6:
            break
    await response.body_iterator.aclose()
    assert [(g["trigger_type"], g["text"]) for g in got] == [("engine", "t0"), ("supply_probe", "t1"), ("engine_recovery", "t2"), ("user", ""), ("scheduled", "t4"), ("message", "t5")]
    assert got[3]['kind'] == 'run_changed'
    assert bus.unsubscribed == [AGENT_RESPONSE, 'session.updated']


async def test_shared_user_stream_keeps_user_boundary_and_complete_session_identity(tmp_path):
    runtime = _runtime(tmp_path)
    bus = _FakeBus()
    runtime.bus = bus
    router = create_session_router(runtime=runtime, max_message_parts=10, max_message_bytes=1000, max_stream_queue=8, logger=logging.getLogger(__name__))
    endpoint = next(route.endpoint for route in router.routes if route.path == '/users/{user_id}/events/stream')
    response = await endpoint(user_id='u1')
    handler = bus.handlers[AGENT_RESPONSE]
    for user, session, text in [('u2', 's1', 'foreign'), ('u1', 's1', 'one'), ('u1', 's2', 'two')]:
        await handler(SimpleNamespace(data=dict(agent='agent', app_name='agent', user_id=user, session_id=session,
                                               trigger_type='engine', text=text), timestamp=1.0))
    got = []
    async for message in response.body_iterator:
        got.append(json.loads(message['data']))
        if len(got) == 2:
            break
    await response.body_iterator.aclose()
    assert [data['text'] for data in got] == ['one', 'two']
    assert [data['session_id'] for data in got] == ['s1', 's2']
    assert all(data['user_id'] == 'u1' and data['app_name'] == 'agent' for data in got)
    assert len(bus.unsubscribed) == 2


async def test_session_update_start_notification_is_identity_scoped_and_has_no_acp_text(tmp_path):
    from soulbot.bus.events import SESSION_UPDATED
    runtime = _runtime(tmp_path)
    bus = _FakeBus()
    runtime.bus = bus
    router = create_session_router(runtime=runtime, max_message_parts=10, max_message_bytes=1000, max_stream_queue=8, logger=logging.getLogger(__name__))
    endpoint = next(route.endpoint for route in router.routes if route.path == '/users/{user_id}/events/stream')
    response = await endpoint(user_id='u1')
    for user in ('foreign', 'u1'):
        await bus.handlers[SESSION_UPDATED](SimpleNamespace(data=dict(app_name='agent', user_id=user,
            session_id='s1', text='must not copy raw ACP'), timestamp=1.0))
    item = await anext(response.body_iterator)
    data = json.loads(item['data'])
    assert data['kind'] == 'run_changed' and data['text'] == ''
    assert data['user_id'] == 'u1' and data['session_id'] == 's1'
    await response.body_iterator.aclose()
    assert bus.unsubscribed == [AGENT_RESPONSE, SESSION_UPDATED]
