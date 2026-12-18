"""Session CRUD, execution, and session-scoped SSE routes."""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

from fastapi import APIRouter, Header, HTTPException, Query, Request
from sse_starlette.sse import EventSourceResponse

from ...agents.invocation_context import RunConfig
from ...engine_identity import EngineOwnershipError, EngineOwnerStorageError, claim_context, engine_session_lock, host_cache_path_safe
from ...input_origin import _interactive_run_config
from ...runs import (
    ActiveRunError, RunDeletionCapacityError, RunDeletionReconciliationPendingError, RunNotFoundError,
    RunOwnershipError, TerminalReconciliationPendingError,
)
from ...sessions.base_session_service import SessionAlreadyExistsError
from ...provider_session_lifecycle import ProviderSessionRetirementError
from ..app_state import ServerRuntime
from ..sse import LifecycleEventSourceResponse, RunJournalEventSourceResponse
from .engine_actions import _end_stopped_engine_run, _stopped_engine_run
from .models import CreateSessionRequest, RunAgentRequest


_MAX_EVENT_CURSOR = (1 << 63) - 1


def _extract_message(
    req: RunAgentRequest,
    *,
    max_parts: int,
    max_bytes: int,
) -> str:
    if not req.new_message:
        return ""
    parts = req.new_message.get("parts", [])
    if not isinstance(parts, list):
        raise HTTPException(422, "new_message.parts must be a list")
    if len(parts) > max_parts:
        raise HTTPException(
            413,
            f"new_message.parts exceeds the {max_parts}-part limit",
        )

    texts: list[str] = []
    size = 0
    for part in parts:
        if not isinstance(part, dict):
            raise HTTPException(422, "Each new_message part must be an object")
        text = part.get("text")
        if text is None or text == "":
            continue
        if not isinstance(text, str):
            raise HTTPException(422, "Each new_message text value must be a string")
        if texts:
            size += 1
        size += len(text.encode("utf-8"))
        if size > max_bytes:
            raise HTTPException(
                413,
                f"Message text exceeds the {max_bytes}-byte limit",
            )
        texts.append(text)
    return " ".join(texts)


def _session_summary(session) -> dict:
    return {
        "id": session.id,
        "app_name": session.app_name,
        "user_id": session.user_id,
        "agent_name": session.agent_name,
        "last_agent": session.last_agent,
        "title": session.title,
        "created_at": session.created_at,
        "last_update_time": session.last_update_time,
    }


def _session_detail(session) -> dict:
    from ...host_publication import presentation_events
    detail = {
        **_session_summary(session),
        "state": dict(session.state),
        "events": [json.loads(event.model_dump_json()) for event in session.events],
    }
    if any(event.host_publication for event in session.events):
        detail['presentation_order'] = presentation_events(session.events, spans=True)
    return detail


def _enqueue_session_stream_event(
    queue: asyncio.Queue[dict],
    data: dict,
    dropped_events: int,
) -> int:
    if queue.full():
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
        else:
            dropped_events += 1
    if dropped_events:
        data = {**data, "dropped_events": dropped_events}
    queue.put_nowait(data)
    return dropped_events


def _matches_session_stream(
    data: object,
    *,
    app_name: str,
    user_id: str,
    session_id: str,
) -> bool:
    return (
        isinstance(data, dict)
        and data.get("app_name") == app_name
        and data.get("user_id") == user_id
        and data.get("session_id") == session_id
    )


