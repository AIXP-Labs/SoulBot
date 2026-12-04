"""Outer-only public execution and parent-owned subflow regressions."""

from __future__ import annotations

import importlib.util
import hashlib
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
TOOLS = ENGINE / "python_tools"
TEMPLATE = ROOT / "src/soulbot/templates/basic/soulrun_aiap"
CREATOR = (
    ROOT
    / "examples/simple/Soul_Agent/aiap/"
    "soulbot_aiap_creator_evolution_aiap/main.aisop.json"
)
sys.path.insert(0, str(TOOLS))

from node_identity import outer_plan_coordinate  # noqa: E402

CREATOR_OUTER_NODES = [
    "Start",
    "NLU",
    "PipelineEntry",
    "PipelineStart",
    "DependencyCheck",
    "Research1",
    "ProtocolAlign",
    "EvolveStep",
    "Generate1",
    "Research2",
    "ModifyStep",
    "Generate2",
    "QualityGate",
    "Research3",
    "NihilDensityStep",
    "ValidateStep",
    "SimulateStep",
    "PostSimulateGate",
    "ObservabilityStep",
    "ReviewPresent",
    "ReviewFinalize",
]


def load_tool(module_name: str, filename: str):
    spec = importlib.util.spec_from_file_location(module_name, TOOLS / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_index(
    cache_dir: Path,
    target: Path,
    *,
    aiap_name: str = "demo",
    engine_version: str = "6.16.0",
) -> None:
    payload = {
        "engine_version": engine_version,
        "status": "in_progress",
        "pipeline_state": "RUNNING",
        "started_at": "2026-08-01T00:00:00+00:00",
        "cache_schema_version": "1.0",
        "trace_id": "outer-jit-test",
        "target": str(target),
        "entry_path": str(target),
        "aiap_name": aiap_name,
        "package_name": aiap_name,
        "loading_mode": "node",
        "user_language": "en",
        "user_message": "execute the selected workflow",
        "nodes_status": {},
    }
    (cache_dir / "_index.json").write_text(json.dumps(payload), encoding="utf-8")


def test_creator_outer_jit_catalog_is_21_nodes_without_descendant_expansion(
    tmp_path: Path,
) -> None:
    planner = load_tool("outer_jit_catalog", "generate_dispatch_plan.py")
    write_index(
        tmp_path,
        CREATOR,
        aiap_name="soulbot_aiap_creator_evolution",
        engine_version="6.21.14",
    )

    result = planner.initialize_outer_jit(
        CREATOR,
        tmp_path,
        CREATOR_OUTER_NODES,
        execution_policy="declared",
    )
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    assert result["status"] == "ok", result
    assert result["execution_strategy"] == "outer_jit_subflow_v1"
    assert result["outer_node_count"] == 21
    assert result["inline_declared"] == 3
    assert result["agent_declared"] == 18
    assert index["execution_strategy"] == "outer_jit_subflow_v1"
    assert index["nodes_in_path"] == CREATOR_OUTER_NODES
    assert index["outer_workflow_catalog"]["logical_node_count"] == 21
    assert index["outer_workflow_catalog"]["inline_declared"] == 3
    assert index["outer_workflow_catalog"]["agent_declared"] == 18
    assert index["selected_outer_occurrences"] == []
    assert index["outer_execution_ledger"] == []
    assert index["dispatch_plan"] == {}
    assert index["dispatch_accounting"]["internal_inline_steps"] == 0
    assert index["dispatch_accounting"]["sub_subagent_spawns"] == 0
    assert not any("research." in node for node in index["nodes_in_path"])


def test_reentry_keeps_base_logical_coordinate_and_exposes_visit() -> None:
    index = {
        "outer_workflow_catalog": {
            "logical_node_count": 6,
            "nodes": [
                {"occurrence_id": "Start", "logical_node": "Start", "ordinal": 1},
                {
                    "occurrence_id": "CastHexagram",
                    "logical_node": "CastHexagram",
                    "ordinal": 3,
                },
            ],
        }
    }

    assert outer_plan_coordinate(index, "CastHexagram") == (3, 6, 1)
    assert outer_plan_coordinate(index, "CastHexagram__visit__2") == (3, 6, 2)


def test_outer_jit_prepares_only_the_reached_outer_occurrence(tmp_path: Path) -> None:
    planner = load_tool("outer_jit_prepare", "generate_dispatch_plan.py")
    write_index(
        tmp_path,
        CREATOR,
        aiap_name="soulbot_aiap_creator_evolution",
        engine_version="6.21.14",
    )
    initialized = planner.initialize_outer_jit(
        CREATOR,
        tmp_path,
        CREATOR_OUTER_NODES,
        execution_policy="declared",
    )
    assert initialized["status"] == "ok", initialized

    prepared = planner.prepare_outer_occurrence(CREATOR, tmp_path, "Start")
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    assert prepared["status"] == "ok", prepared
    assert index["selected_outer_occurrences"] == ["Start"]
    assert list(index["dispatch_plan"]) == ["Start"]
    assert index["dispatch_plan"]["Start"] == {
        "execute_mode": "inline",
        "execution_scope": "outer",
        "expected_agent_id": "inline_planned",
    }
    assert index.get("current_outer_occurrence") is None
    assert index.get("current_node") is None
    assert index["outer_execution_ledger"][0]["occurrence_id"] == "Start"
    assert index["outer_execution_ledger"][0]["status"] == "PLANNED"


def _outer_plan(
    node: str, position: int, total: int, *, visit: int | None = None
) -> dict:
    plan = {
        "node": node,
        "execute_mode": "inline",
        "expected_agent_id": "inline_planned",
        "planned_action": f"Execute {node} from the selected flow.",
        "MUST_render_node_info": "YES",
        "MUST_output_next_node_plan": "YES",
        "report_MUST_align_user_summary": "YES",
        "node_workflow": [
            "① Output NEXT-NODE PLAN and persist to _index",
            "② Execute STRICTLY per NEXT-NODE PLAN",
            "③ Output node info",
        ],
        "RULE": "MUST ALL BE YES",
        "position": position,
        "total": total,
        "User_Language": "English",
        "Thought_Output_MUST_USE": "English",
        "align_axiom_0": "Human Sovereignty and Wellbeing",
    }
    if visit is not None:
        plan["visit"] = visit
    return plan


def test_outer_jit_plan_is_the_only_start_transition_and_uses_stable_catalog(
    tmp_path: Path,
) -> None:
    planner = load_tool("outer_jit_prepare_stable", "generate_dispatch_plan.py")
    updater = load_tool("outer_jit_plan_stable", "agent_update_index.py")
    write_index(tmp_path, CREATOR, aiap_name="soulbot_aiap_creator_evolution")
    initialized = planner.initialize_outer_jit(
        CREATOR,
        tmp_path,
        CREATOR_OUTER_NODES,
        execution_policy="declared",
    )
    assert initialized["status"] == "ok", initialized

    prepared_index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    prepared_index["engine_version"] = "6.21.14"
    prepared_index["expected_engine_self_claims"] = ["Router.execution-summary"]
    (tmp_path / "_index.json").write_text(json.dumps(prepared_index), encoding="utf-8")

    prepared = planner.prepare_outer_occurrence(CREATOR, tmp_path, "Start")
    assert prepared["status"] == "ok", prepared
    blocked = planner.prepare_outer_occurrence(CREATOR, tmp_path, "NLU")
    assert blocked["status"] == "error", blocked
    assert "OUTER_OCCURRENCE_PREVIOUS_NOT_CLOSED" in " ".join(blocked["errors"])

    prepared_index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    assert prepared_index.get("current_node") is None
    assert prepared_index.get("current_outer_occurrence") is None

    wrong = updater.persist_next_node_plan(
        tmp_path,
        _outer_plan("Start", 1, 1),
    )
    assert wrong["status"] == "error"
    assert "PLAN_PATH_COORDINATE_MISMATCH" in " ".join(wrong["errors"])

    persisted = updater.persist_next_node_plan(
        tmp_path,
        _outer_plan("Start", 1, len(CREATOR_OUTER_NODES)),
    )
    assert persisted["status"] == "ok", persisted
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    assert index["current_node"] == "Start"
    assert index["current_outer_occurrence"] == "Start"
    assert index["outer_execution_ledger"][0]["status"] == "RUNNING"
    assert index["outer_execution_ledger"][0]["started_at"] == persisted["persisted_at"]


def _write_router_branch_fixture(tmp_path: Path) -> Path:
    # cache/260 shape (doc 327): NLU.step2 narrates the Convert router branch;
    # the lexeme describes another node's behavior, not NLU's own delegation.
    target = tmp_path / "main.aisop.json"
    child = tmp_path / "convert.aisop.json"
    target.write_text(
        json.dumps(
            [
                {"role": "system", "content": {"version": "1.0.0"}},
                {
                    "role": "user",
                    "content": {
                        "aisop": {
                            "main": "graph TD\nNLU[NLU] --> endNode((End))"
                        },
                        "functions": {
                            "NLU": {
                                "execute_mode": "inline",
                                "step1": "Classify the user intent.",
                                "step2": (
                                    "Route by intent: Modify -> ModifyPipeline; "
                                    "Convert -> delegate to convert.aisop.json"
                                ),
                            }
                        },
                    },
                },
            ]
        ),
        encoding="utf-8",
    )
    child.write_text(
        json.dumps(
            [
                {"role": "system", "content": {"version": "1.0.0"}},
                {
                    "role": "user",
                    "content": {
                        "aisop": {"main": "graph TD\nStart[Start] --> endNode((End))"},
                        "functions": {"Start": {"step1": "Convert with a real tool."}},
                    },
                },
            ]
        ),
        encoding="utf-8",
    )
    return target


def _set_index_intent(cache_dir: Path, intent: str) -> None:
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["intent"] = intent
    index_path.write_text(json.dumps(index), encoding="utf-8")


def test_prepare_filters_router_branch_delegates_once_intent_has_landed(
    tmp_path: Path,
) -> None:
    planner = load_tool("outer_jit_rescan_fresh", "generate_dispatch_plan.py")
    target = _write_router_branch_fixture(tmp_path)
    write_index(tmp_path, target)
    initialized = planner.initialize_outer_jit(
        target, tmp_path, ["NLU"], execution_policy="declared"
    )
    assert initialized["status"] == "ok", initialized
    catalog = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))[
        "outer_workflow_catalog"
    ]["nodes"]
    assert catalog[0]["delegates"], "intent-blind init must bake the narrative"

    _set_index_intent(tmp_path, "Modify")
    prepared = planner.prepare_outer_occurrence(target, tmp_path, "NLU")
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    assert prepared["status"] == "ok", prepared
    assert prepared["delegates_rescan"]["dropped"] == [
        "delegate to convert.aisop.json"
    ]
    assert "delegates" not in index["dispatch_plan"]["NLU"]


