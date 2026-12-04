"""Exercise the release privacy checks with synthetic inputs."""

import io
from pathlib import Path, PurePosixPath
import stat
import subprocess
import tarfile
import zipfile

import pytest

from tools.check_release_privacy import (
    ReleasePrivacyError,
    archive_files,
    display_path,
    main,
    private_path_category,
    scan_payload,
)


def _git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], stderr=subprocess.PIPE)


def test_frozen_tree_scan_reports_path_and_category_without_values(tmp_path, capsys):
    _git(tmp_path, "init", "-q")
    token = "github_pat_" + "A" * 40
    tracked = tmp_path / "visible.txt"
    tracked.write_text(f"synthetic\n{token}\n", encoding="utf-8")
    (tmp_path / ".env.example").write_text("MY_KEY=\n", encoding="utf-8")
    (tmp_path / ".pypirc").write_text("[pypi]\n", encoding="utf-8")
    _git(tmp_path, "add", "--", "visible.txt", ".env.example", ".pypirc")
    tree = _git(tmp_path, "write-tree").decode().strip()
    tracked.write_text("uncommitted replacement", encoding="utf-8")
    (tmp_path / "local.txt").write_text(token, encoding="utf-8")

    assert main(["--repo", str(tmp_path), "--tree", tree]) == 1
    output = capsys.readouterr().out
    assert '"visible.txt":2 (github_token)' in output
    assert '".pypirc" (private_filename)' in output
    assert "local.txt" not in output and token not in output
    assert "3 Git blobs, 2 finding(s)" in output
    assert main(["--repo", str(tmp_path), "--tree", "0" * len(tree)]) == 2


def test_existing_synthetic_fixture_exception_is_path_specific():
    fixture_path = "tests/test_models/test_acp_settings_snapshot.py"
    data = (Path(__file__).resolve().parents[2] / fixture_path).read_bytes()
    assert not list(scan_payload(fixture_path, data))
    assert len(list(scan_payload("other.py", data))) == 2
    assert len(list(scan_payload(fixture_path, data, in_archive=True))) == 2


@pytest.mark.parametrize(
    "name, file_type",
    [
        ("package//file", stat.S_IFREG),
        ("package/./file", stat.S_IFREG),
        ("package/../file", stat.S_IFREG),
        ("package/file:stream", stat.S_IFREG),
        ("package/file", stat.S_IFLNK),
    ],
)
def test_wheel_rejects_unsafe_paths_and_types(tmp_path, name, file_type):
    archive = tmp_path / "example.whl"
    with zipfile.ZipFile(archive, "w") as wheel:
        member = zipfile.ZipInfo(name)
        member.create_system = 3
        member.external_attr = file_type << 16
        wheel.writestr(member, b"synthetic")
    with pytest.raises(ReleasePrivacyError):
        list(archive_files(archive))


@pytest.mark.parametrize("duplicate", [False, True])
def test_sdist_rejects_links_and_case_insensitive_duplicates(tmp_path, duplicate):
    archive = tmp_path / "example.tar.gz"
    with tarfile.open(archive, "w:gz") as sdist:
        first = tarfile.TarInfo("package/source.py")
        first.size = 1
        sdist.addfile(first, io.BytesIO(b"x"))
        if duplicate:
            second = tarfile.TarInfo("package/SOURCE.py")
        else:
            second = tarfile.TarInfo("package/other.py")
            second.type = tarfile.LNKTYPE
            second.linkname = first.name
        sdist.addfile(second)
    with pytest.raises(ReleasePrivacyError, match="Duplicate|Non-regular"):
        list(archive_files(archive))


