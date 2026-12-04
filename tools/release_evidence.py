"""Fixed evidence snapshots of explicitly mutable runtime logs.

Importing this standard-library-only module performs no I/O. A snapshot is an
exclusive, fixed artifact authenticated by bytes/SHA, not an OS immutable file.
Verify that artifact independently of the runtime path. Checking the live
source's original prefix is an explicit, separate operation; no log namespace
is ignored and no old whole-file seal is rewritten.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import stat
from typing import BinaryIO


SCHEMA = "soulbot.runtime_log_evidence.v1"
DEFAULT_MAX_BYTES = 8 * 1024 * 1024
_CHUNK_BYTES = 64 * 1024


def _absolute(path: str | os.PathLike[str]) -> Path:
    # Do not resolve aliases before checking the caller's actual path.
    return Path(os.path.abspath(os.fspath(path)))


def _plain(path: Path, *, directory: bool = False) -> os.stat_result:
    value = path.lstat()
    if stat.S_ISLNK(value.st_mode) or getattr(value, "st_file_attributes", 0) & 0x400:
        raise ValueError("Runtime log evidence cannot use symlinks or reparse points")
    if directory:
        valid = stat.S_ISDIR(value.st_mode)
    else:
        valid = stat.S_ISREG(value.st_mode) and value.st_nlink == 1
    if not valid:
        raise ValueError("Runtime log evidence requires a plain directory or single-link regular file")
    return value


def _parents(path: Path) -> None:
    for parent in path.parents:
        _plain(parent, directory=True)


def _identity(value: os.stat_result) -> tuple[int, int]:
    return value.st_dev, value.st_ino


def _open_source(path: Path) -> BinaryIO:
    _parents(path)
    expected = _plain(path)
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    try:
        opened = os.fstat(fd)
        if _identity(opened) != _identity(expected) or _identity(_plain(path)) != _identity(opened):
            raise ValueError("Runtime log file identity changed while opening")
        _parents(path)
        return os.fdopen(fd, "rb", buffering=0)
    except BaseException:
        os.close(fd)
        raise


def _hash_prefix(source: BinaryIO, size: int, sink: BinaryIO | None = None) -> str:
    digest = hashlib.sha256()
    source.seek(0)
    remaining = size
    while remaining:
        chunk = source.read(min(_CHUNK_BYTES, remaining))
        if not chunk:
            raise ValueError("Runtime log was truncated before the recorded cutoff")
        digest.update(chunk)
        if sink is not None:
            sink.write(chunk)
        remaining -= len(chunk)
    return digest.hexdigest()


def _check_open_identity(source: BinaryIO, path: Path, identity: tuple[int, int], size: int) -> int:
    _parents(path)
    opened = os.fstat(source.fileno())
    if _identity(opened) != identity or _identity(_plain(path)) != identity:
        raise ValueError("Runtime log file identity changed")
    if opened.st_size < size:
        raise ValueError("Runtime log was truncated before the recorded cutoff")
    return opened.st_size


def _metadata(evidence: dict) -> tuple[dict, dict]:
    if not isinstance(evidence, dict) or evidence.get("schema") != SCHEMA:
        raise ValueError("Unsupported runtime log evidence schema")
    snapshot, runtime = evidence.get("snapshot"), evidence.get("runtime_observation")
    if not isinstance(snapshot, dict) or not isinstance(runtime, dict) or runtime.get("mutable") is not True:
        raise ValueError("Invalid runtime log evidence metadata")
    size, digest = snapshot.get("bytes"), snapshot.get("sha256")
    if type(size) is not int or size < 0 or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid snapshot size or SHA256")
    if type(runtime.get("cutoff_bytes")) is not int or runtime["cutoff_bytes"] != size or runtime.get("prefix_sha256") != digest:
        raise ValueError("Runtime prefix and snapshot bindings disagree")
    for value in (snapshot.get("path"), runtime.get("path")):
        if not isinstance(value, str) or not Path(value).is_absolute():
            raise ValueError("Evidence paths must be absolute")
    if os.path.normcase(snapshot["path"]) == os.path.normcase(runtime["path"]):
        raise ValueError("Snapshot must be separate from the mutable runtime log")
    for name in ("device", "inode"):
        if type(runtime.get(name)) is not int or runtime[name] < 0:
            raise ValueError("Invalid runtime file identity")
    return snapshot, runtime


def snapshot_runtime_log(
    source: str | os.PathLike[str], snapshot: str | os.PathLike[str], *, max_bytes: int = DEFAULT_MAX_BYTES,
) -> dict:
    """Exclusively create one bounded cutoff snapshot; parent dirs must exist.

    Appends beyond the initial fstat cutoff are omitted. The source prefix and
    identity are rechecked before success. Detected truncation/rewrite or I/O
    failure raises; only this call's own incomplete output may be removed.
    This is byte/identity observation, not writer attribution or an OS sandbox.
    """
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")
    source_path, snapshot_path = _absolute(source), _absolute(snapshot)
    if os.path.normcase(str(source_path)) == os.path.normcase(str(snapshot_path)):
        raise ValueError("Snapshot must be separate from the mutable runtime log")
    _parents(snapshot_path)
    created = None
    try:
        with _open_source(source_path) as reader:
            value = os.fstat(reader.fileno())
            identity, cutoff = _identity(value), value.st_size
            if cutoff > max_bytes:
                raise ValueError("Runtime log exceeds the snapshot byte limit")
            flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
            fd = os.open(snapshot_path, flags, 0o600)
            created = _identity(os.fstat(fd))
            with os.fdopen(fd, "wb") as writer:
                if _identity(_plain(snapshot_path)) != created:
                    raise ValueError("Snapshot identity changed while opening")
                _parents(snapshot_path)
                digest = _hash_prefix(reader, cutoff, writer)
                writer.flush()
                os.fsync(writer.fileno())
            _check_open_identity(reader, source_path, identity, cutoff)
            if _hash_prefix(reader, cutoff) != digest:
                raise ValueError("Runtime log prefix changed during snapshot")
            _check_open_identity(reader, source_path, identity, cutoff)
        evidence = {"schema": SCHEMA,
            "snapshot": {"path": str(snapshot_path), "sha256": digest, "bytes": cutoff},
            "runtime_observation": {"path": str(source_path), "mutable": True,
                "observed_at_utc": datetime.now(timezone.utc).isoformat(), "device": identity[0], "inode": identity[1],
                "cutoff_bytes": cutoff, "prefix_sha256": digest}}
        verify_runtime_log_snapshot(evidence)
        return evidence
    except BaseException:
        if created is not None:
            try:
                if _identity(_plain(snapshot_path)) == created:
                    snapshot_path.unlink()
            except (OSError, ValueError):
                pass  # Unknown/replaced output is never removed as ours.
        raise


def verify_runtime_log_snapshot(evidence: dict) -> dict:
    """Strict immutable artifact check; does not access the live runtime path."""
    snapshot, _ = _metadata(evidence)
    path = Path(snapshot["path"])
    with _open_source(path) as reader:
        value = os.fstat(reader.fileno())
        if value.st_size != snapshot["bytes"] or _hash_prefix(reader, snapshot["bytes"]) != snapshot["sha256"]:
            raise ValueError("Fixed runtime log snapshot differs from its recorded bytes or SHA256")
        if _check_open_identity(reader, path, _identity(value), snapshot["bytes"]) != snapshot["bytes"]:
            raise ValueError("Fixed runtime log snapshot grew during verification")
    return {"status": "PASS", "snapshot": dict(snapshot)}


def verify_runtime_log_prefix(evidence: dict) -> dict:
    """Explicit live observation: same file identity and original prefix only.

    Rotation, disappearance, truncation or prefix edits fail closed. A later
    verifier that only checks archived evidence should use snapshot verification.
    """
    snapshot, runtime = _metadata(evidence)
    verify_runtime_log_snapshot(evidence)
    path = Path(runtime["path"])
    identity = runtime["device"], runtime["inode"]
    with _open_source(path) as reader:
        _check_open_identity(reader, path, identity, snapshot["bytes"])
        if _hash_prefix(reader, snapshot["bytes"]) != snapshot["sha256"]:
            raise ValueError("Mutable runtime log original prefix changed")
        size = _check_open_identity(reader, path, identity, snapshot["bytes"])
    return {"status": "PASS", "runtime_path": str(path), "cutoff_bytes": snapshot["bytes"],
            "current_bytes": size, "appended_bytes": size - snapshot["bytes"], "prefix_unchanged": True}
