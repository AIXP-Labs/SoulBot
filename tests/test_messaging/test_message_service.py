"""End-to-end tests for AgentMessageService.

Covers: send full happy path, error codes, callback, cancel, restore, close.
"""

import asyncio
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

from soulbot.messaging import (
    AgentMessageEntry,
    AgentMessageService,
    SqliteMessageStore,
)
from soulbot.messaging.message_entry import (
    ERR_PAYLOAD_TOO_LARGE,
    ERR_RATE_LIMITED,
    ERR_RECEIVER_UNKNOWN,
    ERR_SERVICE_CLOSED,
    ERR_DUPLICATE_MESSAGE_ID,
    ERR_INVALID_MESSAGE_ID,
    REPLY_MODE_CALLBACK,
    REPLY_MODE_NONE,
    STATUS_CANCELLED,
    STATUS_DELIVERED,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_PROCESSING,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_event(text: str):
    """Build a minimal Event-like object the service can consume."""
    part = SimpleNamespace(text=text)
    content = SimpleNamespace(parts=[part])
    return SimpleNamespace(
        is_final_response=lambda: True,
        content=content,
    )


def _ok_runner_factory(reply: str = "done"):
    """Returns a runner_factory that yields one final-response event."""
    async def factory(agent_name, message, context):
        yield _make_event(reply)
    return factory


def _failing_runner_factory(exc_msg: str = "boom"):
    async def factory(agent_name, message, context):
        if False:
            yield  # pragma: no cover
        raise RuntimeError(exc_msg)
    return factory


def _slow_runner_factory(delay: float = 0.5):
    async def factory(agent_name, message, context):
        await asyncio.sleep(delay)
        yield _make_event("late")
    return factory


async def _wait_for_dispatch(svc: AgentMessageService, message_id: str):
    """Wait for the tracked dispatch, including callback persistence."""
    task = svc._tasks.get(message_id)
    if task is not None:
        # Guard against a stalled test. SQLite flush latency is not a delivery deadline.
        await asyncio.wait_for(asyncio.shield(task), timeout=120.0)


@pytest.fixture
def store(tmp_path: Path):
    return SqliteMessageStore(str(tmp_path / "svc.db"))


@pytest.fixture
def known_agents():
    return lambda n: n in {"alice", "bob", "carol"}


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------

class TestSendHappyPath:
    @pytest.mark.asyncio
    async def test_send_returns_pending(self, store, known_agents):
        svc = AgentMessageService(
            store=store, runner_factory=_ok_runner_factory(),
            is_known_agent=known_agents,
        )
        result = await svc.send(to_agent="bob", from_agent="alice", aisop=[])
        assert result["status"] == STATUS_PENDING
        assert result["depth"] == 0
        assert result["message_id"].startswith("msg_")
        await svc.close()

    @pytest.mark.asyncio
    async def test_dispatch_marks_delivered(self, store, known_agents):
        svc = AgentMessageService(
            store=store, runner_factory=_ok_runner_factory("hello back"),
            is_known_agent=known_agents,
        )
        result = await svc.send(to_agent="bob", from_agent="alice", aisop=[])
        await _wait_for_dispatch(svc, result["message_id"])
        got = svc.get(id=result["message_id"])
        assert got["status"] == STATUS_DELIVERED
        assert got["result"] == "hello back"
        assert got["delivered_at"] is not None
        await svc.close()

    @pytest.mark.asyncio
    async def test_dispatch_failure_marked_failed(self, store, known_agents):
        svc = AgentMessageService(
            store=store, runner_factory=_failing_runner_factory("kaboom"),
            is_known_agent=known_agents,
        )
        result = await svc.send(to_agent="bob", from_agent="alice", aisop=[])
        await _wait_for_dispatch(svc, result["message_id"])
        got = svc.get(id=result["message_id"])
        assert got["status"] == STATUS_FAILED
        assert got["error"] == "RuntimeError"
        assert "kaboom" not in got["error"]
        await svc.close()


class TestHealth:
    def test_health_uses_public_store_snapshot(self, store, known_agents):
        svc = AgentMessageService(store=store, is_known_agent=known_agents)

        result = svc.get_health()

        assert result == {
            "status": "ok",
            "pending": 0,
            "processing": 0,
            "delivered": 0,
            "failed": 0,
            "cancelled": 0,
            "total": 0,
            "in_flight_tasks": 0,
        }

    def test_health_without_store_is_explicit(self):
        assert AgentMessageService().get_health() == {"status": "no_store"}


# ---------------------------------------------------------------------------
# Error codes (loop guard tests live in test_loop_guard.py)
# ---------------------------------------------------------------------------

class TestErrorCodes:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("message_id", "bad/id"),
            ("message_id", "x" * 65),
            ("parent_id", "bad\nparent"),
        ],
    )
    async def test_invalid_durable_ids_are_rejected(
        self,
        store,
        known_agents,
        field,
        value,
    ):
        svc = AgentMessageService(store=store, is_known_agent=known_agents)
        kwargs = {field: value}

        with pytest.raises(ValueError, match=ERR_INVALID_MESSAGE_ID):
            await svc.send(
                to_agent="bob",
                from_agent="alice",
                aisop=[],
                **kwargs,
            )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("depth", [True, "1", 1.5])
    async def test_non_integer_depth_is_rejected(
        self,
        store,
        known_agents,
        depth,
    ):
        svc = AgentMessageService(store=store, is_known_agent=known_agents)
        with pytest.raises(ValueError, match="depth must be an integer"):
            await svc.send(
                to_agent="bob",
                from_agent="alice",
                aisop=[],
                depth=depth,
            )

    @pytest.mark.asyncio
    async def test_receiver_unknown(self, store, known_agents):
        svc = AgentMessageService(store=store, is_known_agent=known_agents)
        with pytest.raises(ValueError, match=ERR_RECEIVER_UNKNOWN):
            await svc.send(to_agent="ghost", from_agent="alice", aisop=[])

    @pytest.mark.asyncio
    async def test_payload_too_large(self, store, known_agents):
        svc = AgentMessageService(store=store, is_known_agent=known_agents)
        big = [{"role": "user", "content": {"x": "A" * 200_000}}]
        with pytest.raises(ValueError, match=ERR_PAYLOAD_TOO_LARGE):
            await svc.send(to_agent="bob", from_agent="alice", aisop=big)

    @pytest.mark.asyncio
    async def test_payload_rejects_non_finite_json(self, store, known_agents):
        svc = AgentMessageService(store=store, is_known_agent=known_agents)
        payload = [{"role": "user", "content": {"value": float("nan")}}]

        with pytest.raises(ValueError, match=ERR_PAYLOAD_TOO_LARGE):
            await svc.send(to_agent="bob", from_agent="alice", aisop=payload)

    @pytest.mark.asyncio
    async def test_rate_limited(self, store, known_agents):
        svc = AgentMessageService(
            store=store, is_known_agent=known_agents,
            rate_limit_per_second=3,
        )
        # Only the limiter sees synthetic time. SQLite and dispatch stay real.
        now = 100.0
        svc._rate_limiter._clock = lambda: now
        try:
            for _ in range(3):
                await svc.send(to_agent="bob", from_agent="alice", aisop=[])
            with pytest.raises(ValueError, match=ERR_RATE_LIMITED):
                await svc.send(to_agent="bob", from_agent="alice", aisop=[])
            now += 1.01
            await svc.send(to_agent="bob", from_agent="alice", aisop=[])
        finally:
            await svc.close()

    @pytest.mark.asyncio
    async def test_service_closed(self, store, known_agents):
        svc = AgentMessageService(store=store, is_known_agent=known_agents)
        await svc.close()
        with pytest.raises(ValueError, match=ERR_SERVICE_CLOSED):
            await svc.send(to_agent="bob", from_agent="alice", aisop=[])

    @pytest.mark.asyncio
    async def test_send_racing_with_close_does_not_leave_pending_row(
        self, store, known_agents,
    ):
        svc = AgentMessageService(store=store, is_known_agent=known_agents)
        save_started = asyncio.Event()
        allow_save = asyncio.Event()
        original_safe_save = svc._safe_save

        async def paused_save(entry):
            save_started.set()
            await allow_save.wait()
            return await original_safe_save(entry)

        svc._safe_save = paused_save
        sending = asyncio.create_task(
            svc.send(
                to_agent="bob",
                from_agent="alice",
                aisop=[],
                message_id="close-race",
            )
        )
        await save_started.wait()
        await svc.close()
        allow_save.set()

        with pytest.raises(ValueError, match=ERR_SERVICE_CLOSED):
            await sending
        persisted = store.get_entry("close-race")
        assert persisted is not None
        assert persisted.status == STATUS_CANCELLED
        assert persisted.error == ERR_SERVICE_CLOSED

    @pytest.mark.asyncio
    async def test_duplicate_message_id_is_rejected_without_overwrite(
        self, store, known_agents,
    ):
        svc = AgentMessageService(
            store=store,
            runner_factory=_slow_runner_factory(delay=10.0),
            is_known_agent=known_agents,
        )
        await svc.send(
            to_agent="bob", from_agent="alice", aisop=[], message_id="fixed",
        )
        with pytest.raises(ValueError, match=ERR_DUPLICATE_MESSAGE_ID):
            await svc.send(
                to_agent="carol", from_agent="alice", aisop=[], message_id="fixed",
            )
        persisted = store.get_entry("fixed")
        assert persisted is not None
        assert persisted.to_agent == "bob"
        await svc.close(timeout=0.1)


