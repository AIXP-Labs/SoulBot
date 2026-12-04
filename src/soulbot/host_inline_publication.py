"""Read-only proof for omitted, accepted inline Engine plan/node references.

The Host supplies the root and invocation. A numbered directory alone is never
authority. Existing files at turn entry are excluded, including resumed runs.
This module never commits Engine data or infers menu/final delivery.
"""
from __future__ import annotations

import hashlib
import heapq
import json
import os
from pathlib import Path
import re
import stat

from .engine_paths import engine_source_id

MAX_CACHES = 200
MAX_FILES = 4096
MAX_BYTES = 8 * 1024 * 1024
MAX_SOURCE_BYTES = 32 * 1024 * 1024
# One projection shares these limits across caches, rejected sources and proof
# rereads. Bytes are read-request capacity (including each EOF probe), not only
# accepted text. The source-per-cache limit above remains independent.
MAX_PROJECT_BYTES = 64 * 1024 * 1024
MAX_PROJECT_FILES = 4096
MAX_SCAN_ENTRIES = 4096
MAX_WORK = 65536
_CACHE = re.compile(r'[1-9][0-9]{0,8}')
_BLOCK = re.compile(r'(plan|node)\.([0-9]+)\.(.+)\.v([1-9][0-9]*)(?:\.([a-f0-9]{64}))?\.txt')


class _PublicationLimit(ValueError):
    """An optional supplement cannot spend another cache's fresh budget."""


class _Budget:
    def __init__(self):
        self.bytes = self.files = self.scans = self.steps = 0
        self.exhausted = False

    def _use(self, field, amount, maximum):
        value = getattr(self, field) + amount
        if self.exhausted or value > maximum:
            self.exhausted = True
            raise _PublicationLimit('PUBLICATION_PROJECT_BUDGET')
        setattr(self, field, value)

    def work(self):
        self._use('steps', 1, MAX_WORK)

    def scan(self):
        self.work()
        self._use('scans', 1, MAX_SCAN_ENTRIES)

    def file(self):
        self.work()
        self._use('files', 1, MAX_PROJECT_FILES)

    def read(self, handle, size):
        self._use('bytes', size, MAX_PROJECT_BYTES)
        return handle.read(size)


def _directory_identity(info):
    return info.st_dev, info.st_ino, info.st_mode, getattr(info, 'st_file_attributes', 0)


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _cross_identity(info):
    # Windows path and FD APIs can disagree on ctime for an already modified
    # file. Compare it within each API, and use stable shared fields across APIs.
    return (info.st_dev, info.st_ino, info.st_nlink, info.st_size, info.st_mtime_ns,
            stat.S_ISREG(info.st_mode))


def _safe(path, root, budget=None):
    """Reject symlinks and Windows reparse aliases at every selected component."""
    path, root = Path(path), Path(root)
    if '..' in path.parts or '..' in root.parts:
        raise ValueError('PUBLICATION_PATH_UNSAFE')
    path, root = path.absolute(), root.absolute()
    if not path.is_relative_to(root):
        raise ValueError('PUBLICATION_PATH_UNSAFE')
    chain = []
    for item in reversed((path, *path.parents)):
        if budget is not None:
            budget.work()
        info = item.lstat()
        if (stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400
                or (item != path or item == root) and not stat.S_ISDIR(info.st_mode)):
            raise ValueError('PUBLICATION_PATH_UNSAFE')
        chain.append((item, info))
    return chain


def _bytes(path, root, budget=None):
    budget = budget if budget is not None else _Budget()
    budget.file()
    chain = _safe(path, root, budget)
    path, info = chain[-1]
    # resolve() cannot detect hard links to another Agent's inode. Engine-owned
    # receipts and public artifacts are ordinary single-link files.
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size < 0:
        raise ValueError('PUBLICATION_FILE_INVALID')
    if info.st_size > MAX_BYTES:
        raise _PublicationLimit('PUBLICATION_FILE_TOO_LARGE')
    with path.open('rb') as handle:
        opened = os.fstat(handle.fileno())
        if _cross_identity(info) != _cross_identity(opened):
            raise ValueError('PUBLICATION_FILE_CHANGED')
        first = budget.read(handle, info.st_size + 1)
        middle = os.fstat(handle.fileno())
        handle.seek(0)
        second = budget.read(handle, info.st_size + 1)
        finished = os.fstat(handle.fileno())
    after = _safe(path, root, budget)
    if ([(_path, _directory_identity(value)) for _path, value in chain]
            != [(_path, _directory_identity(value)) for _path, value in after]
            or _identity(info) != _identity(after[-1][1])
            or not _identity(opened) == _identity(middle) == _identity(finished)
            or _cross_identity(info) != _cross_identity(finished)
            or first != second or len(first) != info.st_size):
        raise ValueError('PUBLICATION_FILE_CHANGED')
    return first


