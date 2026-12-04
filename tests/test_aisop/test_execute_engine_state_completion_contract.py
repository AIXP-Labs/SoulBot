"""ENGDEF-FACE4 regressions: the status/completed state contract (Engine v6.16.0).

Root cause. ``agent_write_node_cache`` accepted a node cache carrying a TERMINAL
``status`` together with ``completed=false``. Every downstream consumer keyed on
``status`` alone, so such a node was treated as retired: ``last_completed_node``
advanced onto it, ``is_terminal_occurrence`` reported True, and
``resolve_pause_entry_node`` rebound the pause to the NEXT occurrence. A node
that was in fact still waiting on a human therefore lost its resume boundary and
the minted ticket pointed past it.

The contract has exactly two cases and no third:

  * PASS / FAIL / PARTIAL / DEGRADED / ABORTED  -> TERMINAL,     completed=true
  * WAITING_USER / MESSAGE_PENDING              -> NON-TERMINAL, completed=false

The six classes below are the coverage the human ruling required.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
TOOLS = ENGINE / "python_tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))


def load_tool(module_name: str, filename: str):
    spec = importlib.util.spec_from_file_location(module_name, TOOLS / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


writer = load_tool("face4_writer", "agent_write_node_cache.py")
resume_plans = load_tool("face4_resume_plan", "resume_plan.py")
gate = load_tool("face4_gate", "human_intent_gate.py")
planner = load_tool("face4_planner", "generate_dispatch_plan.py")


QUESTION_ID = "choice_face4"
SUBMODULE_GRAPH = (
    "graph TD\n"
    "    Start[Enter] --> Check{Unresolved Red?}\n"
    "    Check -- Yes --> PauseHuman[Pause for Human]\n"
    "    Check -- No --> ApplyFixes[Apply Fixes]\n"
    "    PauseHuman -- Approved --> ApplyFixes\n"
    "    ApplyFixes --> SaveDraft[Save Draft]\n"
    "    SaveDraft --> endNode((End))"
)


def frame_fixture(tmp_path: Path) -> tuple[Path, Path]:
    """A paused delegating parent whose subflow stopped at an unresolved branch."""
    entry = tmp_path / "main.aisop.json"
    write_aisop(entry, {node: {"step1": "one"} for node in PATH})
    module = tmp_path / "generate.aisop.json"
    module.write_text(
        json.dumps(
            [
                {"role": "system", "content": {"protocol": "AIAP V1.0.0", "version": "1"}},
                {
                    "role": "user",
                    "content": {
                        "aisop": {"main": SUBMODULE_GRAPH},
                        "functions": {
                            name: {"step1": "one"}
                            for name in (
                                "Start",
                                "Check",
                                "PauseHuman",
                                "ApplyFixes",
                                "SaveDraft",
                            )
                        },
                    },
                },
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    existing = ["generate.Start__at__Generate2", "generate.Check__at__Generate2"]
    nodes = ["ModifyStep", "Generate2"] + existing + ["QualityGate", "ReviewFinalize"]
    dispatch = {
        "ModifyStep": {"execute_mode": "agent", "execution_scope": "outer"},
        "Generate2": {
            "execute_mode": "agent",
            "execution_scope": "outer",
            "delegates": [
                {
                    "resolved_module_path": str(module),
                    "entry_node": "Start",
                    "entry_resolution": "declared_start",
                }
            ],
        },
        "QualityGate": {"execute_mode": "agent", "execution_scope": "outer"},
        "ReviewFinalize": {"execute_mode": "agent", "execution_scope": "outer"},
    }
    for node in existing:
        dispatch[node] = {
            "execute_mode": "inline",
            "execution_scope": "nested_same_executor",
            "nested_agent_spawn_allowed": False,
            "expected_agent_id": "inline_planned",
        }
    write_index(
        tmp_path,
        entry,
        nodes,
        current_node="Generate2",
        last_completed_node="ModifyStep",
        dispatch_plan=dispatch,
        nodes_status={
            "ModifyStep": {"status": "PASS", "completed": True},
            "Generate2": {"status": "WAITING_USER", "completed": False},
            existing[0]: {"status": "PASS", "completed": True},
            existing[1]: {"status": "WAITING_USER", "completed": False},
        },
        human_doubt_gate={
            "contract_version": "1.0",
            "state": "RESOLVED",
            "reason_code": "HUMAN_PAUSE_ANSWER_RESOLVED",
            "input_class": "free_text",
            "execution_frozen": False,
            "requires_human_answer": False,
            "origin_channel": "web",
            "evaluated_at": "2026-08-01T00:00:00+00:00",
            "provenance_owner": "human_intent_gate",
            "principle": "doubt_analyze_options_stop_wait",
            "resolution": {"question_id": QUESTION_ID},
        },
        dispatch_accounting={
            "path_node_count": len(nodes),
            "outer_node_count": 4,
            "nested_descendant_count": 2,
            "inline_count": 2,
            "agent_spawn_count": 4,
            "static_function_inventory": 4,
            "nested_execution_policy": "same_executor_no_recursive_spawn",
            "agent_spawn_budget": {
                "status": "OK",
                "warning_threshold": planner.AGENT_SPAWN_WARNING_THRESHOLD,
                "hard_limit": planner.AGENT_SPAWN_HARD_LIMIT,
            },
        },
        path_compilation={
            "source": "path_spec_file",
            "outer_node_count": 4,
            "path_node_count": len(nodes),
            "decision_points_resolved": 1,
            "call_frames": [
                {
                    "parent_node": "Generate2",
                    "module": "generate.aisop.json",
                    "entry_node": "Start",
                    "entry_resolution": "declared_start",
                    "repeated_module": True,
                    "occurrence_count": 2,
                }
            ],
        },
    )
    return entry, module


def extend_payload(**overrides) -> dict:
    payload = {
        "parent_node": "Generate2",
        "route_selections": {
            "generate.Check__at__Generate2": "Yes",
            "generate.PauseHuman__at__Generate2": "Approved",
        },
        "reason": "the human answer approves continuing past the paused branch",
        "authority": {"question_id": QUESTION_ID},
    }
    payload.update(overrides)
    return payload


# The outer creator path around the defect, trimmed to what the boundary needs.
PATH = ["ModifyStep", "Generate2", "QualityGate", "ReviewFinalize"]
SUBFLOW = [
    "generate.Start__at__Generate2",
    "generate.ThreeDimTest__at__Generate2",
    "generate.PostGenCheck__at__Generate2",
]


def write_aisop(path: Path, functions: dict) -> None:
    payload = [
        {"role": "system", "content": {"protocol": "AIAP V1.0.0", "version": "1"}},
        {"role": "user", "content": {"functions": functions}},
    ]
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def write_index(cache_dir: Path, target: Path, nodes: list[str], **overrides) -> dict:
    index = {
        "target": str(target),
        "trace_id": "face4-test",
        "aiap_name": "demo",
        "engine_version": "6.16.0",
        "user_message": "evolve the creator",
        "started_at": "2026-08-01T00:00:00+00:00",
        "cache_schema_version": "1.0",
        "nodes_in_path": list(nodes),
        "nodes_status": {},
        "dispatch_plan": {
            node: {"execute_mode": "inline", "expected_agent_id": "inline_planned"}
            for node in nodes
        },
        "status": "in_progress",
    }
    index.update(overrides)
    (cache_dir / "_index.json").write_text(
        json.dumps(index, ensure_ascii=False), encoding="utf-8"
    )
    return index


def persist_plan(cache_dir: Path, node: str) -> None:
    """Satisfy the v6.14.2 PLAN barrier for ``node``."""
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.setdefault("nodes_status", {}).setdefault(node, {})["next_node_plan"] = {
        "node": node,
        "execute_mode": "inline",
        "expected_agent_id": "inline_planned",
        "planned_action": "Execute the selected node",
        "MUST_render_node_info": "YES",
        "MUST_output_next_node_plan": "YES",
        "report_MUST_align_user_summary": "YES",
        "node_workflow": [
            "① Output NEXT-NODE PLAN and persist to _index",
            "② Execute STRICTLY per NEXT-NODE PLAN",
            "③ Output node info",
        ],
        "RULE": "MUST ALL BE YES",
    }
    index["nodes_status"][node]["next_node_plan_persistence"] = {
        "phase": "before_execution",
        "persisted_at": "2026-08-01T00:00:00+00:00",
        "provenance_owner": "agent_update_index",
        "dispatch_bound": True,
    }
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")


def node_payload(**updates) -> dict:
    payload = {
        "status": "PASS",
        "completed": True,
        "output": "result",
        "user_summary": "The node completed its declared work.",
        "tool_calls": 3,
        "steps_done": ["step1", "step2"],
        "steps_remaining": [],
    }
    payload.update(updates)
    return payload


def read_index(cache_dir: Path) -> dict:
    return json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def seeded(tmp_path: Path, **overrides):
    target = tmp_path / "main.aisop.json"
    write_aisop(
        target,
        {node: {"step1": "one", "step2": "two"} for node in PATH},
    )
    write_index(tmp_path, target, PATH, **overrides)
    persist_plan(tmp_path, "Generate2")
    return target


# --------------------------------------------- 1. PARTIAL+completed=false rejected
def test_terminal_status_with_completed_false_is_rejected(tmp_path):
    seeded(tmp_path)

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "Generate2",
        node_payload(status="PARTIAL", completed=False, steps_remaining=["step2"]),
    )

    assert result["status"] == "error"
    joined = " ".join(result["errors"])
    assert "STATUS_COMPLETION_INCONSISTENT" in joined
    assert "'PARTIAL'" in joined and "terminal" in joined
    # the contradiction never reaches disk, so no consumer can act on it
    assert not (tmp_path / "demo.Generate2.json").exists()
    assert "Generate2" not in read_index(tmp_path).get("last_completed_node", "")


def test_every_terminal_status_requires_completed_true(tmp_path):
    for status in ("PASS", "FAIL", "PARTIAL", "DEGRADED", "ABORTED"):
        result: dict = {"status": "ok", "errors": [], "hints": []}
        assert (
            writer._validate_status_completion_consistency(
                {"status": status, "completed": False}, result
            )
            is False
        ), status
        assert result["status"] == "error"
        ok: dict = {"status": "ok", "errors": [], "hints": []}
        assert writer._validate_status_completion_consistency(
            {"status": status, "completed": True}, ok
        )


# --------------------------------------------- 2. WAITING_USER+completed=false legal
def test_waiting_user_with_completed_false_is_accepted_and_persisted(tmp_path):
    seeded(tmp_path)

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "Generate2",
        node_payload(
            status="WAITING_USER",
            completed=False,
            question="Which volume ruling applies?",
            steps_done=["step1"],
            steps_remaining=["step2"],
        ),
    )
    cache = json.loads((tmp_path / "demo.Generate2.json").read_text(encoding="utf-8"))
    index = read_index(tmp_path)

    assert result["status"] == "ok"
    assert cache["status"] == "WAITING_USER"
    assert cache["completed"] is False
    # completed is mirrored into nodes_status so consumers stop guessing from status
    assert index["nodes_status"]["Generate2"]["status"] == "WAITING_USER"
    assert index["nodes_status"]["Generate2"]["completed"] is False


def test_message_pending_with_completed_true_is_rejected(tmp_path):
    seeded(tmp_path)

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "Generate2",
        node_payload(status="MESSAGE_PENDING", completed=True, message="forward me"),
    )

    assert result["status"] == "error"
    assert "STATUS_COMPLETION_INCONSISTENT" in " ".join(result["errors"])


# ------------------------------------ 3. a non-terminal node never advances the pointer
def test_non_terminal_node_does_not_advance_last_completed_node(tmp_path):
    seeded(tmp_path, last_completed_node="ModifyStep")

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "Generate2",
        node_payload(
            status="WAITING_USER",
            completed=False,
            question="Which volume ruling applies?",
            steps_done=["step1"],
            steps_remaining=["step2"],
        ),
    )
    index = read_index(tmp_path)

    assert result["status"] == "ok"
    assert index["last_completed_node"] == "ModifyStep"


def test_terminal_completed_node_still_advances_last_completed_node(tmp_path):
    """Negative control: the guard must not freeze legitimate advancement."""
    seeded(tmp_path, last_completed_node="ModifyStep")

    result = writer.write_node_cache(
        tmp_path, "demo", "Generate2", node_payload(status="PARTIAL", completed=True)
    )
    index = read_index(tmp_path)

    assert result["status"] == "ok"
    assert index["last_completed_node"] == "Generate2"
    assert index["nodes_status"]["Generate2"]["completed"] is True


def test_non_terminal_parent_cannot_declare_a_terminal_subflow(tmp_path):
    target = tmp_path / "main.aisop.json"
    write_aisop(target, {node: {"step1": "one"} for node in PATH})
    write_index(tmp_path, target, PATH + SUBFLOW)
    persist_plan(tmp_path, "Generate2")
    trace = {
        "node": "Generate2",
        "delegations": [
            {
                "resolved_module_path": str(tmp_path / "generate.aisop.json"),
                "nodes_walked": list(SUBFLOW),
                "reached_terminal": True,
                "subflow_tool_calls": 29,
            }
        ],
    }

    result = writer.write_node_cache(
        tmp_path,
        "demo",
        "Generate2",
        node_payload(
            status="WAITING_USER",
            completed=False,
            question="unresolved RED",
            steps_done=["step1"],
            steps_remaining=["step2"],
            sub_delegation_trace=trace,
        ),
    )

    assert result["status"] == "error"
    assert "SUB_DELEGATION_TRACE_PREMATURE_TERMINAL" in " ".join(result["errors"])


# --------------------------------- 4. the pause boundary stays on the same Generate2
def test_pause_binds_to_the_node_that_still_owes_work(tmp_path):
    index = {
        "nodes_in_path": PATH,
        "nodes_status": {
            "ModifyStep": {"status": "PASS", "completed": True},
            "Generate2": {"status": "WAITING_USER", "completed": False},
        },
        "current_node": "Generate2",
    }

    assert resume_plans.is_terminal_occurrence(index, "ModifyStep") is True
    assert resume_plans.is_terminal_occurrence(index, "Generate2") is False
    assert resume_plans.resolve_successor_occurrence(index) == "Generate2"

    result: dict = {"status": "ok", "errors": []}
    assert gate.resolve_pause_entry_node(index, result) == "Generate2"
    # binding to itself is not a rebound, so nothing is audited as a rejection
    assert "resume_boundary_audit" not in index


def test_completed_false_defeats_a_legacy_terminal_status(tmp_path):
    """The exact cache/117 shape: PARTIAL+completed=false must not retire the node."""
    index = {
        "nodes_in_path": PATH,
        "nodes_status": {
            "ModifyStep": {"status": "PASS", "completed": True},
            "Generate2": {"status": "PARTIAL", "completed": False},
        },
        "current_node": "Generate2",
    }

    assert resume_plans.is_terminal_occurrence(index, "Generate2") is False

    result: dict = {"status": "ok", "errors": []}
    assert gate.resolve_pause_entry_node(index, result) == "Generate2"


def test_absent_completed_keeps_the_historical_status_only_reading(tmp_path):
    """Negative control: pre-FACE4 caches that never recorded completed still work."""
    index = {
        "nodes_in_path": PATH,
        "nodes_status": {"ModifyStep": {"status": "PASS"}, "Generate2": {"status": "PARTIAL"}},
        "current_node": "Generate2",
    }

    assert resume_plans.is_terminal_occurrence(index, "Generate2") is True
    assert resume_plans.resolve_successor_occurrence(index) == "QualityGate"


# ------------- 5. the dynamic continuation occurrences sit BEFORE the outer QualityGate
def test_dynamic_subflow_continuation_is_ordered_before_the_outer_successor():
    continuation = [
        "generate.PauseHuman__at__Generate2",
        "generate.ApplyFixes__at__Generate2",
        "generate.SaveDraft__at__Generate2",
        "generate.ReflectionCheck__at__Generate2",
    ]
    nodes = ["ModifyStep", "Generate2"] + continuation + ["QualityGate", "ReviewFinalize"]
    index = {
        "nodes_in_path": nodes,
        "nodes_status": {
            "ModifyStep": {"status": "PASS", "completed": True},
            "Generate2": {"status": "WAITING_USER", "completed": False},
        },
    }

    assert nodes.index("QualityGate") > max(nodes.index(node) for node in continuation)
    # the boundary is the paused parent, never the outer successor
    assert resume_plans.resolve_successor_occurrence(index) == "Generate2"
    # and once the parent's own remaining work is done the walk enters the subflow,
    # not QualityGate
    index["nodes_status"]["Generate2"] = {"status": "PARTIAL", "completed": True}
    assert (
        resume_plans.resolve_successor_occurrence(index, after="Generate2")
        == "generate.PauseHuman__at__Generate2"
    )


def test_frame_continuation_lands_inside_the_frame_before_the_outer_successor(tmp_path):
    entry, _ = frame_fixture(tmp_path)

    result = planner.extend_nested_frame(entry, tmp_path, extend_payload())
    index = read_index(tmp_path)
    path = index["nodes_in_path"]

    assert result["status"] == "ok", result["errors"]
    assert result["appended"] == [
        "generate.PauseHuman__at__Generate2",
        "generate.ApplyFixes__at__Generate2",
        "generate.SaveDraft__at__Generate2",
    ]
    assert result["inserted_before"] == "QualityGate"
    # every continuation occurrence precedes the outer successor
    assert all(
        path.index(node) < path.index("QualityGate") for node in result["appended"]
    )
    # ...and directly continues its own frame rather than starting a new one
    assert path.index("generate.PauseHuman__at__Generate2") == (
        path.index("generate.Check__at__Generate2") + 1
    )
    # the outer numbering is untouched: no new outer node, no new Sub Agent
    assert index["dispatch_accounting"]["outer_node_count"] == 4
    assert index["dispatch_accounting"]["agent_spawn_count"] == 4
    for node in result["appended"]:
        assert index["dispatch_plan"][node]["execute_mode"] == "inline"
        assert index["dispatch_plan"][node]["execution_scope"] == "nested_same_executor"
        assert index["dispatch_plan"][node]["nested_agent_spawn_allowed"] is False
    record = index["path_compilation"]["frame_continuations"][-1]
    assert record["parent_node"] == "Generate2"
    assert record["authority_question_id"] == QUESTION_ID


def test_repaired_and_continued_index_still_validates_against_the_schema(tmp_path):
    """The state a repair + continuation leaves behind must stay writable.

    Both operations persist through ``atomic_write_json``, which does not
    validate, while every later ``agent_update_index`` merge does. A shape the
    schema rejects therefore locks the whole cache out of further machine
    updates without failing at the moment it was written.
    """
    validator = load_tool("face4_validator", "cache_tool_lib.py")
    entry, _ = frame_fixture(tmp_path)
    planner.extend_nested_frame(entry, tmp_path, extend_payload())
    index = read_index(tmp_path)
    index["resume_boundary_audit"] = [
        {
            "event": "resume_boundary_repaired",
            "resolver": "human_intent_gate.repair_resume_boundary",
            "at": "2026-08-01T00:00:00+00:00",
            "provenance_owner": "human_intent_gate",
        }
    ]

    assert validator.validate_soft(index, "_index") == []
    # node_occurrences stays the re-entry-only ledger (visit >= 2, reentered_from):
    # a continuation is provenance-recorded once, in frame_continuations.
    assert "node_occurrences" not in index
    record = index["path_compilation"]["frame_continuations"][-1]
    assert record["appended"] == ["generate.PauseHuman__at__Generate2"] + [
        f"generate.{name}__at__Generate2" for name in ("ApplyFixes", "SaveDraft")
    ]
    assert record["provenance_owner"] == "generate_dispatch_plan"


def test_frame_continuation_refuses_a_retired_parent(tmp_path):
    entry, _ = frame_fixture(tmp_path)
    index = read_index(tmp_path)
    index["nodes_status"]["Generate2"] = {"status": "PARTIAL", "completed": True}
    write_json(tmp_path / "_index.json", index)

    result = planner.extend_nested_frame(entry, tmp_path, extend_payload())

    assert result["status"] == "error"
    assert "FRAME_EXTENSION_PARENT_NOT_PAUSED" in " ".join(result["errors"])
    assert read_index(tmp_path)["nodes_in_path"] == index["nodes_in_path"]


def test_frame_continuation_refuses_selections_that_rewrite_executed_history(tmp_path):
    entry, _ = frame_fixture(tmp_path)
    index = read_index(tmp_path)
    # the frame on disk actually walked Start -> Check; claim it walked something else
    index["nodes_in_path"][3] = "generate.ApplyFixes__at__Generate2"
    index["dispatch_plan"]["generate.ApplyFixes__at__Generate2"] = index[
        "dispatch_plan"
    ].pop("generate.Check__at__Generate2")
    write_json(tmp_path / "_index.json", index)

    result = planner.extend_nested_frame(entry, tmp_path, extend_payload())

    assert result["status"] == "error"
    assert "FRAME_EXTENSION_PREFIX_DIVERGED" in " ".join(result["errors"])


def test_frame_continuation_requires_the_human_routing_authority(tmp_path):
    entry, _ = frame_fixture(tmp_path)

    result = planner.extend_nested_frame(
        entry, tmp_path, extend_payload(authority={"question_id": "choice_other"})
    )

    assert result["status"] == "error"
    assert "FRAME_EXTENSION_AUTHORITY_MISSING" in " ".join(result["errors"])
    assert "frame_continuations" not in read_index(tmp_path)["path_compilation"]


# ------------------------------ 6. resume never replays steps the node already finished
def test_resume_attempt_carries_only_the_remaining_steps(tmp_path):
    seeded(
        tmp_path,
        current_node="Generate2",
        last_completed_node="ModifyStep",
        nodes_status={"ModifyStep": {"status": "PASS", "completed": True}},
    )
    writer.write_node_cache(
        tmp_path,
        "demo",
        "Generate2",
        node_payload(
            status="WAITING_USER",
            completed=False,
            question="unresolved RED",
            steps_done=["step1"],
            steps_remaining=["step2"],
        ),
    )
    cache = json.loads((tmp_path / "demo.Generate2.json").read_text(encoding="utf-8"))

    index = read_index(tmp_path)
    index["resume_ticket"] = {
        "ticket_id": "resume_face4",
        "status": "READY",
        "kind": "human_answer",
        "entry_node": "Generate2",
        "trace_id": index["trace_id"],
    }
    plan = resume_plans.build_resume_plan("Generate2", "inline", "inline_planned")
    event = resume_plans.append_resume_plan_event(index, plan)

    assert cache["steps_done"] == ["step1"]
    assert cache["steps_remaining"] == ["step2"]
    # the attempt binds to the same paused node, and every earlier node stays retired
    assert event["node"] == "Generate2"
    assert event["completed_nodes_before_resume"] == ["ModifyStep"]
    assert "Generate2" not in event["completed_nodes_before_resume"]
    assert index["resume_ticket"]["status"] == "CONSUMED"


def test_a_genuinely_retired_node_can_never_be_resumed(tmp_path):
    """Negative control: the fix must not make terminal nodes replayable."""
    index = {
        "trace_id": "face4-test",
        "nodes_in_path": PATH,
        "nodes_status": {"ModifyStep": {"status": "PASS", "completed": True}},
        "dispatch_plan": {"ModifyStep": {"execute_mode": "inline"}},
        "resume_ticket": {
            "ticket_id": "resume_face4",
            "status": "READY",
            "kind": "human_answer",
            "entry_node": "ModifyStep",
            "trace_id": "face4-test",
        },
    }
    plan = resume_plans.build_resume_plan("ModifyStep", "inline", "inline_planned")

    try:
        resume_plans.append_resume_plan_event(index, plan)
    except ValueError as exc:
        assert "cannot be replayed by resume" in str(exc)
    else:  # pragma: no cover - the guard must fire
        raise AssertionError("a terminal node was accepted as a resume boundary")
