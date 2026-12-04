"""Tests for InMemoryArtifactService."""

import pytest

from soulbot.artifacts import InMemoryArtifactService


@pytest.fixture
def service():
    return InMemoryArtifactService()


class TestInMemoryArtifactService:
    @pytest.mark.asyncio
    async def test_save_and_get(self, service):
        data = b"hello world"
        artifact = await service.save_artifact("app", "u1", "s1", "file.txt", data)
        assert artifact.name == "file.txt"
        assert artifact.size == len(data)
        assert artifact.version == 0

        retrieved = await service.get_artifact("app", "u1", "s1", "file.txt")
        assert retrieved == data

    @pytest.mark.asyncio
    async def test_get_nonexistent(self, service):
        result = await service.get_artifact("app", "u1", "s1", "nope.txt")
        assert result is None

    @pytest.mark.asyncio
    async def test_content_type(self, service):
        await service.save_artifact(
            "app", "u1", "s1", "image.png", b"\x89PNG",
            content_type="image/png",
        )
        meta = await service.get_artifact_metadata("app", "u1", "s1", "image.png")
        assert meta.content_type == "image/png"

    @pytest.mark.asyncio
    async def test_metadata(self, service):
        await service.save_artifact(
            "app", "u1", "s1", "report.pdf", b"%PDF",
            metadata={"agent": "writer"},
        )
        meta = await service.get_artifact_metadata("app", "u1", "s1", "report.pdf")
        assert meta.metadata == {"agent": "writer"}

    @pytest.mark.asyncio
    async def test_metadata_is_isolated_from_callers(self, service):
        source = {"nested": {"owner": "writer"}}
        saved = await service.save_artifact(
            "app", "u1", "s1", "report.pdf", b"%PDF", metadata=source,
        )
        source["nested"]["owner"] = "source-mutated"
        saved.metadata["nested"]["owner"] = "return-mutated"

        fetched = await service.get_artifact_metadata(
            "app", "u1", "s1", "report.pdf",
        )
        fetched.metadata["nested"]["owner"] = "fetch-mutated"
        listed = await service.list_artifacts("app", "u1", "s1")
        listed[0].metadata["nested"]["owner"] = "list-mutated"

        stored = await service.get_artifact_metadata(
            "app", "u1", "s1", "report.pdf",
        )
        assert stored.metadata == {"nested": {"owner": "writer"}}

    @pytest.mark.asyncio
    async def test_metadata_nonexistent(self, service):
        meta = await service.get_artifact_metadata("app", "u1", "s1", "nope")
        assert meta is None

    @pytest.mark.asyncio
    async def test_list_artifacts(self, service):
        await service.save_artifact("app", "u1", "s1", "a.txt", b"aaa")
        await service.save_artifact("app", "u1", "s1", "b.txt", b"bbb")
        await service.save_artifact("app", "u1", "s2", "c.txt", b"ccc")

        artifacts = await service.list_artifacts("app", "u1", "s1")
        assert len(artifacts) == 2
        names = {a.name for a in artifacts}
        assert names == {"a.txt", "b.txt"}

    @pytest.mark.asyncio
    async def test_delete_artifact(self, service):
        await service.save_artifact("app", "u1", "s1", "f.txt", b"data")
        await service.delete_artifact("app", "u1", "s1", "f.txt")
        assert await service.get_artifact("app", "u1", "s1", "f.txt") is None

    @pytest.mark.asyncio
    async def test_delete_nonexistent(self, service):
        # Should not raise
        await service.delete_artifact("app", "u1", "s1", "nope")

    @pytest.mark.asyncio
    async def test_overwrite(self, service):
        first = await service.save_artifact("app", "u1", "s1", "f.txt", b"old")
        second = await service.save_artifact(
            "app", "u1", "s1", "f.txt", b"new content"
        )

        data = await service.get_artifact("app", "u1", "s1", "f.txt")
        assert data == b"new content"
        assert first.version == 0
        assert second.version == 1
        assert await service.get_artifact(
            "app", "u1", "s1", "f.txt", version=0
        ) == b"old"
        assert await service.list_versions("app", "u1", "s1", "f.txt") == [0, 1]

        meta = await service.get_artifact_metadata("app", "u1", "s1", "f.txt")
        assert meta.size == len(b"new content")
        assert meta.version == 1

    @pytest.mark.asyncio
    async def test_missing_or_negative_version_is_not_latest(self, service):
        await service.save_artifact("app", "u1", "s1", "f.txt", b"v0")

        assert await service.get_artifact(
            "app", "u1", "s1", "f.txt", version=99
        ) is None
        assert await service.get_artifact(
            "app", "u1", "s1", "f.txt", version=-1
        ) is None

    @pytest.mark.asyncio
    async def test_session_isolation(self, service):
        await service.save_artifact("app", "u1", "s1", "f.txt", b"session1")
        await service.save_artifact("app", "u1", "s2", "f.txt", b"session2")

        assert await service.get_artifact("app", "u1", "s1", "f.txt") == b"session1"
        assert await service.get_artifact("app", "u1", "s2", "f.txt") == b"session2"

    @pytest.mark.asyncio
    async def test_binary_data(self, service):
        data = bytes(range(256))
        await service.save_artifact("app", "u1", "s1", "bin", data)
        assert await service.get_artifact("app", "u1", "s1", "bin") == data

    @pytest.mark.asyncio
    async def test_mutable_bytes_are_frozen_on_save(self, service):
        source = bytearray(b"before")
        await service.save_artifact("app", "u1", "s1", "file", source)
        source[:] = b"mutate"

        assert await service.get_artifact("app", "u1", "s1", "file") == b"before"

    @pytest.mark.asyncio
    async def test_rejects_non_bytes_payload(self, service):
        with pytest.raises(TypeError, match="bytes-like"):
            await service.save_artifact("app", "u1", "s1", "file", "text")

    @pytest.mark.asyncio
    async def test_oversized_overwrite_is_rejected_without_losing_old_value(self):
        service = InMemoryArtifactService(max_total_bytes=5)
        await service.save_artifact("app", "u1", "s1", "file", b"old")

        with pytest.raises(ValueError, match="exceeds"):
            await service.save_artifact("app", "u1", "s1", "file", b"123456")

        assert await service.get_artifact("app", "u1", "s1", "file") == b"old"
        saved = await service.save_artifact("app", "u1", "s1", "file", b"new")
        assert saved.version == 1

    @pytest.mark.asyncio
    async def test_lru_evicts_versions_without_reusing_version_numbers(self):
        service = InMemoryArtifactService(max_total_bytes=6)
        first = await service.save_artifact("app", "u1", "s1", "file", b"111")
        second = await service.save_artifact("app", "u1", "s1", "file", b"222")
        # Touch v0, making v1 the least recently used version.
        assert await service.get_artifact(
            "app", "u1", "s1", "file", version=0
        ) == b"111"
        third = await service.save_artifact("app", "u1", "s1", "file", b"333")

        assert (first.version, second.version, third.version) == (0, 1, 2)
        assert await service.list_versions("app", "u1", "s1", "file") == [0, 2]
        assert await service.get_artifact(
            "app", "u1", "s1", "file", version=1
        ) is None
        assert await service.get_artifact("app", "u1", "s1", "file") == b"333"

    def test_rejects_negative_store_limit(self):
        with pytest.raises(ValueError, match="zero or greater"):
            InMemoryArtifactService(max_total_bytes=-1)
