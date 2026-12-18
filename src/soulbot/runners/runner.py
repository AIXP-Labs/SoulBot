"""Runner — drives agent execution and manages the session lifecycle."""

from __future__ import annotations

import re
import time
import asyncio
import inspect
import logging
import uuid
from contextlib import AsyncExitStack, ExitStack, aclosing
from typing import TYPE_CHECKING, AsyncGenerator, Callable, Literal, Optional

from ..agents.base_agent import BaseAgent
from ..agents.invocation_context import (
    InvocationBudgetExceededError,
    InvocationContext,
    RunConfig,
)
from ..agents.recovery import RecoveryDecision, RecoveryRequest
from ..events.event import Content, EngineSource, Event, Part, RecoveryProgress
from ..privacy import opaque_runtime_ref, public_exception_summary
from ..sessions.base_session_service import BaseSessionService, SessionLifecycleChangedError
from ..host_publication import during_turn, publication_event
from .text_fences import FENCE_KINDS, TextFenceScanner, strip_text_fences
from pathlib import Path


def _new_turn_tally(turn_index: int) -> dict:
    """doc 59 C: the per-turn timeline the runner keeps while a turn streams (persisted events carry no partials)."""
    return {"turn": turn_index, "started_at": time.time(), "ended_at": None, "phases": [],
            "thought_chars": 0, "text_chars": 0, "tool_calls": 0, "saw_partial": False,
            "visible": "", "reports_written": []}   # doc 62 A5: the visible text of the turn and the fences already handed over


_ENGINE_REFERENCE_RE = re.compile(r'⟦engine:(\d{1,9})/')
# Only an unfinished locator prefix can span events: 8 marker + 9 digits + slash.
_ENGINE_REFERENCE_TAIL = len('⟦engine:') + 9
_ENGINE_SOURCE_RETRY_SECONDS = 0.25


def _engine_source_clock() -> float:
    return time.monotonic()


def _engine_source_signature(root, cache_name: str) -> tuple:
    """Two constant-cost stats invalidate misses; never enumerate caches here."""
    directory = root / '.execution_cache'
    result = []
    for path in (directory, directory / cache_name / '_index.json'):
        try:
            stat = path.stat()
            result.append((stat.st_mtime_ns, stat.st_size))
        except OSError:
            result.append(None)
    return tuple(result)


def _engine_source_lookup_due(state: dict | None, root, cache_name: str, *, final: bool) -> bool:
    if state is None:
        return True
    now = _engine_source_clock()
    signature = _engine_source_signature(root, cache_name)
    if not final and now < state.get('retry_after', 0) and signature == state.get('lookup_signature'):
        return False
    state['retry_after'] = now + _ENGINE_SOURCE_RETRY_SECONDS
    state['lookup_signature'] = signature
    return True


def _stream_engine_references(tally: dict | None, event: Event, root, *, session_id: str = '') -> tuple[set[str], dict | None]:
    """Recognize the accumulated visible reply with constant text storage per stream.

    Final events are snapshots, not deltas. Canonical publications are independent
    messages and must neither complete nor erase an unfinished model prefix.
    """
    text = ''.join(part.text or '' for part in (event.content.parts if event.content else [])
                   if part.thought is not True)
    if not text and not event.is_final_response():
        return set(), None
    state = None
    if tally is not None and event.host_publication is None:
        if tally.get('_engine_source_invocation') != event.invocation_id:
            tally['_engine_source_invocation'] = event.invocation_id
            tally['_engine_source_streams'] = {}
        # Runner assigns one invocation to children too; their reply text must
        # not be spliced onto another author's or parallel branch's prefix.
        stream = (str(root), session_id, event.author, event.branch)
        streams = tally['_engine_source_streams']
        state = streams.setdefault(stream, {'tail': '', 'references': set()})
        if state.get('finished'):
            state = streams[stream] = {'tail': '', 'references': set()}
    if not text:
        if state is not None:
            state['tail'], state['finished'] = '', True
        return set(), None
    references = state['references'] if state is not None else set()
    if len(references) < 2:
        scan = (state['tail'] if state is not None and event.partial else '') + text
        for match in _ENGINE_REFERENCE_RE.finditer(scan):
            references.add(match[1])
            if len(references) == 2:
                break  # Ambiguity is sticky; do not retain an unbounded set.
        if state is not None:
            state['tail'] = scan[-_ENGINE_REFERENCE_TAIL:] if event.partial else ''
    if state is not None and event.is_final_response():
        state['finished'] = True
    return references, state


def _tally_event(tally: dict | None, event) -> None:
    """Fold one event into the turn timeline: consecutive chunks of one kind merge into a phase
    {kind: thought|text|tool, start, end, chars, label}; the final event that replays streamed text is not counted twice."""
    if tally is None:
        return
    try:
        ts = float(getattr(event, "timestamp", None) or time.time())
        phases = tally["phases"]
        parts = getattr(getattr(event, "content", None), "parts", None) or []
        stream = (getattr(event, 'invocation_id', None), getattr(event, 'author', None),
                  getattr(event, 'branch', None), getattr(event, 'host_publication', None) is not None)
        streams = tally.setdefault('_host_text_streams', {})
        host_stream = stream
        activity = getattr(event, "activity", None)
        # Legacy activity-only publishers may omit all reply identity. Preserve
        # their single-stream behavior, but never guess between known branches.
        if activity is not None and not parts and not any(stream) and len(streams) == 1:
            host_stream = next(iter(streams))

        def _host_text() -> dict:
            return streams.setdefault(host_stream, {"visible": "", "written": set()})

        def _pending() -> None:
            tally.setdefault('_host_text_pending', {})[host_stream] = None

        def _text_boundary(tool_name) -> None:
            if tool_name != "node_commit":
                return
            state = _host_text()
            offset = len(state["visible"])
            if offset and state.get('_last_text_boundary') != offset:
                state['_last_text_boundary'] = offset
                state.setdefault("text_boundaries", []).append(offset)
                # Retain the aggregate timeline diagnostic; capture uses only
                # the owning stream's local offsets below.
                tally.setdefault("text_boundaries", []).append(len(tally["visible"]))
                _pending()

        def _phase(kind: str, chars: int = 0, label: str | None = None) -> None:
            last = phases[-1] if phases else None
            if last and last["kind"] == kind and last.get("label") == label:
                last["end"] = ts
                last["chars"] += chars
            else:
                phases.append({"kind": kind, "start": ts, "end": ts, "chars": chars, "label": label})

        if activity is not None:
            if activity.kind == "tool":
                if activity.update_type == "tool_call":
                    tally["tool_calls"] += 1
                    _text_boundary(getattr(activity, "label", None))
                _phase("tool", label=getattr(activity, "label", None))
            elif activity.kind == "reasoning":
                _phase("thought")
        if not parts:
            return
        partial = bool(getattr(event, "partial", False))
        # A final snapshot can replay text while carrying a new FunctionCall.
        # Replay suppression belongs to text in one reply, never the event or
        # the whole turn (which may contain several model replies/branches).
        partial_streams = tally.setdefault('_partial_text_streams', {})
        replay_chars = {False: 0, True: 0}
        if not partial and stream in partial_streams:
            for thought, chunks in partial_streams[stream].items():
                streamed = ''.join(chunks)
                final_text = ''.join(part.text for part in parts
                    if isinstance(getattr(part, 'text', None), str)
                    and (getattr(part, 'thought', None) is True) == thought)
                if final_text.startswith(streamed):
                    replay_chars[thought] = len(streamed)
                elif streamed.startswith(final_text):
                    replay_chars[thought] = len(final_text)
        for part in parts:
            call = getattr(part, "function_call", None)
            if call:
                _text_boundary(call.get("name") if isinstance(call, dict) else getattr(call, "name", None))
            text = getattr(part, "text", None)
            if not isinstance(text, str) or not text:
                continue
            thought = getattr(part, 'thought', None) is True
            if partial:
                partial_streams.setdefault(stream, {False: [], True: []})[thought].append(text)
            else:
                skip = min(len(text), replay_chars[thought])
                replay_chars[thought] -= skip
                text = text[skip:]
                if not text:
                    continue
            if thought:
                tally["thought_chars"] += len(text)
                _phase("thought", len(text))
            else:
                tally["text_chars"] += len(text)
                tally["visible"] += text   # doc 62 A5
                _host_text()["visible"] += text
                _pending()
                _phase("text", len(text))
        if not partial:
            partial_streams.pop(stream, None)
        tally['saw_partial'] = bool(partial_streams)
    except Exception:  # noqa: BLE001 - accounting never breaks a run
        pass


