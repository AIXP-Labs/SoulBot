from __future__ import annotations

import importlib.util
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
TOOLS = ENGINE / "python_tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from json_schema_validator import SchemaValidator  # noqa: E402


def load_tool(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, TOOLS / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


gate = load_tool("execute_engine_human_resume_gate", "human_intent_gate.py")
prepare = load_tool("execute_engine_human_resume_cache", "prepare_cache.py")
observer = load_tool(
    "execute_engine_human_resume_observer", "public_delivery_observer.py"
)
agent_ids = load_tool(
    "execute_engine_human_resume_agent_ids", "agent_id_generator.py"
)
index_updates = load_tool(
    "execute_engine_human_resume_index_updates", "agent_update_index.py"
)
resume_plans = load_tool(
    "execute_engine_human_resume_plans", "resume_plan.py"
)


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def guarded_prompt(body: str) -> str:
    return f"·····\n\n{body}\n\n·····\n"


def choice_payload() -> dict:
    prompt = guarded_prompt(
        "🤖 如何继续当前节点？\n"
        "1. 保持原计划\n"
        "2. 采用根因修复\n"
        "3. 取消任务\n"
        "也可以输入准确的具体要求。"
    )
    return {
        "question": "🤖 如何继续当前节点？",
        "public_prompt": prompt,
        "options": [
            {
                "index": 1,
                "kind": "resume",
                "label": "保持原计划",
                "intent": "resume_original",
                "aliases": ["原计划"],
            },
            {
                "index": 2,
                "kind": "resume",
                "label": "采用根因修复",
                "intent": "root_fix",
                "aliases": ["根因修复"],
            },
            {
                "index": 3,
                "kind": "cancel",
                "label": "取消任务",
                "intent": "cancel",
                "aliases": ["取消"],
            },
        ],
        "allow_free_text": True,
        "numeric_reply_enabled": True,
        "recommendation": {
            "index": 2,
            "rationale": "保持协议与状态一致。",
            "binding": False,
        },
        "reason_code": "NODE_RUNTIME_DOUBT",
        "pause_scope": "business_node",
    }


def prepared_cache(tmp_path: Path) -> tuple[dict, Path]:
    write_json(
        tmp_path / "main.aisop.json",
        [{"role": "system", "content": {"version": "6.14.23"}}],
    )
    context = prepare.prepare_execution_context(
        "进化指定的执行引擎",
        engine_aiap_dir=tmp_path,
        session_id="session-resume",
        origin_channel="web",
        requested_model="claude-opus-5",
    )
    assert context is not None
    cache_dir = Path(context["cache_dir"])
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(
        current_node="PipelineStart",
        last_completed_node="PipelineEntry",
        package_name="soulbot_creator_evolution",
        aiap_name="soulbot_creator_evolution",
        loading_mode="node",
        engine_file="node_engine.aisop.json",
        target="D:/work/creator/main.aisop.json",
        nodes_status={
            "Start": {"status": "PASS"},
            "NLU": {"status": "PASS"},
            "PipelineEntry": {"status": "PASS"},
        },
        dispatch_plan={"PipelineStart": {"execute_mode": "agent"}},
    )
    write_json(index_path, index)
    return context, cache_dir


def observe_choice(cache_dir: Path) -> None:
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    pending = index["pending_human_choice"]
    pending.update(delivery_status="OBSERVED", delivery_channel="web")
    write_json(index_path, index)


def test_node_discovered_doubt_pauses_atomically_without_terminalizing(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)

    result = gate.pause_with_choice(cache_dir, choice_payload())
    stored = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert result["state"] == "WAITING_USER"
    assert result["entry_node"] == "PipelineStart"
    assert stored["status"] == "waiting_user"
    assert stored["pipeline_state"] == "WAITING_USER"
    assert stored["current_node"] == "PipelineStart"
    assert stored["last_completed_node"] == "PipelineEntry"
    assert stored["human_doubt_gate"]["execution_frozen"] is True
    assert stored["resume_checkpoint"]["entry_node"] == "PipelineStart"
    assert stored["nodes_status"]["PipelineEntry"]["status"] == "PASS"


def test_human_answer_reuses_same_cache_and_arms_exact_node_resume(tmp_path):
    first, cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)

    resumed = prepare.prepare_execution_context(
        "2",
        engine_aiap_dir=tmp_path,
        session_id="session-resume",
        origin_channel="web",
        requested_model="claude-opus-5",
    )
    assert resumed is not None
    stored = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))
    conversation = json.loads(
        (tmp_path / ".execution_cache/conversation_context.json").read_text(
            encoding="utf-8"
        )
    )

    assert resumed["cache_dir"] == first["cache_dir"]
    assert resumed["turn_id"] == first["turn_id"]
    assert resumed["entry_mode"] == "resume"
    assert resumed["resume_kind"] == "human_answer"
    assert resumed["router_entry_required"] is False
    assert resumed["resume_entry_node"] == "PipelineStart"
    assert stored["status"] == "in_progress"
    assert stored["pipeline_state"] == "RUNNING"
    assert stored["current_node"] == "PipelineStart"
    assert stored["resume_ticket"]["status"] == "READY"
    assert stored["resume_ticket"]["entry_node"] == "PipelineStart"
    assert stored["resume_ticket"]["user_answer"] == "2"
    assert stored["pending_human_choice"]["selected"]["intent"] == "root_fix"
    assert stored["nodes_status"]["Start"]["status"] == "PASS"
    assert stored["dispatch_plan"]["PipelineStart"]["execute_mode"] == "agent"
    assert len(conversation["turns"]) == 1
    assert conversation["turns"][0]["status"] == "in_progress"


