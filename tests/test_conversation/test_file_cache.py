"""Tests for FileCache — JSON persistence, TTL cleanup."""

import asyncio
import gc
import json
import time
import warnings
from pathlib import Path

import pytest

from soulbot.conversation import cache as cache_module
from soulbot.conversation.cache import FileCache


class TestFileBasicOps:
    async def test_set_and_get(self, tmp_path: Path):
        cache = FileCache(tmp_path / "cache.json")
        await cache.set("k", "v")
        assert await cache.get("k") == "v"

    async def test_get_miss(self, tmp_path: Path):
        cache = FileCache(tmp_path / "cache.json")
        assert await cache.get("missing") is None

    async def test_delete(self, tmp_path: Path):
        cache = FileCache(tmp_path / "cache.json")
        await cache.set("k", "v")
        assert await cache.delete("k") is True
        assert await cache.get("k") is None

    async def test_delete_missing(self, tmp_path: Path):
        cache = FileCache(tmp_path / "cache.json")
        assert await cache.delete("nope") is False

    async def test_exists(self, tmp_path: Path):
        cache = FileCache(tmp_path / "cache.json")
        await cache.set("k", "v")
        assert await cache.exists("k") is True
        assert await cache.exists("nope") is False


class TestFilePersistence:
    async def test_persists_to_disk(self, tmp_path: Path):
        path = tmp_path / "cache.json"
        cache = FileCache(path)
        await cache.set("k", "hello")
        # Verify file exists and contains data
        raw = json.loads(path.read_text(encoding="utf-8"))
        assert "k" in raw
        assert raw["k"]["value"] == "hello"

    async def test_reload_from_disk(self, tmp_path: Path):
        path = tmp_path / "cache.json"
        cache1 = FileCache(path)
        await cache1.set("k", [1, 2, 3])

        # New instance loads from the same file
        cache2 = FileCache(path)
        assert await cache2.get("k") == [1, 2, 3]

    async def test_creates_parent_dirs(self, tmp_path: Path):
        path = tmp_path / "sub" / "dir" / "cache.json"
        cache = FileCache(path)
        await cache.set("k", "v")
        assert path.exists()

    async def test_handles_corrupt_file(self, tmp_path: Path):
        path = tmp_path / "cache.json"
        path.write_text("not json!", encoding="utf-8")
        cache = FileCache(path)
        assert await cache.get("anything") is None

    async def test_rejects_nonstandard_json_constants_on_load(self, tmp_path: Path):
        path = tmp_path / "cache.json"
        path.write_text('{"bad":{"value":NaN}}', encoding="utf-8")

        cache = FileCache(path)

        assert await cache.get("bad") is None

    async def test_ignores_valid_json_with_invalid_cache_shape(self, tmp_path: Path):
        path = tmp_path / "cache.json"
        path.write_text('[{"value":"not-an-object-map"}]', encoding="utf-8")

        cache = FileCache(path)

        assert await cache.get("anything") is None

    async def test_skips_malformed_entries(self, tmp_path: Path):
        path = tmp_path / "cache.json"
        path.write_text(
            json.dumps({
                "scalar": "bad",
                "expiry": {"value": "bad", "expire_at": "tomorrow"},
                "valid": {"value": "ok"},
            }),
            encoding="utf-8",
        )

        cache = FileCache(path)

        assert await cache.get("scalar") is None
        assert await cache.get("expiry") is None
        assert await cache.get("valid") == "ok"

    async def test_nonserializable_update_preserves_previous_value(self, tmp_path: Path):
        path = tmp_path / "cache.json"
        cache = FileCache(path)
        await cache.set("key", "old")

        with pytest.raises(ValueError, match="not JSON serializable"):
            await cache.set("key", object())

        assert await cache.get("key") == "old"
        assert json.loads(path.read_text(encoding="utf-8"))["key"]["value"] == "old"

    async def test_nonfinite_update_preserves_previous_value(self, tmp_path: Path):
        path = tmp_path / "cache.json"
        cache = FileCache(path)
        await cache.set("key", "old")

        with pytest.raises(ValueError, match="not JSON serializable"):
            await cache.set("key", {"score": float("nan")})

        assert await cache.get("key") == "old"
        assert "NaN" not in path.read_text(encoding="utf-8")

    async def test_size_limit_rejects_update_without_mutation(self, tmp_path: Path, monkeypatch):
        monkeypatch.setattr(cache_module, "_MAX_FILE_CACHE_BYTES", 80)
        cache = FileCache(tmp_path / "cache.json")
        await cache.set("small", "ok")

        with pytest.raises(ValueError, match="byte limit"):
            await cache.set("large", "x" * 100)

        assert await cache.get("small") == "ok"
        assert await cache.get("large") is None

    async def test_flush_persists_debounced_write(self, tmp_path: Path):
        path = tmp_path / "cache.json"
        cache = FileCache(path, debounce_seconds=60)
        await cache.set("key", "value")

        cache._save_task.cancel()
        await cache.flush()

        assert json.loads(path.read_text(encoding="utf-8"))["key"]["value"] == "value"

    async def test_flush_persists_and_propagates_caller_cancellation(self, tmp_path: Path):
        path = tmp_path / "cache.json"
        cache = FileCache(path, debounce_seconds=60)
        await cache.set("key", "value")
        flush_task = asyncio.create_task(cache.flush())
        await asyncio.sleep(0)

        flush_task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await flush_task
        assert json.loads(path.read_text(encoding="utf-8"))["key"]["value"] == "value"

    def test_debounce_without_running_loop_closes_unscheduled_coroutine(
        self,
        tmp_path: Path,
    ):
        path = tmp_path / "cache.json"
        cache = FileCache(path, debounce_seconds=1)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            cache._schedule_save()
            gc.collect()

        assert path.exists()
        assert not [warning for warning in caught if warning.category is RuntimeWarning]

    @pytest.mark.parametrize(
        "debounce",
        [-1, True, "1", float("nan"), float("inf"), 10 ** 10_000],
        ids=["negative", "bool", "string", "nan", "inf", "overflow"],
    )
    def test_rejects_invalid_debounce(self, tmp_path: Path, debounce):
        with pytest.raises(ValueError, match="finite non-negative"):
            FileCache(tmp_path / "cache.json", debounce_seconds=debounce)


