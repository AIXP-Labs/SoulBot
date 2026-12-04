"""Single-protocol qualification: two representations, no retired execution path."""

import json
from pathlib import Path

import pytest

from soulbot.aisop import AisopBlueprint, AisopLoader, AisopPromptBuilder
from soulbot.aisop.runtime import AisopPlugin
from soulbot.commands.flow_service import FlowService


def _write(path, main, *, user_extra=None, system_extra=None):
    user = {"aisop": {"main": main}, "functions": {"Start": {"step1": "check", "value": 3}}}
    user.update(user_extra or {})
    system = {"protocol": "AISOP V1.0.0"}
    system.update(system_extra or {})
    path.write_text(json.dumps([
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]), encoding="utf-8")


@pytest.mark.parametrize("main", ["graph TD\n  Start-->End", {"Start": {"next": ["End"]}, "End": {}}])
def test_both_representations_keep_canonical_identity_and_function_values(tmp_path, main):
    path = tmp_path / "main.aisop.json"
    _write(path, main)
    before = path.read_bytes()
    blueprint = AisopLoader(tmp_path).load("main")
    assert blueprint.protocol == "aisop"
    assert blueprint.workflow == (main if isinstance(main, str) else "")
    assert blueprint.flow == (main if isinstance(main, dict) else {})
    assert "[LOADED AISOP: main.aisop.json]" in AisopPromptBuilder().build(blueprint)
    assert FlowService(str(tmp_path)).load_functions(path.name, ["Start"]) == {
        "Start": {"step1": "check", "value": 3}
    }
    assert path.read_bytes() == before


@pytest.mark.parametrize("protocol", ["aisip", "AISIP V1.0.0", "unknown", "DUAL"])
def test_blueprint_protocol_is_not_an_unchecked_dispatch_switch(protocol):
    with pytest.raises(ValueError):
        AisopBlueprint(name="bad", protocol=protocol)


def test_rendering_rechecks_bypassed_model_validation():
    blueprint = AisopBlueprint.model_construct(name="bad", protocol="unknown")
    with pytest.raises(ValueError, match="AISOP"):
        AisopPromptBuilder().build(blueprint)


@pytest.mark.parametrize("legacy_key", ["aisip", "AISIP", "AiSiP"])
def test_retired_content_cannot_pass_loader_or_function_loading(tmp_path, legacy_key):
    path = tmp_path / "main.aisop.json"
    _write(path, "graph TD\n  Start-->End", user_extra={legacy_key: {}})
    before = path.read_bytes()
    with pytest.raises(ValueError, match="retired"):
        AisopLoader(tmp_path).load("main")
    result = FlowService(str(tmp_path)).load_functions(path.name, ["Start"])
    assert "retired" in result["error"]
    assert path.read_bytes() == before


@pytest.mark.parametrize("label", ["AISIP V1.0.0", " aisip ", "AISIP/1.0"])
def test_retired_system_declaration_is_not_silently_relabelled(tmp_path, label):
    path = tmp_path / "main.aisop.json"
    _write(path, {}, system_extra={"protocol": label})
    with pytest.raises(ValueError, match="retired"):
        AisopLoader(tmp_path).load("main")
    assert "retired" in FlowService(str(tmp_path)).load_functions(path.name, ["Start"])["error"]


def test_retired_extension_is_not_discovered_or_used_as_a_fallback(tmp_path, caplog):
    path = tmp_path / "old.aisip.json"
    _write(path, {})
    before = path.read_bytes()
    loader = AisopLoader(tmp_path)
    assert loader.load_all() == {}
    assert "migrate" in caplog.text
    with pytest.raises(FileNotFoundError):
        loader.load("old")
    with pytest.raises(ValueError, match="aisop.json"):
        loader._load_file(path)
    assert FlowService(str(tmp_path)).load_functions(path.name, ["Start"]) == {
        "error": "Flow path must end with .aisop.json"
    }
    assert path.read_bytes() == before


@pytest.mark.parametrize("main", ["graph TD\n  Start-->End", {"Start": {"next": ["End"]}, "End": {}}])
async def test_plugin_preserves_both_formats_across_reload(tmp_path, main):
    path = tmp_path / "main.aisop.json"
    _write(path, main)
    plugin = AisopPlugin()
    await plugin.initialize({"aisop_dir": str(tmp_path)})
    assert (await plugin.execute({"action": "list"})) == {"aisops": ["main"], "count": 1}
    prompt = (await plugin.execute({"action": "get_system_prompt"}))["system_prompt"]
    assert "[LOADED AISOP: main.aisop.json]" in prompt
    assert '"protocol": "aisop"' in prompt
    assert (await plugin.execute({"action": "reload"}))["count"] == 1


def test_function_loading_rejects_symbolic_link_before_reading(tmp_path, monkeypatch):
    path = tmp_path / "main.aisop.json"
    _write(path, {})
    service = FlowService(str(tmp_path))
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == path)
    assert service.load_functions(path.name, ["Start"]) == {
        "error": "Symbolic-link flow files are not allowed"
    }


def test_function_loading_rechecks_resolved_extension(tmp_path, monkeypatch):
    canonical = tmp_path / "main.aisop.json"
    retired = tmp_path / "main.aisip.json"
    _write(retired, {})
    service = FlowService(str(tmp_path))
    resolve = Path.resolve
    monkeypatch.setattr(Path, "is_symlink", lambda self: False)
    monkeypatch.setattr(
        Path, "resolve", lambda self, **kwargs: retired if self == canonical else resolve(self, **kwargs)
    )
    assert service.load_functions(canonical.name, ["Start"]) == {
        "error": "Flow path must end with .aisop.json"
    }
