"""PluginLoader — discover and load plugin classes from the filesystem."""

from __future__ import annotations

import importlib.util
import hashlib
import inspect
import logging
import sys
from pathlib import Path

from ..privacy import public_exception_summary
from .interface import PluginInterface

logger = logging.getLogger(__name__)


class PluginLoader:
    """Load PluginInterface subclasses from Python files.

    Usage::

        loader = PluginLoader([Path("./plugins")])
        classes = loader.scan()
        for name, cls in classes.items():
            registry.add_plugin(cls())
    """

    def __init__(self, plugin_dirs: list[Path] | None = None) -> None:
        self._dirs = plugin_dirs or []

    def scan(self) -> dict[str, type[PluginInterface]]:
        """Scan all directories for plugin classes.

        Returns:
            Mapping of plugin name → plugin class.
        """
        found: dict[str, type[PluginInterface]] = {}
        for directory in self._dirs:
            if not directory.is_dir():
                logger.warning("Plugin directory not found: %s", directory)
                continue
            for py_file in sorted(directory.glob("*.py")):
                if py_file.name.startswith("_") or py_file.is_symlink():
                    continue
                try:
                    cls = self.load_from_file(py_file)
                    if cls.name in found:
                        logger.warning(
                            "Skipping duplicate plugin name %s from %s",
                            cls.name,
                            py_file.name,
                        )
                        sys.modules.pop(cls.__module__, None)
                        continue
                    found[cls.name] = cls
                except Exception as exc:
                    logger.warning(
                        "Skipping plugin file %s: %s",
                        py_file.name,
                        public_exception_summary(exc),
                    )
        return found

    def load_from_file(self, path: Path) -> type[PluginInterface]:
        """Load a single plugin class from a Python file.

        Args:
            path: Path to the ``.py`` file.

        Returns:
            The PluginInterface subclass found in the module.

        Raises:
            ImportError: No PluginInterface subclass found.
        """
        module = self._import_module(path)
        try:
            return self._find_plugin_class(module)
        except BaseException:
            sys.modules.pop(module.__name__, None)
            raise

    @staticmethod
    def _import_module(path: Path):
        """Import a Python file as a module."""
        if path.is_symlink():
            raise ImportError("Symbolic-link plugin modules are not supported")
        if not path.is_file():
            raise FileNotFoundError(path.name)
        path_ref = hashlib.blake2s(
            str(path.resolve()).encode("utf-8", "replace"),
            digest_size=8,
        ).hexdigest()
        module_name = f"_plugin_{path.stem}_{path_ref}"
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load module from {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(module_name, None)
            raise
        return module

    @staticmethod
    def _find_plugin_class(module) -> type[PluginInterface]:
        """Find the first PluginInterface subclass in a module."""
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if (
                issubclass(obj, PluginInterface)
                and obj is not PluginInterface
                and obj.__module__ == module.__name__
            ):
                return obj
        raise ImportError(
            f"No PluginInterface subclass found in {module.__name__}"
        )