def test_agent_resume_persists_attempt_plan_without_replacing_logical_plan(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)
    gate.resume_waiting_execution(cache_dir, "2", origin_channel="web")
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    original_plan = {"node": "PipelineStart", "planned_action": "Original node work."}
    index["dispatch_records"] = {
        "PipelineStart": {
            "node": "PipelineStart",
            "expected_agent_id": "auto-old00001",
        }
    }
    index["dispatch_plan"]["PipelineStart"]["expected_agent_id"] = "auto-old00001"
    index["nodes_status"]["PipelineStart"] = {
        "next_node_plan": original_plan,
        "next_node_plan_persistence": {
            "phase": "before_execution",
            "provenance_owner": "agent_update_index",
            "dispatch_bound": True,
            "persisted_at": "2026-07-31T00:00:00+00:00",
        },
    }
    write_json(index_path, index)

    result = agent_ids.generate_agent_id(
        cache_dir,
        "PipelineStart",
        "auto",
        parent_trace_id=index["trace_id"],
        resume=True,
    )
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert result["resume_plan"]["node"] == "PipelineStart"
    assert result["resume_plan"]["expected_agent_id"] == result["expected_agent_id"]
    assert "[root_fix]" in result["resume_plan"]["planned_action"]
    assert "resume the interrupted node" in result["resume_plan"]["planned_action"]
    assert stored["nodes_status"]["PipelineStart"]["next_node_plan"] == original_plan
    assert stored["resume_plan_events"][-1]["status"] == "PERSISTED"
    assert stored["resume_plan_events"][-1]["source_kind"] == "human_answer"
    assert stored["resume_ticket"]["status"] == "CONSUMED"


def test_inline_resume_persists_attempt_plan_without_replacing_logical_plan(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)
    gate.resume_waiting_execution(cache_dir, "2", origin_channel="web")
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    original_plan = {"node": "PipelineStart", "planned_action": "Original inline work."}
    index["dispatch_plan"]["PipelineStart"] = {
        "execute_mode": "inline",
        "expected_agent_id": "inline_planned",
    }
    index["nodes_status"]["PipelineStart"] = {
        "next_node_plan": original_plan,
        "next_node_plan_persistence": {
            "phase": "before_execution",
            "provenance_owner": "agent_update_index",
            "dispatch_bound": True,
            "persisted_at": "2026-07-31T00:00:00+00:00",
        },
    }
    write_json(index_path, index)
    plan = resume_plans.build_index_plan(
        index, "PipelineStart", "inline", "inline_planned"
    )

    result = index_updates.persist_resume_attempt_plan(cache_dir, plan)
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert result["event"]["source_kind"] == "human_answer"
    assert stored["nodes_status"]["PipelineStart"]["next_node_plan"] == original_plan
    assert stored["active_resume_attempt"]["plan"] == plan
    assert stored["resume_ticket"]["status"] == "CONSUMED"


def test_legacy_nested_inline_resume_gets_canonical_inline_identity(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)
    gate.resume_waiting_execution(cache_dir, "2", origin_channel="web")
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["dispatch_plan"]["PipelineStart"] = {
        "execute_mode": "inline",
        "execution_scope": "nested_same_executor",
        "nested_agent_spawn_allowed": False,
    }
    write_json(index_path, index)
    plan = resume_plans.build_index_plan(
        index, "PipelineStart", "inline", "inline_planned"
    )

    result = index_updates.persist_resume_attempt_plan(cache_dir, plan)

    assert result["status"] == "ok"
    assert result["event"]["expected_agent_id"] == "inline_planned"


def test_terminal_node_cannot_be_replayed_by_a_resume_ticket(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)
    gate.resume_waiting_execution(cache_dir, "2", origin_channel="web")
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["dispatch_plan"]["PipelineStart"] = {
        "execute_mode": "inline",
        "expected_agent_id": "inline_planned",
    }
    index.setdefault("nodes_status", {})["PipelineStart"] = {"status": "PASS"}
    write_json(index_path, index)
    plan = resume_plans.build_resume_plan(
        "PipelineStart", "inline", "inline_planned"
    )

    result = index_updates.persist_resume_attempt_plan(cache_dir, plan)
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "error"
    assert any("terminal node" in error for error in result["errors"])
    assert stored["resume_ticket"]["status"] == "READY"
    assert "resume_plan_events" not in stored


def test_generic_update_cannot_advance_current_node(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)

    result = index_updates.update_index(
        cache_dir,
        {"current_node": "ModifyStep"},
    )
    stored = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))

    assert result["status"] == "error"
    assert any("CURRENT_NODE_TRANSITION_FORBIDDEN" in error for error in result["errors"])
    assert stored["current_node"] == "PipelineStart"


def test_generic_update_cannot_clear_nonfinal_current_node(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_in_path"] = ["PipelineStart", "ModifyStep"]
    index["nodes_status"]["PipelineStart"] = {"status": "PASS"}
    write_json(index_path, index)

    result = index_updates.update_index(cache_dir, {"current_node": None})
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "error"
    assert result["errors"] == [
        "CURRENT_NODE_CLEAR_FORBIDDEN: only the terminal final occurrence may clear current_node"
    ]
    assert stored["current_node"] == "PipelineStart"


def test_invalid_choice_stays_paused_in_same_cache_without_router_restart(tmp_path):
    first, cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)

    waiting = prepare.prepare_execution_context(
        "99",
        engine_aiap_dir=tmp_path,
        session_id="session-resume",
        origin_channel="web",
    )
    assert waiting is not None
    stored = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))

    assert waiting["cache_dir"] == first["cache_dir"]
    assert waiting["entry_mode"] == "waiting_user"
    assert waiting["router_entry_required"] is False
    assert stored["status"] == "waiting_user"
    assert stored["current_node"] == "PipelineStart"
    assert "resume_ticket" not in stored


