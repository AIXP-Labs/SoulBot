"""Standalone discovery helpers keep catalog I/O scoped and identities unambiguous."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
SOURCES = tuple(
    ROOT / owner / kind / f"{kind}_list.py"
    for owner in ("src/soulbot/templates/basic", "examples/simple/Soul_Agent")
    for kind in ("aiap", "aisp")
)


def load_scanner(source, tmp_path, monkeypatch):
    name = "scanner169_" + str(SOURCES.index(source))
    spec = importlib.util.spec_from_file_location(name, source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    home = tmp_path / source.parent.name
    home.mkdir()
    monkeypatch.setattr(module, "ROOT", home)
    return module, home, source.parent.name


@pytest.fixture(params=SOURCES, ids=lambda path: "/".join(path.parts[-4:]))
def scanner(request, tmp_path, monkeypatch):
    return load_scanner(request.param, tmp_path, monkeypatch)


@pytest.fixture(params=[path for path in SOURCES if path.parent.name == "aisp"],
                ids=lambda path: "/".join(path.parts[-4:]))
def aisp_scanner(request, tmp_path, monkeypatch):
    return load_scanner(request.param, tmp_path, monkeypatch)


def document(kind, identity=None):
    identity = identity if identity is not None else "demo_" + kind
    result = [{"role": "system", "content": {
        "id": identity, "name": "Synthetic demo", "version": "1.0.0",
        "summary": "A harmless descriptor", "loading_mode": "node"}},
        {"role": "user", "content": {}}]
    if kind == "aisp":
        result[1]["content"]["aisp_contract"] = {
            "profile": "aisp.skill.v1", "discovery": {"category": "test", "tags": ["synthetic"]},
            "invocation": {"when_to_use": ["synthetic metadata"]}}
    return result


def entry_name(kind):
    return "main.aisop.json" if kind == "aiap" else "aisp.aisop.json"


def install(home, kind, value=None):
    package = home / ("demo_" + kind)
    package.mkdir()
    path = package / entry_name(kind)
    path.write_text(json.dumps(document(kind) if value is None else value), encoding="utf-8")
    return path


def invoke(module, monkeypatch, *arguments):
    monkeypatch.setattr(sys, "argv", ["scanner169", *arguments])
    return module.main()


def directory_alias(link, target):
    if os.name == "nt":
        command = str(Path(os.environ["SYSTEMROOT"]) / "System32/cmd.exe")
        result = subprocess.run(
            [command, "/d", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True, check=False, timeout=15,
        )
        assert result.returncode == 0, "Unable to create the owned synthetic junction"
        assert link.lstat().st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
    else:
        link.symlink_to(target, target_is_directory=True)


def file_alias(link, target):
    try:
        link.symlink_to(target)
    except OSError as exc:
        if os.name == "nt" and getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows file symlink privilege unavailable; junction/hardlink controls still run")
        raise


def test_normal_catalog_keeps_read_only_json_check_and_argument_semantics(scanner, monkeypatch):
    module, home, kind = scanner
    install(home, kind)
    output = home / f"{kind}_list.json"
    assert invoke(module, monkeypatch) == 0 and not output.exists()
    assert invoke(module, monkeypatch, "--json") == 0
    if os.name != "nt":
        output.chmod(0o640)
        assert invoke(module, monkeypatch, "--json") == 0
        assert stat.S_IMODE(output.stat().st_mode) == 0o640
    raw = output.read_bytes()
    payload = json.loads(raw)
    field = "packages" if kind == "aiap" else "skills"
    assert len(payload[field]) == 1 and payload[field][0]["id"] == "demo_" + kind
    assert payload[field][0]["path"] == f"{kind}/demo_{kind}/{entry_name(kind)}"
    assert b"\r" not in raw
    assert invoke(module, monkeypatch, "--check") == 0 and output.read_bytes() == raw
    output.write_text("SYNTHETIC_STALE", encoding="utf-8")
    assert invoke(module, monkeypatch, "--check") == 1
    assert output.read_text(encoding="utf-8") == "SYNTHETIC_STALE"
    assert invoke(module, monkeypatch, "--unknown") == 2


@pytest.mark.parametrize("invalid", [
    '{"private_key":1,"pri\\u0076ate_key":2}', "NaN", "Infinity", "-Infinity", "1e400",
])
def test_invalid_entry_json_preserves_index(scanner, monkeypatch, capsys, invalid):
    module, home, kind = scanner
    entry = install(home, kind)
    document_text = entry.read_text(encoding="utf-8")
    assert invoke(module, monkeypatch, "--json") == 0
    output = home / f"{kind}_list.json"
    original = output.read_bytes()
    # A bad nested value outside the projected fields must still fail discovery.
    broken = document_text.replace('"summary":', f'"extra": [{invalid}], "summary":', 1)
    assert broken != document_text
    entry.write_text(broken, encoding="utf-8")
    for args in ((), ("--check",), ("--json",)):
        assert invoke(module, monkeypatch, *args) == 1
        assert output.read_bytes() == original
    captured = capsys.readouterr()
    assert "private_key" not in captured.err + captured.out


def test_generated_index_accepts_bom_and_ignores_missing_entries(scanner, monkeypatch):
    module, home, kind = scanner
    (home / ("empty_" + kind)).mkdir()
    entry = install(home, kind)
    entry.write_bytes(b"\xef\xbb\xbf" + entry.read_bytes())
    assert invoke(module, monkeypatch, "--json") == 0
    assert invoke(module, monkeypatch, "--check") == 0
    entry.write_bytes(b"")
    assert invoke(module, monkeypatch, "--check") == 1


def test_external_package_directory_alias_is_rejected_without_reading(scanner, tmp_path, monkeypatch, capsys):
    module, home, kind = scanner
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / entry_name(kind)).write_text(json.dumps(document(kind)), encoding="utf-8")
    directory_alias(home / ("demo_" + kind), outside)
    reads = []
    original = Path.open
    def observed(path, *args, **kwargs):
        if path.name == entry_name(kind):
            reads.append(path)
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", observed)
    assert invoke(module, monkeypatch, "--json") == 1
    assert reads == []
    assert not (home / f"{kind}_list.json").exists()
    assert "A harmless descriptor" not in capsys.readouterr().out


def test_external_entry_file_alias_is_rejected(scanner, tmp_path, monkeypatch):
    module, home, kind = scanner
    target = tmp_path / "outside_descriptor.json"
    target.write_text(json.dumps(document(kind)), encoding="utf-8")
    package = home / ("demo_" + kind)
    package.mkdir()
    file_alias(package / entry_name(kind), target)
    assert invoke(module, monkeypatch, "--json") == 1
    assert not (home / f"{kind}_list.json").exists()


@pytest.mark.parametrize("alias", ["symlink", "hardlink"])
def test_output_alias_never_overwrites_the_external_file(scanner, tmp_path, monkeypatch, alias):
    module, home, kind = scanner
    install(home, kind)
    target = tmp_path / "outside_index.json"
    original = b"SYNTHETIC_EXTERNAL_INDEX_CANARY\n"
    target.write_bytes(original)
    output = home / f"{kind}_list.json"
    if alias == "hardlink":
        os.link(target, output)
    else:
        file_alias(output, target)
    assert invoke(module, monkeypatch, "--json") == 1
    assert target.read_bytes() == original and output.read_bytes() == original
    assert not list(home.glob(".soulbot-index-*.tmp"))


def test_check_refuses_external_index_alias(scanner, tmp_path, monkeypatch):
    module, home, kind = scanner
    target = tmp_path / "outside_index.json"
    target.write_text(json.dumps({f"{kind}_list_version": "1.0", "packages" if kind == "aiap" else "skills": []}, indent=2) + "\n", encoding="utf-8")
    file_alias(home / f"{kind}_list.json", target)
    assert invoke(module, monkeypatch, "--check") == 1


@pytest.mark.parametrize("identity", ["other_aisp", {"not": "a string"}, ["not", "a string"], 1, True, ""])
def test_aisp_identity_must_match_directory_and_have_string_type(aisp_scanner, monkeypatch, identity):
    module, home, kind = aisp_scanner
    install(home, kind, document(kind, identity))
    output = home / "aisp_list.json"
    output.write_bytes(b"SYNTHETIC_EXISTING_INDEX")
    assert invoke(module, monkeypatch, "--json") == 1
    assert output.read_bytes() == b"SYNTHETIC_EXISTING_INDEX"


@pytest.mark.parametrize("field", ["discovery", "invocation"])
def test_aisp_nested_index_metadata_has_a_bounded_error_instead_of_crashing(aisp_scanner, monkeypatch, field):
    module, home, kind = aisp_scanner
    value = document(kind)
    value[1]["content"]["aisp_contract"][field] = []
    install(home, kind, value)
    assert invoke(module, monkeypatch, "--json") == 1
    assert not (home / "aisp_list.json").exists()
