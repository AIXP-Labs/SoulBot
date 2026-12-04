"""04 series doc 262 A2 (the alpha.105 incident, doc 261): seed a SQLiteRunStore's historical session journal - the discovery source of the
host's startup scan and supply waiter - and a run-manager double that carries what
engine_hooks.journal_interrupted_sessions reads off runtime.run_manager: a real store, this instance's id and its stale window.

A session is journal-interrupted when its latest host run (a) is already INTERRUPTED (RUNTIME_INTERRUPTED at a graceful shutdown,
SUPPLY_WAITING / SUPPLY_INTERRUPTED of alpha.105) or (b) is STARTING / RUNNING under another instance whose owner is dead by
SQLiteRunStore._owner_row_is_dead (the stale sweep's own criterion). Every store here is a temp file or ":memory:"; nothing names a
production directory."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
import os
import time
import uuid

import pytest

from soulbot.runs import SQLiteRunStore

DEAD_OWNER = "instance-dead"      # a previous instance that shut down: registered, then stopped (stopped_at set -> dead)
LIVE_OWNER = "instance-live"      # another instance that is alive: this very process's pid on a local bind host
THIS_INSTANCE = "this-instance"   # the instance whose scan / sweep is under test (the run manager double's id)
STALE_SECONDS = 45.0


_OWNED_JOURNALS: ContextVar[list[SQLiteRunStore] | None] = ContextVar("test_owned_journals", default=None)


@contextmanager
def journal_lifetime():
    """Own only journals this helper creates within one opted-in test."""
    stores: list[SQLiteRunStore] = []
    token = _OWNED_JOURNALS.set(stores)
    try:
        yield
    finally:
        try:
            async def close_owned() -> None:
                errors = []
                for store in reversed(stores):
                    try:
                        await store.close()
                    except Exception as error:
                        errors.append(error)
                if errors:
                    raise ExceptionGroup("Owned test journals failed to close", errors)

            # Tests may use their own asyncio.run loops. The store's existing
            # public close runs after those loops and all per-test fixtures end.
            asyncio.run(close_owned())
        finally:
            _OWNED_JOURNALS.reset(token)
            stores.clear()


@pytest.fixture(autouse=True)
def _owned_journal_lifetime():
    """Enabled only by the four modules that explicitly import this fixture."""
    with journal_lifetime():
        yield


class JournalRunManager:
    """The run manager as journal_interrupted_sessions reads it (store, instance_id, stale_seconds); never starts a run."""

    def __init__(self, store: SQLiteRunStore | None = None, *, instance_id: str = THIS_INSTANCE, stale_seconds: float = STALE_SECONDS) -> None:
        if store is None:
            owner = _OWNED_JOURNALS.get()
            if owner is None:
                raise RuntimeError("Journal fixtures require an explicit journal lifetime")
            self.store = SQLiteRunStore(":memory:")
            owner.append(self.store)
        else:
            # The caller retains ownership of external stores and test doubles.
            self.store = store
        self.instance_id = instance_id
        self.stale_seconds = stale_seconds


def register_dead_instance(store: SQLiteRunStore, instance_id: str = DEAD_OWNER, *, now: float | None = None) -> str:
    """A previous instance that ended: registered, then stopped - dead by the sweep's first criterion (stopped_at), whatever its pid."""
    now = time.time() if now is None else now
    store._initialize_sync()
    existing = store._connect().execute('SELECT stopped_at FROM runtime_instances WHERE instance_id=?', (instance_id,)).fetchone()
    if existing is not None and existing['stopped_at'] is not None:
        return instance_id
    store._register_instance_sync(instance_id, os.getpid(), "127.0.0.1", 2034, now)
    store._stop_instance_sync(instance_id, now)
    return instance_id


def register_live_instance(store: SQLiteRunStore, instance_id: str = LIVE_OWNER, *, now: float | None = None, pid: int | None = None,
                           host: str = "127.0.0.1") -> str:
    """Another instance that is alive: this process's pid on a local bind host with a fresh heartbeat (never stopped)."""
    store._initialize_sync()
    store._register_instance_sync(instance_id, os.getpid() if pid is None else pid, host, 2034, time.time() if now is None else now)
    return instance_id


def seed_run(store: SQLiteRunStore, *, app: str, user: str, session: str, status: str = "RUNNING", owner: str = DEAD_OWNER,
             error_code: str | None = None, started_at: float | None = None, source_channel: str = "web", run_id: str | None = None) -> str:
    """One host run of the journal in the given status (STARTING / RUNNING / COMPLETED / FAILED / CANCELLED / INTERRUPTED), owned by
    `owner` (registered or not - an unregistered owner is provably dead), started at `started_at` (now by default; order runs with it)."""
    store._initialize_sync()
    now = time.time() if started_at is None else started_at
    run_id = run_id or f"run-{session}-{status.lower()}-{uuid.uuid4().hex[:8]}"
    # Historical orphan/dead-owner rows cannot be created through the live API:
    # schema3 correctly rejects work by an absent/stopped lease. Seed only the
    # historical fixture; all discovery/recovery assertions use real APIs.
    terminal = status not in {'STARTING', 'RUNNING'}
    store._transaction(lambda connection: connection.execute(
        'INSERT INTO session_runs(run_id,session_app,session_user,session_id,source_channel,'
        'owner_instance_id,status,started_at,ended_at,finalized_at,error_code) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
        (run_id, app, user, session, source_channel, owner, status, now,
         now + 0.001 if terminal else None, now + 0.001 if terminal else None, error_code)))
    return run_id


def seed_interrupted_session(store: SQLiteRunStore, *, app: str, user: str, session: str, how: str = "dead_owner",
                             error_code: str = "RUNTIME_INTERRUPTED", started_at: float | None = None) -> str:
    """The two ways a session is journal-interrupted: how="dead_owner" (b) - its latest run RUNNING under a stopped previous instance;
    how="interrupted" (a) - its latest run already INTERRUPTED with `error_code` (RUNTIME_INTERRUPTED, SUPPLY_WAITING, SUPPLY_INTERRUPTED)."""
    register_dead_instance(store)
    if how == "dead_owner":
        return seed_run(store, app=app, user=user, session=session, status="RUNNING", owner=DEAD_OWNER, started_at=started_at)
    if how == "interrupted":
        return seed_run(store, app=app, user=user, session=session, status="INTERRUPTED", owner=DEAD_OWNER, error_code=error_code, started_at=started_at)
    raise ValueError(how)


def seed_interrupted_sessions(store: SQLiteRunStore, app: str, *sessions: str, user: str = "u1", how: str = "dead_owner") -> list[str]:
    """Several journal-interrupted sessions of one app under one user (the fixtures' usual layout)."""
    return [seed_interrupted_session(store, app=app, user=user, session=session, how=how) for session in sessions]


def journal_manager(app: str, *sessions: str, user: str = "u1", how: str = "dead_owner") -> JournalRunManager:
    """A fresh in-memory journal whose given sessions are interrupted, wrapped as the run manager a hand-built runtime carries."""
    manager = JournalRunManager()
    seed_interrupted_sessions(manager.store, app, *sessions, user=user, how=how)
    return manager


__all__ = [
    "DEAD_OWNER", "LIVE_OWNER", "THIS_INSTANCE", "STALE_SECONDS", "JournalRunManager",
    "register_dead_instance", "register_live_instance", "seed_run", "seed_interrupted_session", "seed_interrupted_sessions", "journal_manager",
]
