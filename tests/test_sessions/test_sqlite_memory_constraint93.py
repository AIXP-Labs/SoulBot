"""SQLite per-call connections explicitly reject private in-memory databases."""
from pathlib import Path

import pytest

from soulbot.sessions import DatabaseSessionService, InMemorySessionService


@pytest.mark.parametrize("db_path", [":memory:", Path(":memory:")])
def test_sqlite_memory_is_rejected_at_construction_before_resources(monkeypatch, db_path):
    import aiosqlite

    def prohibited(*_args, **_kwargs):
        raise AssertionError("No SQLite connection/thread may start")

    monkeypatch.setattr(aiosqlite, "connect", prohibited)
    with pytest.raises(ValueError, match="InMemorySessionService"):
        DatabaseSessionService(db_path)


@pytest.mark.parametrize("kind", ["file", "official_memory"])
async def test_original92_supported_session_backends_still_create_and_read(tmp_path, kind):
    svc = DatabaseSessionService(str(tmp_path / "sessions.db")) if kind == "file" else InMemorySessionService()
    created = await svc.create_session("app", "user", session_id="same", agent_name="A")
    read = await svc.get_session("app", "user", "same")
    assert read is not None and read.lifecycle_id == created.lifecycle_id


async def test_two_file_services_preserve_existing_rows_and_generation(tmp_path):
    path = tmp_path / "sessions.db"
    first = DatabaseSessionService(str(path))
    old = await first.create_session("app", "user", session_id="same", agent_name="A", state={"key": "value"})
    second = DatabaseSessionService(path)
    read = await second.get_session("app", "user", "same")
    for current in (read, await first.get_session("app", "user", "same")):
        assert current.model_dump(exclude={"state"}) == old.model_dump(exclude={"state"})
        assert current.state.to_dict() == old.state.to_dict() == {"key": "value"}
