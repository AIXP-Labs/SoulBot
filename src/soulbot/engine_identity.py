"""Host ownership of an unchanged native Engine session identity.

Native session IDs and historical records are not rewritten. Reusing a native
SID for another Host owner fails closed before preparation. The Host binding is
separate from executor state and never supplies an execution decision.
"""
from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
import stat

from .runs.lifecycle_lock import session_lifecycle_lock
from .runs.models import SessionKey
from ._owner_publication import publish_owner
from ._host_engine_paths import (
    UnsafeHostMetadataPath, metadata_directory, metadata_file, path_key, root_key, state_roots,
)


class EngineOwnershipError(RuntimeError):
    """An existing physical Engine session belongs to another/unknown owner."""


class EngineOwnerStorageError(RuntimeError):
    """Host owner publication failed before native execution; safe to retry."""


_OWNER: ContextVar[tuple[str, str, frozenset[str] | None, str | None] | None] = ContextVar(
    "soulbot_engine_session_owner", default=None,
)


def host_cache_path_safe(root: Path, path: Path, *, directory: bool = False,
                         missing: bool = False) -> bool:
    """Check logical Host cache components before resolving their containment.

    The bound data root, .execution_cache, numeric cache and each descendant
    component must be plain directories/files. This rejects pre-existing
    links/reparse points, including aliases within the same root. It is Host
    source authorization, not an OS sandbox against arbitrary local swaps.
    Explicit trusted SDK paths are outside this Host-only check.
    """
    root, path = Path(os.path.abspath(root)), Path(os.path.abspath(path))
    try:
        relative = path.relative_to(root)
        if relative.parts and (relative.parts[0] != ".execution_cache"
                               or len(relative.parts) > 1 and not relative.parts[1].isdigit()):
            return False
        components = (root, *(root.joinpath(*relative.parts[:i]) for i in range(1, len(relative.parts) + 1)))
        for current in components:
            try:
                info = current.lstat()
            except FileNotFoundError:
                return missing and current.parent.resolve().is_relative_to(root.resolve())
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                return False
            is_directory = current != path or directory or path == root
            if is_directory:
                if not stat.S_ISDIR(info.st_mode):
                    return False
            elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return False
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError, ValueError):
        return False


def host_cache_safe(cache: Path) -> bool:
    """The Host's native entry files may be absent, but never file aliases."""
    cache = Path(cache)
    root = cache.parent.parent
    if not host_cache_path_safe(root, cache, directory=True):
        return False
    # These are source/owner inputs and native stop/end entry points, not a
    # copy of the executor's schema or state decisions. Optional paths remain
    # optional; SoulRun continues to interpret and update their contents.
    for name in ("_index.json", "_host_lifecycle.json", "_index.lock", "_terminal_facts.json"):
        if not host_cache_path_safe(root, cache / name, missing=True):
            return False
    public = cache / "_public"
    if not host_cache_path_safe(root, public, directory=True, missing=True):
        return False
    if public.exists() and not host_cache_path_safe(root, public / "ended.txt", missing=True):
        return False
    return True


def _json(path: Path) -> dict:
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, "st_file_attributes", 0) & 0x400):
            return {}
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def host_state_root(root: Path) -> Path:
    """Host metadata is a sibling, never an item in SoulRun's cache namespace."""
    return state_roots(root)[0]


def _binding_path(root: Path, session_id: str) -> Path:
    return host_state_root(root) / "owners" / (hashlib.sha256(session_id.encode()).hexdigest()[:32] + ".json")


def binding_user(root: Path, session_id: str, app_name: str | None = None) -> str | None:
    try:
        owner = _binding_owner(root, session_id)
    except (EngineOwnershipError, OSError):
        return None
    return owner[1] if owner is not None and (app_name is None or owner[0] == app_name) else None


