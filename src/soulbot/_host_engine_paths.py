"""Host sidecar identity and static path checks, separate from SoulRun state."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat

from ._path_identity import path_key as path_key, windows_root_key as windows_root_key, resolved_path_key


class UnsafeHostMetadataPath(ValueError):
    """An existing Host sidecar component is a link or has the wrong type."""


def root_key(root: Path) -> str:
    return resolved_path_key(root)


def state_roots(root: Path) -> tuple[Path, ...]:
    """Canonical state first, then the known v1 extended-spelling sidecar.

    The ordinary v1 digest remains canonical. Existing extended-only bindings
    are read in place; neither those files nor their old fence inodes move.
    Resolved Paths keep extended prefixes when needed for Windows long I/O.
    """
    root = Path(root).resolve()
    key = root_key(root)
    keys = [key]
    if os.name == 'nt':
        if key.startswith('\\\\') and not key.startswith('\\\\?\\'):
            keys.append('\\\\?\\unc\\' + key[2:])
        elif len(key) >= 3 and key[1:3] == ':\\':
            keys.append('\\\\?\\' + key)
    return tuple(root.parent / '.soulbot_engine_sessions' /
                 hashlib.sha256(value.encode()).hexdigest()[:32] for value in dict.fromkeys(keys))


def _check(value: os.stat_result, *, directory: bool) -> None:
    valid = (stat.S_ISDIR(value.st_mode) if directory else
             stat.S_ISREG(value.st_mode) and value.st_nlink == 1)
    if (stat.S_ISLNK(value.st_mode) or getattr(value, 'st_file_attributes', 0) & 0x400
            or not valid):
        raise UnsafeHostMetadataPath('Unsafe Host Engine metadata path')


def metadata_directory(root: Path, directory: Path, *, create: bool = False) -> bool:
    """Check every logical sidecar ancestor, before and after each mkdir.

    The physical Agent parent is the configured trust anchor. From that parent
    onward no metadata root/digest/owners/fence component may be a link, even
    to another directory inside the same root. This is a static Host path
    policy, not an OS sandbox against arbitrary concurrent local replacement.
    Ordinary I/O errors propagate separately from unsafe existing paths.
    """
    anchor = Path(root).resolve().parent
    relative = directory.relative_to(anchor)
    if not relative.parts or relative.parts[0] != '.soulbot_engine_sessions':
        raise UnsafeHostMetadataPath('Host metadata escaped its sidecar namespace')
    for current in (anchor, *(anchor.joinpath(*relative.parts[:i])
                             for i in range(1, len(relative.parts) + 1))):
        try:
            value = current.lstat()
        except FileNotFoundError:
            if not create:
                return False
            # Parents have already been checked. Do not recursively traverse
            # an unchecked metadata ancestor through mkdir(parents=True).
            current.mkdir(mode=0o700, exist_ok=True)
            value = current.lstat()
        _check(value, directory=True)
    return True


def metadata_file(root: Path, target: Path) -> bool:
    if not metadata_directory(root, target.parent):
        return False
    try:
        value = target.lstat()
    except FileNotFoundError:
        return False
    _check(value, directory=False)
    return True
