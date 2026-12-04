"""Bounded, best-effort diagnostics writer; never waits on the model event loop."""
from __future__ import annotations

import atexit
import json
import logging
import os
import queue
import threading
from pathlib import Path

logger = logging.getLogger(__name__)
_TRACE_FILE_MAX_BYTES = 1024 * 1024
_TRACE_BACKUPS = 3
_TRACE_PENDING = 4


def _bound_existing_segment(path: Path, limit: int) -> None:
    """Migrate a legacy oversized log using at most one segment of memory.

    Retention is diagnostic-only: discard the partial first line, preserving
    complete recent lines. Replacement is atomic under the writer's lock.
    """
    if not path.exists() or path.stat().st_size <= limit:
        return
    with path.open('rb') as source:
        source.seek(-limit, os.SEEK_END)
        tail = source.read(limit)
    newline = tail.find(b'\n')
    tail = tail[newline + 1:] if newline >= 0 else b''
    temporary = Path(str(path) + '.trim.tmp')
    try:
        temporary.write_bytes(tail)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def write_trace_payload(path: Path, payload: dict, *, max_bytes: int | None = None,
                        backups: int | None = None) -> bool:
    """Append one complete line under a nonblocking process lock, with fixed disk budget."""
    limit = _TRACE_FILE_MAX_BYTES if max_bytes is None else max_bytes
    keep = _TRACE_BACKUPS if backups is None else backups
    try:
        raw = (json.dumps(payload, ensure_ascii=True, separators=(',', ':'), allow_nan=False) + '\n').encode('utf-8')
        if limit < 1 or keep < 0 or len(raw) > limit:
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(str(path) + '.lock', os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(descriptor, 'r+b') as lock:
            if os.fstat(lock.fileno()).st_size == 0:
                lock.write(b'0')
                lock.flush()
            lock.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                for number in range(keep + 1):
                    segment = path if number == 0 else Path(str(path) + f'.{number}')
                    _bound_existing_segment(segment, limit)
                if path.exists() and path.stat().st_size + len(raw) > limit:
                    if keep:
                        Path(str(path) + f'.{keep}').unlink(missing_ok=True)
                        for number in range(keep - 1, 0, -1):
                            source = Path(str(path) + f'.{number}')
                            if source.exists():
                                os.replace(source, str(path) + f'.{number + 1}')
                        os.replace(path, str(path) + '.1')
                    else:
                        path.unlink()
                with path.open('a+b') as handle:
                    original_size = handle.tell()
                    try:
                        handle.write(raw)
                        handle.flush()
                    except OSError:
                        handle.truncate(original_size)
                        raise
            finally:
                lock.seek(0)
                if os.name == 'nt':
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        return True
    except (OSError, TypeError, ValueError, RecursionError):
        return False


class StreamTraceWriter:
    """One daemon worker, a bounded queue, and explicit loss counters."""

    def __init__(self, *, max_pending: int = _TRACE_PENDING, write=None) -> None:
        if max_pending < 1:
            raise ValueError('max_pending must be positive')
        self._queue = queue.Queue(maxsize=max_pending)
        self._write = write or write_trace_payload
        self._condition = threading.Condition()
        self._pending = 0
        self._closed = False
        self._stats = dict(accepted=0, written=0, write_failed=0, dropped_queue_full=0, dropped_closed=0)
        self._thread = threading.Thread(target=self._run, name='soulbot-stream-trace', daemon=True)
        self._thread.start()

    def submit(self, path: Path, payload: dict) -> bool:
        with self._condition:
            if self._closed:
                self._stats['dropped_closed'] += 1
                return False
            try:
                self._queue.put_nowait((path, payload))
            except queue.Full:
                self._stats['dropped_queue_full'] += 1
                return False
            self._pending += 1
            self._stats['accepted'] += 1
            return True

    def _run(self) -> None:
        while True:
            with self._condition:
                if self._closed and self._pending == 0:
                    return
            try:
                path, payload = self._queue.get(timeout=0.05)
            except queue.Empty:
                continue
            success = False
            try:
                success = bool(self._write(path, payload))
            except Exception:  # noqa: BLE001 - diagnostics cannot fail a model request
                pass
            finally:
                with self._condition:
                    self._pending -= 1
                    self._stats['written' if success else 'write_failed'] += 1
                    failures = self._stats['write_failed']
                    self._condition.notify_all()
                self._queue.task_done()
                # Logging handlers may themselves use disk. Never hold the
                # submission lock while logging, and bound repeated warnings.
                if not success and failures & (failures - 1) == 0:
                    logger.warning('ACP boundary diagnostic write failed; count=%d', failures)

    def stats(self) -> dict:
        with self._condition:
            return {**self._stats, 'pending': self._pending, 'closed': self._closed}

    def drain(self, timeout: float = 0.25) -> bool:
        with self._condition:
            return self._condition.wait_for(lambda: self._pending == 0, timeout=max(0, timeout))

    def close(self, timeout: float = 0.25) -> bool:
        with self._condition:
            self._closed = True
        self._thread.join(timeout=max(0, timeout))
        return not self._thread.is_alive()


_writer: StreamTraceWriter | None = None
_writer_lock = threading.Lock()


def submit_stream_trace(path: Path, payload: dict) -> bool:
    global _writer
    with _writer_lock:
        if _writer is None:
            _writer = StreamTraceWriter()
        writer = _writer
    payload['writer_stats_before_submit'] = writer.stats()
    return writer.submit(path, payload)


def drain_stream_traces(timeout: float = 0.25) -> bool:
    with _writer_lock:
        writer = _writer
    return writer is None or writer.drain(timeout)


def stream_trace_stats() -> dict:
    """Expose queue/disk loss even when the last diagnostic could not be written."""
    with _writer_lock:
        writer = _writer
    return writer.stats() if writer is not None else {}


def close_stream_traces(timeout: float = 0.25) -> bool:
    with _writer_lock:
        writer = _writer
    return writer is None or writer.close(timeout)


atexit.register(close_stream_traces)
