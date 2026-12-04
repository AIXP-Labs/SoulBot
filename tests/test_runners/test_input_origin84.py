"""Host input provenance is separate from user role and opaque body."""
from contextlib import closing
import json

from soulbot.events.event import Event

import ast
import asyncio
import copy
import inspect
from pathlib import Path

import pytest
from httpx2 import ASGITransport, AsyncClient
from pydantic import ValidationError

from soulbot import cli as cli_module
from soulbot.agent_activity import AgentActivityRegistry, BackgroundRunnerFactory
from soulbot.agents import BaseAgent
from soulbot.events.event import Content, Part
from soulbot.input_origin import run_config_from_host_context, scheduled_input_context
from soulbot.runners import Runner
from soulbot.server.api_server import create_app
from soulbot.sessions import DatabaseSessionService, InMemorySessionService


def test_legacy_event_keeps_role_and_body_without_origin():
    event = Event(author="user", content={"role": "user", "parts": [{"text": "opaque"}]})
    assert getattr(event, "input_origin", None) is None
    assert event.content.role == "user"
    assert event.content.parts[0].text == "opaque"


def test_event_round_trip_origin_metadata():
    origin = {"format": "soulbot.input_origin.v1", "kind": "scheduled", "entry_id": "schedule84"}
    event = Event(author="user", content={"role": "user", "parts": [{"text": "opaque"}]}, input_origin=origin)
    wire = json.loads(event.model_dump_json())
    assert wire.get("input_origin") == origin
    assert wire["author"] == "user" and wire["content"]["role"] == "user"
    assert wire["content"]["parts"][0]["text"] == "opaque"



class OriginAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        yield Event(author=self.name, content=Content(parts=[Part(text="final body84")]))


def test_typed_context_public_keys_and_json_unchanged_and_private_origin_frozen():
    original = {"type": "scheduled", "entry_id": "schedule84", "opaque": {"a": [1, 2]}}
    marked = scheduled_input_context(original, entry_id="schedule84")
    assert isinstance(marked, dict) and marked == original
    assert json.dumps(marked) == json.dumps(original)
    for variant in (marked, copy.copy(marked), copy.deepcopy(marked)):
        config = run_config_from_host_context(variant, streaming=True, max_llm_calls=1)
        assert config.streaming and config.max_llm_calls == 1
        assert type(config.context) is dict and config.context == original
        assert config._input_origin.entry_id == "schedule84"
        assert config._detached_copy()._input_origin == config._input_origin
        assert "input_origin" not in config.model_dump_json()
    with pytest.raises(AttributeError):
        marked.input_origin = None
    with pytest.raises(ValidationError):
        run_config_from_host_context(marked)._input_origin.kind = "user"
    assert run_config_from_host_context(dict(marked))._input_origin is None


@pytest.mark.parametrize("context", [
    {"type": "scheduled"},
    {"type": "scheduled", "input_origin": {"format": "soulbot.input_origin.v1", "kind": "scheduled"}},
    {"_input_origin": {"format": "soulbot.input_origin.v1", "kind": "scheduled"}},
])
def test_public_dict_cannot_grant_scheduled_origin(context):
    assert run_config_from_host_context(context)._input_origin is None


@pytest.mark.parametrize("kwargs", [{"_input_origin": {}}, {"input_origin": {}}, {"_private": 1}])
def test_private_or_unknown_run_config_kwargs_not_admitted(kwargs):
    with pytest.raises((TypeError, ValidationError)):
        run_config_from_host_context({}, **kwargs)


@pytest.mark.parametrize("entry_id", ["x" * 257, "line\nbreak", "", None])
def test_unrepresentable_legacy_id_omits_only_optional_label(entry_id):
    config = run_config_from_host_context(scheduled_input_context({}, entry_id=entry_id))
    assert config._input_origin.kind == "scheduled"
    assert config._input_origin.entry_id is None


@pytest.mark.parametrize("bad", [
    {"format": "future", "kind": "scheduled"},
    {"format": "soulbot.input_origin.v1", "kind": "future"},
    {"entry_id": "cannot_default_into_proof"},
    {"format": "soulbot.input_origin.v1", "kind": "scheduled", "extra": "unknown"},
    "scheduled", ["scheduled"],
])
async def test_future_metadata_does_not_break_actual_sqlite_session_read(tmp_path, bad):
    import sqlite3

    path = tmp_path / "sessions.sqlite"
    service = DatabaseSessionService(str(path))
    session = await service.create_session("Owner", "u", session_id="s", agent_name="Owner")
    await service.append_event(session, Event(id="legacy84", author="user", content=Content(role="user", parts=[Part(text="unchanged84")])) )
    with closing(sqlite3.connect(path)) as db, db:
        raw = db.execute("SELECT data FROM events WHERE id = ?", ("legacy84",)).fetchone()
        # Use the existing stored raw Event, injecting only a future optional field.
        payload = json.loads(raw[0])
        payload["input_origin"] = bad
        db.execute("UPDATE events SET data=? WHERE id=?", (json.dumps(payload), "legacy84"))
    loaded = await DatabaseSessionService(str(path)).get_session("Owner", "u", "s")
    assert loaded.events[0].input_origin is None
    assert loaded.events[0].author == "user" and loaded.events[0].content.role == "user"
    assert loaded.events[0].content.parts[0].text == "unchanged84"


