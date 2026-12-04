"""Agent template scaffolding utilities.

Shared by both ``soulbot create`` CLI command and ``POST /agents/create`` API.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
from pathlib import Path

from ..naming import AGENT_NAME_RE as AGENT_NAME_RE
from ..naming import validate_agent_name

TEMPLATES_DIR = Path(__file__).parent

_SCAFFOLD_IGNORED_NAMES = frozenset(
    {
        ".env",
        ".env.example",
        ".soulrun_cache",
        ".soulbot_engine_sessions",
        ".execution_cache",
        ".evolution_snapshot",
        ".maintenance_evidence",
        ".pytest_cache",
        ".ruff_cache",
        "__pycache__",
    }
)
_VERSION_HISTORY_RUNTIME_DIRS = frozenset({".cache", ".pipeline_cache"})
_AIAP_INDEX = {"aiap_list_version": "1.0", "packages": []}
_AISP_INDEX = {"aisp_list_version": "1.0", "skills": []}

#: Agent name must start with a letter (a-z or A-Z), contain [a-zA-Z0-9_], max 56 chars.
#: Case is preserved as typed by the user.

_DEFAULT_ENV = Path(__file__).with_name("default.env.example").read_text(encoding="utf-8")


def list_templates() -> list[dict[str, str]]:
    """Return available templates as ``[{name, description}]``."""
    return [
        {"name": name, "description": _read_template_description(directory)}
        for name, directory in _template_sources().items()
    ]


def _source_kind(path: Path) -> str:
    """Classify copy material without following links, including junctions."""
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    ):
        raise ValueError("Invalid template source")
    if stat.S_ISDIR(info.st_mode):
        return "directory"
    if stat.S_ISREG(info.st_mode):
        return "file"  # Ordinary hard-linked package/cache files remain valid.
    raise ValueError("Invalid template source")


def _checked_scaffold_ignore(source: str, names: list[str]) -> set[str]:
    """Validate only material left after the established exclusion policy."""
    try:
        directory = Path(source)
        if _source_kind(directory) != "directory":
            raise ValueError("Invalid template source")
        ignored = _scaffold_ignore(source, names)
        for name in names:
            if name not in ignored:
                _source_kind(directory / name)
        return ignored
    except OSError:
        raise ValueError("Invalid template source") from None


def _validate_template_tree(directory: Path) -> None:
    names = [path.name for path in directory.iterdir()]
    ignored = _checked_scaffold_ignore(str(directory), names)
    for name in names:
        if name not in ignored:
            child = directory / name
            if _source_kind(child) == "directory":
                _validate_template_tree(child)


def _template_sources() -> dict[str, Path]:
    """One catalogue for listing and creation; only real direct child trees."""
    try:
        if _source_kind(TEMPLATES_DIR) != "directory":
            return {}
        root = TEMPLATES_DIR.resolve(strict=True)
        children = sorted(TEMPLATES_DIR.iterdir())
    except (OSError, ValueError):
        return {}
    result = {}
    for child in children:
        if child.name.startswith("_"):
            continue
        try:
            if _source_kind(child) != "directory" or child.resolve(strict=True).parent != root:
                continue
            _validate_template_tree(child)
            for entry in ("agent.py", "__init__.py"):
                try:
                    if _source_kind(child / entry) == "file":
                        result[child.name] = child
                        break
                except FileNotFoundError:
                    pass
        except (OSError, ValueError):
            continue
    return result


def _copy_template_file(source: str, destination: str) -> str:
    try:
        if _source_kind(Path(source)) != "file":
            raise ValueError("Invalid template source")
    except OSError:
        raise ValueError("Invalid template source") from None
    return shutil.copy2(source, destination)


def scaffold_agent(name: str, template: str, output_dir: Path) -> Path:
    """Create a new agent directory from *template*.

    Returns the created directory path.
    Raises ``ValueError`` for invalid name/template, ``FileExistsError`` if target exists.
    """
    validate_agent_name(name)

    template_dir = _template_sources().get(template) if isinstance(template, str) else None
    if template_dir is None:
        raise ValueError("Invalid template source")

    target = Path(output_dir) / name
    if target.exists():
        raise FileExistsError(f"'{target}' already exists")

    # A template contains distributable governance evidence, not the local run that
    # produced it. Keep history archives while excluding caches, snapshots, private
    # packages, and generated registry state from every new Agent.
    shutil.copytree(
        template_dir, target, ignore=_checked_scaffold_ignore,
        copy_function=_copy_template_file,
    )

    # Replace only real placeholders and preserve every unrelated byte. Rewriting
    # all JSON/Markdown/Python files normalizes line endings and invalidates the
    # Engine's raw-byte contract and history digests even when no token matched.
    replacements = (
        (b"template_agent", name.encode("ascii")),
        (b"Template Agent", name.replace("_", " ").title().encode("ascii")),
    )
    for f in target.rglob("*"):
        parts = f.relative_to(target).parts
        if any(parts[i:i + 2] == (".version_history", "archive") for i in range(len(parts) - 1)):
            # Archives are evidence of the original revision, including its raw
            # bytes and digest. Only the current Agent files are instantiated.
            continue
        if f.is_file() and f.suffix in (".py", ".json", ".md"):
            content = f.read_bytes()
            updated = content
            for old, new in replacements:
                updated = updated.replace(old, new)
            if updated != content:
                f.write_bytes(updated)

    # Generate machine-owned files after placeholder replacement so no source-tree
    # registry or local environment state can leak into a fresh Agent.
    generate_agent_registries(target)
    generate_agent_env(target)

    return target


def generate_agent_env(target: Path) -> None:
    """Initialize new ``.env`` and ``.env.example`` files in *target*.

    Refuse any existing file, directory or link before writing either path.
    Both new files contain the packaged public defaults with UTF-8/LF bytes;
    this helper is not a live-config migration or refresh operation.
    """
    paths = (target / ".env", target / ".env.example")
    for path in paths:
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"Configuration already exists: {path.name}")
    for path in paths:
        # Exclusive creation also refuses a file/link appearing after preflight.
        with path.open("x", encoding="utf-8", newline="\n") as handle:
            if path.name == ".env" and os.name != "nt":
                os.fchmod(handle.fileno(), 0o600)
            handle.write(_DEFAULT_ENV)


def generate_agent_registries(target: Path) -> None:
    """Write canonical empty AIAP/AISP discovery indexes into *target*."""
    indexes = (
        (target / "aiap" / "aiap_list.json", _AIAP_INDEX),
        (target / "aisp" / "aisp_list.json", _AISP_INDEX),
    )
    for path, payload in indexes:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )


def _scaffold_ignore(source: str, names: list[str]) -> set[str]:
    """Return runtime-only or instance-only entries excluded from scaffolds."""
    source_path = Path(source)
    ignored = {
        name
        for name in names
        if name in _SCAFFOLD_IGNORED_NAMES or name.endswith((".pyc", ".pyo"))
        or name.casefold() == ".env" or name.casefold().startswith(".env.")
    }

    if source_path.name == ".version_history":
        ignored.update(_VERSION_HISTORY_RUNTIME_DIRS.intersection(names))
    elif source_path.name == "aiap":
        ignored.add("aiap_list.json")
        ignored.update(name for name in names if name.endswith("_aiap"))
        ignored.add("stock_reports")
    elif source_path.name == "aisp":
        ignored.add("aisp_list.json")
        ignored.update(name for name in names if name.endswith("_aisp"))

    return ignored


def _read_template_description(template_dir: Path) -> str:
    """Extract a one-line description from the template's agent.py docstring."""
    agent_py = template_dir / "agent.py"
    if not agent_py.exists():
        return ""
    try:
        text = agent_py.read_text(encoding="utf-8")
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith('"""') or stripped.startswith("'''"):
                # Single-line docstring
                doc = stripped.strip("\"'").strip()
                if doc:
                    return doc
                # Multi-line: read next line
                continue
            if (
                stripped
                and not line.startswith("#")
                and not line.startswith("from")
                and not line.startswith("import")
            ):
                # First non-empty, non-import line after opening quote
                return stripped.strip("\"'").strip()
    except Exception:
        pass
    return ""
