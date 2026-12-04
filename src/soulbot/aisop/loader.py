"""AisopLoader — discover and load canonical .aisop.json blueprint files."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from .._json import loads_strict
from ..privacy import public_exception_summary
from .schema import AisopBlueprint, ensure_aisop_identity

logger = logging.getLogger(__name__)

MAX_AISOP_FILE_BYTES = 2 * 1024 * 1024
MAX_AISOP_FILES = 1000
_BLUEPRINT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def _validate_blueprint_name(name: str) -> str:
    if not isinstance(name, str) or not _BLUEPRINT_NAME_RE.fullmatch(name) or ".." in name:
        raise ValueError(
            "Blueprint name must be 1-128 characters of [A-Za-z0-9_.-] "
            "without '..'"
        )
    return name


class AisopLoader:
    """Load and manage AISOP blueprint files.

    Usage::

        loader = AisopLoader("./aisop")
        blueprints = loader.load_all()
        bp = loader.load("customer_support")
    """

    def __init__(self, aisop_dir: str | Path) -> None:
        self._dir = Path(aisop_dir).resolve()
        self._blueprints: dict[str, AisopBlueprint] = {}

    @property
    def blueprints(self) -> dict[str, AisopBlueprint]:
        """Return loaded blueprints."""
        return dict(self._blueprints)

    def has(self, name: str) -> bool:
        """Check if a blueprint with *name* is loaded."""
        return name in self._blueprints

    def list_names(self) -> list[str]:
        """Return names of all loaded blueprints."""
        return list(self._blueprints.keys())

    def get(self, name: str) -> AisopBlueprint | None:
        """Return a loaded blueprint by name, or ``None``."""
        return self._blueprints.get(name)

    def load_all(self) -> dict[str, AisopBlueprint]:
        """Scan directory and load canonical ``*.aisop.json`` files.

        Returns:
            Mapping of blueprint name to loaded blueprint.
        """
        if not self._dir.is_dir():
            logger.warning("AISOP directory not found: %s", self._dir)
            return {}

        if next(self._dir.glob("*.aisip.json"), None) is not None:
            logger.warning("Retired AISIP files are not loaded; migrate to AISOP .aisop.json")
        paths = sorted(self._dir.glob("*.aisop.json"), key=lambda path: path.name.casefold())
        if len(paths) > MAX_AISOP_FILES:
            logger.warning(
                "AISOP directory contains more than %d blueprint files; extras ignored",
                MAX_AISOP_FILES,
            )
        for path in paths[:MAX_AISOP_FILES]:
            try:
                bp = self._load_file(path)
                if bp.name not in self._blueprints:
                    self._blueprints[bp.name] = bp
            except Exception as exc:
                logger.warning(
                    "Skipping AISOP file %s: %s",
                    path.name,
                    public_exception_summary(exc),
                )

        return dict(self._blueprints)

    def load(self, name: str) -> AisopBlueprint:
        """Load a single blueprint by name.

        Returns cached version if already loaded.

        Raises:
            FileNotFoundError: Blueprint file not found.
        """
        if name in self._blueprints:
            return self._blueprints[name]

        name = _validate_blueprint_name(name)

        path = self._dir / f"{name}.aisop.json"
        if not path.exists():
            raise FileNotFoundError(f"Blueprint not found: {name}.aisop.json; only AISOP is supported")

        bp = self._load_file(path)
        self._blueprints[bp.name] = bp
        return bp

    def reload_all(self) -> int:
        """Clear cache and reload all blueprints.

        Returns:
            Number of blueprints loaded.
        """
        self._blueprints.clear()
        self.load_all()
        return len(self._blueprints)

    def _load_file(self, path: Path) -> AisopBlueprint:
        """Load and parse a single .aisop.json file.

        Supports formats:
        - Flat dict: ``{name, workflow, functions, ...}`` (legacy)
        - AISOP V1.0.0: ``[{role: "system", ...}, {role: "user", content: {aisop: ...}}]``
        Mermaid strings and JSON flow objects both belong in ``aisop.main``.
        """
        if not path.name.endswith(".aisop.json"):
            raise ValueError("Blueprint path must end with .aisop.json; migrate retired formats first")
        if path.is_symlink():
            raise ValueError("Symbolic-link blueprint files are not allowed")
        try:
            path.resolve().relative_to(self._dir)
        except ValueError:
            raise ValueError("Blueprint path is outside the configured directory") from None
        if not path.is_file():
            raise FileNotFoundError(f"Blueprint file not found: {path.name}")
        if path.stat().st_size > MAX_AISOP_FILE_BYTES:
            raise ValueError(
                f"Blueprint file exceeds the {MAX_AISOP_FILE_BYTES}-byte limit"
            )
        data = loads_strict(path.read_text(encoding="utf-8-sig"))

        # Standard V1.0.0 format: list of role/content messages
        if isinstance(data, list):
            data = _v1_to_flat(data, path)
        if not isinstance(data, dict):
            raise ValueError("Blueprint root must be an object or message list")

        return AisopBlueprint(**data)


def _v1_to_flat(messages: list, path: Path) -> dict:
    """Convert AISOP V1.0.0 ``[{role, content}, ...]`` to a flat blueprint."""
    if len(messages) > 100:
        raise ValueError("Blueprint message list exceeds the 100-entry limit")
    system_content = {}
    user_content = {}
    seen_roles: set[str] = set()
    for msg in messages:
        if not isinstance(msg, dict):
            raise ValueError("Blueprint messages must be objects")
        role = msg.get("role", "")
        if role not in {"system", "user"}:
            raise ValueError("Blueprint message role must be 'system' or 'user'")
        if role in seen_roles:
            raise ValueError(f"Blueprint message role '{role}' must not be repeated")
        seen_roles.add(role)
        content = msg.get("content", {})
        if not isinstance(content, dict):
            raise ValueError(f"Blueprint {role} content must be an object")
        ensure_aisop_identity(content)
        if role == "system":
            system_content = content
        elif role == "user":
            user_content = content

    sc = system_content
    uc = user_content

    name = path.name.removesuffix(".aisop.json")

    # functions: V1.0.0 has step dicts + extension keys — preserve structure
    raw_funcs = uc.get("functions", {})
    if not isinstance(raw_funcs, dict):
        raise ValueError("Blueprint functions must be an object")
    functions = {}
    for key, val in raw_funcs.items():
        if isinstance(val, dict):
            functions[key] = val  # preserve dict for extension parsing
        else:
            functions[key] = str(val)

    # tools: V1.0.0 stores as string list; convert to AisopTool-compatible dicts
    raw_tools = sc.get("tools", [])
    if not isinstance(raw_tools, list):
        raise ValueError("Blueprint tools must be a list")
    tools = []
    for t in raw_tools:
        if isinstance(t, str):
            tools.append({"name": t})
        elif isinstance(t, dict):
            tools.append(t)
        else:
            raise ValueError("Blueprint tool entries must be strings or objects")

    # v14 optional fields
    capabilities = sc.get("capabilities", None)
    if capabilities and isinstance(capabilities, dict):
        capabilities = {
            "offered": capabilities.get("offered", []),
            "required": capabilities.get("required", []),
        }

    aisop = uc.get("aisop", {})
    if not isinstance(aisop, dict):
        raise ValueError("Blueprint 'aisop' flow must be an object")
    main = aisop.get("main", "")
    if isinstance(main, str):
        workflow = main
        flow = {}
    elif isinstance(main, dict):
        workflow = ""
        flow = main
    else:
        raise ValueError("Blueprint 'aisop.main' must be a string or object")

    return {
        "name": name,
        "version": sc.get("version", "1.0"),
        "description": sc.get("description", sc.get("summary", "")),
        "protocol": "aisop",
        "workflow": workflow,
        "flow": flow,
        "functions": functions,
        "tools": tools,
        "system_directive": sc.get("system_prompt", ""),
        "metadata": {
            "protocol": sc.get("protocol", ""),
            "id": sc.get("id", ""),
            "verified_on": sc.get("verified_on", []),
        },
        "registry_uri": sc.get("registry_uri", None),
        "capabilities": capabilities,
        "ui": sc.get("ui", None),
        "identity": sc.get("identity", None),
    }