def _metadata_layout(root: Path, *, create: bool = False) -> None:
    """Inspect canonical and known legacy sidecars without resolving links."""
    try:
        states = state_roots(root)
        if create:
            metadata_directory(root, states[0], create=True)
            metadata_directory(root, states[0] / '.host_sessions.lifecycle', create=True)
        for state in states:
            metadata_directory(root, state)
            metadata_directory(root, state / 'owners')
            metadata_directory(root, state / '.host_sessions.lifecycle')
    except UnsafeHostMetadataPath as exc:
        raise EngineOwnershipError(str(exc)) from exc


def _binding_owner(root: Path, session_id: str, *, json_reader=None) -> tuple[str, str] | None:
    """Every present v1 alias binding must prove the same physical owner.

    A single old binding is compatible. Conflicting, malformed or unsafe
    bindings are never treated as absence and never silently replaced.
    """
    _metadata_layout(root)
    owner = None
    name = hashlib.sha256(session_id.encode()).hexdigest()[:32] + '.json'
    for state in state_roots(root):
        target = state / 'owners' / name
        try:
            if not metadata_file(root, target):
                continue
        except UnsafeHostMetadataPath as exc:
            raise EngineOwnershipError(str(exc)) from exc
        try:
            value = json_reader(target) if json_reader is not None else json.loads(target.read_text(encoding='utf-8'))
        except ValueError as exc:
            raise EngineOwnershipError('ENGINE_SESSION_OWNERSHIP_CONFLICT: invalid Host owner binding') from exc
        if (not isinstance(value, dict) or value.get('schema') != 'soulbot.engine_owner.v1'
                or not isinstance(value.get('root'), str) or path_key(value['root']) != root_key(root)
                or value.get('session_id') != session_id
                or not isinstance(value.get('app_name'), str)
                or not isinstance(value.get('user_id'), str) or not value['user_id']):
            raise EngineOwnershipError('ENGINE_SESSION_OWNERSHIP_CONFLICT: invalid Host owner binding')
        current = value['app_name'], value['user_id']
        if owner is not None and owner != current:
            raise EngineOwnershipError('ENGINE_SESSION_OWNERSHIP_CONFLICT: equivalent roots have conflicting Host owners')
        owner = current
    return owner


def current_owner(session_id: str):
    owner = _OWNER.get()
    return owner if owner is not None and owner[1] == session_id else None


@contextmanager
def owner_scope(user_id: str, session_id: str, legacy_users=None, app_name: str | None = None):
    token = _OWNER.set((user_id, session_id, frozenset(legacy_users) if legacy_users is not None else None, app_name))
    try:
        yield
    finally:
        _OWNER.reset(token)


def cache_user_matches(cache: Path, session_id: str, user_id: str, *,
                       legacy_users=None, app_name: str | None = None, json_reader=None) -> bool:
    if not host_cache_safe(cache):
        return False
    life = json_reader(cache / "_host_lifecycle.json") if json_reader is not None else _json(cache / "_host_lifecycle.json")
    owner = life.get("user_id")
    try:
        bound = _binding_owner(cache.parent.parent, session_id, json_reader=json_reader)
    except (EngineOwnershipError, OSError):
        return False
    if bound is not None:
        return (bound[1] == user_id and (app_name is None or bound[0] == app_name)
                and owner in (None, "", user_id))
    if owner is not None and owner != "":
        return owner == user_id
    return legacy_users is not None and set(legacy_users) == {user_id}


@asynccontextmanager
async def engine_session_lock(root: Path, session_id: str):
    """Briefly serialize ownership/preparation/actions on the physical native SID."""
    logical_root = Path(root)
    if not host_cache_path_safe(logical_root, logical_root, directory=True):
        raise EngineOwnershipError("Unsafe Host Engine data root")
    root = logical_root.resolve()
    namespace = root_key(root)
    key = SessionKey("engine-session", "native", session_id)
    state = host_state_root(root)
    _metadata_layout(root, create=True)
    entered = False
    try:
        async with session_lifecycle_lock(namespace, state / "host_sessions", key):
            entered = True
            if (not host_cache_path_safe(logical_root, logical_root, directory=True)
                    or root_key(logical_root) != namespace):
                raise EngineOwnershipError("Host Engine data root changed while waiting")
            _metadata_layout(root)
            yield
    except RuntimeError as exc:
        # Lifecycle's unsafe-file checks happen on context entry. Do not
        # relabel exceptions raised by the action protected by this fence.
        if entered:
            raise
        raise EngineOwnershipError('Unsafe Host Engine metadata fence') from exc


