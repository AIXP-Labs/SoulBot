"""Bounded filesystem work for the Host's read-only HTTP projections.

This does not interpret or execute SoulRun programs. Successful digests always
cover complete files; a resource limit aborts the whole projection explicitly.
"""
from __future__ import annotations

import asyncio
import codecs
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from dataclasses import dataclass
import hashlib
import io
import os
from pathlib import Path
import stat
import threading
from typing import Callable, TypeVar

from fastapi import HTTPException

READ_CHUNK_BYTES = 64 * 1024
MAX_HASH_FILE_BYTES = 8 * 1024 * 1024
MAX_METADATA_BYTES = 2 * 1024 * 1024
MAX_REQUEST_READ_BYTES = 16 * 1024 * 1024
MAX_VIEW_BLOCKS = 256
MAX_VIEW_ENTRIES = 4096
MAX_VIEW_FILE_READS = 4096
MAX_VIEW_WORKERS = 2


class HostViewResourceLimit(Exception):
    def __init__(self, limit: str):
        self.limit = limit
        super().__init__(limit)


@dataclass
class ViewReadBudget:
    total_limit: int = MAX_REQUEST_READ_BYTES
    file_limit: int = MAX_HASH_FILE_BYTES
    metadata_limit: int = MAX_METADATA_BYTES
    block_limit: int = MAX_VIEW_BLOCKS
    entry_limit: int = MAX_VIEW_ENTRIES
    bytes_read: int = 0
    bytes_reserved: int = 0
    blocks: int = 0
    entries: int = 0
    file_reads: int = 0
    requested_bytes: int = 0

    def verification(self, size: int) -> None:
        # total_limit retains logical file admission. Meter both passes and
        # their one-byte EOF requests separately, before reading any content.
        if self.file_reads >= MAX_VIEW_FILE_READS:
            raise HostViewResourceLimit('file-read-count')
        cost = 2 * (size + 1)
        if cost > 2 * self.total_limit + 2 * MAX_VIEW_FILE_READS - self.requested_bytes:
            raise HostViewResourceLimit('read-request-bytes')
        self.file_reads += 1
        self.requested_bytes += cost

    def consume(self, amount: int) -> None:
        if amount > self.bytes_reserved - self.bytes_read:
            raise HostViewResourceLimit('total-bytes')
        self.bytes_read += amount

    def reserve(self, amount: int) -> None:
        if amount > self.total_limit - self.bytes_reserved:
            raise HostViewResourceLimit('total-bytes')
        # Failed/changed reads do not refund work already admitted.
        self.bytes_reserved += amount

    def block(self) -> None:
        if self.blocks >= self.block_limit:
            raise HostViewResourceLimit('block-count')
        self.blocks += 1

    def entry(self) -> None:
        if self.entries >= self.entry_limit:
            raise HostViewResourceLimit('entry-count')
        self.entries += 1


_BUDGET: ContextVar[ViewReadBudget | None] = ContextVar('soulbot_host_view_read_budget', default=None)


def view_budget() -> ViewReadBudget:
    return _BUDGET.get() or ViewReadBudget()


def has_view_budget() -> bool:
    return _BUDGET.get() is not None


