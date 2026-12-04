"""Read an OS process birth identity without command lines or process signals."""
from __future__ import annotations

import os
import subprocess
import sys
from functools import lru_cache
from pathlib import Path


def _read_identity(pid: int) -> str | None:
    if pid <= 0:
        return None
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4)]
        kernel.GetProcessTimes.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            created, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
            if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                          ctypes.byref(kernel_time), ctypes.byref(user_time)):
                return None
            ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
            return f'windows-filetime:{ticks}'
        finally:
            kernel.CloseHandle(handle)
    if sys.platform.startswith('linux'):
        try:
            # Field 2 (comm) may contain spaces or parentheses; fields after its
            # final ')' begin at field 3, so field 22 is index 19 here.
            stat = Path(f'/proc/{pid}/stat').read_text()
            fields = stat[stat.rindex(')') + 2:].split()
            born = int(fields[19])
            boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
            return f'linux-boot-start:{boot}:{born}'
        except (OSError, ValueError, IndexError):
            return None
    if sys.platform == 'darwin':
        try:
            value = subprocess.run(['ps', '-p', str(pid), '-o', 'lstart='],
                                   capture_output=True, text=True, timeout=2, check=True).stdout.strip()
            return f'darwin-lstart:{value}' if value else None
        except (OSError, subprocess.SubprocessError):
            return None
    return None


class _IdentityUnavailable(Exception):
    """An inconclusive OS read must not become a cached negative identity."""


@lru_cache(maxsize=4)
def _own_identity(pid: int) -> str:
    identity = _read_identity(pid)
    if identity is None:
        # lru_cache does not retain raised exceptions. A later registration can
        # retry a transient OS failure, while established births stay immutable.
        raise _IdentityUnavailable
    return identity


def process_identity(pid: int) -> str | None:
    """Unknown identity is inconclusive, never proof that an owner is dead.

    Cache only this process's immutable birth identity. Other PIDs must always
    be reread because the OS can reuse them while this process stays alive.
    """
    if pid != os.getpid():
        return _read_identity(pid)
    try:
        return _own_identity(pid)
    except _IdentityUnavailable:
        return None