def test_idempotent_prepare_repairs_stale_router_branch_delegates(
    tmp_path: Path,
) -> None:
    # cache/260 replay: the occurrence was prepared before NLU produced the
    # intent; the re-visit must repair the baked entry instead of freezing.
    planner = load_tool("outer_jit_rescan_idempotent", "generate_dispatch_plan.py")
    writer = load_tool("outer_jit_rescan_writer", "agent_write_node_cache.py")
    target = _write_router_branch_fixture(tmp_path)
    write_index(tmp_path, target)
    initialized = planner.initialize_outer_jit(
        target, tmp_path, ["NLU"], execution_policy="declared"
    )
    assert initialized["status"] == "ok", initialized
    first = planner.prepare_outer_occurrence(target, tmp_path, "NLU")
    assert first["status"] == "ok", first
    assert first["dispatch"]["delegates"], "unknown intent keeps the baked entry"
    assert writer._requires_delegation_trace(tmp_path, "NLU") is True
    revision_before = json.loads(
        (tmp_path / "_index.json").read_text(encoding="utf-8")
    )["state_revision"]

    _set_index_intent(tmp_path, "Modify")
    second = planner.prepare_outer_occurrence(target, tmp_path, "NLU")
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))

    assert second["status"] == "ok", second
    assert second["idempotent"] is True
    assert second["delegates_rescan"]["dropped"] == [
        "delegate to convert.aisop.json"
    ]
    assert "delegates" not in index["dispatch_plan"]["NLU"]
    assert index["state_revision"] == revision_before + 1
    assert writer._requires_delegation_trace(tmp_path, "NLU") is False


def test_prepare_keeps_baked_delegates_while_intent_is_unknown(
    tmp_path: Path,
) -> None:
    planner = load_tool("outer_jit_rescan_conservative", "generate_dispatch_plan.py")
    target = _write_router_branch_fixture(tmp_path)
    write_index(tmp_path, target)
    initialized = planner.initialize_outer_jit(
        target, tmp_path, ["NLU"], execution_policy="declared"
    )
    assert initialized["status"] == "ok", initialized

    first = planner.prepare_outer_occurrence(target, tmp_path, "NLU")
    second = planner.prepare_outer_occurrence(target, tmp_path, "NLU")

    assert first["status"] == "ok", first
    assert "delegates_rescan" not in first
    assert first["dispatch"]["delegates"][0]["lexeme"] == (
        "delegate to convert.aisop.json"
    )
    assert second["idempotent"] is True
    assert "delegates_rescan" not in second
    assert second["dispatch"]["delegates"][0]["lexeme"] == (
        "delegate to convert.aisop.json"
    )


def _write_delegating_fixture(tmp_path: Path) -> tuple[Path, Path]:
    target = tmp_path / "main.aisop.json"
    child = tmp_path / "analysis.aisop.json"
    target.write_text(
        json.dumps(
            [
                {"role": "system", "content": {"version": "1.0.0"}},
                {
                    "role": "user",
                    "content": {
                        "aisop": {
                            "main": "graph TD\nParent[Parent] --> endNode((End))"
                        },
                        "functions": {
                            "Parent": {
                                "execute_mode": "agent",
                                "step1": "Delegate to analysis.aisop.json.",
                            }
                        },
                    },
                },
            ]
        ),
        encoding="utf-8",
    )
    child.write_text(
        json.dumps(
            [
                {"role": "system", "content": {"version": "1.0.0"}},
                {
                    "role": "user",
                    "content": {
                        "aisop": {"main": "graph TD\nStart[Start] --> endNode((End))"},
                        "functions": {"Start": {"step1": "Analyze with a real tool."}},
                    },
                },
            ]
        ),
        encoding="utf-8",
    )
    return target, child


def _prepare_private_subflow_parent(tmp_path: Path) -> tuple[Path, Path]:
    planner = load_tool("outer_jit_subflow_planner", "generate_dispatch_plan.py")
    target, child = _write_delegating_fixture(tmp_path)
    write_index(tmp_path, target)
    initialized = planner.initialize_outer_jit(
        target, tmp_path, ["Parent"], execution_policy="declared"
    )
    assert initialized["status"] == "ok", initialized
    prepared = planner.prepare_outer_occurrence(target, tmp_path, "Parent")
    assert prepared["status"] == "ok", prepared

    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["dispatch_plan"]["Parent"]["expected_agent_id"] = "auto-a1b2c3d4"
    index["nodes_status"]["Parent"] = {
        "next_node_plan": {
            "node": "Parent",
            "execute_mode": "agent",
            "expected_agent_id": "auto-a1b2c3d4",
            "planned_action": "Execute Parent from the selected flow",
            "MUST_render_node_info": "YES",
            "MUST_output_next_node_plan": "YES",
            "report_MUST_align_user_summary": "YES",
            "node_workflow": [
                "① Output NEXT-NODE PLAN and persist to _index",
                "② Execute STRICTLY per NEXT-NODE PLAN",
                "③ Output node info",
            ],
            "RULE": "MUST ALL BE YES",
        },
        "next_node_plan_persistence": {
            "phase": "before_execution",
            "persisted_at": "2026-08-01T00:00:00+00:00",
            "provenance_owner": "agent_update_index",
            "dispatch_bound": True,
        },
    }
    index_path.write_text(json.dumps(index), encoding="utf-8")
    return child, index_path


def _internal_step(occurrence_id: str, *, tool_calls: int, **extra) -> dict[str, object]:
    """An internal step carries what an outer node carries (v6.20.0 strict alignment).

    Identity (cache_kind/aiap_name/executor_id/trace_id/execute_mode/order) is filled by
    the writer from _index.json, so a caller that forges it would be rejected, not obeyed.
    """
    step: dict[str, object] = {
        "occurrence_id": occurrence_id,
        "status": "PASS",
        "completed": True,
        "tool_calls": tool_calls,
        "output": f"{occurrence_id} produced its findings for the next step.",
        "user_summary": f"{occurrence_id} ran and recorded what it did.",
        "user_messages": [],
        "modifications": [],
        "steps_done": ["step1"],
        "steps_remaining": [],
    }
    step.update(extra)
    return step


def _private_subflow_payload(child: Path) -> dict[str, object]:
    return {
        "status": "PASS",
        "completed": True,
        "output": "analysis completed",
        "tool_calls": 3,
        "modifications": [],
        "user_summary": "The parent and its internal analysis completed.",
        "user_messages": [],
        "execute_mode": "agent",
        "agent_id": "auto-a1b2c3d4",
        "steps_done": ["step1"],
        "steps_remaining": [],
        "sub_delegation_trace": {
            "node": "Parent",
            "delegations": [
                {
                    "resolved_module_path": str(child),
                    "nodes_walked": ["analysis.Start"],
                    "reached_terminal": True,
                    "subflow_tool_calls": 2,
                    "steps": [_internal_step("analysis.Start", tool_calls=2)],
                }
            ],
        },
    }


def _materialize_private_subflow(tmp_path: Path) -> dict[str, object]:
    writer = load_tool("outer_jit_subflow_writer", "agent_write_node_cache.py")
    child, index_path = _prepare_private_subflow_parent(tmp_path)
    payload = _private_subflow_payload(child)
    result = writer.write_node_cache(tmp_path, "demo", "Parent", payload)
    index = json.loads(index_path.read_text(encoding="utf-8"))
    parent_path = tmp_path / "demo.Parent.json"
    parent = json.loads(parent_path.read_text(encoding="utf-8"))
    trace_ref = parent["subflow_manifest_ref"]
    trace_path = tmp_path / trace_ref["path"]
    trace = json.loads(trace_path.read_text(encoding="utf-8"))
    sub_paths = [tmp_path / entry["path"] for entry in trace["entries"]]

    return {
        "result": result,
        "index": index,
        "index_path": index_path,
        "parent": parent,
        "parent_path": parent_path,
        "trace": trace,
        "trace_ref": trace_ref,
        "trace_path": trace_path,
        "sub_paths": sub_paths,
    }


def test_v62115_terminal_truth_counts_outer_and_verified_internal_statuses(
    tmp_path: Path,
) -> None:
    updater = load_tool("v62115_terminal_status_truth", "agent_update_index.py")
    fixture = _materialize_private_subflow(tmp_path)
    index = fixture["index"]
    index["engine_version"] = "6.21.15"

    truth = updater._build_terminal_summary_truth(index, tmp_path)

    assert truth["outer_node_status_counts"] == {
        "status": "PASS",
        "total": 1,
        "PASS": 1,
        "DEGRADED": 0,
        "PARTIAL": 0,
        "FAIL": 0,
        "ABORTED": 0,
        "provenance_owner": "agent_update_index",
    }
    assert truth["internal_node_status_counts"] == {
        "status": "PASS",
        "total": 1,
        "PASS": 1,
        "DEGRADED": 0,
        "PARTIAL": 0,
        "FAIL": 0,
        "ABORTED": 0,
        "manifest_parents": 1,
        "invalid_parents": [],
        "provenance_owner": "agent_update_index",
    }