def test_private_path_ignores_preserve_ordinary_package_data(tmp_path):
    _git(tmp_path, "init", "-q")
    gitignore = (Path(__file__).resolve().parents[2] / ".gitignore").read_bytes()
    (tmp_path / ".gitignore").write_bytes(gitignore)
    private_paths = [
        ".pypirc",
        "package/.npmrc",
        ".git-credentials",
        "dev-agents/data/.soulbot_runtime/lease.json",
        "examples/simple/aiap_store_repos.json",
        "dev-agents/data/quota_payload_capture.json",
        "dev-agents/data/quota_capture.json",
        "dev-agents/data/quota-capture.json",
        "dev-agents/.soulbot-store-stage-example/notes.md",
        "dev-agents/owner/aiap/.demo_aiap.copy-example/data/notes.json",
        "dev-agents/aiap_store/.demo_aiap.download-example/data/notes.json",
        "dev-agents/owner/aisp/.demo_aisp.copy-example/notes.md",
        "dev-agents/aisp_store/.demo_aisp.download-example/notes.md",
        "pipeline.html",
    ]
    assert _git(tmp_path, "check-ignore", "--", *private_paths).decode().splitlines() == private_paths
    public_paths = [
        "program/data/taxonomy.json",
        "program/.env.example",
        "program/uv.lock",
        "frontend/package-lock.json",
        "docs/pipeline.html",
        "dev-agents/aiap_store/demo_aiap/data/taxonomy.json",
        "docs/.demo_aisp.copy-example/example.md",
        "dev-agents/aisp_store/.other.download-example/example.md",
    ]
    public = subprocess.run(
        ["git", "-C", str(tmp_path), "check-ignore", "--", *public_paths],
        capture_output=True,
    )
    assert public.returncode == 1 and not public.stdout


@pytest.mark.parametrize(
    "filename, category",
    [
        ("dev-agents/data/session.sqlite3-wal", "runtime_data"),
        ("dev-agents/data/_events-20261204.jsonl.zst", "runtime_data"),
        ("misc/quota_payload_capture.json", "runtime_data"),
        ("dev-agents/.soulbot-store-stage-example/notes.md", "runtime_data"),
        ("dev-agents/owner/aiap/.demo_aiap.copy-example/data/notes.json", "runtime_data"),
        ("dev-agents/aiap_store/.demo_aiap.download-example/data/notes.json", "runtime_data"),
        ("dev-agents/owner/aisp/.demo_aisp.copy-example/notes.md", "runtime_data"),
        ("dev-agents/aisp_store/.demo_aisp.download-example/notes.md", "runtime_data"),
        ("pipeline.html", "runtime_data"),
        ("docs/pipeline.html", None),
        ("docs/.demo_aisp.copy-example/example.md", None),
        ("dev-agents/aisp_store/.other.download-example/example.md", None),
        ("logs/_acp_stream_trace.jsonl", "runtime_data"),
        ("tree/id_ed25519-deploy", "private_key_filename"),
        ("tree/identity.pfx", "private_key_filename"),
        ("program/data/taxonomy.json", None),
        ("package/normal-migration.sql", None),
    ],
)
def test_known_runtime_and_key_paths_are_classified(filename, category):
    assert private_path_category(PurePosixPath(filename)) == category


def test_database_content_and_credential_urls_are_found_without_known_names():
    opaque_database = b"SQLite format 3\0" + b"synthetic"
    sql_export = b"PRAGMA foreign_keys=OFF;\r\nBEGIN TRANSACTION;\r\n"
    credential = b"postgresql://user:" + b"synthetic-password@db.example/db"
    assert list(scan_payload("ordinary.blob", opaque_database)) == [("sqlite_data", 1)]
    assert list(scan_payload("ordinary.sql", sql_export)) == [("sqlite_data", 1)]
    assert not list(scan_payload("schema.sql", b"CREATE TABLE sample (id INTEGER);"))
    assert list(scan_payload("sample.conf", b"data\n" + credential)) == [("credential_url", 2)]
    assert "synthetic-password" not in display_path(credential.decode())


def test_archive_path_diagnostic_hides_local_account_name(tmp_path):
    archive = tmp_path / "example.whl"
    with zipfile.ZipFile(archive, "w") as wheel:
        wheel.writestr("C:/Users/Sample Account/private.txt", b"synthetic")
    with pytest.raises(ReleasePrivacyError) as got:
        list(archive_files(archive))
    assert "<redacted>" in str(got.value)
    assert "Sample Account" not in str(got.value)
