"""Repo-wide pytest configuration.

v6 Execute Engine tests retired (2026-09-06, 04 series doc 09 §1 A1)
--------------------------------------------------------------------
The engine under test is the installed SoulRun package's (``tests/engine_root.py``; SOULBOT_ENGINE_TEST_DIR
overrides it) - the v7 core. The v6 engine (``agent_update_index``, ``public_output_contract``,
``execute_engine_report``, ``render_contract.json`` …) lives on only in ``…_backup``. The tests below
import those v6 modules or read v6 files at collection time, so they cannot even be collected against
v7. They are kept on disk as history and ignored while the live engine is a 7.x version; the v7 engine
carries its own suite (kept with the engine's canonical source, 300+ tests)
and the host contract it exposes is exercised by ``tests/test_aisop/test_execute_engine_v7_host_contract.py``.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

import pytest

_ROOT = Path(__file__).resolve().parents[1]
# 04 series doc 262 (A2 fix log R2-1): a suite pointed at a stage engine (SOULBOT_ENGINE_TEST_DIR, doc 262 D) reads the version gate from
# THAT engine's entry, so collection never opens the live agent directory while production runs; unset, the live engine as before.
from tests.engine_root import engine_root  # noqa: E402 - docs/05SoulRun 80 C3: never the live agent directory
_LIVE_ENGINE_ENTRY = engine_root() / "main.aisop.json"

_V6_ONLY_TEST_FILES = [
    "e2e/test_e2e_engine_visible_live.py",
    "test_aisop/test_engine_contracts.py",
    "test_aisop/test_execute_engine_*.py",
    "test_aisop/test_governance_hashes.py",
    "test_ops_tools/test_assurance_evidence.py",
    "test_ops_tools/test_execute_engine_report.py",
]


def _engine_family(content: dict) -> int | None:
    version = content.get("version")
    if not isinstance(version, str) or not version:
        return None
    if content.get("id") == "soulrun_aiap.main" and re.fullmatch(r"1\.\d+\.\d+", version):
        return 7  # SoulRun 1.x packages use the v7-family fixture contracts.
    major = version.split(".", 1)[0]
    return int(major) if major.isascii() and major.isdecimal() else None


def _live_engine_major() -> int | None:
    try:
        data = json.loads(_LIVE_ENGINE_ENTRY.read_text(encoding="utf-8-sig"))
        content = data[0]["content"] if isinstance(data, list) else data["content"]
        return _engine_family(content) if isinstance(content, dict) else None
    except (OSError, ValueError, TypeError, IndexError, KeyError):
        return None


if (_live_engine_major() or 0) >= 7:
    collect_ignore = [
        str(path.relative_to(Path(__file__).parent))
        for pattern in _V6_ONLY_TEST_FILES
        for path in Path(__file__).parent.glob(pattern)
        if path.name != "test_execute_engine_v7_host_contract.py"
    ]


def _discard_test_directory_imports(before, root):
    """Forget only newly imported Engine modules owned by this test's temp tree."""
    from soulrun import _engine

    names = _engine.engine_names()
    removed = set()
    for name, module in tuple(sys.modules.items()):
        if name.partition(".")[0] not in names or before.get(name) is module:
            continue
        path = getattr(module, "__file__", None)
        origin = getattr(getattr(module, "__spec__", None), "origin", None)
        if not path or not origin:
            continue
        try:
            path = Path(path).resolve(strict=True)
            if path != Path(origin).resolve(strict=True) or not path.is_relative_to(root) or not path.is_file():
                continue
            parts = path.relative_to(root).parts
            if not any(parts[i:i + 2] == ("soulrun_aiap", "python_tools") for i in range(len(parts) - 2)):
                continue
        except (OSError, ValueError):
            continue
        if name in before:
            sys.modules[name] = before[name]
        else:
            del sys.modules[name]
        removed.add((name, id(module)))
    _engine._CHECKED.difference_update(removed)


@pytest.fixture(autouse=True)
def _isolate_engine_registry(request):
    """04 series doc 262 B (the alpha.105 production incident, doc 261): ``engine_hooks._ENGINE_DIRS`` is process-global. A test that
    registers an engine (attach_engine_hooks, a direct write, a monkeypatch) must never leak it into a later test's create_app - the
    incident was exactly that leak reaching the production engine. Snapshot before every test, restore after: the dict object itself
    (a monkeypatch may have replaced it) and its content. The process slot ``engine_hooks._SUPPLY_WAITER`` (every create_app overwrites
    it; doc 262 review finding 3) is restored the same way."""
    from soulbot import engine_hooks
    test_root = request.getfixturevalue("tmp_path").resolve() if "tmp_path" in request.fixturenames else None

    original = engine_hooks._ENGINE_DIRS
    snapshot = dict(original)
    waiter = engine_hooks._SUPPLY_WAITER
    original_path = sys.path
    path_snapshot = list(original_path)
    modules = dict(sys.modules)
    try:
        yield
    finally:
        engine_hooks._ENGINE_DIRS = original
        original.clear()
        original.update(snapshot)
        engine_hooks._SUPPLY_WAITER = waiter
        # Directory-mode fixtures prepend their own copied tools. Restore the
        # path object and contents only after the test and its fixtures finish,
        # without clearing unknown modules or weakening loader checks.
        sys.path = original_path
        original_path[:] = path_snapshot
        # Do not allocate a temporary directory for tests that never used one.
        if test_root is not None:
            _discard_test_directory_imports(modules, test_root)


@pytest.fixture(autouse=True, scope="session")
def _acp_stream_trace_outside_the_repository(tmp_path_factory):
    """docs/05SoulRun 80 C5: the ACP stream trace defaults to data/_acp_stream_trace.jsonl under the current folder - in a test
    run, the repository. Tests that look at the trace set their own path; every other test writes it to this session's temp
    folder (a child process inherits the setting)."""
    import os

    if "SOULBOT_ACP_STREAM_TRACE" in os.environ:
        yield
        return
    os.environ["SOULBOT_ACP_STREAM_TRACE"] = str(tmp_path_factory.mktemp("acp-stream-trace") / "_acp_stream_trace.jsonl")
    try:
        yield
    finally:
        os.environ.pop("SOULBOT_ACP_STREAM_TRACE", None)