def test_v62115_terminal_truth_exposes_an_internal_degraded_step(
    tmp_path: Path,
) -> None:
    updater = load_tool("v62115_terminal_degraded_truth", "agent_update_index.py")
    fixture = _materialize_private_subflow(tmp_path)
    child_path = fixture["sub_paths"][0]
    child = json.loads(child_path.read_text(encoding="utf-8"))
    child["status"] = "DEGRADED"
    child_path.write_text(json.dumps(child, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    manifest_path = fixture["trace_path"]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["entries"][0]["status"] = "DEGRADED"
    manifest["entries"][0]["sha256"] = hashlib.sha256(child_path.read_bytes()).hexdigest()
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    manifest_hash = hashlib.sha256(manifest_path.read_bytes()).hexdigest()

    index = fixture["index"]
    index["engine_version"] = "6.21.15"
    index["nodes_status"]["Parent"]["subflow_manifest_ref"]["sha256"] = manifest_hash

    truth = updater._build_terminal_summary_truth(index, tmp_path)

    assert truth["outer_node_status_counts"]["PASS"] == 1
    assert truth["internal_node_status_counts"]["status"] == "PASS"
    assert truth["internal_node_status_counts"]["PASS"] == 0
    assert truth["internal_node_status_counts"]["DEGRADED"] == 1


def test_v62115_terminal_truth_marks_no_internal_subflow_not_applicable() -> None:
    updater = load_tool("v62115_terminal_no_subflow_truth", "agent_update_index.py")
    index = {
        "engine_version": "6.21.15",
        "nodes_in_path": ["Start"],
        "nodes_status": {"Start": {"status": "PASS", "completed": True}},
        "execution_metrics": {
            "logical_node_tool_calls": 0,
            "physical_provider_tool_calls": None,
        },
    }

    truth = updater._build_terminal_summary_truth(index)

    assert truth["internal_node_status_counts"]["status"] == "NOT_APPLICABLE"
    assert truth["internal_node_status_counts"]["total"] == 0


def test_cache371_internal_degradation_is_machine_reproducible() -> None:
    updater = load_tool("v62115_cache371_status_replay", "agent_update_index.py")
    cache_dir = ENGINE / ".execution_cache" / "371"
    index = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))

    outer, internal = updater._terminal_node_status_projections(index, cache_dir)

    assert outer["total"] == 7 and outer["PASS"] == 7
    assert internal["status"] == "PASS"
    assert internal["total"] == 8
    assert internal["PASS"] == 7
    assert internal["DEGRADED"] == 1


def test_parent_writer_materializes_private_subflow_cache(tmp_path: Path) -> None:
    fixture = _materialize_private_subflow(tmp_path)
    result = fixture["result"]
    index = fixture["index"]
    trace = fixture["trace"]
    trace_ref = fixture["trace_ref"]
    trace_path = fixture["trace_path"]

    assert result["status"] == "ok", result
    assert trace_path.is_file()
    assert trace_path.parent.name == "_Parent"  # doc 278 layout law
    assert trace["schema_version"] == "subflow_manifest_v1"
    assert trace["parent_occurrence"] == "Parent"
    assert trace["executor_id"] == "auto-a1b2c3d4"
    assert trace["status"] == "PASS"
    sub_doc = json.loads(fixture["sub_paths"][0].read_text(encoding="utf-8"))
    assert fixture["sub_paths"][0].name == "analysis.Start.json"
    # v6.20.0 strict alignment: the discriminator is cache_kind, the same word a node
    # cache uses, and identity is tool-filled rather than restated by the executor.
    assert sub_doc["cache_kind"] == "sub_node"
    assert sub_doc["schema_version"] == "sub_node_cache_v2"
    assert sub_doc["executor_id"] == "auto-a1b2c3d4"
    assert sub_doc["execute_mode"] == "inline"
    assert sub_doc["aiap_name"] == "demo"
    assert sub_doc["occurrence_id"] == "analysis.Start"
    assert sub_doc["parent_chain"] == ["Parent"]
    assert sub_doc["order"] == 0
    assert trace["entries"][0]["sha256"] == __import__("hashlib").sha256(
        fixture["sub_paths"][0].read_bytes()
    ).hexdigest()
    assert trace_ref["sha256"] == result["subflow_manifest"]["sha256"]
    assert index["nodes_status"]["Parent"]["subflow_manifest_ref"] == trace_ref
    assert index["dispatch_accounting"]["internal_inline_steps"] == 1
    assert index["dispatch_accounting"]["sub_subagent_spawns"] == 0
    assert "analysis.Start" not in index["nodes_in_path"]
    assert "analysis.Start" not in index["dispatch_plan"]


def test_parent_writer_rejects_subflow_without_per_step_evidence(
    tmp_path: Path,
) -> None:
    writer = load_tool("outer_jit_subflow_writer_no_steps", "agent_write_node_cache.py")
    child, _ = _prepare_private_subflow_parent(tmp_path)
    payload = _private_subflow_payload(child)
    del payload["sub_delegation_trace"]["delegations"][0]["steps"]

    result = writer.write_node_cache(tmp_path, "demo", "Parent", payload)

    assert result["status"] == "error"
    assert any("STEP" in error and "EVIDENCE" in error for error in result["errors"])


def test_outer_jit_prepare_render_accepts_hash_bound_terminal_trace(
    tmp_path: Path,
) -> None:
    _materialize_private_subflow(tmp_path)
    updater = load_tool("outer_jit_render_ready", "agent_update_index.py")

    result = updater.prepare_node_render(tmp_path, "Parent")

    assert result["status"] == "ok", result
    assert result["readiness"]["status"] == "READY"


def test_outer_jit_prepare_render_rejects_missing_private_trace(tmp_path: Path) -> None:
    fixture = _materialize_private_subflow(tmp_path)
    updater = load_tool("outer_jit_render_missing", "agent_update_index.py")
    fixture["trace_path"].unlink()

    result = updater.prepare_node_render(tmp_path, "Parent")

    assert result["status"] == "error"
    assert "NODE_RENDER_SUBFLOW_MANIFEST_MISSING" in result["errors"][0]


def test_outer_jit_prepare_render_rejects_private_trace_hash_mismatch(
    tmp_path: Path,
) -> None:
    fixture = _materialize_private_subflow(tmp_path)
    updater = load_tool("outer_jit_render_hash", "agent_update_index.py")
    trace_path = fixture["trace_path"]
    trace_path.write_bytes(trace_path.read_bytes() + b"\n")

    result = updater.prepare_node_render(tmp_path, "Parent")

    assert result["status"] == "error"
    assert result["errors"] == ["NODE_RENDER_SUBFLOW_MANIFEST_HASH_MISMATCH"]


def test_outer_jit_prepare_render_rejects_private_trace_path_escape(
    tmp_path: Path,
) -> None:
    fixture = _materialize_private_subflow(tmp_path)
    updater = load_tool("outer_jit_render_escape", "agent_update_index.py")
    outside = tmp_path.parent / f"{tmp_path.name}-outside.json"
    outside.write_text("{}", encoding="utf-8")
    escaped_ref = {
        "path": f"../{outside.name}",
        "sha256": hashlib.sha256(outside.read_bytes()).hexdigest(),
    }
    index = json.loads(fixture["index_path"].read_text(encoding="utf-8"))
    parent = json.loads(fixture["parent_path"].read_text(encoding="utf-8"))
    escaped_ref["schema_version"] = "subflow_manifest_v1"
    index["nodes_status"]["Parent"]["subflow_manifest_ref"] = escaped_ref
    parent["subflow_manifest_ref"] = escaped_ref
    fixture["index_path"].write_text(json.dumps(index), encoding="utf-8")
    fixture["parent_path"].write_text(json.dumps(parent), encoding="utf-8")

    result = updater.prepare_node_render(tmp_path, "Parent")

    assert result["status"] == "error"
    assert "NODE_RENDER_SUBFLOW_REF_ESCAPE" in result["errors"][0]


def test_outer_jit_prepare_render_rejects_nonterminal_private_trace(
    tmp_path: Path,
) -> None:
    fixture = _materialize_private_subflow(tmp_path)
    updater = load_tool("outer_jit_render_nonterminal", "agent_update_index.py")
    trace = fixture["trace"]
    trace["status"] = "PARTIAL"
    trace["completed"] = False
    trace_path = fixture["trace_path"]
    trace_path.write_text(json.dumps(trace), encoding="utf-8")
    revised_ref = {
        "path": fixture["trace_ref"]["path"],
        "sha256": hashlib.sha256(trace_path.read_bytes()).hexdigest(),
        "schema_version": "subflow_manifest_v1",
    }
    index = json.loads(fixture["index_path"].read_text(encoding="utf-8"))
    parent = json.loads(fixture["parent_path"].read_text(encoding="utf-8"))
    index["nodes_status"]["Parent"]["subflow_manifest_ref"] = revised_ref
    parent["subflow_manifest_ref"] = revised_ref
    fixture["index_path"].write_text(json.dumps(index), encoding="utf-8")
    fixture["parent_path"].write_text(json.dumps(parent), encoding="utf-8")

    result = updater.prepare_node_render(tmp_path, "Parent")

    assert result["status"] == "error"
    assert result["errors"] == ["NODE_RENDER_SUBFLOW_MANIFEST_NOT_TERMINAL"]


def test_current_contract_has_no_public_dispatch_plan_block() -> None:
    contract = json.loads((ENGINE / "render_contract.json").read_text(encoding="utf-8"))
    engine_self = contract["engine_self"]

    assert "program_exec_node_mode_next_node_plan" not in engine_self
    assert "programExec.dispatch-plan" not in engine_self["blocks"]
    assert engine_self["blocks"]["Router.cache-setup"]["next"] == "first outer node"
    assert "dispatch-plan" not in engine_self["plan_rule"]


def test_outer_jit_runtime_and_template_are_byte_identical() -> None:
    for name in (
        "main.aisop.json",
        "normal_engine.aisop.json",
        "node_engine.aisop.json",
        "agent_engine.aisop.json",
        "render_contract.json",
        "runtime_contract.json",
        "python_tools/generate_dispatch_plan.py",
        "python_tools/agent_write_node_cache.py",
    ):
        assert (ENGINE / name).read_bytes() == (TEMPLATE / name).read_bytes()


def test_writer_rejects_tool_call_reconciliation_mismatch(tmp_path: Path) -> None:
    # doc 277: declared subflow_tool_calls must equal the steps' sum - the
    # corpus already held one silent historical mismatch (cache/120, 21 vs 17).
    writer = load_tool("outer_jit_strict_recon", "agent_write_node_cache.py")
    child, _ = _prepare_private_subflow_parent(tmp_path)
    payload = _private_subflow_payload(child)
    payload["sub_delegation_trace"]["delegations"][0]["subflow_tool_calls"] = 99

    result = writer.write_node_cache(tmp_path, "demo", "Parent", payload)

    assert result["status"] == "error"
    assert any("SUBFLOW_TOOL_CALLS_MISMATCH" in e for e in result["errors"])


def test_writer_rejects_step_missing_core_invariants(tmp_path: Path) -> None:
    writer = load_tool("outer_jit_strict_schema", "agent_write_node_cache.py")
    child, _ = _prepare_private_subflow_parent(tmp_path)
    payload = _private_subflow_payload(child)
    del payload["sub_delegation_trace"]["delegations"][0]["steps"][0]["tool_calls"]

    result = writer.write_node_cache(tmp_path, "demo", "Parent", payload)

    assert result["status"] == "error"


