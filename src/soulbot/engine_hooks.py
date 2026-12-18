"""Framework plumbing that delegates policy to an installed Execute Engine."""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import importlib
import inspect
import json
import os
import logging
import re
import stat
import sys
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path

from .agents import BaseAgent, RecoveryDecision
from .events import Content, Part, is_final_response_payload
from .privacy import opaque_runtime_ref, public_exception_summary
from .runs.constants import DEFAULT_RUNTIME_STALE_SECONDS
from .runs.models import ENGINE_FUNCTIONAL_OUTCOME_STATE_KEY, FunctionalStatus
from .engine_paths import (ENGINE_DIRNAME, LEGACY_ENGINE_DIRNAME as LEGACY_ENGINE_DIRNAME, SOULRUN_DATA_DIRNAME,
                           engine_directories, engine_source_id, program_directory)

logger = logging.getLogger(__name__)

# --- alpha.27 R1 (04 series doc 53): reference delivery -------------------------------------------------------------------
# The model presents one `⟦engine:<cache>/<file>⟧` line per public block; hosts expand it from the engine's own file.
# The reference is recognised wherever it sits: production cache/24 (2026-09-11) showed the model gluing reference
# lines together (`⟦engine:24/node.01…⟧⟦engine:24/plan.02…⟧`), which a line-anchored pattern left unexpanded.
# The brackets may carry notes the model added — after the name (cache/28: `… .txt （node info） ⟧`) or inside it (cache/29:
# `node.01.Router.match （node info）.v1.txt`): parenthesised notes and whitespace are stripped by _ref_file_name.
ENGINE_REF_RE = re.compile(r"⟦engine:(?P<cache>\d{1,9})/(?P<file>[^⟧]{1,260})⟧")
_PUBLIC_FILE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,200}\.txt")
_REF_NOTE_RE = re.compile(r"（[^）]*）|\([^)]*\)|[\s\u3000]+")


def _ref_file_name(inner: str) -> str | None:
    """The public block name inside a reference, notes removed; None when nothing block-like remains."""
    name = _REF_NOTE_RE.sub("", inner)
    return name if _PUBLIC_FILE_RE.fullmatch(name) else None
_PUBLIC_PREFIXES = ("plan.", "pause.", "node.", "menu.", "final_answer.txt", "evidence.txt", "ended.txt")
_ENGINE_DIRS: dict[str, Path] = {}
_ENGINE_CONTEXT: ContextVar[tuple[str, Path | None] | None] = ContextVar('soulrun_engine_root', default=None)


def engine_dir_for(agent_name: str) -> Path | None:
    """The Execute Engine directory attached to an agent (None when the agent has no engine)."""
    bound = _ENGINE_CONTEXT.get()
    if bound is not None:
        return bound[1] if bound[0] == agent_name else None
    return _ENGINE_DIRS.get(agent_name)


@contextmanager
def engine_scope(agent):
    """Use the actual opt-in Agent instance, never another App's same-named Agent."""
    if agent is None:
        yield
        return
    engine_root = agent._engine_data_root
    if engine_root is None and agent.engine_backend == 'soulrun':
        raise ValueError('SoulRun Agent is not bound to its Host')
    # An unbound instance must not inherit a same-named process registry entry.
    token = _ENGINE_CONTEXT.set((agent.name, engine_root))
    try:
        yield
    finally:
        _ENGINE_CONTEXT.reset(token)


def engine_dir_of(agent_dir: Path | str | None, *, backend: str | None = None) -> Path | None:
    """The engine directory an agent directory carries - <agent>/soulrun_aiap with a python_tools/ inside - or None.
    The one rule attach_engine_hooks registers by; the host's per-app registry (ServerRuntime.engine_dirs, 04 series doc 262 A) is
    filled by the same rule, so the startup handlers never depend on the process registry."""
    if not agent_dir:
        return None
    if backend == 'soulrun':
        from soulrun import host
        selected = host.soulrun_cache_dir(agent_dir=agent_dir)
        if selected != Path(agent_dir).resolve() / SOULRUN_DATA_DIRNAME:
            raise ValueError('SoulRun Host requires an Agent-private standard-layout cache; custom CLI cache layouts are not enabled here')
        return selected
    if backend is not None:
        raise ValueError('Unknown engine backend')
    directories = tuple(p for p in engine_directories(agent_dir) if p.name != SOULRUN_DATA_DIRNAME)
    if not directories:
        return None
    selected = directories[0]
    return selected if (selected / 'python_tools').is_dir() else None


def is_own_engine_dir(engine_dir: Path | str, agents_dir: Path | str | None) -> bool:
    """04 series doc 262 C, as written: an engine directory belongs to the app whose agents directory contains it; with no agents
    directory to check against (``runtime.agents_dir`` None: a hand-built runtime, an older caller) nothing can be verified, so
    nothing is owned - the caller skips the engine and warns. create_app always sets agents_dir when it registers an engine."""
    if agents_dir is None:
        return False
    try:
        Path(engine_dir).resolve().relative_to(Path(agents_dir).resolve())
    except (OSError, RuntimeError, ValueError):
        return False
    return True


def expand_engine_refs(text: str, engine_dir: Path | str | None) -> str:
    """Replace every reference (wherever it sits) with the engine's public block text; unknown or unsafe references stay as they are.

    Only files under `.execution_cache/<cache>/_public/` with a public block name are read; the text is inserted with
    one blank line on each side so the block's own guards frame it exactly as the engine wrote it.
    This low-level formatter grants no Host outbound authority; actual consumers use expand_engine_refs_scoped.
    """
    if not text or "⟦engine:" not in text or not engine_dir:
        return text
    root = Path(engine_dir) / ".execution_cache"

    def _expand(match: re.Match[str]) -> str:
        name = _ref_file_name(match.group("file"))
        if not name or ".." in name or "/" in name or "\\" in name or not name.startswith(_PUBLIC_PREFIXES):
            return match.group(0)
        path = root / match.group("cache") / "_public" / name
        try:
            body = path.read_text(encoding="utf-8")
        except OSError:
            return match.group(0)
        return "\n" + body.strip("\n") + "\n"

    return ENGINE_REF_RE.sub(_expand, text)


def expand_engine_refs_scoped(text: str, engine_dir: Path | str | None, *, session_key,
                              engine_source, legacy_users=None) -> str:
    """Host outbound door: a locator alone never authorizes reading its body."""
    from .outbound_engine_refs import expand_scoped
    return expand_scoped(text, engine_dir, session_key=session_key,
                         engine_source=engine_source, legacy_users=legacy_users)


class _DisplayLookupLimit(Exception):
    """One display-only source lookup could not prove a finite stable result."""


class _DisplayLookupBudget:
    """Local to one fallback lookup; never an execution or ownership policy."""

    def __init__(self):
        self.entries = self.files = self.requested_bytes = 0

    def directories(self, root):
        paths = []
        with os.scandir(root) as entries:
            for item in entries:
                self.entries += 1
                if self.entries > 512:
                    raise _DisplayLookupLimit
                if item.name.isdigit():
                    paths.append(Path(item.path))
        return paths

    @staticmethod
    def _plain(path):
        for item in (path, *path.parents):
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise _DisplayLookupLimit
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise _DisplayLookupLimit
        return info

    @staticmethod
    def _identity(info):
        return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
                info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    @staticmethod
    def _cross(info):
        # Windows path and FD ctime may differ even for an unchanged file.
        return (info.st_dev, info.st_ino, info.st_nlink, info.st_size,
                info.st_mtime_ns, stat.S_ISREG(info.st_mode))

    def read_json(self, path, *, missing=False):
        path = Path(path)
        self.files += 1
        if self.files > 64:
            raise _DisplayLookupLimit
        try:
            before = self._plain(path)
        except FileNotFoundError:
            if missing:
                return {}  # Optional Host lifecycle/binding files may be absent.
            raise _DisplayLookupLimit from None
        if before.st_size > 2 * 1024 * 1024:
            raise _DisplayLookupLimit
        cost = 2 * (before.st_size + 1)
        if cost > 16 * 1024 * 1024 - self.requested_bytes:
            raise _DisplayLookupLimit
        self.requested_bytes += cost  # Both bounded reads and EOF probes; no refund.
        with path.open('rb') as reader:
            opened = os.fstat(reader.fileno())
            if self._cross(opened) != self._cross(before):
                raise _DisplayLookupLimit
            first = reader.read(before.st_size + 1)
            middle = os.fstat(reader.fileno())
            reader.seek(0)
            second = reader.read(before.st_size + 1)
            after_fd = os.fstat(reader.fileno())
        after = self._plain(path)
        if (self._identity(opened) != self._identity(middle)
                or self._identity(opened) != self._identity(after_fd)
                or self._identity(before) != self._identity(after)
                or self._cross(after) != self._cross(after_fd)
                or len(first) != before.st_size or first != second):
            raise _DisplayLookupLimit
        try:
            value = json.loads(first.decode('utf-8'))
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise _DisplayLookupLimit from exc
        return value if isinstance(value, dict) else {}

    def read_owner_json(self, path):
        return self.read_json(path, missing=True)


def _latest_cache_for_display(engine_dir: Path, session_id: str) -> tuple[Path | None, dict]:
    """Fail this presentation-only lookup closed without changing the model Event."""
    try:
        return _latest_cache_for_session(engine_dir, session_id, _display_budget=_DisplayLookupBudget())
    except (_DisplayLookupLimit, OSError, ValueError):
        return None, {}


def _latest_cache_for_session(engine_dir: Path, session_id: str, *, include_legacy: bool = False, user_id: str | None = None, legacy_users=None, app_name: str | None = None, _display_budget=None) -> tuple[Path | None, dict]:
    """The highest-numbered engine cache whose index names the session (read as plain JSON: no schema validation here)."""
    from .engine_identity import cache_user_matches, current_owner, host_cache_path_safe
    owner = current_owner(session_id)
    if user_id is None and owner is not None:
        user_id, _, legacy_users, app_name = owner
    engines = (engine_dir,)
    if include_legacy and engine_dir.name in (ENGINE_DIRNAME, SOULRUN_DATA_DIRNAME):
        engines += tuple(p for p in engine_directories(engine_dir.parent) if p != engine_dir)
    for engine in engines:
        root = engine / '.execution_cache'
        if not host_cache_path_safe(engine, root, directory=True):
            continue
        candidates = root.iterdir() if _display_budget is None else _display_budget.directories(root)
        dirs = sorted((p for p in candidates if p.name.isdigit()
                       and host_cache_path_safe(engine, p, directory=True)), key=lambda p: int(p.name), reverse=True)
        for path in dirs:
            if not host_cache_path_safe(engine, path / '_index.json'):
                continue
            try:
                index = (json.loads((path / '_index.json').read_text(encoding='utf-8'))
                         if _display_budget is None else _display_budget.read_json(path / '_index.json'))
            except (OSError, ValueError):
                if _display_budget is not None:
                    raise
                continue
            if isinstance(index, dict) and index.get('session_id') == session_id:
                reader = {} if _display_budget is None else {'json_reader': _display_budget.read_owner_json}
                if user_id is not None and not cache_user_matches(path, session_id, user_id, legacy_users=legacy_users, app_name=app_name, **reader):
                    continue
                return path, index
    return None, {}


# docs/05SoulRun 87 (#12): what this host reports of sub-agents goes through SoulRun's named doors (soulrun.host), which
# SoulRun checks against its engine whenever the engine changes. A missing door fails - at attach, and as an error in the
# bridge - and is never skipped: a skipped report would leave the run stopping for a human at every resumed gate.
DISPATCH_DOORS = ('dispatches_nodes', 'observe_agent_start', 'observe_agent_return', 'observe_agent_task_event',
                  'observe_resume_failure', 'resumed_agent_start', 'parent_policy_ref', 'observe_tool_request',
                  'observe_tool_result', 'resolve_tool_parent')


class _DirectoryDoors:
    """The same doors for an agent that carries its own engine folder (directory mode). That engine is not SoulRun's,
    and SoulRun's doors cannot reach it from this process (one engine per process: ENGINE_NAME_CLASH), so its own
    functions answer under the doors' names. A function an older engine of that kind lacks is None, as before: no
    ingress for it."""

    def __init__(self):
        core = importlib.import_module('lib.engine_core')
        try:
            context = importlib.import_module('lib.dispatch_resource_context')
        except ModuleNotFoundError as exc:
            if exc.name != 'lib.dispatch_resource_context':
                raise
            context = None  # Older engines expose no request-link extension.
        scope = getattr(core, 'dispatch_scope', None)
        native = callable(getattr(core, 'native_parent_policy', None)) and callable(getattr(scope, 'enabled', None))
        self.dispatches_nodes = scope.enabled if native else (lambda index: False)
        self.observe_agent_start = getattr(core, 'observe_dispatch_start', None)
        self.parent_policy_ref = getattr(core, 'native_parent_policy', None)
        self.observe_agent_task_event = getattr(core, 'record_dispatch_task_event', None)
        self.observe_resume_failure = getattr(core, 'record_dispatch_resume_failure', None)
        self.observe_tool_request = getattr(context, 'record_request', None)
        self.observe_tool_result = getattr(context, 'record_result', None)
        self.resolve_tool_parent = getattr(context, 'resolve_parent', None)
        self._core = core
        resume = getattr(core, 'native_resume_start', None)
        self.resumed_agent_start = None if not callable(resume) else (
            lambda cache, *, session_id, agent_id, bootstrap_sha256: resume(cache, session_id=session_id, agent_id=agent_id,
                                                                            bootstrap_sha=bootstrap_sha256))

    def observe_agent_return(self, *args, observation=None, **kwargs):
        record = self._core.record_dispatch_return
        parameters = inspect.signature(record).parameters
        if observation is not None and ('observation' in parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values())):
            kwargs['observation'] = observation
        return record(*args, **kwargs)


def _dispatch_doors(engine_dir):
    """Where the bridge reports what it saw of sub-agents: SoulRun's doors for a SoulRun agent, else the agent's own engine."""
    if engine_source_id(engine_dir) == 'package':
        from soulrun import host
        return host
    return _DirectoryDoors()