def test_host_finalization_preserves_valid_waiting_user_pause(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["delivery_observation"] = {
        "status": "PARTIAL",
        "observer": "test",
        "observation_level": "L2B_SOULBOT_PERSISTED",
        "expected_node_blocks": 1,
        "observed_node_blocks": 0,
        "router_execution": {
            "status": "FAIL",
            "code": "NONTERMINAL_END_TURN",
            "router_evidence_present": True,
            "cache_status": "waiting_user",
            "mutates_public_text": False,
        },
    }
    write_json(index_path, index)

    finalized = prepare.finalize_execution_context(cache_dir, response_persisted=True)
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert finalized["status"] == "waiting_user"
    assert finalized["reason"] == "human_answer_required"
    assert stored["status"] == "waiting_user"
    assert stored["pipeline_state"] == "WAITING_USER"
    assert stored["current_node"] == "PipelineStart"
    assert "failure_code" not in stored
    assert stored["host_lifecycle"]["completion_authority"] == "host_hsaw_pause_guard"


def test_explicit_free_text_resumes_same_node_without_menu_inference(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)

    result = gate.resume_waiting_execution(
        cache_dir,
        "采用方案二，但保留原快照目录",
        origin_channel="telegram",
    )
    stored = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))

    assert result["state"] == "RESOLVED"
    assert result["resume_entry_node"] == "PipelineStart"
    assert stored["resume_ticket"]["user_answer"] == "采用方案二，但保留原快照目录"
    assert stored["human_doubt_gate"]["resolution"]["kind"] == "free_text"
    assert "selected" not in stored["human_doubt_gate"]["resolution"]


def test_second_runtime_pause_archives_resolved_choice_and_resumes_same_cache(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)
    before = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))
    first_question_id = before["pending_human_choice"]["question_id"]
    first = gate.resume_waiting_execution(cache_dir, "2", origin_channel="web")
    first_ticket_id = first["resume_ticket_id"]
    second_payload = choice_payload()
    second_payload["question"] = "🤖 Research1 发现新问题，如何继续？"
    second_payload["public_prompt"] = guarded_prompt(
        "🤖 Research1 发现新问题，如何继续？\n"
        "1. 保持原计划\n"
        "2. 采用根因修复\n"
        "3. 取消任务\n"
        "也可以输入准确的具体要求。"
    )

    paused = gate.pause_with_choice(cache_dir, second_payload)
    stored = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))

    assert paused["status"] == "ok"
    assert paused["state"] == "WAITING_USER"
    assert stored["pending_human_choice"]["question_id"] != first_question_id
    assert len(stored["human_choice_history"]) == 1
    assert stored["human_choice_history"][0]["question_id"] == first_question_id
    assert stored["human_choice_history"][0]["status"] == "RESOLVED"
    assert stored["human_resume_history"][-1]["status"] == "PAUSED_AGAIN"
    observe_choice(cache_dir)
    resumed = gate.resume_waiting_execution(cache_dir, "1", origin_channel="web")

    assert resumed["state"] == "RESOLVED"
    assert resumed["resume_ticket_id"] != first_ticket_id


def test_normal_mode_second_pause_keeps_fixed_resume_plan_authority(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(
        current_node="Start",
        last_completed_node=None,
        loading_mode="normal",
        engine_file="normal_engine.aisop.json",
        dispatch_plan=None,
        nodes_in_path=None,
        nodes_status={},
    )
    plan = resume_plans.build_resume_plan(
        "Start",
        "inline",
        "inline_planned",
        user_language=index.get("user_language"),
        position=1,
        total=6,
        engine_version=index.get("engine_version"),
    )
    index["route_selection_resume"] = {"resume_plan_fields": plan}
    write_json(index_path, index)

    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)
    first_resume = gate.resume_waiting_execution(cache_dir, "1", origin_channel="web")
    after_first_answer = json.loads(index_path.read_text(encoding="utf-8"))
    first_plan = after_first_answer["resume_ticket"]["resume_plan_fields"]
    first_persist = index_updates.persist_resume_attempt_plan(cache_dir, first_plan)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)
    second_resume = gate.resume_waiting_execution(cache_dir, "1", origin_channel="web")
    after_second_answer = json.loads(index_path.read_text(encoding="utf-8"))
    second_plan = after_second_answer["resume_ticket"]["resume_plan_fields"]
    second_persist = index_updates.persist_resume_attempt_plan(cache_dir, second_plan)
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert first_resume["status"] == "ok"
    assert first_persist["status"] == "ok", first_persist["errors"]
    assert second_resume["status"] == "ok"
    assert second_persist["status"] == "ok", second_persist["errors"]
    assert stored["resume_ticket"]["status"] == "CONSUMED"
    assert stored["resume_ticket"]["resume_continuation"] is True
    assert first_plan == second_plan == stored["resume_ticket"]["resume_plan_fields"]
    assert "[resume_original]" in second_plan["planned_action"]
    assert [event["attempt"] for event in stored["resume_plan_events"]] == [1, 2]
    assert stored["active_resume_attempt"]["status"] == "PERSISTED"


def test_in_progress_checkpoint_reentry_bypasses_router_without_human_answer(tmp_path):
    first, cache_dir = prepared_cache(tmp_path)

    resumed = prepare.prepare_execution_context(
        "",
        engine_aiap_dir=tmp_path,
        session_id="session-resume",
        origin_channel="web",
    )

    assert resumed is not None
    assert resumed["cache_dir"] == first["cache_dir"]
    assert resumed["turn_id"] == first["turn_id"]
    assert resumed["entry_mode"] == "resume"
    assert resumed["resume_kind"] == "checkpoint_recovery"
    assert resumed["resume_entry_node"] == "PipelineStart"
    assert resumed["router_entry_required"] is False
    assert resumed["resume_ticket_id"].startswith("checkpoint_")
    stored = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))
    assert stored["checkpoint_resume_ticket"]["ticket_id"] == resumed["resume_ticket_id"]
    assert stored["checkpoint_resume_ticket"]["status"] == "READY"
    assert stored["checkpoint_resume_ticket"]["resume_plan_required"] is True


