"""Exercise the release privacy checks with synthetic inputs."""

import io
import json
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


_PRIVATE_RELEASE_PATHS = [
    ("data/notes.json", "runtime_data"),
    ("memory/turn.json", "runtime_data"),
    ("examples/standalone/data/profile.json", "runtime_data"),
    ("examples/simple/Soul_Agent/aiap/aiap_list.json", "runtime_data"),
    ("examples/simple/Soul_Agent/aisp/aisp_list.json", "runtime_data"),
    ("sample/web-acceptance-workspace.json", "runtime_data"),
    ("src/soulbot/host_release.json", "runtime_data"),
    ("pipeline.html", "runtime_data"),
    ("normal.exit", "runtime_data"),
    ("agent/..env.synthetic.tmp", "runtime_data"),
    ("agent/.soulbot_schedules.json.bak", "runtime_data"),
    ("agent/aiap/.demo_aiap.backup-local/profile.json", "runtime_data"),
    ("agent/out.log.2.gz", "runtime_data"),
    ("agent/worker.pid", "runtime_data"),
    ("agent/_events.jsonl.1.gz", "runtime_data"),
    ("agent/_spans.jsonl.1.gz", "runtime_data"),
    ("agent/.codex/archived_sessions/turn.jsonl", "runtime_data"),
    ("agent/.claude/projects/demo/turn.jsonl", "private_filename"),
    ("agent/.claude/history.jsonl", "private_filename"),
    ("agent/client_secret_demo.apps.googleusercontent.com.json", "private_filename"),
    ("agent/soulbot_yijing_divination_aiap/_tmp_record_ID.json", "runtime_data"),
    ("agent/aiap/stock_reports/demo_2025-12-12.md", "runtime_data"),
    ("examples/simple/aiap_store/stock_reports/demo_2025-12-12.md", "runtime_data"),
    ("agent/soulbot_yijing_divination_aiap/yijing_history/receipt.json", "runtime_data"),
    ("agent/soulbot_yijing_divination_aiap/yijing_memory/state.json", "runtime_data"),
    ("agent/soulbot_aibp_bot_aiap/data/notes.txt", "runtime_data"),
    ("agent/soulbot_aivp_bot_aiap/data/notes.txt", "runtime_data"),
    ("agent/soulbot_chat_aiap/memory/working.json", "runtime_data"),
    ("agent/soulbot_chat_aiap/memory/profiles/notes.txt", "runtime_data"),
    ("agent/soulbot_chat_aiap/memory/episodic/notes.txt", "runtime_data"),
    ("agent/soulbot_cognitive_cycle_aiap/memory/context_manager.json", "runtime_data"),
    ("agent/soulbot_memory_aiap/filebased_memory/data/memory/day.md", "runtime_data"),
    ("agent/.pipeline_cache/log.json", "runtime_data"),
    ("agent/.evolution_snapshot/version/notes.txt", "runtime_data"),
    ("agent/.version_history/version/notes.txt", "runtime_data"),
    ("frontend/src/utils/__fixtures__/prod_cancel_turn_64aa5c5e.txt", "runtime_data"),
    ("frontend/src/utils/__fixtures__/prod_gate_turn_tail_64aa5c5e.txt", "runtime_data"),
    ("examples/simple/Soul_Agent/data/export.json", "runtime_data"),
    ("local/.codex/sessions/2026/11/session.jsonl", "runtime_data"),
    ("local/.codex/history.jsonl", "private_filename"),
    ("local/.codex/auth.json", "private_filename"),
    ("local/.codex/config.toml", "private_filename"),
    ("local/.codex/log/client.txt", "runtime_data"),
    ("local/.gemini/oauth_creds.json", "private_filename"),
    ("local/.config/gh/hosts.yml", "private_filename"),
    (".envrc", "private_filename"),
    ("work/.gitconfig", "private_filename"),
    ("config/auth.json", "private_filename"),
    ("work/id_ecdsa", "private_key_filename"),
    ("work/id_ecdsa_sk", "private_key_filename"),
    ("work/secret.ppk", "private_key_filename"),
    ("tools/diagnostics/quota_capture.json", "runtime_data"),
    ("local/quota-capture.json", "runtime_data"),
    ("local/quota_payload_capture.json", "runtime_data"),
    ("examples/simple/Soul_Agent/aiap/private_aiap/main.aisop.json", "runtime_data"),
    ("examples/simple/Soul_Agent/aiap/private_aiap/data/notes.json", "runtime_data"),
    ("examples/simple/Soul_Agent/aisp/private_aisp/aisp.aisop.json", "runtime_data"),
    ("examples/simple/Soul_Agent/host_operations/operation/main.aisop.json", "runtime_data"),
    ("local/.claude.json", "private_filename"),
    ("local/.claude/settings.local.json", "private_filename"),
    ("local/.credentials.json", "private_filename"),
    ("local/.ssh/config", "private_filename"),
    ("local/.aws/config", "private_filename"),
    ("local/.azure/profile", "private_filename"),
    ("local/.config/gcloud/configurations/local", "private_filename"),
    ("package/.execution_cache/result.json", "runtime_data"),
    ("package/.soulrun_cache/nested/result.json", "runtime_data"),
    ("package/.soulbot_engine_sessions/session.json", "runtime_data"),
    ("package/.maintenance_evidence/session.json", "runtime_data"),
    ("local/aiap/soulbot_aibp_bot_aiap/python_tools/token.json", "private_filename"),
]
_STOCK_ROOT = "local/aiap/soulbot_stock_analyzer_aiap"
_PRIVATE_RELEASE_PATHS.extend(
    (f"{_STOCK_ROOT}/{suffix}", "runtime_data") for suffix in (
        "watchlist.json", "stock_history/day.json", "calibration_history/summary.json",
        "stock_alerts/watch.json", "feature_history/state.json",
        "calibration_evidence/result.json", "calibration_evidence/result.json.gz",
        "_tmp_watchlist.json", "_tmp_stock_export_demo.md", "claim_ledger/demo.json",
        "stock_reports/demo_2026-12-12.md",
    )
)
_PRIVATE_RELEASE_PATHS.extend(
    (f"local/soulbot_cognitive_cycle_aiap/memory/{filename}", "runtime_data") for filename in (
        "session_demo.json", "adversarial_escalation_log.json", "cognitive_load_thresholds.json",
        "compliance_history.json", "compliance_remediation_log.json", "consolidation_priority_model.json",
        "dashboard_state.json", "emotion_regulation_history.json", "memory_audit_log.json",
        "metacognition_adjustments.json", "metacognitive_state_history.json", "msv_history.json",
        "parameter_audit_log.json", "prediction_error_history.json", "reasoning_history.json",
        "schema_archive.json", "schema_cold.json", "self_model.json", "strategy_effects.json",
        "strategy_rewards.json",
    )
)
_PRIVATE_RELEASE_PATHS.extend([
    ("local/webapp_testing_aisp/outputs/network.har", "runtime_data"),
    ("local/webapp_testing_aisp/outputs/trace.zip", "runtime_data"),
    ("local/webapp_testing_aisp/outputs/screen.png", "runtime_data"),
    ("local/webapp_testing_aisp/outputs/video/test.webm", "runtime_data"),
    ("local/demo.source-format-0123456789abcdef0123456789abcdef.json", "runtime_data"),
])
_PUBLIC_RELEASE_PATHS = [
    "docs/example.exit",
    "docs/examples/standalone/data/schema.json",
    "local/other_aiap/_tmp_record_ID.json",
    "local/other_aiap/claim_ledger/example.json",
    "local/other_aiap/stock_reports/demo_2026-12-12.md",
    "local/other_aiap/memory/working.json",
    "local/other_aiap/memory/context_manager.json",
    "local/other_aiap/client_secret_schema.json",
    "local/yijing_aisp/data/hexagrams.json",
    f"{_STOCK_ROOT}/stock_reports/README.md",
    f"{_STOCK_ROOT}/stock_reports/demo_YYYY-MM-DD.md",
    f"{_STOCK_ROOT}/claim_ledger/README.md",
    "frontend/src/utils/__fixtures__/prod_other.txt",
    "docs/prod_cancel_turn_64aa5c5e.txt",
    "docs/frontend/src/utils/__fixtures__/prod_cancel_turn_64aa5c5e.txt",
    "docs/examples/simple/Soul_Agent/data/example.json",
    "examples/simple/Soul_Agent/aiap/demo_aiap/data/schema.json",
    "local/other_aiap/python_tools/token.json",
    "local/.codex/README.md",
    "local/.codex/config.example.toml",
    "local/.gemini/README.md",
    "local/.config/gh/hosts.example.yml",
    ".envrc.example",
    "work/id_ecdsa.py",
    "docs/config/auth.json",
    "src/d/report.sql",
    "examples/simple/Soul_Agent/aiap/aiap_list.py",
    "examples/simple/Soul_Agent/aisp/_shared/README.md",
    "examples/simple/aiap_store/demo_aiap/main.aisop.json",
    "examples/simple/aisp_store/demo_aisp/aisp.aisop.json",
    "docs/examples/simple/Soul_Agent/host_operations/guide.md",
    "examples/custom/Soul_Agent/aiap/demo_aiap/main.aisop.json",
    "local/.env.sample",
    "local/.env.template",
    "local/other_aiap/stock_history/reference.json",
    f"{_STOCK_ROOT}/data/schema.json",
    f"{_STOCK_ROOT}/calibration_evidence/README.md",
    f"{_STOCK_ROOT}/calibration_evidence/sample.tar.gz",
    "local/soulbot_cognitive_cycle_aiap/memory/decay_config.json",
    "local/soulbot_cognitive_cycle_aiap/memory/cosais_control_map.json",
    "local/other_aiap/memory/session_demo.json", "local/webapp_testing_aisp/examples/trace.zip",
    "local/examples/network.har", "local/report.source-format-demo.json",
    "local/other_aisp/outputs/screen.png", "local/webapp_testing_aisp/examples/outputs/README.md",
    f"local/report.source-format-{'z' * 32}.json",
]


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
    # Local replacement refs must not hide the original contents of a frozen tree.
    original = _git(tmp_path, "rev-parse", f"{tree}:visible.txt").decode().strip()
    neutral = _git(tmp_path, "hash-object", "-w", "visible.txt").decode().strip()
    _git(tmp_path, "replace", original, neutral)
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
    ]
    private_paths.extend(path for path, _ in _PRIVATE_RELEASE_PATHS)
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
    public_paths.extend(_PUBLIC_RELEASE_PATHS)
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
        ("soulbot/host_release.json", "runtime_data"),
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


