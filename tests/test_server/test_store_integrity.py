"""Pinned GitHub content and LFS integrity, with no network requests."""

import hashlib
import logging
import time

import pytest

from soulbot.server import store_client as store


COMMIT = "a" * 40
ENTRY = b'[{"content":{"name":"demo"}}]'
API = "https://api.github.com/repos/o/r/contents/demo_aiap"


def install(tmp_path, *, overwrite=False):
    return store.download_store_dir(
        API, tmp_path / "demo_aiap", allowed_root=tmp_path,
        overwrite=overwrite, logger=logging.getLogger("test"),
    )


def test_pins_commit_for_nested_listing_and_downloads(tmp_path, monkeypatch):
    seen = []

    def listing(url, **kwargs):
        seen.append(url)
        if "/commits/" in url:
            return {"sha": COMMIT}
        assert url.endswith("?ref=" + COMMIT)
        if "/nested?" in url:
            return [{"name": "asset.txt", "type": "file", "sha": store._git_blob_sha(b"asset")}]
        return [
            {"name": "main.aisop.json", "type": "file", "sha": store._git_blob_sha(ENTRY), "download_url": "https://attacker.invalid/ignored"},
            {"name": "nested", "type": "dir", "url": "https://api.github.com/repos/other/repo/contents/wrong"},
        ]

    def download(url, **kwargs):
        seen.append(url)
        assert url.startswith(f"https://raw.githubusercontent.com/o/r/{COMMIT}/demo_aiap/")
        return b"asset" if url.endswith("asset.txt") else ENTRY

    monkeypatch.setattr(store, "fetch_json", listing)
    monkeypatch.setattr(store, "read_url_bytes", download)
    assert install(tmp_path) == 2
    assert sum("/commits/" in url for url in seen) == 1
    assert (tmp_path / "demo_aiap/nested/asset.txt").read_bytes() == b"asset"


@pytest.mark.parametrize("sha", [None, "wrong", "b" * 40])
def test_mismatched_digest_keeps_existing_install_and_removes_temp(tmp_path, monkeypatch, sha):
    dest = tmp_path / "demo_aiap"
    dest.mkdir()
    (dest / "old.txt").write_bytes(b"preserve")
    monkeypatch.setattr(store, "fetch_json", lambda url, **kw: {"sha": COMMIT} if "/commits/" in url else [
        {"name": "main.aisop.json", "type": "file", "sha": sha, "download_url": "https://raw.githubusercontent.com/o/r/main/main.aisop.json"}
    ])
    monkeypatch.setattr(store, "read_url_bytes", lambda *a, **k: ENTRY)
    with pytest.raises(store.StoreClientError, match="digest|integrity"):
        install(tmp_path, overwrite=True)
    assert (dest / "old.txt").read_bytes() == b"preserve"
    assert list(tmp_path.glob(".demo_aiap.*")) == []


@pytest.mark.parametrize("corrupt_pointer,corrupt_payload", [(False, False), (True, False), (False, True)])
def test_lfs_payload_requires_verified_pointer_and_sha256(monkeypatch, corrupt_pointer, corrupt_payload):
    payload = b"synthetic large object"
    pointer = (
        "version https://git-lfs.github.com/spec/v1\n"
        f"oid sha256:{hashlib.sha256(payload).hexdigest()}\nsize {len(payload)}\n"
    ).encode()
    sha = store._git_blob_sha(pointer)

    def read(url, **kwargs):
        assert url == f"https://api.github.com/repos/o/r/git/blobs/{sha}"
        assert kwargs["max_bytes"] == 1024
        return pointer + b"bad" if corrupt_pointer else pointer

    monkeypatch.setattr(store, "read_url_bytes", read)
    if corrupt_pointer or corrupt_payload:
        with pytest.raises(store.StoreClientError, match="integrity"):
            store._verify_downloaded_blob(payload + (b"bad" if corrupt_payload else b""), sha, "o/r", time.monotonic() + 10)
    else:
        store._verify_downloaded_blob(payload, sha, "o/r", time.monotonic() + 10)


@pytest.mark.parametrize("commit", [[], {}, {"sha": "not-a-commit"}])
def test_invalid_commit_never_downloads_files(tmp_path, monkeypatch, commit):
    monkeypatch.setattr(store, "fetch_json", lambda *a, **k: commit)
    monkeypatch.setattr(store, "read_url_bytes", lambda *a, **k: pytest.fail("must not download"))
    with pytest.raises(store.StoreClientError, match="commit digest"):
        install(tmp_path)
    assert not (tmp_path / "demo_aiap").exists()


@pytest.mark.parametrize("url", ["https://api.github.com/x", API + "?ref=a&ref=b", API + "?token=secret", API + "#fragment"])
def test_invalid_source_is_rejected_before_network(monkeypatch, url):
    monkeypatch.setattr(store, "fetch_json", lambda *a, **k: pytest.fail("must not fetch"))
    with pytest.raises(store.StoreValidationError):
        store._pin_github_directory(url, time.monotonic() + 10)