def test_runtime_pause_suspends_checkpoint_ticket_and_active_attempt(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)
    resumed = prepare.prepare_execution_context(
        "",
        engine_aiap_dir=tmp_path,
        session_id="session-resume",
        origin_channel="web",
    )
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["dispatch_plan"]["PipelineStart"] = {
        "execute_mode": "inline",
        "expected_agent_id": "inline_planned",
    }
    write_json(index_path, index)
    plan = resume_plans.build_resume_plan(
        "PipelineStart",
        "inline",
        "inline_planned",
    )
    persisted = index_updates.persist_resume_attempt_plan(cache_dir, plan)

    paused = gate.pause_with_choice(cache_dir, choice_payload())
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert resumed["resume_ticket_id"].startswith("checkpoint_")
    assert persisted["status"] == "ok"
    assert paused["state"] == "WAITING_USER"
    assert stored["checkpoint_resume_ticket"]["status"] == "PAUSED_AGAIN"
    assert stored["active_resume_attempt"]["status"] == "PAUSED_AGAIN"
    assert stored["active_resume_attempt"]["previous_status"] == "PERSISTED"
    assert stored["active_resume_attempt"]["paused_again_reason"] == "subsequent_hsaw_pause"
    event = stored["resume_plan_events"][-1]
    assert event["status"] == "PAUSED_AGAIN"
    assert event["paused_again_reason"] == "subsequent_hsaw_pause"
    schema = json.loads(
        (TOOLS / "schemas/_index.schema.json").read_text(encoding="utf-8")
    )
    validation_probe = {
        "engine_version": "6.14.23",
        "user_message": "test",
        "status": "waiting_user",
        "started_at": "2026-09-01T00:00:00+00:00",
        "cache_schema_version": "1.0",
        "trace_id": "pause-schema-test",
        "resume_plan_events": [event],
    }
    assert SchemaValidator(schema).validate(validation_probe) == []
    assert SchemaValidator(schema).validate(stored) == []
    assert stored["human_resume_history"][-1]["ticket_kind"] == "checkpoint_recovery"


def test_split_resume_commit_repairs_context_and_keeps_same_cache(tmp_path):
    first, cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)
    finalized = prepare.finalize_execution_context(cache_dir, response_persisted=True)
    assert finalized["status"] == "waiting_user"

    armed = gate.resume_waiting_execution(cache_dir, "2", origin_channel="web")
    assert armed["state"] == "RESOLVED"
    context_path = tmp_path / ".execution_cache/conversation_context.json"
    context_before = json.loads(context_path.read_text(encoding="utf-8"))
    assert context_before["turns"][0]["status"] == "waiting_user"

    resumed = prepare.prepare_execution_context(
        "",
        engine_aiap_dir=tmp_path,
        session_id="session-resume",
        origin_channel="web",
    )
    context_after = json.loads(context_path.read_text(encoding="utf-8"))

    assert resumed is not None
    assert resumed["cache_dir"] == first["cache_dir"]
    assert resumed["entry_mode"] == "resume"
    assert resumed["resume_kind"] == "human_answer"
    assert resumed["router_entry_required"] is False
    assert len(context_after["turns"]) == 1
    assert context_after["turns"][0]["status"] == "in_progress"


def test_missing_waiting_cache_fails_closed_without_creating_fresh_turn(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)
    finalized = prepare.finalize_execution_context(cache_dir, response_persisted=True)
    assert finalized["status"] == "waiting_user"
    cache_dir.rename(cache_dir.parent / "orphaned-waiting-cache")

    result = prepare.prepare_execution_context(
        "采用方案二",
        engine_aiap_dir=tmp_path,
        session_id="session-resume",
        origin_channel="web",
    )
    context = json.loads(
        (tmp_path / ".execution_cache/conversation_context.json").read_text(
            encoding="utf-8"
        )
    )

    assert result is None
    assert len(context["turns"]) == 1
    assert context["turns"][0]["status"] == "waiting_user"
    assert not (tmp_path / ".execution_cache/2").exists()


def test_cancel_observer_allows_historical_router_evidence_but_no_replay(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)
    gate.resume_waiting_execution(cache_dir, "3", origin_channel="web")
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["render_claim_events"] = {
        "business": [],
        "engine_self": [{"node": "Router.match"}],
    }
    write_json(index_path, index)

    result = observer._observe_router_execution(index, "任务已按你的选择取消。")

    assert result["status"] == "PASS"
    assert result["code"] == "HSAW_HUMAN_CHOICE_CANCELLED"


def test_engine_contract_has_explicit_same_node_resume_entry():
    main = json.loads((ENGINE / "main.aisop.json").read_text(encoding="utf-8"))
    normal = json.loads(
        (ENGINE / "normal_engine.aisop.json").read_text(encoding="utf-8")
    )
    node = json.loads((ENGINE / "node_engine.aisop.json").read_text(encoding="utf-8"))
    runtime = json.loads((ENGINE / "runtime_contract.json").read_text(encoding="utf-8"))

    graph = main[1]["content"]["aisop"]["main"]
    functions = main[1]["content"]["functions"]
    assert "entry -->|resume| resumeExec" in graph
    assert "resumeExec --> engineExec" in graph
    assert "Do not repeat Router" in functions["resumeExec"]["step2"]
    assert functions["resumeExec"]["step1"].startswith("Reuse the entry precheck resume_projection;")
    assert "validate authority, emit ⚙ RESUME ENTRY once" in functions["resumeExec"]["step1"]
    assert "WAITING_USER_MENU_ONLY" in functions["entry"]["step1"]
    assert "Immediately execute the first remaining AISOP action" in functions["resumeExec"]["step2"]
    assert "never fall back" in functions["entry"]["Error"]
    for engine in (normal, node):
        program = engine[1]["content"]["functions"]["programExec"]
        assert "do not invoke generate_dispatch_plan.py" in program["step2"]
        assert "active_resume_attempt is PERSISTED" in program["step3"]
        assert "without another PLAN persist, authoring, rewrite, or emission" in program["step3"]
        assert (
            "--persist-resume-attempt-plan" in program["step3"]
            or "resume-attempt PLAN" in program["step3"]
        )
        assert "Do NOT call --prepare-node-render" in program["step3_5"]
        assert "--reentry-file" in program["step3_5"]
        assert "Terminal occurrences reject resume" in program["step3_6"]
        assert "never passes through Router" in program["step3_6"]
    resume = runtime["orchestrator"]["human_answer_resume"]
    assert "same cache" in resume["pause_transition"]
    assert "resolves that cache" in resume["answer_transition"]
    assert "Do not reroute" in resume["non_replay"]
    assert "resume-attempt PLAN" in resume["non_replay"]
    assert "⚙ RESUME ENTRY" in resume["resume_attempt_plan"]
    agent_source = (ROOT / "examples/simple/Soul_Agent/agent.py").read_text(
        encoding="utf-8"
    )
    prepare_source = (
        ENGINE / "python_tools/prepare_cache.py"
    ).read_text(encoding="utf-8")
    assert "refusing fresh Router fallback" in prepare_source
    assert "refusing fresh Router fallback" not in agent_source