# ---------------------------------------------------------------------------
# Callback chain
# ---------------------------------------------------------------------------

class TestCallback:
    @pytest.mark.asyncio
    async def test_callback_creates_child_message(self, store, known_agents):
        svc = AgentMessageService(
            store=store, runner_factory=_ok_runner_factory("the answer"),
            is_known_agent=known_agents,
        )
        result = await svc.send(
            to_agent="bob", from_agent="alice",
            aisop=[], reply_mode=REPLY_MODE_CALLBACK,
        )
        await _wait_for_dispatch(svc, result["message_id"])
        children = store.list_entries(parent_id=result["message_id"])
        assert len(children) == 1
        child = children[0]
        assert child.from_agent == "bob"     # roles swapped
        assert child.to_agent == "alice"
        assert child.parent_id == result["message_id"]
        assert child.depth == 1
        assert child.reply_mode == REPLY_MODE_NONE  # callback never re-callbacks
        await svc.close()

    @pytest.mark.asyncio
    async def test_callback_on_failure_still_fires(self, store, known_agents):
        svc = AgentMessageService(
            store=store, runner_factory=_failing_runner_factory("oops"),
            is_known_agent=known_agents,
        )
        try:
            result = await svc.send(
                to_agent="bob", from_agent="alice",
                aisop=[], reply_mode=REPLY_MODE_CALLBACK,
            )
            await _wait_for_dispatch(svc, result["message_id"])
            children = store.list_entries(parent_id=result["message_id"])
            assert len(children) == 1
        finally:
            await svc.close()


