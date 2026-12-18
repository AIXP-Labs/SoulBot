"""Security, bounds and transaction tests for the remote package store."""

from __future__ import annotations

import logging

import pytest

from soulbot.server import store_client
from soulbot.server.store_client import (
    StoreClientError,
    StoreValidationError,
    copy_local_package_dir,
    download_store_dir,
    github_urls,
    read_url_bytes,
    validate_github_repo,
    validate_package_name,
)


@pytest.fixture(autouse=True)
def fixed_commit_for_existing_download_fixtures(monkeypatch):
    # These legacy cases test bounds/transactions, not commit resolution.
    monkeypatch.setattr(store_client, "_pin_github_directory", lambda url, deadline: url + "?ref=" + "a" * 40)


@pytest.mark.parametrize(
    "repo",
    ["owner/repo?x=1", "owner/repo/extra", "../repo", ".hidden/repo", "owner/..", "owner repo/x"],
)
def test_rejects_malformed_repository(repo):
    with pytest.raises(StoreValidationError):
        validate_github_repo(repo)


def test_builds_only_fixed_github_urls():
    api, raw, repo = github_urls("AIXP-Labs/AIXPStore")

    assert api == "https://api.github.com/repos/AIXP-Labs/AIXPStore/contents/aiap_store"
    assert raw.startswith("https://raw.githubusercontent.com/AIXP-Labs/")
    assert repo == "AIXP-Labs/AIXPStore"


@pytest.mark.parametrize("name", ["../evil_aiap", ".hidden_aiap", "bad/name_aiap", "x_aisp"])
def test_rejects_unsafe_or_wrong_package_names(name):
    with pytest.raises(StoreValidationError):
        validate_package_name(name, "_aiap")


