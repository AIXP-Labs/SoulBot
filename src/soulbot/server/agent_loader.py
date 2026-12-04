"""AgentLoader — discover and load agents from a directory.

Convention: each agent lives in a subdirectory (or single file) under
the agents directory.  The loader looks for a module-level variable named
``root_agent`` (a :class:`BaseAgent` instance).
The entry's directory/single-file name must match ``root_agent.name``. The
Host validates this binding; it never renames the Agent or its SDK identity.

Directory layout::

    agents_dir/
    ├── .env              # Root shared config (inherited by all agents)
    ├── hello_agent/
    │   ├── .env          # Agent-specific overrides (optional)
    │   ├── __init__.py   # from .agent import root_agent
    │   └── agent.py      # root_agent = LlmAgent(...)
    ├── weather_agent/
    │   └── agent.py      # root_agent = LlmAgent(...)
    └── simple_agent.py   # root_agent = LlmAgent(...)

Environment variable inheritance::

    Agent .env  >  Root .env  >  System environment
    (highest)      (fallback)    (lowest)

The merged values are visible while an agent module is imported and are then
restored.  Multi-agent processes must keep late-bound process settings in the
shared root environment because ``os.environ`` cannot provide concurrent
per-agent isolation.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.machinery
import importlib.util
import logging
import os
import re
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from types import CodeType, ModuleType
from typing import Iterator

from ..agents.base_agent import BaseAgent
from ..engine_hooks import attach_engine_hooks, engine_dir_of
from ..naming import is_valid_agent_name, validate_agent_name


_ENV_OVERLAY_LOCK = threading.RLock()
logger = logging.getLogger(__name__)
_SOULRUN_BACKEND_RE = re.compile(r"""engine_backend\s*=\s*['"]soulrun['"]""")
_SOULRUN_IMPORT_RE = re.compile(r"^\s*(?:from soulrun(?:\.\w+)* import|import soulrun\b)", re.M)
_ERROR_CODE_RE = re.compile(r"[A-Z][A-Z0-9_]{2,63}")
_ERROR_CODE_PREFIX_RE = re.compile(r"^([A-Z][A-Z0-9_]{2,63}):")
_ERROR_TYPE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,79}")
_LOAD_HINTS = {
    "AGENT_NAME_MISMATCH": "Set root_agent.name to the Agent directory or single-file base name, "
                           "or make the explicit registration key match it.",
    "ENGINE_NAME_CLASH": "This agent carries an engine folder of its own; it cannot run in the same process as the agents "
                         "that run on SoulRun. Recreate it from the current template, or run it in a SoulBot of its own.",
    "SOULRUN_HOST_BINDING_REQUIRED": "Use an Agent directory with the standard SoulRun layout, "
                                     "or supply an Agent with an existing explicit Host binding. "
                                     "A single-file entry cannot create that binding automatically.",
}


class _AgentSourceLoader(importlib.machinery.SourceFileLoader):
    """Compile the current Agent entry source, including equal-size rapid edits."""

    def get_code(self, fullname: str) -> CodeType:
        path = self.get_filename(fullname)
        return self.source_to_code(self.get_data(path), path)


class AgentNameMismatchError(ValueError):
    """A registration cannot be served under the current Runner identity contract."""

    code = "AGENT_NAME_MISMATCH"

    def __init__(self):
        super().__init__("AGENT_NAME_MISMATCH: root_agent.name must match its registered Agent name")


class AgentHostBindingRequiredError(ValueError):
    """An opt-in Agent has no directory or explicit Host data-root binding."""

    code = "SOULRUN_HOST_BINDING_REQUIRED"

    def __init__(self):
        super().__init__("SOULRUN_HOST_BINDING_REQUIRED: SoulRun Agent requires a Host binding")


