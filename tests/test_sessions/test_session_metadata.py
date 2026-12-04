"""Session ownership checks need no event replay."""

import pytest

from soulbot.events.event import Content, Event, Part
from soulbot.sessions import InMemorySessionService
from soulbot.sessions.database_session_service import DatabaseSessionService


@pytest.mark.asyncio
async def test_database_metadata_avoids_event_deserialization(tmp_path, monkeypatch):
    pytest.importorskip("aiosqlite")
    service = DatabaseSessionService(str(tmp_path / "metadata.db"))
    session = await service.create_session("app", "user", agent_name="agent", session_id="session")
    for _ in range(40):
        await service.append_event(session, Event(author="agent", content=Content(parts=[Part(text="saved")], role="model")))
    original = Event.model_validate
    count = 0

    def validate(*args, **kwargs):
        nonlocal count
        count += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(Event, "model_validate", validate)
    for _ in range(3):
        metadata = await service.get_session_metadata("app", "user", "session")
        assert metadata.id == session.id
        assert metadata.events == []
    assert count == 0
    assert await service.get_session_metadata("app", "other-user", "session") is None
    assert await service.get_session_metadata("other-app", "user", "session") is None
    assert await service.get_session_metadata("app", "user", "session", "other-agent") is None
    full = await service.get_session("app", "user", "session")
    assert len(full.events) == 40
    assert count == 40


@pytest.mark.asyncio
async def test_legacy_backend_fallback_does_not_clear_saved_history():
    service = InMemorySessionService()
    session = await service.create_session("app", "user", agent_name="agent", session_id="session")
    await service.append_event(session, Event(author="agent", content=Content(parts=[Part(text="saved")], role="model")))
    metadata = await service.get_session_metadata("app", "user", "session")
    assert metadata.events == []
    assert len((await service.get_session("app", "user", "session")).events) == 1
    assert await service.get_session_metadata("app", "other-user", "session") is None
