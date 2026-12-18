"""Exercise the actual CI archive checker with safe positive/negative packages."""

import io
import re
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
BASIC = "soulbot/templates/basic/"
WHEEL = "soulbot-1.0.0-py3-none-any.whl"
SDIST_ROOT = "soulbot-1.0.0/"
STATIC = "soulbot/server/static/"
WEB_UI = {
    STATIC + "index.html": b"<html></html>",
    STATIC + "assets/main.js": b"active",
    STATIC + "assets/legacy.js": b"historical",
}
ENTRY = {BASIC + "agent.py": b"from soulrun import run as _soulrun\nengine_backend='soulrun'\n"}
GENERATED_INDICES = {
    "aiap/aiap_list.json": b'{"packages": []}',
    "aisp/aisp_list.json": b'{"skills": []}',
}


def _inspect(tmp_path, monkeypatch, wheel_members, sdist_members):
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    code = next(
        step["run"] for step in workflow["jobs"]["package"]["steps"]
        if step.get("name") == "Inspect archive paths"
    )
    for name, data in WEB_UI.items():
        source = tmp_path / "src" / name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(data)
    dest = tmp_path / "dist"
    dest.mkdir()
    with zipfile.ZipFile(dest / WHEEL, "w") as wheel:
        wheel.writestr("soulbot-1.0.0.dist-info/METADATA", b"synthetic")
        for name, data in wheel_members.items():
            wheel.writestr(name, data)
    with tarfile.open(dest / "soulbot-1.0.0.tar.gz", "w:gz") as sdist:
        for name, data in sdist_members.items():
            info = tarfile.TarInfo(SDIST_ROOT + name)
            info.size = len(data)
            sdist.addfile(info, io.BytesIO(data))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    exec(compile(code, "ci-archive-check", "exec"), {})


@pytest.mark.parametrize(
    ("member", "rejection"),
    [
        (None, None),
        (".env", BASIC + ".env"),
        ("settings.json.bak", BASIC + "settings.json.bak"),
        ("settings.json.backup", BASIC + "settings.json.backup"),
        ("settings.json.backup-178", BASIC + "settings.json.backup-178"),
        ("private.backup-178/public.json", BASIC + "private.backup-178/public.json"),
        (".soulrun_cache/1/index.json", BASIC + ".soulrun_cache/1/index.json"),
        ("soulrun_aiap/main.aisop.json", WHEEL),
        ("SOULRUN_AIAP/agent.py", WHEEL),
        ("AIAP/Owner_AIAP/data.json", BASIC + "aiap/owner_aiap/data.json"),
        ("aisp/Owner_AISP/entry.json", BASIC + "aisp/owner_aisp/entry.json"),
        ("AIAP/AIAP_LIST.JSON", BASIC + "aiap/aiap_list.json"),
        ("AISP/AISP_LIST.JSON", BASIC + "aisp/aisp_list.json"),
        (".PYTEST_CACHE/cache", BASIC + ".pytest_cache/cache"),
        ("soulbot_execute_engine_aiap/history/a.json", WHEEL),
        ("aiap/aiap_list.json", BASIC + "aiap/aiap_list.json"),
        ("aisp/aisp_list.json", BASIC + "aisp/aisp_list.json"),
        ("missing-entry", ""),
        ("sdist-doc", None),
        ("sdist-source", SDIST_ROOT + "frontend/src/main.ts"),
        ("sdist-tests", SDIST_ROOT + "tests/test_example.py"),
        ("sdist-case", SDIST_ROOT + "Tests/test_example.py"),
        ("sdist-examples", SDIST_ROOT + "examples/README.md"),
        ("sdist-nested-doc", SDIST_ROOT + "frontend/nested/README.md"),
    ],
)
def test_release_checker_rejects_embedded_engines_private_state_and_missing_entry(
    tmp_path, monkeypatch, member, rejection
):
    members = {**ENTRY, **WEB_UI}
    if member == "missing-entry":
        members[BASIC + "agent.py"] = b"engine_backend='soulrun'\n"
    elif member and not member.startswith("sdist-"):
        members[BASIC + member] = GENERATED_INDICES.get(member, b"synthetic")
    source = {"src/" + name: data for name, data in members.items()}
    extra = {
        "sdist-doc": "frontend/README.md",
        "sdist-source": "frontend/src/main.ts",
        "sdist-tests": "tests/test_example.py",
        "sdist-case": "Tests/test_example.py",
        "sdist-examples": "examples/README.md",
        "sdist-nested-doc": "frontend/nested/README.md",
    }.get(member)
    if extra:
        source[extra] = b"# Synthetic\n"
    if rejection is not None:
        with pytest.raises(AssertionError, match=re.escape(rejection) if rejection else r"^$"):
            _inspect(tmp_path, monkeypatch, members, source)
    else:
        _inspect(tmp_path, monkeypatch, members, source)


@pytest.mark.parametrize("target", ["wheel", "sdist", "both"])
@pytest.mark.parametrize("change", ["missing", "changed", "extra", "case", "alias"])
def test_archive_static_files_match_checkout(tmp_path, monkeypatch, target, change):
    clean = {**ENTRY, **WEB_UI}
    altered = clean.copy()
    if change == "missing":
        del altered[STATIC + "assets/legacy.js"]
    elif change == "changed":
        altered[STATIC + "assets/main.js"] = b"changed"
    elif change == "extra":
        altered[STATIC + "extra.js"] = b"extra"
    elif change == "case":
        altered[STATIC + "Index.html"] = altered.pop(STATIC + "index.html")
    else:
        altered["soulbot/Server/STATIC/extra.js"] = b"extra"
    wheel = clean if target == "sdist" else altered
    source = clean if target == "wheel" else altered
    with pytest.raises(AssertionError, match="static files differ from checkout"):
        _inspect(tmp_path, monkeypatch, wheel, {"src/" + name: data for name, data in source.items()})


@pytest.mark.parametrize("extra", ["tests/foo.py", "other-1.0.dist-info/METADATA", "Soulbot/foo.py"])
def test_wheel_top_level_is_limited_to_soulbot_and_its_metadata(tmp_path, monkeypatch, extra):
    clean = {**ENTRY, **WEB_UI}
    with pytest.raises(AssertionError, match=re.escape(extra)):
        _inspect(tmp_path, monkeypatch, {**clean, extra: b"x"},
                 {"src/" + name: data for name, data in clean.items()})
