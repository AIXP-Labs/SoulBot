"""Host test plumbing must not change the real Engine's origin policy."""
import importlib.util
import json
from pathlib import Path
import sys

import pytest

from tests.conftest import _discard_test_directory_imports, _engine_family


def test_installed_engine_supports_the_host_contract():
    """A missing pip engine or flow module must not turn integration tests into skips."""
    from tests.engine_root import installed_engine

    root = installed_engine()
    entry = json.loads((root / "main.aisop.json").read_bytes())[0]["content"]
    manifest = json.loads((root.parent / "engine_manifest.json").read_bytes())
    assert entry["id"] == "soulrun_aiap.main"
    assert _engine_family(entry) == 7
    assert entry["version"] == manifest["engine_version"]
    for module in ("stop_flow", "supply_flow"):
        assert (root / "python_tools" / "lib" / f"{module}.py").is_file()


@pytest.mark.parametrize(("entry_id", "version", "family"), [
    ("soulrun_aiap.main", "1.0.0", 7),
    ("soulrun_aiap.main", "1.0.2", 7),
    ("soulrun_aiap.main", "1.0.3", 7),
    ("soulrun_aiap.main", "1.0.3rc1", 1),
    ("soulrun_aiap.main", "1.0.4", 7),
    ("soulrun_aiap.main", "1.0.4rc1", 1),
    ("soulrun_aiap.main", "1.12.3", 7),
    ("soulrun_aiap.main", "1.0.bad", 1),
    ("unrelated.main", "1.0.2", 1),
    ("soulrun_aiap.main", "2.0.0", 2),
    ("execute_engine.main", "6.25.0", 6),
    ("execute_engine.main", "7.0.0-alpha.155", 7),
    ("soulrun_aiap.main", None, None),
])
def test_collection_engine_family(entry_id, version, family):
    assert _engine_family({"id": entry_id, "version": version}) == family


def test_module_cleanup_leaves_foreign_and_preexisting_modules(tmp_path, monkeypatch):
    from soulrun import _engine

    inside = tmp_path / "soulrun_aiap" / "python_tools" / "lib"
    inside.mkdir(parents=True)
    def module(name, path):
        path.write_text("", encoding="utf-8")
        return importlib.util.module_from_spec(importlib.util.spec_from_file_location(name, path))

    old = module("lib.sr_test_preserved", inside / "preserved.py")
    monkeypatch.setitem(sys.modules, old.__name__, old)
    before = dict(sys.modules)
    local = module("lib.sr_test_owned", inside / "own.py")
    foreign = module("lib.sr_test_foreign", tmp_path / "other.py")
    spoof = module("lib.sr_test_spoof", inside / "spoof.py")
    spoof.__file__ = str(tmp_path / "other.py")
    for value in (local, foreign, spoof):
        monkeypatch.setitem(sys.modules, value.__name__, value)
    cached = (local.__name__, id(local))
    _engine._CHECKED.add(cached)
    _discard_test_directory_imports(before, tmp_path)
    assert local.__name__ not in sys.modules and cached not in _engine._CHECKED
    assert sys.modules[old.__name__] is old
    assert sys.modules[foreign.__name__] is foreign
    assert sys.modules[spoof.__name__] is spoof


def test_cleanup_does_not_hide_an_unrelated_real_module(tmp_path, monkeypatch):
    from soulrun import host
    from soulrun.errors import EngineUnavailable

    # Use the real package scope because collection may already have staged the suite's copy.
    from tests.test_aisop.test_inline_publication import installed_engine_namespace

    with installed_engine_namespace():
        p = Path(tmp_path) / "unknown.py"
        p.write_text("", encoding="utf-8")
        name = "lib.sr_foreign_origin"
        foreign = importlib.util.module_from_spec(importlib.util.spec_from_file_location(name, p))
        before = dict(sys.modules)
        with monkeypatch.context() as patch:
            patch.setitem(sys.modules, name, foreign)
            _discard_test_directory_imports(before, tmp_path)
            with pytest.raises(EngineUnavailable) as exc:
                host.engine("lib.engine_core")
            assert exc.value.code == "ENGINE_NAME_CLASH"
            assert sys.modules[name] is foreign