def test_rejects_non_https_and_non_github_urls(monkeypatch):
    called = False

    def fake_urlopen(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("network should not be called")

    monkeypatch.setattr(store_client, "_open_url", fake_urlopen)

    with pytest.raises(StoreValidationError):
        read_url_bytes("file:///etc/passwd", max_bytes=100)
    with pytest.raises(StoreValidationError):
        read_url_bytes("https://attacker.example/payload", max_bytes=100)
    assert called is False


class _Response:
    def __init__(self, data: bytes, *, url: str, content_length: int | None = None):
        self._data = data
        self._url = url
        self.headers = {}
        if content_length is not None:
            self.headers["Content-Length"] = str(content_length)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def geturl(self):
        return self._url

    def read(self, size=-1):
        return self._data if size < 0 else self._data[:size]


def test_rejects_redirect_to_untrusted_host(monkeypatch):
    monkeypatch.setattr(
        store_client,
        "_open_url",
        lambda *a, **k: _Response(b"x", url="https://attacker.example/payload"),
    )

    with pytest.raises(StoreValidationError):
        read_url_bytes("https://api.github.com/repos/x/y", max_bytes=100)


def test_enforces_declared_and_actual_response_size(monkeypatch):
    response = _Response(
        b"123456",
        url="https://raw.githubusercontent.com/o/r/main/file",
        content_length=6,
    )
    monkeypatch.setattr(store_client, "_open_url", lambda *a, **k: response)

    with pytest.raises(StoreClientError, match="size limit"):
        read_url_bytes("https://raw.githubusercontent.com/o/r/main/file", max_bytes=5)

    response.headers.clear()
    with pytest.raises(StoreClientError, match="size limit"):
        read_url_bytes("https://raw.githubusercontent.com/o/r/main/file", max_bytes=5)


def test_read_url_bytes_passes_validated_timeout(monkeypatch):
    seen: list[float] = []

    def fake_open(request, timeout):
        seen.append(timeout)
        return _Response(b"ok", url=request.full_url)

    monkeypatch.setattr(store_client, "_open_url", fake_open)

    assert read_url_bytes(
        "https://raw.githubusercontent.com/o/r/main/file",
        max_bytes=10,
        timeout=2.5,
    ) == b"ok"
    assert seen == [2.5]


@pytest.mark.parametrize(
    "timeout",
    [0, -1, float("nan"), float("inf"), True, "15", 10**400],
)
def test_read_url_bytes_rejects_invalid_timeout(timeout, monkeypatch):
    monkeypatch.setattr(
        store_client,
        "_open_url",
        lambda *args, **kwargs: pytest.fail("network must not be called"),
    )

    with pytest.raises(StoreValidationError, match="finite positive"):
        read_url_bytes(
            "https://raw.githubusercontent.com/o/r/main/file",
            max_bytes=10,
            timeout=timeout,
        )


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_fetch_json_rejects_nonstandard_constants(monkeypatch, constant):
    monkeypatch.setattr(
        store_client,
        "read_url_bytes",
        lambda *args, **kwargs: f'{{"value":{constant}}}'.encode(),
    )

    with pytest.raises(StoreClientError, match="invalid JSON"):
        store_client.fetch_json("https://api.github.com/repos/o/r")


def test_redirect_handler_rejects_untrusted_location():
    handler = store_client._SafeRedirectHandler()
    request = store_client.urllib.request.Request("https://api.github.com/repos/o/r")

    with pytest.raises(StoreValidationError):
        handler.redirect_request(
            request,
            None,
            302,
            "Found",
            {},
            "http://127.0.0.1/internal",
        )


@pytest.mark.parametrize("name", ["CON", "trailing.", "bad:name", "zero\u200bwidth"])
def test_rejects_nonportable_remote_path_components(name, tmp_path, monkeypatch):
    monkeypatch.setattr(
        store_client,
        "fetch_json",
        lambda *a, **k: [{
            "name": name,
            "type": "file",
            "download_url": "https://raw.githubusercontent.com/o/r/main/x",
        }],
    )

    with pytest.raises(StoreClientError, match="unsafe path"):
        download_store_dir(
            "https://api.github.com/repos/o/r/contents/demo_aiap",
            tmp_path / "demo_aiap",
            allowed_root=tmp_path,
            overwrite=False,
            logger=logging.getLogger("test"),
        )


def test_rejects_unicode_normalization_duplicate_names(tmp_path, monkeypatch):
    monkeypatch.setattr(
        store_client,
        "fetch_json",
        lambda *a, **k: [
            {
                "name": "caf\u00e9",
                "type": "file",
                "sha": store_client._git_blob_sha(b"content"),
                "download_url": "https://raw.githubusercontent.com/o/r/main/a",
            },
            {
                "name": "cafe\u0301",
                "type": "file",
                "download_url": "https://raw.githubusercontent.com/o/r/main/b",
            },
        ],
    )
    monkeypatch.setattr(store_client, "read_url_bytes", lambda *a, **k: b"content")

    with pytest.raises(StoreClientError, match="duplicate"):
        download_store_dir(
            "https://api.github.com/repos/o/r/contents/demo_aiap",
            tmp_path / "demo_aiap",
            allowed_root=tmp_path,
            overwrite=False,
            logger=logging.getLogger("test"),
        )


def test_rejects_casefold_duplicate_remote_names(tmp_path, monkeypatch):
    monkeypatch.setattr(
        store_client,
        "fetch_json",
        lambda *a, **k: [
            {
                "name": "README.md",
                "type": "file",
                "sha": store_client._git_blob_sha(b"content"),
                "download_url": "https://raw.githubusercontent.com/o/r/main/a",
            },
            {
                "name": "readme.md",
                "type": "file",
                "download_url": "https://raw.githubusercontent.com/o/r/main/b",
            },
        ],
    )
    monkeypatch.setattr(store_client, "read_url_bytes", lambda *a, **k: b"content")

    with pytest.raises(StoreClientError, match="duplicate"):
        download_store_dir(
            "https://api.github.com/repos/o/r/contents/demo_aiap",
            tmp_path / "demo_aiap",
            allowed_root=tmp_path,
            overwrite=False,
            logger=logging.getLogger("test"),
        )


def test_enforces_entry_count_and_depth_limits(tmp_path, monkeypatch):
    monkeypatch.setattr(store_client, "MAX_PACKAGE_ENTRIES", 1)
    monkeypatch.setattr(
        store_client,
        "fetch_json",
        lambda *a, **k: [
            {
                "name": "one",
                "type": "file",
                "sha": store_client._git_blob_sha(b"content"),
                "download_url": "https://raw.githubusercontent.com/o/r/main/one",
            },
            {
                "name": "two",
                "type": "file",
                "download_url": "https://raw.githubusercontent.com/o/r/main/two",
            },
        ],
    )
    monkeypatch.setattr(store_client, "read_url_bytes", lambda *a, **k: b"content")
    with pytest.raises(StoreClientError, match="entry count"):
        download_store_dir(
            "https://api.github.com/repos/o/r/contents/demo_aiap",
            tmp_path / "entries_aiap",
            allowed_root=tmp_path,
            overwrite=False,
            logger=logging.getLogger("test"),
        )

    monkeypatch.setattr(store_client, "MAX_PACKAGE_ENTRIES", 100)
    monkeypatch.setattr(store_client, "MAX_RECURSION_DEPTH", 1)
    monkeypatch.setattr(
        store_client,
        "fetch_json",
        lambda url, **kwargs: [
            {"name": "nested", "type": "dir", "url": f"{url}/nested"},
        ],
    )
    with pytest.raises(StoreClientError, match="depth"):
        download_store_dir(
            "https://api.github.com/repos/o/r/contents/demo_aiap",
            tmp_path / "depth_aiap",
            allowed_root=tmp_path,
            overwrite=False,
            logger=logging.getLogger("test"),
        )


@pytest.mark.parametrize("entry_type", ["symlink", "submodule", "unknown"])
def test_rejects_unsupported_remote_entry_types(
    entry_type, tmp_path, monkeypatch,
):
    monkeypatch.setattr(
        store_client,
        "fetch_json",
        lambda *a, **k: [{"name": "linked", "type": entry_type}],
    )

    with pytest.raises(StoreClientError, match="unsupported entry type"):
        download_store_dir(
            "https://api.github.com/repos/o/r/contents/demo_aiap",
            tmp_path / "demo_aiap",
            allowed_root=tmp_path,
            overwrite=False,
            logger=logging.getLogger("test"),
        )


def test_requires_valid_protocol_entry_point(tmp_path, monkeypatch):
    monkeypatch.setattr(store_client, "fetch_json", lambda *a, **k: [])
    with pytest.raises(StoreClientError, match="omitted required entry point"):
        download_store_dir(
            "https://api.github.com/repos/o/r/contents/missing_aiap",
            tmp_path / "missing_aiap",
            allowed_root=tmp_path,
            overwrite=False,
            logger=logging.getLogger("test"),
        )

    monkeypatch.setattr(
        store_client,
        "fetch_json",
        lambda *a, **k: [{
            "name": "main.aisop.json",
            "type": "file",
            "sha": store_client._git_blob_sha(b"{}"),
            "download_url": "https://raw.githubusercontent.com/o/r/main/main.aisop.json",
        }],
    )
    monkeypatch.setattr(store_client, "read_url_bytes", lambda *a, **k: b"{}")
    with pytest.raises(StoreClientError, match="invalid structure"):
        download_store_dir(
            "https://api.github.com/repos/o/r/contents/invalid_aiap",
            tmp_path / "invalid_aiap",
            allowed_root=tmp_path,
            overwrite=False,
            logger=logging.getLogger("test"),
        )


def test_malicious_remote_path_leaves_no_partial_destination(tmp_path, monkeypatch):
    monkeypatch.setattr(
        store_client,
        "fetch_json",
        lambda *a, **k: [{"name": "..", "type": "dir", "url": "https://api.github.com/x"}],
    )
    dest = tmp_path / "store" / "evil_aiap"

    with pytest.raises(StoreClientError, match="unsafe path"):
        download_store_dir(
            "https://api.github.com/repos/o/r/contents/aiap_store/evil_aiap",
            dest,
            allowed_root=tmp_path,
            overwrite=False,
            logger=logging.getLogger("test"),
        )

    assert not dest.exists()
    assert list((tmp_path / "store").glob(".evil_aiap.download-*")) == []


def test_package_deadline_preserves_existing_package(tmp_path, monkeypatch):
    dest = tmp_path / "store" / "demo_aiap"
    dest.mkdir(parents=True)
    (dest / "old.txt").write_text("old", encoding="utf-8")
    now = [100.0]
    observed_timeouts: list[float] = []

    monkeypatch.setattr(store_client.time, "monotonic", lambda: now[0])

    def delayed_listing(*args, timeout, **kwargs):
        observed_timeouts.append(timeout)
        now[0] = 101.1
        return []

    monkeypatch.setattr(store_client, "fetch_json", delayed_listing)

    with pytest.raises(StoreClientError, match="timed out"):
        download_store_dir(
            "https://api.github.com/repos/o/r/contents/aiap_store/demo_aiap",
            dest,
            allowed_root=tmp_path,
            overwrite=True,
            logger=logging.getLogger("test"),
            timeout_seconds=1,
        )

    assert observed_timeouts == [pytest.approx(1.0)]
    assert (dest / "old.txt").read_text(encoding="utf-8") == "old"
    assert list(dest.parent.glob(".demo_aiap.download-*")) == []


def test_package_deadline_shrinks_each_request_timeout(tmp_path, monkeypatch):
    now = [10.0]
    observed: list[tuple[str, float]] = []

    monkeypatch.setattr(store_client.time, "monotonic", lambda: now[0])

    def listing(*args, timeout, **kwargs):
        observed.append(("listing", timeout))
        now[0] = 11.0
        return [{
            "name": "main.aisop.json",
            "type": "file",
            "sha": store_client._git_blob_sha(b'[{"content":{"name":"demo"}}]'),
            "download_url": "https://raw.githubusercontent.com/o/r/main/main.aisop.json",
        }]

    def file_download(*args, timeout, **kwargs):
        observed.append(("file", timeout))
        return b'[{"content":{"name":"demo"}}]'

    monkeypatch.setattr(store_client, "fetch_json", listing)
    monkeypatch.setattr(store_client, "read_url_bytes", file_download)

    count = download_store_dir(
        "https://api.github.com/repos/o/r/contents/aiap_store/demo_aiap",
        tmp_path / "demo_aiap",
        allowed_root=tmp_path,
        overwrite=False,
        logger=logging.getLogger("test"),
        timeout_seconds=3,
    )

    assert count == 1
    assert observed == [
        ("listing", pytest.approx(3.0)),
        ("file", pytest.approx(2.0)),
    ]


@pytest.mark.parametrize(
    "timeout",
    [0, -1, float("nan"), float("inf"), True, "300", 10**400],
)
def test_package_download_rejects_invalid_deadline(tmp_path, timeout):
    with pytest.raises(StoreValidationError, match="finite positive"):
        download_store_dir(
            "https://api.github.com/repos/o/r/contents/aiap_store/demo_aiap",
            tmp_path / "demo_aiap",
            allowed_root=tmp_path,
            overwrite=False,
            logger=logging.getLogger("test"),
            timeout_seconds=timeout,
        )


def test_failed_overwrite_restores_existing_package(tmp_path, monkeypatch):
    dest = tmp_path / "store" / "demo_aiap"
    dest.mkdir(parents=True)
    (dest / "old.txt").write_text("old", encoding="utf-8")

    def fail_download(api_url, temp, logger, state, *, deadline, depth):
        (temp / "partial.txt").write_text("partial", encoding="utf-8")
        raise StoreClientError("controlled failure")

    monkeypatch.setattr(store_client, "_download_github_dir", fail_download)

    with pytest.raises(StoreClientError, match="controlled failure"):
        download_store_dir(
            "https://api.github.com/repos/o/r/contents/aiap_store/demo_aiap",
            dest,
            allowed_root=tmp_path,
            overwrite=True,
            logger=logging.getLogger("test"),
        )

    assert (dest / "old.txt").read_text(encoding="utf-8") == "old"
    assert not (dest / "partial.txt").exists()


def test_successful_overwrite_swaps_complete_package(tmp_path, monkeypatch):
    dest = tmp_path / "store" / "demo_aiap"
    dest.mkdir(parents=True)
    (dest / "old.txt").write_text("old", encoding="utf-8")

    def complete_download(api_url, temp, logger, state, *, deadline, depth):
        (temp / "main.aisop.json").write_text(
            '[{"content":{"name":"demo"}}]',
            encoding="utf-8",
        )
        (temp / "new.txt").write_text("new", encoding="utf-8")
        state.files = 1

    monkeypatch.setattr(store_client, "_download_github_dir", complete_download)

    count = download_store_dir(
        "https://api.github.com/repos/o/r/contents/aiap_store/demo_aiap",
        dest,
        allowed_root=tmp_path,
        overwrite=True,
        logger=logging.getLogger("test"),
    )

    assert count == 1
    assert (dest / "new.txt").read_text(encoding="utf-8") == "new"
    assert not (dest / "old.txt").exists()


def test_rejects_destination_outside_allowed_root(tmp_path):
    with pytest.raises(StoreValidationError, match="escaped"):
        download_store_dir(
            "https://api.github.com/repos/o/r/contents/aiap_store/demo_aiap",
            tmp_path.parent / "outside_aiap",
            allowed_root=tmp_path,
            overwrite=False,
            logger=logging.getLogger("test"),
        )


def test_local_package_copy_is_atomic_bounded_and_validated(tmp_path):
    source_root = tmp_path / "library"
    source = source_root / "demo_aiap"
    source.mkdir(parents=True)
    (source / "main.aisop.json").write_text(
        '[{"content":{"name":"demo"}}]',
        encoding="utf-8",
    )
    dest_root = tmp_path / "agent" / "aiap"
    dest = dest_root / "demo_aiap"

    count = copy_local_package_dir(
        source,
        dest,
        allowed_source_root=source_root,
        allowed_dest_root=dest_root,
    )

    assert count == 1
    assert (dest / "main.aisop.json").is_file()


@pytest.mark.parametrize("relative, payload", [
    (".env", b"synthetic_private_value"),
    ("..env.synthetic.tmp", b"synthetic_private_value"),
    ("python_tools/token.json", b"{}"),
    ("python_tools/.env.example", b"AIBP_EMAIL_PASSWORD=synthetic_private_value"),
    ("python_tools/config.json", b'{"installed":{"token_uri":"test","client_id":"test","client_secret":"synthetic_private_value"}}'),
    (".codex/auth.json", b"{}"),
])
def test_local_package_refuses_credentials_before_copy(tmp_path, relative, payload):
    source = tmp_path / "library" / "soulbot_aibp_bot_aiap"
    private = source / relative
    private.parent.mkdir(parents=True)
    private.write_bytes(payload)
    (source / "main.aisop.json").write_text('[{"content":{"name":"demo"}}]', encoding="utf-8")
    dest = tmp_path / "agent" / "aiap" / source.name
    with pytest.raises(StoreClientError, match="private credentials") as error:
        copy_local_package_dir(source, dest, allowed_source_root=source.parent, allowed_dest_root=dest.parent)
    assert not dest.parent.exists()
    assert private.read_bytes() == payload
    assert "synthetic_private_value" not in str(error.value)
    assert str(private) not in str(error.value)


@pytest.mark.parametrize("package, relative", [
    ("soulbot_aibp_bot_aiap", "data/aibp.db"),
    ("soulbot_yijing_divination_aiap", "_tmp_record_demo.json"),
    ("soulbot_stock_analyzer_aiap", "stock_reports/demo_2026-12-12.md"),
])
def test_private_package_state_stays_with_original_agent(tmp_path, package, relative):
    source = tmp_path / "library" / package
    private = source / relative
    private.parent.mkdir(parents=True)
    private.write_bytes(b"synthetic")
    (source / "main.aisop.json").write_text('[{"content":{"name":"demo"}}]', encoding="utf-8")
    dest = tmp_path / "agent" / "aiap" / package
    with pytest.raises(StoreClientError, match="private runtime state"):
        copy_local_package_dir(source, dest, allowed_source_root=source.parent, allowed_dest_root=dest.parent)
    assert not dest.parent.exists()
    assert private.read_bytes() == b"synthetic"


def test_local_package_rechecks_private_file_in_temporary_copy(tmp_path, monkeypatch):
    source = tmp_path / "library" / "soulbot_aibp_bot_aiap"
    (source / "python_tools").mkdir(parents=True)
    (source / "main.aisop.json").write_text('[{"content":{"name":"demo"}}]', encoding="utf-8")
    dest = tmp_path / "agent" / "aiap" / source.name
    original = store_client.shutil.copytree

    def copied_tree(source_path, target_path, *args, **kwargs):
        result = original(source_path, target_path, *args, **kwargs)
        if source_path == source:
            (target_path / "python_tools/token.json").write_bytes(b"{}")
        return result

    monkeypatch.setattr(store_client.shutil, "copytree", copied_tree)
    with pytest.raises(StoreClientError, match="private credentials"):
        copy_local_package_dir(source, dest, allowed_source_root=source.parent, allowed_dest_root=dest.parent)
    assert list(dest.parent.iterdir()) == []
    assert not (source / "python_tools/token.json").exists()


def test_local_package_keeps_public_examples_and_unrelated_token_schema(tmp_path):
    source = tmp_path / "library" / "demo_aiap"
    (source / "python_tools").mkdir(parents=True)
    (source / "main.aisop.json").write_text('[{"content":{"name":"demo"}}]', encoding="utf-8")
    (source / "python_tools/token.json").write_bytes(b'{"type":"string"}')
    (source / ".env.example").write_bytes(b"AIBP_EMAIL_PASSWORD=xxxx xxxx xxxx xxxx")
    dest = tmp_path / "agent" / "aiap" / source.name
    (source / "data").mkdir()
    (source / "data/lookup.json").write_bytes(b'{"schema": "public"}')
    assert copy_local_package_dir(source, dest, allowed_source_root=source.parent, allowed_dest_root=dest.parent) == 4
    for item in ("python_tools/token.json", ".env.example", "data/lookup.json"):
        assert (source / item).read_bytes() == (dest / item).read_bytes()


def test_local_package_copy_rejects_nonstandard_json_without_partial_dest(tmp_path):
    source_root = tmp_path / "library"
    source = source_root / "demo_aiap"
    source.mkdir(parents=True)
    (source / "main.aisop.json").write_text(
        '[{"content":{"score":NaN}}]',
        encoding="utf-8",
    )
    dest_root = tmp_path / "agent" / "aiap"
    dest = dest_root / "demo_aiap"

    with pytest.raises(StoreClientError, match="entry point.*invalid"):
        copy_local_package_dir(
            source,
            dest,
            allowed_source_root=source_root,
            allowed_dest_root=dest_root,
        )

    assert not dest.exists()


def test_local_package_copy_rejects_symlink_without_partial_destination(tmp_path):
    source_root = tmp_path / "library"
    source = source_root / "demo_aiap"
    source.mkdir(parents=True)
    (source / "main.aisop.json").write_text(
        '[{"content":{"name":"demo"}}]',
        encoding="utf-8",
    )
    outside = tmp_path / "outside.txt"
    outside.write_text("private", encoding="utf-8")
    try:
        (source / "linked.txt").symlink_to(outside)
    except OSError:
        pytest.skip("File symlinks are not available in this Windows environment")
    dest_root = tmp_path / "agent" / "aiap"
    dest = dest_root / "demo_aiap"

    with pytest.raises(StoreClientError, match="symbolic link"):
        copy_local_package_dir(
            source,
            dest,
            allowed_source_root=source_root,
            allowed_dest_root=dest_root,
        )

    assert not dest.exists()


def test_local_package_copy_revalidates_copied_tree(tmp_path, monkeypatch):
    source_root = tmp_path / "library"
    source = source_root / "demo_aiap"
    source.mkdir(parents=True)
    (source / "main.aisop.json").write_text(
        '[{"content":{"name":"demo"}}]',
        encoding="utf-8",
    )
    dest_root = tmp_path / "agent" / "aiap"
    dest = dest_root / "demo_aiap"
    real_copytree = store_client.shutil.copytree

    def tampered_copytree(source_path, destination_path, **kwargs):
        assert kwargs["symlinks"] is True
        result = real_copytree(source_path, destination_path, **kwargs)
        (destination_path / "late.bin").write_bytes(b"x" * 65)
        return result

    monkeypatch.setattr(store_client, "MAX_FILE_BYTES", 64)
    monkeypatch.setattr(store_client.shutil, "copytree", tampered_copytree)

    with pytest.raises(StoreClientError, match="file exceeded size limit"):
        copy_local_package_dir(
            source,
            dest,
            allowed_source_root=source_root,
            allowed_dest_root=dest_root,
        )

    assert not dest.exists()
    assert list(dest_root.glob(".demo_aiap.copy-*")) == []