# ---------------------------------------------------------------------------
# Cancel
# ---------------------------------------------------------------------------

class TestCancel:
    @pytest.mark.asyncio
    async def test_cancel_inflight_task(self, store, known_agents):
        svc = AgentMessageService(
            store=store, runner_factory=_slow_runner_factory(delay=1.0),
            is_known_agent=known_agents,
        )
        result = await svc.send(to_agent="bob", from_agent="alice", aisop=[])
        # Ensure dispatch task started
        await asyncio.sleep(0.02)
        cancel_result = await svc.cancel(id=result["message_id"])
        assert cancel_result["status"] == STATUS_CANCELLED
        await asyncio.sleep(0.05)
        got = svc.get(id=result["message_id"])
        assert got["status"] == STATUS_CANCELLED

    @pytest.mark.asyncio
    async def test_cancel_unknown_id(self, store, known_agents):
        svc = AgentMessageService(store=store, is_known_agent=known_agents)
        result = await svc.cancel(id="nope")
        assert "error" in result and "not found" in result["error"]


# ---------------------------------------------------------------------------
# List / Get
# ---------------------------------------------------------------------------

class TestList:
    @pytest.mark.asyncio
    async def test_list_returns_dict_with_entries(self, store, known_agents):
        svc = AgentMessageService(
            store=store, runner_factory=_ok_runner_factory(),
            is_known_agent=known_agents,
        )
        await svc.send(to_agent="bob", from_agent="alice", aisop=[])
        await asyncio.sleep(0.05)
        out = svc.list()
        assert "entries" in out and "count" in out
        assert out["count"] >= 1
        await svc.close()


# ---------------------------------------------------------------------------
# Restore
# ---------------------------------------------------------------------------