def _flush_turn_tally(agent_name: str, session_id: str, tally: dict | None) -> None:
    """End of turn: hand the timeline to the engine hooks (written into the session's engine cache); never raises."""
    if not tally:
        return
    tally["ended_at"] = time.time()
    tally.pop("saw_partial", None)
    tally.pop("visible", None)   # doc 62 A5: not persisted
    tally.pop("reports_written", None)
    tally.pop("text_boundaries", None)
    tally.pop('_last_text_boundary', None)
    tally.pop('_partial_text_streams', None)
    tally.pop("_text_fence_scanner", None)
    tally.pop("_text_fence_written", None)
    tally.pop('_host_text_streams', None)
    tally.pop('_host_text_pending', None)
    tally.pop('_engine_source_key', None)
    tally.pop('_engine_source', None)
    tally.pop('_engine_source_invocation', None)
    tally.pop('_engine_source_streams', None)
    try:
        from ..engine_hooks import record_turn_timeline

        record_turn_timeline(agent_name, session_id, tally)
    except Exception:  # noqa: BLE001
        pass


# doc 62 A5: a Report the model streams as visible text — a `:::report <node>` line, the Report, a `:::` line
# the closer is a line that starts with ::: — the model may glue the next text to it (production cache/28: `:::⟦engine:…⟧`)
# … and the opener may follow other text on its line (cache/28: `⟧:::report Router.cache-setup`), so it is not line-anchored
# alpha.44 (04 series doc 84): the same fence carries every text the model writes for the human — `:::message` (Node Message),
# `:::report` (Report), `:::explain` (Explain), `:::answer` (Router.report's business lead); engine_hooks.HOST_FENCES lists them
_FENCE_KINDS = FENCE_KINDS


def _capture_streamed_reports(agent_name: str, session_id: str, tally: dict | None) -> None:
    """Hand every complete text fence of the turn to the engine once (the closing `:::` arrives before the model's
    node_commit call starts, so the file is there when the engine looks); never raises."""
    if not tally:
        return
    try:
        from ..engine_hooks import write_host_text

        tally.pop("text_boundaries", None)
        streams = tally.get('_host_text_streams', {})
        # Only changed streams are fed: sibling events do not repeatedly scan
        # an idle stream's unfinished marker or grow its handoff body.
        for stream in tally.pop('_host_text_pending', {}):
            state = streams[stream]
            text = state["visible"]
            scanner = state.get('scanner')
            if scanner is None:
                scanner = state['scanner'] = TextFenceScanner()
            written = state['written']

            def capture(fences, *, text=text, written=written):
                for fence in fences:
                    key = f"{fence.kind}:{fence.node}#{fence.start}"
                    if key not in written:
                        written.add(key)
                        tally['reports_written'].append(key)
                        write_host_text(agent_name, session_id, fence.kind, fence.node,
                            text[fence.body_start:fence.body_end].strip("\n") + "\n")

            # Commit offsets may precede text carried by the same tool event.
            for offset in state.pop("text_boundaries", []):
                capture(scanner.feed(text, offset))
                opener = scanner.last_opener
                if opener is None or opener.kind != 'explain':
                    continue
                key = f"explain:{opener.node}#{opener.start}"
                if key in written or scanner.last_marker - 1 >= opener.body_start:
                    continue
                body = text[opener.body_start:offset]
                if not body.strip():
                    continue
                if write_host_text(agent_name, session_id, 'explain', opener.node, body.strip("\n") + "\n") is not None:
                    written.add(key)
                    tally['reports_written'].append(key)
                    tally.setdefault('host_text_recoveries', []).append(dict(kind='explain', node=opener.node,
                        start=opener.start, end=offset, basis='observed_node_commit_boundary'))
            capture(scanner.feed(text))
    except Exception:  # noqa: BLE001 - the stream must not break on the side channel
        pass


def _strip_report_fences(text: str) -> str:
    """Remove complete Host fences from outbound copies; incomplete text stays literal."""
    return strip_text_fences(text) if text and ':::' in text else text


def _expand_engine_refs(text: str, *, engine_root, session_key, engine_source, legacy_users=None) -> str:
    """Expand outbound copies only with explicit Host scope and proven source."""
    if not text or "⟦engine:" not in text:
        return text
    try:
        from ..engine_hooks import expand_engine_refs_scoped

        return expand_engine_refs_scoped(text, engine_root, session_key=session_key,
            engine_source=engine_source, legacy_users=legacy_users)
    except Exception:  # noqa: BLE001 - delivery must never fail on expansion
        return text

if TYPE_CHECKING:
    from ..artifacts.base_artifact_service import BaseArtifactService
    from ..bus.event_bus import EventBus
    from ..commands.executor import CommandExecutor
    from ..history.base_history_service import BaseChatHistoryService
    from ..sessions.session import Session

logger = logging.getLogger(__name__)

# doc 18 H1: the agent ended its turn (no ACP error) while the Execute Engine run is still RUNNING with no gate.
# Seen four times in one run (cache/15): the main agent stopped on a full context and nothing re-entered.
MID_RUN_TURN_END_ERROR_CODE = "TURN_ENDED_MID_RUN"
_MID_RUN_TURN_END_MESSAGE = "agent ended its turn while the Execute Engine run is still RUNNING"

_CHECKPOINT_RECOVERY_ERROR_CODES = frozenset(
    {
        MID_RUN_TURN_END_ERROR_CODE,
        "ACP_CRASH",
        "ACP_OUTCOME_UNKNOWN",
        "ACP_PARTIAL_RESPONSE",
        "ACP_PROMPT_INTERRUPTED",
        "ACP_PROMPT_TIMEOUT",
        "ACP_PROTOCOL_ERROR",
        "ACP_STREAM_TIMEOUT",
    }
)


async def _request_recovery(
    agent: BaseAgent,
    request: RecoveryRequest,
) -> RecoveryDecision | None:
    """Invoke an Agent-owned recovery policy and fail closed on bad results."""
    callback = agent.recovery_callback
    if callback is None:
        return None
    try:
        result = callback(request)
        if inspect.isawaitable(result):
            result = await result
    except Exception as exc:
        logger.error(
            "Agent recovery callback failed: %s",
            public_exception_summary(exc),
        )
        return None
    if not isinstance(result, RecoveryDecision):
        logger.error(
            "Agent recovery callback returned %s instead of RecoveryDecision",
            type(result).__name__,
        )
        return None
    return result


_UNSCOPED_ROTATION_APP = object()


