from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[2] / (
    "examples/simple/Soul_Agent/soulrun_aiap/python_tools"
)
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from json_schema_validator import SchemaValidator  # noqa: E402


def engine_self_schema() -> dict:
    schema = json.loads((TOOLS / "schemas/_index.schema.json").read_text(encoding="utf-8"))
    return schema["properties"]["engine_self_status"]


def persistence() -> dict:
    return {
        "phase": "before_work",
        "persisted_at": "2026-09-02T16:00:00+00:00",
        "render_contract_sha256": "a" * 64,
        "provenance_owner": "agent_update_index",
    }


def test_only_legacy_claim_mirror_is_deprecated() -> None:
    schema = engine_self_schema()
    fields = schema["additionalProperties"]["properties"]

    assert schema.get("deprecated", False) is False
    assert schema["readOnly"] is True
    assert fields["node_info_hard_format_claim"]["deprecated"] is True
    assert fields["plan_persistence"].get("deprecated", False) is False
    assert fields["plan_persistence"]["readOnly"] is True
    assert set(fields["plan_persistence"]["required"]) == set(persistence())
    assert "not public delivery" in schema["description"]


@pytest.mark.parametrize("node", ["Router.cache-setup", "Router.execution-summary"])
def test_schema_accepts_tool_owned_begin_record_with_legacy_mirror(node: str) -> None:
    value = {node: {
        "plan_persistence": persistence(),
        "node_info_hard_format_claim": {"rendered": True, "plan_line_count": 9},
    }}
    before = copy.deepcopy(value)

    assert SchemaValidator(engine_self_schema()).validate(value) == []
    assert value == before


@pytest.mark.parametrize("legacy", ["PASS", {}, {"node_info_hard_format_claim": "PASS"}])
def test_schema_retains_legacy_engine_self_shapes(legacy: object) -> None:
    assert SchemaValidator(engine_self_schema()).validate({"Router.match": legacy}) == []


@pytest.mark.parametrize("field", list(persistence()))
def test_schema_rejects_incomplete_begin_record(field: str) -> None:
    value = persistence()
    value.pop(field)

    assert SchemaValidator(engine_self_schema()).validate({
        "Router.cache-setup": {"plan_persistence": value},
    })


@pytest.mark.parametrize("patch", [
    {"phase": "after_work"},
    {"persisted_at": "not-a-date"},
    {"render_contract_sha256": "A" * 64},
    {"render_contract_sha256": "a" * 63},
    {"provenance_owner": "executor"},
    {"public_text": "not stored here"},
])
def test_schema_rejects_invalid_begin_record(patch: dict) -> None:
    value = {**persistence(), **patch}

    assert SchemaValidator(engine_self_schema()).validate({
        "Router.execution-summary": {"plan_persistence": value},
    })
