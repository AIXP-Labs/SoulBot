"""Invocation-local canonical supplement events, separate from original ACP text."""
from __future__ import annotations

from contextlib import contextmanager, asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import logging
from typing import Any

from .publication_visibility import displayed_refs, part_refs, safe_boundary, safe_end

_CURRENT: ContextVar[PublicationBuffer | None] = ContextVar('engine_publication', default=None)
_RUN: ContextVar[Any] = ContextVar('engine_publication_run', default=None)
logger = logging.getLogger(__name__)


@dataclass
class _RunScope:
    run_id: str
    session_id: str
    owner: str
    active: bool = True


def bind_run(run_id, session_id, owner):
    """Trusted producer only; model/event metadata never supplies this identity."""
    scope = _RunScope(run_id, session_id, owner)
    return _RUN.set(scope), scope


def reset_run(token):
    context_token, scope = token
    scope.active = False
    _RUN.reset(context_token)


@dataclass
class PublicationBuffer:
    agent_name: str
    session_id: str
    invocation_id: str
    started_at: float = field(default_factory=lambda: datetime.now(timezone.utc).timestamp())
    closed: bool = False
    pending: dict[tuple[str, str, str], dict[str, Any]] = field(default_factory=dict)
    seen_refs: set[str] = field(default_factory=set)
    acknowledged: set[tuple[str, str, str]] = field(default_factory=set)
    blocked: set[tuple[str, str, str]] = field(default_factory=set)
    source_text: str = ''
    message_text: str = ''
    response_sequence: int = 1
    branch: str | None = None
    engine_root: Path | None = None
    run_id: str | None = None
    previous_files: set[tuple[str, str]] | None = None
    inline_seen: set[tuple[str, str, str]] = field(default_factory=set)
    last_final: Any = field(default=None, repr=False)
    message_runs: list[str] = field(default_factory=list, repr=False)
    last_was_thought: bool = False

    def begin_attempt(self):
        """Keep invocation ownership/baseline/ACKs, reset only the new stream."""
        self.source_text = self.message_text = ''
        self.message_runs.clear()
        self.last_was_thought = False
        self.last_final = None

    def accepts(self, event):
        return (event.invocation_id == self.invocation_id and event.author == self.agent_name
                and event.branch == self.branch and not event.internal and not event.synthetic
                and not event.host_publication)

    def observe(self, event):
        if not self.accepts(event):
            return
        parts = getattr(event.content, 'parts', ()) or ()
        text = ''.join(part.text or '' for part in parts)
        if event.partial:
            self.source_text += text
            self.message_text += ''.join(part.text or '' for part in parts if part.thought is not True)
            for part in parts:
                if part.thought is True or part.function_call or part.function_response:
                    self.last_was_thought = True
                    continue
                if self.last_was_thought or not self.message_runs:
                    self.message_runs.append('')
                self.message_runs[-1] += part.text or ''
                self.last_was_thought = False
        elif text:
            self.last_final = event
            self.source_text = ''
            self.message_text = ''
            self.message_runs.clear()
            self.last_was_thought = False
            self.response_sequence += 1

    def prepare_inline(self, event):
        """Only a complete visible model reply supplies a target and raw anchor.

        Reading is bounded and happens at reply boundaries, never per token.
        Partial-only/error/heartbeat turns cannot publish arbitrary cached cards.
        """
        if (self.closed or self.engine_root is None or self.previous_files is None
                or not self.accepts(event) or not event.is_final_response() or event.error_code):
            return []
        parts = getattr(event.content, 'parts', ()) or ()
        if not any(p.text and p.thought is not True for p in parts):
            return []
        from .host_inline_publication import project
        flat = ''.join(p.text or '' for p in parts)
        candidates = []
        try:
            groups = project(self.engine_root, self.session_id, self.invocation_id, self.previous_files)
        except Exception as exc:  # Read-side proof failures never rewrite or suppress the original ACP.
            logger.warning('Inline publication proof unavailable: %s', type(exc).__name__)
            return []
        for group in groups:
            source_key = (group['cache_name'], group['trace_id'])
            rows = group['blocks']
            # Only rendered outer ref segments count as public coverage. Tokens
            # in an opaque report/thought/Engine block are preserved but missing.
            known = {}
            for reference in part_refs(parts):
                if reference['cache'] == group['cache_name']:
                    known.setdefault(reference['ref'], reference['start'])
            positions = [known[r['ref']] for r in rows if r['ref'] in known]
            ordered = positions == sorted(positions)
            gaps = {}
            for index, row in enumerate(rows):
                if row['ref'] in known or (*source_key, row['ref']) in self.inline_seen:
                    continue
                later = next((known[r['ref']] for r in rows[index + 1:] if r['ref'] in known), None)
                offset = later if ordered and later is not None else len(flat)
                placement = 'before_rendered_ref' if ordered and later is not None else 'independent'
                gaps.setdefault((offset, placement), []).append(row)
            for (offset, placement), missing in gaps.items():
                digest = hashlib.sha256('\n'.join(r['ref'] for r in missing).encode()).hexdigest()
                key = (str(self.engine_root.resolve()), 'inline:' + event.id + ':' + digest, group['trace_id'])
                if key in self.acknowledged or key in self.blocked:
                    continue
                source = dict(kind='engine_canonical_supplement', publication_origin='inline_engine',
                    agent_name=self.agent_name, session_id=self.session_id, run_id=self.run_id,
                    author=self.agent_name, branch=self.branch, invocation_id=self.invocation_id,
                    source_id=group['source_id'], cache_name=group['cache_name'], trace_id=group['trace_id'],
                    response_sequence=self.response_sequence, target_event_id=event.id,
                    placement=placement,
                    after_source_chars=offset, source_prefix_sha256=hashlib.sha256(flat[:offset].encode()).hexdigest(),
                    artifacts=[{k: v for k, v in row.items() if not k.startswith('_')} for row in missing])
                candidate = dict(key=key, status='READY', blocks=missing, source=source,
                    _proof=group['_proof'], dom_verified=False)
                self.pending[key] = dict(inline=True)
                candidates.append(candidate)
        return candidates

    def validate(self, candidate):
        if candidate['source'].get('publication_origin') != 'inline_engine':
            return True
        from .host_inline_publication import unchanged
        return unchanged(self.engine_root, candidate)

    def note_return(self, core, cache, ticket, provider_session_id, result):
        if self.closed or result.get('status') not in {'RETURN_OBSERVED', 'RETURN_ALREADY_OBSERVED'} or not ticket:
            return
        index = core.RunStore(cache).read_index()
        if index.get('session_id') != self.session_id:
            return
        key = (str(Path(cache).resolve()), ticket, provider_session_id)
        if key not in self.acknowledged:
            self.pending.setdefault(key, dict(core=core, trace_id=index['trace_id']))

    def prepare(self, public_message_text='', *, terminal=False, complete_reply=False, public_parts=None):
        """A candidate is not a delivery receipt; failure leaves it pending."""
        candidates = []
        if self.closed:
            return candidates
        anchor = self.source_text
        sequence = self.response_sequence
        target = None
        observed = {row['ref'] for text in self.message_runs for row in displayed_refs(text)}
        observed.update(row['ref'] for row in displayed_refs(public_message_text))
        placement = 'independent' if self.last_was_thought or not safe_end(self.message_runs[-1] if self.message_runs else '') else None
        if complete_reply:
            observed = {row['ref'] for row in part_refs(public_parts)} if public_parts is not None \
                else {row['ref'] for row in displayed_refs(public_message_text)}
        if terminal and self.last_final is not None and not anchor:
            target = self.last_final.id
            anchor = ''.join(p.text or '' for p in getattr(self.last_final.content, 'parts', ()) or ())
            public_message_text += ''.join(p.text or '' for p in getattr(self.last_final.content, 'parts', ()) or ()
                                           if p.thought is not True)
            sequence -= 1
            parts = getattr(self.last_final.content, 'parts', ()) or ()
            observed = {row['ref'] for row in part_refs(parts)}
            placement = None if safe_boundary(parts, len(anchor)) else 'independent'
        for key, pending in self.pending.items():
            if key in self.blocked or pending.get('inline'):
                continue
            if pending.get('covered') and not (terminal or complete_reply):
                continue  # Literal coverage is not a Host delivery ACK; revisit only at the final boundary.
            core = pending['core']
            cache, ticket, provider = key
            try:
                module = getattr(core, 'dispatch_public_blocks', None)
                if module is None:
                    import importlib
                    module = importlib.import_module(core.__package__ + '.dispatch_public_blocks')
                view = module.project(cache, ticket, run_session_id=self.session_id,
                    provider_session_id=provider, trace_id=pending['trace_id'], seen_refs=self.seen_refs)
                if view.get('status') == 'READY':
                    at = datetime.fromisoformat(view['returned_at'].replace('Z', '+00:00'))
                    if at.tzinfo is None or at.timestamp() < self.started_at:
                        raise ValueError('PUBLICATION_OLD_INVOCATION_RETURN')
            except (ImportError, AttributeError, OSError, ValueError, KeyError) as exc:
                view = dict(status='UNAVAILABLE', reason=type(exc).__name__ + ':' + str(exc)[:120])
            if view.get('status') != 'READY':
                self.blocked.add(key)
                candidates.append(dict(key=key, status='UNAVAILABLE', reason=view.get('reason'), blocks=[]))
                continue
            # Only already observed message text counts. Thought text is never supplied.
            rows = [r for r in view['blocks'] if r['ref'] not in observed]
            pending['covered'] = not rows
            candidates.append(dict(key=key, status='READY', blocks=rows,
                source=dict(kind='engine_canonical_supplement', invocation_id=self.invocation_id,
                    agent_name=self.agent_name, session_id=self.session_id, run_id=self.run_id,
                    author=self.agent_name, branch=self.branch,
                    response_sequence=sequence, target_event_id=target,
                    placement=placement,
                    after_source_chars=len(anchor),
                    source_prefix_sha256=hashlib.sha256(anchor.encode('utf-8')).hexdigest(),
                    ticket=ticket, trace_id=view['trace_id'], return_evidence=view['return_evidence']),
                dom_verified=False))
        return candidates

    def acknowledge(self, candidate):
        """Caller may invoke only after its independent event was durably saved."""
        key = candidate['key']
        if self.closed or candidate.get('status') != 'READY' or key not in self.pending:
            raise ValueError('PUBLICATION_ACK_UNBOUND')
        self.seen_refs.update(row['ref'] for row in candidate['blocks'])
        if candidate['source'].get('publication_origin') == 'inline_engine':
            self.inline_seen.update((candidate['source']['cache_name'], candidate['source']['trace_id'], row['ref'])
                                    for row in candidate['blocks'])
        self.pending.pop(key)
        self.acknowledged.add(key)