def test_render_gate_rejects_schema_broken_persisted_trace(tmp_path: Path) -> None:
    import hashlib as _hashlib

    fixture = _materialize_private_subflow(tmp_path)
    trace_path = fixture["trace_path"]
    doc = json.loads(trace_path.read_text(encoding="utf-8"))
    doc["total_tool_calls"] = 42  # break the manifest accounting identity
    trace_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    new_hash = _hashlib.sha256(trace_path.read_bytes()).hexdigest()
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_status"]["Parent"]["subflow_manifest_ref"]["sha256"] = new_hash
    cache_path = tmp_path / "demo.Parent.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8"))
    cache["subflow_manifest_ref"]["sha256"] = new_hash
    cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    update = load_tool("outer_jit_strict_render", "agent_update_index.py")

    result = update.prepare_node_render(tmp_path, "Parent")

    assert result["status"] == "error"
    assert any("NODE_RENDER_SUBFLOW_TOOL_CALLS_MISMATCH" in e for e in result["errors"])


def test_audit_classifies_subflow_traces(tmp_path: Path) -> None:
    audit = load_tool("outer_jit_strict_audit", "audit_existing_caches.py")
    _materialize_private_subflow(tmp_path)

    report = audit.audit_cache_root(tmp_path)

    manifest_bucket = report["by_schema"].get("subflow_manifest")
    sub_bucket = report["by_schema"].get("sub_node_cache")
    assert manifest_bucket and manifest_bucket["total"] == 1 and manifest_bucket["valid"] == 1
    assert sub_bucket and sub_bucket["total"] == 1 and sub_bucket["valid"] == 1


def _step(occurrence: str, tool_calls: int = 0, **extra) -> dict:
    return _internal_step(occurrence, tool_calls=tool_calls, **extra)


def test_per_step_write_lands_before_the_parent_finishes(tmp_path: Path) -> None:
    # doc 278 P2: each internal step persists as it finishes, so a crash mid
    # subflow leaves the finished steps on disk instead of nothing.
    writer = load_tool("p2_step_writer", "agent_write_node_cache.py")
    _prepare_private_subflow_parent(tmp_path)

    first = writer.write_sub_node_step(tmp_path, ["Parent"], _step("analysis.Start"))
    second = writer.write_sub_node_step(tmp_path, ["Parent"], _step("analysis.Fetch", 3))

    assert first["status"] == "ok" and second["status"] == "ok", (first, second)
    assert first["order"] == 0 and second["order"] == 1
    landed = sorted(p.name for p in (tmp_path / "_Parent").glob("*.json"))
    assert landed == ["analysis.Fetch.json", "analysis.Start.json"]
    doc = json.loads((tmp_path / "_Parent" / "analysis.Fetch.json").read_text(encoding="utf-8"))
    assert doc["cache_kind"] == "sub_node"
    assert doc["parent_chain"] == ["Parent"]
    assert doc["tool_calls"] == 3
    # crash granularity: no manifest yet, but the evidence is already durable
    assert not (tmp_path / "_Parent" / "_manifest.json").exists()


def test_parent_manifest_adopts_per_step_files(tmp_path: Path) -> None:
    writer = load_tool("p2_adopt_writer", "agent_write_node_cache.py")
    child, index_path = _prepare_private_subflow_parent(tmp_path)
    writer.write_sub_node_step(tmp_path, ["Parent"], _step("analysis.Start"))
    before = (tmp_path / "_Parent" / "analysis.Start.json").read_bytes()

    payload = _private_subflow_payload(child)
    result = writer.write_node_cache(tmp_path, "demo", "Parent", payload)

    assert result["status"] == "ok", result
    manifest = json.loads((tmp_path / "_Parent" / "_manifest.json").read_text(encoding="utf-8"))
    entry = manifest["entries"][0]
    assert entry["occurrence_id"] == "analysis.Start"
    after = (tmp_path / "_Parent" / "analysis.Start.json").read_bytes()
    assert after == before, "pre-written step bytes stay authoritative"
    assert entry["sha256"] == __import__("hashlib").sha256(after).hexdigest()


def test_depth_three_chain_is_written_and_verified(tmp_path: Path) -> None:
    # doc 278 P3: recursion is the same law at every depth - writer nests the
    # directories, render gate walks every child manifest.
    writer = load_tool("p3_depth_writer", "agent_write_node_cache.py")
    updater = load_tool("p3_depth_updater", "agent_update_index.py")
    child, index_path = _prepare_private_subflow_parent(tmp_path)

    deep = _step("deep.Probe", 1)
    middle = _step("analysis.Fetch", 2)
    middle["sub_delegation_trace"] = {
        "delegations": [{
            "delegation_target": {"resolved_module_path": str(child)},
            "entry_node": "deep.Probe",
            "reached_terminal": True,
            "subflow_tool_calls": 1,
            "nodes_walked": ["deep.Probe"],
            "steps": [deep],
        }]
    }
    payload = _private_subflow_payload(child)
    payload["sub_delegation_trace"]["delegations"][0]["steps"].append(middle)
    payload["sub_delegation_trace"]["delegations"][0]["nodes_walked"] = [
        item["occurrence_id"]
        for item in payload["sub_delegation_trace"]["delegations"][0]["steps"]
    ]
    payload["sub_delegation_trace"]["delegations"][0]["subflow_tool_calls"] = sum(
        item["tool_calls"] for item in payload["sub_delegation_trace"]["delegations"][0]["steps"]
    )
    payload["tool_calls"] = payload["sub_delegation_trace"]["delegations"][0]["subflow_tool_calls"]

    result = writer.write_node_cache(tmp_path, "demo", "Parent", payload)
    assert result["status"] == "ok", result

    nested_dir = tmp_path / "_Parent" / "_analysis.Fetch"
    assert (nested_dir / "deep.Probe.json").is_file()
    assert (nested_dir / "_manifest.json").is_file()
    middle_doc = json.loads((tmp_path / "_Parent" / "analysis.Fetch.json").read_text(encoding="utf-8"))
    assert "sub_manifest_ref" not in middle_doc, "the v1 alias is read-only, never written"
    child_ref = middle_doc["subflow_manifest_ref"]
    assert child_ref["path"] == "_Parent/_analysis.Fetch/_manifest.json"
    assert child_ref["sha256"] == __import__("hashlib").sha256(
        (nested_dir / "_manifest.json").read_bytes()
    ).hexdigest()
    deep_doc = json.loads((nested_dir / "deep.Probe.json").read_text(encoding="utf-8"))
    assert deep_doc["parent_chain"] == ["Parent", "analysis.Fetch"]
    parent_manifest = json.loads((tmp_path / "_Parent" / "_manifest.json").read_text(encoding="utf-8"))
    assert parent_manifest["max_depth"] == 2
    index = json.loads(index_path.read_text(encoding="utf-8"))
    assert index["dispatch_accounting"]["max_sub_node_depth"] == 2

    render = updater.prepare_node_render(tmp_path, "Parent")
    assert render["status"] == "ok", render


def test_render_gate_catches_a_broken_grandchild(tmp_path: Path) -> None:

    writer = load_tool("p3_broken_writer", "agent_write_node_cache.py")
    updater = load_tool("p3_broken_updater", "agent_update_index.py")
    child, index_path = _prepare_private_subflow_parent(tmp_path)
    deep = _step("deep.Probe", 1)
    middle = _step("analysis.Fetch", 2)
    middle["sub_delegation_trace"] = {
        "delegations": [{
            "delegation_target": {"resolved_module_path": str(child)},
            "entry_node": "deep.Probe",
            "reached_terminal": True,
            "subflow_tool_calls": 1,
            "nodes_walked": ["deep.Probe"],
            "steps": [deep],
        }]
    }
    payload = _private_subflow_payload(child)
    payload["sub_delegation_trace"]["delegations"][0]["steps"].append(middle)
    payload["sub_delegation_trace"]["delegations"][0]["nodes_walked"] = [
        item["occurrence_id"]
        for item in payload["sub_delegation_trace"]["delegations"][0]["steps"]
    ]
    _total = sum(
        item["tool_calls"]
        for item in payload["sub_delegation_trace"]["delegations"][0]["steps"]
    )
    payload["sub_delegation_trace"]["delegations"][0]["subflow_tool_calls"] = _total
    payload["tool_calls"] = _total
    assert writer.write_node_cache(tmp_path, "demo", "Parent", payload)["status"] == "ok"

    grandchild = tmp_path / "_Parent" / "_analysis.Fetch" / "deep.Probe.json"
    doc = json.loads(grandchild.read_text(encoding="utf-8"))
    doc["tool_calls"] = 99  # tamper below the parent manifest's reach
    grandchild.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    render = updater.prepare_node_render(tmp_path, "Parent")

    assert render["status"] == "error"
    assert any("deep.Probe" in e or "analysis.Fetch" in e for e in render["errors"]), render


# --------------------------------------------------------------------------- v6.20.0
# Strict alignment: a sub node cache carries what a node cache carries, and the
# simplification the user asked for lives in the public receipt instead.


def _sub_schema(name: str) -> dict:
    return json.loads((TOOLS / "schemas" / name).read_text(encoding="utf-8"))


def test_sub_node_required_fields_cover_every_node_cache_required_field() -> None:
    node = set(_sub_schema("node_cache.schema.json")["required"])
    sub = set(_sub_schema("sub_node_cache.schema.json")["required"])

    assert not node - sub, f"a node requirement the sub node dropped: {sorted(node - sub)}"
    # The extra nine are the coordinate system a file-per-sub-node layout needs.
    assert sub - node == {
        "schema_version", "cache_kind", "aiap_name", "occurrence_id", "parent_occurrence",
        "parent_chain", "order", "provenance_owner", "executor_id",
        # v6.20.3: required with an empty array allowed. cache/208 published
        # sub_node_anomalies=0 while three steps narrated degradation in their output.
        "anomalies",
    }