def native_parent_policy(agent_name: str, session_id: str, provider_session_id: str) -> str | None:
    """Recover a policy token from verified native return evidence in this run only."""
    engine = engine_dir_for(agent_name)
    if not engine or not session_id or not provider_session_id:
        return None
    try:
        cache, index = _latest_cache_for_session(engine, session_id)
        doors = _dispatch_doors(engine)
        if cache is None or doors.parent_policy_ref is None:
            return None
        return doors.parent_policy_ref(cache, provider_session_id)
    except Exception as exc:
        logger.warning('Native parent policy unavailable: %s', type(exc).__name__)
        return None


class AgentToolReturnBridge:
    """Forward bound synchronous Agent lifecycle events, never ACP content."""

    def __init__(self, agent_name: str, session_id: str, provider_session_id: str) -> None:
        self.engine_dir = engine_dir_for(agent_name)
        self.session_id = session_id
        self.provider_session_id = provider_session_id
        from .host_publication import current
        self.publication = current(agent_name, session_id)
        self.calls: dict[str, tuple[Path, str]] = {}
        self.native_calls: dict[str, dict] = {}
        self.native_child_calls: dict[str, dict] = {}
        self.polls: dict[str, dict] = {}
        self.policy_ref: str | None = None
        self.codex_source = None
        self.codex_binding = None

    def note_codex_source(self, params: dict) -> None:
        """Only the isolated, pinned native channel calls this; never ACP message text."""
        if not self.engine_dir:
            return
        from .models.codex_native_source import NativeSourceReceiver, source_profile
        try:
            if self.codex_binding is not None:
                if self.codex_binding.get('engine_capability_granted') is not True:
                    return
                if params.get('bindingId') != self.codex_binding.get('binding_id'):
                    raise ValueError('native_source_request_binding_mismatch')
                fields = ['childSessionId', 'childTurnId', 'nativeToolCallId']
                if params.get('phase') == 'received':
                    fields.append('nativeMessageItemId')
                if not all(isinstance(params.get(k), str) and params[k] for k in fields):
                    raise ValueError('native_source_current_identity_missing')
            if self.codex_source is None:
                profile = self.codex_binding.get('native_source_review') if self.codex_binding is not None else source_profile()
                if profile is None:
                    if self.codex_binding is not None:
                        raise ValueError('native_source_profile_missing')
                    return
                self.codex_source = NativeSourceReceiver(profile, self.provider_session_id, self._codex_source_event)
            result = self.codex_source.note(params)
            logger.info('Codex native source: %s', result.get('status'))
        except Exception as exc:
            logger.warning('Codex native source refused: %s', type(exc).__name__)

    def _codex_source_event(self, phase, receipt, terminal):
        core = importlib.import_module('lib.engine_core')
        doors = _dispatch_doors(self.engine_dir)
        binding = self.codex_binding
        if binding is not None:
            if binding.get('engine_capability_granted') is not True:
                return dict(status='NOT_APPLICABLE')
            cache = Path(binding['cache_dir']).resolve()
            if Path(binding['engine_dir']).resolve() != Path(self.engine_dir).resolve() \
                    or cache.parent != (Path(self.engine_dir)/'.execution_cache').resolve() \
                    or binding.get('engine_session_id') != self.session_id \
                    or binding.get('parent_session_id') != self.provider_session_id:
                return dict(status='UNBOUND')
            index = core.RunStore(cache).read_index()
            if index.get('trace_id') != binding.get('trace_id') or index.get('session_id') != self.session_id:
                return dict(status='UNBOUND')
        else:
            cache, _ = _latest_cache_for_session(self.engine_dir, self.session_id)
        if cache is None:
            return dict(status='UNBOUND')
        call = receipt['native_tool_call_id']
        at = datetime.now(timezone.utc).isoformat()
        if phase == 'received':
            result = doors.observe_agent_start(cache, receipt['message_sha256'],
                session_id=self.provider_session_id, tool_call_id=call,
                event_id=receipt['hook_run_id'], at=at, policy_ref=self.policy_ref,
                resume_agent_id=receipt['child_session_id'] if receipt.get('dispatch_kind')=='followup' else None)
            if binding is not None and result.get('status') == 'START_BOUND':
                from .models.codex_start_ack import issue
                issue(core, binding, receipt, result)
            return result
        # Spawn ACK, wait ACK, interrupted and unknown cannot reach this branch.
        start = self.codex_source.bindings.get((self.provider_session_id, receipt['child_session_id'], call))
        if start is None:
            return dict(status='RETURN_UNVERIFIED')
        index = core.RunStore(cache).read_index()
        rows = [r['dispatch'] for r in index['nodes'].values() if (r.get('dispatch') or {}).get('scope_root')
            and r['dispatch'].get('bootstrap_sha256') == receipt['message_sha256']]
        if len(rows) != 1:
            return dict(status='RETURN_UNVERIFIED')
        ticket = rows[0]['ticket']
        result = doors.observe_agent_return(cache, ticket, session_id=self.provider_session_id,
            tool_call_id=call, event_id=terminal['turn']['id'], at=at,
            status=terminal['turn']['status'], agent_id=receipt['child_session_id'])
        if result.get('status') in {'RETURN_OBSERVED', 'RETURN_ALREADY_OBSERVED'}:
            self._publication_return(core, cache, ticket, result)
        return result

    def note_native_task(self, params: dict) -> None:
        """Called only from the client's native extension channel, never ACP text."""
        if not self.engine_dir or not isinstance(params, dict) or params.get('sessionId') != self.provider_session_id:
            return
        message = params.get('message')
        if not isinstance(message, dict) or message.get('type') != 'system' \
                or message.get('session_id') != self.provider_session_id \
                or message.get('subtype') not in {'task_started', 'task_notification'} \
                or not all(isinstance(message.get(k), str) and message[k] and len(message[k]) <= 160
                           for k in ('task_id', 'tool_use_id', 'uuid')):
            return
        kind = message['subtype']
        status = message.get('status') if kind == 'task_notification' else None
        if kind == 'task_notification' and status not in {'completed', 'failed'}:
            return
        logger.info('SDK task metadata subtype=%s task=%s call=%s event=%s status=%s',
            kind, opaque_runtime_ref(message['task_id']), opaque_runtime_ref(message['tool_use_id']),
            opaque_runtime_ref(message['uuid']), status)
        try:
            core = importlib.import_module('lib.engine_core')
            record = _dispatch_doors(self.engine_dir).observe_agent_task_event
            cache, _ = _latest_cache_for_session(self.engine_dir, self.session_id)
            if cache is not None and record is not None:
                result = record(cache, session_id=self.provider_session_id, agent_id=message['task_id'],
                    tool_call_id=message['tool_use_id'], event_id=message['uuid'],
                    at=datetime.now(timezone.utc).isoformat(), event_type=kind, status=status)
                self._publication_return(core, cache, result.get('ticket'), result)
                logger.info('Native task event %s: %s', kind, result.get('status'))
        except Exception as exc:
            logger.warning('Native task event unverified: %s', type(exc).__name__)

    def _publication_return(self, core, cache, ticket, result):
        if self.publication is None:
            return
        try:
            self.publication.note_return(core, cache, ticket, self.provider_session_id, result)
        except Exception as exc:
            logger.warning('Canonical publication preparation unavailable: %s', type(exc).__name__)

    def _note_native(self, core, doors, update: dict, cache: Path | None) -> None:
        call_id = update['toolCallId']
        meta = (update.get('_meta') or {}).get('claudeCode') or {}
        if meta.get('parentToolUseId'):
            self._note_native_child(doors, update, meta, cache)
            return
        name, raw = meta.get('toolName'), update.get('rawInput')
        # SendMessage/TaskOutput have empty content; ACP may omit it in input updates.
        if isinstance(raw, dict) and cache is not None and ('content' in update or name in {'SendMessage', 'TaskOutput'}):
            if name == 'TaskOutput' and isinstance(raw.get('task_id'), str):
                poll = self.polls.setdefault(call_id, {})
                if poll.get('task_id') != raw['task_id']:
                    poll.pop('response', None)
                poll['task_id'] = raw['task_id']
            elif call_id not in self.native_calls and name in {'Agent', 'Task', 'SendMessage'}:
                prompt = raw.get('message') if name == 'SendMessage' else raw.get('prompt')
                child = raw.get('to') if name == 'SendMessage' else raw.get('resume')
                if not isinstance(prompt, str) or raw.get('run_in_background', False) is not False:
                    return
                if name == 'SendMessage' and (not prompt or not isinstance(child, str) or not child):
                    return
                bound = doors.observe_agent_start(cache, hashlib.sha256(prompt.encode()).hexdigest(),
                    session_id=self.provider_session_id, tool_call_id=call_id, event_id=uuid.uuid4().hex,
                    at=datetime.now(timezone.utc).isoformat(), resume_agent_id=child, policy_ref=self.policy_ref)
                if bound.get('status') == 'START_BOUND':
                    self.native_calls[call_id] = dict(cache=cache, ticket=bound['ticket'],
                        name=name, prompt=prompt, child=child, started_clock=time.monotonic())
        row = self.native_calls.get(call_id) or self.polls.get(call_id)
        if row is None:
            return
        if name and name != (row.get('name') or 'TaskOutput'):
            return
        body = meta.get('toolResponse')
        if isinstance(body, dict):
            row['response'] = body
        if update.get('status') not in {'completed', 'failed'}:
            return
        body = row.get('response') or {}
        completion_call = None
        if call_id in self.polls:
            task = body.get('task') or {}
            if body.get('retrieval_status') != 'success' or task.get('task_type') != 'local_agent' \
                    or task.get('status') not in {'completed', 'failed'} or task.get('task_id') != row['task_id']:
                return
            matches = [(key, value) for key, value in self.native_calls.items()
                if value['name'] == 'SendMessage' and value['child'] == task['task_id']
                and value['prompt'] == task.get('prompt')]
            resolve = doors.resumed_agent_start
            if not matches and cache is not None and resolve is not None and isinstance(task.get('prompt'), str):
                bound = resolve(cache, session_id=self.provider_session_id, agent_id=task['task_id'],
                    bootstrap_sha256=hashlib.sha256(task['prompt'].encode()).hexdigest())
                if bound:
                    matches = [(bound['tool_call_id'], dict(cache=cache, ticket=bound['ticket'],
                        name='SendMessage', child=task['task_id'], prompt=task['prompt']))]
            if len(matches) != 1:
                return
            completion_call, call_id = call_id, matches[0][0]
            row, child, status = matches[0][1], task['task_id'], task['status']
        elif row['name'] == 'SendMessage':
            record_failure = doors.observe_resume_failure
            if update.get('status') == 'failed' and record_failure is not None:
                record_failure(row['cache'], row['ticket'], session_id=self.provider_session_id,
                    agent_id=row['child'], tool_call_id=call_id,
                    event_id=str(uuid.uuid4()), at=datetime.now(timezone.utc).isoformat())
            return  # Delivery ACK is not a child terminal event.
        else:
            child, status = body.get('agentId'), update['status']
            if status == 'completed' and (body.get('status') != 'completed' or body.get('prompt') != row['prompt']):
                return
        if not isinstance(child, str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,80}', child):
            return
        observation = _agent_return_observation(row, body)
        if status == 'completed' and observation['classification'] == 'provider_early_termination':
            status = 'failed'
        result = doors.observe_agent_return(row['cache'], row['ticket'], session_id=self.provider_session_id,
            tool_call_id=call_id, event_id=uuid.uuid4().hex, at=datetime.now(timezone.utc).isoformat(),
            status=status, agent_id=child, completion_tool_call_id=completion_call, observation=observation)
        if result.get('status') in {'RETURN_OBSERVED', 'RETURN_ALREADY_OBSERVED'}:
            self._publication_return(core, row['cache'], row['ticket'], result)
            self.native_calls.pop(call_id, None)
            if completion_call:
                self.polls.pop(completion_call, None)

    def _note_native_child(self, doors, update: dict, meta: dict, cache: Path | None) -> None:
        """Associate original SDK child requests; never spawn, grant or alter the stream."""
        parent = meta.get('parentToolUseId')
        row = self.native_calls.get(parent) if isinstance(parent, str) else None
        if cache is None:
            return
        record, close = doors.observe_tool_request, doors.observe_tool_result
        if record is None:
            return  # An older directory engine exposes no request-link extension.
        terminal = update.get('sessionUpdate') == 'tool_call_update' and update.get('status') in {'completed','failed'}
        linked = self.native_child_calls.get(update['toolCallId']) if terminal else None
        native_parent = None
        if linked:
            if linked['cache'] != cache or linked['native_parent'] != parent:
                return
            row, parent, native_parent = linked['row'], linked['parent'], linked['alias']
        elif not row:
            resolve = doors.resolve_tool_parent
            if terminal or resolve is None:
                return
            matches=[]
            for call,value in self.native_calls.items():
                if value['cache'] != cache or value.get('name') != 'SendMessage':
                    continue
                try:
                    resolved=resolve(cache,value['ticket'],parent_session_id=self.provider_session_id,
                        parent_tool_call_id=call,native_parent_tool_call_id=parent)
                except Exception:
                    continue
                if resolved.get('status')=='RESUMED_PARENT_BOUND':
                    matches.append((call,value))
            if len(matches)!=1:
                return
            native_parent=parent
            parent,row=matches[0]
        if row['cache'] != cache:
            return
        name = meta.get('toolName')
        if not isinstance(name, str) or not name:
            return
        args = dict(parent_session_id=self.provider_session_id, parent_tool_call_id=parent,
            tool_call_id=update['toolCallId'], tool_name=name, event_id=uuid.uuid4().hex,
            at=datetime.now(timezone.utc).isoformat())
        if native_parent is not None:
            args['native_parent_tool_call_id']=native_parent
        if update.get('sessionUpdate') == 'tool_call' and update.get('status') == 'pending' \
                and isinstance(update.get('rawInput'), dict):
            result = record(cache, row['ticket'], raw_input=update['rawInput'], **args)
            if result.get('status')=='REQUEST_BOUND':
                self.native_child_calls[update['toolCallId']]=dict(cache=cache,row=dict(row),parent=parent,
                    native_parent=native_parent or parent,alias=native_parent)
            logger.info('Native child request link: %s', result.get('status'))
        elif update.get('sessionUpdate') == 'tool_call_update' and update.get('status') in {'completed', 'failed'} \
                and close is not None:
            result = close(cache, row['ticket'], status=update['status'], **args)
            if result.get('status')=='REQUEST_CLOSED':
                self.native_child_calls.pop(update['toolCallId'],None)
            logger.info('Native child request terminal: %s', result.get('status'))


    def note(self, update: dict) -> None:
        if not self.engine_dir or not self.session_id or not self.provider_session_id or not isinstance(update, dict):
            return
        kind = update.get('sessionUpdate')
        call_id = update.get('toolCallId')
        if kind not in {'tool_call', 'tool_call_update'} or not isinstance(call_id, str) or not call_id:
            return
        try:
            doors = _dispatch_doors(self.engine_dir)
            if doors.observe_agent_start is None:
                return  # an older directory engine has no lifecycle ingress
            core = importlib.import_module('lib.engine_core')
            cache, index = _latest_cache_for_session(self.engine_dir, self.session_id)
            if doors.dispatches_nodes(index) or self.native_calls or self.polls:
                self._note_native(core, doors, update, cache)
                return
            raw = update.get('rawInput')
            if call_id not in self.calls and isinstance(raw, dict):
                prompt = raw.get('prompt')
                if not isinstance(prompt, str) or raw.get('run_in_background', False) is not False:
                    return
                if cache is None or (index.get('dispatch') or {}).get('execution_semantics') != 2:
                    return
                bound = doors.observe_agent_start(cache, hashlib.sha256(prompt.encode()).hexdigest(),
                    session_id=self.provider_session_id, tool_call_id=call_id, event_id=uuid.uuid4().hex,
                    at=datetime.now(timezone.utc).isoformat())
                if bound['status'] != 'START_BOUND':
                    return
                self.calls[call_id] = (cache, bound['ticket'])
            if call_id in self.calls and update.get('status') in {'completed', 'failed'}:
                cache, ticket = self.calls[call_id]
                result = doors.observe_agent_return(cache, ticket, session_id=self.provider_session_id,
                    tool_call_id=call_id, event_id=uuid.uuid4().hex, at=datetime.now(timezone.utc).isoformat(),
                    status=update['status'])
                self._publication_return(core, cache, ticket, result)
                self.calls.pop(call_id, None)
        except Exception as exc:
            # Lifecycle evidence must fail closed without interrupting or rewriting the text stream.
            logger.warning('Agent lifecycle event unavailable: %s', type(exc).__name__)