def validate_agent_registration(name: str, agent: BaseAgent) -> None:
    """Validate Host routing without renaming the Agent or its SDK identity."""
    if not isinstance(agent, BaseAgent):
        raise TypeError("Registered Agent must be a BaseAgent instance")
    if agent.name != name:
        raise AgentNameMismatchError()


def agent_load_errors() -> tuple[type[BaseException], ...]:
    """The failures that mean "this one agent cannot be loaded here" (docs/05SoulRun 80 C1): its module has no root_agent
    or holds another type, its file or a module it imports is missing or broken, or its engine cannot be bound in this
    process (ENGINE_NAME_CLASH, a layout the host does not run, any SoulRun error). The host goes on without that agent;
    every other failure is still raised."""
    errors: list[type[BaseException]] = [AttributeError, TypeError, ValueError, ImportError, SyntaxError, FileNotFoundError]
    try:
        from soulrun.errors import SoulRunError
    except ImportError:
        pass
    else:
        errors.append(SoulRunError)
    return tuple(errors)


def load_error_record(exc: BaseException) -> dict[str, str | None]:
    """Build a bounded diagnostic without trusting extension formatters or metadata.

    Explicit codes must be complete ASCII identifiers. Legacy message parsing
    keeps only a colon-delimited code, or an exact known Host code, never an
    arbitrary uppercase message. Diagnostic failures cannot abort other loads.
    """
    try:
        error = type(exc).__name__
    except Exception:  # noqa: BLE001 - even exception metadata can be broken
        error = None
    if not (type(error) is str and _ERROR_TYPE_RE.fullmatch(error)):
        error = "Exception"
    try:
        code = getattr(exc, "code", None)
    except Exception:  # noqa: BLE001 - a failing SDK property has no usable code
        code = None
    if not (type(code) is str and _ERROR_CODE_RE.fullmatch(code)):
        try:
            text = str(exc)
        except Exception:  # noqa: BLE001 - an exception whose text cannot be read has no code
            text = ""
        match = _ERROR_CODE_PREFIX_RE.match(text) if type(text) is str else None
        code = match.group(1) if match else (text if type(text) is str and text in _LOAD_HINTS else None)
    return {"error": error, "code": code, "hint": _LOAD_HINTS.get(code or "")}