def create_session_router(
    *,
    runtime: ServerRuntime,
    max_message_parts: int,
    max_message_bytes: int,
    max_stream_queue: int,
    logger: logging.Logger,
) -> APIRouter:
    """Build session routes against one explicit application runtime."""
    router = APIRouter()
    svc = runtime.session_service
    run_manager = runtime.run_manager

    def run_conflict(exc: ActiveRunError) -> HTTPException:
        return HTTPException(
            409,
            detail={
                "code": "SESSION_RUN_ACTIVE",
                "run_id": exc.record.run_id,
                "status": exc.record.status.value,
            },
        )

    async def start_managed_run(req: RunAgentRequest, *, streaming: bool, request: Request):
        if not runtime.startup_scan_done:   # alpha.105 (doc 258 §2 / doc 259): no new run until the interrupted-run scan has asked its questions
            raise HTTPException(503, detail={"code": "STARTUP_SCAN_PENDING"})
        runtime.validate_id(req.user_id, "user id")
        runtime.validate_id(req.session_id, "session id")
        from ...integrations.aiqp import activate_turn, capture_http_turn

        turn = await capture_http_turn(
            runtime.aiqp_host, request, app_name=req.app_name,
            user_id=req.user_id, session_id=req.session_id,
        )
        message = _extract_message(
            req,
            max_parts=max_message_parts,
            max_bytes=max_message_bytes,
        )
        if turn is not None:
            from ...integrations.aiqp import bind_http_model_input

            await bind_http_model_input(turn,
                host=runtime.aiqp_host, app_name=req.app_name, user_id=req.user_id,
                session_id=req.session_id, text=message,
            )
        key = runtime.session_key(req.app_name, req.user_id, req.session_id)
        try:
            with activate_turn(turn):
                async with runtime.agent_mutation_lock:
                    runner = runtime.get_runner(req.app_name)
                    await claim_context(SimpleNamespace(
                        agent=runner.agent, session_service=svc,
                        session=SimpleNamespace(app_name=runtime.cli_name or req.app_name,
                                                user_id=req.user_id, id=req.session_id),
                        run_config=RunConfig(context={"channel": "web", "user_id": req.user_id}),
                    ))
                    record = await run_manager.start_run(
                        runner=runner,
                        key=key,
                        message=message,
                        source_channel="web",
                        run_config=_interactive_run_config(
                            runner,
                            user_id=key.user_id,
                            session_id=key.session_id,
                            streaming=streaming,
                            context={
                                "channel": "web",
                                "user_id": req.user_id,
                            },
                        ),
                    )
        except ActiveRunError as exc:
            raise run_conflict(exc) from None
        except EngineOwnershipError:
            raise HTTPException(409, detail={"code": "ENGINE_SESSION_OWNERSHIP_CONFLICT"}) from None
        except EngineOwnerStorageError:
            raise HTTPException(503, detail={"code": "ENGINE_OWNER_PUBLICATION_FAILED"}) from None
        return record, key

    async def require_run(app_name, user_id, session_id, run_id):
        await runtime.get_routed_session(app_name, user_id, session_id, metadata_only=True)
        key = runtime.session_key(app_name, user_id, session_id)
        record = await run_manager.get_run(run_id, key=key)
        if record is None:
            raise HTTPException(404, f"Run '{run_id}' not found")
        return record, key

    def require_local_live_owner(record) -> None:
        if (
            not record.status.terminal
            and record.owner_instance_id != run_manager.instance_id
        ):
            raise HTTPException(
                409,
                detail={
                    "code": "RUN_OWNED_BY_OTHER_INSTANCE",
                    "run_id": record.run_id,
                },
            )

    @router.post("/apps/{app_name}/users/{user_id}/sessions")
    async def create_session(
        app_name: str,
        user_id: str,
        req: CreateSessionRequest,
    ):
        runtime.get_runner(app_name)
        runtime.validate_id(user_id, "user id")
        if req.session_id is not None:
            runtime.validate_id(req.session_id, "session id")
        try:
            session = await svc.create_session(
                runtime.cli_name or app_name,
                user_id,
                agent_name=app_name,
                session_id=req.session_id,
                state=req.state,
                title=req.title,
            )
        except SessionAlreadyExistsError:
            raise HTTPException(
                409,
                f"Session '{req.session_id}' already exists",
            ) from None
        return _session_summary(session)

    @router.get("/apps/{app_name}/users/{user_id}/sessions")
    async def list_sessions(
        app_name: str, user_id: str,
        limit: int | None = Query(None, ge=1, le=500),
        cursor: str | None = Query(None, max_length=4096),
    ):
        runtime.get_runner(app_name)
        runtime.validate_id(user_id, "user id")
        try:
            page = await svc.list_session_summaries(
                runtime.cli_name or app_name, user_id, agent_name=app_name,
                limit=limit, cursor=cursor,
            )
        except ValueError:
            raise HTTPException(422, 'Invalid session pagination') from None
        items = [summary.as_dict() for summary in page.items]
        if limit is None:
            return items  # Existing HTTP callers retain the unpaged array shape.
        return {'items': items, 'next_cursor': page.next_cursor}

    @router.get("/apps/{app_name}/users/{user_id}/sessions/{session_id}")
    async def get_session(app_name: str, user_id: str, session_id: str):
        return _session_detail(
            await runtime.get_routed_session(app_name, user_id, session_id)
        )

    @router.delete("/apps/{app_name}/users/{user_id}/sessions/{session_id}")
    async def delete_session(app_name: str, user_id: str, session_id: str, end_stopped: bool = Query(False)):
        runtime.get_runner(app_name)
        runtime.validate_id(user_id, "user id")
        runtime.validate_id(session_id, "session id")
        real_app = runtime.cli_name or app_name
        key = runtime.session_key(app_name, user_id, session_id)
        # Resolve capability/readiness before provider/native/Session mutation.
        # Unknown custom backends must never turn this into a broad bare delete.
        scoped_history = None
        if runtime.history_service is not None:
            from ...history import HistoryAppScopeError, history_for_app
            try:
                scoped_history = history_for_app(runtime.history_service, real_app)
                await scoped_history.validate_app_scope()
            except HistoryAppScopeError as exc:
                raise HTTPException(503, detail={'code': exc.code}) from None
        legacy_users = await runtime.engine_session_users(app_name, user_id, session_id)
        stopped = _stopped_engine_run(app_name, session_id, engine_dir=runtime.engine_dirs.get(app_name), user_id=user_id, legacy_users=legacy_users, owner_app_name=real_app)
        if stopped is not None:
            # an active host run wins before anything is ended (doc 256 §0.1 item 3: the off-loop end_stopped_run may only run
            # while no on-loop lifecycle writer exists) - the same check the end route makes first
            active = await run_manager.get_active_run(key)
            if active is not None:
                raise run_conflict(ActiveRunError(active))
            if not end_stopped:
                raise HTTPException(
                    409,
                    detail={"code": "SESSION_HAS_STOPPED_RUN", "cache_name": stopped[0].name, "stop_id": stopped[1]},
                )
        session_deleted = 0
        session_events_deleted = 0
        history_deleted = 0

        async def delete_persisted_session() -> None:
            # Match Runner order: execution -> Engine -> short History commit.
            # Never wait for the execution lock while holding commit admission.
            async with svc.session_run_lock(real_app, user_id, session_id):
                engine = runtime.engine_dirs.get(app_name)
                if engine is not None and host_cache_path_safe(engine, engine, directory=True):
                    async with engine_session_lock(engine, session_id):
                        async with (svc.session_membership_lock(real_app, session_id),
                                    svc.session_history_lock(real_app, user_id, session_id)):
                            return await delete_owned_session()
                async with (svc.session_membership_lock(real_app, session_id),
                            svc.session_history_lock(real_app, user_id, session_id)):
                    return await delete_owned_session()

        async def delete_owned_session() -> None:
            nonlocal session_deleted, session_events_deleted, history_deleted
            from ...models.acp_llm import ACPLlm

            # The preflight above is advisory only. Recheck and perform the
            # native mutation inside the same fence as registration/deletion.
            current_users = await runtime.engine_session_users(app_name, user_id, session_id)
            stopped_now = _stopped_engine_run(
                app_name, session_id, engine_dir=runtime.engine_dirs.get(app_name), user_id=user_id, legacy_users=current_users, owner_app_name=real_app,
            )
            if stopped_now is not None:
                if not end_stopped:
                    raise HTTPException(
                        409, detail={"code": "SESSION_HAS_STOPPED_RUN",
                                     "cache_name": stopped_now[0].name, "stop_id": stopped_now[1]},
                    )
                result = await asyncio.to_thread(_end_stopped_engine_run, stopped_now[0])
                if result.get("status") not in {"ENDED", "ALREADY_TERMINAL"}:
                    raise HTTPException(
                        409, detail={"code": "ENGINE_END_NOT_APPLIED", "status": result.get("status")},
                    )
            # The callback already owns the cross-manager registration fence.
            # Deletion passed the current stop/end checks. Retire this generation
            # before deleting its persisted Session.
            session = await svc.get_session(real_app, user_id, session_id)
            if session is not None:
                names = {app_name, session.agent_name, session.last_agent}
                names.update(event.author for event in session.events)
                stack = list(runtime.loaded_agents.values())
                seen = set()
                while stack:
                    agent = stack.pop()
                    if id(agent) in seen:
                        continue
                    seen.add(id(agent))
                    names.add(agent.name)
                    stack.extend(getattr(agent, "sub_agents", ()))
                await ACPLlm.retire_session_bindings(
                    app_name=real_app, user_id=user_id, soulbot_session_id=session_id,
                    lifecycle_id=session.lifecycle_id, agent_names={name for name in names if name},
                )
            session = await svc.get_session(real_app, user_id, session_id)
            if session is not None:
                session_events_deleted = len(session.events)
                await svc.delete_session(real_app, user_id, session_id)
                session_deleted = 1

            history_service = scoped_history
            delete_history = getattr(
                history_service,
                "delete_session_history",
                None,
            )
            if callable(delete_history):
                history_deleted = await delete_history(
                    session_id,
                    user_id=user_id,
                    agent=None if runtime.cli_name else app_name,
                )

        try:
            journal = await run_manager.delete_session_data(
                key,
                delete_persisted_session=delete_persisted_session,
            )
        except ActiveRunError as exc:
            raise run_conflict(exc) from None
        except (TerminalReconciliationPendingError, RunDeletionCapacityError, RunDeletionReconciliationPendingError) as exc:
            raise HTTPException(503, detail={"code": exc.code}) from None
        except ProviderSessionRetirementError as exc:
            raise HTTPException(503, detail={"code": exc.code}) from None
        except EngineOwnershipError:
            raise HTTPException(409, detail={"code": "ENGINE_SESSION_OWNERSHIP_CONFLICT"}) from None
        if not any((session_deleted, history_deleted, journal.runs_deleted)):
            raise HTTPException(404, f"Session '{session_id}' not found")
        return {
            "status": "deleted",
            "session_deleted": session_deleted,
            "session_events_deleted": session_events_deleted,
            "runs_deleted": journal.runs_deleted,
            "run_events_deleted": journal.run_events_deleted,
            "run_event_bytes_deleted": journal.event_payload_bytes_deleted,
            "history_deleted": history_deleted,
            "physical_reclaim_deferred": True,
        }

    @router.post("/run")
    async def run_agent(req: RunAgentRequest, request: Request):
        record, key = await start_managed_run(req, streaming=False, request=request)
        events = []
        async for durable_event in run_manager.subscribe(record.run_id, key=key):
            event = json.loads(durable_event.event_json)
            if (
                not event.get("partial")
                and not event.get("internal")
                and not event.get("synthetic")
            ):
                events.append(event)
        return events

    @router.post("/runs", status_code=202)
    async def create_run(req: RunAgentRequest, request: Request):
        record, _ = await start_managed_run(req, streaming=True, request=request)
        return record.to_dict()

    @router.post("/run_sse")
    async def run_agent_sse(req: RunAgentRequest, request: Request):
        record, key = await start_managed_run(req, streaming=True, request=request)

        async def event_generator():
            try:
                async for event in run_manager.subscribe(record.run_id, key=key):
                    yield {
                        "id": str(event.seq),
                        "data": event.event_json.decode("utf-8"),
                    }
            except asyncio.CancelledError:
                # The HTTP subscriber is gone; SessionRunManager still owns the run.
                return

        return EventSourceResponse(
            event_generator(),
            headers={"X-SoulBot-Run-Id": record.run_id},
        )

    @router.get(
        "/apps/{app_name}/users/{user_id}/sessions/{session_id}/runs"
    )
    async def list_session_runs(
        app_name: str,
        user_id: str,
        session_id: str,
        limit: int = Query(50, ge=1, le=500),
    ):
        await runtime.get_routed_session(app_name, user_id, session_id, metadata_only=True)
        key = runtime.session_key(app_name, user_id, session_id)
        records = await run_manager.list_runs(key, limit=limit)
        return [record.to_dict() for record in records]

    @router.get(
        "/apps/{app_name}/users/{user_id}/sessions/{session_id}/active-run"
    )
    async def get_active_run(app_name: str, user_id: str, session_id: str):
        await runtime.get_routed_session(app_name, user_id, session_id, metadata_only=True)
        key = runtime.session_key(app_name, user_id, session_id)
        record = await run_manager.get_active_run(key)
        return record.to_dict() if record is not None else None

    @router.get(
        "/apps/{app_name}/users/{user_id}/sessions/{session_id}"
        "/runs/{run_id}/snapshot"
    )
    async def get_run_snapshot(
        app_name: str,
        user_id: str,
        session_id: str,
        run_id: str,
        after_seq: int = Query(0, ge=0),
        through_seq: int | None = Query(None, ge=0),
        limit: int = Query(2000, ge=1, le=2000),
    ):
        record, key = await require_run(app_name, user_id, session_id, run_id)
        high_water = record.last_seq if through_seq is None else through_seq
        if not after_seq <= high_water <= record.last_seq:
            raise HTTPException(400, "snapshot cursors must stay within the committed run")
        try:
            events = await run_manager.store.list_events(
                run_id, key=key, after_seq=after_seq, through_seq=high_water, limit=limit,
            )
        except RunNotFoundError:
            # An authorized terminal journal can disappear between the two
            # reads through Session deletion or retention pruning. Never turn
            # that into an empty, falsely complete committed snapshot.
            raise HTTPException(404, f"Run '{run_id}' not found") from None
        last_read = events[-1].seq if events else after_seq
        return {
            "run": record.to_dict(), "through_seq": high_water,
            "events": [{"seq": event.seq, "event": json.loads(event.event_json)} for event in events],
            "next_after_seq": last_read if last_read < high_water else None,
        }

    @router.get(
        "/apps/{app_name}/users/{user_id}/sessions/{session_id}"
        "/runs/{run_id}/events"
    )
    async def stream_run_events(
        app_name: str,
        user_id: str,
        session_id: str,
        run_id: str,
        after_seq: int | None = Query(None, ge=0),
        last_event_id: str | None = Header(None, alias="Last-Event-ID"),
    ):
        record, key = await require_run(app_name, user_id, session_id, run_id)
        require_local_live_owner(record)
        header_seq: int | None = None
        if last_event_id is not None:
            try:
                header_seq = int(last_event_id)
            except ValueError:
                raise HTTPException(400, "Last-Event-ID must be an integer") from None
            if header_seq < 0:
                raise HTTPException(400, "Last-Event-ID must be non-negative")
        if after_seq is not None and header_seq is not None and after_seq != header_seq:
            raise HTTPException(400, "after_seq conflicts with Last-Event-ID")
        cursor = after_seq if after_seq is not None else (header_seq or 0)
        # Validate before sending SSE headers or passing a Python integer to
        # the journal's signed 64-bit sequence binding.
        if cursor > _MAX_EVENT_CURSOR:
            raise HTTPException(400, "Event cursor exceeds the signed 64-bit sequence range")

        last_seq = record.last_seq if record.status.terminal else None
        return RunJournalEventSourceResponse(
            run_manager.subscribe(run_id, key=key, after_seq=cursor, terminal_last_seq=last_seq),
            run_id=run_id,
            terminal=last_seq is not None,
        )

    @router.post(
        "/apps/{app_name}/users/{user_id}/sessions/{session_id}"
        "/runs/{run_id}/cancel"
    )
    async def cancel_run(
        app_name: str,
        user_id: str,
        session_id: str,
        run_id: str,
    ):
        _, key = await require_run(app_name, user_id, session_id, run_id)
        try:
            record = await run_manager.cancel_run(run_id, key=key)
        except RunNotFoundError:
            raise HTTPException(404, f"Run '{run_id}' not found") from None
        except RunOwnershipError:
            raise HTTPException(
                409,
                detail={
                    "code": "RUN_OWNED_BY_OTHER_INSTANCE",
                    "run_id": run_id,
                },
            ) from None
        return record.to_dict()

    if runtime.bus is not None:
        from ...bus.events import AGENT_RESPONSE, SESSION_UPDATED

        def response_stream(user_id: str, app_name: str | None = None, session_id: str | None = None,
                            lifecycle_id: str | None = None):
            real_app = runtime.cli_name or app_name
            queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=max_stream_queue)
            dropped_events = 0
            closed = False

            async def enqueue(data, notification):
                nonlocal dropped_events
                if closed:
                    return
                identity = (notification['app_name'], user_id, notification['session_id'])
                current = await svc.get_session_metadata(*identity)
                if closed:
                    return
                generation = current.lifecycle_id if current is not None else None
                # Untagged custom publishers keep their legacy contract, but
                # even their queued copies are tied to the row observed here.
                if 'lifecycle_id' in notification and (
                        not isinstance(notification['lifecycle_id'], str)
                        or notification['lifecycle_id'] != generation):
                    return
                if app_name is not None and generation != lifecycle_id:
                    return
                data['_notification_identity'] = identity
                data['_notification_lifecycle'] = generation
                dropped_events = _enqueue_session_stream_event(queue, data, dropped_events)

            async def on_session_updated(event):
                nonlocal dropped_events
                if not isinstance(event.data, dict) or event.data.get('user_id') != user_id:
                    return
                if app_name is not None and not _matches_session_stream(
                    event.data, app_name=real_app, user_id=user_id, session_id=session_id):
                    return
                if not isinstance(event.data.get('app_name'), str) or not isinstance(event.data.get('session_id'), str):
                    return
                await enqueue(dict(
                    kind='run_changed', agent='', text='', trigger_type='user', timestamp=event.timestamp,
                    **({'run_id': event.data['run_id']} if isinstance(event.data.get('run_id'), str) else {}),
                    **({'app_name': event.data['app_name'], 'user_id': user_id,
                        'session_id': event.data['session_id'], 'cli_name': runtime.cli_name} if app_name is None else {})), event.data)

            async def on_agent_response(event):
                nonlocal dropped_events
                if app_name is not None and not _matches_session_stream(
                    event.data,
                    app_name=real_app,
                    user_id=user_id,
                    session_id=session_id,
                ):
                    return
                if app_name is None and (not isinstance(event.data, dict) or event.data.get("user_id") != user_id
                        or not isinstance(event.data.get("app_name"), str) or not isinstance(event.data.get("session_id"), str)):
                    return
                # alpha.105 (doc 259 §2.8): a host-posted question / notice ("engine") and a text posted inside a probe / H3 run
                # ("supply_probe" / "engine_recovery") reach an open chat page live; a plain "user" turn still streams through /run_sse
                if event.data.get('trigger_type') == 'user':
                    await on_session_updated(event)
                    return
                if event.data.get("trigger_type") not in ("scheduled", "message", "engine", "supply_probe", "engine_recovery"):
                    return
                await enqueue(
                    {
                        "agent": event.data.get("agent", ""),
                        "text": event.data.get("text", ""),
                        "trigger_type": event.data.get("trigger_type", ""),
                        "timestamp": event.timestamp,
                        **({"event_id": event.data["event_id"]} if isinstance(event.data.get("event_id"), str) else {}),
                        **({"app_name": event.data["app_name"], "user_id": user_id,
                            "session_id": event.data["session_id"], "cli_name": runtime.cli_name} if app_name is None else {}),
                    },
                    event.data,
                )
                if dropped_events and dropped_events & (dropped_events - 1) == 0:
                    logger.warning(
                        "Session SSE client is falling behind; dropped_events=%d",
                        dropped_events,
                    )

            runtime.bus.subscribe(AGENT_RESPONSE, on_agent_response)
            runtime.bus.subscribe(SESSION_UPDATED, on_session_updated)

            def cleanup():
                nonlocal closed
                if closed:
                    return
                closed = True
                runtime.bus.unsubscribe(AGENT_RESPONSE, on_agent_response)
                runtime.bus.unsubscribe(SESSION_UPDATED, on_session_updated)

            async def gen():
                try:
                    while True:
                        try:
                            data = await asyncio.wait_for(queue.get(), timeout=5.0)
                            identity = data.pop('_notification_identity')
                            generation = data.pop('_notification_lifecycle')
                            current = await svc.get_session_metadata(*identity)
                            if (current.lifecycle_id if current is not None else None) != generation:
                                continue
                            yield {"data": json.dumps(data, ensure_ascii=False)}
                        except asyncio.TimeoutError:
                            continue
                except asyncio.CancelledError:
                    pass
                finally:
                    cleanup()

            return LifecycleEventSourceResponse(gen(), ping=15, close=cleanup)

        @router.get("/apps/{app_name}/users/{user_id}/sessions/{session_id}/events/stream")
        async def session_events_stream(app_name: str, user_id: str, session_id: str):
            session = await runtime.get_routed_session(app_name, user_id, session_id, metadata_only=True)
            return response_stream(user_id, app_name, session_id, session.lifecycle_id)

        @router.get("/users/{user_id}/events/stream")
        async def user_events_stream(user_id: str):
            runtime.validate_id(user_id, "user id")
            return response_stream(user_id)

    return router


__all__ = ["create_session_router"]