def current(agent_name, session_id):
    buffer = _CURRENT.get()
    return buffer if buffer and buffer.agent_name == agent_name and buffer.session_id == session_id else None


@contextmanager
def capture(agent_name, session_id, invocation_id, *, events=(), engine_root=None, branch=None):
    buffer = PublicationBuffer(agent_name, session_id, invocation_id, branch=branch,
                               engine_root=Path(engine_root) if engine_root is not None else None)
    run = _RUN.get()
    if run is not None and run.active and (run.session_id, run.owner) == (session_id, agent_name):
        buffer.run_id = run.run_id
    if buffer.engine_root is not None:
        from .host_inline_publication import existing_files
        try:
            buffer.previous_files = existing_files(buffer.engine_root)
        except (OSError, ValueError):
            buffer.previous_files = None  # A failed baseline cannot authorize catch-up.
    for event in events:
        publication = getattr(event, 'host_publication', None)
        if (event.author == agent_name and event.branch == branch and event.invocation_id == invocation_id
                and publication and publication.get('kind') == 'engine_canonical_supplement'):
            buffer.seen_refs.update(publication.get('refs') or [])
        elif buffer.accepts(event) \
                and not event.partial and any(p.text for p in getattr(event.content, 'parts', ()) or ()):
            buffer.response_sequence += 1
    token = _CURRENT.set(buffer)
    try:
        yield buffer
    finally:
        buffer.closed = True
        _CURRENT.reset(token)