async def session_users(service, app_name: str, session_id: str):
    reader = getattr(service, "get_session_users", None)
    return await reader(app_name, session_id) if callable(reader) else None


async def claim_context(ctx) -> None:
    """Called before Agent callbacks or instructions can enter native prepare."""
    try:
        await _claim_context(ctx)
    except OSError as exc:
        # Directory/fence creation happens before the atomic publisher too.
        # These storage failures must share its retryable API classification;
        # existing ownership/unsafe-binding failures retain their own type.
        raise EngineOwnerStorageError('ENGINE_OWNER_PUBLICATION_FAILED') from exc


async def _claim_context(ctx) -> None:
    agent = ctx.agent
    root = getattr(agent, "_engine_data_root", None)
    context = getattr(getattr(ctx, "run_config", None), "context", None) or {}
    channel = context.get("origin_channel") or context.get("channel")
    if channel == "heartbeat":
        return
    if root is None:
        if getattr(agent, "engine_backend", None) == "soulrun":
            raise EngineOwnershipError("SoulRun Agent has no bound Host data root")
        return
    root = Path(os.path.abspath(root))
    try:
        root.lstat()
    except FileNotFoundError:
        root.mkdir(parents=True, exist_ok=True)
    if not host_cache_path_safe(root, root, directory=True):
        raise EngineOwnershipError("Unsafe Host Engine data root")
    session = ctx.session
    app, user, sid = session.app_name, session.user_id, session.id
    if context.get("user_id") not in (None, user):
        raise EngineOwnershipError("ENGINE_SESSION_OWNERSHIP_CONFLICT: request context does not match the Host session user")
    async with (engine_session_lock(root, sid),
                ctx.session_service.session_membership_lock(app, sid)):
        users = await session_users(ctx.session_service, app, sid)
        if not host_cache_path_safe(root, root, directory=True):
            raise EngineOwnershipError("Unsafe Host Engine data root")
        target = _binding_path(root, sid)
        bound = _binding_owner(root, sid)
        if bound is not None and bound != (app, user):
            raise EngineOwnershipError("ENGINE_SESSION_OWNERSHIP_CONFLICT: native session owner is not this Host user")
        cache_root = root / ".execution_cache"
        if not host_cache_path_safe(root, cache_root, directory=True, missing=True):
            raise EngineOwnershipError("Unsafe Host Engine cache root")
        for cache in cache_root.glob("*"):
            if not cache.name.isdigit():
                continue
            if not host_cache_safe(cache):
                raise EngineOwnershipError("Unsafe Host Engine cache path")
            index = _json(cache / "_index.json")
            if index.get("session_id") != sid:
                continue
            if not cache_user_matches(cache, sid, user, legacy_users=users, app_name=app):
                raise EngineOwnershipError("ENGINE_SESSION_OWNERSHIP_CONFLICT: existing cache ownership is different or unproved")
        if not target.exists():
            try:
                metadata_directory(root, target.parent, create=True)
            except UnsafeHostMetadataPath as exc:
                raise EngineOwnershipError(str(exc)) from exc
            _metadata_layout(root)
            value = {"schema": "soulbot.engine_owner.v1", "root": root_key(root),
                     "app_name": app, "user_id": user, "session_id": sid}
            try:
                publish_owner(target, value)
            except FileExistsError:
                # A competing external writer cannot be overwritten even if
                # it did not take our fence. Accept only this exact owner.
                if binding_user(root, sid, app) != user:
                    raise EngineOwnershipError("ENGINE_SESSION_OWNERSHIP_CONFLICT: owner publication conflict") from None
            except OSError as exc:
                raise EngineOwnerStorageError("ENGINE_OWNER_PUBLICATION_FAILED") from exc