async def _rotate_provider_session(
    agent: BaseAgent,
    *,
    user_id: str,
    session_id: str,
    app_name: object = _UNSCOPED_ROTATION_APP,
    lifecycle_id: str = "",
) -> bool:
    """doc 18 H1: forget the stored provider session of this conversation so the resume prompt opens a fresh
    CLI session (empty context). No-op for non-ACP models or when no provider session store is configured."""
    model = getattr(agent, "model", "") or ""
    try:
        from ..models.acp_llm import ACPLlm
    except Exception:  # pragma: no cover - import guard
        return False
    try:
        scope = {} if app_name is _UNSCOPED_ROTATION_APP else {"app_name": app_name}
        return await ACPLlm.rotate_provider_session(
            agent_name=agent.name,
            user_id=user_id,
            soulbot_session_id=session_id,
            model=model,
            lifecycle_id=lifecycle_id,
            **scope,
        )
    except Exception as exc:
        logger.warning(
            "Provider session rotation failed: %s",
            public_exception_summary(exc),
        )
        return False


async def _cancel_recovery_wait(
    agent: BaseAgent,
    *,
    session_id: str,
    invocation_id: str,
    error_code: str,
    error_message: str,
    error_details: dict,
    recovery_token: str,
    reason: str,
) -> None:
    await _request_recovery(
        agent,
        RecoveryRequest(
            phase="cancel",
            session_id=session_id,
            invocation_id=invocation_id,
            error_code=error_code,
            error_message=error_message,
            error_details=error_details,
            recovery_token=recovery_token,
            cancel_reason=reason,
        ),
    )


# --- Shutdown-aware checkpoint recovery ----------------------------------------
# uvicorn captures Ctrl+C and defers it until serve() can exit; without this hook
# a recovery wait can keep the turn alive and fight the user (Axiom 0: user intent
# to stop overrides self-healing). cli.py registers `lambda: server.should_exit`;
# the Runner checks it before each Engine-authorized resume.
_shutdown_check: Callable[[], bool] | None = None


def set_shutdown_check(
    fn: Callable[[], bool] | None,
) -> Callable[[], bool] | None:
    """Replace the process shutdown probe and return the previous probe."""
    global _shutdown_check
    previous = _shutdown_check
    _shutdown_check = fn
    return previous


def _shutdown_requested() -> bool:
    try:
        return bool(_shutdown_check and _shutdown_check())
    except Exception:
        return False


# --- Per-turn OTel span (soft-fail if observability not installed) --------------
try:
    from opentelemetry import trace as _otel_trace

    _otel_tracer = _otel_trace.get_tracer("soulbot.runner")
    from ..observability import semconv as _sc

    _OTEL_AVAILABLE = True
except ImportError:
    _otel_tracer = None
    _sc = None
    _OTEL_AVAILABLE = False


class _NoopSpan:
    def set_attribute(self, *a, **kw): pass
    def set_status(self, *a, **kw): pass
    def add_event(self, *a, **kw): pass
    def record_exception(self, *a, **kw): pass


class _NoopSpanCM:
    def __enter__(self): return _NoopSpan()
    def __exit__(self, *a): return False


