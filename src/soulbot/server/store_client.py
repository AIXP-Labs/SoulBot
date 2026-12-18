"""Bounded, path-safe client for the GitHub-backed AIAP/AISP store."""

from __future__ import annotations

import logging
import hashlib
import math
import os
import re
import shutil
import stat
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import _private_files
from .._json import loads_strict

MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_METADATA_BYTES = 1024 * 1024
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_PACKAGE_BYTES = 50 * 1024 * 1024
MAX_PACKAGE_FILES = 1000
MAX_PACKAGE_ENTRIES = 2000
MAX_RECURSION_DEPTH = 20
MAX_STORE_LISTING_ITEMS = 500
STORE_REQUEST_TIMEOUT_SECONDS = 15.0
MAX_PACKAGE_DOWNLOAD_SECONDS = 300.0

_ALLOWED_GITHUB_HOSTS = frozenset({
    "api.github.com",
    "raw.githubusercontent.com",
    "objects.githubusercontent.com",
})
_REPO_PART_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
)
_WINDOWS_FORBIDDEN_CHARS = frozenset('<>:"|?*')
_WINDOWS_RESERVED_STEMS = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{index}" for index in range(1, 10)}
    | {f"LPT{index}" for index in range(1, 10)}
)


class StoreClientError(RuntimeError):
    """A safe, user-reportable remote store failure."""


class StoreValidationError(StoreClientError):
    """A caller-supplied store identifier is invalid."""


@dataclass
class _DownloadState:
    files: int = 0
    bytes: int = 0
    entries: int = 0


def validate_github_repo(repo: str) -> str:
    """Validate and normalize an ``owner/repository`` GitHub identifier."""
    normalized = repo.strip()
    parts = normalized.split("/")
    if len(parts) != 2:
        raise StoreValidationError("Invalid repository; expected owner/repository")
    owner, name = parts
    if (
        not owner
        or not name
        or len(owner) > 100
        or len(name) > 100
        or owner in {".", ".."}
        or name in {".", ".."}
        or not owner[0].isascii()
        or not owner[0].isalnum()
        or not name[0].isascii()
        or not name[0].isalnum()
        or any(char not in _REPO_PART_CHARS for char in owner + name)
    ):
        raise StoreValidationError("Invalid repository; use GitHub owner/repository")
    return normalized


def validate_package_name(name: str, suffix: str) -> str:
    """Validate a single safe package directory name."""
    if suffix not in {"_aiap", "_aisop", "_aisp"}:
        raise ValueError("Unsupported package suffix")
    if (
        not name.endswith(suffix)
        or len(name) > 128
        or not name[0].isascii()
        or not name[0].isalnum()
        or any(char not in _REPO_PART_CHARS for char in name)
        or name in {".", ".."}
    ):
        raise StoreValidationError(f"Invalid {suffix[1:].upper()} package name")
    return name


def github_urls(repo: str, store_dir: str = "aiap_store") -> tuple[str, str, str]:
    """Return API, raw-content and repository identifiers for a store."""
    normalized = validate_github_repo(repo)
    if store_dir not in {"aiap_store", "aisp_store"}:
        raise StoreValidationError("Invalid store directory")
    api_base = f"https://api.github.com/repos/{normalized}/contents"
    return (
        f"{api_base}/{store_dir}",
        f"https://raw.githubusercontent.com/{normalized}/main/{store_dir}",
        normalized,
    )


def _validate_github_url(url: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise StoreValidationError("Invalid remote store URL") from exc
    if (
        parsed.scheme != "https"
        or parsed.hostname not in _ALLOWED_GITHUB_HOSTS
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 443}
    ):
        raise StoreValidationError("Remote store URL is not an allowed GitHub endpoint")
    return url


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_github_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_URL_OPENER = urllib.request.build_opener(_SafeRedirectHandler())


def _open_url(request: urllib.request.Request, timeout: float):
    return _URL_OPENER.open(request, timeout=timeout)  # noqa: S310