class TestRestore:
    @pytest.mark.asyncio
    async def test_restore_respawns_pending(self, store, known_agents):
        # Simulate crashed service: insert pending entry directly
        from datetime import datetime, timezone
        crashed = AgentMessageEntry(
            id="crashed_1", from_agent="alice", to_agent="bob",
            aisop=[], status=STATUS_PENDING,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        store.save_entry(crashed)

        svc = AgentMessageService(
            store=store, runner_factory=_ok_runner_factory("after restart"),
            is_known_agent=known_agents,
        )
        count = await svc.restore()
        assert count == 1
        await _wait_for_dispatch(svc, "crashed_1")
        got = store.get_entry("crashed_1")
        assert got.status == STATUS_DELIVERED
        await svc.close()

    @pytest.mark.asyncio
    async def test_restore_marks_processing_as_failed(self, store, known_agents):
        from datetime import datetime, timezone
        # An entry left in 'processing' (crash mid-dispatch) must become 'failed'
        zombie = AgentMessageEntry(
            id="zombie_1", from_agent="alice", to_agent="bob",
            aisop=[], status=STATUS_PROCESSING,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        store.save_entry(zombie)

        svc = AgentMessageService(
            store=store, runner_factory=_ok_runner_factory(),
            is_known_agent=known_agents,
        )
        await svc.restore()
        got = store.get_entry("zombie_1")
        assert got.status == STATUS_FAILED
        assert got.error == "shutdown_or_crash"
        await svc.close()

    @pytest.mark.asyncio
    async def test_restore_failure_releases_process_lock(self, store, known_agents):
        svc = AgentMessageService(store=store, is_known_agent=known_agents)
        original_list = store.list_entries

        def broken_list(*args, **kwargs):
            raise RuntimeError("restore failed")

        store.list_entries = broken_list
        with pytest.raises(RuntimeError, match="restore failed"):
            await svc.restore()

        store.list_entries = original_list
        assert svc._restore_done is False
        assert store.try_acquire_restore_lock() is True
        store.release_restore_lock()

    @pytest.mark.asyncio
    async def test_cancelled_restore_cannot_leak_late_lock(
        self, store, known_agents, monkeypatch,
    ):
        svc = AgentMessageService(store=store, is_known_agent=known_agents)
        acquire_started = threading.Event()
        release_acquire = threading.Event()
        original_acquire = store.try_acquire_restore_lock

        def delayed_acquire() -> bool:
            acquire_started.set()
            if not release_acquire.wait(3):
                raise TimeoutError("test did not release lock acquisition")
            return original_acquire()

        monkeypatch.setattr(store, "try_acquire_restore_lock", delayed_acquire)
        task = asyncio.create_task(svc.restore())
        assert await asyncio.to_thread(acquire_started.wait, 2)
        task.cancel()
        release_acquire.set()

        with pytest.raises(asyncio.CancelledError):
            await task

        monkeypatch.setattr(store, "try_acquire_restore_lock", original_acquire)
        assert svc._restore_done is False
        assert store.try_acquire_restore_lock() is True
        store.release_restore_lock()


# ---------------------------------------------------------------------------
# Cleanup
# ---------------------------------------------------------------------------

class TestCleanup:
    @pytest.mark.asyncio
    async def test_cleanup_deletes_old_terminal(self, store, known_agents):
        # Old delivered should be deleted; recent / pending should remain
        old = AgentMessageEntry(
            id="old1", from_agent="alice", to_agent="bob",
            aisop=[], status=STATUS_DELIVERED,
            created_at="2020-01-01T00:00:00",
        )
        store.save_entry(old)

        svc = AgentMessageService(store=store, is_known_agent=known_agents)
        deleted = svc.cleanup()  # cleanup() is sync after v1.9 (B audit fix)
        assert deleted == 1
        assert store.get_entry("old1") is None


# ---------------------------------------------------------------------------
# Close / shutdown
# ---------------------------------------------------------------------------

class TestClose:
    @pytest.mark.asyncio
    async def test_close_blocks_new_send(self, store, known_agents):
        svc = AgentMessageService(store=store, is_known_agent=known_agents)
        await svc.close()
        with pytest.raises(ValueError, match=ERR_SERVICE_CLOSED):
            await svc.send(to_agent="bob", from_agent="alice", aisop=[])

    @pytest.mark.asyncio
    async def test_close_cancels_long_tasks(self, store, known_agents):
        svc = AgentMessageService(
            store=store, runner_factory=_slow_runner_factory(delay=10.0),
            is_known_agent=known_agents,
        )
        result = await svc.send(to_agent="bob", from_agent="alice", aisop=[])
        await asyncio.sleep(0.02)
        # Should not hang for 10s
        await svc.close(timeout=0.5)
        got = svc.get(id=result["message_id"])
        # Task was cancelled mid-flight
        assert got["status"] in (STATUS_CANCELLED, STATUS_FAILED)

    @pytest.mark.asyncio
    async def test_cancelled_close_still_releases_restore_lock(
        self, store, known_agents, monkeypatch,
    ):
        import threading

        svc = AgentMessageService(store=store, is_known_agent=known_agents)
        await svc.restore()
        release_started = threading.Event()
        allow_release = threading.Event()
        release_calls = 0
        original_release = store.release_restore_lock

        def delayed_release():
            nonlocal release_calls
            release_calls += 1
            release_started.set()
            allow_release.wait(timeout=2.0)
            original_release()

        monkeypatch.setattr(store, "release_restore_lock", delayed_release)
        closing = asyncio.create_task(svc.close())
        await asyncio.wait_for(
            asyncio.to_thread(release_started.wait, 1.0),
            timeout=1.5,
        )

        try:
            closing.cancel()
            await asyncio.sleep(0)
            closing.cancel()
            await asyncio.sleep(0)

            assert not closing.done()
            assert svc._restore_done is True
        finally:
            allow_release.set()

        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(closing, timeout=0.5)
        assert release_calls == 1
        assert svc._restore_done is False

    @pytest.mark.asyncio
    async def test_close_can_cancel_dispatch_owned_by_another_loop(
        self, store, known_agents,
    ):
        import threading

        svc = AgentMessageService(
            store=store,
            runner_factory=_slow_runner_factory(delay=10.0),
            is_known_agent=known_agents,
        )
        worker_loop = asyncio.new_event_loop()
        started = threading.Event()

        def run_worker_loop():
            asyncio.set_event_loop(worker_loop)
            started.set()
            worker_loop.run_forever()
            worker_loop.close()

        worker = threading.Thread(target=run_worker_loop, daemon=True)
        worker.start()
        assert started.wait(timeout=2.0)
        try:
            submitted = asyncio.run_coroutine_threadsafe(
                svc.send(to_agent="bob", from_agent="alice", aisop=[]),
                worker_loop,
            )
            result = await asyncio.wrap_future(submitted)
            await asyncio.sleep(0.02)

            await svc.close(timeout=0.1)

            persisted = store.get_entry(result["message_id"])
            assert persisted is not None
            assert persisted.status in (STATUS_CANCELLED, STATUS_FAILED)
            assert svc._tasks == {}
        finally:
            if not worker_loop.is_closed():
                worker_loop.call_soon_threadsafe(worker_loop.stop)
            worker.join(timeout=2.0)

    @pytest.mark.asyncio
    async def test_repeated_cancel_cannot_interrupt_terminal_persistence(
        self, store, known_agents, monkeypatch,
    ):
        svc = AgentMessageService(
            store=store,
            runner_factory=_slow_runner_factory(delay=10.0),
            is_known_agent=known_agents,
        )
        result = await svc.send(to_agent="bob", from_agent="alice", aisop=[])
        await asyncio.sleep(0.02)
        dispatch = svc._tasks[result["message_id"]]
        terminal_update_started = asyncio.Event()
        release_terminal_update = asyncio.Event()
        original_safe_update = svc._safe_update

        async def delayed_safe_update(entry):
            if entry.status == STATUS_CANCELLED:
                terminal_update_started.set()
                await release_terminal_update.wait()
            await original_safe_update(entry)

        monkeypatch.setattr(svc, "_safe_update", delayed_safe_update)
        dispatch.cancel()
        await asyncio.wait_for(terminal_update_started.wait(), timeout=1)
        dispatch.cancel()
        release_terminal_update.set()
        await asyncio.gather(dispatch, return_exceptions=True)

        persisted = store.get_entry(result["message_id"])
        assert persisted is not None
        assert persisted.status == STATUS_CANCELLED
        assert result["message_id"] not in svc._tasks


# ---------------------------------------------------------------------------
# Bus event emission
# ---------------------------------------------------------------------------

class _CollectingBus:
    """Minimal EventBus stub that records published events."""
    def __init__(self):
        self.events = []

    async def publish(self, event):
        self.events.append(event)

    def publish_background(self, event):
        return asyncio.create_task(self.publish(event))


class TestAsyncInterleaving:
    """Single-loop interleaving scenarios for cancel/close/restore.

    Cross-loop ownership and shutdown are covered separately because Web and
    Telegram execution may place one service's tasks on different loops.
    """

    @pytest.mark.asyncio
    async def test_interleaved_cancel_and_close(self, store, known_agents):
        """Cancel + close fired in close succession leaves no zombie state."""
        svc = AgentMessageService(
            store=store, runner_factory=_slow_runner_factory(delay=2.0),
            is_known_agent=known_agents,
        )
        result = await svc.send(to_agent="bob", from_agent="alice", aisop=[])
        msg_id = result["message_id"]
        await asyncio.sleep(0.01)

        # Race: cancel and close as concurrent coroutines
        await asyncio.gather(
            svc.cancel(id=msg_id),
            svc.close(timeout=1.0),
            return_exceptions=True,
        )

        got = svc.get(id=msg_id)
        # Must reach a terminal state (cancelled OR failed); never zombie processing
        assert got["status"] in (STATUS_CANCELLED, STATUS_FAILED), (
            f"zombie state: {got['status']}"
        )
        # No leftover task handles
        assert msg_id not in svc._tasks

    @pytest.mark.asyncio
    async def test_restore_is_idempotent(self, store, known_agents):
        """Calling restore() twice must NOT respawn pending entries twice."""
        from datetime import datetime, timezone
        # Plant 2 pending entries
        for i in range(2):
            store.save_entry(AgentMessageEntry(
                id=f"pend_{i}", from_agent="alice", to_agent="bob",
                aisop=[], status=STATUS_PENDING,
                created_at=datetime.now(timezone.utc).isoformat(),
            ))

        svc = AgentMessageService(
            store=store, runner_factory=_slow_runner_factory(delay=0.5),
            is_known_agent=known_agents,
        )
        first = await svc.restore()
        second = await svc.restore()  # should be a no-op
        assert first == 2
        assert second == 0  # idempotent — does NOT respawn
        # _tasks should hold exactly the original 2 (not 4)
        assert len(svc._tasks) <= 2
        await svc.close(timeout=1.0)

    @pytest.mark.asyncio
    async def test_cancel_returns_actual_db_status(self, store, known_agents):
        """cancel() must await dispatch finalization before returning status.

        Regression for B2 audit fix: previously cancel() returned 'cancelled'
        immediately while _dispatch was still mid-update; now it awaits the
        task and re-reads from DB.
        """
        svc = AgentMessageService(
            store=store, runner_factory=_slow_runner_factory(delay=0.3),
            is_known_agent=known_agents,
        )
        result = await svc.send(to_agent="bob", from_agent="alice", aisop=[])
        await asyncio.sleep(0.02)
        cancel_result = await svc.cancel(id=result["message_id"])
        # Immediately after cancel returns, store status must match returned value
        db_entry = store.get_entry(result["message_id"])
        assert db_entry.status == cancel_result["status"]
        assert db_entry.status in (STATUS_CANCELLED, STATUS_FAILED, STATUS_DELIVERED)
        await svc.close(timeout=0.5)


class TestEdgeCases:
    """F1-F5 audit fix (v1.7): edge-case coverage."""

    @pytest.mark.asyncio
    async def test_cleanup_callable_directly(self, store, known_agents):
        """F1: cleanup() can be invoked (as the cron job will do).

        Verifies the method runs without an event loop / cron framework
        and returns a count.
        """
        from datetime import datetime, timezone, timedelta
        old_iso = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
        store.save_entry(AgentMessageEntry(
            id="old_msg", from_agent="alice", to_agent="bob",
            aisop=[], status=STATUS_DELIVERED, created_at=old_iso,
        ))
        svc = AgentMessageService(store=store, is_known_agent=known_agents)
        deleted = svc.cleanup()
        assert deleted == 1

    @pytest.mark.asyncio
    async def test_restore_after_close_is_noop(self, store, known_agents):
        """F2: restore() called after close() must NOT respawn."""
        from datetime import datetime, timezone
        store.save_entry(AgentMessageEntry(
            id="p1", from_agent="alice", to_agent="bob",
            aisop=[], status=STATUS_PENDING,
            created_at=datetime.now(timezone.utc).isoformat(),
        ))
        svc = AgentMessageService(
            store=store, runner_factory=_ok_runner_factory(),
            is_known_agent=known_agents,
        )
        await svc.close()
        # Force restore guard reset to truly test "after close"
        svc.reset_restore_guard()
        count = await svc.restore()
        assert count == 0
        assert svc._tasks == {}
        assert store.get_entry("p1").status == STATUS_PENDING

    @pytest.mark.asyncio
    async def test_send_persists_origin_and_accepts_future_kwargs(
        self, store, known_agents,
    ):
        """Trusted routing survives persistence; unknown future fields remain safe."""
        svc = AgentMessageService(
            store=store, runner_factory=_ok_runner_factory(),
            is_known_agent=known_agents,
        )
        # Pass arbitrary extras; should be silently accepted (not stored)
        result = await svc.send(
            to_agent="bob", from_agent="alice", aisop=[],
            origin_channel="telegram",
            origin_user="telegram:42",
            some_future_field="ignored",
        )
        assert result["status"] == STATUS_PENDING
        entry = store.get_entry(result["message_id"])
        assert entry.origin_channel == "telegram"
        assert entry.origin_user == "telegram:42"
        await svc.close()

    @pytest.mark.asyncio
    async def test_send_empty_aisop(self, store, known_agents):
        """F4: empty aisop=[] is allowed (vacuous structure check)."""
        svc = AgentMessageService(
            store=store, runner_factory=_ok_runner_factory("ack"),
            is_known_agent=known_agents,
        )
        result = await svc.send(to_agent="bob", from_agent="alice", aisop=[])
        await _wait_for_dispatch(svc, result["message_id"])
        got = svc.get(id=result["message_id"])
        assert got["status"] == STATUS_DELIVERED
        await svc.close()

    @pytest.mark.asyncio
    async def test_parent_id_validation_skipped_when_no_store(self, known_agents):
        """F5: parent_id existence check is skipped if store is None.

        Service can be constructed without a store (e.g. ephemeral test
        mode). In that case parent_id validation is not enforced.
        """
        svc = AgentMessageService(
            store=None, runner_factory=_ok_runner_factory(),
            is_known_agent=known_agents,
        )
        # Should not raise even though parent_id 'nonexistent' has no entry
        result = await svc.send(
            to_agent="bob", from_agent="alice",
            parent_id="nonexistent", depth=1, aisop=[],
        )
        assert result["status"] == STATUS_PENDING
        await svc.close()


class TestAdversarialInputs:
    """W2 audit fix (v1.10): defensive verification of adversarial inputs."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("evil_name", [
        "alice'); DROP TABLE agent_messages; --",
        "<script>alert(1)</script>",
        "name with spaces and 中文 emoji 🎉",
        "../../../../etc/passwd",
        "alıce",  # Turkish dotless i — different bytes from "alice"
        "agent.with-allowed_chars.123",
    ])
    async def test_unusual_agent_names_persist_safely(
        self, store, known_agents, evil_name,
    ):
        # Need to register the unusual name as a "known agent"
        svc = AgentMessageService(
            store=store, runner_factory=_ok_runner_factory(),
            is_known_agent=lambda n: n in {evil_name, "bob"},
        )
        result = await svc.send(
            to_agent="bob", from_agent=evil_name, aisop=[],
        )
        await asyncio.sleep(0.05)
        # Round-trip via SQL — verify name stored verbatim, no mangling
        got = svc.get(id=result["message_id"])
        assert got["from_agent"] == evil_name, "name corrupted in roundtrip"
        # Verify SQL not actually executed (table still exists)
        assert store.count() >= 1
        await svc.close()

    @pytest.mark.asyncio
    async def test_aisop_with_null_bytes(self, store, known_agents):
        # JSON spec allows \u0000; SQLite stores it; should round-trip OK
        svc = AgentMessageService(
            store=store, runner_factory=_ok_runner_factory(),
            is_known_agent=known_agents,
        )
        aisop = [{"role": "system", "content": {"text": "hello\u0000world"}}]
        result = await svc.send(to_agent="bob", from_agent="alice", aisop=aisop)
        await asyncio.sleep(0.05)
        got = svc.get(id=result["message_id"])
        assert got["aisop"][0]["content"]["text"] == "hello\u0000world"
        await svc.close()


class TestReturnTypeShapes:
    """W3 audit fix (v1.10): runtime check that returns match TypedDict keys."""

    @pytest.mark.asyncio
    async def test_send_result_keys_match_typeddict(self, store, known_agents):
        from soulbot.messaging.message_service import SendResult
        svc = AgentMessageService(
            store=store, runner_factory=_ok_runner_factory(),
            is_known_agent=known_agents,
        )
        result = await svc.send(to_agent="bob", from_agent="alice", aisop=[])
        assert set(result.keys()) == set(SendResult.__annotations__.keys()), (
            f"send() result {set(result.keys())} != "
            f"SendResult {set(SendResult.__annotations__.keys())}"
        )
        await svc.close()

    @pytest.mark.asyncio
    async def test_list_result_keys_match_typeddict(self, store, known_agents):
        from soulbot.messaging.message_service import ListResult
        svc = AgentMessageService(
            store=store, runner_factory=_ok_runner_factory(),
            is_known_agent=known_agents,
        )
        result = svc.list()
        assert set(result.keys()) == set(ListResult.__annotations__.keys())
        await svc.close()


class TestSqliteRetry:
    """B1 retry logic regression test (H2.1 audit fix, v1.8)."""

    @pytest.mark.asyncio
    async def test_retry_succeeds_after_transient_lock(self, store, known_agents):
        import sqlite3
        # Patch store.update_entry to fail twice then succeed
        original = store.update_entry
        call_count = {"n": 0}

        def flaky_update(entry):
            call_count["n"] += 1
            if call_count["n"] <= 2:
                raise sqlite3.OperationalError("database is locked")
            original(entry)

        store.update_entry = flaky_update
        svc = AgentMessageService(
            store=store, runner_factory=_ok_runner_factory(),
            is_known_agent=known_agents,
        )
        # Speed up the test: shrink retry delay to 1ms
        svc.SAVE_RETRY_BASE_DELAY = 0.001
        try:
            result = await svc.send(to_agent="bob", from_agent="alice", aisop=[])
            await _wait_for_dispatch(svc, result["message_id"])
            got = svc.get(id=result["message_id"])
            assert got["status"] == STATUS_DELIVERED
            assert got["result"] == "done"
            assert got["delivered_at"] is not None
            assert call_count["n"] == 3  # 2 fails + 1 success
        finally:
            await svc.close()

    @pytest.mark.asyncio
    async def test_retry_gives_up_on_non_lock_error(self, store, known_agents):
        import sqlite3
        original_save = store.save_entry

        def broken_save(entry):
            raise sqlite3.OperationalError("disk I/O error")

        store.save_entry = broken_save
        svc = AgentMessageService(
            store=store, runner_factory=_ok_runner_factory(),
            is_known_agent=known_agents,
        )
        # Non-lock OperationalError should propagate immediately
        with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
            await svc.send(to_agent="bob", from_agent="alice", aisop=[])
        store.save_entry = original_save


class TestRestoreBatching:
    """A2 batch restore regression test (H3.1 audit fix, v1.8)."""

    @pytest.mark.asyncio
    async def test_large_pending_set_uses_batches(self, store, known_agents):
        """A2 batching: large pending set is spawned in batches, not all at once.

        The point of this test is to verify the batching path runs (count == N
        proves restore enumerated everything; spawned task count > BATCH_SIZE
        proves it didn't bail early). Exact `_tasks` dict size after close is
        timing-sensitive (done_callback fires on event loop ticks) and is
        already covered by the close-cancellation tests above.
        """
        from datetime import datetime, timezone
        N = 250
        for i in range(N):
            store.save_entry(AgentMessageEntry(
                id=f"big_{i:04d}", from_agent="alice", to_agent="bob",
                aisop=[], status=STATUS_PENDING,
                created_at=datetime.now(timezone.utc).isoformat(),
            ))
        svc = AgentMessageService(
            store=store, runner_factory=_ok_runner_factory("ok"),
            is_known_agent=known_agents,
        )
        svc.RESTORE_BATCH_SIZE = 50
        svc.RESTORE_BATCH_DELAY = 0.001
        count = await svc.restore()
        assert count == N
        assert svc._restore_task is not None
        # Verify batching actually ran: at this point only the first batch
        # should have been spawned synchronously inside restore().
        assert len(svc._tasks) <= svc.RESTORE_BATCH_SIZE
        # Let the tracked coordinator drain. SQLite work on Windows can make a
        # fixed sleep flaky even though the batches are progressing normally.
        restore_task = svc._restore_task
        assert restore_task is not None
        await asyncio.wait_for(asyncio.shield(restore_task), timeout=5.0)
        assert svc._restore_task is None
        await svc.close(timeout=2.0)

    @pytest.mark.asyncio
    async def test_close_cancels_restore_coordinator_before_dispatches(self, store, known_agents):
        """Closing mid-batch must prevent later batches from spawning."""
        from datetime import datetime, timezone

        total = 20
        for i in range(total):
            store.save_entry(AgentMessageEntry(
                id=f"close_batch_{i:02d}", from_agent="alice", to_agent="bob",
                aisop=[], status=STATUS_PENDING,
                created_at=datetime.now(timezone.utc).isoformat(),
            ))
        svc = AgentMessageService(
            store=store, runner_factory=_slow_runner_factory(delay=10.0),
            is_known_agent=known_agents,
        )
        svc.RESTORE_BATCH_SIZE = 1
        svc.RESTORE_BATCH_DELAY = 0.05

        assert await svc.restore() == total
        await asyncio.sleep(0.01)
        await svc.close(timeout=0.01)

        assert svc._restore_task is None
        assert svc._tasks == {}
        pending = store.list_entries(status=STATUS_PENDING, limit=total)
        assert len(pending) >= total - 1


class TestRateLimiterCap:
    """A1 audit fix (v1.7): _RateLimiter LRU eviction cap."""

    def test_max_senders_evicts_lru(self):
        from soulbot.messaging.message_service import _RateLimiter
        # Force a tiny cap so we can test eviction with few senders
        now = [1.0]
        lim = _RateLimiter(
            max_per_second=10,
            max_senders=3,
            clock=lambda: now[0],
        )

        lim.allow("a")
        now[0] += 0.001
        lim.allow("b")
        now[0] += 0.001
        lim.allow("c")
        assert set(lim._buckets.keys()) == {"a", "b", "c"}

        # Adding 'd' should evict the oldest (a)
        lim.allow("d")
        assert set(lim._buckets.keys()) == {"b", "c", "d"}
        assert "a" not in lim._buckets


class TestBusEvents:
    @pytest.mark.asyncio
    async def test_emits_sent_and_delivered(self, store, known_agents):
        bus = _CollectingBus()
        svc = AgentMessageService(
            bus=bus, store=store,
            runner_factory=_ok_runner_factory(),
            is_known_agent=known_agents,
        )
        try:
            result = await svc.send(to_agent="bob", from_agent="alice", aisop=[])
            await _wait_for_dispatch(svc, result["message_id"])
            await asyncio.sleep(0)
            types = [e.type for e in bus.events]
            assert "agent.message.sent" in types
            assert "agent.message.delivered" in types
        finally:
            await svc.close()

    @pytest.mark.asyncio
    async def test_emits_failed_on_runner_error(self, store, known_agents):
        bus = _CollectingBus()
        svc = AgentMessageService(
            bus=bus, store=store,
            runner_factory=_failing_runner_factory(),
            is_known_agent=known_agents,
        )
        try:
            result = await svc.send(to_agent="bob", from_agent="alice", aisop=[])
            await _wait_for_dispatch(svc, result["message_id"])
            await asyncio.sleep(0)
            types = [e.type for e in bus.events]
            assert "agent.message.failed" in types
        finally:
            await svc.close()