class Runner:
    """Runs an agent in the context of a session.

    Usage::

        runner = Runner(
            agent=my_agent,
            app_name="my_app",
            session_service=InMemorySessionService(),
        )

        async for event in runner.run(user_id="u1", session_id="s1", message="Hello"):
            print(event)
    """

    def __init__(
        self,
        *,
        agent: BaseAgent,
        app_name: str,
        session_service: BaseSessionService,
        bus: Optional[EventBus] = None,
        cmd_executor: Optional[CommandExecutor] = None,
        history_service: Optional[BaseChatHistoryService] = None,
        artifact_service: Optional[BaseArtifactService] = None,
        agents_registry: Optional[dict] = None,
        aiqp_host: object | None = None,
    ) -> None:
        """Construct a Runner.

        Args:
            agents_registry: Optional mapping {agent_name: agent_obj} of all
                agents in this SoulBot instance (siblings of ``agent``).
                When provided, each LLM call auto-injects an
                ``[AVAILABLE AGENTS]`` section into the system prompt so the
                model knows which peers it can dispatch to via
                ``message.send``. Populated by ``cli.py`` from the agents
                dict; left None for ad-hoc / test Runners.
        """
        self.agent = agent
        self.app_name = app_name  # semantic: cli_name
        self.agent_name = agent.name  # agent soft-classification key
        self._turn_tallies: dict[tuple[str, str], dict] = {}   # doc 59 C: per-turn timelines by session id
        self.session_service = session_service
        self.bus = bus
        self._cmd_executor = cmd_executor
        self._history_service = history_service
        self._history_app_scoped = False
        if history_service is not None:
            from ..history import HistoryAppScopeUnsupportedError, history_for_app
            try:
                self._history_service = history_for_app(history_service, self.app_name)
                self._history_app_scoped = True
            except HistoryAppScopeUnsupportedError:
                # Preserve custom bare writers, without representing their
                # legacy contract as official multi-App storage isolation.
                logger.warning('Custom History backend uses the legacy unscoped contract')
        self._artifact_service = artifact_service
        self._agents_registry = agents_registry
        self._aiqp_host = aiqp_host

    async def _process_agent_event(
        self,
        *,
        session: "Session",
        event: Event,
        user_id: str,
        session_id: str,
        run_config: RunConfig,
        publication_binding=None,
    ) -> Event:
        """Persist one Runner-owned event and fan out its public final form."""
        from ..engine_hooks import _ENGINE_CONTEXT, _latest_cache_for_display
        from ..engine_paths import engine_source_id
        bound = _ENGINE_CONTEXT.get()
        agent = self._agents_registry.get(self.agent_name) if self._agents_registry is not None else self.agent
        root = bound[1] if bound and bound[0] == self.agent_name else getattr(agent, '_engine_data_root', None)
        event.engine_source = None  # Incoming model/extension metadata is never a Host binding.
        if publication_binding is not None:
            buffer, candidate = publication_binding
            meta = candidate['source']
            if (buffer.session_id != session_id or buffer.invocation_id != event.invocation_id
                    or buffer.agent_name != event.author or buffer.branch != event.branch
                    or root is None or Path(root).resolve() != buffer.engine_root.resolve()
                    or meta.get('publication_origin') != 'inline_engine' or not buffer.validate(candidate)):
                raise ValueError('INLINE_PUBLICATION_BINDING_CHANGED')
            event.engine_source = EngineSource(source_id=meta['source_id'],
                cache_name=meta['cache_name'], trace_id=meta['trace_id'])
        # A pre-entry prefix can precede creation of the new cache. References only
        # constrain the display locator; root/session/trace still come from Host.
        if publication_binding is None and root is not None and (run_config.context.get('origin_channel') or run_config.context.get('channel')) != 'heartbeat' \
                and not event.error_code and not event.internal and not event.synthetic:
            tally = self._turn_tallies.get((user_id, session_id))
            references, state = _stream_engine_references(tally, event, root, session_id=session_id)
            if len(references) == 1:
                reference_cache = next(iter(references))
                if state is not None and state.get('source') is not None:
                    event.engine_source = state['source']
                elif _engine_source_lookup_due(state, root, reference_cache, final=not event.partial):
                    try:
                        cache, index = _latest_cache_for_display(root, session_id)
                    except OSError:
                        cache, index = None, {}  # An unreadable locator never grants a binding.
                    source = engine_source_id(root)
                    if cache is not None and cache.name == reference_cache and source and isinstance(index.get('trace_id'), str) and 0 < len(index['trace_id']) <= 128:
                        event.engine_source = EngineSource(source_id=source, cache_name=cache.name, trace_id=index['trace_id'])
                    if state is not None and event.engine_source is not None:
                        state['source'] = event.engine_source
        if event.host_publication is None:
            _tally_event(self._turn_tallies.get((user_id, session_id)), event)   # doc 59 C
            _capture_streamed_reports(self.agent_name, session_id, self._turn_tallies.get((user_id, session_id)))   # doc 62 A5
        if not event.partial or event.reasoning is not None:
            event = await self.session_service.append_event(session, event)

        is_public_final = (
            not event.internal
            and not event.synthetic
            and event.is_final_response()
        )
        outbound_text = ''
        if is_public_final and (self.bus or self._history_service):
            from ..engine_identity import session_users
            from ..runs.models import SessionKey
            if event.content:
                outbound_text = ' '.join(part.text for part in event.content.parts
                    if part.text and getattr(part, 'thought', None) is not True)
            if ('⟦engine:' in outbound_text and event.engine_source is not None
                    and (session.app_name, session.user_id, session.id) == (self.app_name, user_id, session_id)):
                try:
                    users = await session_users(self.session_service, session.app_name, session_id)
                except Exception:
                    # Unknown legacy ownership cannot grant a body lookup.
                    users = None
                outbound_text = _expand_engine_refs(outbound_text, engine_root=root,
                    session_key=SessionKey(session.app_name, user_id, session_id),
                    engine_source=event.engine_source, legacy_users=users)
        if self.bus and is_public_final:
            from ..bus.events import AGENT_RESPONSE, BusEvent

            text = _strip_report_fences(outbound_text)
            await self._publish_session_notification(session, BusEvent(
                type=AGENT_RESPONSE,
                data={
                    "agent": event.author,
                    "event_id": str(event.id),
                    "text": text,
                    "app_name": session.app_name,
                    "user_id": session.user_id,
                    "session_id": session.id,
                    "session_owner": session.agent_name,
                    "trigger_type": run_config.context.get("type", "user"),
                },
                source="runner",
            ))

        if self._history_service and is_public_final:
            final_text = outbound_text
            if final_text:
                try:
                    from ..l2_splitter import split_l2

                    split = split_l2(final_text)
                    await self.session_service.commit_history_for_session(
                        session,
                        lambda: self._history_service.add_message(
                            user_id, self.agent_name, session_id, "assistant",
                            split.l1, l2_json=split.l2_json,
                        ),
                    )
                except SessionLifecycleChangedError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "History write failed (assistant): %s",
                        public_exception_summary(exc),
                    )
        return event

    async def _publish_session_notification(self, session, event) -> None:
        """Carry the retained lifetime through asynchronous notification delivery."""
        current = await self.session_service.get_session_metadata(session.app_name, session.user_id, session.id)
        if current is None or current.lifecycle_id != session.lifecycle_id:
            raise SessionLifecycleChangedError()
        event.data['lifecycle_id'] = session.lifecycle_id
        await self.bus.publish(event)

    async def _publish_engine_supplements(self, publication, candidates, *, session, user_id, session_id, run_config):
        """No acknowledgement until the consumer resumes after its durable write.

        SessionRunManager appends the yielded event to its journal before asking
        for another. Closing on journal failure/cancellation never reaches ack.
        Direct Runner consumers have the Session-service persistence boundary.
        """
        for candidate in candidates:
            if candidate['status'] != 'READY':
                logger.warning('Canonical supplement unavailable: %s', candidate.get('reason'))
                continue
            if not candidate['blocks']:
                continue  # No independent persisted event, hence no delivery ack.
            if not publication.validate(candidate):
                publication.blocked.add(candidate['key'])
                logger.warning('Canonical supplement proof changed before persistence')
                continue
            try:
                supplement = await self._process_agent_event(session=session,
                    event=publication_event(publication, candidate), user_id=user_id,
                    session_id=session_id, run_config=run_config,
                    publication_binding=(publication, candidate)
                    if candidate['source'].get('publication_origin') == 'inline_engine' else None)
            except SessionLifecycleChangedError:
                # A changed Session is not a recoverable presentation failure.
                # End the old turn without acknowledging or trying more writes.
                raise
            except Exception as exc:
                publication.blocked.add(candidate['key'])
                logger.warning('Canonical supplement not saved: %s', public_exception_summary(exc))
            else:
                yield supplement
                publication.acknowledge(candidate)

    async def post_host_message(self, *, user_id: str, session_id: str, text: str, kind: str = "engine") -> Event | None:
        """alpha.105 (04 series doc 259): append an agent-authored message to a session WITHOUT a model turn (the engine's restart /
        supply question, a host notice). Persisted, published on the bus with trigger_type=kind, written to history - the same three
        effects a model reply has. None when the session does not exist. Callers hold no turn: use only while no run of the session is active."""
        session = await self.session_service.get_session(self.app_name, user_id, session_id)
        if session is None:
            return None
        event = Event(author=self.agent_name, invocation_id=f"host-{kind}-{uuid.uuid4().hex[:12]}",
                      content=Content(role="model", parts=[Part(text=text)]))
        return await self._process_agent_event(session=session, event=event, user_id=user_id, session_id=session_id,
                                               run_config=RunConfig(context={"type": kind, "channel": "web", "user_id": user_id}))

    async def _post_engine_decision(
        self, *, session: "Session", decision: RecoveryDecision, active_agent: BaseAgent, ctx: InvocationContext, rc: RunConfig,
        user_id: str, session_id: str, error_code: str, error_message: str, error_details: dict,
    ) -> Event | None:
        """alpha.105 (04 series doc 259, spec §2.3 b / b2): the visible half of an ask / hold / wait decision. The menu reference
        (ask) or the notice (wait; a hold from a human turn or the hold that expired the wait) is posted as the agent's public final
        reply - the host expands a ⟦engine:…⟧ reference for the bus / history, the Web UI expands it itself; an empty public_text
        posts nothing (a machine-turn hold). On ask the engine is then told the question was delivered (phase "delivered", spec
        §1.8) so gate.delivered_at is stamped. Returns the posted event, or None when nothing was posted."""
        if not decision.public_text:
            return None
        posted = await self._process_agent_event(
            session=session,
            event=Event(author=active_agent.name, invocation_id=ctx.invocation_id,
                        content=Content(role="model", parts=[Part(text=decision.public_text)])),
            user_id=user_id, session_id=session_id, run_config=rc,
        )
        if decision.action == "ask" and decision.question_id:
            await _request_recovery(active_agent, RecoveryRequest(
                phase="delivered", session_id=session_id, invocation_id=ctx.invocation_id, error_code=error_code,
                error_message=error_message, error_details={**error_details, "question_id": decision.question_id}))
        return posted

    async def _interrupted_checkpoint_marker(self,*,session,active_agent,ctx,rc,user_id,session_id):
        from ..engine_hooks import interrupted_engine_outcome
        from ..events.event_actions import EventActions
        from ..runs.models import ENGINE_FUNCTIONAL_OUTCOME_STATE_KEY
        try:
            since=(self._turn_tallies.get((user_id, session_id)) or {}).get('started_at',time.time())
            snapshot=interrupted_engine_outcome(active_agent.name,session_id,since)
        except (OSError,ValueError,TypeError,KeyError):
            return None
        if not snapshot:
            return None
        return await self._process_agent_event(session=session,event=Event(author=active_agent.name,invocation_id=ctx.invocation_id,
            internal=True,actions=EventActions(state_delta={ENGINE_FUNCTIONAL_OUTCOME_STATE_KEY:snapshot})),
            user_id=user_id,session_id=session_id,run_config=rc)

    async def run(
        self,
        *,
        user_id: str,
        session_id: str,
        message: str,
        run_config: Optional[RunConfig] = None,
    ) -> AsyncGenerator[Event, None]:
        """Run one turn under the session's mutation lock."""
        from ..integrations.aiqp import activate_turn, bind_runner_turn

        turn = await bind_runner_turn(
            self._aiqp_host, app_name=self.app_name, user_id=user_id,
            session_id=session_id, message=message,
        )
        with activate_turn(turn):
            async with aclosing(self._run_with_protocol_turn(
                user_id=user_id, session_id=session_id, message=message,
                run_config=run_config,
            )) as protocol_run:
                async for event in protocol_run:
                    yield event

    async def _run_with_protocol_turn(
        self, *, user_id, session_id, message, run_config,
    ) -> AsyncGenerator[Event, None]:
        async with self.session_service.session_run_lock(
            self.app_name,
            user_id,
            session_id,
        ):
            locked_run = self._run_locked(
                user_id=user_id,
                session_id=session_id,
                message=message,
                run_config=run_config,
            )
            try:
                async for event in locked_run:
                    yield event
            finally:
                # ``async for`` does not close its iterator when this outer
                # async generator is abandoned. Close it explicitly so OTel
                # context/span cleanup runs in the originating task context.
                await locked_run.aclose()

    async def _run_locked(
        self,
        *,
        user_id: str,
        session_id: str,
        message: str,
        run_config: Optional[RunConfig] = None,
    ) -> AsyncGenerator[Event, None]:
        """Run the agent with a user message and yield events.

        Steps:
        1. Get or create the session.
        2. Append the user message as an event.
        3. Record user message to history.
        4. Create an InvocationContext.
        5. Execute the agent and yield events (appending each to the session).
        6. Record assistant response to history.
        """
        # Copy caller-owned configuration before injecting runtime context. A
        # RunConfig may be reused for multiple turns and must not retain this
        # Runner's mutable Agent registry.
        rc = (
            run_config.model_copy(update={"context": dict(run_config.context)})
            if run_config is not None
            else RunConfig()
        )
        if run_config is not None:
            run_config._human_reply_scope = None
            run_config._engine_reentry_source = None
        if self._agents_registry:
            rc.context.setdefault("agents_registry", self._agents_registry)

        # Resolve the Agent once per turn from the shared runtime registry.
        # Hot reload therefore affects new turns while an in-flight turn keeps
        # a stable instance. A deleted Agent is rejected before Session writes.
        active_agent = self.agent
        if self._agents_registry is not None:
            active_agent = self._agents_registry.get(self.agent_name)
            if active_agent is None:
                yield Event(
                    author="system",
                    content=Content(
                        role="model",
                        parts=[Part(text=f"Agent '{self.agent_name}' is unavailable.")],
                    ),
                    error_code="AGENT_UNAVAILABLE",
                    error_message="Agent is no longer registered",
                )
                return

        # Reject oversized input before creating or reclassifying a Session.
        max_msg_len = rc.max_message_length
        if max_msg_len is not None and len(message) > max_msg_len:
            yield Event(
                author="system",
                content=Content(
                    role="model",
                    parts=[Part(text=(
                        f"消息长度 {len(message)} 字符超过建议上限 {max_msg_len}。\n"
                        "建议：将内容保存为文件，然后告诉我文件路径，我会读取后回复。"
                    ))],
                ),
            )
            return

        # 1. Get or create session
        # A SoulBot session is a conversation under (app, user, session), and
        # may continue through another agent. Provider/CLI sessions are scoped
        # separately by ACPLlm and must not change this application contract.
        session = await self.session_service.get_session(
            self.app_name, user_id, session_id
        )
        if session is None:
            # Auto-generate title from first message
            title = message[:30].strip()
            if len(message) > 30:
                title += "..."
            session = await self.session_service.create_session(
                self.app_name, user_id, agent_name=self.agent_name,
                session_id=session_id, title=title,
            )
        else:
            # Update last_agent if changed (agent soft classification)
            if session.last_agent != self.agent_name:
                await self.session_service.update_last_agent_for_session(session, self.agent_name)
                session.last_agent = self.agent_name

        # 2. Create one invocation context before its first event so the user
        # message and every generated event share a stable invocation ID.
        ctx = InvocationContext(
            session=session,
            agent=active_agent,
            session_service=self.session_service,
            artifact_service=self._artifact_service,
            run_config=rc,
            bus=self.bus,
            cmd_executor=self._cmd_executor,
        )
        reentry_source = rc._engine_reentry_source
        probe_turn = reentry_source is not None and reentry_source == rc.context.get("type")
        user_event = Event(
            author="user",
            invocation_id=ctx.invocation_id,
            synthetic=probe_turn,
            input_origin=rc._input_origin if not probe_turn else None,
            content=Content(role="user", parts=[Part(text=message)]),
        )
        if rc._human_reply_scope is not None:
            ctx._human_reply_input = (ctx.invocation_id, user_event.id)
        if probe_turn and reentry_source is not None:
            ctx._engine_reentry_input = (ctx.invocation_id, user_event.id, active_agent.name, reentry_source)
        await self.session_service.append_event(session, user_event)

        # Publish session event
        if self.bus:
            from ..bus.events import BusEvent, SESSION_UPDATED

            await self._publish_session_notification(session, BusEvent(
                type=SESSION_UPDATED,
                data={
                    "app_name": session.app_name,
                    "user_id": session.user_id,
                    "session_id": session.id,
                    "session_owner": session.agent_name,
                },
                source="runner",
            ))

        # 3. Record user message to chat history (alpha.105: never for a probe / H3 re-entry prompt - it is not the human's)
        if self._history_service and not probe_turn:
            try:
                await self.session_service.commit_history_for_session(
                    session,
                    lambda: self._history_service.add_message(
                        user_id, self.agent_name, session_id, "user", message,
                    ),
                )
            except SessionLifecycleChangedError:
                raise
            except Exception as exc:
                logger.warning(
                    "History write failed (user): %s",
                    public_exception_summary(exc),
                )

        # Per-turn span — wraps the whole agent.run_async loop so
        # invoke_agent / pipeline.node subprocess spans inherit this trace_id
        # (the Web UI /observability/traces groups by trace_id, giving a
        # per-turn tree instead of a sprawling bootstrap trace).
        # Manual span management (vs `with`) avoids re-indenting the
        # existing async-for loop body and keeps diff minimal.
        _turn_index = sum(
            1
            for event in session.events
            if event.author == "user"
            and not event.internal
            and not event.synthetic
        )
        _conversation_ref = opaque_runtime_ref(session.id)
        _turn_id = f"{_conversation_ref}.turn.{_turn_index}"
        _turn_span = None
        _turn_ctx_token = None
        if _OTEL_AVAILABLE:
            from opentelemetry import context as _otel_context

            _turn_span = _otel_tracer.start_span(
                f"turn {_turn_index}",
                attributes={
                    _sc.SOULBOT_TURN_ID: _turn_id,
                    _sc.SOULBOT_TURN_INDEX: _turn_index,
                    _sc.GEN_AI_CONVERSATION_ID: _conversation_ref,
                    _sc.GEN_AI_AGENT_NAME: self.agent_name,
                },
            )
            _turn_ctx_token = _otel_context.attach(
                _otel_trace.set_span_in_context(_turn_span),
            )

        self._turn_tallies[(user_id, session_id)] = _new_turn_tally(_turn_index)   # doc 59 C
        engine_binding = ExitStack()
        publication_binding = AsyncExitStack()
        try:
            from ..engine_hooks import engine_scope
            from ..engine_identity import owner_scope, session_users
            owners = await session_users(self.session_service, session.app_name, session_id)
            engine_binding.enter_context(owner_scope(user_id, session_id, owners, session.app_name))
            engine_binding.enter_context(engine_scope(active_agent))
            recovery_runs = 0
            active_recovery_token: str | None = None
            active_recovery_error_code = ""
            active_recovery_error_message = ""
            active_recovery_error_details: dict = {}

            async def persist_recovery_progress(
                state: Literal["scheduled", "running"],
                *,
                attempt: int,
                max_attempts: int,
                delay_seconds: float = 0.0,
                error_code: str = "",
            ) -> Event:
                progress_event = Event(
                    author="system",
                    invocation_id=ctx.invocation_id,
                    internal=True,
                    recovery=RecoveryProgress(
                        state=state,
                        attempt=attempt,
                        max_attempts=max_attempts,
                        delay_seconds=delay_seconds,
                        error_code=error_code,
                    ),
                )
                return await self._process_agent_event(
                    session=session,
                    event=progress_event,
                    user_id=user_id,
                    session_id=session_id,
                    run_config=rc,
                )

            # A recovery retry is still this invocation. Preserve its entry
            # baseline and delivery identities; only stream anchors reset below.
            publication = await publication_binding.enter_async_context(during_turn(
                self.agent_name, session_id, ctx.invocation_id, events=session.events, branch=ctx.branch))
            while True:
                interrupted_event: Event | None = None
                run_has_final_response = False
                run_has_terminal_error = False
                # Execute the Agent and preserve every public ACP chunk. Only a
                # structured interruption owned by an Agent recovery callback is
                # withheld while the callback decides whether to resume.
                if publication is not None:
                    publication.begin_attempt()
                async with aclosing(active_agent.run_async(ctx)) as agent_run:
                    async for event in agent_run:
                        event.invocation_id = ctx.invocation_id
                        if publication is not None:
                            # Empty post-final callback events must not consume a
                            # late return with an anchor for a nonexistent reply.
                            has_visible_body = any(p.text and p.thought is not True
                                for p in getattr(event.content, 'parts', ()) or ())
                            complete_reply = event.is_final_response()
                            public_text = ''.join(p.text or '' for p in getattr(event.content, 'parts', ()) or ()
                                                  if p.thought is not True) if complete_reply else ''
                            returns = publication.prepare(public_text, complete_reply=complete_reply,
                                public_parts=getattr(event.content, 'parts', ()) or ()) \
                                if has_visible_body or publication.last_final is None else []
                            async with aclosing(self._publish_engine_supplements(publication, returns,
                                    session=session, user_id=user_id, session_id=session_id, run_config=rc)) as delivery:
                                async for supplement in delivery:
                                    yield supplement
                        is_recovery_candidate = (
                            not event.internal
                            and active_agent.recovery_callback is not None
                            and event.error_code in _CHECKPOINT_RECOVERY_ERROR_CODES
                        )
                        if is_recovery_candidate:
                            interrupted_event = event
                            audit_updates = {"internal": True}
                            if event.error_code == "ACP_CRASH":
                                audit_updates.update(
                                    error_message="ACP subprocess crashed",
                                    error_details={},
                                )
                            interruption_audit = event.model_copy(
                                update=audit_updates,
                                deep=True,
                            )
                            await self._process_agent_event(
                                session=session,
                                event=interruption_audit,
                                user_id=user_id,
                                session_id=session_id,
                                run_config=rc,
                            )
                            continue

                        event = await self._process_agent_event(
                            session=session,
                            event=event,
                            user_id=user_id,
                            session_id=session_id,
                            run_config=rc,
                        )
                        inline_candidates = []
                        if publication is not None:
                            inline_candidates = publication.prepare_inline(event)
                            publication.observe(event)
                        if event.error_code:
                            run_has_terminal_error = True
                        elif event.is_final_response():
                            run_has_final_response = True
                        if not event.internal and not event.synthetic:
                            yield event
                        # Preserve and journal the unchanged canonical response
                        # before trying an independent presentation supplement.
                        if publication is not None:
                            async with aclosing(self._publish_engine_supplements(publication, inline_candidates,
                                    session=session, user_id=user_id, session_id=session_id, run_config=rc)) as delivery:
                                async for supplement in delivery:
                                    yield supplement

                    # A verified dispatch return may arrive during after-agent
                    # callbacks, after the final model event was already read.
                    if publication is not None:
                        async with aclosing(self._publish_engine_supplements(publication, publication.prepare(terminal=True),
                                session=session, user_id=user_id, session_id=session_id, run_config=rc)) as delivery:
                            async for supplement in delivery:
                                yield supplement

                origin_type = (
                    ctx.soulrun_origin_type
                    if active_agent._engine_data_root is not None
                    else rc.context.get("type")
                )
                host_turn = {"type": str(origin_type or "user"), "invocation_id": ctx.invocation_id}

                if interrupted_event is None:
                    if recovery_runs:
                        completion = None
                        recovered_cleanly = (
                            run_has_final_response and not run_has_terminal_error
                        )
                        if active_recovery_token and recovered_cleanly:
                            completion = await _request_recovery(
                                active_agent,
                                RecoveryRequest(
                                    phase="complete",
                                    session_id=session_id,
                                    invocation_id=ctx.invocation_id,
                                    error_code=active_recovery_error_code,
                                    error_message=active_recovery_error_message,
                                    error_details=active_recovery_error_details,
                                    recovery_token=active_recovery_token,
                                ),
                            )
                        if not recovered_cleanly and active_recovery_token:
                            await _cancel_recovery_wait(
                                active_agent,
                                session_id=session_id,
                                invocation_id=ctx.invocation_id,
                                error_code=active_recovery_error_code,
                                error_message=active_recovery_error_message,
                                error_details=active_recovery_error_details,
                                recovery_token=active_recovery_token,
                                reason=(
                                    "recovery_run_failed"
                                    if run_has_terminal_error
                                    else "recovery_run_ended_without_final"
                                ),
                            )
                            logger.warning(
                                "ACP recovery run ended without a successful final response"
                            )
                        elif completion is None or completion.action != "completed":
                            if active_recovery_token:
                                await _cancel_recovery_wait(
                                    active_agent,
                                    session_id=session_id,
                                    invocation_id=ctx.invocation_id,
                                    error_code=active_recovery_error_code,
                                    error_message=active_recovery_error_message,
                                    error_details=active_recovery_error_details,
                                    recovery_token=active_recovery_token,
                                    reason="recovery_completion_rejected",
                                )
                            logger.warning(
                                "ACP pipeline recovered but Engine recovery state "
                                "could not be resolved: %s",
                                completion.reason if completion is not None else "no_decision",
                            )
                        else:
                            if _turn_span is not None:
                                _turn_span.add_event(
                                    "soulbot.recovery.resolved",
                                    {"recovery.attempts": recovery_runs},
                                )
                            logger.info(
                                "ACP pipeline recovered after %d Engine-native resume run(s)",
                                recovery_runs,
                            )
                    # doc 18 H1: a clean turn end is only clean when the Engine agrees. Ask the
                    # recovery policy with TURN_ENDED_MID_RUN; the Engine answers stop when the run
                    # is terminal, waiting for a human or absent, and resume when it is still RUNNING.
                    mid_run_decision = None
                    if (
                        not run_has_terminal_error
                        and active_agent.recovery_callback is not None
                    ):
                        mid_run_decision = await _request_recovery(
                            active_agent,
                            RecoveryRequest(
                                phase="plan",
                                session_id=session_id,
                                invocation_id=ctx.invocation_id,
                                error_code=MID_RUN_TURN_END_ERROR_CODE,
                                error_message=_MID_RUN_TURN_END_MESSAGE,
                                error_details={
                                    "recovery_action": "engine_native_resume",
                                    "fresh_provider_session": True,
                                    "host_turn": host_turn,
                                },
                            ),
                        )
                        if mid_run_decision is not None and mid_run_decision.action == "resume":
                            interrupted_event = await self._process_agent_event(
                                session=session,
                                event=Event(
                                    author=active_agent.name,
                                    invocation_id=ctx.invocation_id,
                                    internal=True,
                                    error_code=MID_RUN_TURN_END_ERROR_CODE,
                                    error_message=_MID_RUN_TURN_END_MESSAGE,
                                    error_details={
                                        "recovery_action": "engine_native_resume",
                                        "fresh_provider_session": True,
                                    },
                                ),
                                user_id=user_id,
                                session_id=session_id,
                                run_config=rc,
                            )
                        elif mid_run_decision is not None and mid_run_decision.action in ("ask", "hold", "wait"):
                            # alpha.105 (spec §2.3 b2): a fourth TURN_ENDED_MID_RUN at one mark opened a question / a wait - post it
                            # exactly as the interruption branch does; the turn already ended cleanly, so no terminal error event is written
                            posted = await self._post_engine_decision(
                                session=session, decision=mid_run_decision, active_agent=active_agent, ctx=ctx, rc=rc,
                                user_id=user_id, session_id=session_id, error_code=MID_RUN_TURN_END_ERROR_CODE,
                                error_message=_MID_RUN_TURN_END_MESSAGE,
                                error_details={"recovery_action": "engine_native_resume", "fresh_provider_session": True,
                                               "host_turn": host_turn},
                            )
                            if posted is not None:
                                yield posted
                            mid_run_decision = None
                        else:
                            mid_run_decision = None
                    if mid_run_decision is None:
                        break
                else:
                    mid_run_decision = None

                error_code = interrupted_event.error_code or "ACP_ERROR"
                error_message = interrupted_event.error_message or "ACP execution interrupted"
                error_details = dict(interrupted_event.error_details or {})
                error_details['provider_error_message'] = error_message
                error_details["host_turn"] = host_turn
                if error_code == "ACP_CRASH" and not (interrupted_event.error_details or {}):   # alpha.105 (spec §2.9 [D]): a dead CLI is a supply interruption too; the engine's supply record names the kind (labelled here, not on the ACP_CRASH event, which stays private and empty)
                    error_details.update({"supply_interruption": True, "supply_kind": "cli_death"})
                plan_request = RecoveryRequest(
                    phase="plan",
                    session_id=session_id,
                    invocation_id=ctx.invocation_id,
                    error_code=error_code,
                    error_message=error_message,
                    error_details=error_details,
                )
                decision = (
                    mid_run_decision
                    if mid_run_decision is not None
                    else await _request_recovery(active_agent, plan_request)
                )

                if decision is not None and decision.action == "completed":
                    logger.info("Engine recovery skipped: persisted response already completed")
                    if _turn_span is not None:
                        _turn_span.add_event(
                            "soulbot.recovery.stopped",
                            {"recovery.reason": decision.reason, "recovery.attempt": 0},
                        )
                    break

                if decision is not None and decision.action in ("ask", "hold", "wait"):   # alpha.105 (04 series doc 259): the engine asks (mode false), waits (mode true) or holds; the runner never retries by itself - the waiter does
                    posted = await self._post_engine_decision(
                        session=session, decision=decision, active_agent=active_agent, ctx=ctx, rc=rc,
                        user_id=user_id, session_id=session_id, error_code=error_code, error_message=error_message, error_details=error_details,
                    )
                    if posted is not None:
                        yield posted
                    terminal_event = Event(
                        author=interrupted_event.author, invocation_id=ctx.invocation_id,
                        error_code=(decision.reason if decision.action=='ask' and decision.reason in ('ENGINE_FAULT_PAUSED','ENGINE_NO_PROGRESS') else "SUPPLY_INTERRUPTED" if decision.action == "ask" else "SUPPLY_WAITING"),
                        error_message=None,
                        error_details={**error_details, "recovery_reason": decision.reason, "recovery_attempt": decision.attempt,
                                       "recovery_max_attempts": decision.max_attempts, "failure_point_id": decision.failure_point_id,
                                       "question_id": decision.question_id, "next_probe_seconds": decision.next_probe_seconds,
                                       "supply": dict(decision.supply or {})},
                        crash_zero_progress=interrupted_event.crash_zero_progress,
                    )
                    terminal_event = await self._process_agent_event(session=session, event=terminal_event, user_id=user_id, session_id=session_id, run_config=rc)
                    if _turn_span is not None:
                        _turn_span.add_event("soulbot.recovery.stopped", {"recovery.reason": decision.reason, "recovery.attempt": decision.attempt})
                    yield terminal_event
                    marker=await self._interrupted_checkpoint_marker(session=session,active_agent=active_agent,ctx=ctx,rc=rc,user_id=user_id,session_id=session_id)
                    if marker:
                        yield marker
                    break

                if decision is None or decision.action != "resume":
                    details = dict(error_details)
                    if decision is not None:
                        details.update(
                            recovery_reason=decision.reason,
                            recovery_attempt=decision.attempt,
                            recovery_max_attempts=decision.max_attempts,
                            failure_point_id=decision.failure_point_id,
                        )
                    exhausted = bool(
                        decision and decision.reason == "recovery_attempts_exhausted"
                    )
                    if _turn_span is not None:
                        _turn_span.add_event(
                            "soulbot.recovery.stopped",
                            {
                                "recovery.reason": (
                                    decision.reason if decision is not None else "no_decision"
                                ),
                                "recovery.attempt": (
                                    decision.attempt if decision is not None else 0
                                ),
                            },
                        )
                    terminal_event = Event(
                        author=interrupted_event.author,
                        invocation_id=ctx.invocation_id,
                        error_code=("ACP_RECOVERY_EXHAUSTED" if exhausted else error_code),
                        error_message=(
                            "Execute Engine recovery attempts exhausted"
                            if exhausted
                            else error_message
                        ),
                        error_details=details,
                        crash_zero_progress=interrupted_event.crash_zero_progress,
                    )
                    terminal_event = await self._process_agent_event(
                        session=session,
                        event=terminal_event,
                        user_id=user_id,
                        session_id=session_id,
                        run_config=rc,
                    )
                    yield terminal_event
                    marker=await self._interrupted_checkpoint_marker(session=session,active_agent=active_agent,ctx=ctx,rc=rc,user_id=user_id,session_id=session_id)
                    if marker:
                        yield marker
                    break

                token = decision.recovery_token
                if not token:
                    logger.error("Engine scheduled recovery without a recovery token")
                    terminal_event = Event(
                        author=interrupted_event.author,
                        invocation_id=ctx.invocation_id,
                        error_code=error_code,
                        error_message=error_message,
                        error_details={
                            **error_details,
                            "recovery_reason": "recovery_token_missing",
                        },
                        crash_zero_progress=interrupted_event.crash_zero_progress,
                    )
                    terminal_event = await self._process_agent_event(
                        session=session,
                        event=terminal_event,
                        user_id=user_id,
                        session_id=session_id,
                        run_config=rc,
                    )
                    yield terminal_event
                    break

                if _shutdown_requested():
                    await _cancel_recovery_wait(
                        active_agent,
                        session_id=session_id,
                        invocation_id=ctx.invocation_id,
                        error_code=error_code,
                        error_message=error_message,
                        error_details=error_details,
                        recovery_token=token,
                        reason="shutdown_requested",
                    )
                    logger.info("Shutdown requested before Engine recovery backoff")
                    break
                if ctx.llm_call_count >= rc.max_llm_calls:
                    await _cancel_recovery_wait(
                        active_agent,
                        session_id=session_id,
                        invocation_id=ctx.invocation_id,
                        error_code=error_code,
                        error_message=error_message,
                        error_details=error_details,
                        recovery_token=token,
                        reason="llm_call_limit",
                    )
                    terminal_event = Event(
                        author="system",
                        invocation_id=ctx.invocation_id,
                        error_code="LLM_CALL_LIMIT",
                        error_message="Invocation LLM call limit reached during recovery",
                        error_details={"max_llm_calls": rc.max_llm_calls},
                    )
                    terminal_event = await self._process_agent_event(
                        session=session,
                        event=terminal_event,
                        user_id=user_id,
                        session_id=session_id,
                        run_config=rc,
                    )
                    yield terminal_event
                    break

                logger.warning(
                    "ACP interruption; Engine recovery point=%s attempt=%d/%d backoff=%.0fs",
                    decision.failure_point_id or "unknown",
                    decision.attempt,
                    decision.max_attempts,
                    decision.delay_seconds,
                )
                yield await persist_recovery_progress(
                    "scheduled",
                    attempt=decision.attempt,
                    max_attempts=decision.max_attempts,
                    delay_seconds=decision.delay_seconds,
                    error_code=error_code,
                )
                if _turn_span is not None:
                    _turn_span.add_event(
                        "soulbot.recovery.scheduled",
                        {
                            "recovery.failure_point_id": (
                                decision.failure_point_id or "unknown"
                            ),
                            "recovery.attempt": decision.attempt,
                            "recovery.max_attempts": decision.max_attempts,
                            "recovery.backoff_seconds": decision.delay_seconds,
                        },
                    )
                try:
                    await asyncio.sleep(decision.delay_seconds)
                except BaseException:
                    try:
                        await asyncio.shield(
                            _cancel_recovery_wait(
                                active_agent,
                                session_id=session_id,
                                invocation_id=ctx.invocation_id,
                                error_code=error_code,
                                error_message=error_message,
                                error_details=error_details,
                                recovery_token=token,
                                reason="wait_cancelled",
                            )
                        )
                    except BaseException:
                        logger.warning("Could not persist Engine recovery cancellation")
                    raise

                if _shutdown_requested():
                    await _cancel_recovery_wait(
                        active_agent,
                        session_id=session_id,
                        invocation_id=ctx.invocation_id,
                        error_code=error_code,
                        error_message=error_message,
                        error_details=error_details,
                        recovery_token=token,
                        reason="shutdown_requested",
                    )
                    logger.info("Shutdown requested during Engine recovery backoff")
                    break

                start_decision = await _request_recovery(
                    active_agent,
                    RecoveryRequest(
                        phase="start",
                        session_id=session_id,
                        invocation_id=ctx.invocation_id,
                        error_code=error_code,
                        error_message=error_message,
                        error_details=error_details,
                        recovery_token=token,
                    ),
                )
                if (
                    start_decision is None
                    or start_decision.action != "resume"
                    or not start_decision.prompt
                ):
                    await _cancel_recovery_wait(
                        active_agent,
                        session_id=session_id,
                        invocation_id=ctx.invocation_id,
                        error_code=error_code,
                        error_message=error_message,
                        error_details=error_details,
                        recovery_token=token,
                        reason="recovery_start_rejected",
                    )
                    terminal_event = Event(
                        author=interrupted_event.author,
                        invocation_id=ctx.invocation_id,
                        error_code=error_code,
                        error_message=error_message,
                        error_details={
                            **error_details,
                            "recovery_reason": (
                                start_decision.reason
                                if start_decision is not None
                                else "recovery_callback_failed"
                            ),
                        },
                    )
                    terminal_event = await self._process_agent_event(
                        session=session,
                        event=terminal_event,
                        user_id=user_id,
                        session_id=session_id,
                        run_config=rc,
                    )
                    yield terminal_event
                    break

                if error_code == MID_RUN_TURN_END_ERROR_CODE:
                    # doc 18 H1: the previous turn ended on a full context; resume in a fresh
                    # provider session so the re-entry does not hit the same wall.
                    rotated = await _rotate_provider_session(
                        active_agent, user_id=user_id, session_id=session_id,
                        app_name=ctx.session.app_name,
                        lifecycle_id=ctx.session.lifecycle_id,
                    )
                    logger.info(
                        "Engine mid-run resume: provider session %s",
                        "rotated" if rotated else "kept",
                    )
                # This synthetic input stays in the same invocation and is never
                # rendered or written to chat history. Its exact text is owned by
                # the Execute Engine callback, not by Runner infrastructure.
                resume_event = Event(
                    author="user",
                    invocation_id=ctx.invocation_id,
                    synthetic=True,
                    content=Content(
                        role="user",
                        parts=[Part(text=start_decision.prompt)],
                    ),
                )
                await self._process_agent_event(
                    session=session,
                    event=resume_event,
                    user_id=user_id,
                    session_id=session_id,
                    run_config=rc,
                )
                ctx._engine_reentry_input = (ctx.invocation_id, resume_event.id, active_agent.name, "engine_recovery")
                active_recovery_token = token
                active_recovery_error_code = error_code
                active_recovery_error_message = error_message
                active_recovery_error_details = error_details
                yield await persist_recovery_progress(
                    "running",
                    attempt=start_decision.attempt,
                    max_attempts=start_decision.max_attempts,
                    error_code=error_code,
                )
                if _turn_span is not None:
                    _turn_span.add_event(
                        "soulbot.recovery.started",
                        {
                            "recovery.failure_point_id": (
                                start_decision.failure_point_id or "unknown"
                            ),
                            "recovery.attempt": start_decision.attempt,
                        },
                    )
                recovery_runs += 1
                ctx.end_invocation = False
        except InvocationBudgetExceededError as exc:
            details: dict[str, object] = {
                "resource": exc.resource,
                "requested": exc.requested,
                "consumed": exc.consumed,
                "limit": exc.limit,
            }
            component = getattr(exc, "component", None)
            if component is not None:
                details["component"] = component
            terminal_event = Event(
                author=active_agent.name,
                invocation_id=ctx.invocation_id,
                error_code="INVOCATION_BUDGET_EXCEEDED",
                error_message=(
                    f"Invocation {exc.resource} budget exceeded "
                    f"(requested={exc.requested}, limit={exc.limit})"
                ),
                error_details=details,
            )
            terminal_event = await self._process_agent_event(
                session=session,
                event=terminal_event,
                user_id=user_id,
                session_id=session_id,
                run_config=rc,
            )
            yield terminal_event
        finally:
            # Always close the per-turn span, even on
            # GeneratorExit (client disconnect) or exception.
            try:
                if _turn_ctx_token is not None:
                    from opentelemetry import context as _otel_context

                    _otel_context.detach(_turn_ctx_token)
                if _turn_span is not None:
                    _turn_span.end()
                _flush_turn_tally(self.agent_name, session_id, self._turn_tallies.pop((user_id, session_id), None))
            finally:
                try:
                    await publication_binding.aclose()
                finally:
                    engine_binding.close()
