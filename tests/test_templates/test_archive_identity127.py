"""Historical proofs are copied as bytes; active template identity still renders."""
from __future__ import annotations

import hashlib
from pathlib import Path
import shutil

import pytest

from soulbot import templates


BASIC = Path(__file__).resolve().parents[2] / "src/soulbot/templates/basic"


@pytest.mark.parametrize("prefix", ["", "resources/engine/"])
@pytest.mark.parametrize("suffix", [".json", ".md", ".py"])
def test_history_archive_keeps_old_identity_crlf_and_digest(tmp_path, monkeypatch, prefix, suffix):
    root = tmp_path / "templates"
    source = root / "basic"
    shutil.copytree(BASIC, source, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    history = source / prefix / ".version_history/archive"
    history.mkdir(parents=True)
    snapshot = history / ("snapshot" + suffix)
    raw = b'{"agent":"template_agent","title":"Template Agent","historical":true}\r\n'
    snapshot.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest().encode("ascii") + b"\r\n"
    sidecar = history / "snapshot.sha256"
    sidecar.write_bytes(digest)
    monkeypatch.setattr(templates, "TEMPLATES_DIR", root)

    target = templates.scaffold_agent("HistoricalProof127", "basic", tmp_path / "agents")

    copied = target / snapshot.relative_to(source)
    assert copied.read_bytes() == raw
    assert (target / sidecar.relative_to(source)).read_bytes() == digest
    assert hashlib.sha256(copied.read_bytes()).hexdigest().encode("ascii") == digest.strip()
    assert snapshot.read_bytes() == raw and sidecar.read_bytes() == digest
    assert (target / ".env").is_file() and (target / "prompt.aisp.aisop.json").is_file()


def test_active_placeholders_and_similar_nonhistory_names_still_render(tmp_path, monkeypatch):
    root = tmp_path / "templates"
    source = root / "custom"
    source.mkdir(parents=True)
    (source / "agent.py").write_bytes(b'AGENT_ID = "template_agent"\r\n# Template Agent\r\n')
    ordinary = source / ".version_history_notes/archive/guide.md"
    ordinary.parent.mkdir(parents=True)
    ordinary.write_bytes(b"Template Agent: template_agent\r\n")
    monkeypatch.setattr(templates, "TEMPLATES_DIR", root)

    target = templates.scaffold_agent("Current_Agent", "custom", tmp_path / "agents")

    assert (target / "agent.py").read_bytes() == b'AGENT_ID = "Current_Agent"\r\n# Current Agent\r\n'
    assert (target / ordinary.relative_to(source)).read_bytes() == b"Current Agent: Current_Agent\r\n"
    assert ordinary.read_bytes() == b"Template Agent: template_agent\r\n"