def _json(path, root, budget=None):
    raw = _bytes(path, root, budget)
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('PUBLICATION_DUPLICATE_KEY')
            result[key] = value
        return result
    value = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise ValueError('PUBLICATION_OBJECT_REQUIRED')
    return value, raw


def _caches(root, budget):
    parent = root / '.execution_cache'
    if not parent.exists():
        return []
    _safe(parent, root, budget)
    values = []
    with os.scandir(parent) as children:
        for item in children:
            budget.scan()
            child = Path(item.path)
            if _CACHE.fullmatch(child.name):
                chain = _safe(child, root, budget)
                if stat.S_ISDIR(chain[-1][1].st_mode):
                    item = (int(child.name), child)
                    if len(values) < MAX_CACHES:
                        heapq.heappush(values, item)
                    elif item[0] > values[0][0]:
                        heapq.heapreplace(values, item)
    return [item[1] for item in sorted(values)]


def existing_files(root):
    """Only names are needed: old files cannot become fresh by changing mtime."""
    root = Path(root)
    budget = _Budget()
    try:
        caches = _caches(root, budget)
        result = {('@highwater', str(max((int(p.name) for p in caches), default=0)))}
        used = 0
        for cache in reversed(caches):
            result.add((cache.name, '@captured'))
            public = cache / '_public'
            if public.exists():
                _safe(public, root, budget)
                names = set()
                with os.scandir(public) as paths:
                    for path in paths:
                        budget.scan()
                        names.add((cache.name, path.name))
                        if used + len(names) > MAX_FILES:
                            result.add((cache.name, '@excluded'))
                            break
                    else:
                        result.update(names)
                        used += len(names)
        return result
    except _PublicationLimit:
        return {('@unavailable', 'budget')}


def _catalog_entries(index, budget):
    """Replanning may move an accepted definition, never change its identity."""
    def identity(entry):
        # Python equates False/0 and 0/0.0; JSON definition types are identity.
        return json.dumps({key: value for key, value in entry.items() if key != 'ordinal'},
                          sort_keys=True, separators=(',', ':'), allow_nan=False)

    entries = {}
    for definitions in (index.get('catalog_history', {}).values(), index['catalog']):
        names = set()
        for entry in definitions:
            budget.work()
            name = entry['name']
            ordinal = entry['ordinal']
            if type(ordinal) is not int or ordinal < 0:
                raise ValueError('PUBLICATION_CATALOG_POSITION_INVALID')
            previous = entries.get(name)
            if previous is not None:
                # The current catalog can rebase history, but duplicate current
                # definitions are not an authority for choosing either identity.
                if (identity(previous) != identity(entry)
                        or name in names and previous['ordinal'] != ordinal):
                    raise ValueError('PUBLICATION_CATALOG_AMBIGUOUS')
            entries[name] = entry
            names.add(name)
    return entries