def _validate_timeout_seconds(value: float, *, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise StoreValidationError(f"{label} must be a finite positive number")
    try:
        normalized = float(value)
    except (OverflowError, ValueError) as exc:
        raise StoreValidationError(
            f"{label} must be a finite positive number"
        ) from exc
    if not math.isfinite(normalized) or normalized <= 0:
        raise StoreValidationError(f"{label} must be a finite positive number")
    return normalized


def read_url_bytes(
    url: str,
    *,
    max_bytes: int,
    headers: dict[str, str] | None = None,
    timeout: float = STORE_REQUEST_TIMEOUT_SECONDS,
) -> bytes:
    """Read a bounded HTTPS response from an allowlisted GitHub host."""
    _validate_github_url(url)
    request_timeout = _validate_timeout_seconds(timeout, label="Remote request timeout")
    request = urllib.request.Request(url, headers=headers or {})  # noqa: S310
    try:
        with _open_url(request, timeout=request_timeout) as response:
            _validate_github_url(response.geturl())
            raw_length = response.headers.get("Content-Length")
            if raw_length:
                try:
                    if int(raw_length) > max_bytes:
                        raise StoreClientError("Remote store response exceeded size limit")
                except ValueError:
                    pass
            data = response.read(max_bytes + 1)
    except StoreClientError:
        raise
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, TimeoutError) as exc:
        raise StoreClientError("Remote store request failed") from exc
    if len(data) > max_bytes:
        raise StoreClientError("Remote store response exceeded size limit")
    return data


def fetch_json(
    url: str,
    *,
    max_bytes: int = MAX_JSON_BYTES,
    headers: dict[str, str] | None = None,
    timeout: float = STORE_REQUEST_TIMEOUT_SECONDS,
) -> Any:
    """Fetch and decode one bounded JSON document."""
    try:
        return loads_strict(
            read_url_bytes(
                url,
                max_bytes=max_bytes,
                headers=headers,
                timeout=timeout,
            ).decode()
        )
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise StoreClientError("Remote store returned invalid JSON") from exc


def fetch_text(
    url: str,
    *,
    max_bytes: int = MAX_METADATA_BYTES,
    timeout: float = STORE_REQUEST_TIMEOUT_SECONDS,
) -> str:
    """Fetch one bounded UTF-8 metadata document."""
    try:
        return read_url_bytes(
            url,
            max_bytes=max_bytes,
            headers={"User-Agent": "SoulBot/1.0"},
            timeout=timeout,
        ).decode()
    except UnicodeDecodeError as exc:
        raise StoreClientError("Remote store returned invalid UTF-8") from exc


def _safe_child_path(parent: Path, name: str) -> Path:
    stem = name.split(".", 1)[0].upper()
    if (
        not name
        or name in {".", ".."}
        or len(name) > 255
        or name.endswith((" ", "."))
        or "/" in name
        or "\\" in name
        or any(char in _WINDOWS_FORBIDDEN_CHARS for char in name)
        or any(unicodedata.category(char).startswith("C") for char in name)
        or stem in _WINDOWS_RESERVED_STEMS
    ):
        raise StoreClientError("Remote store returned an unsafe path component")
    root = parent.resolve(strict=False)
    child = (root / name).resolve(strict=False)
    try:
        child.relative_to(root)
    except ValueError as exc:
        raise StoreClientError("Remote store path escaped destination") from exc
    return child


def _portable_name_key(name: str) -> str:
    """Return a cross-platform collision key for one remote path component."""
    return unicodedata.normalize("NFC", name).casefold()


def _validate_downloaded_package(package_dir: Path, package_name: str) -> None:
    """Require a minimally parseable protocol entry point before installation."""
    if package_name.endswith(("_aiap", "_aisop")):
        entry_name = "main.aisop.json"
    elif package_name.endswith("_aisp"):
        entry_name = "aisp.aisop.json"
    else:
        raise StoreValidationError("Package name has an unsupported protocol suffix")

    entry = package_dir / entry_name
    if not entry.is_file():
        raise StoreClientError(f"Remote package omitted required entry point {entry_name}")
    try:
        data = loads_strict(entry.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise StoreClientError(f"Remote package entry point {entry_name} is invalid") from exc
    if (
        not isinstance(data, list)
        or not data
        or not isinstance(data[0], dict)
        or not isinstance(data[0].get("content"), dict)
    ):
        raise StoreClientError(f"Remote package entry point {entry_name} has invalid structure")


def _pin_github_directory(api_url: str, deadline: float) -> str:
    """Resolve the requested ref once; all descendant requests use that commit."""
    parsed = urllib.parse.urlsplit(_validate_github_url(api_url))
    parts = parsed.path.strip("/").split("/")
    if parsed.hostname != "api.github.com" or len(parts) < 5 or parts[0] != "repos" or parts[3] != "contents" or parsed.fragment:
        raise StoreValidationError("Expected a GitHub repository contents URL")
    repo = validate_github_repo("/".join(parts[1:3]))
    query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    if set(query) - {"ref"} or len(query.get("ref", ["HEAD"])) != 1:
        raise StoreValidationError("Invalid repository reference")
    ref = query.get("ref", ["HEAD"])[0]
    if not ref:
        raise StoreValidationError("Invalid repository reference")
    commit = fetch_json(
        f"https://api.github.com/repos/{repo}/commits/{urllib.parse.quote(ref, safe='')}",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "SoulBot/1.0"},
        timeout=_remaining_download_timeout(deadline),
    )
    _remaining_download_timeout(deadline)
    sha = commit.get("sha") if isinstance(commit, dict) else None
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise StoreClientError("Remote store did not provide a valid commit digest")
    return urllib.parse.urlunsplit(("https", "api.github.com", parsed.path, f"ref={sha}", ""))


