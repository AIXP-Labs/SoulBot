"""Remote AIAP/AISP Store routes and their bounded application-local cache."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict

from fastapi import APIRouter, HTTPException

from ...privacy import public_exception_summary
from ..app_state import ServerRuntime
from ..store_client import (
    create_store_staging_root, cleanup_store_staging_root, publish_staged_store_dir,
    cleanup_retired_store_backup,
)
from ..store_client import StoreClientError, StoreValidationError
from .models import (
    AddRepoRequest,
    DownloadAispRequest,
    DownloadFromStoreRequest,
    InstallAispRequest,
    InstallFromStoreRequest,
    RemoveRepoRequest,
)


class _StoreCacheEntry(TypedDict):
    data: list[dict]
    expires: float


class _StoreListingTaskEntry(TypedDict):
    task: asyncio.Task[list[dict]]
    deadline: float
    timed_out: bool


@dataclass(frozen=True, slots=True)
class StoreRouteLimits:
    cache_entries: int
    inflight_listings: int
    listing_seconds: float
    listing_items: int
    repos: int
    repos_file_bytes: int
    local_metadata_bytes: int
    name_chars: int
    version_chars: int
    summary_chars: int
    tag_chars: int
    metadata_list_items: int
    metadata_list_item_chars: int


@dataclass(frozen=True, slots=True)
class StoreRoutes:
    router: APIRouter
    shutdown: tuple[Callable[[], Awaitable[None]], ...]


def create_store_routes(
    *,
    runtime: ServerRuntime,
    limits: StoreRouteLimits,
    run_blocking_to_completion: Callable[..., Awaitable[Any]],
    atomic_write: Callable[..., Any],
    fetch_json: Callable[..., object],
    fetch_text: Callable[..., str],
    download_store_dir: Callable[..., int],
    copy_local_package_dir: Callable[..., Any],
    github_urls: Callable[..., tuple[str, str, str]],
    validate_github_repo: Callable[[str], str],
    validate_package_name: Callable[[str, str], str],
    loads_strict: Callable[[str], object],
) -> StoreRoutes:
    router = APIRouter()
    default_repo = "AIXP-Labs/AIXPStore"
    cache_ttl = 300
    cache: OrderedDict[str, _StoreCacheEntry] = OrderedDict()
    listing_tasks: dict[tuple[str, int], _StoreListingTaskEntry] = {}
    cache_generation = 0
    cache_lock = asyncio.Lock()
    fetch_slots = asyncio.Semaphore(8)
    repo_lock = asyncio.Lock()

    def bounded_text(
        value: object,
        *,
        max_chars: int,
        default: str = "",
        allow_number: bool = False,
    ) -> str:
        if isinstance(value, str):
            return value[:max_chars]
        if (
            allow_number
            and not isinstance(value, bool)
            and isinstance(value, (int, float))
        ):
            if isinstance(value, float) and not math.isfinite(value):
                return default
            return str(value)[:max_chars]
        return default

    def bounded_string_list(value: object) -> list[str]:
        if not isinstance(value, list):
            return []
        return [
            item[:limits.metadata_list_item_chars]
            for item in value[:limits.metadata_list_items]
            if isinstance(item, str)
        ]

    def repos_file() -> Path | None:
        if runtime.agents_dir is None:
            return None
        return runtime.agents_dir / "aiap_store_repos.json"

    def load_repos() -> list[str]:
        path = repos_file()
        if path and path.is_file():
            try:
                if path.stat().st_size > limits.repos_file_bytes:
                    return [default_repo]
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    repos: list[str] = []
                    seen: set[str] = set()
                    for item in data:
                        if not isinstance(item, str):
                            continue
                        try:
                            repo = validate_github_repo(item)
                        except StoreValidationError:
                            continue
                        identity = repo.casefold()
                        if identity not in seen:
                            repos.append(repo)
                            seen.add(identity)
                        if len(repos) >= limits.repos:
                            break
                    if default_repo.casefold() not in seen:
                        repos.insert(0, default_repo)
                    return repos
            except (json.JSONDecodeError, OSError):
                pass
        return [default_repo]

    def save_repos(repos: list[str]) -> None:
        path = repos_file()
        if path:
            atomic_write(
                path,
                json.dumps(repos, ensure_ascii=False, indent=2) + "\n",
            )

    def normalized_github_urls(
        repo: str,
        store_dir: str = "aiap_store",
    ) -> tuple[str, str, str]:
        try:
            return github_urls(repo, store_dir)
        except StoreValidationError as exc:
            raise HTTPException(400, str(exc)) from None

    async def fetch_store_json(url: str) -> object:
        async with fetch_slots:
            return await run_blocking_to_completion(
                fetch_json,
                url,
                operation_name="Store listing fetch",
                headers={
                    "Accept": "application/vnd.github.v3+json",
                    "User-Agent": "SoulBot/1.0",
                },
            )

    async def fetch_store_metadata(func, *args) -> dict:
        async with fetch_slots:
            return await run_blocking_to_completion(
                func,
                *args,
                operation_name="Store metadata fetch",
            )

    def observe_listing_task(task: asyncio.Task[list[dict]]) -> None:
        if task.cancelled():
            return
        try:
            task.exception()
        except asyncio.CancelledError:
            pass

    def invalidate_cache(*keys: str) -> None:
        nonlocal cache_generation
        cache_generation += 1
        if keys:
            for key in keys:
                cache.pop(key, None)
        else:
            cache.clear()

    async def load_and_cache_listing(
        cache_key: str,
        generation: int,
        loader: Callable[[], Awaitable[list[dict]]],
    ) -> list[dict]:
        try:
            data = await loader()
            async with cache_lock:
                if generation == cache_generation:
                    cache[cache_key] = {
                        "data": data,
                        "expires": time.monotonic() + cache_ttl,
                    }
                    cache.move_to_end(cache_key)
                    while len(cache) > limits.cache_entries:
                        cache.popitem(last=False)
            return data
        finally:
            current = asyncio.current_task()
            async with cache_lock:
                task_key = (cache_key, generation)
                entry = listing_tasks.get(task_key)
                if entry is not None and entry["task"] is current:
                    listing_tasks.pop(task_key, None)

    async def cached_listing(
        cache_key: str,
        loader: Callable[[], Awaitable[list[dict]]],
    ) -> list[dict]:
        now = time.monotonic()
        async with cache_lock:
            cached = cache.get(cache_key)
            if cached is not None and now < cached["expires"]:
                cache.move_to_end(cache_key)
                return cached["data"]
            if cached is not None:
                cache.pop(cache_key, None)
            generation = cache_generation
            task_key = (cache_key, generation)
            entry = listing_tasks.get(task_key)
            if entry is None:
                if len(listing_tasks) >= limits.inflight_listings:
                    raise HTTPException(503, "Too many concurrent Store listings")
                task = asyncio.create_task(
                    load_and_cache_listing(cache_key, generation, loader),
                    name=f"store-listing:{cache_key}:{generation}",
                )
                entry = {
                    "task": task,
                    "deadline": time.monotonic() + limits.listing_seconds,
                    "timed_out": False,
                }
                listing_tasks[task_key] = entry
                task.add_done_callback(observe_listing_task)
        task = entry["task"]
        if entry["timed_out"]:
            raise HTTPException(504, "Store listing timed out")
        remaining = max(0.0, entry["deadline"] - time.monotonic())
        try:
            async with asyncio.timeout(remaining):
                return await asyncio.shield(task)
        except asyncio.CancelledError:
            if entry["timed_out"]:
                raise HTTPException(504, "Store listing timed out") from None
            raise
        except TimeoutError:
            entry["timed_out"] = True
            task.cancel()
            raise HTTPException(504, "Store listing timed out") from None

    async def stop_listing_tasks() -> None:
        async with cache_lock:
            tasks = [entry["task"] for entry in listing_tasks.values()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def download_package(
        api_url: str,
        dest: Path,
        overwrite: bool,
        package_name: str,
        log: logging.Logger,
        *,
        agent_name: str | None = None,
    ) -> int:
        if runtime.agents_dir is None:
            raise HTTPException(400, "Requires agents_dir mode")
        async def download():
            if dest.exists() and not overwrite:
                raise HTTPException(409, f"'{package_name}' already exists")
            try:
                return await run_blocking_to_completion(
                    download_store_dir,
                    api_url,
                    dest,
                    operation_name="Store package download",
                    on_complete=invalidate_cache,
                    allowed_root=runtime.agents_dir,
                    overwrite=overwrite,
                    logger=log,
                )
            except FileExistsError:
                raise HTTPException(409, f"'{package_name}' already exists") from None

        async with runtime.package_mutation_lock:
            if agent_name is not None:
                # The network stage owns only its unique hidden tree. Agent
                # admission is fenced briefly before and during publication.
                async with runtime.agent_mutation_lock:
                    runtime.require_resource_mutation(agent_name)
                    owner = runtime.runners[agent_name]
                    if dest.exists() and not overwrite:
                        raise HTTPException(409, f"'{package_name}' already exists")
                staging_root = create_store_staging_root(runtime.agents_dir)
                staged = staging_root / package_name
                retired_backups = []

                def publish():
                    backup = publish_staged_store_dir(staged, dest, staging_root=staging_root,
                        allowed_root=runtime.agents_dir, overwrite=overwrite)
                    # Settle ownership before the worker returns, including a
                    # caller cancelled after rename but before its await resumes.
                    if backup is not None:
                        retired_backups.append(backup)

                try:
                    count = await run_blocking_to_completion(
                        download_store_dir,
                        api_url,
                        staged,
                        operation_name="Store package preparation",
                        allowed_root=runtime.agents_dir,
                        overwrite=False,
                        logger=log,
                    )
                    async with runtime.agent_mutation_lock:
                        if runtime.runners.get(agent_name) is not owner:
                            raise HTTPException(409, detail={"code": "AGENT_RESOURCE_OWNER_CHANGED"})
                        runtime.require_resource_mutation(agent_name)
                        try:
                            await run_blocking_to_completion(
                                publish,
                                operation_name="Store package publication",
                                on_complete=invalidate_cache,
                            )
                        except FileExistsError:
                            raise HTTPException(409, f"'{package_name}' already exists") from None
                    return count
                finally:
                    try:
                        for backup in retired_backups:
                            await run_blocking_to_completion(
                                cleanup_retired_store_backup, backup, allowed_root=runtime.agents_dir,
                                operation_name="Retired Store backup collection",
                            )
                    finally:
                        await run_blocking_to_completion(
                            cleanup_store_staging_root,
                            staging_root,
                            allowed_root=runtime.agents_dir,
                            operation_name="Store package staging cleanup",
                        )
            return await download()

    def local_version(store_dir: str, package_id: str) -> str:
        if runtime.agents_dir is None:
            return ""
        directory = runtime.agents_dir / store_dir / package_id
        if directory.is_symlink() or not directory.is_dir():
            return ""

        def read_metadata(path: Path) -> bytes | None:
            if path.is_symlink() or not path.is_file():
                return None
            with path.open("rb") as handle:
                payload = handle.read(limits.local_metadata_bytes + 1)
            return payload if len(payload) <= limits.local_metadata_bytes else None

        import yaml

        try:
            if package_id.endswith("_aisp"):
                payload = read_metadata(directory / "aisp.aisop.json")
                if payload is None:
                    return ""
                data = loads_strict(payload.decode("utf-8-sig"))
                if (
                    isinstance(data, list)
                    and data
                    and isinstance(data[0], dict)
                    and isinstance(data[0].get("content"), dict)
                ):
                    return bounded_text(
                        data[0]["content"].get("version"),
                        max_chars=limits.version_chars,
                        allow_number=True,
                    )
                return ""
            payload = read_metadata(directory / "agent_card.json")
            if payload is not None:
                card = loads_strict(payload.decode("utf-8-sig"))
                if isinstance(card, dict):
                    version = bounded_text(
                        card.get("version"),
                        max_chars=limits.version_chars,
                        allow_number=True,
                    )
                    if version:
                        return version
            payload = read_metadata(directory / "AIAP.md")
            if payload is not None:
                content = payload.decode("utf-8-sig")
                if content.startswith("---"):
                    parts = content.split("---", 2)
                    if len(parts) >= 3:
                        frontmatter = yaml.safe_load(parts[1])
                        if isinstance(frontmatter, dict):
                            return bounded_text(
                                frontmatter.get("version"),
                                max_chars=limits.version_chars,
                                allow_number=True,
                            )
        except (
            OSError,
            UnicodeDecodeError,
            ValueError,
            RecursionError,
            yaml.YAMLError,
        ):
            return ""
        return ""

    async def read_local_version(store_dir: str, package_id: str) -> str:
        return await run_blocking_to_completion(
            local_version,
            store_dir,
            package_id,
            operation_name="Store local version read",
        )

    @router.get("/aiap-store/repos")
    async def list_store_repos():
        return await asyncio.to_thread(load_repos)

    @router.post("/aiap-store/repos/add")
    async def add_store_repo(req: AddRepoRequest):
        try:
            repo = validate_github_repo(req.repo)
        except StoreValidationError as exc:
            raise HTTPException(400, str(exc)) from None
        async with repo_lock:
            repos = await run_blocking_to_completion(
                load_repos,
                operation_name="Store repository configuration read",
            )
            if any(existing.casefold() == repo.casefold() for existing in repos):
                raise HTTPException(409, f"'{repo}' already exists")
            if len(repos) >= limits.repos:
                raise HTTPException(409, f"Store repository limit is {limits.repos}")
            repos.append(repo)
            await run_blocking_to_completion(
                save_repos,
                repos,
                operation_name="Store repository configuration write",
            )
        return {"repo": repo, "status": "added"}

    @router.post("/aiap-store/repos/remove")
    async def remove_store_repo(req: RemoveRepoRequest):
        try:
            repo = validate_github_repo(req.repo)
        except StoreValidationError as exc:
            raise HTTPException(400, str(exc)) from None
        if repo.casefold() == default_repo.casefold():
            raise HTTPException(400, "Cannot remove the default repository")

        def clear_removed_repo_cache() -> None:
            invalidate_cache(repo.casefold(), f"{repo.casefold()}:aisp")

        async with repo_lock:
            repos = await run_blocking_to_completion(
                load_repos,
                operation_name="Store repository configuration read",
            )
            stored = next(
                (item for item in repos if item.casefold() == repo.casefold()),
                None,
            )
            if stored is None:
                raise HTTPException(404, f"'{repo}' not found")
            repos.remove(stored)
            await run_blocking_to_completion(
                save_repos,
                repos,
                operation_name="Store repository configuration write",
                on_complete=clear_removed_repo_cache,
            )
        return {"repo": repo, "status": "removed"}

    def fetch_aiap_metadata(
        program_name: str,
        raw_base: str,
        github_repo: str,
        store_dir: str,
        log: logging.Logger,
    ) -> dict:
        import yaml

        meta = {
            "id": program_name,
            "name": program_name,
            "version": "",
            "pattern": "",
            "summary": "",
            "tools": [],
            "quality_grade": "",
            "quality_score": 0.0,
            "trust_level": "",
            "module_count": 0,
            "github_url": (
                f"https://github.com/{github_repo}/tree/main/"
                f"{store_dir}/{program_name}"
            ),
        }
        try:
            content = fetch_text(f"{raw_base}/{program_name}/AIAP.md")
        except StoreClientError:
            log.debug("No AIAP.md found for %s", program_name)
            return meta
        try:
            if content.startswith("---"):
                parts = content.split("---", 2)
                if len(parts) >= 3:
                    data = yaml.safe_load(parts[1])
                    if isinstance(data, dict):
                        meta["name"] = bounded_text(
                            data.get("name"),
                            max_chars=limits.name_chars,
                            default=program_name,
                        )
                        meta["version"] = bounded_text(
                            data.get("version"),
                            max_chars=limits.version_chars,
                            allow_number=True,
                        )
                        meta["pattern"] = bounded_text(
                            data.get("pattern"), max_chars=limits.tag_chars
                        )
                        meta["summary"] = bounded_text(
                            data.get("summary"), max_chars=limits.summary_chars
                        )
                        trust = data.get("trust_level")
                        level: object | None = None
                        if isinstance(trust, dict):
                            level = trust.get("level")
                        elif isinstance(trust, (int, str)):
                            level = trust
                        if level is not None:
                            normalized = bounded_text(
                                level,
                                max_chars=limits.tag_chars - 1,
                                allow_number=True,
                            )
                            if normalized:
                                meta["trust_level"] = f"T{normalized}"
                        quality = data.get("quality")
                        if isinstance(quality, dict):
                            meta["quality_grade"] = bounded_text(
                                quality.get("grade"), max_chars=limits.tag_chars
                            )
                            try:
                                raw_score = quality.get("weighted_score", 0)
                                if isinstance(raw_score, bool):
                                    raise TypeError
                                score = float(raw_score)
                            except (OverflowError, TypeError, ValueError):
                                pass
                            else:
                                if math.isfinite(score):
                                    meta["quality_score"] = score
                        tools = data.get("tools")
                        if isinstance(tools, list):
                            meta["tools"] = [
                                item["name"][:limits.metadata_list_item_chars]
                                for item in tools[:limits.metadata_list_items]
                                if isinstance(item, dict)
                                and isinstance(item.get("name"), str)
                            ]
                        modules = data.get("modules")
                        if isinstance(modules, list):
                            meta["module_count"] = len(modules)
        except Exception as exc:
            log.debug(
                "Failed to parse AIAP.md YAML for %s: %s",
                program_name,
                public_exception_summary(exc),
            )
        return meta

    async def load_store_programs(target_repo: str) -> list[dict]:
        log = logging.getLogger(__name__)
        store_api, raw_base, github_repo = normalized_github_urls(target_repo)
        try:
            contents = await fetch_store_json(store_api)
        except StoreClientError as exc:
            log.warning(
                "Failed to fetch AIAP Store listing: %s",
                public_exception_summary(exc),
            )
            raise HTTPException(
                502,
                f"Failed to reach GitHub API: {public_exception_summary(exc)}",
            ) from None
        if not isinstance(contents, list):
            raise HTTPException(502, "GitHub Store listing was not a list")
        if len(contents) > limits.listing_items:
            raise HTTPException(502, "GitHub Store listing exceeded the item limit")
        names: list[str] = []
        seen: set[str] = set()
        for item in contents:
            if not isinstance(item, dict) or item.get("type") != "dir":
                continue
            name = item.get("name")
            if not isinstance(name, str):
                continue
            try:
                normalized = validate_package_name(name, "_aiap")
            except StoreValidationError:
                continue
            if normalized.casefold() not in seen:
                seen.add(normalized.casefold())
                names.append(normalized)

        def read_metadata(name: str) -> dict:
            meta = fetch_aiap_metadata(
                name,
                raw_base,
                github_repo,
                "aiap_store",
                log,
            )
            meta["local_version"] = local_version("aiap_store", name)
            return meta

        return await asyncio.gather(
            *(fetch_store_metadata(read_metadata, name) for name in names)
        )

    @router.get("/aiap-store/programs")
    async def list_store_programs(repo: str = ""):
        target_repo = repo or default_repo
        normalized_github_urls(target_repo)
        return await cached_listing(
            target_repo.casefold(),
            lambda: load_store_programs(target_repo),
        )

    @router.post("/aiap-store/download")
    async def download_from_store(req: DownloadFromStoreRequest):
        log = logging.getLogger(__name__)
        if runtime.agents_dir is None:
            raise HTTPException(400, "Requires agents_dir mode")
        try:
            program = validate_package_name(req.program, "_aiap")
        except StoreValidationError as exc:
            raise HTTPException(400, str(exc)) from None
        store_api, _, _ = normalized_github_urls(req.repo or default_repo)
        dest = runtime.agents_dir / "aiap_store" / program
        if dest.exists() and not req.overwrite:
            version = await read_local_version("aiap_store", req.program)
            raise HTTPException(
                409,
                {
                    "message": f"'{req.program}' already exists in local library",
                    "local_version": version,
                },
            )
        try:
            count = await download_package(
                f"{store_api}/{program}",
                dest,
                req.overwrite,
                program,
                log,
            )
        except HTTPException:
            raise
        except Exception as exc:
            log.error("Failed to download %s: %s", req.program, public_exception_summary(exc))
            raise HTTPException(
                502,
                f"Failed to download from GitHub: {public_exception_summary(exc)}",
            ) from None
        return {
            "program": req.program,
            "files_downloaded": count,
            "status": "updated" if req.overwrite else "downloaded",
        }

    @router.post("/aiap-store/install")
    async def install_from_store(req: InstallFromStoreRequest):
        log = logging.getLogger(__name__)
        if runtime.agents_dir is None:
            raise HTTPException(400, "Requires agents_dir mode")
        if req.agent_name not in runtime.runners:
            raise HTTPException(404, f"Agent '{req.agent_name}' not found")
        runtime.require_resource_mutation(req.agent_name)
        try:
            program = validate_package_name(req.program, "_aiap")
        except StoreValidationError as exc:
            raise HTTPException(400, str(exc)) from None
        store_api, _, _ = normalized_github_urls(req.repo or default_repo)
        dest = runtime.agents_dir / req.agent_name / "aiap" / program
        if dest.exists() and not req.overwrite:
            version = await read_local_version(
                f"{req.agent_name}/aiap",
                req.program,
            )
            raise HTTPException(
                409,
                {
                    "message": (
                        f"'{req.program}' already exists in agent '{req.agent_name}'"
                    ),
                    "local_version": version,
                },
            )
        try:
            count = await download_package(
                f"{store_api}/{program}",
                dest,
                req.overwrite,
                program,
                log,
                agent_name=req.agent_name,
            )
        except HTTPException:
            raise
        except Exception as exc:
            log.error("Failed to install %s: %s", req.program, public_exception_summary(exc))
            raise HTTPException(
                502,
                f"Failed to download from GitHub: {public_exception_summary(exc)}",
            ) from None
        return {
            "program": req.program,
            "agent": req.agent_name,
            "files_installed": count,
            "status": "updated" if req.overwrite else "installed",
        }

    def fetch_aisp_metadata(
        skill_name: str,
        raw_base: str,
        github_repo: str,
        log: logging.Logger,
    ) -> dict:
        meta = {
            "id": skill_name,
            "name": skill_name,
            "version": "",
            "summary": "",
            "protocol": "",
            "risk_level": "",
            "when_to_use": [],
            "github_url": (
                f"https://github.com/{github_repo}/tree/main/aisp_store/{skill_name}"
            ),
        }
        try:
            data = fetch_json(
                f"{raw_base}/{skill_name}/aisp.aisop.json",
                max_bytes=1024 * 1024,
                headers={"User-Agent": "SoulBot/1.0"},
            )
        except StoreClientError:
            log.debug("No aisp.aisop.json for %s", skill_name)
            return meta
        try:
            system = (
                data[0].get("content")
                if isinstance(data, list) and data and isinstance(data[0], dict)
                else None
            )
            if isinstance(system, dict):
                meta["name"] = bounded_text(
                    system.get("name"),
                    max_chars=limits.name_chars,
                    default=skill_name,
                )
                meta["version"] = bounded_text(
                    system.get("version"),
                    max_chars=limits.version_chars,
                    allow_number=True,
                )
                meta["summary"] = bounded_text(
                    system.get("summary"), max_chars=limits.summary_chars
                )
                meta["protocol"] = bounded_text(
                    system.get("protocol"), max_chars=limits.tag_chars
                )
            if isinstance(data, list) and len(data) > 1 and isinstance(data[1], dict):
                content = data[1].get("content")
                contract = content.get("aisp_contract") if isinstance(content, dict) else None
                if isinstance(contract, dict):
                    meta["risk_level"] = bounded_text(
                        contract.get("risk_level"), max_chars=limits.tag_chars
                    )
                    invocation = contract.get("invocation")
                    if isinstance(invocation, dict):
                        meta["when_to_use"] = bounded_string_list(
                            invocation.get("when_to_use")
                        )
        except Exception as exc:
            log.debug(
                "Failed to parse aisp.aisop.json for %s: %s",
                skill_name,
                public_exception_summary(exc),
            )
        return meta

    async def load_store_skills(target_repo: str) -> list[dict]:
        log = logging.getLogger(__name__)
        store_api, raw_base, github_repo = normalized_github_urls(
            target_repo,
            "aisp_store",
        )
        try:
            contents = await fetch_store_json(store_api)
        except StoreClientError as exc:
            log.warning(
                "Failed to fetch AISP Store listing: %s",
                public_exception_summary(exc),
            )
            raise HTTPException(
                502,
                f"Failed to reach GitHub API: {public_exception_summary(exc)}",
            ) from None
        if not isinstance(contents, list):
            raise HTTPException(502, "GitHub Store listing was not a list")
        if len(contents) > limits.listing_items:
            raise HTTPException(502, "GitHub Store listing exceeded the item limit")
        names: list[str] = []
        seen: set[str] = set()
        for item in contents:
            if not isinstance(item, dict) or item.get("type") != "dir":
                continue
            name = item.get("name")
            if not isinstance(name, str):
                continue
            try:
                normalized = validate_package_name(name, "_aisp")
            except StoreValidationError:
                continue
            if normalized.casefold() not in seen:
                seen.add(normalized.casefold())
                names.append(normalized)

        def read_metadata(name: str) -> dict:
            meta = fetch_aisp_metadata(name, raw_base, github_repo, log)
            meta["local_version"] = local_version("aisp_store", name)
            return meta

        return await asyncio.gather(
            *(fetch_store_metadata(read_metadata, name) for name in names)
        )

    @router.get("/aisp-store/skills")
    async def list_store_skills(repo: str = ""):
        target_repo = repo or default_repo
        normalized_github_urls(target_repo, "aisp_store")
        return await cached_listing(
            f"{target_repo.casefold()}:aisp",
            lambda: load_store_skills(target_repo),
        )

    @router.post("/aisp-store/download")
    async def download_aisp_from_store(req: DownloadAispRequest):
        log = logging.getLogger(__name__)
        if runtime.agents_dir is None:
            raise HTTPException(400, "Requires agents_dir mode")
        try:
            skill = validate_package_name(req.skill, "_aisp")
        except StoreValidationError as exc:
            raise HTTPException(400, str(exc)) from None
        store_api, _, _ = normalized_github_urls(
            req.repo or default_repo,
            "aisp_store",
        )
        dest = runtime.agents_dir / "aisp_store" / skill
        if dest.exists() and not req.overwrite:
            version = await read_local_version("aisp_store", req.skill)
            raise HTTPException(
                409,
                {
                    "message": f"'{req.skill}' already exists in local library",
                    "local_version": version,
                },
            )
        try:
            count = await download_package(
                f"{store_api}/{skill}",
                dest,
                req.overwrite,
                skill,
                log,
            )
        except HTTPException:
            raise
        except Exception as exc:
            log.error("Failed to download %s: %s", req.skill, public_exception_summary(exc))
            raise HTTPException(
                502,
                f"Failed to download from GitHub: {public_exception_summary(exc)}",
            ) from None
        return {
            "skill": req.skill,
            "files_downloaded": count,
            "status": "updated" if req.overwrite else "downloaded",
        }

    @router.post("/aisp-store/install")
    async def install_aisp_from_store(req: InstallAispRequest):
        log = logging.getLogger(__name__)
        if runtime.agents_dir is None:
            raise HTTPException(400, "Requires agents_dir mode")
        if req.agent_name not in runtime.runners:
            raise HTTPException(404, f"Agent '{req.agent_name}' not found")
        runtime.require_resource_mutation(req.agent_name)
        try:
            skill = validate_package_name(req.skill, "_aisp")
        except StoreValidationError as exc:
            raise HTTPException(400, str(exc)) from None
        store_api, _, _ = normalized_github_urls(
            req.repo or default_repo,
            "aisp_store",
        )
        dest = runtime.agents_dir / req.agent_name / "aisp" / skill
        if dest.exists() and not req.overwrite:
            version = await read_local_version(
                f"{req.agent_name}/aisp",
                req.skill,
            )
            raise HTTPException(
                409,
                {
                    "message": (
                        f"'{req.skill}' already exists in agent '{req.agent_name}'"
                    ),
                    "local_version": version,
                },
            )
        try:
            count = await download_package(
                f"{store_api}/{skill}",
                dest,
                req.overwrite,
                skill,
                log,
                agent_name=req.agent_name,
            )
        except HTTPException:
            raise
        except Exception as exc:
            log.error("Failed to install %s: %s", req.skill, public_exception_summary(exc))
            raise HTTPException(
                502,
                f"Failed to download from GitHub: {public_exception_summary(exc)}",
            ) from None
        return {
            "skill": req.skill,
            "agent": req.agent_name,
            "files_installed": count,
            "status": "updated" if req.overwrite else "installed",
        }

    return StoreRoutes(router=router, shutdown=(stop_listing_tasks,))


__all__ = ["StoreRouteLimits", "StoreRoutes", "create_store_routes"]