def _agent_return_observation(row: dict, body: dict) -> dict:
    """Negative result classification inside an already-bound terminal tool event."""
    content = body.get('content')
    texts = [p.get('text', '') for p in content if isinstance(p, dict) and isinstance(p.get('text'), str)] if isinstance(content, list) else []
    if not texts:
        output = (body.get('task') or {}).get('output', body.get('output'))
        if isinstance(output, str):
            texts = [output]
    text = '\n'.join(texts)
    early = text.lstrip().startswith('Agent terminated early due to an API error') and 'did NOT finish' in text[:2048]
    start = row.get('started_clock')
    return dict(classification='provider_early_termination' if early else 'tool_terminal',
        response_chars=len(text) if texts else None, response_bytes=len(text.encode('utf-8')) if texts else None,
        host_elapsed_ms=max(0, round((time.monotonic()-start)*1000)) if isinstance(start, (int, float)) else None,
        basis='host_tool_event_interval_not_model_or_provider_latency')


# alpha.44 (04 series doc 84): the texts this host captures from the model's visible stream and hands to the engine.
# The agent bootstrap passes them to prepare_execution_context(host_fences=...) so the engine's STREAM rule matches this host.
HOST_FENCES = ("report", "message", "explain", "answer", "gate")   # alpha.45: + the gate text (question / explanation / advice / closing)


def host_text_name(kind: str, node_id: str) -> str:
    """doc 62 A5 / alpha.44: the file a streamed text is written to — the same rule as engine_core.host_text_name."""
    local = re.sub(r"[^A-Za-z0-9_.\-]", "_", node_id.rsplit("/", 1)[-1])[:100]
    return f"_host_{kind}.{local}.txt"


def host_report_name(node_id: str) -> str:
    """doc 62 A5: the file a streamed Report is written to."""
    return host_text_name("report", node_id)


def write_host_text(agent_name: str, session_id: str, kind: str, node_id: str, text: str) -> Path | None:
    """doc 62 A5 / alpha.44: write a node's streamed text beside the session's latest engine cache, atomically; None without an
    engine, a cache, or for an unknown kind. node_commit reads it when the payload carries the field's \"@host\" marker."""
    engine_dir = engine_dir_for(agent_name)
    if engine_dir is None or kind not in HOST_FENCES or not session_id or not node_id or not text.strip():
        return None
    cache_dir, _index = _latest_cache_for_session(engine_dir, str(session_id))
    if cache_dir is None:
        return None
    path = cache_dir / host_text_name(kind, node_id)
    if kind == "message":
        text = _join_message_fences(path, _index, node_id, text)   # alpha.95 (doc 224): several fences of one visit make one message
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return path


def _visit_ready_at(index: dict, node_id: str) -> float | None:
    """When the node's current visit was served (engine index nodes[<id>].ready_at), as an epoch; None when unknown."""
    nodes = index.get("nodes") if isinstance(index, dict) else None
    if not isinstance(nodes, dict):
        return None
    entry = nodes.get(node_id)
    if entry is None:
        local = node_id.rsplit("/", 1)[-1]
        entry = next((v for k, v in nodes.items() if k.rsplit("/", 1)[-1] == local), None)
    stamp = entry.get("ready_at") if isinstance(entry, dict) else None
    if not isinstance(stamp, str):
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _plain(text: str) -> str:
    """a line without Markdown emphasis / code marks and with whitespace runs collapsed - what two spellings of one item share"""
    return re.sub(r"[*_`#>]+", "", re.sub(r"\s+", " ", text)).strip()


def _same_item(old: str, new: str) -> bool:
    """alpha.95 (doc 224, cache 51): a re-streamed item may differ from its first stream by emphasis or a small edit (the corrected
    continuity line lost its bold) - the same first line without marks, or a near-identical body, is the same item, not a new one.
    Both rules need a comparable length (alpha.96, doc 228): in production cache 13 a 163-character gate preface and the 2,555-character
    post-gate text shared their first line and the preface was replaced; texts that far apart in size are two items."""
    if not old or not new or not 0.5 < len(new) / max(len(old), 1) < 2.0:
        return False
    old_first = next((_plain(line) for line in old.splitlines() if line.strip()), "")
    new_first = next((_plain(line) for line in new.splitlines() if line.strip()), "")
    if old_first and old_first == new_first:
        return True
    matcher = difflib.SequenceMatcher(None, _plain(old), _plain(new))
    return matcher.quick_ratio() >= 0.8 and matcher.ratio() >= 0.8