def test_consumed_ticket_cannot_authorize_a_second_resume(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)
    gate.resume_waiting_execution(cache_dir, "2", origin_channel="web")
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["dispatch_plan"]["PipelineStart"] = {
        "execute_mode": "inline",
        "expected_agent_id": "inline_planned",
    }
    write_json(index_path, index)
    plan = resume_plans.build_index_plan(
        index, "PipelineStart", "inline", "inline_planned"
    )
    assert "[root_fix]" in plan["planned_action"]

    first = index_updates.persist_resume_attempt_plan(cache_dir, plan)
    spent = json.loads(index_path.read_text(encoding="utf-8"))

    assert first["status"] == "ok"
    assert spent["resume_ticket"]["status"] == "CONSUMED"
    assert spent["resume_ticket"]["consumed_at"]

    second = index_updates.persist_resume_attempt_plan(cache_dir, plan)
    still_spent = json.loads(index_path.read_text(encoding="utf-8"))

    assert second["status"] == "error"
    assert any("resume authority" in item for item in second["errors"])
    assert still_spent["resume_ticket"]["status"] == "CONSUMED"
    assert still_spent["resume_ticket"]["ticket_id"] == spent["resume_ticket"]["ticket_id"]
    assert len(still_spent["resume_plan_events"]) == 1


def test_v6_19_15_resume_plan_is_fast_and_requires_fixed_governance_fields(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)
    gate.resume_waiting_execution(cache_dir, "2", origin_channel="web")
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["engine_version"] = "6.19.15"
    index["dispatch_plan"]["PipelineStart"] = {
        "execute_mode": "inline",
        "expected_agent_id": "inline_planned",
    }
    write_json(index_path, index)

    plan = resume_plans.build_index_plan(
        index, "PipelineStart", "inline", "inline_planned"
    )
    assert plan["planned_action"].startswith("FAST ENTRY:")
    assert "[root_fix]" in plan["planned_action"]
    assert plan["thought_must_use_user_language"] == "yes"
    assert plan["align_axiom_0"] == "Human Sovereignty and Wellbeing"

    missing = dict(plan)
    missing.pop("thought_must_use_user_language")
    rejected = index_updates.persist_resume_attempt_plan(cache_dir, missing)
    assert rejected["status"] == "error"
    assert any("thought_must_use_user_language" in item for item in rejected["errors"])

    accepted = index_updates.persist_resume_attempt_plan(cache_dir, plan)
    assert accepted["status"] == "ok"


def test_retire_tickets_refuses_a_non_terminal_run(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)
    gate.resume_waiting_execution(cache_dir, "2", origin_channel="web")

    result = gate.retire_tickets(cache_dir)
    stored = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))

    assert result["status"] == "error"
    assert "not terminal" in result["errors"][0]
    assert stored["resume_ticket"]["status"] == "READY"


def test_terminal_run_leaves_no_ticket_ready_and_retirement_is_idempotent(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)
    gate.resume_waiting_execution(cache_dir, "2", origin_channel="web")
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["checkpoint_resume_ticket"] = {
        "ticket_id": "checkpoint_deadbeef",
        "kind": "checkpoint_recovery",
        "status": "PAUSED_AGAIN",
        "entry_node": "PipelineStart",
    }
    index["active_resume_attempt"] = {
        "event_id": "resume_plan_deadbeef",
        "sequence": 1,
        "attempt": 1,
        "source_kind": "human_answer",
        "source_id": index["resume_ticket"]["ticket_id"],
        "node": "PipelineStart",
        "execute_mode": "inline",
        "expected_agent_id": "inline_planned",
        "plan": resume_plans.build_resume_plan(
            "PipelineStart", "inline", "inline_planned"
        ),
        "original_logical_plan_preserved": True,
        "completed_nodes_before_resume": ["Start", "NLU", "PipelineEntry"],
        "engine_claims_before_resume": [],
        "status": "PAUSED_AGAIN",
        "boundary_delivery_status": "UNVERIFIED",
        "persisted_at": "2026-07-31T00:00:00+00:00",
        "provenance_owner": "resume_plan",
        "paused_again_at": "2026-07-31T00:01:00+00:00",
    }
    index.update(status="abandoned", pipeline_state="ABANDONED")
    write_json(index_path, index)

    first = gate.retire_tickets(cache_dir)
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert first["status"] == "ok"
    assert first["idempotent"] is False
    assert {item["status"] for item in first["retired"]} == {"RETIRED"}
    assert stored["resume_ticket"]["status"] == "RETIRED"
    assert stored["resume_ticket"]["previous_status"] == "READY"
    assert stored["resume_ticket"]["resume_plan_required"] is False
    assert stored["checkpoint_resume_ticket"]["status"] == "RETIRED"
    assert stored["checkpoint_resume_ticket"]["previous_status"] == "PAUSED_AGAIN"
    assert stored["active_resume_attempt"]["status"] == "RETIRED"
    assert stored["active_resume_attempt"]["retired_reason"] == "run_terminal:ABANDONED"
    retired_ids = {
        item["ticket_id"]
        for item in stored["human_resume_history"]
        if item.get("status") == "RETIRED"
    }
    assert retired_ids == {stored["resume_ticket"]["ticket_id"], "checkpoint_deadbeef"}

    second = gate.retire_tickets(cache_dir)
    unchanged = json.loads(index_path.read_text(encoding="utf-8"))

    assert second["status"] == "ok"
    assert second["idempotent"] is True
    assert second["retired"] == []
    assert unchanged == stored


