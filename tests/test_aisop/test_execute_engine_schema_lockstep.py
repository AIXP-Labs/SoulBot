"""Tests for schema/validator lockstep and the read-only bulk cache audit."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

ENGINE_TOOLS = (
    Path(__file__).resolve().parents[2]
    / "examples/simple/Soul_Agent/soulrun_aiap/python_tools"
)
sys.path.insert(0, str(ENGINE_TOOLS))

from audit_existing_caches import audit_cache_root, classify_file  # noqa: E402
from cache_tool_lib import caused_violations, caused_violations_vs_disk  # noqa: E402
from json_schema_validator import SchemaValidator  # noqa: E402

SCHEMA_PATH = ENGINE_TOOLS / "schemas" / "_index.schema.json"


def _schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def _minimal_index(**updates) -> dict:
    payload = {
        "engine_version": "6.19.15",
        "user_message": "test",
        "status": "in_progress",
        "started_at": "2026-09-01T00:00:00+00:00",
        "cache_schema_version": "1.0",
        "trace_id": "schema-test",
    }
    payload.update(updates)
    return payload


def _keyword_sites(node: object, wanted: frozenset) -> int:
    if isinstance(node, dict):
        return sum(
            (1 if key in wanted else 0) + _keyword_sites(value, wanted)
            for key, value in node.items()
        )
    if isinstance(node, list):
        return sum(_keyword_sites(value, wanted) for value in node)
    return 0


_CHECKABLE = frozenset(
    "$ref allOf anyOf const enum exclusiveMaximum exclusiveMinimum items "
    "maxItems maxLength maximum minItems minLength minimum not oneOf pattern "
    "properties required type uniqueItems additionalProperties".split()
)
_STRUCTURAL = frozenset("$defs $id $schema description examples title default".split())

# One violating document per keyword. Grepping the validator source for the keyword
# name proves nothing - "const" appears in schema["const"] even with the branch
# deleted - so each probe must be a document the validator has to reject.
_PROBES: dict = {
    "$ref": ({"$defs": {"d": {"required": ["k"]}}, "$ref": "#/$defs/d"}, {}),
    "allOf": ({"allOf": [{"required": ["k"]}]}, {}),
    "anyOf": ({"anyOf": [{"type": "string"}, {"type": "integer"}]}, {}),
    "const": ({"properties": {"k": {"const": "a"}}}, {"k": "b"}),
    "enum": ({"properties": {"k": {"enum": ["a"]}}}, {"k": "b"}),
    "items": ({"properties": {"k": {"items": {"type": "string"}}}}, {"k": [1]}),
    "maxItems": ({"properties": {"k": {"maxItems": 1}}}, {"k": [1, 2]}),
    "maxLength": ({"properties": {"k": {"maxLength": 1}}}, {"k": "ab"}),
    "maximum": ({"properties": {"k": {"maximum": 1}}}, {"k": 2}),
    "minItems": ({"properties": {"k": {"minItems": 2}}}, {"k": [1]}),
    "minLength": ({"properties": {"k": {"minLength": 2}}}, {"k": "a"}),
    "minimum": ({"properties": {"k": {"minimum": 2}}}, {"k": 1}),
    "not": ({"properties": {"k": {"not": {"type": "string"}}}}, {"k": "a"}),
    "oneOf": ({"oneOf": [{"type": "object"}, {"properties": {}}]}, {}),
    "pattern": ({"properties": {"k": {"pattern": "^a$"}}}, {"k": "b"}),
    "properties": ({"properties": {"k": {"type": "string"}}}, {"k": 1}),
    "required": ({"required": ["k"]}, {}),
    "type": ({"type": "object"}, []),
    "uniqueItems": ({"properties": {"k": {"uniqueItems": True}}}, {"k": [1, 1]}),
    "additionalProperties": (
        {"properties": {"k": {}}, "additionalProperties": False},
        {"j": 1},
    ),
}


def _keywords_used_by_schema() -> set:
    used = set()

    def walk(node: object, in_names: bool = False) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if not in_names and key not in _STRUCTURAL:
                    used.add(key)
                walk(value, in_names=(key in ("properties", "$defs")))
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(_schema())
    return used & _CHECKABLE


def test_every_schema_keyword_has_a_probe():
    # A keyword added to the schema with no probe here would sail past the test
    # below, which is precisely how the gap opened the first time.
    unprobed = sorted(_keywords_used_by_schema() - set(_PROBES))
    assert unprobed == [], f"schema keywords with no capability probe: {unprobed}"


@pytest.mark.parametrize("keyword", sorted(_PROBES))
def test_validator_actually_enforces_each_keyword_the_schema_uses(keyword):
    # v6.5.0's schema was 121 lines and used nothing its validator could not check,
    # so there was no gap to notice. The schema has since grown past 3,000 lines
    # while the validator stood still - that is how ~110 required keys went
    # unenforced without one failing test. This restores the lockstep as a test.
    if keyword not in _keywords_used_by_schema():
        pytest.skip(f"{keyword} unused by the current schema")
    probe_schema, violating = _PROBES[keyword]
    assert SchemaValidator(probe_schema).validate(violating), (
        f"validator silently ignores {keyword}"
    )


def test_oneof_does_not_bypass_sibling_required_or_properties():
    validator = SchemaValidator(
        {
            "type": "object",
            "oneOf": [
                {"properties": {"kind": {"const": "a"}}, "required": ["kind"]},
                {"properties": {"kind": {"const": "b"}}, "required": ["kind"]},
            ],
            "required": ["payload"],
            "properties": {"payload": {"type": "string"}},
        }
    )
    errors = validator.validate({"kind": "a"})
    assert any("missing required key 'payload'" in error for error in errors), errors


def test_local_ref_is_resolved_so_defs_required_keys_are_enforced():
    schema = _schema()
    assert _keyword_sites(schema, frozenset({"$ref"})) > 0, "fixture assumes $ref is used"
    validator = SchemaValidator(schema)
    errors = validator.validate(_minimal_index(active_resume_attempt={}))
    assert any(
        "active_resume_attempt" in error and "missing required key" in error
        for error in errors
    ), errors


def test_resume_pause_reason_is_schema_bound_to_paused_again_status():
    schema = _schema()
    validator = SchemaValidator(schema)
    event = {
        "event_id": "resume_plan_test",
        "sequence": 1,
        "attempt": 1,
        "source_kind": "human_answer",
        "source_id": "ticket_test",
        "node": "CastHexagram",
        "execute_mode": "inline",
        "expected_agent_id": "inline_planned",
        "plan": {
            "node": "CastHexagram",
            "execute_mode": "inline",
            "expected_agent_id": "inline_planned",
            "planned_action": "resume",
            "MUST_render_node_info": "YES",
            "MUST_output_next_node_plan": "YES",
            "report_MUST_align_user_summary": "YES",
            "node_workflow": [
                "① Output NEXT-NODE PLAN and persist to _index",
                "② Execute STRICTLY per NEXT-NODE PLAN",
                "③ Output node info",
            ],
            "RULE": "MUST ALL BE YES",
            "thought_must_use_user_language": "yes",
            "align_axiom_0": "Human Sovereignty and Wellbeing",
        },
        "original_logical_plan_preserved": True,
        "completed_nodes_before_resume": ["Start", "NLU"],
        "engine_claims_before_resume": [],
        "status": "PAUSED_AGAIN",
        "boundary_delivery_status": "UNVERIFIED",
        "persisted_at": "2026-09-01T00:00:00+00:00",
        "provenance_owner": "resume_plan",
        "previous_status": "PERSISTED",
        "paused_again_at": "2026-09-01T00:01:00+00:00",
        "paused_again_reason": "subsequent_hsaw_pause",
    }
    assert validator.validate(_minimal_index(resume_plan_events=[event])) == []
    wrong_status = {**event, "status": "PERSISTED"}
    assert validator.validate(_minimal_index(resume_plan_events=[wrong_status]))
    wrong_reason = {**event, "paused_again_reason": "model_guess"}
    assert validator.validate(_minimal_index(resume_plan_events=[wrong_reason]))

    retired = {
        **event,
        "status": "RETIRED",
        "previous_status": "PAUSED_AGAIN",
        "retired_at": "2026-09-01T00:02:00+00:00",
        "retired_reason": "run_terminal:COMPLETED",
    }
    retired.pop("paused_again_at")
    retired.pop("paused_again_reason")
    assert validator.validate(
        _minimal_index(active_resume_attempt=retired, resume_plan_events=[retired])
    ) == []
    retired_without_lineage = dict(retired)
    retired_without_lineage.pop("previous_status")
    assert validator.validate(
        _minimal_index(active_resume_attempt=retired_without_lineage)
    )


def test_functional_status_alias_is_forbidden_in_engine_cache():
    validator = SchemaValidator(_schema())
    assert validator.validate(_minimal_index(functional_execution_status="PASS")) == []
    assert validator.validate(_minimal_index(functional_status="PASS"))


def test_const_is_enforced_and_not_confused_with_booleans():
    validator = SchemaValidator(
        {"type": "object", "properties": {"owner": {"const": "checkpoint_recovery"}}}
    )
    assert validator.validate({"owner": "checkpoint_recovery"}) == []
    assert any("const violation" in error for error in validator.validate({"owner": "x"}))
    boolean = SchemaValidator({"properties": {"flag": {"const": 1}}})
    assert any("const violation" in error for error in boolean.validate({"flag": True}))


def test_cyclic_ref_terminates_instead_of_recursing():
    validator = SchemaValidator(
        {"$defs": {"loop": {"$ref": "#/$defs/loop"}}, "$ref": "#/$defs/loop"}
    )
    assert validator.validate({"anything": 1}) == []


def test_caused_violations_reports_only_what_the_change_introduced():
    schema_type = "_index"
    before = {"pending_human_choice": {"options": [{"index": 0}]}}
    after = {**before, "delivery_observation": {"observer": "x"}}
    inherited_only = caused_violations(before, before, schema_type)
    assert inherited_only == []
    caused = caused_violations(before, after, schema_type)
    assert all("pending_human_choice" not in error for error in caused), caused


def test_caused_violations_vs_disk_still_fails_on_a_tools_own_violation(tmp_path):
    index_path = tmp_path / "_index.json"
    index_path.write_text(json.dumps({"agent_id": "a"}), encoding="utf-8")
    clean = caused_violations_vs_disk(index_path, {"agent_id": "a"})
    assert clean == []
    broken = caused_violations_vs_disk(
        index_path, {"agent_id": "a", "delivery_observation": {"observer": 17}}
    )
    assert broken, "a violation the caller introduced must still be reported"
    assert all("delivery_observation" in error for error in broken), broken


def test_bulk_cache_audit_writes_nothing(tmp_path):
    # The whole point of restoring this tool is that it is safe to point at real
    # caches, including invalid ones. If it ever wrote, it would be destroying the
    # very divergence it exists to describe.
    cache_root = tmp_path / ".execution_cache"
    (cache_root / "1").mkdir(parents=True)
    (cache_root / "1" / "_index.json").write_text(
        json.dumps({"delivery_observation": {"public_progress_language": {}}}),
        encoding="utf-8",
    )
    (cache_root / "1" / "conversation_context.json").write_text("{}", encoding="utf-8")
    (cache_root / "1" / "prog.Start.json").write_text("{}", encoding="utf-8")

    def fingerprint() -> dict:
        return {
            str(path): (
                path.stat().st_mtime_ns,
                hashlib.sha256(path.read_bytes()).hexdigest(),
            )
            for path in sorted(cache_root.rglob("*"))
            if path.is_file()
        }

    before = fingerprint()
    stats = audit_cache_root(cache_root)
    assert fingerprint() == before, "audit must be read-only"
    assert stats["total"] == 3
    assert stats["invalid_json"] == 0
    assert stats["by_schema"]["_index"]["schema_violation"] == 1
    assert stats["worst_files"][0]["file"].endswith("_index.json")


@pytest.mark.parametrize(
    "name, expected",
    [
        ("_index.json", "_index"),
        ("conversation_context.json", "conversation_context"),
        ("prog.Start.json", "node_cache"),
        ("_recovery_state.json", None),
        ("nihil_scan_results.json", None),
    ],
)
def test_audit_classifies_cache_files_without_touching_engine_state(name, expected):
    assert classify_file(Path("x") / name) == expected