def _git_blob_sha(data: bytes) -> str:
    return hashlib.sha1(f"blob {len(data)}\0".encode("ascii") + data, usedforsecurity=False).hexdigest()


def _verify_downloaded_blob(data: bytes, sha: object, repo: str, deadline: float) -> None:
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise StoreClientError("Remote store file omitted a valid blob digest")
    if _git_blob_sha(data) == sha:
        return
    # Raw downloads may expand LFS. Verify its small Git pointer first, then
    # verify the actual payload against the pointer's SHA-256 and byte count.
    pointer = read_url_bytes(
        f"https://api.github.com/repos/{repo}/git/blobs/{sha}",
        max_bytes=1024,
        headers={"Accept": "application/vnd.github.raw+json", "User-Agent": "SoulBot/1.0"},
        timeout=_remaining_download_timeout(deadline),
    )
    _remaining_download_timeout(deadline)
    if _git_blob_sha(pointer) == sha:
        match = re.fullmatch(
            rb"version https://git-lfs.github.com/spec/v1\n(?:ext-[^\n]+\n)*oid sha256:([0-9a-f]{64})\nsize ([0-9]+)\n?",
            pointer,
        )
        if match and int(match[2]) == len(data) and hashlib.sha256(data).hexdigest() == match[1].decode("ascii"):
            return
    raise StoreClientError("Remote store file failed blob integrity verification")


def _download_github_dir(
    api_url: str,
    dest: Path,
    logger: logging.Logger,
    state: _DownloadState,
    *,
    deadline: float,
    depth: int,
) -> None:
    if depth > MAX_RECURSION_DEPTH:
        raise StoreClientError("Remote package exceeded directory depth limit")
    if depth == 0:
        api_url = _pin_github_directory(api_url, deadline)
    parsed = urllib.parse.urlsplit(api_url)
    parts = parsed.path.strip("/").split("/")
    repo = "/".join(parts[1:3])
    commit = urllib.parse.parse_qs(parsed.query)["ref"][0]
    content_path = "/".join(parts[4:])
    request_timeout = _remaining_download_timeout(deadline)
    items = fetch_json(
        api_url,
        headers={
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "SoulBot/1.0",
        },
        timeout=request_timeout,
    )
    _remaining_download_timeout(deadline)
    if not isinstance(items, list):
        raise StoreClientError("Remote store directory response was not a list")

    dest.mkdir(parents=True, exist_ok=True)
    seen_names: set[str] = set()
    for item in items:
        _remaining_download_timeout(deadline)
        state.entries += 1
        if state.entries > MAX_PACKAGE_ENTRIES:
            raise StoreClientError("Remote package exceeded entry count limit")
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise StoreClientError("Remote store returned a malformed directory entry")
        name = item["name"]
        normalized_name = _portable_name_key(name)
        if normalized_name in seen_names:
            raise StoreClientError("Remote store returned a duplicate path component")
        seen_names.add(normalized_name)
        child = _safe_child_path(dest, name)
        item_type = item.get("type")
        if item_type == "file":
            if item.get("submodule_git_url") or item.get("target"):
                raise StoreClientError("Remote package contains an unsupported entry type")
            encoded = urllib.parse.quote(name, safe="")
            download_url = f"https://raw.githubusercontent.com/{repo}/{commit}/{content_path}/{encoded}"
            if state.files >= MAX_PACKAGE_FILES:
                raise StoreClientError("Remote package exceeded file count limit")
            remaining = MAX_PACKAGE_BYTES - state.bytes
            if remaining <= 0:
                raise StoreClientError("Remote package exceeded total size limit")
            data = read_url_bytes(
                download_url,
                max_bytes=min(MAX_FILE_BYTES, remaining),
                headers={"User-Agent": "SoulBot/1.0"},
                timeout=_remaining_download_timeout(deadline),
            )
            _remaining_download_timeout(deadline)
            _verify_downloaded_blob(data, item.get("sha"), repo, deadline)
            state.files += 1
            state.bytes += len(data)
            child.write_bytes(data)
            _remaining_download_timeout(deadline)
            logger.debug("Downloaded store file: %s", name)
        elif item_type == "dir":
            encoded = urllib.parse.quote(name, safe="")
            sub_url = urllib.parse.urlunsplit((
                "https", "api.github.com", f"{parsed.path.rstrip('/')}/{encoded}", parsed.query, "",
            ))
            _download_github_dir(
                sub_url,
                child,
                logger,
                state,
                deadline=deadline,
                depth=depth + 1,
            )
        else:
            # GitHub can report symlinks and submodules as distinct entry
            # types. Silently dropping them can turn a signed/reviewed package
            # into a different incomplete package at installation time.
            raise StoreClientError("Remote package contains an unsupported entry type")


