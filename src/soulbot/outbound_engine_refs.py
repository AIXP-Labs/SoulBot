"""Host-scoped public-body rendering, without executor or connector decisions.

The canonical event is never changed. An unproved locator stays literal; a
numeric cache reference is not authority to read another conversation's body.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
from time import monotonic as _work_clock

from ._host_engine_paths import metadata_file, path_key, root_key, state_roots
from .engine_identity import cache_user_matches
from .engine_paths import engine_source_id
from .events.event import EngineSource
from .runs.models import SessionKey

MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_RENDERED_PUBLIC_BYTES = 10 * 1024 * 1024
MAX_LOOKUP_ATTEMPTS = 32
MAX_READ_ATTEMPTS = 192
MAX_METADATA_READ_BYTES = 2 * 1024 * 1024
MAX_TOTAL_READ_BYTES = 16 * 1024 * 1024
MAX_LOOKUP_SECONDS = 0.25
MAX_HISTORY_FINAL_BYTES = 32 * 1024
_CACHE = re.compile(r'[0-9]{1,9}')
_DIGEST_FILE = re.compile(r'\.([a-f0-9]{64})\.txt$')


class _WorkBudget:
    """One rendering's work, including failed attempts and owner rechecks.

    Reserve bytes before opening; never refund failed/changed reads. The extra
    byte detects growth without an uncharged read beyond the reservation.
    The deadline is cooperative between filesystem operations, not an I/O
    timeout or an OS sandbox.
    """

    def __init__(self):
        self.lookups = MAX_LOOKUP_ATTEMPTS
        self.reads = MAX_READ_ATTEMPTS
        self.metadata = MAX_METADATA_READ_BYTES
        self.total = MAX_TOTAL_READ_BYTES
        self.deadline = _work_clock() + MAX_LOOKUP_SECONDS
        self.exhausted = False

    def check(self):
        if self.exhausted or _work_clock() >= self.deadline:
            self.exhausted = True
            raise ValueError('OUTBOUND_WORK_BUDGET')

    def lookup(self):
        self.check()
        if self.lookups <= 0:
            self.exhausted = True
            raise ValueError('OUTBOUND_WORK_BUDGET')
        self.lookups -= 1

    def read(self):
        self.check()
        if self.reads <= 0:
            self.exhausted = True
            raise ValueError('OUTBOUND_WORK_BUDGET')
        self.reads -= 1

    def reserve(self, size, *, metadata):
        self.check()
        charge = size + 1
        if charge > self.total or metadata and charge > self.metadata:
            self.exhausted = True
            raise ValueError('OUTBOUND_WORK_BUDGET')
        self.total -= charge
        if metadata:
            self.metadata -= charge


def _signature(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_nlink)


def _path_info(path: Path, root: Path):
    if not path.is_relative_to(root) or root.resolve(strict=True) != root:
        raise ValueError('OUTBOUND_PATH_UNSAFE')
    for component in (path, *path.parents):
        info = component.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('OUTBOUND_PATH_UNSAFE')
        if component == root:
            break
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError('OUTBOUND_FILE_UNSAFE')
    return info


def _read_bytes(path: Path, root: Path, *, limit: int = MAX_FILE_BYTES,
                budget: _WorkBudget | None = None, metadata: bool = False) -> bytes:
    """Validate the opened inode before its first body byte and after reading."""
    if budget is not None:
        budget.read()
    before = _path_info(path, root)
    if before.st_size > limit:
        raise ValueError('OUTBOUND_FILE_BUDGET')
    if budget is not None:
        budget.reserve(before.st_size, metadata=metadata)
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(path, flags)
    try:
        stream = os.fdopen(fd, 'rb')
        fd = None
        with stream as source:
            opened = os.fstat(source.fileno())
            if (_signature(opened) != _signature(before)
                    or _signature(_path_info(path, root)) != _signature(opened)):
                raise ValueError('OUTBOUND_FILE_CHANGED')
            raw = source.read(before.st_size + 1)
            if (len(raw) > limit or len(raw) != opened.st_size
                    or _signature(os.fstat(source.fileno())) != _signature(opened)
                    or _signature(_path_info(path, root)) != _signature(opened)):
                raise ValueError('OUTBOUND_FILE_CHANGED')
    finally:
        if fd is not None:
            os.close(fd)
    return raw


def _json(path: Path, root: Path, *, budget: _WorkBudget | None = None) -> dict:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('OUTBOUND_DUPLICATE_KEY')
            result[key] = value
        return result
    result = json.loads(_read_bytes(path, root, budget=budget, metadata=True), object_pairs_hook=unique)
    if not isinstance(result, dict):
        raise ValueError('OUTBOUND_METADATA_INVALID')
    return result


def _scope_matches(root: Path, key: SessionKey, source: EngineSource, legacy_users,
                   budget: _WorkBudget | None = None, *, require_binding: bool = False) -> bool:
    cache = root / '.execution_cache' / source.cache_name
    index = _json(cache / '_index.json', root, budget=budget)
    if index.get('session_id') != key.session_id or index.get('trace_id') != source.trace_id:
        return False
    life_path = cache / '_host_lifecycle.json'
    if life_path.exists() or life_path.is_symlink():
        life = _json(life_path, root, budget=budget)
        if (life.get('session_id', key.session_id) != key.session_id
                or life.get('trace_id', source.trace_id) != source.trace_id
                or life.get('user_id') not in (None, '', key.user_id)):
            return False
    name = hashlib.sha256(key.session_id.encode()).hexdigest()[:32] + '.json'
    owner_bound = False
    for state in state_roots(root):
        binding_path = state / 'owners' / name
        # Check the logical metadata ancestors before the strict reader sees
        # any file. Every present v1 alias retains that reader's duplicate-key,
        # inode/no-follow and byte-budget policy, including legacy-only files.
        if metadata_file(root, binding_path):
            binding = _json(binding_path, state, budget=budget)
            if (binding.get('schema') != 'soulbot.engine_owner.v1'
                    or not isinstance(binding.get('root'), str)
                    or path_key(binding['root']) != root_key(root)
                    or binding.get('app_name') != key.app_name or binding.get('user_id') != key.user_id
                    or binding.get('session_id') != key.session_id):
                return False
            owner_bound = True
    if require_binding and not owner_bound:
        return False

    def read_owner_metadata(path):
        # The owner helper chooses these paths; retain the strict reader and
        # the same work budget for its lifecycle and canonical/legacy recheck.
        for authority in (root, *state_roots(root)):
            if path.is_relative_to(authority):
                try:
                    return _json(path, authority, budget=budget)
                except FileNotFoundError:
                    return {}
        raise ValueError('OUTBOUND_PATH_UNSAFE')

    return cache_user_matches(cache, key.session_id, key.user_id,
                              legacy_users=legacy_users, app_name=key.app_name,
                              json_reader=read_owner_metadata)


def expand_scoped(text: str, engine_root: Path | str | None, *, session_key: SessionKey,
                  engine_source: EngineSource | None, legacy_users=None,
                  final_answer_only: bool = False) -> str:
    """Render only the current Host source; leave every unproved ref unchanged.

    A separate rendering budget bounds amplification by repeated public refs.
    Refusal retains the complete original locator, not a truncated public body.
    No native report, gate, outcome or canonical message is modified.
    """
    if (not text or '⟦engine:' not in text or engine_root is None
            or not isinstance(session_key, SessionKey) or not isinstance(engine_source, EngineSource)
            or not all(isinstance(value, str) and value
                       for value in (session_key.app_name, session_key.user_id, session_key.session_id))):
        return text
    root = Path(engine_root)
    if (not root.is_absolute() or root != root.resolve() or engine_source_id(root) != engine_source.source_id
            or not _CACHE.fullmatch(engine_source.cache_name)):
        return text
    # The legacy formatter remains a low-level compatibility utility; actual
    # outward consumers call this scoped door, never the unscoped formatter.
    from .engine_hooks import ENGINE_REF_RE, _PUBLIC_PREFIXES, _ref_file_name
    # Model history only accepts the final answer under an explicit App owner
    # binding. The broader display-only path retains its existing contract.
    remaining = MAX_HISTORY_FINAL_BYTES if final_answer_only else MAX_RENDERED_PUBLIC_BYTES
    budget = _WorkBudget()

    def render(match):
        nonlocal remaining
        literal = match.group(0)
        if budget.exhausted:
            return literal
        try:
            budget.lookup()
        except ValueError:
            return literal
        name = _ref_file_name(match.group('file'))
        if (remaining <= 0 or match.group('cache') != engine_source.cache_name
                or not name or '..' in name or '/' in name or '\\' in name
                or not name.startswith(_PUBLIC_PREFIXES)
                or (final_answer_only and name != 'final_answer.txt')):
            return literal
        try:
            if not _scope_matches(root, session_key, engine_source, legacy_users, budget,
                                  require_binding=final_answer_only):
                return literal
            path = root / '.execution_cache' / engine_source.cache_name / '_public' / name
            raw = _read_bytes(path, root, limit=min(MAX_FILE_BYTES, remaining), budget=budget)
            digest = _DIGEST_FILE.search(name)
            if digest and hashlib.sha256(raw).hexdigest() != digest.group(1):
                return literal
            body = raw.decode('utf-8')
            if not _scope_matches(root, session_key, engine_source, legacy_users, budget,
                                  require_binding=final_answer_only):
                return literal
            budget.check()
        except (OSError, ValueError, RuntimeError):
            return literal
        remaining -= len(raw)
        if final_answer_only:
            from .l2_splitter import split_l2
            from .runners.text_fences import strip_text_fences

            body = split_l2(strip_text_fences(body.replace('\r\n', '\n'))).l1
        return '\n' + body.strip('\n') + '\n'

    return ENGINE_REF_RE.sub(render, text)