class TestFileTTL:
    async def test_ttl_expiry(self, tmp_path: Path, monkeypatch):
        now = [100.0]
        monkeypatch.setattr(cache_module, "_monotonic", lambda: now[0])
        cache = FileCache(tmp_path / "cache.json")
        await cache.set("k", "v", ttl=1)
        assert await cache.get("k") == "v"
        now[0] += 1
        assert await cache.get("k") is None

    @pytest.mark.parametrize(
        "ttl",
        [True, "1", float("nan"), float("inf"), float("-inf"), 10 ** 10_000],
        ids=["bool", "string", "nan", "inf", "negative-inf", "overflow"],
    )
    async def test_rejects_invalid_ttl(self, tmp_path: Path, ttl):
        cache = FileCache(tmp_path / "cache.json")

        with pytest.raises(ValueError, match="finite number"):
            await cache.set("k", "v", ttl=ttl)

        assert await cache.get("k") is None

    async def test_expired_pruned_on_load(self, tmp_path: Path):
        path = tmp_path / "cache.json"
        # Write a manually expired entry
        data = {"old": {"value": "stale", "expire_at": time.time() - 100}}
        path.write_text(json.dumps(data), encoding="utf-8")
        cache = FileCache(path)
        assert await cache.get("old") is None

    async def test_exists_expired(self, tmp_path: Path, monkeypatch):
        now = [100.0]
        monkeypatch.setattr(cache_module, "_monotonic", lambda: now[0])
        cache = FileCache(tmp_path / "cache.json")
        await cache.set("k", "v", ttl=1)
        now[0] += 1
        assert await cache.exists("k") is False