class AgentLoader:
    """Discovers and loads agent definitions from a directory."""

    ROOT_AGENT_VAR = "root_agent"

    def __init__(self, agents_dir: str | Path, *, engine_dirs: dict[str, Path] | None = None) -> None:
        self.agents_dir = Path(agents_dir).resolve()
        if not self.agents_dir.is_dir():
            raise FileNotFoundError(f"Agents directory not found: {self.agents_dir}")

        # Parse and cache root .env once at init
        self._root_env: dict[str, str] = self._parse_env(self.agents_dir / ".env")
        # Pre-merged complete env per agent (lazily populated)
        self._agent_envs: dict[str, dict[str, str]] = {}
        self._staging_engine_registry = False
        # 04 series doc 262 A: the engines THIS loader attached, {agent name: engine dir}, kept on load / reload / clear. create_app
        # hands in its runtime's own dict so the app's registry (ServerRuntime.engine_dirs) follows the loader; the process-global
        # engine_hooks._ENGINE_DIRS (engine_dir_for: reference expansion, the turn-time host text / timeline writes, the stop-action
        # routes; keyed by agent name) is written by attach_engine_hooks as before.
        self.engine_dirs: dict[str, Path] = engine_dirs if engine_dirs is not None else {}
        # docs/05SoulRun 80 C1: why an agent could not be loaded, {agent name: {"error", "code", "hint"}} (no message text)
        self.load_errors: dict[str, dict[str, str | None]] = {}

    def is_soulrun_entry(self, name: str) -> bool:
        """Return a text-only SoulRun hint, without importing the Agent.

        Re-exports and computed backend values need not appear in these files.
        This hint is not used for admission or ordering; binding uses the actual Agent.
        """
        candidates = []
        agent_dir = self.get_agent_dir(name)
        if agent_dir is not None:
            candidates = [agent_dir / "agent.py", agent_dir / "__init__.py"]
        else:
            candidates = [self.agents_dir / f"{name}.py"]
        for path in candidates:
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            if _SOULRUN_BACKEND_RE.search(text) or _SOULRUN_IMPORT_RE.search(text):
                return True
        return False

    def load_agents(self, names: list[str] | None = None, *, skip=()) -> dict[str, BaseAgent]:
        """Load every agent that can be loaded; an agent that cannot is left out, its reason kept in ``load_errors``.

        Agents without a conventional directory executor are loaded first. The
        directory check uses the same source rule as engine binding, not guesses
        about Python declarations: relative re-exports and computed backends are
        valid too. Preserve caller order within each group and import each Agent
        once. SoulRun and directory engines still enforce ENGINE_NAME_CLASH at
        binding; a directory executor remains supported when loaded on its own.
        """
        wanted = [n for n in (self.list_agents() if names is None else names) if n not in skip]
        loaded: dict[str, BaseAgent] = {}
        for name in sorted(wanted, key=lambda n: engine_dir_of(self.get_agent_dir(n)) is not None):
            agent = self.try_load_agent(name)
            if agent is not None:
                loaded[name] = agent
        return loaded

    def try_load_agent(self, name: str) -> BaseAgent | None:
        """load_agent, or None when this one agent cannot be loaded (AGENT_LOAD_ERRORS): what its failed import added to
        the import path and to the loaded modules from its own folder is taken back, so nothing of it is used later."""
        path_before = list(sys.path)
        modules_before = set(sys.modules)
        try:
            agent = self.load_agent(name)
        except agent_load_errors() as exc:
            self._forget_failed_agent(name, path_before, modules_before)
            self.load_errors[name] = load_error_record(exc)
            logger.warning("Skipping agent '%s': %s", name, self.load_errors[name]["error"]
                           + (f" ({self.load_errors[name]['code']})" if self.load_errors[name]["code"] else ""))
            return None
        self.load_errors.pop(name, None)
        return agent

    def _forget_failed_agent(self, name: str, path_before: list[str], modules_before: set[str]) -> None:
        own = (self.get_agent_dir(name) or self.agents_dir / f"{name}.py").resolve()

        def inside(location) -> bool:
            try:
                Path(location).resolve().relative_to(own)
            except (OSError, RuntimeError, TypeError, ValueError):
                return False
            return True

        sys.path[:] = [entry for entry in sys.path if entry in path_before or not inside(entry)]
        for module_name in set(sys.modules) - modules_before:
            module = sys.modules.get(module_name)
            if module is not None and inside(getattr(module, "__file__", None) or ""):
                sys.modules.pop(module_name, None)
        self.clear_agent_cache(name)

    def list_agents(self) -> list[str]:
        """Return the names of all discoverable agents."""
        names: list[str] = []
        for child in sorted(self.agents_dir.iterdir()):
            candidate = child.stem if child.is_file() else child.name
            if (
                child.name.startswith(("_", "."))
                or child.is_symlink()
                or not is_valid_agent_name(candidate)
            ):
                continue
            try:
                child.resolve().relative_to(self.agents_dir)
            except (OSError, RuntimeError, ValueError):
                continue
            # Package (directory with __init__.py or agent.py)
            if child.is_dir():
                if (child / "__init__.py").exists() or (child / "agent.py").exists():
                    names.append(child.name)
            # Single-file agent
            elif child.is_file() and child.suffix == ".py":
                names.append(child.stem)
        return names

    def get_agent_dir(self, name: str) -> Path | None:
        """Return the directory path of a named agent, or None for single-file agents."""
        self._validate_agent_name(name)
        pkg_dir = self.agents_dir / name
        if pkg_dir.is_dir() and not pkg_dir.is_symlink():
            try:
                pkg_dir.resolve().relative_to(self.agents_dir)
            except (OSError, RuntimeError, ValueError):
                return None
            return pkg_dir
        return None

    def load_agent(self, name: str) -> BaseAgent:
        """Load and return the ``root_agent`` from the named agent module.

        If the agent directory contains a ``.env`` file, its values temporarily
        overlay ``os.environ`` while the module is imported.  The previous
        process environment is restored before this method returns, preventing
        one agent's configuration from leaking into the next agent.

        Raises:
            FileNotFoundError: if the agent cannot be located.
            AttributeError: if the module has no ``root_agent``.
        """
        self._validate_agent_name(name)
        with self._agent_env_overlay(name):
            module = self._import_agent_module(name)
        if not hasattr(module, self.ROOT_AGENT_VAR):
            raise AttributeError(
                f"Agent module '{name}' has no '{self.ROOT_AGENT_VAR}' variable"
            )
        agent = getattr(module, self.ROOT_AGENT_VAR)
        if not isinstance(agent, BaseAgent):
            raise TypeError(
                f"'{self.ROOT_AGENT_VAR}' in '{name}' is not a BaseAgent instance "
                f"(got {type(agent).__name__})"
            )
        return self.bind_engine(name, agent)

    def bind_engine(self, name: str, agent: BaseAgent) -> BaseAgent:
        """Bind preloaded and normally loaded Agents under the same temporary configuration."""
        validate_agent_registration(name, agent)
        agent_dir = self.get_agent_dir(name)
        if not agent_dir:
            # Inspect the actual Agent, including computed/re-exported backends.
            # An explicit binding supplied by an extension remains usable; a
            # process-global same-name entry cannot bind this Agent instance.
            if agent.engine_backend == 'soulrun' and agent._engine_data_root is None:
                raise AgentHostBindingRequiredError()
            self.engine_dirs.pop(name, None)
            return agent
        with self._agent_env_overlay(name):
            if self._staging_engine_registry:
                agent = attach_engine_hooks(agent, agent_dir, register_engine=False)
            else:
                agent = attach_engine_hooks(agent, agent_dir)
        engine_dir = agent._engine_data_root if agent.engine_backend == 'soulrun' else engine_dir_of(agent_dir)
        if engine_dir is None:
            self.engine_dirs.pop(name, None)
        else:
            self.engine_dirs[name] = engine_dir
        return agent

    def _import_agent_module(self, name: str):
        """Dynamically import the agent module."""
        self._validate_agent_name(name)
        # Try directory-based package first
        pkg_dir = self.agents_dir / name
        if pkg_dir.is_dir() and not pkg_dir.is_symlink() and self.get_agent_dir(name):
            # Prefer __init__.py, fall back to agent.py
            if (pkg_dir / "__init__.py").exists():
                return self._import_from_path(name, pkg_dir / "__init__.py")
            if (pkg_dir / "agent.py").exists():
                return self._import_from_path(f"{name}.agent", pkg_dir / "agent.py")

        # Try single-file module
        single_file = self.agents_dir / f"{name}.py"
        if single_file.is_file() and not single_file.is_symlink():
            try:
                single_file.resolve().relative_to(self.agents_dir)
            except (OSError, RuntimeError, ValueError):
                pass
            else:
                return self._import_from_path(name, single_file)

        raise FileNotFoundError(
            f"Agent '{name}' not found in {self.agents_dir}"
        )

    @staticmethod
    def _parse_env(path: Path) -> dict[str, str]:
        """Parse a ``.env`` file into a dict without modifying ``os.environ``."""
        # dotenv interpolates against os.environ. A different thread's Agent
        # import must restore its temporary overlay before any such read.
        with _ENV_OVERLAY_LOCK:
            if path.is_symlink():
                raise ValueError("Symbolic-link .env files are not supported")
            if not path.is_file():
                return {}
            try:
                from dotenv import dotenv_values
                return {k: v for k, v in dotenv_values(path).items() if v is not None}
            except ImportError:
                return {}

    def get_agent_env(self, name: str) -> dict[str, str]:
        """Return the complete, pre-merged env dict for an agent.

        On first call for a given agent name:
        1. Parse agent's ``.env`` (if any)
        2. Merge with root ``.env`` (root as base, agent overrides)
        3. Cache the result

        Subsequent calls return the cached dict directly.
        """
        self._validate_agent_name(name)
        with _ENV_OVERLAY_LOCK:
            if name not in self._agent_envs:
                agent_dir = self.get_agent_dir(name)
                agent_env = self._parse_env(agent_dir / ".env") if agent_dir else {}
                self._agent_envs[name] = {**self._root_env, **agent_env}
            return self._agent_envs[name]

    def begin_reload(self, name: str):
        """Stage framework state without removing the currently served Agent."""
        self._validate_agent_name(name)
        from .agent_reload import AgentReload

        return AgentReload(self, name)

    def _module_candidates(self, name: str):
        package_dir = self.agents_dir / name
        return (
            (self._qualified_module_name(name, package_dir / '__init__.py'), True),
            (self._qualified_module_name(f'{name}.agent', package_dir / 'agent.py'), False),
            (self._qualified_module_name(name, self.agents_dir / f'{name}.py'), False),
        )

    def owned_agent_modules(self, name: str):
        """Only private import slots belonging to this directory and Agent."""
        self._validate_agent_name(name)
        candidates = self._module_candidates(name)
        return {key: value for key, value in tuple(sys.modules.items()) if any(
            key == module or (children and key.startswith(module + '.'))
            for module, children in candidates)}

    def clear_agent_cache(self, name: str) -> None:
        """Discard environment and imported-module state owned by one Agent."""
        self._validate_agent_name(name)
        self._agent_envs.pop(name, None)
        previous = self.engine_dirs.pop(name, None)
        if previous is not None and previous.name == '.soulrun_cache':
            from .. import engine_hooks
            if engine_hooks._ENGINE_DIRS.get(name) == previous:
                engine_hooks._ENGINE_DIRS.pop(name, None)

        for module_name, include_children in self._module_candidates(name):
            sys.modules.pop(module_name, None)
            if include_children:
                prefix = f"{module_name}."
                for child_name in tuple(sys.modules):
                    if child_name.startswith(prefix):
                        sys.modules.pop(child_name, None)

    @contextmanager
    def _agent_env_overlay(self, name: str) -> Iterator[None]:
        """Temporarily apply one agent's merged environment during import."""
        with _ENV_OVERLAY_LOCK:
            merged = self.get_agent_env(name)
            missing = object()
            previous = {key: os.environ.get(key, missing) for key in merged}
            os.environ.update(merged)
            try:
                yield
            finally:
                for key, value in previous.items():
                    if value is missing:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value

    @staticmethod
    def _validate_agent_name(name: str) -> None:
        """Reject names that cannot be a direct Python agent child."""
        validate_agent_name(name)

    @staticmethod
    def _qualified_module_name(module_name: str, file_path: Path) -> str:
        """Return the stable private import name for one Agent source file."""
        path_hash = hashlib.blake2s(
            str(file_path.resolve()).encode("utf-8"), digest_size=8
        ).hexdigest()
        return f"_adk_agents_{path_hash}.{module_name}"

    @staticmethod
    def _import_from_path(module_name: str, file_path: Path) -> ModuleType:
        """Import a module from an absolute file path."""
        if file_path.is_symlink():
            raise ImportError("Symbolic-link agent modules are not supported")

        qualified = AgentLoader._qualified_module_name(module_name, file_path)

        # Re-import every time to avoid stale cache
        sys.modules.pop(qualified, None)

        loader = _AgentSourceLoader(qualified, str(file_path))
        spec = importlib.util.spec_from_file_location(qualified, file_path, loader=loader)
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load module from {file_path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[qualified] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(qualified, None)
            raise
        return module
