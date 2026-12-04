"""Tests for the read-only repository size report and gate."""

from __future__ import annotations

import subprocess

from tools.repo_size_report import build_report, check_report, classify_path


def _git(root, *args):
    return subprocess.run(
        ["git", *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )


def test_classification_distinguishes_owned_size_categories():
    assert classify_path("src/soulbot/agents/base_agent.py", tracked=True) == ("tracked_source")
    assert classify_path("src/soulbot/server/static/assets/app.js", tracked=True) == (
        "generated_mirror"
    )
    assert classify_path("examples/simple/data/_spans.jsonl", tracked=False) == ("runtime_data")
    assert classify_path("frontend/node_modules/pkg/index.js", tracked=False) == ("build_cache")
    assert classify_path(".ci-audit/Lib/site-packages/audit.py", tracked=False) == (
        "build_cache"
    )
    assert classify_path("pkg/.evolution_snapshot/state.json", tracked=False) == ("snapshot")
    assert classify_path(".claude/settings.local.json", tracked=False) == ("local_config")
    assert classify_path(".git/objects/aa/blob", tracked=False) == ("git_metadata")
    assert classify_path("pkg/main.aisop.json.v1.bak", tracked=False) == ("manual_backup")
    assert classify_path(
        "examples/simple/Soul_Agent/aiap/pkg/main.aisop.json.bak",
        tracked=False,
    ) == ("manual_backup")


def test_report_uses_git_tree_for_exact_base_growth(tmp_path):
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "test@example.invalid")
    _git(tmp_path, "config", "user.name", "SoulBot Test")
    (tmp_path / "base.txt").write_bytes(b"base")
    _git(tmp_path, "add", "base.txt")
    _git(tmp_path, "commit", "-m", "base")
    base = _git(tmp_path, "rev-parse", "HEAD").stdout.strip()
    (tmp_path / "added.bin").write_bytes(b"x" * 25)
    _git(tmp_path, "add", "added.bin")

    report = build_report(
        tmp_path,
        include_worktree=False,
        base_ref=base,
    )

    assert report.tracked_bytes == 29
    assert report.base_tracked_bytes == 4
    assert report.tracked_growth_bytes == 25
    assert check_report(
        report,
        max_tracked_bytes=100,
        max_file_bytes=20,
        max_growth_bytes=20,
    ) == [
        "tracked file added.bin is 25 bytes; limit 20",
        f"tracked growth 25 exceeds 20 bytes relative to {base}",
    ]


def test_worktree_report_includes_ignored_build_cache(tmp_path):
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "test@example.invalid")
    _git(tmp_path, "config", "user.name", "SoulBot Test")
    (tmp_path / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
    (tmp_path / "source.py").write_text("pass\n", encoding="utf-8")
    _git(tmp_path, "add", ".gitignore", "source.py")
    _git(tmp_path, "commit", "-m", "base")
    cache = tmp_path / "frontend" / "node_modules" / "pkg"
    cache.mkdir(parents=True)
    (cache / "index.js").write_bytes(b"x" * 50)

    report = build_report(tmp_path, include_worktree=True)

    assert report.categories["build_cache"]["bytes"] >= 50
