"""The existing DELETE route respects the explicit independent App target."""
import pytest
from httpx2 import ASGITransport, AsyncClient

from soulbot.agents import BaseAgent
from soulbot.events import Content, Event, Part
from soulbot.runs import SessionRunManager, SQLiteRunStore
from soulbot.server.api_server import create_app
from soulbot.sessions import DatabaseSessionService


class NeverRunAgent(BaseAgent):
    calls: int = 0

    async def _run_async_impl(self, ctx):
        self.calls += 1
        raise AssertionError("Deletion must not invoke an Agent")
        yield  # pragma: no cover


@pytest.mark.parametrize("target", ["AppA", "AppB"])
async def test_independent_apps_equal_sid_delete_only_explicit_target(tmp_path, target):
    sessions = DatabaseSessionService(str(tmp_path / "sessions.db"))
    for app in ("AppA", "AppB"):
        session = await sessions.create_session(app, "default", session_id="shared", agent_name=app)
        await sessions.append_event(session, Event(author="user", content=Content(role="user", parts=[Part(text=app + " original body")])) )
    agents = {name: NeverRunAgent(name=name, engine_backend=None) for name in ("AppA", "AppB")}
    manager = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    app = create_app(agents=agents, session_service=sessions, run_manager=manager, dev_ui=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.delete(f"/apps/{target}/users/default/sessions/shared?end_stopped=true")
        assert response.status_code == 200
        assert response.json()["session_deleted"] == 1
        assert await sessions.get_session(target, "default", "shared") is None
        other = "AppB" if target == "AppA" else "AppA"
        retained = await sessions.get_session(other, "default", "shared")
        assert retained.events[0].content.parts[0].text == other + " original body"
        assert all(agent.calls == 0 for agent in agents.values())
    finally:
        await manager.shutdown()
