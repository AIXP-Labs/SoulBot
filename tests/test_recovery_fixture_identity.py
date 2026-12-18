"""Old or foreign records still do not acquire authority under the new fixture."""
from hashlib import sha256
import json
from pathlib import Path

import pytest

from tests.helpers.engine_run_fixture import write_recovery_index


@pytest.mark.parametrize(("change", "refusal"), [
    ("schema", "INDEX_CORRUPT"),
    ("other_version", "RUN_ENGINE_VERSION_MISMATCH"),
    ("missing_build", "RUN_ENGINE_BUILD_UNBOUND"),
    ("other_build", "RUN_ENGINE_BUILD_MISMATCH"),
])
def test_new_recovery_fixture_rejects_missing_or_foreign_authority(tmp_path, monkeypatch, change, refusal):
    from tests.test_server import test_supply_wait

    tools = test_supply_wait.TOOLS
    monkeypatch.syspath_prepend(str(tools))
    from lib import engine_core, program_guard

    assert tools.resolve() in Path(engine_core.__file__).resolve().parents
    assert engine_core.ENGINE_VERSION.startswith("1.")
    build_case = change in {"missing_build", "other_build"}
    cache = tmp_path / "engine" / ".execution_cache" / "1"
    index = write_recovery_index(cache, session="fixture", started_at="2026-09-16T08:28:39.171Z")
    store = engine_core.RunStore(cache)
    assert index["current"] == {"name": "Start", "visit": 1}
    if build_case:
        assert index["engine_build_sha256"] == program_guard.current_build_digest()
    assert store.read_index() == index
    if change == "schema":
        index.pop("schema_version")
    elif change == "other_version":
        index["engine_version"] = "1.999.999"
    elif change == "missing_build":
        index.pop("engine_build_sha256")
    else:
        index["engine_build_sha256"] = "f" * 64
    store.index_path.write_text(json.dumps(index), encoding="utf-8")
    before = sha256(store.index_path.read_bytes()).hexdigest()
    with pytest.raises((engine_core.EngineError, engine_core.RunStoreError)) as exc:
        read_back = store.read_index()
        if build_case:
            program_guard.assert_run_version(read_back, writable=True)
        elif change == "other_version":
            program_guard.assert_run_version(read_back)
    assert exc.value.code == refusal
    assert sha256(store.index_path.read_bytes()).hexdigest() == before