@asynccontextmanager
async def during_turn(agent_name, session_id, invocation_id, *, events=(), branch=None):
    from .engine_hooks import engine_dir_for
    if engine_dir_for(agent_name) is None:
        yield None
    else:
        with capture(agent_name, session_id, invocation_id, events=events,
                     engine_root=engine_dir_for(agent_name), branch=branch) as buffer:
            yield buffer


def publication_event(buffer, candidate):
    from .events.event import Content, EngineSource, Event, Part
    source = dict(candidate['source'], refs=[r['ref'] for r in candidate['blocks']],
                  presentation_format='engine_refs.v1')
    # Exact file refs retain plan variants; inline kind/node/visit matching does not.
    text = '\n\n' + '\n\n'.join(source['refs']) + '\n\n'
    engine_source = None
    if source.get('publication_origin') == 'inline_engine':
        if not buffer.validate(candidate):
            raise ValueError('INLINE_PUBLICATION_BINDING_CHANGED')
        engine_source = EngineSource(source_id=source['source_id'], cache_name=source['cache_name'],
                                     trace_id=source['trace_id'])
    return Event(author=buffer.agent_name, invocation_id=buffer.invocation_id,
                 branch=buffer.branch,
                 engine_source=engine_source, host_publication=source, content=Content(parts=[Part(text=text)]))


