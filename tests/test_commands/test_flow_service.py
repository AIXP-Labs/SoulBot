"""Security and structure tests for on-demand flow function loading."""

from __future__ import annotations

import json

import pytest

from soulbot.commands.flow_service import FlowService


def _write_flow(path, functions: dict | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps([
            {"role": "system"},
            {"content": {"functions": functions or {"N1": {"description": "ok"}}}},
        ]),
        encoding="utf-8",
    )


def test_loads_only_requested_functions_inside_root(tmp_path):
    flow = tmp_path / "agent" / "main.aisop.json"
    _write_flow(flow, {"N1": {"value": 1}, "N2": {"value": 2}})
    service = FlowService(str(tmp_path))

    result = service.load_functions("agent/main.aisop.json", ["flow.N2"])

    assert result == {"N2": {"value": 2}}


def test_rejects_absolute_path_outside_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside.aisop.json"
    _write_flow(outside)

    result = FlowService(str(root)).load_functions(str(outside), ["N1"])

    assert result == {"error": "Flow path must stay inside the configured root"}
    assert str(outside) not in str(result)


def test_rejects_parent_traversal(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    _write_flow(tmp_path / "outside.aisop.json")

    result = FlowService(str(root)).load_functions("../outside.aisop.json", ["N1"])

    assert result == {"error": "Flow path must stay inside the configured root"}


def test_rejects_non_flow_extension(tmp_path):
    result = FlowService(str(tmp_path)).load_functions("session.json", ["N1"])

    assert result == {"error": "Flow path must end with .aisop.json"}


def test_rejects_oversized_flow_before_json_parse(tmp_path):
    flow = tmp_path / "large.aisop.json"
    flow.write_bytes(b"x" * (2 * 1024 * 1024 + 1))

    result = FlowService(str(tmp_path)).load_functions(flow.name, ["N1"])

    assert result == {"error": "Flow file exceeds the 2 MiB size limit"}


def test_rejects_invalid_document_shape(tmp_path):
    flow = tmp_path / "bad.aisop.json"
    flow.write_text("{}", encoding="utf-8")

    result = FlowService(str(tmp_path)).load_functions(flow.name, ["N1"])

    assert result == {"error": "Flow file has an invalid document structure"}


@pytest.mark.parametrize(
    "payload",
    [
        '[{"role":"system"},{"content":{"functions":{"N1":NaN}}}]',
        (
            '[{"role":"system"},{"content":{"functions":'
            '{"N1":{"value":1},"N1":{"value":2}}}}]'
        ),
    ],
)
def test_rejects_ambiguous_executable_json(tmp_path, payload):
    flow = tmp_path / "ambiguous.aisop.json"
    flow.write_text(payload, encoding="utf-8")

    result = FlowService(str(tmp_path)).load_functions(flow.name, ["N1"])

    assert result["error"].startswith("Failed to load file:")


def test_rejects_invalid_refs_without_touching_disk(tmp_path):
    service = FlowService(str(tmp_path))

    empty = service.load_functions("missing.aisop.json", [])
    non_string = service.load_functions("missing.aisop.json", [1])

    assert "non-empty list" in empty["error"]
    assert "non-empty string" in non_string["error"]


def test_rejects_oversized_path_and_ref_without_touching_disk(tmp_path):
    service = FlowService(str(tmp_path))

    long_path = service.load_functions("x" * 4096 + ".aisop.json", ["N1"])
    long_ref = service.load_functions("missing.aisop.json", ["N" * 257])

    assert "Flow path" in long_path["error"]
    assert "at most 256" in long_ref["error"]


def test_invalid_utf8_returns_safe_error(tmp_path):
    flow = tmp_path / "invalid.aisop.json"
    flow.write_bytes(b"\xff\xfe\x00")

    result = FlowService(str(tmp_path)).load_functions(flow.name, ["N1"])

    assert result["error"].startswith("Failed to load file:")
    assert str(flow) not in result["error"]


def test_nul_path_is_rejected_without_exception(tmp_path):
    result = FlowService(str(tmp_path)).load_functions("bad\x00.aisop.json", ["N1"])

    assert "Flow path" in result["error"]


def test_requires_configured_root():
    result = FlowService().load_functions("main.aisop.json", ["N1"])

    assert result == {"error": "Flow root is not configured"}
