"""Complete, exclusive publication of Host ownership metadata, outside native cache."""
from __future__ import annotations

import ctypes
import errno
import json
import logging
import os
from pathlib import Path
import stat
import sys
import uuid


def _publish_no_replace(source: Path, target: Path) -> None:
    # Windows rename fails if the destination already exists. POSIX rename
    # replaces it, so use the OS's explicit exclusive-rename operation there.
    if os.name == 'nt':
        os.rename(source, target)
        return
    if not (sys.platform.startswith('linux') or sys.platform == 'darwin'):
        raise OSError(errno.ENOTSUP, 'Exclusive Host owner publication is unavailable')
    library = ctypes.CDLL(None, use_errno=True)
    try:
        if sys.platform.startswith('linux'):
            call = library.renameat2
            call.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
            arguments = (-100, os.fsencode(source), -100, os.fsencode(target), 1)  # AT_FDCWD, RENAME_NOREPLACE
        elif sys.platform == 'darwin':
            call = library.renamex_np
            call.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
            arguments = (os.fsencode(source), os.fsencode(target), 4)  # RENAME_EXCL
    except AttributeError as exc:
        raise OSError(errno.ENOTSUP, 'Exclusive Host owner publication is unavailable') from exc
    call.restype = ctypes.c_int
    if call(*arguments) != 0:
        error = ctypes.get_errno()
        raise OSError(error, 'Exclusive Host owner publication failed')


def publish_owner(target: Path, value: dict) -> None:
    """Never expose a partial final file and never replace an existing owner.

    The caller holds the physical-SID fence. A process dying before publish
    leaves only a harmless random temporary name; after publish the complete
    file has a single link, without a hard-link cleanup/crash window.
    """
    target.parent.mkdir(mode=0o700, exist_ok=True)
    parent = target.parent.lstat()
    if (not stat.S_ISDIR(parent.st_mode) or target.parent.is_symlink()
            or getattr(parent, 'st_file_attributes', 0) & 0x400):
        raise OSError(errno.EPERM, 'Unsafe Host owner publication directory')
    temporary = target.parent / ('.p' + uuid.uuid4().hex)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(temporary, flags, 0o600)
    opened = None
    try:
        opened = os.fstat(fd)
        stream = os.fdopen(fd, 'w', encoding='utf-8')
        fd = None  # the file object now owns it, including failure exits
        with stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        current_parent = target.parent.lstat()
        current = temporary.lstat()
        if ((current_parent.st_dev, current_parent.st_ino) != (parent.st_dev, parent.st_ino)
                or (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino)
                or current.st_nlink != 1 or not stat.S_ISREG(current.st_mode)
                or getattr(current_parent, 'st_file_attributes', 0) & 0x400):
            raise OSError(errno.EPERM, 'Host owner publication path changed')
        _publish_no_replace(temporary, target)
        if os.name != 'nt':
            directory_fd = os.open(target.parent, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        original_error = sys.exc_info()[0]
        if fd is not None:
            os.close(fd)
        # Only remove this call's still-owned staging inode, never a final
        # binding or a path another writer replaced.
        try:
            current = temporary.lstat()
        except FileNotFoundError:
            pass
        else:
            if opened is not None and (current.st_dev, current.st_ino) == (opened.st_dev, opened.st_ino):
                try:
                    temporary.unlink()
                except OSError as exc:
                    if original_error is None:
                        raise
                    logging.getLogger(__name__).warning('Host owner staging cleanup failed: %s', type(exc).__name__)
