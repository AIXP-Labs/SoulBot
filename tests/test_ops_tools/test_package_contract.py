"""Exercise the actual CI archive checker with safe positive/negative packages."""

import io
import re
import tarfile
import zipfile
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
BASIC = "soulbot/templates/basic/"
WHEEL = "soulbot-1.0.0-py3-none-any.whl"
SDIST_ROOT = "soulbot-1.0.0/"
GENERATED_INDICES = {
    "aiap/aiap_list.json": b'{"packages": []}',
    "aisp/aisp_list.json": b'{"skills": []}',
}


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
        ("soulbot_execute_engine_aiap/history/a.json", WHEEL),
        ("aiap/aiap_list.json", BASIC + "aiap/aiap_list.json"),
        ("aisp/aisp_list.json", BASIC + "aisp/aisp_list.json"),
        ("missing-entry", ""),
        ("sdist-doc", None),
        ("sdist-source", SDIST_ROOT + "frontend/src/main.ts"),
        ("sdist-tests", SDIST_ROOT + "tests/test_example.py"),
        ("sdist-examples", SDIST_ROOT + "examples/README.md"),
        ("sdist-nested-doc", SDIST_ROOT + "frontend/nested/README.md"),
    ],
)
def test_release_checker_rejects_embedded_engines_private_state_and_missing_entry(
    tmp_path, monkeypatch, member, rejection
):
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    code = next(step["run"] for job in workflow["jobs"].values() for step in job.get("steps", []) if step.get("name") == "Inspect archive paths")
    members = {
        BASIC + "agent.py": b"from soulrun import run as _soulrun\nengine_backend='soulrun'\n",
    }
    if member == "missing-entry":
        members[BASIC + "agent.py"] = b"engine_backend='soulrun'\n"
    elif member and not member.startswith("sdist-"):
        members[BASIC + member] = GENERATED_INDICES.get(member, b"synthetic")
    dest = tmp_path / "dist"
    dest.mkdir()
    with zipfile.ZipFile(dest / WHEEL, "w") as wheel:
        for name, data in members.items():
            wheel.writestr(name, data)
    with tarfile.open(dest / "soulbot-1.0.0.tar.gz", "w:gz") as sdist:
        for name, data in members.items():
            info = tarfile.TarInfo(SDIST_ROOT + "src/" + name)
            info.size = len(data)
            sdist.addfile(info, io.BytesIO(data))
        extra = {
            "sdist-doc": "frontend/README.md",
            "sdist-source": "frontend/src/main.ts",
            "sdist-tests": "tests/test_example.py",
            "sdist-examples": "examples/README.md",
            "sdist-nested-doc": "frontend/nested/README.md",
        }.get(member)
        if extra:
            info = tarfile.TarInfo(SDIST_ROOT + extra)
            info.size = len(b"# Synthetic\n")
            sdist.addfile(info, io.BytesIO(b"# Synthetic\n"))
    monkeypatch.chdir(tmp_path)
    if rejection is not None:
        with pytest.raises(AssertionError, match=re.escape(rejection) if rejection else r"^$"):
            exec(compile(code, "ci-archive-check", "exec"), {})
    else:
        exec(compile(code, "ci-archive-check", "exec"), {})