def test_abandon_run_uses_one_authoritative_terminal_state(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)

    result = gate.abandon_run(cache_dir, "human_requested_freeze")
    stored = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert stored["status"] == "abandoned"
    assert stored["pipeline_state"] == "ABANDONED"
    assert stored["execution_complete"] is False
    assert stored["current_node"] is None
    assert stored["run_termination"]["terminal_state"] == "ABANDONED"
    assert stored["run_termination"]["last_current_node"] == "PipelineStart"
    assert stored["resume_prohibited"] is True


def test_declining_the_cancel_confirmation_represents_the_original_question(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)
    index_path = cache_dir / "_index.json"
    original_question_id = json.loads(index_path.read_text(encoding="utf-8"))[
        "pending_human_choice"
    ]["question_id"]

    held = gate.resume_waiting_execution(cache_dir, "取消", origin_channel="web")
    assert held["state"] == "WAITING_USER"
    assert held["reason_code"] == "CANCEL_LIKE_FREE_TEXT_REQUIRES_CONFIRMATION"
    observe_choice(cache_dir)

    declined = gate.resume_waiting_execution(cache_dir, "1", origin_channel="web")
    stored = json.loads(index_path.read_text(encoding="utf-8"))
    reopened = stored["pending_human_choice"]

    assert declined["state"] == "WAITING_USER"
    assert declined["reason_code"] == "CANCEL_DECLINED_ORIGINAL_QUESTION_REPRESENTED"
    assert declined["original_question_answered"] is False
    assert stored["human_doubt_gate"]["state"] == "WAITING_USER"
    assert stored["status"] == "waiting_user"
    assert stored["pipeline_state"] == "WAITING_USER"
    assert "resume_ticket" not in stored
    assert reopened["question"] == choice_payload()["question"]
    assert reopened["public_prompt"] == choice_payload()["public_prompt"]
    assert reopened["question_id"] != original_question_id
    assert reopened["reopened_from_question_id"] == original_question_id
    assert reopened["delivery_status"] == "PENDING"

    observe_choice(cache_dir)
    answered = gate.resume_waiting_execution(cache_dir, "2", origin_channel="web")
    final = json.loads(index_path.read_text(encoding="utf-8"))

    assert answered["state"] == "RESOLVED"
    assert final["pending_human_choice"]["selected"]["intent"] == "root_fix"
    assert final["resume_ticket"]["status"] == "READY"


def test_confirming_the_cancel_still_cancels_the_run(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)
    gate.resume_waiting_execution(cache_dir, "取消", origin_channel="web")
    observe_choice(cache_dir)
    index_path = cache_dir / "_index.json"
    before = json.loads(index_path.read_text(encoding="utf-8"))
    before["checkpoint_resume_ticket"] = {
        "ticket_id": "checkpoint_cancelled_run",
        "kind": "checkpoint_recovery",
        "status": "PAUSED_AGAIN",
        "entry_node": "PipelineStart",
    }
    before["active_resume_attempt"] = {
        "event_id": "resume_plan_cancelled_run",
        "node": "PipelineStart",
        "status": "PAUSED_AGAIN",
    }
    write_json(index_path, before)

    confirmed = gate.resume_waiting_execution(cache_dir, "2", origin_channel="web")
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert confirmed["state"] == "CANCELLED"
    assert confirmed["resume_mode"] is False
    assert stored["status"] == "abandoned"
    assert stored["pipeline_state"] == "ABANDONED"
    assert stored["execution_complete"] is False
    assert stored["current_node"] is None
    assert stored["abandoned_at"]
    assert stored["resume_prohibited"] is True
    assert stored["run_termination"]["terminal_state"] == "ABANDONED"
    assert stored["run_termination"]["last_current_node"] == "PipelineStart"
    assert stored["resume_ticket"]["status"] == "RETIRED"
    assert stored["resume_ticket"]["previous_status"] == "CANCELLED"
    assert stored["checkpoint_resume_ticket"]["status"] == "RETIRED"
    assert stored["active_resume_attempt"]["status"] == "RETIRED"
    assert stored["human_doubt_gate"]["active"] is False
    assert stored["human_doubt_gate"]["historical"] is True
    assert "cancel_confirmation_origin" not in stored


def target_gate_index(cache_dir):
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(
        status="waiting_user",
        pipeline_state="WAITING_USER",
        human_doubt_gate={
            "contract_version": "1.0",
            "state": "WAITING_USER",
            "reason_code": "TARGET_USER_GATE_PENDING",
            "execution_frozen": True,
            "provenance_owner": "human_intent_gate",
        },
        user_gates_presented={
            "EvolveStep": {
                "node": "EvolveStep",
                "question_id": "target-gate-evolve-step",
                "presented_at": "2026-07-29T00:00:00+00:00",
                "origin_channel": "web",
                "gate_kind": "target_user_gate",
                "evidence": "fixture target gate",
                "user_answer": None,
                "provenance_owner": "human_intent_gate",
            }
        },
        resume_checkpoint={"entry_node": "PipelineStart", "status": "WAITING_USER"},
    )
    write_json(index_path, index)
    return index_path


