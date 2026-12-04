"""Isolated public-program fixtures, never an installed Agent or its history.

The ``active`` fixture models a deployed copy of a reviewed public example.
It does not attest the contents of a user's production Agent installation.
Its Yijing variant retains the separately reviewed generic receipt contract;
the stock fixture continues to exercise the public store's distinct variant.
"""
from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
import shutil
import stat
import tempfile


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
_TEMP: tempfile.TemporaryDirectory | None = None
_READY: set[str] = set()


def _relative(value: str) -> Path:
    path = PurePosixPath(value)
    if (path.is_absolute() or not path.parts or ".." in path.parts
            or "\\" in value or any(":" in part for part in path.parts)):
        raise ValueError("PUBLIC_PROGRAM_RELATIVE_PATH_REQUIRED")
    return Path(*path.parts)


def _ordinary(path: Path) -> None:
    for parent in (path, *path.parents):
        info = parent.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("PUBLIC_PROGRAM_ALIAS_REJECTED")
    if not path.is_file():
        raise ValueError("PUBLIC_PROGRAM_REGULAR_FILE_REQUIRED")


def _copy(source: Path, target: Path) -> None:
    _ordinary(source)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)


def _active_root(kind: str) -> Path:
    global _TEMP
    if _TEMP is None:
        _TEMP = tempfile.TemporaryDirectory(prefix="soulbot-public-programs-")
    target = Path(_TEMP.name) / "active" / kind
    if kind not in _READY:
        catalog = FIXTURES / "public_program_sources154.json"
        _ordinary(catalog)
        names = json.loads(catalog.read_text(encoding="utf-8"))[kind]
        if not names or len(names) != len(set(names)):
            raise ValueError("PUBLIC_PROGRAM_SOURCE_CATALOG_INVALID")
        for name in names:
            relative = _relative(name)
            _copy(ROOT / f"examples/simple/{kind}_store" / relative, target / relative)
        if kind == "aiap":
            variant = FIXTURES / "yijing_active_program"
            # Nine declared generic variant resources; no directory traversal,
            # history, maintenance evidence or runtime state can enter a copy.
            for name in (
                "AIAP.md", "AIAP_cn.md", "CHANGELOG.md", "agent_card.json",
                "main.aisop.json", "mcp_tools/mcp_server.json", "quality_baseline.json",
                "tool_dirs/save_record.py", "main_hexagram_texts_v1.json",
            ):
                _copy(variant / name, target / "soulbot_yijing_divination_aiap" / name)
        _READY.add(kind)
    return target


def public_program_path(relative: str) -> Path:
    """Map legacy test fixture names to independent reviewed public sources."""
    for kind in ("aiap", "aisp"):
        prefix = f"examples/simple/Soul_Agent/{kind}"
        if relative == prefix:
            return _active_root(kind)
        if relative.startswith(prefix + "/"):
            suffix = _relative(relative.removeprefix(prefix + "/"))
            return _active_root(kind) / suffix
        if relative.startswith(f"examples/simple/{kind}_store/"):
            return ROOT / _relative(relative)
    raise ValueError("PUBLIC_PROGRAM_TEST_SOURCE_REQUIRED")