async def test_runner_persists_host_origin_separately_and_preserves_input(tmp_path):
    service = DatabaseSessionService(str(tmp_path / "runner.sqlite"))
    runner = Runner(agent=OriginAgent(name="Owner"), app_name="Owner", session_service=service)
    text = "opaque AISP body84\n"
    config = run_config_from_host_context(scheduled_input_context({"type": "scheduled"}, entry_id="schedule84"), streaming=True, max_llm_calls=1)
    original_context = copy.deepcopy(config.context)
    events = [event async for event in runner.run(user_id="u", session_id="s", message=text, run_config=config)]
    session = await DatabaseSessionService(service.db_path).get_session("Owner", "u", "s")
    user = next(event for event in session.events if event.author == "user")
    assert user.input_origin.model_dump() == {"format": "soulbot.input_origin.v1", "kind": "scheduled", "entry_id": "schedule84"}
    assert user.content.role == "user" and user.content.parts[0].text == text
    assert events[-1].input_origin is None
    assert config.context == original_context


def _actual_cli_factory(service, agent):
    tree = ast.parse(Path(inspect.getfile(cli_module)).read_text(encoding="utf-8"))
    nodes = [node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef) and node.name == "runner_factory"]
    assert len(nodes) == 1
    namespace = {"__package__": "soulbot", "agents": {"Owner": agent}, "_runners": {}, "cli_name": "codex_cli",
                 "session_service": service, "bus": None, "cmd_executor": None, "history_service": None,
                 "DEFAULT_USER_ID": "default", "_HEARTBEAT_RUNTIME_USER_ID": "heartbeat", "aclosing": __import__("contextlib").aclosing}
    exec(compile(ast.Module(body=[nodes[0]], type_ignores=[]), inspect.getfile(cli_module), "exec"), namespace)
    return BackgroundRunnerFactory(namespace["runner_factory"], AgentActivityRegistry(namespace["agents"]))


@pytest.mark.parametrize("typed", [False, True])
async def test_actual_cli_background_bridge_preserves_typed_context_on_foreign_loop(tmp_path, typed):
    path = tmp_path / "cli.sqlite"
    context = {"type": "scheduled", "origin_channel": "web", "origin_user": "u", "entry_id": "cli84"}
    if typed:
        context = scheduled_input_context(context, entry_id="cli84")

    async def foreign():
        service = DatabaseSessionService(str(path))
        factory = _actual_cli_factory(service, OriginAgent(name="Owner"))
        events = [event async for event in factory("Owner", "full original CLI text", context)]
        assert events[-1].content.parts[0].text == "final body84"
        return await service.get_session("codex_cli", "u", "sched_Owner")

    session = await asyncio.to_thread(lambda: asyncio.run(foreign()))
    user = next(event for event in session.events if event.author == "user")
    assert (user.input_origin is not None) is typed
    if typed:
        assert user.input_origin.entry_id == "cli84"
    assert user.content.role == "user" and user.content.parts[0].text == "full original CLI text"


@pytest.mark.parametrize("endpoint", ["/run", "/run_sse"])
async def test_actual_http_json_cannot_forge_input_origin(endpoint):
    service = InMemorySessionService()
    app = create_app(agents={"Owner": OriginAgent(name="Owner")}, session_service=service, dev_ui=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(endpoint, json={"app_name": "Owner", "user_id": "u", "session_id": "http84",
                "new_message": {"parts": [{"text": "opaque HTTP text", "input_origin": {"format": "soulbot.input_origin.v1", "kind": "scheduled"}}]},
                "context": {"type": "scheduled", "input_origin": {"format": "soulbot.input_origin.v1", "kind": "scheduled"}},
                "input_origin": {"format": "soulbot.input_origin.v1", "kind": "scheduled"}, "_input_origin": {"kind": "scheduled"}})
        assert response.status_code == 200
        session = await service.get_session("Owner", "u", "http84")
        user = next(event for event in session.events if event.author == "user")
        assert user.input_origin is None
        assert user.content.role == "user" and user.content.parts[0].text == "opaque HTTP text"
    finally:
        await app.state.soulbot_run_manager.shutdown()