@pytest.mark.parametrize("path, category", _PRIVATE_RELEASE_PATHS + [(path, None) for path in _PUBLIC_RELEASE_PATHS])
def test_private_paths_are_classified_with_or_without_sdist_root(path, category):
    assert private_path_category(PurePosixPath(path)) == category
    assert private_path_category(PurePosixPath("soulbot-1.0.1", path)) == category


@pytest.mark.parametrize("diagnostic, category", [
    _PRIVATE_RELEASE_PATHS[0],
    ("examples/simple/Soul_Agent/aiap/sample_aiap/main.aisop.json", "runtime_data"),
    (".codex/config.toml", "private_filename"),
    ("local/soulbot_cognitive_cycle_aiap/memory/session_demo.json", "runtime_data"),
    ("local/webapp_testing_aisp/outputs/network.har", "runtime_data"),
    ("local/demo.source-format-0123456789abcdef0123456789abcdef.json", "runtime_data"),
])
def test_ignored_diagnostics_are_blocked_if_force_added_to_git(tmp_path, capsys, diagnostic, category):
    _git(tmp_path, "init", "-q")
    gitignore = (Path(__file__).resolve().parents[2] / ".gitignore").read_bytes()
    (tmp_path / ".gitignore").write_bytes(gitignore)
    file = tmp_path / diagnostic
    file.parent.mkdir(parents=True)
    file.write_text("synthetic unmarked diagnostic", encoding="utf-8")
    _git(tmp_path, "check-ignore", "--", diagnostic)
    _git(tmp_path, "add", "-f", "--", diagnostic)
    tree = _git(tmp_path, "write-tree").decode().strip()

    assert main(["--repo", str(tmp_path), "--tree", tree]) == 1
    out = capsys.readouterr().out
    assert f'"{diagnostic}" ({category})' in out
    assert "synthetic unmarked diagnostic" not in out


