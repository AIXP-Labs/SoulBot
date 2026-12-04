"""Bounded, cancellation-safe Session admission/deletion fences.

Only lifecycle operations use these locks, never producer execution or runtime
heartbeats. Each physical run DB has at most 256 lazily created stripe files.
Unrelated Sessions can collide on a stripe and briefly serialize admission.
Files are never unlinked: replacing a locked inode would create two owners.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import os
import stat
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from .models import SessionKey


STRIPE_COUNT = 256


@dataclass
class _Entry:
    lock: threading.Lock
    users: int = 0


_entries: dict[tuple[object, int], _Entry] = {}
_guard = threading.RLock()
_open_fds: set[int] = set()


def _before_fork() -> None:
    _guard.acquire()


def _after_parent_fork() -> None:
    _guard.release()


def _after_fork() -> None:
    global _entries, _guard, _open_fds
    # A forked child must not keep its parent's flock alive after that parent
    # dies. Closing an inherited descriptor does not unlock the parent's copy.
    for fd in _open_fds:
        os.close(fd)
    _open_fds = set()
    _entries = {}
    _guard = threading.RLock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(
        before=_before_fork, after_in_parent=_after_parent_fork, after_in_child=_after_fork,
    )


def _stripe(key: SessionKey) -> int:
    # JSON preserves tuple boundaries even for caller-controlled separators.
    value = json.dumps([key.app_name, key.user_id, key.session_id], ensure_ascii=True)
    return hashlib.sha256(value.encode("utf-8")).digest()[0]


def _check(path: Path, *, directory: bool = False) -> os.stat_result:
    value = path.lstat()
    if stat.S_ISLNK(value.st_mode) or getattr(value, "st_file_attributes", 0) & 0x400:
        raise RuntimeError("Run lifecycle fence cannot use a symlink/reparse point")
    if directory:
        valid = stat.S_ISDIR(value.st_mode)
    else:
        valid = stat.S_ISREG(value.st_mode) and value.st_nlink == 1
    if not valid:
        raise RuntimeError("Invalid run lifecycle fence file identity")
    return value


def _identity(value: os.stat_result) -> tuple[int, int]:
    return value.st_dev, value.st_ino


def _open_file(db_path: Path, stripe: int) -> tuple[int, Path]:
    directory = db_path.with_name(f".{db_path.name}.lifecycle")
    directory.mkdir(mode=0o700, exist_ok=True)
    before = _check(directory, directory=True)
    path = directory / f"{stripe:02x}.lock"
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    with _guard:
        fd = os.open(path, flags, 0o600)
        _open_fds.add(fd)
    try:
        opened = os.fstat(fd)
        current = _check(path)
        if (
            _identity(opened) != _identity(current)
            or not stat.S_ISREG(opened.st_mode)
            or opened.st_nlink != 1
            or _identity(_check(directory, directory=True)) != _identity(before)
        ):
            raise RuntimeError("Run lifecycle fence changed while opening")
        if opened.st_size == 0:
            os.write(fd, b"\0")
        return fd, path
    except BaseException:
        _close_file(fd)
        raise


def _close_file(fd: int) -> None:
    with _guard:
        os.close(fd)
        _open_fds.discard(fd)


def _try_lock(fd: int) -> bool:
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            return False
        raise


def _unlock(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


@asynccontextmanager
async def session_lifecycle_lock(
    namespace: object, db_path: Path | None, key: SessionKey,
) -> AsyncIterator[None]:
    """Coordinate managers/loops/processes, without blocking a worker on a lock.

    In-memory databases use the store object's identity and only the process
    fence. File DBs use their opened canonical SQLite filename as namespace.
    """
    stripe = _stripe(key)
    registry_key = namespace, stripe
    with _guard:
        entry = _entries.get(registry_key)
        if entry is None:
            entry = _Entry(threading.Lock())
            _entries[registry_key] = entry
        entry.users += 1
    acquired = locked = False
    fd = None
    pid = os.getpid()
    try:
        while not acquired:
            acquired = entry.lock.acquire(blocking=False)
            if not acquired:
                await asyncio.sleep(0.01)
        if db_path is not None:
            fd, path = _open_file(db_path, stripe)
            while not locked:
                locked = _try_lock(fd)
                if not locked:
                    await asyncio.sleep(0.01)
            if _identity(os.fstat(fd)) != _identity(_check(path)):
                raise RuntimeError("Run lifecycle fence changed while waiting")
        yield
    finally:
        try:
            if locked and os.getpid() == pid:
                _unlock(fd)
        finally:
            if fd is not None and os.getpid() == pid:
                _close_file(fd)
            if acquired:
                entry.lock.release()
            with _guard:
                entry.users -= 1
                if entry.users == 0 and _entries.get(registry_key) is entry:
                    _entries.pop(registry_key)
