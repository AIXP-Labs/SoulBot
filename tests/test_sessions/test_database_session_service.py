# ruff: noqa: E402
"""Tests for DatabaseSessionService (SQLite)."""

import asyncio
import math
import sqlite3
import threading
import time

import pytest

# Skip all tests if aiosqlite is not installed
aiosqlite = pytest.importorskip("aiosqlite")

from soulbot.agents import BaseAgent
from soulbot.events.event import Content, Event, Part, ProviderReasoningDelta
from soulbot.events.event_actions import EventActions
from soulbot.runners import Runner
from soulbot.sessions import SessionAlreadyExistsError
from soulbot.sessions.database_session_service import DatabaseSessionService


@pytest.fixture
async def service(tmp_path):
    db_path = str(tmp_path / "test_sessions.db")
    svc = DatabaseSessionService(db_path=db_path)
    return svc


class TestDatabaseSessionService:
    def test_session_run_lock_coordinates_instances_and_event_loops(self, tmp_path):
        db_path = str(tmp_path / "shared-lock.db")
        first_service = DatabaseSessionService(db_path)
        second_service = DatabaseSessionService(db_path)
        holder_entered = threading.Event()
        waiter_entered = threading.Event()
        release_holder = threading.Event()
        errors: list[BaseException] = []

        def hold_lock() -> None:
            async def run() -> None:
                async with first_service.session_run_lock("app", "user", "session"):
                    holder_entered.set()
                    if not await asyncio.to_thread(release_holder.wait, 3):
                        raise TimeoutError("test did not release the session lock")

            try:
                asyncio.run(run())
            except BaseException as exc:
                errors.append(exc)

        def wait_for_lock() -> None:
            async def run() -> None:
                async with second_service.session_run_lock("app", "user", "session"):
                    waiter_entered.set()

            try:
                asyncio.run(run())
            except BaseException as exc:
                errors.append(exc)

        holder = threading.Thread(target=hold_lock, daemon=True)
        waiter = threading.Thread(target=wait_for_lock, daemon=True)
        holder.start()
        assert holder_entered.wait(2)
        waiter.start()
        assert not waiter_entered.wait(0.1)

        release_holder.set()
        holder.join(5)
        waiter.join(5)

        assert not holder.is_alive()
        assert not waiter.is_alive()
        assert waiter_entered.is_set()
        assert errors == []
        assert first_service._session_run_locks == {}

    @pytest.mark.asyncio
    async def test_cancelled_session_lock_waiter_does_not_leak_registry(
        self, tmp_path,
    ):
        db_path = str(tmp_path / "cancelled-lock.db")
        first_service = DatabaseSessionService(db_path)
        second_service = DatabaseSessionService(db_path)

        async def wait_for_lock() -> None:
            async with second_service.session_run_lock("app", "user", "session"):
                pytest.fail("cancelled waiter unexpectedly acquired the lock")

        async with first_service.session_run_lock("app", "user", "session"):
            waiter = asyncio.create_task(wait_for_lock())
            await asyncio.sleep(0.03)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter

        assert first_service._session_run_locks == {}

    @pytest.mark.asyncio
    async def test_concurrent_first_access_initializes_schema_once(self, service):
        connections = await asyncio.gather(*(service._get_db() for _ in range(12)))
        try:
            cursor = await connections[0].execute("PRAGMA table_info(sessions)")
            columns = {row[1] for row in await cursor.fetchall()}
        finally:
            await asyncio.gather(*(db.close() for db in connections))

        assert {"title", "created_at", "last_agent", "agent_name"} <= columns

    @pytest.mark.asyncio
    async def test_cancelled_initialization_closes_its_connection(
        self, service, monkeypatch,
    ):
        started = asyncio.Event()
        never = asyncio.Event()

        class FakeDb:
            row_factory = None
            closed = False

            async def execute(self, _statement):
                return None

            async def close(self):
                self.closed = True

        db = FakeDb()

        async def connect(_path, *, timeout):
            assert timeout == 30
            return db

        async def blocked_create_tables(_db):
            started.set()
            await never.wait()

        monkeypatch.setattr(aiosqlite, "connect", connect)
        monkeypatch.setattr(service, "_create_tables", blocked_create_tables)

        task = asyncio.create_task(service._get_db())
        await started.wait()
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task
        assert db.closed is True

    @pytest.mark.asyncio
    async def test_connection_close_survives_repeated_cancellation(
        self, service, monkeypatch,
    ):
        query_started = asyncio.Event()
        close_started = asyncio.Event()
        release_close = asyncio.Event()
        close_cancelled = asyncio.Event()
        closed = asyncio.Event()

        class Cursor:
            async def close(self):
                pass

            async def fetchone(self):
                query_started.set()
                await asyncio.Event().wait()

        class FakeDb:
            async def execute(self, *_args):
                return Cursor()

            async def close(self):
                close_started.set()
                try:
                    await release_close.wait()
                except asyncio.CancelledError:
                    close_cancelled.set()
                    raise
                closed.set()

        async def get_db():
            return FakeDb()

        monkeypatch.setattr(service, "_get_db", get_db)
        loading = asyncio.create_task(service.get_session("app", "u1", "s1"))
        await query_started.wait()
        loading.cancel()
        await close_started.wait()
        loading.cancel()
        await asyncio.sleep(0)

        assert not close_cancelled.is_set()
        release_close.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(loading, timeout=0.5)
        assert closed.is_set()

    def test_concurrent_first_access_across_event_loops(self, tmp_path):
        service = DatabaseSessionService(str(tmp_path / "cross_loop.db"))
        started = threading.Event()
        release = threading.Event()
        errors: list[BaseException] = []
        original_create_tables = service._create_tables

        async def delayed_create_tables(db):
            started.set()
            await asyncio.to_thread(release.wait, 3)
            await original_create_tables(db)

        service._create_tables = delayed_create_tables

        def create(session_id: str) -> None:
            async def run() -> None:
                await asyncio.wait_for(
                    service.create_session(
                        "app", "user", agent_name="agent", session_id=session_id,
                    ),
                    timeout=4,
                )

            try:
                asyncio.run(run())
            except BaseException as exc:
                errors.append(exc)

        first = threading.Thread(target=create, args=("first",), daemon=True)
        second = threading.Thread(target=create, args=("second",), daemon=True)
        first.start()
        assert started.wait(2)
        second.start()
        time.sleep(0.1)
        release.set()
        first.join(5)
        second.join(5)

        assert not first.is_alive()
        assert not second.is_alive()
        assert errors == []

    def test_schema_initialization_is_shared_across_service_instances(self, tmp_path):
        db_path = str(tmp_path / "shared-init.db")
        first_service = DatabaseSessionService(db_path)
        second_service = DatabaseSessionService(db_path)
        first_started = threading.Event()
        release_first = threading.Event()
        second_finished = threading.Event()
        errors: list[BaseException] = []
        original_create_tables = first_service._create_tables

        async def delayed_create_tables(db):
            first_started.set()
            if not await asyncio.to_thread(release_first.wait, 3):
                raise TimeoutError("test did not release schema initialization")
            await original_create_tables(db)

        first_service._create_tables = delayed_create_tables

        def create(service, session_id: str, finished=None) -> None:
            async def run() -> None:
                await service.create_session(
                    "app",
                    "user",
                    agent_name="agent",
                    session_id=session_id,
                )

            try:
                asyncio.run(run())
            except BaseException as exc:
                errors.append(exc)
            finally:
                if finished is not None:
                    finished.set()

        first = threading.Thread(
            target=create,
            args=(first_service, "first"),
            daemon=True,
        )
        second = threading.Thread(
            target=create,
            args=(second_service, "second", second_finished),
            daemon=True,
        )
        first.start()
        assert first_started.wait(2)
        second.start()
        assert not second_finished.wait(0.1)

        release_first.set()
        first.join(5)
        second.join(5)

        assert not first.is_alive()
        assert not second.is_alive()
        assert errors == []

    @pytest.mark.asyncio
    async def test_create_session(self, service):
        session = await service.create_session("app", "u1", agent_name="test", session_id="s1")
        assert session.id == "s1"
        assert session.app_name == "app"
        assert session.user_id == "u1"

    @pytest.mark.asyncio
    async def test_create_session_auto_id(self, service):
        session = await service.create_session("app", "u1", agent_name="test")
        assert session.id  # Should have an auto-generated UUID

    @pytest.mark.asyncio
    async def test_duplicate_session_is_rejected(self, service):
        await service.create_session(
            "app", "u1", agent_name="first", session_id="same"
        )

        with pytest.raises(SessionAlreadyExistsError):
            await service.create_session(
                "app", "u1", agent_name="second", session_id="same"
            )

    @pytest.mark.asyncio
    async def test_create_with_state(self, service):
        session = await service.create_session("app", "u1", agent_name="test", state={"key": "val"})
        assert session.state["key"] == "val"

    @pytest.mark.asyncio
    async def test_create_rejects_nonfinite_state_without_persisting(self, service):
        with pytest.raises(ValueError):
            await service.create_session(
                "app",
                "u1",
                agent_name="test",
                session_id="invalid-state",
                state={"score": float("nan")},
            )

        assert await service.get_session("app", "u1", "invalid-state") is None

    @pytest.mark.asyncio
    async def test_initial_temp_state_remains_live_but_is_not_persisted(self, service):
        session = await service.create_session(
            "app",
            "u1",
            agent_name="test",
            session_id="s1",
            state={"keep": "yes", "temp:scratch": "live only"},
        )

        loaded = await service.get_session("app", "u1", "s1")

        assert session.state["temp:scratch"] == "live only"
        assert loaded.state["keep"] == "yes"
        assert "temp:scratch" not in loaded.state

    @pytest.mark.asyncio
    async def test_get_session(self, service):
        await service.create_session("app", "u1", agent_name="test", session_id="s1")
        session = await service.get_session("app", "u1", "s1")
        assert session is not None
        assert session.id == "s1"

    @pytest.mark.asyncio
    async def test_get_nonexistent(self, service):
        session = await service.get_session("app", "u1", "nope")
        assert session is None

    @pytest.mark.asyncio
    async def test_list_sessions(self, service):
        await service.create_session("app", "u1", agent_name="test", session_id="s1")
        await service.create_session("app", "u1", agent_name="test", session_id="s2")
        await service.create_session("app", "u2", agent_name="test", session_id="s3")

        sessions = await service.list_sessions("app", "u1", agent_name="test")
        assert len(sessions) == 2
        ids = {s.id for s in sessions}
        assert ids == {"s1", "s2"}

    @pytest.mark.asyncio
    async def test_delete_session(self, service):
        await service.create_session("app", "u1", agent_name="test", session_id="s1")
        await service.delete_session("app", "u1", "s1")
        assert await service.get_session("app", "u1", "s1") is None

    @pytest.mark.asyncio
    async def test_append_event(self, service):
        session = await service.create_session("app", "u1", agent_name="test", session_id="s1")
        event = Event(
            author="user",
            content=Content(role="user", parts=[Part(text="Hello")]),
        )
        await service.append_event(session, event)

        # Reload session from DB
        loaded = await service.get_session("app", "u1", "s1")
        assert len(loaded.events) == 1
        assert loaded.events[0].content.parts[0].text == "Hello"

    @pytest.mark.asyncio
    async def test_append_event_with_state(self, service):
        session = await service.create_session("app", "u1", agent_name="test", session_id="s1")
        event = Event(
            author="agent",
            content=Content(role="model", parts=[Part(text="Hi")]),
            actions=EventActions(state_delta={"count": 1}),
        )
        await service.append_event(session, event)

        # Reload and check state was persisted
        loaded = await service.get_session("app", "u1", "s1")
        assert loaded.state["count"] == 1

    @pytest.mark.asyncio
    async def test_nested_live_state_mutation_is_event_sourced(self, service):
        session = await service.create_session(
            "app",
            "u1",
            agent_name="test",
            session_id="nested-state",
            state={"profile": {"tags": []}},
        )
        session.state["profile"]["tags"].append("durable")
        event = Event(author="agent")

        await service.append_event(session, event)

        assert event.actions.state_delta == {
            "profile": {"tags": ["durable"]},
        }
        loaded = await service.get_session(
            "app",
            "u1",
            "nested-state",
        )
        assert loaded.state["profile"] == {"tags": ["durable"]}

    @pytest.mark.asyncio
    async def test_runner_persists_state_written_after_final_yield(self, service):
        class TailWriter(BaseAgent):
            async def _run_async_impl(self, ctx):
                yield Event(
                    author=self.name,
                    content=Content(role="model", parts=[Part(text="done")]),
                )
                ctx.session.state["tail"] = {"items": ["durable"]}

        runner = Runner(
            agent=TailWriter(name="tail-writer"),
            app_name="app",
            session_service=service,
        )

        delivered = [
            event
            async for event in runner.run(
                user_id="u1",
                session_id="tail-state",
                message="run",
            )
        ]
        loaded = await service.get_session("app", "u1", "tail-state")

        assert [event.content.parts[0].text for event in delivered] == ["done"]
        assert loaded.state.to_dict() == {
            "tail": {"items": ["durable"]},
        }
        assert loaded.events[-1].internal is True
        assert loaded.events[-1].actions.state_delta == {
            "tail": {"items": ["durable"]},
        }
        assert not loaded.state.has_delta

    @pytest.mark.asyncio
    async def test_nonfinite_event_state_rolls_back_live_and_durable_state(
        self,
        service,
    ):
        session = await service.create_session(
            "app",
            "u1",
            agent_name="test",
            session_id="strict-state",
            state={"before": "value"},
        )
        event = Event(
            author="agent",
            actions=EventActions(state_delta={"score": float("nan")}),
        )

        with pytest.raises(ValueError):
            await service.append_event(session, event)

        loaded = await service.get_session("app", "u1", "strict-state")
        assert session.state.to_dict() == {"before": "value"}
        assert session.events == []
        assert loaded.state.to_dict() == {"before": "value"}
        assert loaded.events == []
        assert math.isnan(event.actions.state_delta["score"])

    @pytest.mark.asyncio
    async def test_nonfinite_event_metadata_is_not_silently_coerced_to_null(
        self,
        service,
    ):
        session = await service.create_session(
            "app",
            "u1",
            agent_name="test",
            session_id="strict-event",
            state={"before": "value"},
        )
        event = Event(
            author="agent",
            actions=EventActions(state_delta={"after": "value"}),
            error_details={"score": float("inf")},
        )

        with pytest.raises(ValueError, match="non-finite"):
            await service.append_event(session, event)

        loaded = await service.get_session("app", "u1", "strict-event")
        assert session.state.to_dict() == {"before": "value"}
        assert session.events == []
        assert loaded.state.to_dict() == {"before": "value"}
        assert loaded.events == []
        assert math.isinf(event.error_details["score"])

    @pytest.mark.asyncio
    async def test_corrupt_duplicate_state_keys_are_rejected(self, service):
        await service.create_session(
            "app",
            "u1",
            agent_name="test",
            session_id="corrupt-state",
        )
        db = await service._get_db()
        try:
            await db.execute(
                "UPDATE sessions SET state=? "
                "WHERE app_name=? AND user_id=? AND id=?",
                ('{"key":1,"key":2}', "app", "u1", "corrupt-state"),
            )
            await db.commit()
        finally:
            await db.close()

        with pytest.raises(ValueError, match="Duplicate JSON"):
            await service.get_session("app", "u1", "corrupt-state")

    @pytest.mark.asyncio
    async def test_direct_state_write_is_flushed_to_database_event(self, service):
        session = await service.create_session(
            "app", "u1", agent_name="test", session_id="s1",
        )
        session.state["direct"] = "durable"

        await service.append_event(session, Event(author="agent"))

        loaded = await service.get_session("app", "u1", "s1")
        assert loaded.state["direct"] == "durable"
        assert loaded.events[0].actions.state_delta == {"direct": "durable"}

    @pytest.mark.asyncio
    async def test_stale_service_snapshot_merges_only_its_event_delta(self, tmp_path):
        db_path = str(tmp_path / "shared-state.db")
        first_service = DatabaseSessionService(db_path)
        second_service = DatabaseSessionService(db_path)
        first = await first_service.create_session(
            "app",
            "u1",
            agent_name="test",
            session_id="s1",
            state={"base": True},
        )
        stale = await second_service.get_session("app", "u1", "s1")

        await first_service.append_event(
            first,
            Event(author="first", actions=EventActions(state_delta={"left": 1})),
        )
        await second_service.append_event(
            stale,
            Event(author="second", actions=EventActions(state_delta={"right": 2})),
        )

        loaded = await first_service.get_session("app", "u1", "s1")
        expected = {"base": True, "left": 1, "right": 2}
        assert loaded.state.to_dict() == expected
        assert stale.state.to_dict() == expected
        assert [event.author for event in loaded.events] == ["first", "second"]

    @pytest.mark.asyncio
    async def test_event_temp_state_remains_live_but_is_not_persisted(self, service):
        session = await service.create_session(
            "app", "u1", agent_name="test", session_id="s1",
        )
        event = Event(
            author="agent",
            content=Content(role="model", parts=[Part(text="Hi")]),
            actions=EventActions(
                state_delta={"keep": "yes", "temp:scratch": "live only"},
            ),
        )

        await service.append_event(session, event)
        loaded = await service.get_session("app", "u1", "s1")

        assert session.state["temp:scratch"] == "live only"
        assert loaded.state["keep"] == "yes"
        assert "temp:scratch" not in loaded.state
        assert "temp:scratch" not in loaded.events[0].actions.state_delta

    @pytest.mark.asyncio
    async def test_failed_append_restores_in_memory_session(self, service, monkeypatch):
        session = await service.create_session(
            "app",
            "u1",
            agent_name="test",
            session_id="s1",
            state={"before": "value"},
        )
        original_update_time = session.last_update_time
        event = Event(
            author="agent",
            content=Content(role="model", parts=[Part(text="Hi")]),
            actions=EventActions(
                state_delta={"after": "value", "temp:scratch": "live only"},
            ),
        )

        async def fail_get_db():
            raise sqlite3.OperationalError("controlled database failure")

        monkeypatch.setattr(service, "_get_db", fail_get_db)

        with pytest.raises(sqlite3.OperationalError, match="controlled database failure"):
            await service.append_event(session, event)

        assert session.state.to_dict() == {"before": "value"}
        assert session.events == []
        assert session.last_update_time == original_update_time
        assert event.actions.state_delta == {
            "after": "value",
            "temp:scratch": "live only",
        }

    @pytest.mark.asyncio
    async def test_cancel_during_commit_keeps_memory_and_database_consistent(
        self, service, monkeypatch,
    ):
        session = await service.create_session(
            "app", "u1", agent_name="test", session_id="s1",
        )
        event = Event(
            author="agent",
            content=Content(role="model", parts=[Part(text="committed")]),
            actions=EventActions(state_delta={"result": "durable"}),
        )
        commit_started = asyncio.Event()
        release_commit = asyncio.Event()
        original_get_db = service._get_db
        delay_next_commit = True

        async def get_db_with_delayed_commit():
            nonlocal delay_next_commit
            db = await original_get_db()
            if delay_next_commit:
                delay_next_commit = False
                original_commit = db.commit

                async def delayed_commit():
                    commit_started.set()
                    await release_commit.wait()
                    await original_commit()

                db.commit = delayed_commit
            return db

        monkeypatch.setattr(service, "_get_db", get_db_with_delayed_commit)

        task = asyncio.create_task(service.append_event(session, event))
        await commit_started.wait()
        task.cancel()
        release_commit.set()

        with pytest.raises(asyncio.CancelledError):
            await task

        loaded = await service.get_session("app", "u1", "s1")
        assert session.state.to_dict() == {"result": "durable"}
        assert len(session.events) == 1
        assert loaded.state.to_dict() == {"result": "durable"}
        assert len(loaded.events) == 1

    @pytest.mark.asyncio
    async def test_partial_events_not_persisted(self, service):
        session = await service.create_session("app", "u1", agent_name="test", session_id="s1")
        partial = Event(
            author="agent",
            content=Content(role="model", parts=[Part(text="stream...")]),
            partial=True,
        )
        await service.append_event(session, partial)

        loaded = await service.get_session("app", "u1", "s1")
        assert len(loaded.events) == 0

    @pytest.mark.asyncio
    async def test_reasoning_events_persist_in_insertion_order(self, service):
        session = await service.create_session(
            "app", "u1", agent_name="test", session_id="reasoning"
        )
        timestamp = 100.0
        events = [
            Event(
                author="agent",
                invocation_id="turn-1",
                timestamp=timestamp,
                partial=True,
                reasoning=ProviderReasoningDelta(
                    update_type="agent_thought_chunk",
                    sequence=0,
                    text="first thought",
                ),
            ),
            Event(
                author="agent",
                invocation_id="turn-1",
                timestamp=timestamp,
                content=Content(role="model", parts=[Part(text="public output")]),
            ),
            Event(
                author="agent",
                invocation_id="turn-1",
                timestamp=timestamp,
                partial=True,
                reasoning=ProviderReasoningDelta(
                    update_type="agent_thought_chunk",
                    sequence=1,
                    text="second thought",
                ),
            ),
        ]
        for event in events:
            await service.append_event(session, event)

        loaded = await service.get_session("app", "u1", "reasoning")

        assert loaded is not None
        assert [event.id for event in loaded.events] == [event.id for event in events]
        assert loaded.events[0].reasoning.text == "first thought"
        assert loaded.events[1].content.parts[0].text == "public output"
        assert loaded.events[2].reasoning.text == "second thought"

    @pytest.mark.asyncio
    async def test_multiple_events_order(self, service):
        session = await service.create_session("app", "u1", agent_name="test", session_id="s1")

        for i in range(5):
            event = Event(
                author=f"agent_{i}",
                content=Content(role="model", parts=[Part(text=f"msg {i}")]),
            )
            await service.append_event(session, event)

        loaded = await service.get_session("app", "u1", "s1")
        assert len(loaded.events) == 5
        texts = [e.content.parts[0].text for e in loaded.events]
        assert texts == [f"msg {i}" for i in range(5)]

    @pytest.mark.asyncio
    async def test_delete_cascades_events(self, service):
        session = await service.create_session("app", "u1", agent_name="test", session_id="s1")
        event = Event(
            author="user",
            content=Content(role="user", parts=[Part(text="Hi")]),
        )
        await service.append_event(session, event)
        await service.delete_session("app", "u1", "s1")

        # Session and its events should be gone
        assert await service.get_session("app", "u1", "s1") is None