def test_user_summary_and_messages_are_no_longer_refused(tmp_path: Path) -> None:
    # v6.19.53 raised SUB_NODE_FORBIDDEN_FIELD here. Nothing in any contract asked for
    # that; it was this tool's own choice from when internal steps had no public face.
    writer = load_tool("v620_allow_writer", "agent_write_node_cache.py")
    _prepare_private_subflow_parent(tmp_path)

    result = writer.write_sub_node_step(
        tmp_path,
        ["Parent"],
        _internal_step("analysis.Speak", tool_calls=1, user_messages=["面向用户的一段话"]),
    )

    assert result["status"] == "ok", result
    doc = json.loads((tmp_path / result["path"]).read_text(encoding="utf-8"))
    assert doc["user_messages"] == ["面向用户的一段话"]
    assert doc["user_summary"]


def test_agent_id_is_still_refused_and_names_its_replacement(tmp_path: Path) -> None:
    writer = load_tool("v620_agentid_writer", "agent_write_node_cache.py")
    _prepare_private_subflow_parent(tmp_path)

    result = writer.write_sub_node_step(
        tmp_path, ["Parent"], _internal_step("analysis.Forge", tool_calls=0, agent_id="auto-dead")
    )

    assert result["status"] == "error"
    assert "SUB_NODE_FORBIDDEN_FIELD" in result["errors"][0]
    assert "executor_id" in result["errors"][0], "a refusal must say what to write instead"


def test_identity_is_tool_filled_from_the_index(tmp_path: Path) -> None:
    writer = load_tool("v620_identity_writer", "agent_write_node_cache.py")
    _prepare_private_subflow_parent(tmp_path)

    result = writer.write_sub_node_step(
        tmp_path, ["Parent"], _internal_step("analysis.Ident", tool_calls=2)
    )

    doc = json.loads((tmp_path / result["path"]).read_text(encoding="utf-8"))
    assert doc["executor_id"] == "auto-a1b2c3d4"  # the parent's, never one of its own
    assert doc["aiap_name"] == "demo"
    assert doc["execute_mode"] == "inline"
    assert doc["cache_kind"] == "sub_node"
    assert doc["span_id"].endswith("Parent.analysis.Ident")


def test_terminal_status_without_completion_is_refused_at_write_time(tmp_path: Path) -> None:
    # v6.19.53 let this land and only caught it later at the render gate.
    writer = load_tool("v620_consistency_writer", "agent_write_node_cache.py")
    _prepare_private_subflow_parent(tmp_path)

    result = writer.write_sub_node_step(
        tmp_path,
        ["Parent"],
        _internal_step("analysis.Half", tool_calls=1, completed=False),
    )

    assert result["status"] == "error"
    assert "SUB_NODE_STATUS_COMPLETION_MISMATCH" in result["errors"][0]
    assert not (tmp_path / "_Parent" / "analysis.Half.json").exists()


def test_missing_user_summary_is_refused(tmp_path: Path) -> None:
    writer = load_tool("v620_critical_writer", "agent_write_node_cache.py")
    _prepare_private_subflow_parent(tmp_path)
    step = _internal_step("analysis.Silent", tool_calls=1)
    step.pop("user_summary")

    result = writer.write_sub_node_step(tmp_path, ["Parent"], step)

    assert result["status"] == "error"
    assert "SUB_NODE_CRITICAL_FIELDS" in result["errors"][0]



def _rebind_manifest_ref(tmp_path: Path) -> None:
    # Both bindings must agree before the entry-level checks are even reached, so a
    # tamper test has to defeat the older ref-parity gate to exercise the newer one.
    digest = hashlib.sha256((tmp_path / "_Parent" / "_manifest.json").read_bytes()).hexdigest()
    cache_path = tmp_path / "demo.Parent.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8"))
    cache["subflow_manifest_ref"]["sha256"] = digest
    cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    index_path = tmp_path / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_status"]["Parent"]["subflow_manifest_ref"] = cache["subflow_manifest_ref"]
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")


def test_manifest_entry_that_disagrees_with_its_document_is_caught(tmp_path: Path) -> None:
    # Both sides hash correctly; only comparing them reveals the manifest is narrating
    # a run the documents never had.
    updater = load_tool("v620_divergence_updater", "agent_update_index.py")
    _materialize_private_subflow(tmp_path)

    manifest_path = tmp_path / "_Parent" / "_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["entries"][0]["tool_calls"] = 99
    manifest["total_tool_calls"] = 99
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    _rebind_manifest_ref(tmp_path)

    render = updater.prepare_node_render(tmp_path, "Parent")

    assert render["status"] == "error"
    assert any("ENTRY_DIVERGENCE" in error for error in render["errors"]), render


def test_internal_step_count_must_match_the_entries(tmp_path: Path) -> None:
    updater = load_tool("v620_count_updater", "agent_update_index.py")
    _materialize_private_subflow(tmp_path)

    manifest_path = tmp_path / "_Parent" / "_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["internal_step_count"] = len(manifest["entries"]) + 5
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    _rebind_manifest_ref(tmp_path)

    render = updater.prepare_node_render(tmp_path, "Parent")

    assert render["status"] == "error"
    assert any("SUBFLOW_COUNT_MISMATCH" in error for error in render["errors"]), render


def test_an_escaping_occurrence_id_creates_nothing(tmp_path: Path) -> None:
    writer = load_tool("v620_escape_writer", "agent_write_node_cache.py")
    _prepare_private_subflow_parent(tmp_path)

    result = writer.write_sub_node_step(
        tmp_path, ["Parent"], _internal_step("../../escapee", tool_calls=0)
    )

    assert result["status"] == "error"
    assert "SUB_NODE_OCCURRENCE_INVALID" in result["errors"][0]
    assert not (tmp_path / "_Parent").exists(), "rejection must not leave a directory behind"


def test_the_receipt_is_machine_owned(tmp_path: Path) -> None:
    writer = load_tool("v620_receipt_writer", "agent_write_node_cache.py")
    _prepare_private_subflow_parent(tmp_path)

    first = writer.write_sub_node_step(
        tmp_path,
        ["Parent"],
        _internal_step("analysis.One", tool_calls=4, user_summary="第一步做完了。余下从略。"),
    )
    receipt = first["receipt"]

    assert receipt["emit"] is True and receipt["folded"] is False
    writer_fold = writer._SUBSTEP_RECEIPT_FOLD_AT
    assert receipt["order"] == 1 and receipt["fold_at"] == writer_fold
    assert receipt["parent_occurrence"] == "Parent"
    assert receipt["occurrence_id"] == "analysis.One"
    assert receipt["tool_calls"] == 4 and receipt["status"] == "PASS"
    # v6.20.3: the anchor is the evidence digest, deliberately not the file digest -
    # cache/208 published eight file hashes that the parent then invalidated.
    writer_module = load_tool("v623_digest_writer", "agent_write_node_cache.py")
    doc = json.loads((tmp_path / first["path"]).read_text(encoding="utf-8"))
    assert receipt["sha8"] == writer_module.evidence_digest(doc)[:8]
    assert receipt["sha8"] != first["sha256"][:8], "a file digest would expire on re-stamp"
    assert receipt["one_line"] == "第一步做完了。", "one line means the first sentence"


def test_dispatch_audit_reconciles_sub_nodes(tmp_path: Path) -> None:
    audit = load_tool("v620_dispatch_audit", "dispatch_audit.py")
    _materialize_private_subflow(tmp_path)

    counts, findings = audit._sub_node_findings(str(tmp_path))
    assert counts["sub_node_manifests"] == 1 and counts["sub_node_caches"] >= 1
    assert findings == []

    doc_path = next((tmp_path / "_Parent").glob("analysis.*.json"))
    doc = json.loads(doc_path.read_text(encoding="utf-8"))
    doc["executor_id"] = "auto-someone-else"
    doc_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    counts, findings = audit._sub_node_findings(str(tmp_path))
    assert counts["sub_executor_id_violations"] == 1
    assert findings[0]["violation_type"] == "sub_executor_id_mismatch"


def test_pre_v6_20_files_audit_under_the_frozen_v1_schema() -> None:
    validator = load_tool("v620_schema_validator", "json_schema_validator.py")
    auditor = load_tool("v620_legacy_auditor", "audit_existing_caches.py")
    legacy = (
        ROOT
        / "tests/fixtures/execute_engine/sub_node_cache_v1"
        / "_DelegateAnalysis/analysis.FetchData.json"
    )
    doc = json.loads(legacy.read_text(encoding="utf-8"))

    assert doc["schema_version"] == "sub_node_cache_v1"
    assert validator.validate_data(doc, "sub_node_cache_v1") == []
    assert validator.validate_data(doc, "sub_node_cache"), "v2 must not silently accept v1"
    assert auditor.classify_file(legacy) == "sub_node_cache_v1"


# --------------------------------------------------------------------------- v6.20.1
# cache/206: the receipt existed as prose and as a tool return value, but nothing asked
# for it, counted it, or noticed it was absent. These pin the enforcement half.


def test_receipt_clause_is_an_order_not_a_statement() -> None:
    # The v6.20.0 wording was third person with "the parent write" as nearest antecedent,
    # which reads as "the system emits one", and cache/206 obeyed that reading.
    for name in ("normal_engine.aisop.json", "node_engine.aisop.json", "agent_engine.aisop.json"):
        raw = (ENGINE / name).read_text(encoding="utf-8")
        assert "output receipt.public_block byte-for-byte" in raw, name
        assert "never rebuild it or substitute file sha256" in raw, name
        assert "A parent-level roll-up never substitutes" in raw, name
        assert "it emits one substep_receipt when it lands" not in raw, f"{name} kept the statement"


def test_contract_forbids_the_substitution_cache_206_made() -> None:
    contract = json.loads((ENGINE / "render_contract.json").read_text(encoding="utf-8"))
    rules = contract["substep_receipt"]["rules"]

    assert any("not a substitute" in rule for rule in rules), rules
    # The threshold is a constant in both places and they must agree.
    writer = load_tool("v621_fold_writer", "agent_write_node_cache.py")
    observer = load_tool("v621_fold_observer", "public_delivery_observer.py")
    assert writer._SUBSTEP_RECEIPT_FOLD_AT == observer._SUBSTEP_FOLD_AT == 12
    folding = contract["substep_receipt"]["folding"]
    assert "fold_at is a contract constant (12)" in folding
    # cache/207: scope said one per step while folding said they stop past fold_at, two
    # different owed counts for one run. One sentence owns the count now.
    assert "up to fold_at" in contract["substep_receipt"]["scope"]
    assert "the twelfth announces" not in folding, "no literal ordinal may drift again"


