"""The engine the host tests run against (docs/05SoulRun 80 C3).

SOULBOT_ENGINE_TEST_DIR when it is set (a staged engine, doc 262 D); otherwise a byte-for-byte copy of the installed
SoulRun package's engine - the one every SoulRun agent runs - staged once per test process in a temporary folder. The
engine folders left in the example agent (soulrun_aiap/, soulbot_execute_engine_aiap/) are predecessor history and are
never the default: reading them while production runs would also open the live agent directory.

Why a copy and not the package's own folder: the host tests build directory-mode agents (an engine folder inside the
agent) in this process and import the engine's modules by their plain names. Loaded from the package's folder, those
modules would make every such agent a second engine beside SoulRun's, and the host - rightly - refuses it
(ENGINE_NAME_CLASH). Loaded from a copy, the tests exercise the same engine bytes as directory-mode engines always were."""
from __future__ import annotations

import atexit
import importlib.util
import os
import shutil
import tempfile
from pathlib import Path

_STAGED: Path | None = None


def installed_engine() -> Path:
    """soulrun.host.program_root(), found without importing SoulRun."""
    spec = importlib.util.find_spec("soulrun")
    if spec is None or not spec.submodule_search_locations:
        raise RuntimeError("SoulRun is not installed: the host tests run against its engine (pip install soulrun)")
    return (Path(spec.submodule_search_locations[0]) / "soulrun_aiap").resolve()


def engine_root() -> Path:
    global _STAGED
    given = os.environ.get("SOULBOT_ENGINE_TEST_DIR")
    if given:
        return Path(given).resolve()
    if _STAGED is None:
        holder = Path(tempfile.mkdtemp(prefix="soulbot-engine-under-test-"))
        atexit.register(shutil.rmtree, holder, True)
        shutil.copytree(installed_engine(), holder / "soulrun_aiap", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        _STAGED = (holder / "soulrun_aiap").resolve()
    return _STAGED
