"""Managed local Web-runtime identity and port-conflict primitives."""

from __future__ import annotations

import ctypes
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_LEASE_VERSION = 1
_TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")
_RUNTIME_DIR = ".soulbot_runtime"
_STILL_ACTIVE = 259
_ATOMIC_REPLACE_ATTEMPTS = 4
_ATOMIC_REPLACE_RETRY_SECONDS = 0.01


@dataclass(frozen=True, slots=True)
class RuntimeLease:
    """Identity required to control exactly one managed SoulBot Web process."""

    path: Path
    pid: int
    host: str
    port: int
    agents_dir: Path
    token: str
    shutdown_file: Path
    started_at: float


def runtime_lease_path(
    agents_dir: str | Path,
    host: str,
    port: int,
) -> Path:
    """Return the deterministic lease path for one bind target."""
    resolved_agents = Path(agents_dir).resolve()
    bind_key = hashlib.sha256(
        f"{host.strip().lower()}:{port}".encode("utf-8")
    ).hexdigest()[:16]
    return resolved_agents / "data" / _RUNTIME_DIR / f"web-{bind_key}.json"


def port_is_available(host: str, port: int) -> bool:
    """Probe a bind target with the same ownership policy as the CLI."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    probe = socket.socket(family=family, type=socket.SOCK_STREAM)
    try:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        probe.close()


def find_available_port(
    host: str,
    requested_port: int,
    *,
    max_attempts: int = 100,
) -> int | None:
    """Find a nearby unprivileged port without wrapping to the request."""
    if max_attempts <= 0:
        return None
    candidate = requested_port
    for _ in range(max_attempts):
        candidate += 1
        if candidate > 65535:
            candidate = 1024
        if candidate == requested_port:
            return None
        if port_is_available(host, candidate):
            return candidate
    return None


def _expected_shutdown_file(path: Path, token: str) -> Path:
    return path.with_name(f"{path.stem}-{token}.stop")


def _validate_lease_location(
    path: str | Path,
    agents_dir: str | Path,
    host: str,
    port: int,
) -> Path:
    expected = runtime_lease_path(agents_dir, host, port)
    candidate = Path(path).resolve()
    if candidate != expected:
        raise ValueError("Launcher lease path does not match the bind target")
    return candidate


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(
        f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    try:
        temporary.write_text(content, encoding="utf-8")
        if os.name != "nt":
            temporary.chmod(0o600)
        for attempt in range(_ATOMIC_REPLACE_ATTEMPTS):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if attempt + 1 == _ATOMIC_REPLACE_ATTEMPTS:
                    raise
                time.sleep(_ATOMIC_REPLACE_RETRY_SECONDS)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def publish_runtime_lease(
    path: str | Path,
    *,
    token: str,
    agents_dir: str | Path,
    host: str,
    port: int,
    pid: int | None = None,
) -> RuntimeLease:
    """Publish the identity of a process that already owns its bind socket."""
    if _TOKEN_RE.fullmatch(token) is None:
        raise ValueError("Launcher token must be 32 lowercase hexadecimal chars")
    lease_path = _validate_lease_location(path, agents_dir, host, port)
    resolved_agents = Path(agents_dir).resolve()
    resolved_pid = os.getpid() if pid is None else pid
    if resolved_pid <= 0:
        raise ValueError("Launcher PID must be positive")
    shutdown_file = _expected_shutdown_file(lease_path, token)
    started_at = time.time()
    payload = {
        "version": _LEASE_VERSION,
        "pid": resolved_pid,
        "host": host,
        "port": port,
        "agents_dir": str(resolved_agents),
        "token": token,
        "shutdown_file": str(shutdown_file),
        "started_at": started_at,
    }
    _atomic_write(
        lease_path,
        json.dumps(payload, ensure_ascii=True, sort_keys=True) + "\n",
    )
    return RuntimeLease(
        path=lease_path,
        pid=resolved_pid,
        host=host,
        port=port,
        agents_dir=resolved_agents,
        token=token,
        shutdown_file=shutdown_file,
        started_at=started_at,
    )


def _parse_lease_payload(
    path: Path,
    payload: Any,
    *,
    agents_dir: str | Path,
    host: str,
    port: int,
) -> RuntimeLease | None:
    if not isinstance(payload, dict) or payload.get("version") != _LEASE_VERSION:
        return None
    token = payload.get("token")
    pid = payload.get("pid")
    started_at = payload.get("started_at")
    if (
        not isinstance(token, str)
        or _TOKEN_RE.fullmatch(token) is None
        or not isinstance(pid, int)
        or isinstance(pid, bool)
        or pid <= 0
        or not isinstance(started_at, (int, float))
        or isinstance(started_at, bool)
        or not math.isfinite(started_at)
    ):
        return None
    resolved_agents = Path(agents_dir).resolve()
    expected_shutdown = _expected_shutdown_file(path, token)
    if (
        payload.get("host") != host
        or payload.get("port") != port
        or payload.get("agents_dir") != str(resolved_agents)
        or payload.get("shutdown_file") != str(expected_shutdown)
    ):
        return None
    return RuntimeLease(
        path=path,
        pid=pid,
        host=host,
        port=port,
        agents_dir=resolved_agents,
        token=token,
        shutdown_file=expected_shutdown,
        started_at=float(started_at),
    )


def load_runtime_lease(
    path: str | Path,
    *,
    agents_dir: str | Path,
    host: str,
    port: int,
) -> RuntimeLease | None:
    """Load a strictly validated lease for the requested bind target."""
    try:
        lease_path = _validate_lease_location(path, agents_dir, host, port)
        payload = json.loads(lease_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None
    return _parse_lease_payload(
        lease_path,
        payload,
        agents_dir=agents_dir,
        host=host,
        port=port,
    )


def release_runtime_lease(lease: RuntimeLease) -> None:
    """Remove only files still owned by the supplied instance token."""
    current = load_runtime_lease(
        lease.path,
        agents_dir=lease.agents_dir,
        host=lease.host,
        port=lease.port,
    )
    if current is not None and hmac.compare_digest(current.token, lease.token):
        try:
            lease.path.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        lease.shutdown_file.unlink(missing_ok=True)
    except OSError:
        pass


def request_runtime_shutdown(lease: RuntimeLease) -> None:
    """Request cooperative shutdown through the token-bound control file."""
    _atomic_write(lease.shutdown_file, lease.token + "\n")


def start_shutdown_watcher(
    lease: RuntimeLease,
    on_shutdown: Callable[[], None],
    *,
    poll_interval: float = 0.2,
) -> tuple[threading.Event, threading.Thread]:
    """Watch a managed control file and invoke the callback at most once."""
    stop_watcher = threading.Event()

    def watch() -> None:
        while not stop_watcher.wait(poll_interval):
            try:
                request_token = lease.shutdown_file.read_text(
                    encoding="utf-8"
                ).strip()
            except OSError:
                continue
            if not hmac.compare_digest(request_token, lease.token):
                continue
            try:
                lease.shutdown_file.unlink(missing_ok=True)
            except OSError:
                pass
            on_shutdown()
            return

    watcher = threading.Thread(
        target=watch,
        daemon=True,
        name="soulbot-runtime-shutdown",
    )
    watcher.start()
    return stop_watcher, watcher


def pid_is_alive(pid: int) -> bool:
    """Return whether a PID is alive without signaling it on Windows."""
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return True
        return True

    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.GetExitCodeProcess.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    process = kernel32.OpenProcess(0x1000, False, pid)
    if not process:
        return ctypes.get_last_error() == 5
    try:
        exit_code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(process, ctypes.byref(exit_code)):
            return False
        return exit_code.value == _STILL_ACTIVE
    finally:
        kernel32.CloseHandle(process)


def _process_command_line(pid: int) -> str | None:
    if sys.platform == "win32":
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if shell is None:
            return None
        script = (
            f"$p=Get-CimInstance Win32_Process -Filter 'ProcessId={pid}' "
            "-ErrorAction SilentlyContinue; if($p){[Console]::Out.Write($p.CommandLine)}"
        )
        try:
            creation_flags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                if os.name == "nt"
                else 0
            )
            result = subprocess.run(
                [shell, "-NoProfile", "-NonInteractive", "-Command", script],
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=creation_flags,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return result.stdout.strip() or None

    proc_cmdline = Path(f"/proc/{pid}/cmdline")
    if proc_cmdline.is_file():
        try:
            return proc_cmdline.read_bytes().replace(b"\0", b" ").decode(
                "utf-8", "replace"
            ).strip()
        except OSError:
            return None
    try:
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None


def lease_matches_process(lease: RuntimeLease) -> bool:
    """Revalidate process identity immediately before destructive fallback."""
    if not pid_is_alive(lease.pid):
        return False
    command = _process_command_line(lease.pid)
    if command is None:
        return False
    return (
        re.search(r"(?:^|\s)-m\s+soulbot\s+web(?:\s|$)", command) is not None
        and re.search(
            rf"(?:^|\s)--port(?:=|\s+){lease.port}(?:\s|$)", command
        )
        is not None
        and re.search(
            rf"(?:^|\s)--launcher-token(?:=|\s+){re.escape(lease.token)}(?:\s|$)",
            command,
        )
        is not None
    )


def _windows_argv(command: str) -> list[str] | None:
    """Decode native quoting; never infer Python entry points with a regex."""
    if sys.platform != "win32" or not isinstance(command, str):
        return None
    from ctypes import wintypes

    shell = ctypes.WinDLL("shell32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    shell.CommandLineToArgvW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    shell.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
    kernel.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel.LocalFree.restype = wintypes.HLOCAL
    count = ctypes.c_int()
    pointer = shell.CommandLineToArgvW(command, ctypes.byref(count))
    if not pointer:
        return None
    try:
        return [pointer[i] for i in range(count.value)] if 0 < count.value <= 64 else None
    finally:
        kernel.LocalFree(ctypes.cast(pointer, wintypes.HLOCAL))


def _windows_listener_processes(port: int) -> list[dict[str, Any]]:
    """Read actual TCP owners and process metadata without publishing argv."""
    if sys.platform != "win32" or type(port) is not int or not 1 <= port <= 65535:
        return []
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if shell is None:
        return []
    script = (
        "$ErrorActionPreference='Stop';"
        "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);"
        f"$rows=@(foreach($s in @(Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue))"
        "{$p=Get-CimInstance Win32_Process -Filter ('ProcessId='+$s.OwningProcess) -ErrorAction SilentlyContinue;"
        "if($p){[pscustomobject]@{pid=[int]$p.ProcessId;address=$s.LocalAddress;port=[int]$s.LocalPort;"
        "executable=$p.ExecutablePath;command_line=$p.CommandLine;"
        "started_at=([DateTimeOffset]$p.CreationDate).ToUnixTimeMilliseconds()/1000.0}}});"
        "ConvertTo-Json -InputObject @($rows) -Compress"
    )
    try:
        result = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, check=False, encoding="utf-8", timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode or len(result.stdout) > 131072:
            return []
        rows = json.loads(result.stdout)
        return rows if isinstance(rows, list) and all(isinstance(row, dict) for row in rows) else []
    except (OSError, subprocess.SubprocessError, UnicodeError, ValueError):
        return []


def _lease_from_listener(
    row: dict[str, Any], argv: list[str] | None, agents_dir: str | Path, host: str, port: int,
) -> RuntimeLease | None:
    try:
        if (type(row.get("pid")) is not int or row["pid"] <= 0 or type(row.get("port")) is not int
                or row["port"] != port or ipaddress.ip_address(row.get("address")) != ipaddress.ip_address(host)):
            return None
        started = row.get("started_at")
        if type(started) not in (int, float) or not math.isfinite(started) or started <= 0:
            return None
        expected_python = Path(sys.executable).resolve()
        if (not isinstance(row.get("executable"), str) or Path(row["executable"]).resolve() != expected_python
                or not argv or len(argv) < 4 or Path(argv[0]).resolve() != expected_python
                or argv[1:4] != ["-m", "soulbot", "web"]):
            return None
        values, flags, index = {}, set(), 4
        valued = {"--agents-dir", "--host", "--port", "--launcher-lease", "--launcher-token"}
        boolean = {"--telegram", "--no-telegram", "--frontend-watch"}
        while index < len(argv):
            option = argv[index]
            if option in boolean and option not in flags:
                flags.add(option)
                index += 1
            elif option in valued and option not in values and index + 1 < len(argv):
                values[option] = argv[index + 1]
                index += 2
            else:
                return None
        if (set(values) != valued or {"--telegram", "--no-telegram"}.issubset(flags)
                or values["--host"] != host or values["--port"] != str(port)):
            return None
        agents = Path(agents_dir).resolve()
        # WMI does not attest the listener's working directory.
        if (not Path(values["--agents-dir"]).is_absolute()
                or not Path(values["--launcher-lease"]).is_absolute()
                or Path(values["--agents-dir"]).resolve() != agents
                or _TOKEN_RE.fullmatch(values["--launcher-token"]) is None):
            return None
        path = _validate_lease_location(values["--launcher-lease"], agents, host, port)
        return RuntimeLease(path, row["pid"], host, port, agents, values["--launcher-token"],
                            _expected_shutdown_file(path, values["--launcher-token"]), float(started))
    except (OSError, TypeError, ValueError, OverflowError):
        return None


def recover_runtime_lease(agents_dir: str | Path, host: str, port: int) -> RuntimeLease | None:
    """Recover missing Windows control state in memory from two stable OS reads.

    Requires the same interpreter, exact managed module/options and target root,
    actual listener PID and original control token. Existing state is never
    bypassed or overwritten; HTTP responses are not an ownership credential.
    """
    path = runtime_lease_path(agents_dir, host, port)
    if path.exists() or path.is_symlink():
        return None
    try:
        address = ipaddress.ip_address(host)
        def owners():
            return [row for row in _windows_listener_processes(port)
                    if ipaddress.ip_address(row.get("address")) == address]
        first = owners()
        if len(first) != 1:
            return None
        lease = _lease_from_listener(first[0], _windows_argv(first[0].get("command_line")), agents_dir, host, port)
        if lease is None or owners() != first or path.exists() or path.is_symlink():
            return None
        return lease
    except (OSError, TypeError, ValueError):
        return None


def force_terminate_runtime(lease: RuntimeLease, *, timeout: float = 5.0) -> bool:
    """Terminate only a process whose command line still matches the lease."""
    if not lease_matches_process(lease):
        return False
    try:
        os.kill(lease.pid, signal.SIGTERM)
    except (OSError, ValueError):
        return not pid_is_alive(lease.pid)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not pid_is_alive(lease.pid):
            return True
        time.sleep(0.1)
    if os.name != "nt" and hasattr(signal, "SIGKILL"):
        try:
            os.kill(lease.pid, signal.SIGKILL)
        except OSError:
            pass
    return not pid_is_alive(lease.pid)


__all__ = [
    "RuntimeLease",
    "find_available_port",
    "force_terminate_runtime",
    "lease_matches_process",
    "load_runtime_lease",
    "pid_is_alive",
    "port_is_available",
    "publish_runtime_lease",
    "recover_runtime_lease",
    "release_runtime_lease",
    "request_runtime_shutdown",
    "runtime_lease_path",
    "start_shutdown_watcher",
]