def presentation_events(events, *, spans=False):
    """Read-only display interleave; the stored ACP events remain untouched.

    An anchor is used only if its exact raw prefix matches the consolidated
    source. An unmatched supplement stays visible at its recorded position.
    """
    from .events.event import Event
    events = [e if hasattr(e, 'model_copy') else Event.model_validate(e, from_attributes=True) for e in events]
    supplements = [e for e in events if getattr(e, 'host_publication', None)]
    counters, insertions, moved = {}, {}, set()
    for event in events:
        if event.author == 'user' or event.internal or event.synthetic or event.partial or event.host_publication:
            continue
        parts = getattr(event.content, 'parts', ()) or ()
        flat = ''.join(p.text or '' for p in parts)
        if not flat:
            continue
        invocation = event.invocation_id
        scope = (invocation, event.author, event.branch)
        counters[scope] = counters.get(scope, 0) + 1
        for supplement in supplements:
            meta = supplement.host_publication
            offset = meta.get('after_source_chars')
            if meta.get('publication_origin') == 'inline_engine':
                source = supplement.engine_source
                if (source is None or meta.get('agent_name') != supplement.author
                        or (source.source_id, source.cache_name, source.trace_id)
                        != (meta.get('source_id'), meta.get('cache_name'), meta.get('trace_id'))
                        or event.engine_source is not None and event.engine_source != source):
                    continue
                if (meta.get('placement') == 'independent'
                        or not any(row['start'] == offset and row['cache'] == source.cache_name for row in part_refs(parts))):
                    continue
            elif meta.get('placement') == 'independent' or type(offset) is int and not safe_boundary(parts, offset):
                continue
            if (meta.get('kind') != 'engine_canonical_supplement' or supplement.invocation_id != invocation
                    or supplement.author != event.author
                    or supplement.branch != event.branch
                    or meta.get('author', event.author) != event.author or meta.get('branch', event.branch) != event.branch
                    or meta.get('target_event_id') is not None and meta['target_event_id'] != event.id
                    or meta.get('invocation_id') != invocation or meta.get('response_sequence') != counters[scope]
                    or type(offset) is not int or not 0 <= offset <= len(flat)
                    or hashlib.sha256(flat[:offset].encode('utf-8')).hexdigest() != meta.get('source_prefix_sha256')):
                continue
            insertions.setdefault(event.id, []).append((offset, supplement))
            moved.add(supplement.id)
    result, order = [], []
    def emit(event, spec=None):
        result.append(event)
        order.append(spec or dict(event_id=event.id))
    for event in events:
        if event.id in moved:
            continue
        pending = sorted(insertions.get(event.id, []), key=lambda row: row[0])
        if not pending:
            emit(event)
            continue
        parts, part_specs, consumed = [], [], 0
        def slice_part(part, index, start, end, parts=parts, part_specs=part_specs):
            parts.append(part.model_copy(update={'text': part.text[start:end]}, deep=True))
            part_specs.append(dict(index=index, start_utf16=len(part.text[:start].encode('utf-16-le')) // 2,
                                   end_utf16=len(part.text[:end].encode('utf-16-le')) // 2))
        def flush(parts=parts, part_specs=part_specs, event=event):
            if parts:
                emit(event.model_copy(update={'content': event.content.model_copy(update={'parts': list(parts)}),
                    'error_message': None}, deep=True), dict(event_id=event.id, parts=list(part_specs), omit_error=True))
                parts.clear()
                part_specs.clear()
        for part_index, part in enumerate(event.content.parts):
            text = part.text or ''
            start = 0
            while pending and pending[0][0] <= consumed + len(text):
                offset, supplement = pending.pop(0)
                end = offset - consumed
                if end > start:
                    slice_part(part, part_index, start, end)
                flush()
                emit(supplement)
                start = end
            if start < len(text):
                slice_part(part, part_index, start, len(text))
            elif not text:
                parts.append(part)
                part_specs.append(dict(index=part_index))
            consumed += len(text)
        flush()
        if event.error_message:
            emit(event.model_copy(update={'content': None}, deep=True), dict(event_id=event.id, parts=[]))
    return order if spans else result