def _open_plain(path: Path):
    # Callers still prove the logical Host root/owner and every path component.
    # Recheck the opened regular-file identity, without claiming an OS sandbox.
    path = Path(path)
    before = path.lstat()
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
            or getattr(before, 'st_file_attributes', 0) & 0x400):
        raise OSError('Unsafe Host projection file')
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if ((opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
                or not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1):
            raise OSError('Host projection file changed while opening')
        return os.fdopen(fd, 'rb'), opened
    except BaseException:
        os.close(fd)
        raise


def _chunks(reader, info: os.stat_result, budget: ViewReadBudget):
    size = info.st_size
    if size > budget.file_limit:
        raise HostViewResourceLimit('file-bytes')
    budget.reserve(size)
    budget.verification(size)
    def identity(value):
        return (value.st_dev, value.st_ino, value.st_mode, value.st_nlink,
                value.st_size, value.st_mtime_ns, value.st_ctime_ns)
    initial = identity(info)
    first_digest = hashlib.sha256()
    remaining = size
    while remaining:
        chunk = reader.read(min(READ_CHUNK_BYTES, remaining))
        if not chunk:
            raise OSError('Host projection file shortened during read')
        budget.consume(len(chunk))
        first_digest.update(chunk)
        remaining -= len(chunk)
        yield chunk
    if reader.read(1) or identity(os.fstat(reader.fileno())) != initial:
        raise OSError('Host projection file changed during read')
    reader.seek(0)
    second_digest = hashlib.sha256()
    remaining = size
    while remaining:
        chunk = reader.read(min(READ_CHUNK_BYTES, remaining))
        if not chunk:
            raise OSError('Host projection file changed during verification')
        remaining -= len(chunk)
        second_digest.update(chunk)
    if (reader.read(1) or identity(os.fstat(reader.fileno())) != initial
            or second_digest.digest() != first_digest.digest()):
        raise OSError('Host projection file changed during verification')


def read_metadata(path: Path) -> bytes:
    budget = view_budget()
    reader, info = _open_plain(path)
    with reader:
        if info.st_size > budget.metadata_limit:
            raise HostViewResourceLimit('metadata-bytes')
        return b''.join(_chunks(reader, info, budget))


def read_json_object(path: Path) -> dict:
    import json

    try:
        value = json.loads(read_metadata(path).decode('utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def digest_prefix(path: Path, prefix_bytes: int, *, required_text: tuple[str, ...] = ()) -> tuple[int, str, bytes, os.stat_result, str, bool]:
    """Hash every byte, retain a bounded visible prefix and first display header."""
    budget = view_budget()
    digest = hashlib.sha256()
    prefix = bytearray()
    header = None
    pending = ''
    decoder = codecs.getincrementaldecoder('utf-8')('replace')
    needles = tuple(text.encode('utf-8') for text in required_text)
    found = set()
    tail = b''
    tail_bytes = max((len(value) - 1 for value in needles), default=0)
    if tail_bytes > budget.metadata_limit:
        raise HostViewResourceLimit('metadata-bytes')

    def capture_header(text: str, *, final=False) -> None:
        nonlocal header, pending
        if header is not None:
            return
        pending += text
        lines = pending.splitlines(keepends=True)
        pending = ''
        for index, line in enumerate(lines):
            complete = final or line.endswith(('\n', '\r', '\v', '\f', '\x1c', '\x1d', '\x1e', '\x85', '\u2028', '\u2029'))
            if not complete and index == len(lines) - 1:
                pending = line
                break
            value = line.strip()
            if value and value != '·····':
                if len(value.encode('utf-8')) > budget.metadata_limit:
                    raise HostViewResourceLimit('metadata-bytes')
                header = value
                return
        if len(pending.encode('utf-8')) > budget.metadata_limit:
            raise HostViewResourceLimit('metadata-bytes')

    reader, info = _open_plain(path)
    with reader:
        for chunk in _chunks(reader, info, budget):
            digest.update(chunk)
            if needles and len(found) != len(needles):
                searched = tail + chunk
                found.update(index for index, needle in enumerate(needles) if needle in searched)
                tail = searched[-tail_bytes:] if tail_bytes else b''
            if len(prefix) < prefix_bytes:
                prefix.extend(chunk[:prefix_bytes - len(prefix)])
            if header is None:
                capture_header(decoder.decode(chunk))
        if header is None:
            capture_header(decoder.decode(b'', final=True), final=True)
    return info.st_size, digest.hexdigest(), bytes(prefix), info, header or '', len(found) == len(needles)


def text_window(path: Path, offset: int, limit: int, *, translate_newlines=False) -> tuple[str, int, str]:
    """Strictly decode/hash a bounded full file while retaining only a character window."""
    budget = view_budget()
    decoder = codecs.getincrementaldecoder('utf-8')('strict')
    if translate_newlines:
        decoder = io.IncrementalNewlineDecoder(decoder, translate=True)
    digest = hashlib.sha256()
    parts = []
    total = 0

    def capture(text):
        nonlocal total
        start, end = max(offset - total, 0), min(offset + limit - total, len(text))
        if end > start:
            parts.append(text[start:end])
        total += len(text)

    reader, info = _open_plain(path)
    with reader:
        for chunk in _chunks(reader, info, budget):
            digest.update(chunk)
            capture(decoder.decode(chunk))
        capture(decoder.decode(b'', final=True))
    return ''.join(parts), total, digest.hexdigest()


_WORK_LOCK = threading.Lock()
_WORK_POOL: ThreadPoolExecutor | None = None
_WORK_SLOTS: threading.BoundedSemaphore | None = None


def _reset_after_fork():
    global _WORK_LOCK, _WORK_POOL, _WORK_SLOTS
    _WORK_LOCK = threading.Lock()
    _WORK_POOL = _WORK_SLOTS = None


if hasattr(os, 'register_at_fork'):
    os.register_at_fork(after_in_child=_reset_after_fork)


def _workers():
    global _WORK_POOL, _WORK_SLOTS
    with _WORK_LOCK:
        if _WORK_POOL is None:
            _WORK_POOL = ThreadPoolExecutor(max_workers=MAX_VIEW_WORKERS, thread_name_prefix='host-view')
            _WORK_SLOTS = threading.BoundedSemaphore(MAX_VIEW_WORKERS)
        return _WORK_POOL, _WORK_SLOTS


_T = TypeVar('_T')


async def project_host_view(operation: Callable[[], _T]) -> _T:
    """No queued requests; cancellation never releases a still-running worker."""
    pool, slots = _workers()
    if not slots.acquire(blocking=False):
        raise HTTPException(503, detail={'code': 'HOST_VIEW_BUSY'})
    context = copy_context()

    def project():
        token = _BUDGET.set(ViewReadBudget())
        try:
            return operation()
        finally:
            _BUDGET.reset(token)

    try:
        future = pool.submit(context.run, project)
    except BaseException:
        slots.release()
        raise
    # The concurrent future finishes only after the actual worker ends, even
    # if the requesting event loop has cancelled its asynchronous waiter.
    future.add_done_callback(lambda _future: slots.release())
    wrapped = asyncio.wrap_future(future)
    wrapped.add_done_callback(lambda value: None if value.cancelled() else value.exception())
    try:
        return await asyncio.shield(wrapped)
    except HostViewResourceLimit as exc:
        raise HTTPException(413, detail={'code': 'HOST_VIEW_RESOURCE_LIMIT', 'limit': exc.limit}) from None
