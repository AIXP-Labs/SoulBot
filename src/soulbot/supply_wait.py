"""alpha.105 (04 series doc 259, spec §2.6): the host supply waiter - the probe schedule of every engine run whose lifecycle says
``supply.state == "AUTHORIZED"`` and ``supply.probe.next_at`` is set, whoever authorized it (the switch in mode true, the human's
answer in mode false; the waiter never reads ``authorized_by`` or the mode).

The schedule is derived from the lifecycle, never from memory: ``start()`` scans every engine of THIS app at startup (``runtime.engine_dirs``,
04 series doc 262 - never the process registry) and takes over only the waits of sessions THIS app's session journal holds as interrupted
(doc 262 A2, ``engine_hooks.journal_interrupted_sessions``), and each per-cache task re-reads the lifecycle before every decision. A probe IS the re-entry (spec §0.3): a host run started with the engine's own
``[EXECUTE ENGINE RECOVERY]`` prompt and ``source_channel="supply_probe"``; when the supply is back the run has resumed, when it is
still down the engine answers ``hold`` and the runner ends the run without retrying. The waiter writes the lifecycle through
the engine's own bookkeeping only: ``lib.supply_flow.note_probe_end`` - after each probe run is terminal (the "third outcome": a
probe that ended with the record untouched costs one attempt and one backoff) and for a probe that died with an earlier host
process - plus ``record_probe_failure`` once ``unaccounted_max`` probe runs in a row never reached the engine (a declared
extension of spec §2.6, which has no such case); and only while no run of the session is active (spec §0.2 item 3 b). The cap ``SOULBOT_SUPPLY_WAIT_MAX_SECONDS`` is applied by the
engine (``next_probe_delay``); a ``WAIT_EXPIRED`` record ends the task and its notice is posted by the waiter when the engine
had no turn to speak it."""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from .input_origin import _engine_reentry_run_config
from .privacy import opaque_runtime_ref, public_exception_summary

logger = logging.getLogger(__name__)

_TERMINAL_RUN_STATUSES = ("COMPLETED", "FAILED", "CANCELLED", "INTERRUPTED")
_HOST_RESTART = "HOST_RESTART"


def _seconds_until(stamp: str | None) -> float | None:
    """Seconds from now to an engine ``now_iso()`` stamp; None when the stamp is missing or unreadable."""
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        target = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if target.tzinfo is None:
        target = target.replace(tzinfo=timezone.utc)
    return (target - datetime.now(timezone.utc)).total_seconds()


def _status_value(status) -> str:
    return str(getattr(status, "value", status) or "")


