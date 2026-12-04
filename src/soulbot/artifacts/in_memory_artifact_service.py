"""InMemoryArtifactService — non-persistent artifact storage."""

from __future__ import annotations

import logging
from collections import OrderedDict
from copy import deepcopy
from typing import Optional

from .base_artifact_service import Artifact, BaseArtifactService

logger = logging.getLogger(__name__)

# 100 MB default cap
_DEFAULT_MAX_BYTES = 100 * 1024 * 1024


class InMemoryArtifactService(BaseArtifactService):
    """Stores immutable artifact versions in memory with LRU eviction.

    Args:
        max_total_bytes: Maximum total size of stored artifact data in bytes.
            When exceeded, the least-recently-used artifacts are evicted.
            Set to ``0`` to disable the limit.
    """

    def __init__(self, max_total_bytes: int = _DEFAULT_MAX_BYTES) -> None:
        if max_total_bytes < 0:
            raise ValueError("max_total_bytes must be zero or greater")
        # Flat LRU index: (app, user, session, name, version) -> metadata/data.
        self._lru: OrderedDict[
            tuple[str, str, str, str, int],
            tuple[Artifact, bytes],
        ] = OrderedDict()
        self._versions: dict[tuple[str, str, str, str], list[int]] = {}
        self._next_versions: dict[tuple[str, str, str, str], int] = {}
        self._total_bytes: int = 0
        self._max_bytes: int = max_total_bytes

    @staticmethod
    def _freeze_data(data: bytes) -> bytes:
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError("artifact data must be bytes-like")
        return bytes(data)

    def _remove_version(
        self,
        key: tuple[str, str, str, str, int],
    ) -> None:
        entry = self._lru.pop(key, None)
        if entry is None:
            return
        self._total_bytes -= entry[0].size
        base_key = key[:4]
        versions = self._versions.get(base_key)
        if versions is not None:
            versions.remove(key[4])
            if not versions:
                self._versions.pop(base_key, None)

    def _evict_until(self, needed: int) -> None:
        """Evict oldest entries until *needed* bytes can fit."""
        if self._max_bytes <= 0:
            return
        while self._lru and self._total_bytes + needed > self._max_bytes:
            key = next(iter(self._lru))
            artifact = self._lru[key][0]
            self._remove_version(key)
            logger.debug(
                "Evicted artifact %s/%s/%s/%s version %d (%d bytes)",
                *key,
                artifact.size,
            )

    async def save_artifact(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
        name: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        metadata: Optional[dict] = None,
    ) -> Artifact:
        base_key = (app_name, user_id, session_id, name)
        payload = self._freeze_data(data)
        size = len(payload)
        if self._max_bytes > 0 and size > self._max_bytes:
            raise ValueError(
                f"Artifact size {size} exceeds the {self._max_bytes}-byte store limit"
            )

        self._evict_until(size)

        version = self._next_versions.get(base_key, 0)
        artifact = Artifact(
            name=name,
            content_type=content_type,
            size=size,
            version=version,
            metadata=deepcopy(metadata) if metadata is not None else {},
        )
        version_key = (*base_key, version)
        self._lru[version_key] = (artifact, payload)
        self._versions.setdefault(base_key, []).append(version)
        self._next_versions[base_key] = version + 1
        self._total_bytes += size
        return artifact.model_copy(deep=True)

    def _resolve_version_key(
        self,
        base_key: tuple[str, str, str, str],
        version: int | None,
    ) -> tuple[str, str, str, str, int] | None:
        versions = self._versions.get(base_key)
        if not versions:
            return None
        selected = versions[-1] if version is None else version
        key = (*base_key, selected)
        return key if key in self._lru else None

    async def get_artifact(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
        name: str,
        *,
        version: int | None = None,
    ) -> Optional[bytes]:
        key = self._resolve_version_key(
            (app_name, user_id, session_id, name),
            version,
        )
        if key is None:
            return None
        entry = self._lru.get(key)
        self._lru.move_to_end(key)  # mark as recently used
        assert entry is not None
        return entry[1]

    async def get_artifact_metadata(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
        name: str,
        *,
        version: int | None = None,
    ) -> Optional[Artifact]:
        key = self._resolve_version_key(
            (app_name, user_id, session_id, name),
            version,
        )
        if key is None:
            return None
        entry = self._lru.get(key)
        self._lru.move_to_end(key)
        assert entry is not None
        return entry[0].model_copy(deep=True)

    async def list_artifacts(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
    ) -> list[Artifact]:
        prefix = (app_name, user_id, session_id)
        artifacts = []
        for base_key, versions in self._versions.items():
            if base_key[:3] != prefix or not versions:
                continue
            entry = self._lru.get((*base_key, versions[-1]))
            if entry is not None:
                artifacts.append(entry[0].model_copy(deep=True))
        return sorted(artifacts, key=lambda artifact: artifact.name)

    async def delete_artifact(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
        name: str,
    ) -> None:
        base_key = (app_name, user_id, session_id, name)
        for version in list(self._versions.get(base_key, [])):
            self._remove_version((*base_key, version))
        self._next_versions.pop(base_key, None)

    async def list_versions(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
        name: str,
    ) -> list[int]:
        """Return retained versions in ascending order."""
        return list(self._versions.get((app_name, user_id, session_id, name), []))