def test_declining_the_cancel_leaves_an_unanswered_target_gate_unanswered(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)
    index_path = target_gate_index(cache_dir)

    held = gate.resume_waiting_execution(cache_dir, "取消", origin_channel="web")
    assert held["state"] == "WAITING_USER"
    observe_choice(cache_dir)

    declined = gate.resume_waiting_execution(cache_dir, "1", origin_channel="web")
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert declined["state"] == "WAITING_USER"
    assert declined["reason_code"] == "TARGET_USER_GATE_STILL_UNANSWERED"
    assert declined["target_gate_node"] == "EvolveStep"
    assert stored["user_gates_presented"]["EvolveStep"]["user_answer"] is None
    assert "resume_ticket" not in stored
    assert "pending_human_choice" not in stored

    answered = gate.resume_waiting_execution(cache_dir, "采用方案二", origin_channel="web")
    final = json.loads(index_path.read_text(encoding="utf-8"))

    assert answered["state"] == "RESOLVED"
    target_gate = final["user_gates_presented"]["EvolveStep"]
    assert target_gate["user_answer"] == "采用方案二"
    assert target_gate["answer_sha256"] == hashlib.sha256(
        "采用方案二".encode("utf-8")
    ).hexdigest()
    assert target_gate["answer_origin_channel"] == "web"
    assert target_gate["resolution_kind"] == "target_user_gate_answer"
    assert target_gate["answered_at"]
    assert final["resume_ticket"]["status"] == "READY"


def test_free_text_into_the_cancel_confirmation_answers_the_target_gate(tmp_path):
    _, cache_dir = prepared_cache(tmp_path)
    index_path = target_gate_index(cache_dir)
    gate.resume_waiting_execution(cache_dir, "取消", origin_channel="web")
    observe_choice(cache_dir)

    result = gate.resume_waiting_execution(
        cache_dir, "保留原快照目录并继续", origin_channel="web"
    )
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["state"] == "RESOLVED"
    target_gate = stored["user_gates_presented"]["EvolveStep"]
    assert target_gate["user_answer"] == "保留原快照目录并继续"
    assert target_gate["answer_sha256"] == hashlib.sha256(
        "保留原快照目录并继续".encode("utf-8")
    ).hexdigest()
    assert target_gate["resolution_kind"] == "target_user_gate_answer"
    assert gate._unanswered_target_gate(stored) is None
    assert stored["resume_ticket"]["status"] == "READY"


def test_a_negated_cancel_token_is_never_read_as_a_cancel(tmp_path):
    assert gate.is_cancel_like_input("取消") is True
    assert gate.is_cancel_like_input("cancel") is True
    assert gate.is_cancel_like_input("不要取消") is False
    assert gate.is_cancel_like_input("do not cancel") is False

    _, cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)

    result = gate.resume_waiting_execution(cache_dir, "不要取消", origin_channel="web")
    stored = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))

    assert result["state"] == "RESOLVED"
    assert stored["pipeline_state"] == "RUNNING"
    assert stored["resume_ticket"]["user_answer"] == "不要取消"


def test_router_cancel_terminal_names_the_ticket_retirement_duty():
    main = json.loads((ENGINE / "main.aisop.json").read_text(encoding="utf-8"))
    runtime = json.loads((ENGINE / "runtime_contract.json").read_text(encoding="utf-8"))
    cancel_node = main[1]["content"]["functions"]["cancelNode"]

    assert "entry -->|cancelled| cancelNode" in main[1]["content"]["aisop"]["main"]
    assert "human_intent_gate.py" in cancel_node["step1"]
    assert "--retire-tickets" in cancel_node["step1"]
    assert "run_finalization.ticket_retirement" in cancel_node["step1"]
    assert "neither" in cancel_node["constraints"]
    retirement = runtime["orchestrator"]["run_finalization"]["ticket_retirement"]
    assert "CANCELLED" in retirement and "ABANDONED" in retirement
    assert "--retire-tickets" in retirement


def test_pre_evolution_hashes_producer_names_both_read_consumers():
    main = json.loads((ENGINE / "main.aisop.json").read_text(encoding="utf-8"))
    normal = json.loads(
        (ENGINE / "normal_engine.aisop.json").read_text(encoding="utf-8")
    )
    node = json.loads((ENGINE / "node_engine.aisop.json").read_text(encoding="utf-8"))
    capture = main[1]["content"]["functions"]["engineExec"]["step2"]

    assert (
        "READ-consumers are node_engine and normal_engine programExec.step3_1" in capture
    )
    for engine in (normal, node):
        program = engine[1]["content"]["functions"]["programExec"]
        assert "pre_evolution_hashes" in program["step3_1"]


def face3_ticket_scene(tmp_path: Path, execute_mode: str) -> Path:
    """current_node stays the terminal ModifyStep while the ticket owns Generate2."""
    _, cache_dir = prepared_cache(tmp_path)
    gate.pause_with_choice(cache_dir, choice_payload())
    observe_choice(cache_dir)
    gate.resume_waiting_execution(cache_dir, "2", origin_channel="web")
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["current_node"] = "ModifyStep"
    index["last_completed_node"] = "ModifyStep"
    index["nodes_in_path"] = ["PipelineStart", "ModifyStep", "Generate2", "Validate"]
    index["nodes_status"]["PipelineStart"] = {"status": "PASS"}
    index["nodes_status"]["ModifyStep"] = {
        "status": "PASS",
        "next_node_plan": {"node": "ModifyStep", "planned_action": "Historical scene."},
    }
    entry = (
        {"execute_mode": "inline", "expected_agent_id": "inline_planned"}
        if execute_mode == "inline"
        else {"execute_mode": "agent"}
    )
    index["dispatch_plan"]["Generate2"] = dict(entry)
    index["dispatch_plan"]["Validate"] = dict(entry)
    index["resume_ticket"]["entry_node"] = "Generate2"
    index["resume_ticket"]["last_completed_node"] = "ModifyStep"
    write_json(index_path, index)
    return cache_dir