def test_observer_counts_receipts_in_its_own_bucket(tmp_path: Path) -> None:
    observer = load_tool("v621_bucket_observer", "public_delivery_observer.py")
    # v6.20.5: a receipt carries its anchor, so the fixture renders the whole block.
    header = "┈┈┈ [sub {n}/4] Parent/analysis.Step{n} ┈┈┈\n\nz\n\ntc=0 | PASS | sha=cafe000{n}"

    none_seen = observer.observe_substep_receipts("no receipts here", 4)
    assert none_seen["substep_receipt_status"] == "MISSING"
    assert none_seen["observed_substep_receipts"] == 0

    all_seen = observer.observe_substep_receipts(
        "\n".join(header.format(n=n) for n in (1, 2, 3, 4)), 4
    )
    assert all_seen["substep_receipt_status"] == "PASS"
    assert all_seen["observed_substep_receipts"] == 4

    too_many = observer.observe_substep_receipts(
        "\n".join(header.format(n=n) for n in (1, 2, 3, 4, 5)), 4
    )
    assert too_many["substep_receipt_status"] == "UNEXPECTED"

    # A denominator-less header still counts: at per-step time the total is unknown.
    bare = observer.observe_substep_receipts(
        "┈┈┈ [sub 1] Parent/analysis.Start ┈┈┈\n\nz\n\ntc=0 | PASS | sha=cafe0001", 1
    )
    assert bare["observed_substep_receipts"] == 1 and bare["substep_receipt_status"] == "PASS"


def test_terminal_delivery_fails_when_substep_receipts_do_not_reconcile() -> None:
    observer = load_tool("v640_receipt_terminal_gate", "public_delivery_observer.py")
    stream = observer.PublicChunkObserver(
        ["Start"], strict_format=False, require_node_message=False
    )
    stream.feed(
        "▶ NEXT-NODE PLAN — [1/1] Start\n\n"
        "━━━━━━━━━━ [1/1] Start ━━━━━━━━━━\n\n"
        "**Node State**: PASS\n\n**For Audit**: fixture\n\n"
        "**Report**: 中文\n\n**Explain**: 中文\n\n"
        "**Axiom Governance**: fixture\n\n"
        "━━━━━━━━━━ end [1/1] Start ━━━━━━━━━━\n\n"
        "┈┈┈ [sub 1] Parent/a.Start ┈┈┈\n\nextra\n\ntc=0 | PASS | sha=cafe0001"
    )

    result = stream.finish("complete")

    assert result["status"] == "FAIL"
    assert result["substep_receipt_status"] == "UNEXPECTED"
    assert result["format_violations"]["__substep_receipts__"] == ["UNEXPECTED"]


def test_owed_receipts_come_from_persisted_manifests_and_respect_the_fold(tmp_path: Path) -> None:
    observer = load_tool("v621_owed_observer", "public_delivery_observer.py")
    assert observer.expected_substep_receipts(tmp_path) == 0

    parent = tmp_path / "_Parent"
    parent.mkdir()
    fold = observer._SUBSTEP_FOLD_AT
    (parent / "_manifest.json").write_text(
        json.dumps({"internal_step_count": fold + 5}), encoding="utf-8"
    )

    # Only the first fold_at steps owe a block; the rest fold into the parent roll-up.
    assert observer.expected_substep_receipts(tmp_path) == fold


def test_expected_public_blocks_includes_receipts(tmp_path: Path) -> None:
    observer = load_tool("v621_blocks_observer", "public_delivery_observer.py")

    result = observer.observe_public_chunks(
        [], [""], terminal="complete", engine_mode="normal", expected_substep_receipts=3
    )

    assert result["expected_substep_receipts"] == 3
    assert result["expected_public_blocks"] == (
        result["expected_engine_blocks"] + result["expected_node_blocks"] + 3
    )


def test_receipt_total_is_unknown_rather_than_invented(tmp_path: Path) -> None:
    # v6.20.0 computed total = max(seen+1, order+1), so [sub k/n] always rendered k/k.
    writer = load_tool("v621_total_writer", "agent_write_node_cache.py")
    _prepare_private_subflow_parent(tmp_path)

    first = writer.write_sub_node_step(tmp_path, ["Parent"], _internal_step("a.One", tool_calls=1))
    second = writer.write_sub_node_step(tmp_path, ["Parent"], _internal_step("a.Two", tool_calls=1))

    for result, order in ((first, 1), (second, 2)):
        receipt = result["receipt"]
        assert receipt["order"] == order
        assert receipt["total"] is None and receipt["total_known"] is False


def test_bare_sub_node_occurrence_is_canonical_before_first_receipt(tmp_path: Path) -> None:
    writer = load_tool("v641_canonical_substep_writer", "agent_write_node_cache.py")
    _prepare_private_subflow_parent(tmp_path)

    result = writer.write_sub_node_step(
        tmp_path, ["Parent"], _internal_step("Start", tool_calls=1)
    )

    assert result["status"] == "ok"
    assert result["canonicalized"] is True
    assert result["occurrence_id"] == "analysis.Start"
    assert result["receipt"]["occurrence_id"] == "analysis.Start"
    assert (tmp_path / "_Parent" / "analysis.Start.json").is_file()
    assert not (tmp_path / "_Parent" / "Start.json").exists()


def test_repeat_sub_node_write_is_idempotent_and_silent(tmp_path: Path) -> None:
    writer = load_tool("v641_idempotent_substep_writer", "agent_write_node_cache.py")
    _prepare_private_subflow_parent(tmp_path)
    step = _internal_step("Start", tool_calls=1)

    first = writer.write_sub_node_step(tmp_path, ["Parent"], step)
    replay = writer.write_sub_node_step(
        tmp_path, ["Parent"], {**step, "occurrence_id": "analysis.Start"}
    )
    changed = writer.write_sub_node_step(
        tmp_path, ["Parent"], {**step, "tool_calls": 2}
    )

    assert first["receipt"]["emit"] is True
    assert replay["idempotent"] is True
    assert replay["receipt"]["emit"] is False
    assert replay["receipt"]["idempotent_replay"] is True
    assert changed["status"] == "error"
    assert "SUB_NODE_REWRITE_FORBIDDEN" in changed["errors"][0]
    files = [p.name for p in (tmp_path / "_Parent").glob("*.json")]
    assert files == ["analysis.Start.json"]


def test_receipts_stop_one_step_past_the_fold(tmp_path: Path) -> None:
    writer = load_tool("v621_folding_writer", "agent_write_node_cache.py")
    _prepare_private_subflow_parent(tmp_path)
    fold = writer._SUBSTEP_RECEIPT_FOLD_AT

    emitted = []
    for index in range(1, fold + 3):
        result = writer.write_sub_node_step(
            tmp_path, ["Parent"], _internal_step(f"a.N{index}", tool_calls=0)
        )
        emitted.append(result["receipt"]["emit"])

    assert emitted == [True] * fold + [False, False]


def test_a_placeholder_denominator_never_reads_as_a_missing_block() -> None:
    # cache/207: the executor faithfully rendered "[sub 1/?]" because the template
    # demanded /{total} while the tool reported total unknown. The observer refused it
    # and a fully compliant run scored MISSING. Both sides are fixed; this pins both.
    observer = load_tool("v622_placeholder_observer", "public_delivery_observer.py")
    text = "\n".join(
        f"┈┈┈ [sub {n}/?] DelegateAnalysis/analysis.S{n} ┈┈┈\n\nz\n\ntc=0 | PASS | sha=cafe000{n}"
        for n in (1, 2, 3, 4)
    )

    seen = observer.observe_substep_receipts(text, 4)

    assert seen["observed_substep_receipts"] == 4
    assert seen["substep_receipt_status"] == "PASS"
    assert seen["substep_receipt_headers"][0] == "[sub 1/?]"


def test_the_writer_hands_over_a_placeholder_free_denominator(tmp_path: Path) -> None:
    writer = load_tool("v622_of_total_writer", "agent_write_node_cache.py")
    _prepare_private_subflow_parent(tmp_path)

    result = writer.write_sub_node_step(
        tmp_path, ["Parent"], _internal_step("a.First", tool_calls=1)
    )

    # Unknown total means the segment is simply absent, never a placeholder to invent.
    assert result["receipt"]["total"] is None
    assert result["receipt"]["of_total"] == ""


def test_evidence_lands_so_a_false_reading_is_falsifiable() -> None:
    # 207 could only be settled by recovering the public text from the session store.
    observer = load_tool("v622_evidence_observer", "public_delivery_observer.py")

    # A header the executor shaped like a receipt but whose order is not a number: the
    # strict pattern rejects it, and without the near-miss bucket that is indistinguishable
    # from having emitted nothing at all.
    seen = observer.observe_substep_receipts("┈┈┈ [sub ?/8] Parent/analysis.Start ┈┈┈", 1)

    assert seen["observed_substep_receipts"] == 0
    assert seen["substep_receipt_near_misses"] == ["[sub ?/8]"]


def test_the_accounting_mirror_is_declared_and_constrained() -> None:
    # 207 deadlocked on an equality nothing had ever declared to the executor.
    schema = json.loads((TOOLS / "schemas" / "_index.schema.json").read_text(encoding="utf-8"))
    mirror = schema["properties"]["execution_metrics"]["properties"]["dispatch_accounting"]
    assert mirror["additionalProperties"] is False

    contract = json.loads((ENGINE / "runtime_contract.json").read_text(encoding="utf-8"))
    clause = contract["orchestrator"]["common_constraints"]["accounting_mirror"]
    assert "Mirror full landed dispatch_accounting, all keys/values" in clause
    assert "Eight required keys are a minimum" in clause
    assert "Equality and schema gates remain mandatory" in clause


def test_anomalies_are_recorded_and_counted_without_becoming_defects(tmp_path: Path) -> None:
    # cache/206 held 19 degradations in an undeclared key that nothing read, while the
    # modelled defect_candidates stayed empty. A fallback that worked is not a defect.
    schema = json.loads(
        (TOOLS / "schemas" / "sub_node_cache.schema.json").read_text(encoding="utf-8")
    )
    assert "anomalies" in schema["properties"]
    assert "anomalies" in schema["required"], "an optional field nobody fills reads clean"

    writer = load_tool("v621_anomaly_writer", "agent_write_node_cache.py")
    child, _index_path = _prepare_private_subflow_parent(tmp_path)
    payload = _private_subflow_payload(child)
    steps = payload["sub_delegation_trace"]["delegations"][0]["steps"]
    steps[0]["anomalies"] = ["MCP_SERVER_UNAVAILABLE: degraded to web_search", "DATA_GAP: vwap"]

    assert writer.write_node_cache(tmp_path, "demo", "Parent", payload)["status"] == "ok"

    manifest = json.loads((tmp_path / "_Parent" / "_manifest.json").read_text(encoding="utf-8"))
    assert manifest["internal_anomaly_count"] == 2
    index = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    assert not index.get("defect_register"), "a working fallback must not become a defect"