@pytest.mark.parametrize("sdist", [False, True], ids=["wheel", "sdist"])
def test_release_archive_diagnostics_are_detected_without_reading_originals(tmp_path, sdist):
    diagnostic = _PRIVATE_RELEASE_PATHS[1][0]
    public = _PUBLIC_RELEASE_PATHS[4]
    payload = b"synthetic documentation fixture"
    if sdist:
        archive = tmp_path / "soulbot-1.0.1.tar.gz"
        with tarfile.open(archive, "w:gz") as handle:
            for name in (diagnostic, public):
                entry = tarfile.TarInfo(f"soulbot-1.0.1/{name}")
                entry.size = len(payload)
                handle.addfile(entry, io.BytesIO(payload))
    else:
        archive = tmp_path / "soulbot-1.0.1-py3-none-any.whl"
        with zipfile.ZipFile(archive, "w") as handle:
            for name in (diagnostic, public):
                handle.writestr(name, payload)

    assert [private_path_category(path) for path, _ in archive_files(archive)] == ["runtime_data", None]


def test_env_templates_reject_live_values_and_preserve_placeholders():
    payload = (
        b'SOULBOT_API_KEY="artificialOpaqueKeyWithNoStandardPrefix" # comment\n'
        b'TELEGRAM_BOT_TOKEN=\n'
        b'AIBP_EMAIL_PASSWORD="xxxx xxxx xxxx xxxx" # example\n'
        b'# SOULBOT_API_KEY=inactive_example\n'
        b'export TELEGRAM_BOT_TOKEN=artificialValueWithoutKnownShape\n'
        b'AIBP_EMAIL_PASSWORD=#literalUnquotedValue\n'
        b"'soulbot_api_key'=artificialValueInQuotedKey\n"
    )
    expected = [("env_template_credential", line) for line in (1, 5, 6, 7)]
    assert list(scan_payload("src/soulbot/templates/default.env.example", payload)) == expected
    assert list(scan_payload("soulbot/templates/default.env.example", payload, in_archive=True)) == expected
    assert not list(scan_payload("tests/ordinary.txt", payload))