class SupplyWaiter:
    """Owns one asyncio task per waiting cache (keyed by ``(app_name, cache_name)``); idempotent ``schedule``, never raises out."""

    def __init__(self, runtime, run_manager, *, log: logging.Logger | None = None, poll_seconds: float = 5.0,
                 unaccounted_seconds: float = 120.0, unaccounted_max: int = 3) -> None:
        self.runtime = runtime
        self.run_manager = run_manager
        self.log = log or logger
        self.poll_seconds = max(0.05, float(poll_seconds))
        # a probe run that ended without ever reaching the engine (refused before prepare_execution_context: no started_at, no
        # hold) leaves the record untouched and note_probe_end has nothing to account; the waiter then waits this long (the
        # engine's first backoff) before it re-reads, so an unreachable engine never costs a run per poll slice. No lifecycle write.
        self.unaccounted_seconds = max(self.poll_seconds, float(unaccounted_seconds))
        # ... and after this many such runs in a row the waiter books ONE failed probe itself (supply_flow.record_probe_failure, the
        # bookkeeping note_probe_end shares) so the backoff and the cap SOULBOT_SUPPLY_WAIT_MAX_SECONDS apply to an engine that is
        # never reached and the wait_expired notice is eventually posted - never an unbounded loop of failing host runs.
        self.unaccounted_max = max(1, int(unaccounted_max))
        self._tasks: dict[tuple[str, str], dict] = {}

    # ---- registration --------------------------------------------------------------------------------------------------

    async def start(self) -> None:
        """Startup handler (registered after the run manager's, spec §2.7): schedule every AUTHORIZED wait with a probe time.
        Returns at once in mode false (``runtime.resume_interrupted is False``): the scan suspended every wait it could handle and
        a wait it could not handle must not be probed either - the human re-authorizes through the restart question (Q2r-s), whose
        host shortcut calls ``schedule`` directly."""
        if getattr(self.runtime, "resume_interrupted", None) is False:
            self.log.info("supply waiter: %s is off - nothing scheduled at startup; the human re-authorizes each wait", "SOULBOT_RESUME_INTERRUPTED_RUNS")
            return
        from . import engine_hooks  # noqa: PLC0415 - avoid an import cycle at module load

        created_before = getattr(self.runtime, "instance_started_at_iso", None)
        # 04 series doc 262 A + C: THIS app's engines only (runtime.engine_dirs, each under runtime.agents_dir); the process registry
        # engine_hooks._ENGINE_DIRS is never read here (the scan already named its foreign entries in the report)
        own, _skipped = engine_hooks.own_engine_dirs(self.runtime, log=self.log, what="supply waiter", check_process_registry=False)
        for app_name, engine_dir in own:
            try:
                prepare = importlib.import_module("prepare_cache")
                rows = _interrupted_rows(prepare, engine_dir, created_before)
            except Exception as exc:  # noqa: BLE001 - startup must not fail on an engine scan
                self.log.warning("supply waiter scan skipped for %s: %s", app_name, public_exception_summary(exc))
                continue
            # 04 series doc 262 A2: the same journal filter as the startup scan, through the same helper (read once per engine): a wait of a
            # session this app's journal does not hold as interrupted is never scheduled - one warning per such cache, nothing written.
            # The journal is runtime.run_manager's store - in production the very run_manager this waiter probes with (create_app hands
            # both the same object; doc 262 A2 fix log R1-3) - and it is read off the event loop (fix log R2-2): this handler runs after
            # run_manager.start(), when the heartbeat thread shares the store's lock, and the store's blocking SQLite work belongs in a worker.
            sessions, _status, _latest = await asyncio.to_thread(engine_hooks.journal_interrupted_sessions, self.runtime, app_name, log=self.log)
            for row in rows:
                sp = row.get("supply") or {}
                if row.get("stopped") or not row.get("supply_waiting") or sp.get("state") != "AUTHORIZED" or not sp.get("next_probe_at"):
                    continue   # a human stop / an open question, no wait, a suspended or expired wait: nothing to probe (spec §1.7)
                if not engine_hooks.journal_session_matches(sessions, row.get("session_id"), row.get("user_id")):
                    self.log.warning("supply waiter: cache %s (session %s) is waiting for its supply but %s; not scheduled (doc 262 A2)",
                                     Path(row["cache_dir"]).name, opaque_runtime_ref(row.get("session_id")),
                                     "this app has no session journal to check it against" if sessions is None
                                     else "its session is not a journal-interrupted session of this app")
                    continue
                reason = await asyncio.to_thread(engine_hooks.recovery_block_reason, Path(row["cache_dir"]), row.get("session_id"))
                if reason:
                    self.log.warning("supply waiter: cache %s not scheduled: %s", Path(row["cache_dir"]).name, reason)
                    continue
                self.schedule(app_name, Path(row["cache_dir"]))

    def schedule(self, app_name: str, cache_dir: Path, *, probe_now: bool = False) -> None:
        """Idempotent per (app_name, cache_name): start the wait loop when none is alive; with ``probe_now`` wake a live one so it
        re-reads ``probe.next_at`` (a wake-up never means "probe now": the engine alone decides when a probe is due, spec §1.6)."""
        cache_dir = Path(cache_dir)
        key = (str(app_name), cache_dir.name)
        entry = self._tasks.get(key)
        if entry is not None and not entry["task"].done():
            if probe_now:
                entry["wake"].set()
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self.log.warning("supply waiter: no running event loop; cache %s is not scheduled until the next restart or probe", cache_dir.name)
            return
        wake = asyncio.Event()
        if probe_now:
            wake.set()
        entry = {"task": None, "wake": wake, "next_at": None, "probing": False, "app_name": key[0], "cache_name": key[1]}
        entry["task"] = loop.create_task(self._wait_loop(key[0], cache_dir, entry), name=f"supply-wait-{key[0]}-{key[1]}")
        self._tasks[key] = entry
        self.log.info("supply waiter: cache %s scheduled (app %s)", cache_dir.name, app_name)

    def cancel(self, app_name: str, cache_name: str) -> None:
        entry = self._tasks.pop((str(app_name), str(cache_name)), None)
        if entry is not None and not entry["task"].done():
            entry["task"].cancel()

    async def shutdown(self) -> None:
        """Cancel every wait task; never raises (registered before the run manager's shutdown, spec §2.6)."""
        entries = list(self._tasks.values())
        self._tasks.clear()
        for entry in entries:
            if not entry["task"].done():
                entry["task"].cancel()
        if entries:
            try:
                await asyncio.gather(*(e["task"] for e in entries), return_exceptions=True)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("supply waiter shutdown: %s", public_exception_summary(exc))

    def snapshot(self) -> dict:
        """{"waiting": [{"app_name", "cache_name", "next_at", "probing"}]} for logs / tests (live tasks only)."""
        return {"waiting": [{"app_name": e["app_name"], "cache_name": e["cache_name"], "next_at": e["next_at"], "probing": bool(e["probing"])}
                            for e in self._tasks.values() if not e["task"].done()]}

    # ---- the per-cache loop (spec §2.6 steps 1-9) --------------------------------------------------------------------------

    async def _wait_loop(self, app_name: str, cache_dir: Path, entry: dict) -> None:
        engine_dir = cache_dir.resolve().parent.parent   # <engine>/.execution_cache/<N>
        try:
            prepare = importlib.import_module("prepare_cache")
            supply_flow = importlib.import_module("lib.supply_flow")
            stop_state = importlib.import_module("lib.stop_state")
        except ImportError as exc:
            self.log.warning("supply waiter: cache %s cannot be probed - engine modules missing (%s)", cache_dir.name, public_exception_summary(exc))
            return
        booked_stale = False
        unaccounted = 0   # probe runs in a row that ended without the engine touching the record
        try:
            while True:
                # 1. the lifecycle decides; a stale probe (died with an earlier process, not booked by the scan) is booked once
                life = prepare._read_lifecycle(cache_dir)
                supply = life.get("supply")
                if not isinstance(supply, dict) or supply.get("state") != "AUTHORIZED":
                    self.log.info("supply waiter: cache %s is no longer waiting (%s)", cache_dir.name, (supply or {}).get("state") if isinstance(supply, dict) else "no record")
                    return
                probe = supply.get("probe") or {}
                if probe.get("started_at") and not booked_stale:
                    booked_stale = True
                    outcome = await asyncio.to_thread(supply_flow.note_probe_end, cache_dir, run_status=_HOST_RESTART, error_code=_HOST_RESTART)
                    await self._post_outcome_text(app_name, cache_dir, life, outcome)
                    continue
                if probe.get("next_at") is None:
                    self.log.info("supply waiter: cache %s has no probe time (suspended or expired); nothing to probe", cache_dir.name)
                    return
                entry["next_at"] = probe.get("next_at")
                # 2. a human stop or an open question pauses the probes: the human's next message decides
                if stop_state.stop_status(cache_dir).get("open"):
                    self.log.info("supply waiter: cache %s paused by a human stop / an open question", cache_dir.name)
                    return
                # 3. only a RUNNING run is probed
                index = _read_index(cache_dir)
                if not index or index.get("run_state") != "RUNNING":
                    return
                # 4. sleep in slices until next_at; a wake-up re-reads, it never probes early
                remaining = _seconds_until(probe.get("next_at"))
                if remaining is None:
                    self.log.warning("supply waiter: cache %s has an unreadable probe time", cache_dir.name)
                    return
                if remaining > 0:
                    await self._sleep_slice(entry["wake"], min(remaining, self.poll_seconds))
                    continue
                # 5. never race a turn of the session
                key = self._key(app_name, life, index)
                if key is None:
                    self.log.warning("supply wait for cache %s has no user id on record; nothing probes until the first human message records one and wakes the waiter", cache_dir.name)
                    return
                if await self.run_manager.get_active_run(key) is not None:
                    await self._sleep_slice(entry["wake"], self.poll_seconds)
                    continue
                # 6. the probe is the engine's own recovery prompt (spec §0.3)
                from .engine_paths import program_directory
                from .engine_hooks import recovery_block_reason
                reason = await asyncio.to_thread(recovery_block_reason, cache_dir, index["session_id"])
                if reason:
                    self.log.warning("supply waiter: cache %s not probed: %s", cache_dir.name, reason)
                    return
                prompt = prepare.resume_prompt_for(cache_dir, program_directory(engine_dir), error_code="SUPPLY_PROBE")
                if not prompt:
                    return
                # 7-8. one host run, source supply_probe, a machine turn to the engine
                from .runs import ActiveRunError  # noqa: PLC0415 - avoid an import cycle at module load

                user_id = str(key.user_id if hasattr(key, "user_id") else key[1])
                probed_next_at = probe.get("next_at")
                try:
                    record = await self.run_manager.start_run(
                        runner=self.runtime.get_runner(app_name), key=key, message=prompt, source_channel="supply_probe",
                        run_config=_engine_reentry_run_config("supply_probe", user_id=user_id),
                    )
                except ActiveRunError:
                    await self._sleep_slice(entry["wake"], self.poll_seconds)
                    continue
                entry["probing"] = True
                self.log.info("supply waiter: cache %s probed (run %s)", cache_dir.name, getattr(record, "run_id", None))
                # 9. wait for that run to end, then account for it (a no-op when the engine already did)
                status, error_code = await self._wait_terminal(record, key)
                entry["probing"] = False
                outcome = await asyncio.to_thread(supply_flow.note_probe_end, cache_dir, run_status=status, error_code=error_code,
                                                  run_id=getattr(record, "run_id", None))
                await self._post_outcome_text(app_name, cache_dir, life, outcome)
                booked_stale = False
                if outcome is not None:
                    unaccounted = 0
                    continue
                after = prepare._read_lifecycle(cache_dir).get("supply")
                after = after if isinstance(after, dict) else {}
                after_probe = after.get("probe") or {}
                if not (after.get("state") == "AUTHORIZED" and after_probe.get("next_at") == probed_next_at and not after_probe.get("started_at")):
                    unaccounted = 0   # the record moved (a hold, a close, a human answer): step 1 reads it
                    continue
                unaccounted += 1
                if unaccounted < self.unaccounted_max:
                    self.log.warning("supply waiter: probe run %s of cache %s ended %s without reaching the engine; next look in %.0f s",
                                     getattr(record, "run_id", None), cache_dir.name, status, self.unaccounted_seconds)
                    await self._sleep_slice(entry["wake"], self.unaccounted_seconds)
                    continue
                # the engine is not reached at all (a bootstrap error, AGENT_UNAVAILABLE): one failed probe, so backoff and cap apply
                unaccounted = 0
                booked = await asyncio.to_thread(supply_flow.record_probe_failure, cache_dir, error_code=f"PROBE_UNACCOUNTED_{status}",
                                                 invocation_id=str(getattr(record, "run_id", None) or ""), human_turn=False)
                self.log.warning("supply waiter: %d probe runs of cache %s in a row ended without reaching the engine; booked as one failed probe (%s)",
                                 self.unaccounted_max, cache_dir.name, booked.get("state"))
                if booked.get("state") == "WAIT_EXPIRED":
                    text = await asyncio.to_thread(supply_flow.hold_notice, cache_dir, booked)
                    await self._post_outcome_text(app_name, cache_dir, life, dict(booked, public_text=text))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one wait never takes the process down; the next schedule / restart derives the state again
            self.log.warning("supply waiter: cache %s loop ended: %s", cache_dir.name, public_exception_summary(exc))

    async def _sleep_slice(self, wake: asyncio.Event, seconds: float) -> None:
        wake.clear()
        try:
            await asyncio.wait_for(wake.wait(), timeout=max(0.0, seconds))
        except asyncio.TimeoutError:
            pass

    def _key(self, app_name: str, life: dict, index: dict):
        user_id = life.get("user_id")
        session_id = index.get("session_id")
        if not user_id or not session_id:
            return None
        return self.runtime.session_key(app_name, str(user_id), str(session_id))

    async def _wait_terminal(self, record, key) -> tuple[str, str | None]:
        """Poll the probe's host run until it is terminal; (status, error_code). A run the manager no longer knows counts as ended."""
        run_id = getattr(record, "run_id", None)
        while True:
            current = await self.run_manager.get_run(run_id, key=key) if run_id is not None else None
            if current is None:
                return "UNKNOWN", None
            status = _status_value(getattr(current, "status", None))
            if status in _TERMINAL_RUN_STATUSES:
                return status, getattr(current, "error_code", None)
            await asyncio.sleep(self.poll_seconds)

    async def _post_outcome_text(self, app_name: str, cache_dir: Path, life: dict, outcome) -> None:
        """The wait_expired notice note_probe_end returns when the cap was reached with no turn to speak it (spec §2.6, last
        paragraph): posted through the runner while no run of the session is active."""
        text = (outcome or {}).get("public_text") if isinstance(outcome, dict) else None
        if not text:
            return
        index = _read_index(cache_dir) or {}
        key = self._key(app_name, life, index)
        if key is None:
            return
        try:
            while await self.run_manager.get_active_run(key) is not None:
                await asyncio.sleep(self.poll_seconds)
            runner = self.runtime.get_runner(app_name)
            event = await runner.post_host_message(user_id=str(life.get("user_id")), session_id=str(index.get("session_id")), text=str(text), kind="engine")
            if event is not None:
                from .engine_hooks import mark_background_menu_delivered
                mark_background_menu_delivered(cache_dir, str(text), event,
                    session_id=str(index.get("session_id")), trace_id=index.get("trace_id"))
        except Exception as exc:  # noqa: BLE001
            self.log.warning("supply waiter: notice for cache %s could not be posted: %s", cache_dir.name, public_exception_summary(exc))


def _read_index(cache_dir: Path) -> dict | None:
    try:
        index = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return index if isinstance(index, dict) else None


def _interrupted_rows(prepare, engine_dir: Path, created_before: str | None) -> list[dict]:
    """prepare.interrupted_runs with the created-at guard (spec §1.7); an alpha.104 engine has no ``created_before`` keyword, so
    the same guard is applied here on the key such a row has (``started_at``; ``created_at`` is alpha.105)."""
    if created_before is None:
        return list(prepare.interrupted_runs(engine_dir))
    try:
        return list(prepare.interrupted_runs(engine_dir, created_before=created_before))
    except TypeError:
        return [r for r in prepare.interrupted_runs(engine_dir)
                if not (isinstance(r.get("created_at") or r.get("started_at"), str)
                        and (r.get("created_at") or r.get("started_at")) >= created_before)]


__all__ = ["SupplyWaiter"]