def test_dispatch_audit_summary_keeps_the_sub_node_counters(tmp_path: Path) -> None:
    # v6.20.0 computed them and then dropped them in a 23-key whitelist, so an all-green
    # subflow left no trace and 206 read identically to a v1-era run.
    audit = load_tool("v621_summary_audit", "dispatch_audit.py")
    source = (TOOLS / "dispatch_audit.py").read_text(encoding="utf-8")

    assert '"sub_node_manifests", "sub_node_caches", "missing_sub_node_caches",' in source
    assert audit._POST_EXECUTION_AUDIT_VERSION == "6.20.1"


# --------------------------------------------------------------------------- v6.20.3
# cache/208: eight published anchors pointed at bytes that no longer existed, the orders
# read 2..9 for steps 0..7, and every gate said PASS.


def test_the_order_belongs_to_the_tool_not_the_payload(tmp_path: Path) -> None:
    writer = load_tool("v623_order_writer", "agent_write_node_cache.py")
    _prepare_private_subflow_parent(tmp_path)

    refused = writer.write_sub_node_step(
        tmp_path, ["Parent"], _internal_step("a.First", tool_calls=1, order=1)
    )

    assert refused["status"] == "error"
    assert "SUB_NODE_ORDER_NOT_EXECUTOR_OWNED" in refused["errors"][0]
    assert not (tmp_path / "_Parent" / "a.First.json").exists()

    # Omitting it is the supported path, and the tool stamps the walk's own value.
    ok = writer.write_sub_node_step(tmp_path, ["Parent"], _internal_step("a.First", tool_calls=1))
    assert ok["status"] == "ok" and ok["receipt"]["order"] == 1
    assert json.loads((tmp_path / ok["path"]).read_text(encoding="utf-8"))["order"] == 0


def test_the_published_anchor_survives_the_parent_write(tmp_path: Path) -> None:
    # The exact cache/208 failure: the receipt is shown, then the parent finishes and the
    # file changes. The anchor must still resolve afterwards.
    writer = load_tool("v623_anchor_writer", "agent_write_node_cache.py")
    child, _index_path = _prepare_private_subflow_parent(tmp_path)
    step = _internal_step("analysis.Start", tool_calls=2)

    receipt = writer.write_sub_node_step(tmp_path, ["Parent"], step)["receipt"]
    shown = receipt["sha8"]

    payload = _private_subflow_payload(child)
    payload["sub_delegation_trace"]["delegations"][0]["steps"] = [dict(step, tool_calls=2)]
    payload["sub_delegation_trace"]["delegations"][0]["nodes_walked"] = ["analysis.Start"]
    payload["sub_delegation_trace"]["delegations"][0]["subflow_tool_calls"] = 2
    payload["tool_calls"] = 2
    assert writer.write_node_cache(tmp_path, "demo", "Parent", payload)["status"] == "ok"

    manifest = json.loads((tmp_path / "_Parent" / "_manifest.json").read_text(encoding="utf-8"))
    entry = manifest["entries"][0]
    assert entry["evidence_sha256"][:8] == shown, "the anchor expired"
    # And it is recomputable from the file as it stands now.
    doc = json.loads((tmp_path / "_Parent" / "analysis.Start.json").read_text(encoding="utf-8"))
    assert writer.evidence_digest(doc)[:8] == shown


def test_the_instrument_reconciles_instead_of_counting() -> None:
    observer = load_tool("v623_reconcile_observer", "public_delivery_observer.py")
    good = "┈┈┈ [sub 1] P/a.S ┈┈┈\n\nx\n\ntc=1 | PASS | sha=cafe0000"

    assert observer.observe_substep_receipts(good, 1, {"cafe0000"})["substep_receipt_status"] == "PASS"

    # cache/208's exact shape: right count, hash that resolves to nothing.
    stale = observer.observe_substep_receipts(good, 1, {"deadbeef"})
    assert stale["substep_receipt_status"] == "STALE_HASH"
    assert stale["stale_substep_receipt_hashes"] == ["cafe0000"]

    # cache/208's other shape: right count, orders starting at 2.
    offset = observer.observe_substep_receipts(
        "[sub 2] P/a ┈┈┈\n\nz\n\ntc=0 | PASS | sha=cafe0002\n"
        "[sub 3] P/b ┈┈┈\n\nz\n\ntc=0 | PASS | sha=cafe0003",
        2,
        set(),
    )
    assert offset["substep_receipt_status"] == "OFFSET"
    assert offset["substep_receipt_orders_contiguous"] is False


def test_the_ledger_carries_the_digests_it_measures_against(tmp_path: Path) -> None:
    observer = load_tool("v623_ledger_observer", "public_delivery_observer.py")
    parent = tmp_path / "_Parent"
    parent.mkdir()
    (parent / "_manifest.json").write_text(
        json.dumps({
            "internal_step_count": 2,
            "entries": [
                {"evidence_sha256": "a" * 64},
                {"evidence_sha256": "b" * 64},
            ],
        }),
        encoding="utf-8",
    )

    owed, digests = observer.substep_receipt_ledger(tmp_path)

    assert owed == 2
    assert digests == {"a" * 8, "b" * 8}


def test_a_drifted_order_on_disk_is_named_not_papered_over(tmp_path: Path) -> None:
    # v6.20.2 silently re-stamped it, which is what invalidated the published hashes.
    writer = load_tool("v623_drift_writer", "agent_write_node_cache.py")
    child, _index_path = _prepare_private_subflow_parent(tmp_path)
    step = _internal_step("analysis.Start", tool_calls=2)
    written = writer.write_sub_node_step(tmp_path, ["Parent"], step)

    doc_path = tmp_path / written["path"]
    doc = json.loads(doc_path.read_text(encoding="utf-8"))
    doc["order"] = 5  # something wrote behind the tool's back
    doc_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    payload = _private_subflow_payload(child)
    payload["sub_delegation_trace"]["delegations"][0]["steps"] = [dict(step, tool_calls=2)]
    payload["sub_delegation_trace"]["delegations"][0]["nodes_walked"] = ["analysis.Start"]
    payload["sub_delegation_trace"]["delegations"][0]["subflow_tool_calls"] = 2
    payload["tool_calls"] = 2

    result = writer.write_node_cache(tmp_path, "demo", "Parent", payload)

    assert result["status"] == "error"
    assert any("SUB_NODE_ORDER_DRIFT" in error for error in result["errors"]), result


# --------------------------------------------------------------------------- v6.20.4
# cache/209 passed, but replaying the v6.20.3 instrument over real transcripts showed it
# was only correct for the one shape that run happened to have.


def test_a_parents_own_hash_line_is_not_a_receipt_anchor() -> None:
    # Replaying v6.20.3 over cache/206 - a run that emitted 8/8 correctly - produced
    # STALE_HASH, because the parent's node-info says "manifest sha=fb8a136d" and the
    # pattern swept the whole text instead of each receipt block.
    observer = load_tool("v624_scope_observer", "public_delivery_observer.py")
    text = (
        "┈┈┈ [sub 1] Parent/a.Start ┈┈┈\n\nx\n\ntc=1 | PASS | sha=cafe0000\n\n"
        "**For Audit:** delegates analysis.aisop.json: 1 sub-node, manifest sha=fb8a136d"
    )

    seen = observer.observe_substep_receipts(text, 1, {"cafe0000"})

    assert seen["substep_receipt_status"] == "PASS"
    assert seen["stale_substep_receipt_hashes"] == []


def test_each_parent_numbers_its_own_steps_from_one(tmp_path: Path) -> None:
    # The writer derives order per parent directory, so two subflows both starting at
    # [sub 1] is correct. v6.20.3 reconciled globally and called it DUPLICATE.
    observer = load_tool("v624_parent_observer", "public_delivery_observer.py")
    for parent, shas in (("A", ["aa", "bb"]), ("B", ["cc", "dd"])):
        folder = tmp_path / f"_{parent}"
        folder.mkdir()
        (folder / "_manifest.json").write_text(
            json.dumps({
                "internal_step_count": 2,
                "entries": [{"evidence_sha256": s * 32} for s in shas],
            }),
            encoding="utf-8",
        )
    owed, digests = observer.substep_receipt_ledger(tmp_path)
    text = "\n".join(
        f"┈┈┈ [sub {n}] {parent}/x{n} ┈┈┈\n\nz\n\ntc=0 | PASS | sha={s * 4}"
        for parent, shas in (("A", ["aa", "bb"]), ("B", ["cc", "dd"]))
        for n, s in enumerate(shas, 1)
    )

    seen = observer.observe_substep_receipts(text, owed, digests)

    assert owed == 4 and seen["observed_substep_receipts"] == 4
    assert seen["substep_receipt_status"] == "PASS"
    assert seen["duplicate_substep_receipt_orders"] == []
    assert seen["substep_receipt_parents"] == ["A", "B"]
    # A gap inside one parent is still caught.
    broken = text.replace("[sub 2] B/", "[sub 3] B/")
    assert observer.observe_substep_receipts(broken, owed, digests)["substep_receipt_status"] == "OFFSET"


def test_only_the_evidence_digest_counts_as_an_anchor(tmp_path: Path) -> None:
    # v6.20.3 accepted the file digest too, so a writer following the pre-6.20.3 rule -
    # the one cache/208 proved expires - would still have scored PASS.
    observer = load_tool("v624_digest_observer", "public_delivery_observer.py")
    folder = tmp_path / "_Parent"
    folder.mkdir()
    (folder / "_manifest.json").write_text(
        json.dumps({
            "internal_step_count": 1,
            "entries": [{"evidence_sha256": "a" * 64, "sha256": "b" * 64}],
        }),
        encoding="utf-8",
    )

    owed, digests = observer.substep_receipt_ledger(tmp_path)

    assert digests == {"a" * 8}, "the file digest must not be an accepted anchor"
    file_anchor = "┈┈┈ [sub 1] Parent/x ┈┈┈\n\nz\n\ntc=0 | PASS | sha=" + "b" * 8
    assert observer.observe_substep_receipts(file_anchor, owed, digests)[
        "substep_receipt_status"
    ] == "STALE_HASH"


