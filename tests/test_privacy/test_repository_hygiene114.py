"""Synthetic Git, scaffold and real Hatch archive boundary regressions."""
from __future__ import annotations

import json
import shutil
import subprocess
import tarfile
import tomllib
import zipfile
from pathlib import Path

import pytest

from soulbot.templates import _scaffold_ignore

PROJECT = Path(__file__).resolve().parents[2]
CANARY = b"SYNTHETIC114_PRIVATE_SENTINEL"
SIDECARS = [f"session.{suffix}-{kind}" for suffix in ("sqlite", "sqlite3")
            for kind in ("wal", "shm", "journal")]
RUNTIME = [".soulrun_cache/root-metadata.json",
           ".codex/config.toml", ".codex/log/client.txt", ".gemini/oauth_creds.json",
           ".config/gh/hosts.yml", ".envrc", ".gitconfig", "id_ecdsa", "id_ecdsa_sk",
           "key.ppk", "diagnostics/quota_capture.json",
           "..env.fake.tmp", ".sample_aiap.backup-abc/data/entry.json",
           "client_secret_fixture.apps.googleusercontent.com.json",
           ".claude/projects/sample/turn.jsonl", ".codex/archived_sessions/turn.jsonl",
           "_spans.jsonl.1.gz", "_events.jsonl.1.gz",
           "soulbot_yijing_divination_aiap/_tmp_record_id.json",
           "soulbot_stock_analyzer_aiap/claim_ledger/claims.json",
           "soulbot_stock_analyzer_aiap/stock_reports/demo_2026-12-12.md",
           "aiap_store/stock_reports/demo_2025-01-01.md", "aiap/stock_reports/demo_2025-01-01.md",
           "aiap/.demo_aiap.copy-abc/private.txt", "web-acceptance-workspace.json",
           "soulbot_stock_analyzer_aiap/_tmp_export.md",
           "soulbot_stock_analyzer_aiap/_tmp_watchlist.json",
           "soulbot_chat_aiap/memory/episodic/demo.json",
           "soulbot_aibp_bot_aiap/data/notifications.json",
           "soulbot_cognitive_cycle_aiap/memory/schema.json",
           "soulbot_cognitive_cycle_aiap/memory/session_demo.json",
           "soulbot_cognitive_cycle_aiap/memory/schema_archive.json",
           "webapp_testing_aisp/outputs/network.har", "webapp_testing_aisp/outputs/trace.zip",
           "webapp_testing_aisp/outputs/screen.png", "webapp_testing_aisp/outputs/video/test.webm",
           "report.source-format-0123456789abcdef0123456789abcdef.json",
           ".soulbot_engine_sessions/opaque/owners/opaque.json",
           ".maintenance_evidence/run/reports/private.xml",
           "soulbot_yijing_divination_aiap/yijing_history/private.json",
           "soulbot_yijing_divination_aiap/yijing_history/._save_record/receipts/private.json",
           "soulbot_yijing_divination_aiap/yijing_memory/recent_episodes.json",
           "soulbot_yijing_divination_aiap/yijing_memory/recurring_topics.json"]
PUBLIC = [".env.example", ".env.sample", ".env.template", "auth.py",
          ".envrc.example", ".codex/config.example.toml", ".config/gh/hosts.example.yml",
          "id_ecdsa.py", "config/auth.json", "report.sql",
          "client_secret_schema.json", "other_aiap/_tmp_record_id.json",
          "soulbot_stock_analyzer_aiap/stock_reports/README.md",
          "soulbot_stock_analyzer_aiap/stock_reports/demo_YYYY-MM-DD.md",
          "other_aiap/claim_ledger/claims.json", "yijing_aisp/data/hexagrams.json",
          "soulbot_cognitive_cycle_aiap/memory/decay_config.json", "other_aiap/memory/session_demo.json",
          "webapp_testing_aisp/examples/trace.zip", "report.source-format-demo.json",
          "other_aisp/outputs/screen.png", "webapp_testing_aisp/examples/outputs/README.md",
          f"report.source-format-{'z' * 32}.json",
          "data/lookup.json", "server/static/assets/public.js", "public_config.json",
          "soulbot_yijing_divination_aiap/data/lookup.json"]


