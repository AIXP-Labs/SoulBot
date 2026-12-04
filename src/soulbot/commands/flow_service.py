"""FlowService — SOULBOT_CMD service for on-demand AISOP function loading."""

import logging
from pathlib import Path

from .._json import loads_strict
from ..aisop.schema import ensure_aisop_identity
from ..privacy import public_exception_summary

logger = logging.getLogger(__name__)

MAX_FLOW_PATH_CHARS = 4096
MAX_FLOW_REFS = 100
MAX_FLOW_REF_CHARS = 256
MAX_FLOW_FILE_BYTES = 2 * 1024 * 1024


class FlowService:
    """Provide on-demand function loading for AISOP flows.

    AI requests functions via::

        <!--SOULBOT_CMD:{"service":"flow","action":"load_functions",
            "path":"main.aisop.json","refs":["N3","N5"]}-->

    Relative paths are resolved against agent_dir.
    """

    def __init__(self, agent_dir: str | None = None) -> None:
        self._agent_dir: Path | None = Path(agent_dir).resolve() if agent_dir else None

    def set_agent_dir(self, agent_dir: str) -> None:
        """Set the agent directory for resolving relative paths."""
        self._agent_dir = Path(agent_dir).resolve()

    def load_functions(self, path: str, refs: list[str]) -> dict:
        """Load function bodies from an AISOP file by node refs."""
        if self._agent_dir is None:
            return {"error": "Flow root is not configured"}
        if (
            not isinstance(path, str)
            or not path
            or len(path) > MAX_FLOW_PATH_CHARS
            or "\x00" in path
            or not path.endswith(".aisop.json")
        ):
            return {"error": "Flow path must end with .aisop.json"}
        if not isinstance(refs, list) or not refs or len(refs) > MAX_FLOW_REFS:
            return {"error": "refs must be a non-empty list with at most 100 entries"}
        if not all(
            isinstance(ref, str) and ref and len(ref) <= MAX_FLOW_REF_CHARS
            for ref in refs
        ):
            return {"error": "Each function ref must be a non-empty string of at most 256 chars"}

        try:
            file_path = Path(path)
            if not file_path.is_absolute():
                file_path = self._agent_dir / file_path
            is_symlink = file_path.is_symlink()
            file_path = file_path.resolve(strict=False)
        except (OSError, RuntimeError, ValueError):
            return {"error": "Flow path is invalid"}
        try:
            file_path.relative_to(self._agent_dir)
        except ValueError:
            return {"error": "Flow path must stay inside the configured root"}
        if is_symlink:
            return {"error": "Symbolic-link flow files are not allowed"}
        if not file_path.name.endswith(".aisop.json"):
            return {"error": "Flow path must end with .aisop.json"}

        try:
            if file_path.stat().st_size > MAX_FLOW_FILE_BYTES:
                return {"error": "Flow file exceeds the 2 MiB size limit"}
        except OSError as exc:
            error_summary = public_exception_summary(exc)
            logger.warning("Failed to inspect flow file %s: %s", file_path.name, error_summary)
            return {"error": f"Failed to load file: {error_summary}"}

        try:
            data = loads_strict(file_path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, ValueError, RecursionError) as exc:
            error_summary = public_exception_summary(exc)
            logger.warning(
                "Failed to load flow file %s: %s",
                file_path.name,
                error_summary,
            )
            return {"error": f"Failed to load file: {error_summary}"}

        if not isinstance(data, list) or len(data) < 2 or not isinstance(data[1], dict):
            return {"error": "Flow file has an invalid document structure"}
        try:
            for message in data:
                if isinstance(message, dict) and isinstance(message.get("content"), dict):
                    ensure_aisop_identity(message["content"])
        except ValueError as exc:
            return {"error": str(exc)}
        content = data[1].get("content")
        if not isinstance(content, dict) or not isinstance(content.get("functions"), dict):
            return {"error": "Flow file does not contain a functions object"}
        functions = content["functions"]
        result = {}
        for ref in refs:
            key = ref.split(".")[-1] if "." in ref else ref
            if key in functions:
                result[key] = functions[key]

        if not result:
            return {"error": f"Functions not found: {refs}"}
        return result
