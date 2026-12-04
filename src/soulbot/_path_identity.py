"""Framework file identity keys, separate from paths used for I/O."""
from __future__ import annotations

import ntpath
import os
from pathlib import Path


def windows_root_key(value: str) -> str:
    """Fold only equivalent DOS/UNC extended prefixes for comparison.

    Other device namespaces and meaningful trailing dots/spaces stay intact.
    A returned key must never replace an extended-length path used for I/O.
    """
    value = ntpath.normpath(value)
    if value[:8].lower() == '\\\\?\\unc\\':
        value = '\\\\' + value[8:]
    elif (value.startswith('\\\\?\\') and len(value) >= 7
          and value[4].isalpha() and value[5:7] == ':\\'):
        value = value[4:]
    return ntpath.normcase(value)


def path_key(value: str) -> str:
    return windows_root_key(value) if os.name == 'nt' else os.path.normcase(os.path.normpath(value))


def resolved_path_key(value: str | os.PathLike[str]) -> str:
    """Resolve filesystem aliases before constructing a comparison key."""
    return path_key(str(Path(value).resolve()))