def _remaining_download_timeout(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise StoreClientError("Remote package download timed out")
    return min(STORE_REQUEST_TIMEOUT_SECONDS, remaining)


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.exists():
        shutil.rmtree(path, ignore_errors=True)


def _is_reparse_point(file_stat: os.stat_result) -> bool:
    marker = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    attributes = getattr(file_stat, "st_file_attributes", 0)
    return bool(marker and attributes & marker)


def _validate_local_package_tree(root: Path, *, local_package: str | None = None) -> _DownloadState:
    """Validate one local package tree without following link-like entries."""
    try:
        root_stat = root.stat(follow_symlinks=False)
        root_is_link = root.is_symlink() or _is_reparse_point(root_stat)
    except OSError as exc:
        raise StoreClientError("Local package root could not be inspected") from exc
    if root_is_link:
        raise StoreClientError("Local package contains a symbolic link or reparse point")
    if not stat.S_ISDIR(root_stat.st_mode):
        raise StoreClientError("Local package root is not a directory")

    try:
        resolved_root = root.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise StoreClientError("Local package root could not be resolved") from exc

    state = _DownloadState()
    pending: list[tuple[Path, int]] = [(root, 0)]
    while pending:
        current, depth = pending.pop()
        if depth > MAX_RECURSION_DEPTH:
            raise StoreClientError("Local package exceeded directory depth limit")
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    state.entries += 1
                    if state.entries > MAX_PACKAGE_ENTRIES:
                        raise StoreClientError("Local package exceeded entry count limit")
                    item = Path(entry.path)
                    try:
                        item_stat = entry.stat(follow_symlinks=False)
                        is_link = entry.is_symlink() or _is_reparse_point(item_stat)
                    except OSError as exc:
                        raise StoreClientError(
                            "Local package entry could not be inspected"
                        ) from exc
                    if is_link:
                        raise StoreClientError(
                            "Local package contains a symbolic link or reparse point"
                        )
                    try:
                        item.resolve(strict=True).relative_to(resolved_root)
                    except (OSError, RuntimeError, ValueError) as exc:
                        raise StoreClientError(
                            "Local package entry escaped its source root"
                        ) from exc

                    if stat.S_ISREG(item_stat.st_mode):
                        if item_stat.st_size > MAX_FILE_BYTES:
                            raise StoreClientError(
                                "Local package file exceeded size limit"
                            )
                        state.files += 1
                        state.bytes += item_stat.st_size
                        if state.files > MAX_PACKAGE_FILES:
                            raise StoreClientError(
                                "Local package exceeded file count limit"
                            )
                        if state.bytes > MAX_PACKAGE_BYTES:
                            raise StoreClientError(
                                "Local package exceeded total size limit"
                            )
                        if local_package is not None:
                            _check_local_privacy(item, root, local_package)
                    elif stat.S_ISDIR(item_stat.st_mode):
                        pending.append((item, depth + 1))
                    else:
                        raise StoreClientError(
                            "Local package contains an unsupported filesystem entry"
                        )
        except StoreClientError:
            raise
        except OSError as exc:
            raise StoreClientError("Local package directory could not be read") from exc
    return state


def _check_local_privacy(item: Path, root: Path, package_name: str) -> None:
    """Refuse the whole local import, keeping the source and package inventory intact."""
    parts = (package_name.casefold(), *(p.casefold() for p in item.relative_to(root).parts))
    if _private_files.has_private_package_state(parts):
        raise StoreClientError("Local package contains private runtime state")
    if _private_files.credential_path_category(parts):
        raise StoreClientError("Local package contains private credentials")
    if _private_files.may_contain_credentials(parts[-1]):
        with item.open("rb") as stream:
            payload = stream.read(MAX_FILE_BYTES + 1)
        if len(payload) > MAX_FILE_BYTES:
            raise StoreClientError("Local package file exceeded size limit")
        if any(_private_files.credential_findings(parts[-1], payload)):
            raise StoreClientError("Local package contains private credentials")


def copy_local_package_dir(
    source: Path,
    dest: Path,
    *,
    allowed_source_root: Path,
    allowed_dest_root: Path,
) -> int:
    """Bound and atomically copy a trusted local Store package into an agent."""
    source_root = allowed_source_root.resolve(strict=False)
    dest_root = allowed_dest_root.resolve(strict=False)
    resolved_source = source.resolve(strict=False)
    resolved_dest = dest.resolve(strict=False)
    try:
        resolved_source.relative_to(source_root)
        resolved_dest.relative_to(dest_root)
    except ValueError as exc:
        raise StoreValidationError("Local package path escaped its configured root") from exc
    try:
        source_stat = source.stat(follow_symlinks=False)
    except FileNotFoundError:
        raise FileNotFoundError(source.name) from None
    except OSError as exc:
        raise StoreClientError("Local package root could not be inspected") from exc
    if source.is_symlink() or _is_reparse_point(source_stat):
        raise StoreClientError("Local package contains a symbolic link or reparse point")
    if not resolved_source.is_dir():
        raise FileNotFoundError(resolved_source.name)
    if resolved_dest.exists():
        raise FileExistsError(resolved_dest.name)

    _validate_local_package_tree(resolved_source, local_package=resolved_source.name)

    resolved_dest.parent.mkdir(parents=True, exist_ok=True)
    temp = Path(
        tempfile.mkdtemp(
            prefix=f".{resolved_dest.name}.copy-",
            dir=resolved_dest.parent,
        )
    )
    try:
        shutil.copytree(resolved_source, temp, symlinks=True, dirs_exist_ok=True)
        copied_state = _validate_local_package_tree(temp, local_package=resolved_source.name)
        _validate_downloaded_package(temp, resolved_dest.name)
        temp.rename(resolved_dest)
    except Exception:
        _remove_path(temp)
        raise
    return copied_state.files


def create_store_staging_root(allowed_root: Path) -> Path:
    """Create one owned staging tree outside any Agent directory."""
    root = allowed_root.resolve(strict=True)
    if not root.is_dir():
        raise StoreValidationError("Store root is not a directory")
    return Path(tempfile.mkdtemp(prefix=".soulbot-store-stage-", dir=root))


def cleanup_store_staging_root(staging_root: Path, *, allowed_root: Path) -> None:
    """Remove only the unique, still-owned staging tree, never a destination."""
    root = allowed_root.resolve(strict=True)
    if staging_root.parent.resolve(strict=True) != root or not staging_root.name.startswith('.soulbot-store-stage-'):
        raise StoreValidationError("Unknown Store staging owner")
    if not staging_root.exists():
        return
    if staging_root.is_symlink() or _is_reparse_point(staging_root.stat(follow_symlinks=False)):
        raise StoreValidationError("Store staging root is a link")
    if staging_root.resolve(strict=True).parent != root:
        raise StoreValidationError("Store staging root escaped its owner")
    _remove_path(staging_root)


@dataclass(frozen=True, slots=True)
class RetiredStoreBackup:
    path: Path
    device: int
    inode: int


def cleanup_retired_store_backup(backup: RetiredStoreBackup, *, allowed_root: Path) -> None:
    """Collect the confirmed retired tree after the Agent commit fence is released."""
    root = allowed_root.resolve(strict=True)
    if not backup.path.exists() and not backup.path.is_symlink():
        return
    try:
        backup.path.resolve(strict=True).relative_to(root)
    except (OSError, RuntimeError, ValueError) as exc:
        raise StoreValidationError("Retired Store backup escaped its root") from exc
    state = backup.path.stat(follow_symlinks=False)
    if (backup.path.is_symlink() or _is_reparse_point(state)
            or (state.st_dev, state.st_ino) != (backup.device, backup.inode)):
        raise StoreValidationError("Retired Store backup identity changed")
    _remove_path(backup.path)


def publish_staged_store_dir(
    staged: Path,
    dest: Path,
    *,
    staging_root: Path,
    allowed_root: Path,
    overwrite: bool,
) -> RetiredStoreBackup | None:
    """Validate a prepared package and atomically publish while the caller owns its commit fence."""
    root = allowed_root.resolve(strict=True)
    if staging_root.parent.resolve(strict=True) != root or not staging_root.name.startswith('.soulbot-store-stage-'):
        raise StoreValidationError("Unknown Store staging owner")
    if staging_root.is_symlink() or _is_reparse_point(staging_root.stat(follow_symlinks=False)):
        raise StoreValidationError("Store staging root is a link")
    if staged.parent != staging_root or staged.name != dest.name:
        raise StoreValidationError("Staged package identity changed")
    _validate_local_package_tree(staged)
    _validate_downloaded_package(staged, dest.name)
    try:
        relative = dest.relative_to(root)
        dest.resolve(strict=False).relative_to(root)
    except (OSError, RuntimeError, ValueError) as exc:
        raise StoreValidationError("Package destination escaped the agents directory") from exc
    current = root
    for part in relative.parts:
        current = current / part
        if current.exists() or current.is_symlink():
            if current.is_symlink() or _is_reparse_point(current.stat(follow_symlinks=False)):
                raise StoreValidationError("Package destination contains a link")
    if dest.exists() and not dest.is_dir():
        raise StoreValidationError("Package destination is not a directory")
    if dest.exists() and not overwrite:
        raise FileExistsError(dest.name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    backup: Path | None = None
    if dest.exists():
        backup = Path(tempfile.mkdtemp(prefix=f".{dest.name}.backup-", dir=dest.parent))
        backup.rmdir()
        dest.rename(backup)
    try:
        staged.rename(dest)
    except Exception:
        if backup is not None and backup.exists() and not dest.exists():
            backup.rename(dest)
        raise
    if backup is not None:
        state = backup.stat(follow_symlinks=False)
        return RetiredStoreBackup(backup, state.st_dev, state.st_ino)
    return None


def download_store_dir(
    api_url: str,
    dest: Path,
    *,
    allowed_root: Path,
    overwrite: bool,
    logger: logging.Logger,
    timeout_seconds: float = MAX_PACKAGE_DOWNLOAD_SECONDS,
) -> int:
    """Transactionally download one bounded package under ``allowed_root``."""
    root = allowed_root.resolve(strict=False)
    resolved_dest = dest.resolve(strict=False)
    try:
        resolved_dest.relative_to(root)
    except ValueError as exc:
        raise StoreValidationError("Package destination escaped the agents directory") from exc
    if resolved_dest.exists() and not resolved_dest.is_dir():
        raise StoreValidationError("Package destination is not a directory")
    if resolved_dest.exists() and not overwrite:
        raise FileExistsError(resolved_dest.name)

    download_timeout = _validate_timeout_seconds(
        timeout_seconds,
        label="Package download timeout",
    )
    deadline = time.monotonic() + download_timeout
    if not math.isfinite(deadline):
        raise StoreValidationError("Package download timeout is too large")

    resolved_dest.parent.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix=f".{resolved_dest.name}.download-", dir=resolved_dest.parent))
    backup: Path | None = None
    try:
        state = _DownloadState()
        _download_github_dir(
            api_url,
            temp,
            logger,
            state,
            deadline=deadline,
            depth=0,
        )
        _validate_downloaded_package(temp, resolved_dest.name)
        _remaining_download_timeout(deadline)

        if resolved_dest.exists():
            if not overwrite:
                raise FileExistsError(resolved_dest.name)
            backup = Path(
                tempfile.mkdtemp(
                    prefix=f".{resolved_dest.name}.backup-",
                    dir=resolved_dest.parent,
                )
            )
            backup.rmdir()
            resolved_dest.rename(backup)
        try:
            temp.rename(resolved_dest)
        except Exception:
            if backup is not None and backup.exists() and not resolved_dest.exists():
                backup.rename(resolved_dest)
            raise
        if backup is not None:
            _remove_path(backup)
        return state.files
    except Exception:
        _remove_path(temp)
        if backup is not None and backup.exists() and not resolved_dest.exists():
            backup.rename(resolved_dest)
        raise
