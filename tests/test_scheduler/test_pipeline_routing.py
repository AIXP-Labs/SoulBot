"""Integration tests for schedule pipeline identity and session routing."""

import asyncio
from unittest.mock import AsyncMock

from pydantic import Field

from soulbot.agents import BaseAgent
from soulbot.cli import _HEARTBEAT_RUNTIME_USER_ID, _build_schedule_pipeline
from soulbot.events.event import Content, Event, Part
from soulbot.sessions import InMemorySessionService


class _CaptureAgent(BaseAgent):
    observations: list[tuple[str, str]] = Field(default_factory=list, exclude=True)

    async def _run_async_impl(self, ctx):
        self.observations.append((ctx.session.user_id, ctx.session.id))
        yield Event(
            author=self.name,
            content=Content(role="model", parts=[Part(text="done")]),
        )


async def test_pipeline_routes_to_origin_user_and_current_agent_session(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("SOULBOT_ENABLE_MESSAGING", "false")
    service = InMemorySessionService()
    session = await service.create_session(
        "test_cli",
        "telegram:42",
        agent_name="entry_agent",
        session_id="shared-session",
    )
    await service.update_last_agent(
        "test_cli", "telegram:42", session.id, "worker",
    )
    agent = _CaptureAgent(name="worker")
    _, _, _, schedule_service, _, message_service = _build_schedule_pipeline(
        agents={"worker": agent},
        session_service=service,
        agents_dir=str(tmp_path),
        cli_name="test_cli",
    )

    events = [
        event async for event in schedule_service._runner_factory(
            "worker",
            "scheduled work",
            {"type": "scheduled", "origin_user": "telegram:42"},
        )
    ]

    assert events
    assert agent.observations == [("telegram:42", "shared-session")]
    assert message_service is None
    sessions = await service.list_all_sessions("test_cli", "telegram:42")
    assert [item.id for item in sessions] == ["shared-session"]


async def test_pipeline_falls_back_without_reusing_another_agents_current_session(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("SOULBOT_ENABLE_MESSAGING", "false")
    service = InMemorySessionService()
    session = await service.create_session(
        "test_cli", "web-user", agent_name="worker", session_id="switched-away",
    )
    await service.update_last_agent(
        "test_cli", "web-user", session.id, "other_agent",
    )
    agent = _CaptureAgent(name="worker")
    _, _, _, schedule_service, _, _ = _build_schedule_pipeline(
        agents={"worker": agent},
        session_service=service,
        agents_dir=str(tmp_path),
        cli_name="test_cli",
    )

    async for _ in schedule_service._runner_factory(
        "worker", "scheduled work", {"origin_user": "web-user"},
    ):
        pass

    assert agent.observations == [("web-user", "sched_worker")]


async def test_heartbeat_pipeline_isolated_from_interactive_session(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("SOULBOT_ENABLE_MESSAGING", "false")
    service = InMemorySessionService()
    await service.create_session(
        "test_cli",
        "default",
        agent_name="worker",
        session_id="interactive-session",
    )
    agent = _CaptureAgent(name="worker")
    _, _, _, schedule_service, _, _ = _build_schedule_pipeline(
        agents={"worker": agent},
        session_service=service,
        agents_dir=str(tmp_path),
        cli_name="test_cli",
    )

    events = [
        event async for event in schedule_service._runner_factory(
            "worker",
            "heartbeat wakeup",
            {
                "type": "scheduled",
                "entry_id": "hb_worker",
                "origin_channel": "heartbeat",
                "origin_user": "default",
            },
        )
    ]

    assert events
    assert agent.observations == [
        (_HEARTBEAT_RUNTIME_USER_ID, "heartbeat_worker")
    ]
    interactive = await service.list_all_sessions("test_cli", "default")
    heartbeat = await service.list_all_sessions(
        "test_cli", _HEARTBEAT_RUNTIME_USER_ID
    )
    assert [item.id for item in interactive] == ["interactive-session"]
    assert [item.id for item in heartbeat] == ["heartbeat_worker"]


async def test_message_dispatch_preserves_origin_user_session(tmp_path, monkeypatch):
    monkeypatch.setenv("SOULBOT_ENABLE_MESSAGING", "true")
    service = InMemorySessionService()
    session = await service.create_session(
        "test_cli",
        "telegram:42",
        agent_name="entry_agent",
        session_id="shared-message-session",
    )
    await service.update_last_agent(
        "test_cli", "telegram:42", session.id, "worker",
    )
    agent = _CaptureAgent(name="worker")
    _, _, _, _, _, message_service = _build_schedule_pipeline(
        agents={"worker": agent},
        session_service=service,
        agents_dir=str(tmp_path),
        cli_name="test_cli",
    )
    assert message_service is not None

    result = await message_service.send(
        to_agent="worker",
        from_agent="entry_agent",
        aisop=[],
        origin_channel="telegram",
        origin_user="telegram:42",
    )
    await asyncio.gather(*list(message_service._tasks.values()))

    assert result["status"] == "pending"
    assert agent.observations == [("telegram:42", "shared-message-session")]
    await message_service.close()


async def test_pipeline_refreshes_runner_when_shared_agent_registry_changes(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("SOULBOT_ENABLE_MESSAGING", "false")
    service = InMemorySessionService()
    first = _CaptureAgent(name="worker")
    second = _CaptureAgent(name="worker")
    registry = {"worker": first}
    _, _, _, schedule_service, _, _ = _build_schedule_pipeline(
        agents=registry,
        session_service=service,
        agents_dir=str(tmp_path),
        cli_name="test_cli",
    )

    async for _ in schedule_service._runner_factory(
        "worker", "first", {"origin_user": "web-user"},
    ):
        pass
    registry["worker"] = second
    async for _ in schedule_service._runner_factory(
        "worker", "second", {"origin_user": "web-user"},
    ):
        pass
    del registry["worker"]
    removed_events = [
        event async for event in schedule_service._runner_factory(
            "worker", "removed", {"origin_user": "web-user"},
        )
    ]

    assert len(first.observations) == 1
    assert len(second.observations) == 1
    assert removed_events == []


async def test_heartbeat_catch_up_is_consumed_once_across_repeated_starts(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("SOULBOT_ENABLE_MESSAGING", "false")
    monkeypatch.setattr(
        "soulbot.scheduler.heartbeat.register_heartbeats",
        lambda agents, service: (1, ["hb_worker", "hb_worker"]),
    )
    service = InMemorySessionService()
    agent = _CaptureAgent(name="worker")
    _, _, cron, schedule_service, _, _ = _build_schedule_pipeline(
        agents={"worker": agent},
        session_service=service,
        agents_dir=str(tmp_path),
        cli_name="test_cli",
    )
    schedule_service.fire_now = AsyncMock(return_value={"status": "completed"})

    try:
        await asyncio.gather(cron.start(), cron.start())
        await cron.start()
    finally:
        await cron.stop()

    schedule_service.fire_now.assert_awaited_once_with(entry_id="hb_worker")