def _join_message_fences(path: Path, index: dict, node_id: str, text: str) -> str:
    """alpha.95 (04 series doc 224): the User Message may arrive as several `:::message` fences in one visit (isolated cache 48
    streamed the advice, then the disclaimer; overwriting kept only the last). The fences written since the visit was served are kept
    in <file>.fences.json; a new fence is appended, the same fence again is kept once, and a fence that repeats an existing fence's first
    line (the same item streamed again) replaces it. The .txt the engine reads is their join, blank line between. A file older than the
    visit's serve is an earlier occurrence's text (alpha.68) and is replaced; without a serve time the writer overwrites as before."""
    side = path.with_name(path.name + ".fences.json")
    new = text.strip("\n")
    ready = _visit_ready_at(index, node_id)
    fences: list[str] = []
    try:
        if ready is not None and path.exists() and path.stat().st_mtime >= ready - 1.0:
            if side.exists() and side.stat().st_mtime >= ready - 1.0:
                loaded = json.loads(side.read_text(encoding="utf-8"))
                fences = [f for f in loaded if isinstance(f, str) and f.strip()]
            elif path.read_text(encoding="utf-8").strip():
                fences = [path.read_text(encoding="utf-8").strip("\n")]
    except (OSError, ValueError):
        fences = []
    if new in fences:
        pass
    else:
        same = next((i for i, f in enumerate(fences) if _same_item(f, new)), None)
        if same is not None:   # the same item streamed again (a correction after a refusal): the later text is the one that counts
            fences[same] = new
        else:
            fences.append(new)
    try:
        side.write_text(json.dumps(fences, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return "\n\n".join(fences) + "\n"


def write_host_report(agent_name: str, session_id: str, node_id: str, text: str) -> Path | None:
    """doc 62 A5: the Report fence."""
    return write_host_text(agent_name, session_id, "report", node_id, text)


def record_turn_timeline(agent_name: str, session_id: str, tally: dict) -> Path | None:
    """doc 59 C: append one turn's timeline (phases of thought / text / tool with timestamps and characters) to the
    `turns` list of the session's latest engine cache `_host_lifecycle.json`. Skipped when the agent has no engine, the
    session has no cache, or the cache stopped changing well before the turn began (a chat turn without an engine run)."""
    engine_dir = engine_dir_for(agent_name)
    if engine_dir is None or not session_id or not isinstance(tally, dict):
        return None
    tools = str(program_directory(engine_dir) / "python_tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    prepare = importlib.import_module("prepare_cache")
    cache_dir, index = _latest_cache_for_session(engine_dir, str(session_id))
    if cache_dir is None:
        return None
    try:
        updated = datetime.fromisoformat(str(index.get("updated_at") or "").replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        updated = None
    started = float(tally.get("started_at") or 0)
    if updated is not None and started and updated < started - 120:
        return None   # the cache belongs to an earlier run: this turn did not touch the engine
    lifecycle = prepare._read_lifecycle(cache_dir)
    turns = [t for t in (lifecycle.get("turns") or []) if isinstance(t, dict) and t.get("turn") != tally.get("turn")]
    turns.append(tally)
    prepare._write_lifecycle(cache_dir, turns=turns[-50:])
    return cache_dir


def _engine_functional_outcome(cache_dir: Path) -> dict[str, object]:
    index = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8-sig"))
    cache_status = str(index.get("status") or "").lower()
    declared = str(index.get("functional_execution_status") or "").upper()
    try:
        stop=json.loads((cache_dir/'_host_lifecycle.json').read_bytes()).get('stop') or {}
    except (OSError,ValueError):
        stop={}
    if cache_status in {"failed", "abandoned", "cancelled"}:
        status = FunctionalStatus.FAIL
    elif cache_status == "waiting_user" or (stop.get('state')=='GATED' and (stop.get('gate') or {}).get('source') in ('supply_doubt','restart_doubt','execution_doubt')):
        status = FunctionalStatus.WAITING_USER
    else:
        try:
            status = FunctionalStatus(declared)
        except ValueError:
            status = (
                FunctionalStatus.DEGRADED
                if cache_status == "completed" and index.get("failure_code")
                else FunctionalStatus.UNVERIFIED
            )
    error = index.get("failure_code")
    if not isinstance(error, str) or not error:
        error = index.get("terminal_reason") if status is FunctionalStatus.FAIL else None
    if not isinstance(error, str) or not error:
        error = "ENGINE_FUNCTIONAL_FAILURE" if status is FunctionalStatus.FAIL else None
    return {
        "functional_status": status.value,
        "functional_error_code": error,
        "cache_name": cache_dir.name,
        "engine_version": index.get("engine_version"),
        "trace_id": index.get("trace_id"),
        "provenance_owner": "execute_engine_after_agent_callback",
    }


def interrupted_engine_outcome(agent_name,session_id,since):
    """Read current machine state after transport failure; never turn RPC failure into success."""
    root=engine_dir_for(agent_name)
    if root is None:
        return None
    cache,index=_latest_cache_for_session(root,session_id)
    if cache is None:
        return None
    try:
        life=json.loads((cache/'_host_lifecycle.json').read_bytes())
    except (OSError,ValueError):
        life={}
    stamp=max(str(index.get('updated_at') or ''),str(life.get('last_turn_at') or ''),str(((life.get('stop') or {}).get('gate') or {}).get('opened_at') or ''))
    try:
        if datetime.fromisoformat(str(stamp).replace('Z','+00:00')).timestamp()<since:
            return None
    except (TypeError,ValueError):
        return None
    result=_engine_functional_outcome(cache)
    result['provenance_owner']='execute_engine_recovery_checkpoint'
    return result


def _run_started_at(cache_dir: Path) -> float | None:
    """Epoch of this run's start, used to bound the observation to this run.

    One session can hold several runs, so a later run must not observe the
    previous one's text. Returns None when the stamp is missing or unparsable,
    and the caller then falls back to the current invocation only.
    """
    try:
        index = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    started = index.get("started_at") if isinstance(index, dict) else None
    if not isinstance(started, str) or not started:
        return None
    try:
        return datetime.fromisoformat(started.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


# alpha.105 (04 series doc 259, spec §2.6 / §2.7): the host supply waiter, set by api_server once per process; the recovery
# callback (a hold / wait decision) and the question shortcut (a human authorization) schedule a cache on it.
_SUPPLY_WAITER = None


def set_supply_waiter(waiter) -> None:
    """Register the process' SupplyWaiter (None clears it)."""
    global _SUPPLY_WAITER
    _SUPPLY_WAITER = waiter


def release_supply_waiter(waiter) -> None:
    """Clear the process' SupplyWaiter if it is still ``waiter`` (an app's shutdown handler, 04 series doc 262 review finding 3): the
    slot is process-global and every create_app overwrites it, so a later app's waiter survives an earlier app's shutdown."""
    global _SUPPLY_WAITER
    if _SUPPLY_WAITER is waiter:
        _SUPPLY_WAITER = None


def _resume_interrupted_mode(prepare) -> bool:
    try:
        reader = getattr(prepare, 'resume_interrupted_policy', None)
        if reader is None:
            return bool(prepare.resume_interrupted_enabled())
        policy = reader()
        if not isinstance(policy, dict) or type(policy.get('enabled')) is not bool:
            raise ValueError('invalid Engine resume policy')
        if policy.get('source') in ('invalid_env', 'policy_read_error'):
            logger.warning('Engine automatic resume disabled: %s', policy['source'])
        return policy['enabled']
    except Exception as exc:
        logger.warning('Engine automatic resume disabled after policy read failure: %s', type(exc).__name__)
        return False


def build_engine_recovery_callback(engine_dir: Path | str, agent_name: str | None = None):
    checkpoint = importlib.import_module("checkpoint_recovery")
    prepare = importlib.import_module("prepare_cache")
    root = Path(engine_dir).resolve()
    takes_mode = "resume_mode" in inspect.signature(checkpoint.handle_runner_recovery).parameters   # an alpha.104 engine has no such parameter

    def callback(request):
        from .engine_identity import cache_user_matches, current_owner
        sid = str(getattr(request, 'session_id', '') or '')
        scoped = current_owner(sid)
        if scoped is not None:
            # Native recovery selects by SID itself: verify the same latest target,
            # not an older cache selected by a user-filtered Host lookup.
            latest = prepare.latest_cache_for_session(root / '.execution_cache', sid)
            if latest is not None and not cache_user_matches(Path(latest), sid, scoped[0], legacy_users=scoped[2], app_name=scoped[3]):
                return RecoveryDecision(action='stop', reason='ENGINE_SESSION_OWNERSHIP_CONFLICT')
        mode = _resume_interrupted_mode(prepare)
        if root.name == SOULRUN_DATA_DIRNAME:
            from soulrun import host
            result = host.runner_recovery(request, soulrun_cache_dir=root, resume_mode=mode)
        else:
            result = checkpoint.handle_runner_recovery(root, request, resume_mode=mode) if takes_mode else checkpoint.handle_runner_recovery(root, request)
        action = result.get("action")
        if action not in {"resume", "stop", "completed", "ask", "hold", "wait"}:
            action = "stop"
        decision = RecoveryDecision(
            action=action,
            reason=str(result.get("reason") or "engine_recovery_invalid_result"),
            failure_point_id=result.get("failure_point_id"),
            recovery_token=result.get("recovery_token"),
            attempt=int(result.get("attempt") or 0),
            max_attempts=int(result.get("max_attempts") or 3),
            delay_seconds=max(0.0, float(result.get("delay_seconds") or 0.0)),
            prompt=str(result.get("prompt") or ""),
            question_id=result.get("question_id") or None,
            public_text=str(result.get("public_text") or ""),
            next_probe_seconds=(float(result["next_probe_seconds"]) if result.get("next_probe_seconds") is not None else None),
            supply=result.get("supply") if isinstance(result.get("supply"), dict) else None,
        )
        # spec §2.2: a mode-true wait (the record was just written) and a hold produced by a human-turn re-entry, the mode-true H3
        # re-entry or the mid-run probe reach the waiter here; the waiter's own probes need no call (its loop re-reads next_at)
        if decision.action in ("hold", "wait") and decision.next_probe_seconds is not None and _SUPPLY_WAITER is not None:
            try:
                cache_dir = checkpoint.find_cache_dir(root, str(getattr(request, "session_id", "") or ""), include_terminal=False)
                if cache_dir is not None:
                    _SUPPLY_WAITER.schedule(agent_name or "", cache_dir)
            except Exception as exc:  # noqa: BLE001 - the waiter is a convenience; the decision stands without it
                logger.warning("supply waiter could not be scheduled after a %s decision: %s",
                               decision.action, public_exception_summary(exc))
        return decision

    return callback


def _last_user_text(session, invocation_id: str | None, *, allow_synthetic: bool = False) -> str:
    """The text of the last non-synthetic user event of the session (of this invocation when its id is known) - the runner
    appended it before the agent ran; "" when there is none. Trusted probe callers may include their synthetic input;
    this never changes the separately supplied human_turn authority."""
    for event in reversed(tuple(getattr(session, "events", ()) or ())):
        if getattr(event, "author", None) != "user" or (getattr(event, "synthetic", False) and not allow_synthetic):
            continue
        if invocation_id and getattr(event, "invocation_id", None) != invocation_id:
            continue
        if getattr(event, "internal", False) or getattr(event, "partial", False):
            continue
        parts = getattr(getattr(event, "content", None), "parts", None) or ()
        text = "".join(str(getattr(p, "text", "") or "") for p in parts)
        if text.strip():
            return text
    return ""


def _mark_saved_machine_menu_delivered(cache_dir: Path, session, invocation_id, agent_name):
    """Observe a committed earlier menu only when an undelivered machine gate is answered."""
    stop_state = importlib.import_module('lib.stop_state')
    stop_flow = importlib.import_module('lib.stop_flow')
    index = stop_state.read_index_plain(cache_dir) or {}
    life = stop_flow.read_lifecycle(cache_dir)
    stop = life.get('stop') or {}
    gate = stop.get('gate') or {}
    if stop.get('state') != 'GATED' or gate.get('source') not in stop_state.QUESTION_SOURCES or gate.get('delivered_at'):
        return None
    session_id, user_id = getattr(session, 'id', None), getattr(session, 'user_id', None)
    if not session_id or not user_id or life.get('user_id') != user_id \
            or life.get('session_id') != index.get('session_id') or session_id != life.get('session_id') \
            or not life.get('trace_id') or life.get('trace_id') != index.get('trace_id'):
        return None
    core = importlib.import_module('lib.engine_core')
    try:
        core.program_guard.assert_run_version(index)
    except core.EngineError as exc:
        if exc.code == 'RUN_ENGINE_VERSION_MISMATCH':
            return None
        raise
    events = tuple(getattr(session, 'events', ()) or ())
    users = [(n, e) for n, e in enumerate(events) if getattr(e, 'author', None) == 'user'
             and getattr(e, 'invocation_id', None) == invocation_id and getattr(e, 'id', None)
             and not getattr(e, 'synthetic', False) and not getattr(e, 'internal', False)]
    if len(users) != 1 or not gate.get('question_id'):
        return None
    position, human = users[0]
    try:
        opened = datetime.fromisoformat(gate['opened_at'].replace('Z', '+00:00'))
        if opened.tzinfo is None:
            return None
        since, until = opened.timestamp(), float(human.timestamp)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    path = cache_dir / '_public' / f"menu.{gate['question_id']}.txt"
    try:
        menu = path.read_text('utf-8')
    except FileNotFoundError:
        return None  # The Engine may rebuild a missing menu; this is not delivery evidence.
    refs = _current_menu_refs(cache_dir, gate['question_id'])
    if not refs:
        return None
    for event in reversed(events[:position]):
        if getattr(event, 'author', None) != agent_name or not getattr(event, 'id', None) \
                or any(getattr(event, flag, False) for flag in ('partial', 'internal', 'synthetic')) \
                or not is_final_response_payload(event):
            continue
        try:
            if not since <= float(event.timestamp) <= until:
                continue
        except (TypeError, ValueError, AttributeError):
            continue
        parts = getattr(getattr(event, 'content', None), 'parts', ()) or ()
        if any(getattr(p, 'thought', False) for p in parts):
            continue
        text = ''.join(str(getattr(p, 'text', '') or '') for p in parts)
        if text not in (menu, *refs):
            continue
        return stop_flow.mark_stop_menu_delivered(cache_dir, stop['stop_id'], question_id=gate['question_id'],
            event_id=event.id, session_id=session_id, trace_id=life['trace_id'])
    return None


def build_engine_question_callback(engine_dir: Path | str, agent_name: str):
    """alpha.105 (04 series doc 259): a human message that answers an open supply / restart question, or arrives during an authorized
    supply wait, is answered by the HOST without a model call - the model may be exactly what is unavailable. None (let the turn run)
    for other messages/machine turns. A failed answer to a verified bound machine gate returns a persistence notice,
    not a new model task. Other unbound errors keep the historical None behavior."""
    checkpoint = importlib.import_module("checkpoint_recovery")
    root = Path(engine_dir).resolve()

    async def callback(ctx) -> Content | None:
        try:
            supply_flow = importlib.import_module("lib.supply_flow")
            stop_flow = importlib.import_module("lib.stop_flow")
        except ImportError:
            return None
        session = getattr(ctx, "session", None)
        session_id = getattr(session, "id", None) if session else None
        if not session_id:
            return None
        if getattr(ctx, "engine_reentry_source", None) in ("supply_probe", "engine_recovery"):
            return None
        context = dict(getattr(getattr(ctx, "run_config", None), "context", None) or {})
        human_turn = getattr(ctx, "human_turn", False) is True
        message = _last_user_text(session, getattr(ctx, "invocation_id", None))
        if message.lstrip().startswith("[EXECUTE ENGINE RECOVERY]"):
            return Content(role="model", parts=[Part(text="ENGINE_RECOVERY_INPUT_REQUIRED: only the Host can supply a recovery prompt.")])
        try:
            cache_dir = checkpoint.find_cache_dir(root, str(session_id), include_terminal=False)
        except Exception:  # noqa: BLE001
            return None
        if cache_dir is None:
            if root.name in (ENGINE_DIRNAME, SOULRUN_DATA_DIRNAME):
                old_path, old_index = _latest_cache_for_session(root, str(session_id), include_legacy=True)
                if old_path is not None and old_path.parent.parent != root and old_index.get('run_state') in ('RUNNING', 'WAITING_USER'):
                    render = importlib.import_module('lib.render')
                    language = old_index.get('user_language')
                    notice = ('历史运行仅供只读查看，不能由 soulrun_aiap V1.0.0 续跑或代答旧门。原缓存及授权保持不变；需要执行新任务时，请新建会话。' if language == 'zh' else
                              'READ_ONLY: this predecessor run cannot be resumed or answered by soulrun_aiap V1.0.0. Its cache and authority remain unchanged. Start a new session for new work.')
                    return Content(role='model', parts=[Part(text=render.robot_frame(notice, language))])
            return None
        from .engine_identity import cache_user_matches, current_owner
        scoped = current_owner(str(session_id))
        user = getattr(session, 'user_id', None)
        life_user = stop_flow.read_lifecycle(cache_dir).get('user_id')
        if user and (life_user or scoped) and not cache_user_matches(cache_dir, str(session_id), str(user), legacy_users=scoped[2] if scoped else None, app_name=scoped[3] if scoped else None):
            return Content(role='model', parts=[Part(text="ENGINE_SESSION_OWNERSHIP_CONFLICT: this cache is not owned by the current Host session.")])
        if not human_turn:
            stop_state = importlib.import_module("lib.stop_state")
            status = stop_state.stop_status(cache_dir)
            index = stop_state.read_index_plain(cache_dir) or {}
            if (status.get("open") and status.get("state") == "GATED") or index.get("run_state") == "WAITING_USER":
                notice = ("HUMAN_REPLY_REQUIRED：请从当前会话的交互入口回答。" if index.get("user_language") == "zh" else
                          "HUMAN_REPLY_REQUIRED: answer through an interactive entry point for this session.")
                return Content(role="model", parts=[Part(text=notice)])
            return None
        if not message:
            return None
        host = {"origin_channel": str(context.get("channel") or ""), "requested_model": getattr(getattr(ctx, "agent", None), "model", None),
                "fences": None, "tools": None, "user_id": user, "origin_type": context.get("type")}
        try:
            gate = (stop_flow.read_lifecycle(cache_dir).get('stop') or {}).get('gate') or {}
            if gate and gate.get('delivered_at') is None and gate.get('source') in importlib.import_module('lib.stop_state').QUESTION_SOURCES:
                if user:
                    delivered = _mark_saved_machine_menu_delivered(cache_dir, session, getattr(ctx, 'invocation_id', None), agent_name)
                    if delivered and delivered.get('status') not in ('DELIVERED', 'ALREADY_DELIVERED'):
                        zh = (importlib.import_module('lib.stop_state').read_index_plain(cache_dir) or {}).get('user_language') == 'zh'
                        text = ('题面与当前门状态不一致，未采纳本次回答。请查看当前运行状态；原回答保留，不作为普通新任务执行。' if zh else
                                'The menu no longer matches the current gate. This answer was not accepted. Check the run state; the reply is preserved and is not a new task.')
                        return Content(role='model', parts=[Part(text=text)])
            answer = supply_flow.host_answer(cache_dir, message, host=host, host_turn_id=getattr(ctx, "invocation_id", None), human_turn=True)
        except Exception as exc:  # noqa: BLE001 - never break the turn
            logger.warning("engine question shortcut failed for cache %s: %s",
                           cache_dir.name, public_exception_summary(exc))
            try:
                life=stop_flow.read_lifecycle(cache_dir)
                stop=life.get('stop') or {}
                if not stop:
                    permit=life.get('fault_reentry') or {}
                    stop=next((s for s in reversed(life.get('stops') or [])
                        if (s.get('gate') or {}).get('question_id')==permit.get('question_id')),{})
                gate=stop.get('gate') or {}
                stop_state=importlib.import_module('lib.stop_state')
                index=__import__('json').loads((cache_dir/'_index.json').read_bytes())
                if gate.get('source') in stop_state.QUESTION_SOURCES \
                        and life.get('session_id')==index.get('session_id')==str(session_id) and life.get('trace_id')==index.get('trace_id'):
                    zh=index.get('user_language')=='zh'
                    text=('本次回答的完整持久化未能确认，执行仍暂停。请先查看门的已记录答案；只有仍未记录时才重答。原回答已保留在会话中，不会作为普通新任务执行。' if zh else
                          'Full persistence of this answer could not be confirmed; execution remains paused. Check the recorded answer and reply again only if unrecorded. The original reply remains in the conversation and is not executed as a new task.')
                    if not life.get('stop') and gate.get('state')=='ANSWERED' and (life.get('fault_reentry') or {}).get('state')=='AUTHORIZED_ONE_ROUND':
                        text=('回答与一次恢复授权已经保存，但宿主状态投影未完成；可重送同一选择补齐投影，不会增发授权。原回答仍在会话中，不会作为普通新任务执行。' if zh else
                              'The answer and one recovery authorization are saved, but host projection is incomplete. Resending the same choice may complete projection without another authorization. The original reply is not treated as a new task.')
                    elif gate.get('question_id'):
                        try:
                            (cache_dir/'_public'/f"menu.{gate['question_id']}.txt").read_text('utf-8')
                        except (OSError, UnicodeError):
                            text=('当前问题的题面文件暂时无法读取或恢复，执行仍暂停。答案的完整持久化未能确认，请保留现场并查看门的记录；重复回答不能修复文件故障。原回答已保留在会话中，不会作为普通新任务执行。需要结束时，可使用引擎视图中的“结束这一场”。' if zh else
                                  'The current menu file cannot be read or restored; execution remains paused. Full answer persistence is unconfirmed. Preserve the scene and check the gate record; repeated replies cannot repair a file fault. The original reply is saved in the conversation and is not a new task. To end this run, use "End this run" in the Engine view.')
                    return Content(role='model',parts=[Part(text=text)])
            except Exception:
                pass
            return None
        if not answer:
            if gate.get('question_id') and gate.get('source') in importlib.import_module('lib.stop_state').QUESTION_SOURCES:
                life = stop_flow.read_lifecycle(cache_dir)
                current = (life.get('stop') or {}).get('gate') or {}
                index = importlib.import_module('lib.stop_state').read_index_plain(cache_dir) or {}
                if life.get('session_id') == index.get('session_id') == str(session_id) and life.get('trace_id') == index.get('trace_id') \
                        and current.get('question_id') != gate['question_id']:
                    return Content(role='model', parts=[Part(text=(
                        '题面与当前门状态不一致，未采纳本次回答。请查看当前运行状态；原回答保留，不作为普通新任务执行。' if index.get('user_language') == 'zh' else
                        'The menu no longer matches the current gate. This answer was not accepted. Check the run state; the reply is preserved and is not a new task.'))])
            return None
        # A shortcut never stamps its new Content; the next answer observes the saved menu.
        if answer.get("kind") in ("authorized", "reauthorized", "noted"):
            waiter = _SUPPLY_WAITER
            if waiter is not None:
                waiter.schedule(agent_name, cache_dir, probe_now=bool(answer.get("probe_now")))   # wake the waiter; it re-reads probe.next_at
        logger.info("engine question answered by the host for cache %s: %s", cache_dir.name, answer.get("kind"))
        return Content(role="model", parts=[Part(text=str(answer.get("reply") or ""))])

    return callback


def _legacy_d1_callback(engine_dir: Path | str):
    """D1 (04 series doc 38 §3.1), kept verbatim for an engine without lib.stop_flow (alpha.102 / alpha.103): close the
    engine run of a host run the human cancelled.

    The host knows only the session; the engine cache is located the way the after-agent observer locates it
    (the session's latest non-terminal cache). Identity: _index.json and _host_lifecycle.json, both written by the
    engine when the cache was created, must agree on session_id and trace_id and the session must be the cancelled
    one; otherwise nothing is written and the mismatch is logged. terminate_run is idempotent (a terminal run is
    reported, never rewritten); committed nodes stay as they are; a waiting gate is retired, never answered.
    The callback never raises: reconciliation must not mask the host's own cancel bookkeeping.
    """
    checkpoint = importlib.import_module("checkpoint_recovery")
    prepare = importlib.import_module("prepare_cache")
    core = importlib.import_module("lib.engine_core")
    run_store = importlib.import_module("lib.run_store")
    root = Path(engine_dir).resolve()

    def callback(*, session_id, run_id, error_code, user_id=None, app_name=None, **_ignored) -> dict:
        outcome = {"action": "skipped", "reason": None, "cache_dir": None, "run_id": run_id, "run_state": None}
        if not session_id:
            outcome["reason"] = "no session id"
            return outcome
        try:
            cache_dir = checkpoint.find_cache_dir(root, str(session_id), include_terminal=False)
        except Exception as exc:  # noqa: BLE001 - a broken cache root must not raise into the cancel path
            outcome["reason"] = f"cache lookup failed: {type(exc).__name__}"
            logger.warning("engine cancel reconciliation skipped for run %s: %s",
                           opaque_runtime_ref(run_id), outcome["reason"])
            return outcome
        if cache_dir is None:
            outcome["reason"] = "no non-terminal engine cache for the session"
            return outcome
        outcome["cache_dir"] = str(cache_dir)
        try:
            index = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            outcome["reason"] = f"index unreadable: {type(exc).__name__}"
            logger.warning("engine cancel reconciliation skipped for run %s (cache %s): %s",
                           opaque_runtime_ref(run_id), cache_dir.name, outcome["reason"])
            return outcome
        lifecycle = prepare._read_lifecycle(cache_dir)
        from .engine_identity import cache_user_matches
        if user_id is not None and not cache_user_matches(cache_dir, str(session_id), str(user_id), app_name=app_name):
            outcome.update(action="identity_mismatch", reason="Host user does not own the Engine cache")
            return outcome
        identity = {"index_session": index.get("session_id"), "lifecycle_session": lifecycle.get("session_id"),
                    "index_trace": index.get("trace_id"), "lifecycle_trace": lifecycle.get("trace_id")}
        if not (identity["index_session"] == identity["lifecycle_session"] == str(session_id)
                and identity["index_trace"] and identity["index_trace"] == identity["lifecycle_trace"]):
            outcome.update(action="identity_mismatch", reason=identity)
            logger.warning("engine cancel reconciliation refused for run %s (cache %s): identity mismatch",
                           opaque_runtime_ref(run_id), cache_dir.name)
            return outcome
        reason = str(error_code or "RUN_CANCELLED")
        try:
            result = core.terminate_run(cache_dir, kind="human_termination", by="host", reason=reason)
        except Exception as exc:  # noqa: BLE001 - never raise into the cancel path
            outcome.update(action="error", reason=f"terminate_run failed: {type(exc).__name__}")
            logger.error("engine cancel reconciliation failed for run %s (cache %s): %s",
                         opaque_runtime_ref(run_id), cache_dir.name, outcome["reason"])
            return outcome
        outcome.update(action=result.get("status"), run_state=result.get("run_state"))
        if result.get("status") == "TERMINATED":
            prepare._write_lifecycle(cache_dir, reconciled_at=run_store.now_iso(), reconciled_by="host",
                                     reconciled_run_id=run_id, reconciled_reason=reason)
        return outcome

    return callback


def build_engine_cancel_callback(engine_dir: Path | str):
    """alpha.104 (04 series doc 256 H1, doc 255 final_plan §4.1 H1): a human Stop marks the engine run stopped and keeps it
    resumable; the run is never terminated by the host any more.

    The session's LATEST cache is the one stopped (never an older run); a terminal latest run is skipped. Identity: _index.json
    and _host_lifecycle.json must agree on session_id and trace_id and the session must be the stopped one (the D1 check,
    unchanged). The write is lib.stop_flow.mark_stop (lifecycle only, idempotent per host run id). The outcome's
    rotate_provider_session is true only for STOPPED / ALREADY_STOPPED / RESTOPPED, so run_manager forgets the killed CLI
    transcript before the next turn; skipped, identity_mismatch and error never rotate. on_stop_request is the same callback
    with phase="request", called by run_manager before task.cancel(). An engine without lib.stop_flow (alpha.102 / alpha.103)
    gets the legacy D1 callback verbatim. The callback never raises: the mark must not mask the host's own cancel bookkeeping.
    """
    try:
        stop_flow = importlib.import_module("lib.stop_flow")
    except ImportError:
        stop_flow = None
    if stop_flow is None or not hasattr(stop_flow, "mark_stop"):
        legacy = _legacy_d1_callback(engine_dir)
        legacy.on_stop_request = None
        legacy.stop_capable = False
        return legacy
    prepare = importlib.import_module("prepare_cache")
    root = Path(engine_dir).resolve()

    def callback(*, session_id, run_id, error_code, user_id=None, app_name=None, phase="reconcile", **_ignored) -> dict:
        outcome = {"action": "skipped", "reason": None, "cache_dir": None, "run_id": run_id, "run_state": None,
                   "stop_id": None, "rotate_provider_session": False, "phase": phase}
        if not session_id:
            outcome["reason"] = "no session id"
            return outcome
        try:
            cache_dir, index = _latest_cache_for_session(root, str(session_id))   # the LATEST cache, terminal or not; never an older run
        except Exception as exc:  # noqa: BLE001 - a broken cache root must not raise into the cancel path
            outcome["reason"] = f"cache lookup failed: {type(exc).__name__}"
            logger.warning("engine stop mark skipped for run %s: %s",
                           opaque_runtime_ref(run_id), outcome["reason"])
            return outcome
        if cache_dir is None:
            outcome["reason"] = "no engine cache for the session"
            return outcome
        outcome["cache_dir"] = str(cache_dir)
        if index.get("run_state") not in ("RUNNING", "WAITING_USER"):
            outcome.update(reason="run already terminal", run_state=index.get("run_state"))
            return outcome
        lifecycle = prepare._read_lifecycle(cache_dir)
        from .engine_identity import cache_user_matches
        if user_id is not None and not cache_user_matches(cache_dir, str(session_id), str(user_id), app_name=app_name):
            outcome.update(action="identity_mismatch", reason="Host user does not own the Engine cache")
            return outcome
        identity = {"index_session": index.get("session_id"), "lifecycle_session": lifecycle.get("session_id"),
                    "index_trace": index.get("trace_id"), "lifecycle_trace": lifecycle.get("trace_id")}
        if not (identity["index_session"] == identity["lifecycle_session"] == str(session_id)
                and identity["index_trace"] and identity["index_trace"] == identity["lifecycle_trace"]):
            outcome.update(action="identity_mismatch", reason=identity)
            logger.warning("engine stop mark refused for run %s (cache %s): identity mismatch",
                           opaque_runtime_ref(run_id), cache_dir.name)
            return outcome
        try:
            result = stop_flow.mark_stop(cache_dir, run_id, str(error_code or "RUN_CANCELLED"), phase)
        except Exception as exc:  # noqa: BLE001 - never raise into the cancel path
            outcome.update(action="error", reason=f"mark_stop failed: {type(exc).__name__}")
            logger.error("engine stop mark failed for run %s (cache %s): %s",
                         opaque_runtime_ref(run_id), cache_dir.name, outcome["reason"])
            return outcome
        outcome.update(action=result["action"], run_state=result.get("run_state"), stop_id=result.get("stop_id"),
                       reason=result.get("reason"),
                       rotate_provider_session=result["action"] in ("STOPPED", "ALREADY_STOPPED", "RESTOPPED"))
        return outcome

    callback.on_stop_request = lambda **kw: callback(phase="request", **kw)
    callback.stop_capable = True
    return callback


def _now_iso() -> str:
    """The engine's now_iso() format (lib/run_store.py), comparable as a string with the lifecycle stamps."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def recovery_block_reason(cache_dir: Path, session_id: str) -> str | None:
    """Check native write authority before a recovery message or probe can leave the Host."""
    from .engine_identity import host_cache_safe

    if not host_cache_safe(cache_dir):
        return "unsafe_engine_cache"
    try:
        core = importlib.import_module("lib.engine_core")
        index = core.RunStore(cache_dir).read_index()
        if index.get("run_state") != "RUNNING" or index.get("session_id") != session_id:
            return "inactive_engine_run"
        core.program_guard.assert_run_version(index, writable=True)
    except Exception as exc:  # noqa: BLE001 - never let an unverifiable record dispatch work
        code = getattr(exc, "code", None)
        if code in ("RUN_ENGINE_VERSION_MISMATCH", "RUN_ENGINE_BUILD_MISMATCH", "RUN_ENGINE_BUILD_UNBOUND"):
            return code
        return "unverified_engine_run"
    return None


def _scan_item(agent_name: str, engine_dir: Path, cache_dir: Path, row: dict) -> dict:
    """The six keys every startup-scan work item carries (spec §2.7)."""
    return {"agent_name": agent_name, "engine_dir": str(engine_dir), "cache": cache_dir.name, "cache_dir": str(cache_dir),
            "session_id": row.get("session_id"), "user_id": row.get("user_id")}


def _current_menu_refs(cache_dir: Path, question_id: str) -> tuple[str, ...]:
    try:
        history = importlib.import_module('lib.menu_history')
    except ImportError:
        return (f"⟦engine:{cache_dir.name}/menu.{question_id}.txt⟧",)
    try:
        return history.current_refs(cache_dir, f'menu.{question_id}.txt')
    except (OSError, ValueError, RuntimeError):
        return ()


def _post_item(agent_name: str, engine_dir: Path, cache_dir: Path, row: dict, question_id: str, stop_id: str) -> dict:
    """A question to post (mode false, or a re-post of a question an earlier instance left undelivered)."""
    return {**_scan_item(agent_name, engine_dir, cache_dir, row), "question_id": question_id, "stop_id": stop_id,
            "ref": _current_menu_refs(cache_dir, question_id)[0]}


def _resume_item(agent_name: str, engine_dir: Path, cache_dir: Path, row: dict) -> dict:
    """A run the resumer re-enters (mode true, H3 as before)."""
    return {**_scan_item(agent_name, engine_dir, cache_dir, row), "node": row.get("node")}


def _notify_item(agent_name: str, engine_dir: Path, cache_dir: Path, row: dict, text: str) -> dict:
    """A notice the poster posts as is (mode true: the wait_expired notice of a stale probe that reached the cap)."""
    return {**_scan_item(agent_name, engine_dir, cache_dir, row), "text": text}


def _interrupted_rows(prepare, engine_dir: Path, created_before: str | None) -> list[dict]:
    """prepare.interrupted_runs with the created-at guard (spec §1.7: only caches created before this instance); an alpha.104
    engine has no created_before keyword, so the same guard is applied here on the key such a row has (started_at, pc:163-166;
    created_at is alpha.105)."""
    if created_before is None:
        return list(prepare.interrupted_runs(engine_dir))
    try:
        return list(prepare.interrupted_runs(engine_dir, created_before=created_before))
    except TypeError:
        return [r for r in prepare.interrupted_runs(engine_dir)
                if not (isinstance(r.get("created_at") or r.get("started_at"), str)
                        and (r.get("created_at") or r.get("started_at")) >= created_before)]


def own_engine_dirs(runtime, *, log: logging.Logger | None = None, what: str = "startup scan",
                    check_process_registry: bool = True) -> tuple[list[tuple[str, Path]], list[dict]]:
    """04 series doc 262 A + C (the alpha.105 production incident, doc 261): the engines a startup handler may touch are THIS app's -
    ``runtime.engine_dirs``, filled by create_app from its own agents directory - never the process registry ``_ENGINE_DIRS``
    (engine_dir_for: reference expansion, the turn-time host text / timeline writes and the stop-action routes, keyed by agent
    name; a single-app process holds the same engine there), which may hold an engine another app or a test registered in the
    same process.

    Returns ``(own, skipped)``: ``own`` as (agent_name, engine_dir) pairs; ``skipped`` as report entries of the shape
    ``{"cache": None, "agent": name, "reason": …}`` - ``foreign_engine_dir`` for an engine outside ``runtime.agents_dir`` (C) and, with
    ``check_process_registry``, for every engine of the process registry this app did not load (named for the log and the report;
    its directory is never opened); ``no_engine_registry`` when the runtime carries no ``engine_dirs`` at all (a hand-built runtime
    or an older caller: nothing is scanned, and the report says so)."""
    log = log or logger
    own: list[tuple[str, Path]] = []
    skipped: list[dict] = []
    registry = getattr(runtime, "engine_dirs", None)
    if registry is None:
        log.warning("%s: the runtime carries no engine registry (engine_dirs); no engine is scanned", what)
        skipped.append({"cache": None, "agent": None, "reason": "no_engine_registry"})
        registry = {}
    agents_dir = getattr(runtime, "agents_dir", None)
    for agent_name, engine_dir in list(dict(registry).items()):
        engine_dir = Path(engine_dir)
        if not is_own_engine_dir(engine_dir, agents_dir):
            if agents_dir is None:
                log.warning("%s: the runtime carries no agents directory (agents_dir); engine %s of agent %s cannot be verified as this app's and is skipped (doc 262 C)", what, opaque_runtime_ref(engine_dir), agent_name)
            else:
                log.warning("%s: engine %s of agent %s is not under this app's agents directory %s; skipped (doc 262 C)", what, opaque_runtime_ref(engine_dir), agent_name, opaque_runtime_ref(agents_dir))
            skipped.append({"cache": None, "agent": agent_name, "reason": "foreign_engine_dir"})
            continue
        own.append((agent_name, engine_dir))
    if check_process_registry:
        known = {Path(engine_dir) for engine_dir in dict(registry).values()}   # the runtime's own entries, the ones C skipped included (already reported)
        for agent_name, engine_dir in list(_ENGINE_DIRS.items()):
            if Path(engine_dir) not in known:
                log.warning("%s: the process registry names engine %s (agent %s) that this app did not load; not scanned (doc 262 A)", what, opaque_runtime_ref(engine_dir), agent_name)
                skipped.append({"cache": None, "agent": agent_name, "reason": "foreign_engine_dir"})
    return own, skipped


def _own_scan_item(runtime, item: dict) -> bool:
    """04 series doc 262 A: a work item of the scan is acted on only when its engine is one this app loaded (runtime.engine_dirs)."""
    registry = getattr(runtime, "engine_dirs", None) or {}
    return Path(str(item.get("engine_dir") or "")) in {Path(engine_dir) for engine_dir in dict(registry).values()}


def journal_interrupted_sessions(runtime, app_name: str, *, log: logging.Logger | None = None, user_id: str | None = None) -> tuple[dict | None, str, dict]:
    """04 series doc 262 A2 (the user's decision of 2026-09-26, "a2"): the discovery source of interrupted engine runs at host startup is
    THIS app's own session journal - the run manager's SQLite session_runs / runtime_instances - not "every RUNNING cache of the engine
    directory". A test process with an empty temporary journal can therefore never touch a production cache, wherever its registry points
    (the incident of doc 261). A2 sits on top of A / B / C (own engines only, the agents_dir guard, the registry isolation).

    Reads runtime.run_manager (store, instance_id, stale_seconds) and asks the store's read-only preview latest_session_runs_sync for the
    journal app name - runtime.cli_name when set, else the agent name: the app name runtime.session_key stamps on every host run - with the
    inputs run_manager.start() hands its stale sweep (this instance's id, now - stale_seconds), so the scan's "journal-interrupted" and the
    sweep's INTERRUPTED come from one criterion (SQLiteRunStore._owner_row_is_dead). Returns (sessions, status, latest): sessions =
    {session_id: latest-run info} of the journal-interrupted sessions (status "ok") - a session whose latest host run is already
    INTERRUPTED (RUNTIME_INTERRUPTED, SUPPLY_WAITING, SUPPLY_INTERRUPTED) or STARTING / RUNNING under a dead owner; latest = every
    session's latest run, so a skipped cache can say what the journal holds for its session. Without a run manager, a store or the
    method, or when the query raises: (None, "no_session_journal", {}) with ONE warning - the callers then skip every row, writing nothing."""
    log = log or logger
    manager = getattr(runtime, "run_manager", None)
    store = getattr(manager, "store", None)
    query = getattr(store, "latest_session_runs_sync", None)
    if manager is None or store is None or query is None:
        log.warning("engine %s: this runtime carries no session journal (run_manager / store / latest_session_runs_sync); "
                    "every RUNNING cache is left alone (doc 262 A2)", app_name)
        return None, "no_session_journal", {}
    journal_app = getattr(runtime, "cli_name", None) or app_name   # ServerRuntime.session_key: SessionKey(self.cli_name or app_name, ...)
    stale_seconds = getattr(manager, "stale_seconds", None)
    try:
        stale_before = time.time() - float(DEFAULT_RUNTIME_STALE_SECONDS if stale_seconds is None else stale_seconds)
        # the shape check is part of the query (doc 262 A2 fix log R1-2): an answer that is not {session_id: {...}} is a broken journal
        # too and ends here as no_session_journal - never as an exception out of scan_interrupted_runs_sync, whose outer try has no except
        options = {"current_instance_id": str(getattr(manager, "instance_id", "") or ""), "stale_before": stale_before}
        if user_id is not None and ('user_id' in inspect.signature(query).parameters
                                   or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in inspect.signature(query).parameters.values())):
            options['user_id'] = user_id
        latest = {str(session_id): dict(info)
                  for session_id, info in dict(query(str(journal_app), **options)).items()}
        sessions = {session_id: info for session_id, info in latest.items() if info.get("interrupted")}
    except Exception as exc:  # noqa: BLE001 - a broken journal must not fail the startup, and must not open any cache either
        log.warning("engine %s: the session journal could not be read (%s); every RUNNING cache is left alone (doc 262 A2)",
                    app_name, public_exception_summary(exc))
        return None, "no_session_journal", {}
    log.info("engine %s: the session journal of app %s holds %d interrupted session(s) among %d on record (doc 262 A2)",
             app_name, journal_app, len(sessions), len(latest))
    return sessions, "ok", latest


def journal_session_matches(sessions: dict | None, session_id, user_id) -> bool:
    """04 series doc 262 A2: True when the cache's session (_index.json session_id = the host SessionKey.session_id) is one of the
    journal-interrupted sessions and, when both the lifecycle and the journal name a user (SessionKey.user_id), the same user. False
    without a journal (sessions None), without a session id, or for a session the journal does not hold as interrupted."""
    if not sessions or not session_id:
        return False
    info = sessions.get(str(session_id))
    if info is None:
        return False
    journal_user = info.get("session_user")
    return not (user_id and journal_user and str(user_id) != str(journal_user))


def _journal_skip(agent_name: str, cache_dir: Path, row: dict, sessions: dict | None, latest: dict, *, log: logging.Logger) -> dict:
    """04 series doc 262 A2: the report entry of a RUNNING cache the scan leaves alone (nothing written) and its log line - WARNING for a
    run nobody stopped that this app's journal does not account for (the incident's shape), INFO for a stopped one (a human-stop corpse is
    normal) and for the no-journal case (journal_interrupted_sessions warned once already)."""
    session_id = row.get("session_id")
    info = (latest or {}).get(str(session_id)) if session_id else None
    say = log.info if (row.get("stopped") or sessions is None) else log.warning
    say("engine run %s (session %s, node %s) is RUNNING but %s; skipped, nothing written (doc 262 A2)%s",
        cache_dir.name, opaque_runtime_ref(session_id), row.get("node"),
        "this app has no session journal to check it against" if sessions is None else "its session is not a journal-interrupted session of this app",
        (f" - the session's latest host run is {info['status']} ({info.get('error_code')}), owner {opaque_runtime_ref(info['owner_instance_id'])} "
         f"{'dead' if info['owner_dead'] else 'alive'}") if info else "")
    return {"cache": cache_dir.name, "agent": agent_name, "session_id": session_id,
            "reason": "no_session_journal" if sessions is None else "not_in_session_journal", "journal": dict(info) if info else None}


def scan_interrupted_runs_sync(runtime, *, log: logging.Logger | None = None) -> dict:
    """alpha.105 (doc 259 §1): the cache part of the interrupted-run scan. Both modes mark; SOULBOT_RESUME_INTERRUPTED_RUNS=false opens a
    restart question per run (posted by build_startup_question_poster); =true lists what build_interrupted_runs_resumer re-enters (H3 as
    today) and what SupplyWaiter.start() takes over. Never starts a run; never raises. Since 04 series doc 262 (A + C) the scan covers
    THIS app's engines only (runtime.engine_dirs, each under runtime.agents_dir); the process registry is never scanned. Since doc 262 A2
    the discovery source is THIS app's session journal (journal_interrupted_sessions, read once per engine): a RUNNING cache is handled -
    marked, asked, listed for the resumer or the waiter - only when the session it is bound to has, in the journal, a latest host run that is
    interrupted; every other RUNNING cache of the engine is skipped BEFORE any write, whatever the mode, and named in report["skipped"]
    (reason not_in_session_journal with the session's latest run under "journal", or no_session_journal when the runtime has no journal at
    all); report["journal"] says per engine how the journal answered. The created-at guard (spec §1.7) stays in addition."""
    log = log or logger
    # a runtime without the stamp (a hand-built one) scans as of now: every cache on disk predates it, the pre-alpha.105 listing
    created_before = getattr(runtime, "instance_started_at_iso", None) or _now_iso()
    report = {"at": created_before, "mode": None, "engines": [], "journal": {}, "questions": [], "skipped": [], "to_post": [], "posted": [], "unposted": [],
              "to_resume": [], "resumed": [], "unresumed": [], "to_wait": [], "to_notify": [], "notified": []}
    own, skipped = own_engine_dirs(runtime, log=log, what="interrupted-run scan")   # doc 262 A + C: this app's engines, never _ENGINE_DIRS
    report["skipped"].extend(skipped)
    try:
        for agent_name, engine_dir in own:
            try:
                prepare = importlib.import_module("prepare_cache")
                rows = _interrupted_rows(prepare, engine_dir, created_before)   # only caches created before this instance (§1.7)
            except Exception as exc:  # noqa: BLE001 - startup must not fail on an engine scan
                log.warning("interrupted-run scan skipped for %s: %s", agent_name, public_exception_summary(exc))
                continue
            report["engines"].append(agent_name)
            mode = _resume_interrupted_mode(prepare)
            report["mode"] = "auto" if mode else "ask"
            runtime.resume_interrupted = mode
            # doc 262 A2: this app's session journal, read ONCE per engine before any cache is written; every row is checked against it first
            sessions, journal_status, latest = journal_interrupted_sessions(runtime, agent_name, log=log)
            report["journal"][agent_name] = {"status": journal_status, "interrupted_sessions": len(sessions or {})}
            by_user = {}
            for row in rows:
                cache_dir = Path(row["cache_dir"])
                from .engine_identity import binding_user
                row_user = row.get('user_id') or binding_user(engine_dir, str(row.get('session_id') or ''), getattr(runtime, 'cli_name', None) or agent_name)
                if not row_user:
                    if sessions is None or str(row.get('session_id') or '') not in latest:
                        report['skipped'].append(_journal_skip(agent_name, cache_dir, row, sessions, latest, log=log))
                    else:
                        report['skipped'].append({'cache': cache_dir.name, 'reason': 'unproved_engine_user'})
                    continue
                from .engine_identity import cache_user_matches
                if not cache_user_matches(cache_dir, str(row.get('session_id') or ''), str(row_user),
                                          app_name=getattr(runtime, 'cli_name', None) or agent_name):
                    report['skipped'].append({'cache': cache_dir.name, 'reason': 'engine_ownership_mismatch'})
                    continue
                row = dict(row, user_id=row_user)
                query = getattr(getattr(getattr(runtime, 'run_manager', None), 'store', None), 'latest_session_runs_sync', None)
                supports_users = query is not None and 'user_id' in inspect.signature(query).parameters
                current = latest.get(str(row.get('session_id') or ''), {})
                if sessions is not None and supports_users and current.get('session_user') != str(row_user):
                    if row_user not in by_user:
                        by_user[row_user] = journal_interrupted_sessions(runtime, agent_name, log=log, user_id=str(row_user))
                    row_sessions, _, row_latest = by_user[row_user]
                else:
                    row_sessions, row_latest = sessions, latest
                try:
                    if not journal_session_matches(row_sessions, row.get("session_id"), row_user):   # doc 262 A2: before any write, before the stopped / mode branches
                        report["skipped"].append(_journal_skip(agent_name, cache_dir, row, row_sessions, {**latest, **row_latest}, log=log))
                        continue
                    reason = recovery_block_reason(cache_dir, row.get("session_id"))
                    if reason:
                        report["skipped"].append({"cache": cache_dir.name, "reason": reason})
                        continue
                    if row.get("stopped"):   # a human Stop, or a question this or an earlier instance opened: already fenced; neither re-entered nor asked again (either mode)
                        log.info("engine run %s (session %s, node %s): %s; left to the human", cache_dir.name, opaque_runtime_ref(row.get("session_id")), row.get("node"),
                                 "a question is open" if row.get("question_open") else "stopped by the human")
                        question = row.get("question") or {}
                        if row.get("question_open") and not question.get("delivered"):
                            report["to_post"].append(_post_item(agent_name, engine_dir, cache_dir, row, question["question_id"], question["stop_id"]))   # re-post an undelivered question
                        if not mode:   # spec §4.3: in mode false the report names it with the status open_restart_question would have returned
                            report["skipped"].append({"cache": cache_dir.name, "reason": "ALREADY_OPEN"})
                        continue
                    if mode:   # ---- auto (doc 259 §1 row true): today's H3, minus the runs the waiter owns
                        prepare.mark_interrupted(cache_dir, "host restart")
                        sp = row.get("supply") or {}
                        if row.get("supply_waiting") and sp.get("state") == "AUTHORIZED" and sp.get("probe_started_at"):   # a probe was in flight when the earlier process died: book it as one failed probe (§1.6 note_probe_end) before the waiter takes over
                            supply_flow = importlib.import_module("lib.supply_flow")
                            stop_state = importlib.import_module("lib.stop_state")
                            outcome = supply_flow.note_probe_end(cache_dir, run_status="HOST_RESTART", error_code="HOST_RESTART") or {}
                            if outcome.get("public_text"):   # the cap was reached by that stale probe: the wait_expired notice is posted by build_startup_question_poster
                                report["to_notify"].append(_notify_item(agent_name, engine_dir, cache_dir, row, outcome["public_text"]))
                            fresh = stop_state.supply_status(cache_dir) or {}
                            sp = dict(sp, state=fresh.get("state"), next_probe_at=(fresh.get("probe") or {}).get("next_at"), probe_started_at=None)
                            row = dict(row, supply=sp, supply_waiting=fresh.get("state") in stop_state.SUPPLY_WAITING_STATES)
                        if row.get("supply_waiting") and sp.get("state") == "AUTHORIZED" and sp.get("next_probe_at"):
                            log.info("engine run %s (session %s) is waiting for its supply (authorized by %s); the waiter probes at %s",
                                     cache_dir.name, opaque_runtime_ref(row.get("session_id")),
                                     opaque_runtime_ref(sp.get("authorized_by")), sp["next_probe_at"])
                            report["to_wait"].append({"cache": cache_dir.name, "session_id": row.get("session_id"), "next_probe_at": sp["next_probe_at"],
                                                      "authorized_by": sp.get("authorized_by")})
                            continue
                        if row.get("supply_waiting"):   # WAIT_EXPIRED: the cap said stop; the human's next message decides (wait_turn, §1.6)
                            report["skipped"].append({"cache": cache_dir.name, "reason": "supply wait expired"})
                            continue
                        if not row.get("user_id") or not row.get("session_id"):
                            log.warning("engine run %s (session %s, node %s) is interrupted but no user id is on record; "
                                        "the next human message in that session re-enters it", cache_dir.name, opaque_runtime_ref(row.get("session_id")), row.get("node"))
                            report["skipped"].append({"cache": cache_dir.name, "reason": "no user id"})
                            continue
                        report["to_resume"].append(_resume_item(agent_name, engine_dir, cache_dir, row))
                        continue
                    # ---- ask (doc 259 §1 row false): never re-enter; a run with a pending wait is asked too and its wait suspended (§1.7 step 5)
                    opener = getattr(prepare, "open_restart_question", None)
                    if opener is None:   # an alpha.104 engine cannot ask: mark only, as its resumer did with the switch off
                        prepare.mark_interrupted(cache_dir, "host restart")
                        log.info("engine run %s (session %s, node %s) is interrupted; %s is off and the engine has no restart question - the next human message decides",
                                 cache_dir.name, opaque_runtime_ref(row.get("session_id")), row.get("node"), prepare.RESUME_INTERRUPTED_ENV)
                        report["skipped"].append({"cache": cache_dir.name, "reason": "engine has no open_restart_question"})
                        continue
                    opened = opener(cache_dir, instance_started_at=created_before, resume_mode=False)
                    if opened["status"] != "OPENED":
                        report["skipped"].append({"cache": cache_dir.name, "reason": opened.get("reason") or opened["status"]})
                        continue
                    report["questions"].append({"cache": cache_dir.name, "question_id": opened["question_id"], "session_id": row.get("session_id"),
                                                "supply_suspended": bool(opened.get("supply_suspended"))})
                    report["to_post"].append(_post_item(agent_name, engine_dir, cache_dir, row, opened["question_id"], opened["stop_id"]))
                except Exception as exc:  # noqa: BLE001 - one run never blocks the others
                    log.warning("engine run %s could not be handled after host restart: %s", cache_dir.name, public_exception_summary(exc))
    finally:
        runtime.startup_scan = report
        runtime.startup_scan_done = True
    return report


def build_startup_question_poster(runtime, *, log: logging.Logger | None = None):
    """alpha.105 (doc 259, spec §2.7): a startup handler that posts what the synchronous scan queued - the restart questions of
    mode false (and re-posts of questions an earlier instance left undelivered) as their menu reference, and the notices of mode
    true (a stale probe that reached the cap) as they are - through Runner.post_host_message, without a model turn. A question
    posted gets its delivery stamped; a run with no user id keeps its question open and undelivered (the human's first message
    re-shows it). Starts no run; never raises; every item is accounted for under posted / notified / unposted."""
    log = log or logger

    async def post_startup_questions() -> None:
        report = getattr(runtime, "startup_scan", None) or {}
        for item in list(report.get("to_post") or []):
            cache_dir = Path(item["cache_dir"])
            try:
                if not _own_scan_item(runtime, item):   # doc 262 A: an engine this app did not load is never written to or spoken for
                    report.setdefault("unposted", []).append({"cache": item["cache"], "reason": "foreign_engine_dir"})
                    continue
                if not item.get("user_id") or not item.get("session_id"):
                    report.setdefault("unposted", []).append({"cache": item["cache"], "reason": "no user id"})
                    continue
                reason = await asyncio.to_thread(recovery_block_reason, Path(item["cache_dir"]), item["session_id"])
                if reason:
                    report.setdefault("unposted", []).append({"cache": item["cache"], "reason": reason})
                    continue
                runner = runtime.get_runner(item["agent_name"])
                event = await runner.post_host_message(user_id=str(item["user_id"]), session_id=str(item["session_id"]), text=item["ref"], kind="engine")
                if event is None:
                    report.setdefault("unposted", []).append({"cache": item["cache"], "reason": "no session"})
                    continue
                try:
                    life=importlib.import_module("lib.stop_flow").read_lifecycle(cache_dir)
                    mark_background_menu_delivered(cache_dir,item["ref"],event,
                        session_id=str(item["session_id"]),trace_id=life.get("trace_id"))
                except Exception as exc:  # noqa: BLE001 - the post stands; the after-agent observer stamps a later showing
                    log.warning("question %s delivery stamp failed for cache %s: %s",
                                opaque_runtime_ref(item.get("question_id")), item["cache"], public_exception_summary(exc))
                report.setdefault("posted", []).append({"cache": item["cache"], "session_id": item["session_id"], "question_id": item["question_id"]})
                log.info("engine question %s of run %s posted to session %s after host restart",
                         opaque_runtime_ref(item.get("question_id")), item["cache"], opaque_runtime_ref(item["session_id"]))
            except Exception as exc:  # noqa: BLE001 - one question never blocks the others or the startup
                log.warning("engine question of run %s could not be posted after host restart: %s",
                            item["cache"], public_exception_summary(exc))
                report.setdefault("unposted", []).append({"cache": item["cache"], "reason": "post failed"})
        report["to_post"] = []
        for item in list(report.get("to_notify") or []):
            try:
                if not _own_scan_item(runtime, item):   # doc 262 A
                    report.setdefault("unposted", []).append({"cache": item["cache"], "reason": "foreign_engine_dir"})
                    continue
                if not item.get("user_id") or not item.get("session_id"):
                    report.setdefault("unposted", []).append({"cache": item["cache"], "reason": "no user id"})
                    continue
                reason = await asyncio.to_thread(recovery_block_reason, Path(item["cache_dir"]), item["session_id"])
                if reason:
                    report.setdefault("unposted", []).append({"cache": item["cache"], "reason": reason})
                    continue
                runner = runtime.get_runner(item["agent_name"])
                event = await runner.post_host_message(user_id=str(item["user_id"]), session_id=str(item["session_id"]), text=item["text"], kind="engine")
                if event is None:
                    report.setdefault("unposted", []).append({"cache": item["cache"], "reason": "no session"})
                    continue
                report.setdefault("notified", []).append({"cache": item["cache"], "session_id": item["session_id"]})
            except Exception as exc:  # noqa: BLE001
                log.warning("engine notice of run %s could not be posted after host restart: %s",
                            item["cache"], public_exception_summary(exc))
                report.setdefault("unposted", []).append({"cache": item["cache"], "reason": "post failed"})
        report["to_notify"] = []

    return post_startup_questions


def build_interrupted_runs_resumer(runtime, run_manager, *, log: logging.Logger | None = None):
    """H3 (04 series doc 130 §4 b / 131): a startup handler. Every engine run that is still RUNNING when the host starts is an
    interrupted run - its turn died with the previous process (restart, power cut) - provided this app's session journal says so (04
    series doc 262 A2: scan_interrupted_runs_sync lists only the runs of journal-interrupted sessions). Since alpha.105 (doc 259) the scan itself ran
    synchronously inside create_app (scan_interrupted_runs_sync: marking, the questions of SOULBOT_RESUME_INTERRUPTED_RUNS=false,
    the lists of =true); this handler only starts the runs that scan listed under to_resume, through the run manager with the
    engine's own `[EXECUTE ENGINE RECOVERY]` prompt - exactly the path an in-process interruption takes - so the model continues
    from the served node. With the switch off the scan asked instead (build_startup_question_poster) and the list is empty; a
    run whose supply wait was pending belongs to SupplyWaiter.start(). Never raises; every skipped run is named in the log."""
    log = log or logger

    async def resume_interrupted_runs() -> None:
        if not getattr(runtime, "startup_scan_done", False):   # defensive: production ran the scan in create_app
            scan_interrupted_runs_sync(runtime, log=log)
        report = getattr(runtime, "startup_scan", None) or {}
        for item in list(report.get("to_resume") or []):
            cache_dir = Path(item["cache_dir"])
            engine_dir = Path(item["engine_dir"])
            try:
                if not _own_scan_item(runtime, item):   # doc 262 A: an engine this app did not load is never re-entered
                    report.setdefault("unresumed", []).append({"cache": item["cache"], "reason": "foreign_engine_dir"})
                    continue
                prepare = importlib.import_module("prepare_cache")
                reason = await asyncio.to_thread(recovery_block_reason, cache_dir, item["session_id"])
                if reason:
                    report.setdefault("unresumed", []).append({"cache": item["cache"], "reason": reason})
                    continue
                prompt = prepare.resume_prompt_for(cache_dir, program_directory(engine_dir))
                if not prompt:
                    report.setdefault("unresumed", []).append({"cache": item["cache"], "reason": "not RUNNING"})
                    continue
                from .input_origin import _engine_reentry_run_config

                runner = runtime.get_runner(item["agent_name"])
                key = runtime.session_key(item["agent_name"], str(item["user_id"]), str(item["session_id"]))
                # streaming=True (04 series doc 135 §7 C4): the runner captures the model's `:::` text fences from streamed
                # partial events; a non-streaming re-entry handed every Report / Explain over only after the commit had
                # started, so each node was rejected once (REPORT_NOT_RECEIVED) before the model resubmitted inline.
                # type "engine_recovery" (alpha.105, spec §2.3 c): the prompt is not a user bubble and the engine sees a machine turn.
                record = await run_manager.start_run(
                    runner=runner, key=key, message=prompt, source_channel="engine_recovery",
                    run_config=_engine_reentry_run_config("engine_recovery", user_id=str(item["user_id"])),
                )
                log.info("engine run %s (session %s, node %s) re-entered after host restart",
                         cache_dir.name, opaque_runtime_ref(item.get("session_id")), item.get("node"))
                report.setdefault("resumed", []).append({"cache": item["cache"], "session_id": item["session_id"], "run_id": getattr(record, "run_id", None)})
            except Exception as exc:  # noqa: BLE001 - one run's failure never blocks the others or the startup
                log.warning("engine run %s could not be re-entered after host restart: %s", cache_dir.name, public_exception_summary(exc))
                report.setdefault("unresumed", []).append({"cache": item["cache"], "reason": "start_run failed"})
        report["to_resume"] = []

    return resume_interrupted_runs


def attach_engine_hooks(
    agent: BaseAgent,
    agent_dir: Path | str,
    *,
    register_engine: bool = True,
) -> BaseAgent:
    """Attach conventional Engine hooks without putting policy in agent.py.

    The engine directory (engine_dir_of) goes into the process registry _ENGINE_DIRS, keyed by agent name, for engine_dir_for
    (reference expansion, the turn-time host text / timeline writes, the stop-action routes; last writer wins for a name two apps
    of one process share); the host's startup handlers read the per-app registry ServerRuntime.engine_dirs instead, which the
    app's loader fills by the same rule (04 series doc 262 A). register_engine=False stages the hooks and private root
    without publishing the process registry; the loader commits that registration only after successful preparation."""
    engine_dir = engine_dir_of(agent_dir, backend=agent.engine_backend)
    if engine_dir is None:
        return agent
    if agent.engine_backend == 'soulrun':
        from soulrun import host
        host.engine('prepare_cache')  # Verify module ownership before publishing any binding.
        missing = [name for name in DISPATCH_DOORS if not callable(getattr(host, name, None))]
        if missing:  # docs/05SoulRun 87 (#12): refused here, never skipped while a run waits on its sub-agents
            raise ValueError('SOULRUN_DISPATCH_DOORS_MISSING: the installed SoulRun has no ' + ', '.join(missing)
                             + '; install the SoulRun this host was built for')
    else:
        loaded = sys.modules.get('prepare_cache')
        if loaded is not None and 'soulrun._engine' in sys.modules:
            from soulrun import host
            origin = Path(getattr(loaded, '__file__', '')).resolve()
            if origin.is_relative_to(host.program_root().resolve()) and program_directory(engine_dir) != host.program_root():
                raise ValueError('ENGINE_NAME_CLASH: package and directory execution require separate processes')
        engine_tools = str(engine_dir / "python_tools")
        if engine_tools not in sys.path:
            sys.path.insert(0, engine_tools)
    hooks = {}
    if agent.recovery_callback is None:
        hooks['recovery_callback'] = build_engine_recovery_callback(engine_dir, agent_name=agent.name)
    if agent.after_agent_callback is None:
        hooks['after_agent_callback'] = build_engine_after_agent_callback(engine_dir, agent.name)
    if agent.cancel_callback is None:
        hooks['cancel_callback'] = build_engine_cancel_callback(engine_dir)
    if agent.before_agent_callback is None:
        hooks['before_agent_callback'] = build_engine_question_callback(engine_dir, agent.name)
    for name, callback in hooks.items():
        setattr(agent, name, callback)
    agent._engine_data_root = engine_dir
    if register_engine:
        _ENGINE_DIRS[agent.name] = engine_dir
    return agent


def _sweep_user_gates(cache_dir: Path, gate_audit) -> None:
    # doc 271: the executor's writeCache duty to run the gate audit had no host
    # backstop - a skipped audit meant a bypassed gate stayed invisible. The
    # host now runs the READ-ONLY audit per gate-bearing node and names every
    # non-PASS verdict; enforcement stays a separate human ruling (T2).
    index = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8-sig"))
    gates = index.get("user_gates_presented")
    if not isinstance(gates, dict) or not gates:
        return
    aiap = index.get("aiap_name") or index.get("package_name")
    entry_path = index.get("entry_path") or index.get("target")
    if not aiap or not entry_path:
        logger.warning(
            "user gate audit sweep skipped: no aiap/entry binding (cache %s)",
            cache_dir.name,
        )
        return
    for node in gates:
        try:
            verdict = gate_audit.audit(
                str(cache_dir), str(aiap), str(node), str(entry_path)
            )
        except Exception as exc:
            logger.warning(
                "user gate audit errored on %s (cache %s): %s",
                node, cache_dir.name, public_exception_summary(exc),
            )
            continue
        status = verdict.get("status")
        if status in {"SOVEREIGNTY_BYPASS", "SOVEREIGNTY_DOUBT"}:
            logger.error(
                "USER GATE %s on node %s (cache %s)",
                status, node, cache_dir.name,
            )
        elif status == "NO_NODE_CACHE":
            # normal corpse shape (cancelled/interrupted runs) - keep quiet
            logger.info(
                "user gate audit: node %s left no cache (cache %s)",
                node, cache_dir.name,
            )
        elif status != "PASS":
            logger.warning(
                "user gate audit returned an unexpected status on node %s (cache %s)",
                node, cache_dir.name,
            )


def mark_background_menu_delivered(cache_dir: Path, public_text: str, event, *, session_id, trace_id):
    """Bind a posted host event to the exact open menu; a queued notice is not delivery."""
    if event is None or not getattr(event, 'id', None):
        return None
    stop_state=importlib.import_module('lib.stop_state')
    stop_flow=importlib.import_module('lib.stop_flow')
    status=stop_state.stop_status(cache_dir)
    gate=status.get('gate') or {}
    qid=gate.get('question_id')
    if not status.get('open') or status.get('state')!='GATED' or not qid:
        return None
    path=cache_dir/'_public'/f'menu.{qid}.txt'
    menu=path.read_text('utf-8')
    refs = _current_menu_refs(cache_dir, qid)
    if not refs:
        return None
    if public_text != menu and public_text not in refs:
        return None
    return stop_flow.mark_stop_menu_delivered(cache_dir,status['stop_id'],question_id=qid,
        event_id=event.id,session_id=session_id,trace_id=trace_id)


def _mark_stop_menu_delivered(cache_dir: Path, public_text: str, observer) -> dict | None:
    """alpha.104: when the stop question's menu (menu.stop-N.txt, verbatim or as its ⟦engine:…⟧ reference) is inside the delivered
    text, stamp stop.gate.delivered_at through lib.stop_flow.mark_stop_menu_delivered. None without lib.stop_state (an older engine).
    alpha.105 (doc 259 §1.5): the menu name is keyed on the open gate's question id, so the supply / restart questions
    (menu.supply-N.txt / menu.restart-N.txt) are stamped by the same rule when the model shows them."""
    try:
        stop_state = importlib.import_module("lib.stop_state")
        stop_flow = importlib.import_module("lib.stop_flow")
    except ImportError:
        return None
    status = stop_state.stop_status(cache_dir)
    gate = status.get("gate") or {}
    if not status["open"] or status["state"] != "GATED" or not gate.get("question_id") or gate.get("delivered_at"):
        return None
    qid = gate["question_id"]
    try:
        menu = (cache_dir / "_public" / f"menu.{qid}.txt").read_text(encoding="utf-8")
    except OSError:
        menu = ""
    refs = _current_menu_refs(cache_dir, qid)
    if not refs:
        return None
    if (menu and observer._norm(menu) in observer._norm(public_text)) or any(ref in (public_text or "") for ref in refs):
        return stop_flow.mark_stop_menu_delivered(cache_dir, status["stop_id"])
    return None


def _reschedule_supply_wait(cache_dir: Path, agent_name: str, finalized) -> None:
    """alpha.105 (doc 259 spec §1.9 / §2.6; review fix): a final-response turn that was not the authorized probe - the alpha.104
    continue after a human Stop of the probe run, an H1 re-entry - leaves the supply record AUTHORIZED when the run made no progress
    (supply_flow.note_turn_end closes it only for the probe turn or once the run stands past the record's mark), and nothing else
    would schedule the waiter again (its loop returned on the human stop, spec §2.6 step 2). The wait is handed back to it here; the
    loop re-reads probe.next_at and probes only after this run has ended (steps 4-5). Nothing is written. A no-op without a waiter,
    on a closed record, on a suspended wait (next_at None) and while a stop / question is open."""
    waiter = _SUPPLY_WAITER
    if waiter is None or (finalized or {}).get("supply_resumed"):
        return
    try:
        stop_state = importlib.import_module("lib.stop_state")
    except ImportError:
        return
    try:
        supply = stop_state.supply_status(cache_dir) or {}
        if supply.get("state") != "AUTHORIZED" or not (supply.get("probe") or {}).get("next_at") or stop_state.stop_status(cache_dir).get("open"):
            return
        waiter.schedule(agent_name, cache_dir)
    except Exception as exc:  # noqa: BLE001 - the waiter is a convenience; the lifecycle stands without it
        logger.warning("supply waiter could not be re-scheduled after the turn on cache %s: %s",
                       cache_dir.name, public_exception_summary(exc))


def _orphan_recovery_notice(cache_dir: Path, session, invocation_id, agent_name: str):
    try:
        module = importlib.import_module('lib.partial_commit')
        if not hasattr(module, 'notification'):
            return None
        events = []
        for event in tuple(getattr(session, 'events', ()) or ()):
            if getattr(event, 'partial', False) or getattr(event, 'internal', False) or getattr(event, 'synthetic', False):
                continue
            text = ''.join(p.text for p in getattr(getattr(event, 'content', None), 'parts', ())
                           if isinstance(getattr(p, 'text', None), str))
            events.append(dict(id=getattr(event, 'id', None), author=getattr(event, 'author', None),
                               invocation_id=getattr(event, 'invocation_id', None), text=text))
        text = module.notification(cache_dir, events, invocation_id, agent_name)
        return Content(role='model', parts=[Part(text=text)]) if text else None
    except Exception as exc:
        logger.warning('Engine recovery notice remains unconfirmed: %s', public_exception_summary(exc))
        return None


def build_engine_after_agent_callback(engine_dir: Path | str, agent_name: str):
    checkpoint = importlib.import_module("checkpoint_recovery")
    observer = importlib.import_module("public_delivery_observer")
    prepare = importlib.import_module("prepare_cache")
    gate_audit = importlib.import_module("user_gate_audit")
    root = Path(engine_dir).resolve()

    def callback(ctx) -> Content | None:
        session = getattr(ctx, "session", None)
        session_id = getattr(session, "id", None) if session else None
        if session is None or session_id is None:
            # cache/196: every silent skip here leaves delivery UNVERIFIED with
            # zero forensics. Name each one.
            logger.warning("L2B observation skipped: no session on callback ctx")
            return
        # include_terminal: a cancelled or failed run reaches its terminal status
        # inside the turn, so without this the post-turn observer never sees the
        # very turn that ended the run.
        cache_dir = checkpoint.find_cache_dir(root, str(session_id), include_terminal=True)
        if cache_dir is None:
            logger.warning(
                "L2B observation skipped: no eligible cache for session %s",
                opaque_runtime_ref(session_id)
            )
            return
        from .engine_identity import cache_user_matches, current_owner
        scoped = current_owner(str(session_id))
        user = getattr(session, 'user_id', None)
        life_user = prepare._read_lifecycle(cache_dir).get('user_id')
        if user and (life_user or scoped) and not cache_user_matches(cache_dir, str(session_id), str(user), legacy_users=scoped[2] if scoped else None, app_name=scoped[3] if scoped else None):
            logger.warning("L2B observation refused: Host user does not own selected cache")
            return None
        invocation_id = getattr(ctx, "invocation_id", None)

        def _deliverable(event) -> bool:
            return (
                getattr(event, "author", None) == agent_name
                and not getattr(event, "partial", False)
                and not getattr(event, "internal", False)
                and not getattr(event, "synthetic", False)
            )

        session_events = tuple(getattr(session, "events", ()))
        current = [
            event
            for event in session_events
            if _deliverable(event)
            and getattr(event, "invocation_id", None) == invocation_id
        ]
        # Callbacks receive a read-only, recursively frozen Event view that
        # exposes model fields but no methods, so this predicate must stay
        # duck-typed; see soulbot.events.is_final_response_payload.
        if not any(is_final_response_payload(event) for event in current):
            logger.warning(
                "L2B delivery observation deferred: no final response in this "
                "invocation (session %s, cache %s)", opaque_runtime_ref(session_id), cache_dir.name
            )
            return
        # Observe the whole run, not just the terminal invocation. On cache/171 -
        # the first run to ever complete - the terminal turn carried 31,596 of
        # 85,460 delivered characters, so five node-info blocks emitted with no
        # boundary guard in an earlier turn were never observed at all, and the
        # mismatch against their own L0 boundary_emission_intent claims went
        # undetected. started_at bounds this to the current run, because one
        # session can hold several.
        started_at = _run_started_at(cache_dir)
        events = current
        if started_at is not None:
            whole_run = [
                event
                for event in session_events
                if _deliverable(event)
                and (getattr(event, "timestamp", None) or 0) >= started_at
            ]
            if whole_run:
                events = whole_run
        if any(getattr(event, 'host_publication', None) for event in events):
            from .host_publication import presentation_events
            events = presentation_events(events)
        # Since v6.19.27 a streamed chunk carries its ACP channel on the Part, so
        # the delivered message can be observed without the model's reasoning
        # mixed into it. Thought is counted, never stored: render_contract
        # hard_prohibitions lets an observer count already-public ACP thinking
        # but not keep its content.
        message_parts: list[str] = []
        visible_parts: list[str] = []
        thought_chars = 0
        thought_parts = 0
        message_boundaries: list[dict[str, object]] = []
        for event in events:
            message_chars = visible_chars = 0
            visible_part_spans: list[dict[str, object]] = []
            for part in getattr(getattr(event, "content", None), "parts", ()):
                text = getattr(part, "text", None)
                if not isinstance(text, str):
                    continue
                start = visible_chars
                visible_parts.append(text)
                visible_chars += len(text)
                is_thought = getattr(part, "thought", None) is True
                if text:
                    visible_part_spans.append(
                        {
                            "channel": "thought" if is_thought else "message",
                            "start": start,
                            "end": visible_chars,
                        }
                    )
                if is_thought:
                    thought_chars += len(text)
                    thought_parts += 1
                else:
                    message_parts.append(text)
                    message_chars += len(text)
            if visible_chars:
                message_boundaries.append(
                    {
                        "message_chars": message_chars,
                        "visible_chars": visible_chars,
                        "visible_part_spans": visible_part_spans,
                    }
                )
        public_text = "".join(message_parts)
        entry_observation_text = "".join(visible_parts)
        thought_accounting = {
            "chars": thought_chars,
            "parts": thought_parts,
            "channel_source": "acp_part_thought_flag",
        }
        if not public_text:
            if not thought_chars:
                logger.warning(
                    "L2B observation skipped: zero deliverable text (cache %s)",
                    cache_dir.name,
                )
                return
            # Every part was labelled thought. Observing nothing would be a worse
            # regression than the mixed stream this replaces, so fall back to the
            # pre-v6.19.27 behaviour and say so in the accounting.
            logger.info("L2B delivery observation fell back: no message-channel text")
            public_text = "".join(
                part.text
                for event in events
                for part in getattr(getattr(event, "content", None), "parts", ())
                if isinstance(getattr(part, "text", None), str)
            )
            thought_accounting["channel_source"] = "mixed_fallback_all_thought"
            for boundary in message_boundaries:
                boundary["message_chars"] = boundary["visible_chars"]
            if not public_text:
                return
        try:
            _mark_stop_menu_delivered(cache_dir, public_text, observer)   # alpha.104 (doc 255 final_plan §3.3 送达记录, doc 256 H1)
        except Exception as exc:  # noqa: BLE001
            logger.warning("stop menu delivery marking failed: %s", public_exception_summary(exc))
        try:
            observer.observe_persisted_response(
                cache_dir,
                public_text,
                thought_accounting=thought_accounting,
                entry_observation_text=entry_observation_text,
                message_boundaries=message_boundaries,
            )
        except Exception as exc:
            logger.warning("L2B delivery observation failed: %s", public_exception_summary(exc))
        try:
            finalized = prepare.finalize_execution_context(cache_dir, response_persisted=True)
        except Exception as exc:
            logger.warning("Engine lifecycle reconciliation failed: %s", public_exception_summary(exc))
        else:
            _reschedule_supply_wait(cache_dir, agent_name, finalized)   # alpha.105 (doc 259 spec §1.9): a wait this turn did not close is the waiter's again
        try:
            _sweep_user_gates(cache_dir, gate_audit)
        except Exception as exc:
            logger.warning("user gate audit sweep failed: %s", public_exception_summary(exc))
        try:
            ctx.state[ENGINE_FUNCTIONAL_OUTCOME_STATE_KEY] = _engine_functional_outcome(
                cache_dir
            )
        except Exception as exc:
            logger.warning("Engine functional outcome projection failed: %s", public_exception_summary(exc))

        # A separate framework callback message; the ACP Parts above stay untouched.
        return _orphan_recovery_notice(cache_dir, session, invocation_id, agent_name)

    return callback