def test_google_oauth_user_credentials_are_found_under_renamed_json():
    payload = json.dumps({
        "refresh_token": "synthetic refresh value",
        "client_secret": "synthetic secret",
        "client_id": "example client",
        "token_uri": "https://oauth2.googleapis.com/token",
    }).encode()
    assert list(scan_payload("copy/config.json", payload, in_archive=True)) == [("oauth_user_credentials", 1)]
    assert not list(scan_payload("copy/schema.json", b'{"properties": {"refresh_token": {}, "client_secret": {}}}'))


@pytest.mark.parametrize("section", ["installed", "web"])
@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_renamed_oauth_client_files_and_schemas(section, encoding):
    config = {"client_id": "fake", "client_secret": "synthetic", "token_uri": "https://example.invalid"}
    payload = json.dumps({section: config}).encode(encoding)
    for archived in (False, True):
        assert list(scan_payload("settings.json", payload, in_archive=archived)) == [
            ("oauth_client_credentials", 1)
        ]
    config["client_secret"] = " "
    assert not list(scan_payload("settings.json", json.dumps({section: config}).encode(encoding)))
    assert not list(scan_payload("schema.json", b'{"web": {"client_secret": {"type": "string"}}}'))


@pytest.mark.parametrize("provider", ["ANTHROPIC", "GEMINI", "GOOGLE", "OPENAI", "OPENCODE", "CODEX"])
def test_provider_values_in_public_templates(provider):
    name = f"{provider}_API_KEY"
    contents = f"# {name}=not_active\n{name}=\n{name}=your-api-key-here\n{name}=opaqueSyntheticValue"
    for encoding in ("utf-8", "utf-16"):
        assert list(scan_payload(".env.example", contents.encode(encoding))) == [
            ("env_template_credential", 4)
        ]


def test_home_paths_are_private_in_distributions_but_examples_in_tests_are_allowed():
    for root in (b"/home/", b"/Users/"):
        payload = root + b"example/agent.json"
        assert list(scan_payload("settings.txt", payload, in_archive=True)) == [("local_home", 1)]
        assert not list(scan_payload("tests/example.py", payload))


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