def project(root, session_id, invocation_id, previous):
    """Return accepted new artifacts and their source receipts, without writes."""
    from soulrun import host
    core = host.engine('lib.engine_core')
    root = Path(root)
    if ('@unavailable', 'budget') in previous:
        return []
    source_id = engine_source_id(root)
    if source_id is None:
        return []
    groups = []
    budget = _Budget()
    highwater = int(next((name for cache, name in previous if cache == '@highwater'), '0'))
    try:
        caches = _caches(root, budget)
    except _PublicationLimit:
        return []
    for cache in caches:
        try:
            budget.work()
        except _PublicationLimit:
            return []
        if ((cache.name, '@excluded') in previous
                or int(cache.name) <= highwater and (cache.name, '@captured') not in previous):
            continue
        turn_path = root / '.soulrun' / 'turns' / f'{cache.name}.json'
        try:
            turn, turn_raw = _json(turn_path, root, budget)
            if turn.get('host_turn_id') != invocation_id:
                continue
            index, index_raw = _json(cache / '_index.json', root, budget)
            life, life_raw = _json(cache / '_host_lifecycle.json', root, budget)
            trace = index.get('trace_id')
            if (index.get('session_id') != session_id or life.get('session_id') != session_id
                    or not isinstance(trace, str) or not 0 < len(trace) <= 128
                    or trace != turn.get('trace_id') or trace != life.get('trace_id')
                    or turn.get('turn_id') != cache.name or type(turn.get('turn')) is not int
                    or turn['turn'] < 1 or life.get('engine_run') is not True):
                continue
            public = cache / '_public'
            _safe(public, root, budget)
            entries = _catalog_entries(index, budget)
            store = core.RunStore(cache)
            accepted = []
            source_bytes = 0
            for number, done in enumerate(index.get('completed', [])):
                budget.work()
                if number >= MAX_FILES:
                    raise _PublicationLimit('PUBLICATION_SOURCE_BUDGET')
                name, visit = done['name'], done['visit']
                entry = entries[name]
                if entry.get('kind') not in {'engine', 'business'} or entry.get('parent'):
                    continue
                if type(visit) is not int or visit < 1:
                    raise ValueError('PUBLICATION_VISIT_INVALID')
                state = index['nodes'][core._node_key(name, visit)]
                source_path = core._cache_path_for(store, index, entry, visit)
                cached, source_raw = _json(source_path, root, budget)
                source_bytes += len(source_raw)
                if source_bytes > MAX_SOURCE_BYTES:
                    raise _PublicationLimit('PUBLICATION_SOURCE_BUDGET')
                latest = (cached.get('continuations') or [cached])[-1]
                machine = latest.get('machine') or {}
                digest = hashlib.sha256(source_raw).hexdigest()
                if (state.get('status') not in {'COMMITTED', 'DEGRADED', 'FAILED'}
                        or state.get('visit') != visit or state.get('cache_sha256') != digest
                        or cached.get('node') != name or cached.get('kind') != entry['kind']
                        or cached.get('visit') != visit or machine.get('trace_id') != trace
                        or (machine.get('dispatch') or {}).get('actor') == 'sub_agent'):
                    continue
                ordinal = cached.get('ordinal')
                if type(ordinal) is not int or ordinal < 0:
                    continue
                revisit = machine.get('revisit') or {}
                # Native Engine writes the closing node receipt after that same
                # commit rebases the catalog. The accepted cache retains the
                # old position. Only this proven node/visit gets the extra name;
                # plans and arbitrary ordinal aliases gain no authority.
                closing_ordinal = (entry['ordinal'] if revisit.get('reason') == 'graph_backedge'
                    and revisit.get('source') == name and revisit.get('source_visit') == visit
                    and type(revisit.get('source_visit')) is int else None)
                accepted.append((name, visit, ordinal, source_path, digest, closing_ordinal))
            rows = []
            with os.scandir(public) as paths:
                for number, item in enumerate(paths):
                    budget.scan()
                    path = Path(item.path)
                    if number >= MAX_FILES:
                        raise _PublicationLimit('PUBLICATION_FILE_BUDGET')
                    match = _BLOCK.fullmatch(path.name)
                    if not match or (cache.name, path.name) in previous:
                        continue
                    matches = []
                    for item in accepted:
                        budget.work()
                        if ((int(match[2]) == item[2] + 1
                                or match[1] == 'node' and match[5] is None
                                and item[5] is not None and int(match[2]) == item[5] + 1)
                                and match[3] == core._safe_name(item[0]) and int(match[4]) == item[1]):
                            matches.append(item)
                    if len(matches) != 1:
                        continue
                    name, visit, ordinal, source_path, source_digest, _ = matches[0]
                    raw = _bytes(path, root, budget)
                    raw.decode('utf-8')
                    digest = hashlib.sha256(raw).hexdigest()
                    if match[5] and match[5] != digest:
                        raise ValueError('PUBLICATION_BLOCK_CHANGED')
                    rows.append(dict(ref=f'⟦engine:{cache.name}/{path.name}⟧', bytes=len(raw), sha256=digest,
                        node=name, visit=visit, source_cache=source_path.relative_to(cache).as_posix(),
                        source_sha256=source_digest, _path=str(path), _source_path=str(source_path),
                        _order=(ordinal, 0 if match[1] == 'plan' else 1, visit, path.name)))
                    if len(rows) > MAX_FILES:
                        raise _PublicationLimit('PUBLICATION_FILE_BUDGET')
            # A changing index or turn is not a stable proof; retry on another final.
            if (index_raw != _bytes(cache / '_index.json', root, budget)
                    or turn_raw != _bytes(turn_path, root, budget)
                    or life_raw != _bytes(cache / '_host_lifecycle.json', root, budget)):
                continue
            if rows:
                groups.append(dict(cache_name=cache.name, trace_id=trace, source_id=source_id,
                    blocks=sorted(rows, key=lambda row: row['_order']),
                    _proof=dict(budget=budget, files=[(str(path), hashlib.sha256(raw).hexdigest()) for path, raw in [
                        (cache / '_index.json', index_raw), (turn_path, turn_raw),
                        (cache / '_host_lifecycle.json', life_raw)]])))
        except _PublicationLimit:
            return []
        except Exception:  # A malformed Engine artifact is unavailable proof, never a model failure.
            continue
    return groups


def unchanged(root, candidate):
    try:
        # This private object is retained by the returned candidates only. All
        # caches/gaps from one project and their later validations share it;
        # copying serialized file proofs cannot obtain fresh verification quota.
        proof = candidate['_proof']
        if type(proof) is not dict or set(proof) != {'budget', 'files'}:
            return False
        budget = proof['budget']
        if type(budget) is not _Budget or budget.exhausted:
            return False
        checks = list(proof['files'])
        for row in candidate['blocks']:
            checks.extend([(row['_path'], row['sha256']), (row['_source_path'], row['source_sha256'])])
        return all(hashlib.sha256(_bytes(Path(path), root, budget)).hexdigest() == digest for path, digest in checks)
    except (OSError, ValueError):
        return False