def test_a_skipped_anchor_check_says_so(tmp_path: Path) -> None:
    # A manifest written before evidence_sha256 existed yields no digests. Silence would
    # read as a passed judgement.
    observer = load_tool("v624_available_observer", "public_delivery_observer.py")
    folder = tmp_path / "_Parent"
    folder.mkdir()
    (folder / "_manifest.json").write_text(
        json.dumps({"internal_step_count": 1, "entries": [{"sha256": "b" * 64}]}),
        encoding="utf-8",
    )
    owed, digests = observer.substep_receipt_ledger(tmp_path)

    seen = observer.observe_substep_receipts(
        "┈┈┈ [sub 1] Parent/x ┈┈┈\n\nz\n\ntc=0 | PASS | sha=deadbeef", owed, digests
    )

    assert seen["substep_receipt_digests_available"] is False
    assert seen["substep_receipt_status"] == "PASS", "no anchor to check is not a failure"


def test_any_supplied_order_is_refused_whatever_its_type(tmp_path: Path) -> None:
    # v6.20.3 only inspected ints, so order="7" walked through the guard.
    writer = load_tool("v624_type_writer", "agent_write_node_cache.py")
    _prepare_private_subflow_parent(tmp_path)

    for claimed in ("7", 7, 1.0, True):
        refused = writer.write_sub_node_step(
            tmp_path, ["Parent"], _internal_step("a.Try", tool_calls=0, order=claimed)
        )
        assert refused["status"] == "error", claimed
        assert "SUB_NODE_ORDER_NOT_EXECUTOR_OWNED" in refused["errors"][0], claimed

    assert writer.write_sub_node_step(
        tmp_path, ["Parent"], _internal_step("a.Try", tool_calls=0)
    )["status"] == "ok"


def test_an_empty_anomalies_array_says_who_left_it_empty(tmp_path: Path) -> None:
    # cache/209 had three empty arrays and no way to tell "looked, found nothing" from
    # "nobody looked" - the exact ambiguity the required field was meant to remove.
    writer = load_tool("v624_provenance_writer", "agent_write_node_cache.py")
    _prepare_private_subflow_parent(tmp_path)

    silent = _internal_step("a.Silent", tool_calls=0)
    silent.pop("anomalies", None)
    written = writer.write_sub_node_step(tmp_path, ["Parent"], silent)
    doc = json.loads((tmp_path / written["path"]).read_text(encoding="utf-8"))
    assert doc["anomalies"] == [] and doc["anomalies_provenance"] == "tool_default"

    spoke = writer.write_sub_node_step(
        tmp_path, ["Parent"], _internal_step("a.Spoke", tool_calls=0, anomalies=[])
    )
    doc = json.loads((tmp_path / spoke["path"]).read_text(encoding="utf-8"))
    assert doc["anomalies"] == [] and doc["anomalies_provenance"] == "executor"


def test_a_step_cannot_smuggle_in_its_own_evidence_digest(tmp_path: Path) -> None:
    # cache/209: the executor wrote a FILE digest under the manifest's field name into
    # the parent trace. Folding that into the document would hash a stale hash.
    writer = load_tool("v624_smuggle_writer", "agent_write_node_cache.py")
    _prepare_private_subflow_parent(tmp_path)

    written = writer.write_sub_node_step(
        tmp_path, ["Parent"], _internal_step("a.Sneak", tool_calls=0, evidence_sha256="f" * 64)
    )

    doc = json.loads((tmp_path / written["path"]).read_text(encoding="utf-8"))
    assert "evidence_sha256" not in doc
    assert written["receipt"]["sha8"] == writer.evidence_digest(doc)[:8]


def test_the_summary_rule_lives_where_the_summary_is_written() -> None:
    # render_contract sits in the fixed router bundle with 17 tokens of headroom, and the
    # rule is about what the cache says, not how the block is drawn.
    for name in ("normal_engine.aisop.json", "node_engine.aisop.json", "agent_engine.aisop.json"):
        raw = (ENGINE / name).read_text(encoding="utf-8")
        assert "opens with this step's own conclusion" in raw, name
        assert "never a completion announcement" in raw, name


# --------------------------------------------------------------------------- v6.20.5
# Closing pins. The receipt subsystem is frozen here (doc 286): what five versions could
# not prove with a real run is recorded as an executable limit instead.


def _one_parent_ledger(tmp_path: Path, observer, steps: int = 1):
    folder = tmp_path / "_P"
    folder.mkdir()
    (folder / "_manifest.json").write_text(
        json.dumps({
            "internal_step_count": steps,
            "entries": [{"evidence_sha256": chr(97 + n) * 64} for n in range(steps)],
        }),
        encoding="utf-8",
    )
    return observer.substep_receipt_ledger(tmp_path)


def test_a_receipt_without_an_anchor_is_not_a_clean_receipt(tmp_path: Path) -> None:
    # D1: sha is a required template field, but the stale check only compared blocks that
    # carried one - so omitting the line scored PASS, and omitting it costs fewer tokens
    # than complying. The cheapest evasion available was also the undetectable one.
    observer = load_tool("v625_anchorless_observer", "public_delivery_observer.py")
    owed, digests = _one_parent_ledger(tmp_path, observer)

    seen = observer.observe_substep_receipts(
        "┈┈┈ [sub 1] P/a.Start ┈┈┈\n\nfine\n\ntc=0 | PASS", owed, digests
    )

    assert seen["substep_receipt_status"] == "NO_ANCHOR"
    assert seen["substep_receipt_orders_without_anchor"] == [1]


def test_an_anchor_pushed_out_of_the_block_window_fails_loudly(tmp_path: Path) -> None:
    # D2: the block window is 600 characters. A one_line long enough to push sha past it
    # used to read as a clean receipt; it now surfaces as an anchorless one. The corpus
    # maximum is 100 characters, but v6.20.4's own rule pushes one_line longer.
    observer = load_tool("v625_window_observer", "public_delivery_observer.py")
    owed, digests = _one_parent_ledger(tmp_path, observer)

    def read(length: int) -> str:
        text = f"┈┈┈ [sub 1] P/a.Start ┈┈┈\n\n{'字' * length}\n\ntc=0 | PASS | sha=" + "a" * 8
        return observer.observe_substep_receipts(text, owed, digests)["substep_receipt_status"]

    assert read(100) == "PASS"
    assert read(observer._SUBSTEP_BLOCK_SPAN + 100) == "NO_ANCHOR"


def test_a_header_without_a_parent_segment_is_visible(tmp_path: Path) -> None:
    # D3: the parent pattern reaches into one_line when the header has no parent segment,
    # so a malformed header can be attributed to whatever text follows. It must not be
    # absorbed silently - the run is reported as failing, whatever the label.
    observer = load_tool("v625_parent_observer", "public_delivery_observer.py")
    owed, digests = _one_parent_ledger(tmp_path, observer, steps=2)
    good = "┈┈┈ [sub 1] P/a.One ┈┈┈\n\nz\n\ntc=0 | PASS | sha=" + "a" * 8
    malformed = "┈┈┈ [sub 2] ┈┈┈\n\n见表2/3\n\ntc=0 | PASS | sha=" + "b" * 8

    seen = observer.observe_substep_receipts(good + "\n" + malformed, owed, digests)

    assert seen["substep_receipt_status"] != "PASS", "a malformed header must not pass"
    assert "P" in seen["substep_receipt_parents"]


def _subflow_dirs(run: Path) -> list[Path]:
    return [
        p
        for p in run.iterdir()
        if p.is_dir() and p.name.startswith("_") and not p.name.startswith(("_tmp", "__"))
    ]


def test_the_corpus_cannot_produce_a_nested_subflow() -> None:
    # The reason the receipt subsystem is frozen: F2's core claim - that the evidence
    # digest survives the parent's unconditional rewrite of a nested manifest ref - is
    # only reachable at depth >= 2, and no program on disk declares a delegation inside a
    # delegated module. Waiting for a real run cannot verify it. If this ever fails, a
    # program has gained that shape and the claim becomes testable for real.
    cache = ENGINE / ".execution_cache"
    nested = [
        run.name
        for run in cache.iterdir()
        if run.is_dir()
        and any(
            child.is_dir()
            for tree in _subflow_dirs(run)
            for child in tree.iterdir()
            if child.name.startswith("_") and not child.name.startswith(("_tmp", "__"))
        )
    ]

    assert nested == [], f"depth>=2 appeared in {nested}: F2 is now testable, unfreeze it"


def test_multi_subflow_corpus_keeps_parent_grouping_coherent() -> None:
    # doc 309: cache/252 (node-mode creator run, 11 subflows / 103 sub caches) tripped
    # the old multi-subflow sentinel - the signal it existed for. This is the exercise
    # it demanded: on every real multi-subflow run, each subflow tree must stay
    # parent-grouped - a manifest owned by its own parent occurrence whose entries
    # account for exactly the sub caches sitting next to it. Public receipt RENDERING
    # under multi-subflow (0/89 in cache/252) is the queued unfreeze work, not this pin.
    cache = ENGINE / ".execution_cache"
    multi_runs = [
        run for run in cache.iterdir() if run.is_dir() and len(_subflow_dirs(run)) > 1
    ]
    assert multi_runs, "the multi-subflow corpus disappeared; restore cache/252 or repin"

    for run in multi_runs:
        for tree in _subflow_dirs(run):
            manifest_path = tree / "_manifest.json"
            assert manifest_path.is_file(), f"{run.name}/{tree.name}: manifest missing"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            assert manifest.get("parent_occurrence") == tree.name[1:], (
                f"{run.name}/{tree.name}: manifest parent is "
                f"{manifest.get('parent_occurrence')!r}"
            )
            caches = [
                p for p in tree.iterdir() if p.suffix == ".json" and p.name != "_manifest.json"
            ]
            entries = manifest.get("entries")
            assert isinstance(entries, list) and len(entries) == len(caches), (
                f"{run.name}/{tree.name}: manifest entries "
                f"{len(entries) if isinstance(entries, list) else 'invalid'} != "
                f"{len(caches)} sub caches"
            )