@pytest.fixture(scope="module")
def repository(tmp_path_factory):
    root = tmp_path_factory.mktemp("git")
    subprocess.run(["git", "init", "--quiet", str(root)], check=True,
                   capture_output=True)
    (root / ".gitignore").write_bytes((PROJECT / ".gitignore").read_bytes())
    (root / "frontend").mkdir()
    (root / "frontend/.gitignore").write_bytes((PROJECT / "frontend/.gitignore").read_bytes())
    return root


@pytest.mark.parametrize("relative,ignored", [
    *[("src/synthetic114/" + p, True) for p in SIDECARS + RUNTIME],
    ("src/synthetic114/.env.production", True),
    ("src/synthetic114/private.pem", True),
    ("src/synthetic114/_spans.jsonl", True),
    ("frontend/dist/assets/public.js", True),
    ("frontend/node_modules/package/index.js", True),
    *[("src/synthetic114/" + p, False) for p in PUBLIC],
])
def test_git_tracks_source_but_excludes_runtime(repository, relative, ignored):
    result = subprocess.run(
        ["git", "-C", str(repository), "check-ignore", "--no-index", "--quiet", relative],
        capture_output=True,
    )
    assert result.returncode in (0, 1)
    assert (result.returncode == 0) is ignored


def test_no_obsolete_per_agent_engine_exceptions():
    assert "soulbot_execute_engine_aiap" not in (PROJECT / ".gitattributes").read_text()
    assert "!src/soulbot/templates/basic/soulbot_execute_engine_aiap" not in (
        PROJECT / ".gitignore").read_text()


@pytest.mark.parametrize("runtime", [".soulrun_cache", ".soulbot_engine_sessions", ".maintenance_evidence"])
def test_scaffold_never_copies_instance_runtime(tmp_path, runtime):
    source = tmp_path / "source"
    (source / runtime).mkdir(parents=True)
    (source / runtime / "private.json").write_bytes(CANARY)
    (source / "data").mkdir()
    (source / "data/lookup.json").write_text('{"public": true}')
    (source / "agent.py").write_text('"""Public source."""\n')
    target = tmp_path / "target"
    shutil.copytree(source, target, ignore=_scaffold_ignore)
    assert not (target / runtime).exists()
    assert (target / "data/lookup.json").read_text() == '{"public": true}'
    assert (target / "agent.py").is_file()


@pytest.mark.parametrize("vcs_ignore_available", [False, True])
def test_real_archives_exclude_sidecars_and_instance_state(tmp_path, monkeypatch,
                                                          vcs_ignore_available):
    from hatchling.build import build_sdist, build_wheel

    project = tmp_path / "p"
    package = project / "src/synthetic114"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text('__version__ = "1.0.0"\n')
    for relative in SIDECARS + RUNTIME + PUBLIC:
        target = package / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(CANARY if relative in SIDECARS + RUNTIME else b"public placeholder")
    excludes = tomllib.loads((PROJECT / "pyproject.toml").read_text())["tool"]["hatch"]["build"]["exclude"]
    (project / "pyproject.toml").write_text(
        '[build-system]\nrequires=["hatchling"]\nbuild-backend="hatchling.build"\n'
        '[project]\nname="synthetic114"\nversion="1.0.0"\n'
        '[tool.hatch.build]\nexclude=' + json.dumps(excludes) + '\n'
        '[tool.hatch.build.targets.wheel]\npackages=["src/synthetic114"]\n'
        '[tool.hatch.build.targets.sdist]\ninclude=["/src"]\n')
    if vcs_ignore_available:
        (project / ".gitignore").write_bytes((PROJECT / ".gitignore").read_bytes())
    monkeypatch.chdir(project)
    dist = project / "dist"
    wheel = dist / build_wheel(str(dist))
    sdist = dist / build_sdist(str(dist))
    with zipfile.ZipFile(wheel) as archive:
        wheel_members = set(archive.namelist())
        assert all(CANARY not in archive.read(n) for n in wheel_members)
    with tarfile.open(sdist) as archive:
        sdist_members = set(archive.getnames())
        assert all(CANARY not in archive.extractfile(n).read()
                   for n in archive.getmembers() if n.isfile())
    for relative in SIDECARS + RUNTIME:
        assert "synthetic114/" + relative not in wheel_members
        assert "synthetic114-1.0.0/src/synthetic114/" + relative not in sdist_members
    for relative in PUBLIC:
        assert "synthetic114/" + relative in wheel_members
        assert "synthetic114-1.0.0/src/synthetic114/" + relative in sdist_members