def test_agent_resume_follows_the_ticket_not_a_terminal_current_node(tmp_path):
    cache_dir = face3_ticket_scene(tmp_path, "agent")
    index_path = cache_dir / "_index.json"
    trace_id = json.loads(index_path.read_text(encoding="utf-8"))["trace_id"]

    result = agent_ids.generate_agent_id(
        cache_dir,
        "Generate2",
        "auto",
        parent_trace_id=trace_id,
        resume=True,
    )
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "ok", result["errors"]
    assert result["resume_plan"]["node"] == "Generate2"
    assert stored["resume_plan_events"][-1]["node"] == "Generate2"
    assert stored["resume_plan_events"][-1]["source_kind"] == "human_answer"
    assert stored["resume_plan_events"][-1]["execute_mode"] == "agent"
    assert stored["resume_ticket"]["status"] == "CONSUMED"
    assert stored["active_resume_attempt"]["node"] == "Generate2"


def test_inline_resume_follows_the_ticket_not_a_terminal_current_node(tmp_path):
    cache_dir = face3_ticket_scene(tmp_path, "inline")
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    plan = resume_plans.build_index_plan(
        index, "Generate2", "inline", "inline_planned"
    )

    result = index_updates.persist_resume_attempt_plan(cache_dir, plan)
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "ok", result["errors"]
    assert result["event"]["node"] == "Generate2"
    assert result["event"]["source_kind"] == "human_answer"
    assert stored["resume_plan_events"][-1]["node"] == "Generate2"
    assert stored["active_resume_attempt"]["plan"] == plan
    assert stored["resume_ticket"]["status"] == "CONSUMED"


def test_ticket_owned_resume_never_replays_completed_occurrences(tmp_path):
    cache_dir = face3_ticket_scene(tmp_path, "inline")
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    plan = resume_plans.build_index_plan(
        index, "Generate2", "inline", "inline_planned"
    )

    result = index_updates.persist_resume_attempt_plan(cache_dir, plan)
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "ok", result["errors"]
    assert result["event"]["completed_nodes_before_resume"] == [
        "PipelineStart",
        "ModifyStep",
    ]
    assert len(stored["resume_plan_events"]) == 1
    assert stored["nodes_status"]["ModifyStep"]["status"] == "PASS"
    assert stored["nodes_status"]["ModifyStep"]["next_node_plan"]["node"] == "ModifyStep"
    # doc 313 (DEF-09ED0E26): the resume PLAN now projects into nodes_status -
    # one fact source. The replay protection above is untouched: completed
    # occurrences keep their bytes; only the resume ENTRY gains its projection,
    # and the projection never fabricates an execution status.
    generate2 = stored["nodes_status"]["Generate2"]
    assert generate2["next_node_plan"]["node"] == "Generate2"
    assert generate2["next_node_plan_persistence"]["dispatch_bound"] is True
    assert "status" not in generate2


def test_ticket_owned_resume_preserves_the_historical_current_node(tmp_path):
    cache_dir = face3_ticket_scene(tmp_path, "agent")
    index_path = cache_dir / "_index.json"
    trace_id = json.loads(index_path.read_text(encoding="utf-8"))["trace_id"]

    result = agent_ids.generate_agent_id(
        cache_dir,
        "Generate2",
        "auto",
        parent_trace_id=trace_id,
        resume=True,
    )
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "ok", result["errors"]
    assert stored["current_node"] == "ModifyStep"
    assert stored["last_completed_node"] == "ModifyStep"


def test_inline_resume_plan_disagreeing_with_the_ticket_is_rejected(tmp_path):
    cache_dir = face3_ticket_scene(tmp_path, "inline")
    index_path = cache_dir / "_index.json"
    plan = resume_plans.build_resume_plan("Validate", "inline", "inline_planned")

    result = index_updates.persist_resume_attempt_plan(cache_dir, plan)
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "error"
    assert any("no matching resume authority" in error for error in result["errors"])
    assert stored["resume_ticket"]["status"] == "READY"
    assert stored["resume_ticket"]["entry_node"] == "Generate2"
    assert "resume_plan_events" not in stored


def test_agent_resume_plan_disagreeing_with_the_ticket_is_rejected(tmp_path):
    cache_dir = face3_ticket_scene(tmp_path, "agent")
    index_path = cache_dir / "_index.json"
    trace_id = json.loads(index_path.read_text(encoding="utf-8"))["trace_id"]

    result = agent_ids.generate_agent_id(
        cache_dir,
        "Validate",
        "auto",
        parent_trace_id=trace_id,
        resume=True,
    )
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["status"] == "error"
    assert any("no matching resume authority" in error for error in result["errors"])
    assert stored["resume_ticket"]["status"] == "READY"
    assert "resume_plan_events" not in stored
    assert "Validate" not in stored.get("dispatch_records", {})


def test_reuse_refreshes_requested_model_for_provenance(tmp_path):
    # doc 267 3.2: cache/198 resumed on opus-4-8 while the corpse still said
    # opus-5; every reuse path must keep the provenance field truthful.
    first, cache_dir = prepared_cache(tmp_path)
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["requested_model"] = "claude-acp/claude-opus-5"
    write_json(index_path, index)

    resumed = prepare.prepare_execution_context(
        "",
        engine_aiap_dir=tmp_path,
        session_id="session-resume",
        origin_channel="web",
        requested_model="claude-acp/claude-opus-4-8",
    )

    assert resumed["entry_mode"] == "resume"
    stored = json.loads(index_path.read_text(encoding="utf-8"))
    assert stored["requested_model"] == "claude-acp/claude-opus-4-8"
