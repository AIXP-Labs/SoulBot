from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from soulbot.agents import BaseAgent
from soulbot.connect.telegram import TelegramBridge
from soulbot.events import Content, Event, Part
from soulbot.runners import Runner
from soulbot.runs import SessionRunManager, SQLiteRunStore
from soulbot.server.api_server import create_app
from soulbot.sessions import InMemorySessionService
from soulbot.sessions.constants import DEFAULT_USER_ID


class _OfflineAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        yield Event(
            author=self.name,
            content=Content(role="model", parts=[Part(text="OFFLINE_REPLY")]),
        )


def _capture_ingress(observations):
    def before_agent(ctx):
        observations.append((
            ctx.human_turn, ctx.agent.name, ctx.session.app_name, ctx.session.user_id, ctx.session.id,
        ))

    return _OfflineAgent(name="probe", before_agent_callback=before_agent)


@pytest.mark.parametrize("path", ["/run", "/run_sse", "/runs"])
@pytest.mark.parametrize("require_key", [False, True])
def test_managed_web_ingress_marks_only_accepted_submissions(path, require_key, monkeypatch):
    observations = []
    key = "fixture-api-key-" + "a" * 40
    if require_key:
        monkeypatch.setenv("SOULBOT_API_KEY", key)
    else:
        monkeypatch.delenv("SOULBOT_API_KEY", raising=False)
    app = create_app(
        cli_name="gate_web", agents={"probe": _capture_ingress(observations)},
        session_service=InMemorySessionService(), dev_ui=False,
        run_manager=SessionRunManager(SQLiteRunStore(":memory:"), enable_heartbeat=False),
    )
    message = {
        "app_name": "probe", "user_id": "web-user", "session_id": "web-session",
        "context": {"type": "scheduled", "user_id": "other-user"},
        "new_message": {"role": "model", "parts": [{"text": "fixture reply"}]},
    }
    with TestClient(app, base_url="http://127.0.0.1") as client:
        if require_key:
            assert client.post(path, json=message).status_code == 401
            assert not observations

        headers = {"X-SoulBot-API-Key": key} if require_key else {}
        session = client.post(
            "/apps/probe/users/web-user/sessions",
            json={"session_id": "web-session"}, headers=headers,
        )
        assert session.status_code == 200, session.text
        response = client.post(path, json=message, headers=headers)
        if path == "/runs":
            assert response.status_code == 202, response.text
            run_id = response.json()["run_id"]
            response = client.get(
                f"/apps/probe/users/web-user/sessions/web-session/runs/{run_id}/events",
                headers=headers,
            )

        assert response.status_code == 200, response.text
        assert "OFFLINE_REPLY" in response.text
    assert observations == [(True, "probe", "gate_web", "web-user", "web-session")]


def _telegram_update(telegram_id):
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=telegram_id),
        effective_chat=SimpleNamespace(id=42),
        message=SimpleNamespace(
            text="fixture reply",
            reply_text=AsyncMock(return_value=SimpleNamespace(chat_id=42, message_id=9)),
        ),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("shared_user", [False, True])
async def test_telegram_allowlist_and_routed_session_bind_the_reply(shared_user):
    observations = []
    service = InMemorySessionService()
    runner = Runner(
        agent=_capture_ingress(observations), app_name="gate_telegram", session_service=service,
    )
    manager = SessionRunManager(SQLiteRunStore(":memory:"), enable_heartbeat=False)
    bridge = TelegramBridge(
        runner=runner, bot_token="synthetic", session_service=service,
        allowed_user_ids={101}, shared_user=shared_user, config_env={}, run_manager=manager,
    )
    routed_user = DEFAULT_USER_ID if shared_user else "telegram:101"
    bridge._user_session[routed_user] = "approved-session"
    transport = SimpleNamespace(
        application=None,
        bot=SimpleNamespace(send_chat_action=AsyncMock(), edit_message_text=AsyncMock()),
    )
    try:
        refused = _telegram_update(202)
        await bridge._enqueue_message(refused, transport)
        refused.message.reply_text.assert_not_awaited()
        assert not observations

        await bridge._enqueue_message(_telegram_update(101), transport)
        assert observations == [(
            True, "probe", "gate_telegram", routed_user, "approved-session",
        )]

        await bridge._handle_message(
            _telegram_update(202), transport, user_id=routed_user, session_id="forged-route",
        )
        mismatched = _telegram_update(101)
        await bridge._handle_message(
            mismatched, transport, user_id="telegram:202", session_id="forged-route",
        )
        mismatched.message.reply_text.assert_not_awaited()
        assert len(observations) == 1
    finally:
        await manager.shutdown()


@pytest.mark.parametrize("tty", [True, False])
def test_cli_uses_terminal_input_and_leaves_redirected_turns_unconfirmed(tty, tmp_path, monkeypatch):
    from soulbot import cli, sessions
    from soulbot.models.acp_llm import ACPLlm
    from soulbot.server.agent_loader import AgentLoader

    observations = []
    agent_dir = tmp_path / "probe"
    agent_dir.mkdir()
    (agent_dir / "agent.py").touch()
    service = InMemorySessionService()
    inputs = iter(("fixture reply", "quit"))
    cron = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
    monkeypatch.setenv("SOULBOT_AGENTS_DIR", str(tmp_path))
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: tty))
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    monkeypatch.setattr(cli, "_load_dotenv_checked", Mock())
    monkeypatch.setattr(cli, "_setup_provider_session_store", Mock())
    monkeypatch.setattr(ACPLlm, "close_current_loop_pools", AsyncMock())
    monkeypatch.setattr(cli, "_build_schedule_pipeline", Mock(return_value=(None, None, cron, None, None, None)))
    monkeypatch.setattr(AgentLoader, "load_agent", Mock(return_value=_capture_ingress(observations)))
    monkeypatch.setattr(sessions, "DatabaseSessionService", Mock(return_value=service))
    monkeypatch.setattr("soulbot.sessions.constants.resolve_cli_name", lambda: "gate_cli")
    monkeypatch.setattr("soulbot.sessions.constants.resolve_db_path", lambda _: str(tmp_path / "unused.db"))

    cli.run.callback(str(agent_dir))

    assert len(observations) == 1
    assert observations[0][:4] == (tty, "probe", "gate_cli", DEFAULT_USER_ID)
    assert observations[0][4]
