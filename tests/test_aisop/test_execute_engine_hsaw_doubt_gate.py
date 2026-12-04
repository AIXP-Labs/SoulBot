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


def load_tool(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, TOOLS / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


gate = load_tool("execute_engine_hsaw_gate", "human_intent_gate.py")
update_tool = load_tool("execute_engine_hsaw_update", "agent_update_index.py")
planner = load_tool("execute_engine_hsaw_planner", "generate_dispatch_plan.py")
agent_ids = load_tool("execute_engine_hsaw_agent_ids", "agent_id_generator.py")
writer = load_tool("execute_engine_hsaw_writer", "agent_write_node_cache.py")
node_task = load_tool("execute_engine_hsaw_node_task", "node_task.py")
recovery = load_tool("execute_engine_hsaw_recovery", "checkpoint_recovery.py")
prepare = load_tool("execute_engine_hsaw_prepare", "prepare_cache.py")
delivery = load_tool(
    "execute_engine_hsaw_delivery", "public_delivery_observer.py"
)


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def guarded_prompt(body: str) -> str:
    return f"·····\n\n{body}\n\n·····\n"


def index(
    root: Path,
    turn: int,
    message: str,
    *,
    channel: str,
    session: str = "shared-session",
    **extra,
) -> Path:
    cache_dir = root / str(turn)
    cache_dir.mkdir(parents=True)
    value = {
        "engine_version": "6.14.20",
        "user_message": message,
        "initial_user_message": message,
        "status": "in_progress",
        "started_at": "2026-07-29T00:00:00Z",
        "cache_schema_version": "1.0",
        "trace_id": f"trace-{turn}",
        "user_language": "zh",
        "session_id": session,
        "origin_channel": channel,
        **extra,
    }
    write_json(cache_dir / "_index.json", value)
    return cache_dir


def menu(*, channel: str = "web") -> dict:
    body = (
        "🤖 请确认要执行哪一项。\n"
        "1. 分析 LRCX 情绪\n"
        "2. 分析 LRCX 风险\n"
        "3. 不执行并结束本次请求\n"
        "也可以直接输入准确的具体要求。"
    )
    return {
        "question_id": "choice_existing",
        "status": "WAITING_USER",
        "question": "🤖 请确认要执行哪一项。",
        "public_prompt": guarded_prompt(body),
        "options": [
            {
                "index": 1,
                "kind": "execute",
                "label": "分析 LRCX 情绪",
                "intent": "analyze_lrcx_sentiment",
                "aliases": ["情绪分析"],
            },
            {
                "index": 2,
                "kind": "execute",
                "label": "分析 LRCX 风险",
                "intent": "analyze_lrcx_risk",
                "aliases": ["风险分析"],
            },
            {
                "index": 3,
                "kind": "cancel",
                "label": "不执行并结束本次请求",
                "intent": "cancel_without_execution",
                "aliases": ["取消"],
            },
        ],
        "allow_free_text": True,
        "numeric_reply_enabled": True,
        "recommendation": {
            "index": 1,
            "rationale": "最贴近上一轮主题，但不替代用户决定。",
            "binding": False,
        },
        "recommendation_is_binding": False,
        "origin_channel": channel,
        "source_turn_id": 79,
        "execution_frozen": True,
        "delivery_status": "OBSERVED",
        "delivery_channel": channel,
        "delivery_observed_at": "2026-07-29T00:00:01Z",
        "presented_at": "2026-07-29T00:00:00Z",
        "provenance_owner": "human_intent_gate",
    }


def frozen_index(root: Path) -> Path:
    return index(
        root,
        1,
        "3",
        channel="telegram",
        human_doubt_gate={
            "contract_version": "1.0",
            "state": "WAITING_USER",
            "reason_code": "AMBIGUOUS",
            "execution_frozen": True,
            "provenance_owner": "human_intent_gate",
        },
        pipeline_state="WAITING_USER",
        nodes_in_path=["Start"],
        dispatch_plan={
            "Start": {
                "execute_mode": "inline",
                "expected_agent_id": "inline_planned",
            }
        },
        aiap_name="demo",
    )


def canonical_plan() -> dict:
    return {
        "node": "Start",
        "execute_mode": "inline",
        "expected_agent_id": "inline_planned",
        "planned_action": "Start the selected target flow.",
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


def test_bare_number_without_visible_pending_choice_freezes_before_routing(tmp_path):
    root = tmp_path / ".execution_cache"
    index(
        root,
        79,
        "分析股票 lrcx",
        channel="web",
        status="completed",
        pipeline_state="COMPLETED",
        package_name="soulbot_stock_analyzer",
    )
    current = index(root, 80, "3", channel="telegram")

    result = gate.evaluate_turn_doubt(current)
    stored = json.loads((current / "_index.json").read_text(encoding="utf-8"))

    assert result["state"] == "WAITING_USER"
    assert result["reason_code"] == "CONTEXT_DEPENDENT_INPUT_WITHOUT_VISIBLE_PENDING_CHOICE"
    assert stored["status"] == "waiting_user"
    assert stored["pipeline_state"] == "WAITING_USER"
    assert stored["human_doubt_gate"]["execution_frozen"] is True
    assert "package_name" not in stored
    assert "dispatch_plan" not in stored


def test_composite_numeric_reference_freezes_without_top_level_auto_selection(tmp_path):
    for value in ("8（2）", "8(2)", "第 8 项（2）", "option 8/2", "8-2"):
        assert gate.selection_index(value) is None
        assert gate.is_context_dependent_input(value) is True
        assert gate.is_language_neutral_reference(value) is True

    root = tmp_path / ".execution_cache"
    current = index(root, 80, "8（2）", channel="web")

    result = gate.evaluate_turn_doubt(current)
    stored = json.loads((current / "_index.json").read_text(encoding="utf-8"))

    assert result["state"] == "WAITING_USER"
    assert result["reason_code"] == "CONTEXT_DEPENDENT_INPUT_WITHOUT_VISIBLE_PENDING_CHOICE"
    assert stored["human_doubt_gate"]["execution_frozen"] is True
    assert "package_name" not in stored
    assert "dispatch_plan" not in stored


def test_same_channel_machine_backed_number_resolves_exact_option(tmp_path):
    root = tmp_path / ".execution_cache"
    prior = index(
        root,
        79,
        "请选择",
        channel="web",
        status="waiting_user",
        pipeline_state="WAITING_USER",
        pending_human_choice=menu(channel="web"),
    )
    current = index(root, 80, "2", channel="web")

    result = gate.evaluate_turn_doubt(current)
    stored = json.loads((current / "_index.json").read_text(encoding="utf-8"))
    prior_stored = json.loads((prior / "_index.json").read_text(encoding="utf-8"))

    assert result["state"] == "RESOLVED"
    assert stored["human_doubt_gate"]["resolution"]["selected"]["intent"] == "analyze_lrcx_risk"
    assert stored["human_doubt_gate"]["execution_frozen"] is False
    assert prior_stored["pending_human_choice"]["status"] == "RESOLVED"


def test_cross_channel_number_never_inherits_hidden_menu_authorization(tmp_path):
    root = tmp_path / ".execution_cache"
    index(
        root,
        79,
        "请选择",
        channel="web",
        status="waiting_user",
        pipeline_state="WAITING_USER",
        pending_human_choice=menu(channel="web"),
    )
    current = index(root, 80, "1", channel="telegram")

    result = gate.evaluate_turn_doubt(current)

    assert result["state"] == "WAITING_USER"
    assert result["reason_code"] == "CROSS_CHANNEL_REFERENCE_NOT_AUTHORIZED"


def test_explicit_free_text_supersedes_pending_choice_without_auto_selection(tmp_path):
    root = tmp_path / ".execution_cache"
    prior = index(
        root,
        79,
        "请选择",
        channel="web",
        status="waiting_user",
        pipeline_state="WAITING_USER",
        pending_human_choice=menu(channel="web"),
    )
    current = index(root, 80, "请分析股票 NVDA 的基本面", channel="telegram")

    result = gate.evaluate_turn_doubt(current)
    prior_stored = json.loads((prior / "_index.json").read_text(encoding="utf-8"))

    assert result["state"] == "CLEAR"
    assert result["reason_code"] == "EXPLICIT_FREE_TEXT_SUPERSEDES_PENDING_CHOICE"
    assert prior_stored["pending_human_choice"]["status"] == "SUPERSEDED"


def test_final_cancel_option_is_dynamic_and_zero_has_no_reserved_meaning(tmp_path):
    root = tmp_path / ".execution_cache"
    prior = index(
        root,
        79,
        "请选择",
        channel="web",
        status="waiting_user",
        pipeline_state="WAITING_USER",
        pending_human_choice=menu(channel="web"),
    )
    current = index(root, 80, "3", channel="web")

    result = gate.evaluate_turn_doubt(current)
    stored = json.loads((current / "_index.json").read_text(encoding="utf-8"))
    prior_stored = json.loads((prior / "_index.json").read_text(encoding="utf-8"))

    assert gate.selection_index("0") is None
    assert result["state"] == "CANCELLED"
    assert stored["status"] == "abandoned"
    assert stored["pipeline_state"] == "ABANDONED"
    assert stored["abandoned_at"]
    assert stored["resume_prohibited"] is True
    assert stored["terminal_reason"] == "human_cancelled_from_hsaw_choice"
    assert stored["run_termination"]["terminal_state"] == "ABANDONED"
    assert stored["run_termination"]["provenance_owner"] == "human_intent_gate"
    assert stored["human_doubt_gate"]["active"] is False
    assert stored["human_doubt_gate"]["historical"] is True
    assert prior_stored["status"] == "abandoned"
    assert prior_stored["pipeline_state"] == "ABANDONED"
    assert prior_stored["resume_prohibited"] is True
    assert prior_stored["pending_human_choice"]["status"] == "CANCELLED"
    assert prior_stored["run_termination"]["terminal_state"] == "ABANDONED"


def test_zero_is_still_an_ambiguous_reference_without_reserved_cancel_meaning(tmp_path):
    root = tmp_path / ".execution_cache"
    current = index(root, 1, "0", channel="web")

    result = gate.evaluate_turn_doubt(current)

    assert gate.selection_index("0") is None
    assert result["state"] == "WAITING_USER"
    assert result["reason_code"] == (
        "CONTEXT_DEPENDENT_INPUT_WITHOUT_VISIBLE_PENDING_CHOICE"
    )


def test_unobserved_menu_cannot_authorize_a_numeric_reply(tmp_path):
    root = tmp_path / ".execution_cache"
    pending = menu(channel="web")
    pending["delivery_status"] = "PENDING"
    pending["delivery_channel"] = ""
    index(
        root,
        79,
        "请选择",
        channel="web",
        status="waiting_user",
        pipeline_state="WAITING_USER",
        pending_human_choice=pending,
    )
    current = index(root, 80, "1", channel="web")

    result = gate.evaluate_turn_doubt(current)

    assert result["state"] == "WAITING_USER"
    assert result["reason_code"] == (
        "CONTEXT_DEPENDENT_INPUT_WITHOUT_VISIBLE_PENDING_CHOICE"
    )


def test_only_the_latest_same_session_turn_can_supply_a_choice(tmp_path):
    root = tmp_path / ".execution_cache"
    index(
        root,
        79,
        "请选择",
        channel="web",
        status="waiting_user",
        pipeline_state="WAITING_USER",
        pending_human_choice=menu(channel="web"),
    )
    index(
        root,
        80,
        "这是后续独立请求",
        channel="web",
        status="completed",
        pipeline_state="COMPLETED",
    )
    current = index(root, 81, "1", channel="web")

    result = gate.evaluate_turn_doubt(current)

    assert result["state"] == "WAITING_USER"


def test_exact_persisted_menu_observation_enables_same_channel_resolution(tmp_path):
    root = tmp_path / ".execution_cache"
    waiting = index(root, 1, "0", channel="web")
    gate.evaluate_turn_doubt(waiting)
    source = menu(channel="web")
    payload = {
        key: source[key]
        for key in (
            "question",
            "public_prompt",
            "options",
            "allow_free_text",
            "numeric_reply_enabled",
            "recommendation",
        )
    }
    assert gate.present_choice(waiting, payload)["status"] == "ok"

    delivery.observe_persisted_response(waiting, payload["public_prompt"])
    stored_waiting = json.loads(
        (waiting / "_index.json").read_text(encoding="utf-8")
    )
    assert stored_waiting["pending_human_choice"]["delivery_status"] == "OBSERVED"
    assert stored_waiting["delivery_observation"]["human_choice_delivery"][
        "exact_public_prompt_observed"
    ] is True

    answer = index(root, 2, "1", channel="web")
    result = gate.evaluate_turn_doubt(answer)
    assert result["state"] == "RESOLVED"
    resolved = json.loads((answer / "_index.json").read_text(encoding="utf-8"))
    assert resolved["human_doubt_gate"]["resolution"]["selected"]["intent"] == (
        "analyze_lrcx_sentiment"
    )


def test_terminal_lf_elision_still_enables_same_channel_numeric_resolution(tmp_path):
    root = tmp_path / ".execution_cache"
    waiting = index(root, 1, "0", channel="web")
    gate.evaluate_turn_doubt(waiting)
    source = menu(channel="web")
    payload = {
        key: source[key]
        for key in (
            "question",
            "public_prompt",
            "options",
            "allow_free_text",
            "numeric_reply_enabled",
            "recommendation",
        )
    }
    assert payload["public_prompt"].endswith("\n")
    assert gate.present_choice(waiting, payload)["status"] == "ok"

    delivered = "模型过程文本" + payload["public_prompt"][:-1]
    observation = delivery.observe_persisted_response(waiting, delivered)
    assert observation["status"] == "PASS"
    assert observation["router_execution"]["code"] == "HSAW_HUMAN_CHOICE_PENDING"
    assert observation["human_choice_delivery"]["status"] == "OBSERVED"

    answer = index(root, 2, "1", channel="web")
    result = gate.evaluate_turn_doubt(answer)
    assert result["state"] == "RESOLVED"
    resolved = json.loads((answer / "_index.json").read_text(encoding="utf-8"))
    assert resolved["human_doubt_gate"]["resolution"]["selected"]["intent"] == (
        "analyze_lrcx_sentiment"
    )


def test_present_choice_requires_numbered_options_free_text_and_final_cancel(tmp_path):
    root = tmp_path / ".execution_cache"
    current = index(root, 1, "3", channel="web")
    gate.evaluate_turn_doubt(current)
    payload = {
        key: value
        for key, value in menu(channel="web").items()
        if key
        in {
            "question",
            "public_prompt",
            "options",
            "allow_free_text",
            "numeric_reply_enabled",
            "recommendation",
        }
    }

    result = gate.present_choice(current, payload)
    stored = json.loads((current / "_index.json").read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert stored["pending_human_choice"]["options"][-1]["kind"] == "cancel"
    assert stored["pending_human_choice"]["recommendation_is_binding"] is False
    assert stored["pending_human_choice"]["allow_free_text"] is True
    assert stored["pending_human_choice"]["delivery_status"] == "PENDING"


def test_present_choice_rejects_a_menu_without_the_robot_marker(tmp_path):
    root = tmp_path / ".execution_cache"
    current = index(root, 1, "3", channel="web")
    gate.evaluate_turn_doubt(current)
    payload = {
        key: value
        for key, value in menu(channel="web").items()
        if key
        in {
            "question",
            "public_prompt",
            "options",
            "allow_free_text",
            "numeric_reply_enabled",
            "recommendation",
        }
    }
    payload["question"] = payload["question"].removeprefix("🤖 ")
    payload["public_prompt"] = payload["public_prompt"].replace(
        "·····\n\n🤖 ", "·····\n\n", 1
    )

    result = gate.present_choice(current, payload)
    stored = json.loads((current / "_index.json").read_text(encoding="utf-8"))

    assert result["status"] == "error"
    assert sum("exact HSAW marker '🤖 '" in item for item in result["errors"]) == 2
    assert "pending_human_choice" not in stored


def test_same_channel_target_gate_reply_is_preserved_not_interpreted(tmp_path):
    root = tmp_path / ".execution_cache"
    index(
        root,
        10,
        "进化程序",
        channel="web",
        status="waiting_user",
        pipeline_state="WAITING_USER",
        user_gates_presented={
            "EvolveStep": {
                "presented_at": "2026-07-29T00:00:00Z",
                "question_hash": "abc123",
                "user_answer": None,
            }
        },
    )
    current = index(root, 11, "all", channel="web")

    result = gate.evaluate_turn_doubt(current)
    stored = json.loads((current / "_index.json").read_text(encoding="utf-8"))

    assert result["state"] == "RESOLVED"
    assert result["reason_code"] == "TARGET_USER_GATE_REPLY_PRESENT"
    assert stored["human_doubt_gate"]["resolution"]["raw_answer_preserved"] is True
    assert stored["human_doubt_gate"]["resolution"]["answer_interpretation_deferred_to_target_gate"] is True


def test_all_execution_writers_refuse_frozen_hsaw_state(tmp_path):
    cache_dir = frozen_index(tmp_path / ".execution_cache")
    target = tmp_path / "main.aisop.json"
    write_json(
        target,
        [
            {"role": "system", "content": {}},
            {
                "role": "user",
                "content": {"aisop": {"main": "graph TD"}, "functions": {"Start": {"step1": "run"}}},
            },
        ],
    )

    assert "HSAW_EXECUTION_FROZEN" in update_tool.update_index(
        cache_dir, {"package_name": "demo"}
    )["errors"][0]
    assert "HSAW_EXECUTION_FROZEN" in update_tool.persist_next_node_plan(
        cache_dir, canonical_plan()
    )["errors"][0]
    assert "HSAW_EXECUTION_FROZEN" in planner.generate_dispatch_plan(
        target, cache_dir, ["Start"]
    )["errors"][0]
    assert "HSAW_EXECUTION_FROZEN" in agent_ids.generate_agent_id(
        cache_dir, "Start", "auto"
    )["errors"][0]
    assert "HSAW_EXECUTION_FROZEN" in writer.write_node_cache(
        cache_dir,
        "demo",
        "Start",
        {
            "status": "PASS",
            "output": "forbidden",
            "user_summary": "forbidden",
            "tool_calls": 1,
        },
    )["errors"][0]
    assert "HSAW_EXECUTION_FROZEN" in node_task.get_node_task(
        str(target), "Start", str(cache_dir), "demo"
    )["errors"][0]
    decision = recovery.plan_recovery(
        cache_dir,
        session_id="shared-session",
        error_class="transport_failure",
        error_code=-32603,
    )
    assert decision["action"] == "resume"
    assert decision["recovery_scope"] == "hsaw_choice_delivery"


def test_prepare_cache_freezes_bare_number_and_inherits_same_session_language(tmp_path):
    write_json(
        tmp_path / "main.aisop.json",
        [{"role": "system", "content": {"version": "6.14.20"}}],
    )
    first = prepare.prepare_execution_context(
        "请分析股票 LRCX",
        engine_aiap_dir=tmp_path,
        session_id="shared-session",
        origin_channel="web",
    )
    assert first is not None
    first_index_path = Path(first["cache_dir"]) / "_index.json"
    first_index = json.loads(first_index_path.read_text(encoding="utf-8"))
    first_index.update(
        {
            "status": "completed",
            "pipeline_state": "COMPLETED",
            "execution_complete": True,
        }
    )
    write_json(first_index_path, first_index)

    second = prepare.prepare_execution_context(
        "3",
        engine_aiap_dir=tmp_path,
        session_id="shared-session",
        origin_channel="telegram",
    )
    assert second is not None
    second_index = json.loads(
        (Path(second["cache_dir"]) / "_index.json").read_text(encoding="utf-8")
    )

    assert second["user_language"] == "zh"
    assert second["human_doubt_gate_state"] == "WAITING_USER"
    assert second["execution_frozen"] is True
    assert second_index["status"] == "waiting_user"
    assert second_index["human_doubt_gate"]["state"] == "WAITING_USER"


def test_hsaw_gate_is_declared_across_the_complete_engine_lifecycle():
    runtime = json.loads((ENGINE / "runtime_contract.json").read_text(encoding="utf-8"))
    contract = runtime["orchestrator"]["human_sovereignty_doubt_gate"]
    for marker in (
        "Router",
        "AIAP",
        "AISP",
        "Sub Agent",
        "tool",
        "write",
        "retry",
        "resume",
        "recovery",
        "audit",
        "final",
    ):
        assert marker.lower() in contract["scope"].lower()
    assert "delivery_status=OBSERVED" in contract["resolution"]
    assert "public_delivery_observer" in contract["machine_enforcement"]

    modules = {
        name: json.loads((ENGINE / name).read_text(encoding="utf-8"))
        for name in (
            "main.aisop.json",
            "normal_engine.aisop.json",
            "node_engine.aisop.json",
            "agent_engine.aisop.json",
        )
    }
    for module in modules.values():
        system = module[0]["content"]
        assert "HSAW UNIVERSAL DOUBT GATE" in system["system_prompt"]
        assert "orchestrator.human_sovereignty_doubt_gate" in system[
            "runtime_contract_spec"
        ]["required_sections"]

    main_functions = modules["main.aisop.json"][1]["content"]["functions"]
    assert "HSAW" in main_functions["match"]["step1"]
    assert "HSAW" in main_functions["execute"]["step1"]
    assert "HSAW" in main_functions["engineExec"]["step1"]
    assert "HSAW" in main_functions["engineExec"]["step4"]
    assert "HSAW" in main_functions["endNode"]["step1"]

    for name in ("normal_engine.aisop.json", "node_engine.aisop.json"):
        functions = modules[name][1]["content"]["functions"]
        program = functions["programExec"]
        for step in ("step1", "step2", "step3", "step3_1", "step3_2"):
            assert "HSAW" in program[step]
        assert "HSAW FINAL GATE" in functions["endNode"]["step1"]

    agent_functions = modules["agent_engine.aisop.json"][1]["content"]["functions"]
    for function in ("init", "execute", "review", "writeCache", "endNode"):
        assert "HSAW" in agent_functions[function]["step1"]


# ---------- doc 258 layer-4 follow-up: abandon must not leave the gate open ----------


def test_abandon_run_resolves_the_open_gate(tmp_path):
    # cache/155: abandon left pending WAITING_USER, and cache_state checks gate
    # states before terminal ones, so an abandoned run stayed classified active.
    index_path = tmp_path / "_index.json"
    index_path.write_text(
        json.dumps(
            {
                "cache_schema_version": "1.0",
                "engine_version": "6.19.43",
                "status": "waiting_user",
                "pipeline_state": "WAITING_USER",
                "started_at": "2026-08-18T00:00:00+00:00",
                "origin_channel": "web",
                "user_language": "zh",
                "user_message": "测试",
                "trace_id": "abandon-gate-test",
                "pending_human_choice": {
                    "question_id": "choice-orphan",
                    "status": "WAITING_USER",
                    "pause_scope": "router_selection",
                    "question": "🤖 选哪个包？",
                    "options": [
                        {"index": 1, "kind": "execute", "label": "A", "intent": "a", "aliases": ["1"]},
                        {"index": 2, "kind": "cancel", "label": "取消", "intent": "c", "aliases": ["2"]},
                    ],
                },
                "human_doubt_gate": {
                    "contract_version": "1.0",
                    "state": "WAITING_USER",
                    "reason_code": "HSAW_PAUSE",
                    "execution_frozen": True,
                    "requires_human_answer": True,
                    "origin_channel": "web",
                    "provenance_owner": "human_intent_gate",
                    "principle": "doubt_analyze_options_stop_wait",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = gate.abandon_run(tmp_path, "orphaned gate disposal test")

    assert result["status"] == "ok", result
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    assert persisted["status"] == "abandoned"
    assert persisted["pending_human_choice"]["status"] == "CANCELLED"
    assert persisted["pending_human_choice"]["cancelled_by"] == "abandon_run"
    assert persisted["human_doubt_gate"]["state"] == "CANCELLED"
    assert persisted["human_doubt_gate"]["reason_code"] == "RUN_ABANDONED_WITH_OPEN_GATE"
    lib = load_tool("execute_engine_hsaw_gate_lib", "cache_tool_lib.py")
    assert lib.cache_state(tmp_path) == "terminal"


# ---------- doc 260 §3: unobserved menus cannot be answered by ANY reply ----------


def _waiting_menu_cache(tmp_path, *, delivery: str):
    index_path = tmp_path / "_index.json"
    index_path.write_text(
        json.dumps(
            {
                "cache_schema_version": "1.0",
                "engine_version": "6.19.44",
                "status": "waiting_user",
                "pipeline_state": "WAITING_USER",
                "started_at": "2026-08-18T05:00:00+00:00",
                "origin_channel": "web",
                "session_id": "sess-ft",
                "user_language": "zh",
                "user_message": "测试",
                "trace_id": "ft-pin",
                "turn_type": "user_intent",
                "aiap_name": "demo",
                "entry_path": "D:/fixture/main.aisop.json",
                "nodes_in_path": ["Start", "CastHexagram", "SaveRecord"],
                "current_node": "CastHexagram",
                "last_completed_node": "Start",
                "nodes_status": {
                    "Start": {"status": "PASS"},
                    "CastHexagram": {"status": "WAITING_USER"},
                },
                "pending_human_choice": {
                    "question_id": "choice-ft-pin",
                    "status": "WAITING_USER",
                    "pause_scope": "business_gate",
                    "question": "🤖 是否重新起卦？",
                    "public_prompt": "·····(略)·····",
                    "delivery_status": delivery,
                    "delivery_channel": "web" if delivery == "OBSERVED" else None,
                    "presented_at": "2026-08-18T05:00:01+00:00",
                    "origin_channel": "web",
                    "numeric_reply_enabled": True,
                    "allow_free_text": True,
                    "options": [
                        {"index": 1, "kind": "resume", "label": "确认", "intent": "继续", "aliases": ["1"]},
                        {"index": 2, "kind": "cancel", "label": "取消", "intent": "取消", "aliases": ["2"]},
                    ],
                },
                "human_doubt_gate": {
                    "contract_version": "1.0",
                    "state": "WAITING_USER",
                    "reason_code": "HSAW_PAUSE",
                    "execution_frozen": True,
                    "requires_human_answer": True,
                    "origin_channel": "web",
                    "provenance_owner": "human_intent_gate",
                    "principle": "doubt_analyze_options_stop_wait",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return index_path


def test_substantive_free_text_cannot_answer_an_unobserved_menu(tmp_path):
    # doc 260 §3, verified live: before the fix this exact shape RESOLVED with
    # resolution kind free_text and authority None, consuming words the user
    # never aimed at a gate they never saw.
    index_path = _waiting_menu_cache(tmp_path, delivery="PENDING")
    result = gate.resume_waiting_execution(
        tmp_path, "我想想还是继续吧，就按完整流程重新起一卦好了",
        origin_channel="web", session_id="sess-ft",
    )
    assert result["state"] == "WAITING_USER"
    assert result["reason_code"] == "PENDING_CHOICE_SESSION_OR_CHANNEL_NOT_AUTHORIZED"
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    assert persisted["pending_human_choice"]["status"] == "WAITING_USER"


def test_observed_menu_still_resolves_numeric_and_free_text(tmp_path):
    index_path = _waiting_menu_cache(tmp_path, delivery="OBSERVED")
    result = gate.resume_waiting_execution(
        tmp_path, "1", origin_channel="web", session_id="sess-ft",
    )
    assert result["state"] == "RESOLVED"
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    assert persisted["human_doubt_gate"]["resolution"]["choice_authority"] == "l2b_observed_menu"

    (tmp_path / "b2").mkdir(exist_ok=True)
    _waiting_menu_cache(tmp_path / "b2", delivery="OBSERVED")
    result2 = gate.resume_waiting_execution(
        tmp_path / "b2", "我想想还是继续吧，重新起一卦",
        origin_channel="web", session_id="sess-ft",
    )
    assert result2["state"] == "RESOLVED"


def test_explicit_terminate_choice_atomically_abandons_without_resume_ticket(tmp_path):
    index_path = _waiting_menu_cache(tmp_path, delivery="OBSERVED")
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    persisted["engine_version"] = "6.21.14"
    persisted["pending_human_choice"]["options"] = [
        {
            "index": 1,
            "kind": "terminate",
            "label": "立即停止并保留证据",
            "intent": "terminate_preserving_evidence",
            "aliases": ["停止"],
        },
        {
            "index": 2,
            "kind": "cancel",
            "label": "取消菜单",
            "intent": "cancel_menu",
            "aliases": ["取消"],
        },
    ]
    index_path.write_text(json.dumps(persisted, ensure_ascii=False), encoding="utf-8")

    result = gate.resume_waiting_execution(
        tmp_path,
        "1",
        origin_channel="web",
        session_id="sess-ft",
    )
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert result["state"] == "TERMINATED"
    assert result["resume_mode"] is False
    assert result["resume_ticket_id"] is None
    assert stored["status"] == "abandoned"
    assert stored["pipeline_state"] == "ABANDONED"
    assert stored["resume_prohibited"] is True
    assert stored["run_termination"]["reason"] == "human_authorized_termination"
    assert stored["run_termination"]["question_id"] == "choice-ft-pin"
    assert stored["pending_human_choice"]["status"] == "RESOLVED"
    assert stored["pending_human_choice"]["selected"]["kind"] == "terminate"
    assert "resume_ticket" not in stored


def test_ttl_abandonment_retires_everything_and_closes_gates(tmp_path):
    # doc 260 Phase 1: TTL abandonment used to stamp four fields and walk away -
    # cache/175 died EXHAUSTED with a READY ticket that was never retired. The
    # sweep now routes through abandon_run, and a resumable capacity checkpoint
    # is closed at terminalization (the fourth pseudo-live shape).
    index_path = tmp_path / "_index.json"
    index_path.write_text(
        json.dumps(
            {
                "cache_schema_version": "1.0",
                "engine_version": "6.19.44",
                "status": "in_progress",
                "pipeline_state": "RUNNING",
                "started_at": "2026-08-17T00:00:00+00:00",
                "origin_channel": "web",
                "user_language": "zh",
                "user_message": "测试",
                "trace_id": "ttl-pin",
                "current_node": "CastHexagram",
                "last_completed_node": "NLU",
                "resume_ticket": {
                    "ticket_id": "resume_ttlpin",
                    "status": "READY",
                    "kind": "human_answer",
                    "entry_node": "CastHexagram",
                },
                "capacity_checkpoint": {"resumable": True, "entry_node": "CastHexagram"},
                "pending_human_choice": {
                    "question_id": "choice-ttl-pin",
                    "status": "WAITING_USER",
                    "pause_scope": "business_gate",
                    "question": "🤖 q",
                    "public_prompt": "·····(略)·····",
                    "delivery_status": "PENDING",
                    "origin_channel": "web",
                    "numeric_reply_enabled": True,
                    "options": [
                        {"index": 1, "kind": "resume", "label": "a", "intent": "a", "aliases": ["1"]},
                        {"index": 2, "kind": "cancel", "label": "b", "intent": "b", "aliases": ["2"]},
                    ],
                },
                "human_doubt_gate": {
                    "contract_version": "1.0",
                    "state": "WAITING_USER",
                    "reason_code": "HSAW_PAUSE",
                    "execution_frozen": True,
                    "requires_human_answer": True,
                    "origin_channel": "web",
                    "provenance_owner": "human_intent_gate",
                    "principle": "doubt_analyze_options_stop_wait",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = gate.abandon_run(tmp_path, "stale_in_progress_timeout")

    assert result["status"] == "ok", result
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    assert persisted["status"] == "abandoned"
    assert persisted["terminal_reason"] == "stale_in_progress_timeout"
    assert persisted["resume_ticket"]["status"] == "RETIRED"
    assert persisted["pending_human_choice"]["status"] == "CANCELLED"
    assert persisted["capacity_checkpoint"]["resumable"] is False
    lib = load_tool("execute_engine_ttl_lib", "cache_tool_lib.py")
    assert lib.cache_state(tmp_path) == "terminal"


def test_unobserved_delivery_names_the_two_failure_shapes(tmp_path):
    # doc 262 §4 livelock forensics: menu-present-but-not-final must be told
    # apart from menu-absent, without relaxing the endswith criterion.
    index_path = _waiting_menu_cache(tmp_path, delivery="PENDING")
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["pending_human_choice"]["provenance_owner"] = "human_intent_gate"
    prompt = "·····(略)·····"
    index["pending_human_choice"]["public_prompt"] = prompt

    tail_case = gate.observe_pending_choice_delivery(index, "前置解释 " + prompt + " 事后追加的发挥")
    assert tail_case["status"] == "NOT_OBSERVED"
    assert index["pending_human_choice"]["delivery_code"] == "REPRESENT_TAIL_NOT_FINAL"

    absent_case = gate.observe_pending_choice_delivery(index, "完全没有菜单的输出")
    assert absent_case["status"] == "NOT_OBSERVED"
    assert index["pending_human_choice"]["delivery_code"] == "PROMPT_NOT_EMITTED"

    observed_case = gate.observe_pending_choice_delivery(index, "任意前缀 " + prompt)
    assert observed_case["status"] == "OBSERVED"
    assert "delivery_code" not in index["pending_human_choice"]


def test_emit_prompt_cli_prints_the_exact_prompt(tmp_path):
    import subprocess
    import sys as _sys

    index_path = _waiting_menu_cache(tmp_path, delivery="PENDING")
    index = json.loads(index_path.read_text(encoding="utf-8"))
    expected = index["pending_human_choice"]["public_prompt"]
    tool = TOOLS / "human_intent_gate.py"
    proc = subprocess.run(
        [_sys.executable, "-X", "utf8", str(tool), "--cache-dir", str(tmp_path), "--emit-prompt"],
        capture_output=True,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert proc.stdout.decode("utf-8") == expected


def _crash_corpse_cache(tmp_path, *, current="ParseSymbol", statuses=None, gates=None):
    index_path = tmp_path / "_index.json"
    index = {
        "cache_schema_version": "1.0",
        "engine_version": "6.19.44",
        "status": "in_progress",
        "pipeline_state": "RUNNING",
        "started_at": "2026-08-18T05:00:00+00:00",
        "origin_channel": "web",
        "session_id": "sess-crash",
        "user_language": "zh",
        "user_message": "分析股票",
        "trace_id": "crash-pin",
        "turn_type": "user_intent",
        "aiap_name": "soulbot_stock_analyzer",
        "package_name": "soulbot_stock_analyzer",
        "loading_mode": "normal",
        "engine_file": "normal_engine.aisop.json",
        "entry_path": "D:/fixture/main.aisop.json",
        "nodes_in_path": ["Start", "ParseSymbol", "FetchData"],
        "current_node": current,
        "last_completed_node": "Start",
        "nodes_status": statuses or {
            "Start": {"status": "PASS"},
        },
    }
    if gates is not None:
        index["user_gates_presented"] = gates
    index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    return index_path


def test_crash_reentry_mints_an_offer_gate_with_binding(tmp_path):
    index_path = _crash_corpse_cache(tmp_path)
    result = gate.pause_crash_reentry(tmp_path)
    assert result["status"] == "ok", result
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    pend = persisted["pending_human_choice"]
    assert pend["status"] == "WAITING_USER"
    assert pend["pause_scope"] == "crash_reentry"
    assert pend["delivery_status"] == "PENDING"
    binding = pend["crash_binding"]
    assert binding["entry_node"] == "ParseSymbol"
    assert binding["progress_digest"]
    assert binding["expires_at"] > "2026-08-19"
    assert persisted["status"] == "waiting_user"
    assert persisted["resume_checkpoint"]["entry_node"] == "ParseSymbol"
    assert persisted["human_doubt_gate"]["reason_code"] == "CRASH_REENTRY_ADJUDICATION"


def test_crash_reentry_lag_branch_advances_the_boundary(tmp_path):
    # died between nodes: current terminal, successor is the real boundary
    index_path = _crash_corpse_cache(
        tmp_path,
        current="ParseSymbol",
        statuses={"Start": {"status": "PASS"}, "ParseSymbol": {"status": "PASS"}},
    )
    result = gate.pause_crash_reentry(tmp_path)
    assert result["status"] == "ok", result
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    assert persisted["current_node"] == "FetchData"
    assert persisted["pending_human_choice"]["crash_binding"]["entry_node"] == "FetchData"
    assert persisted["resume_checkpoint"]["entry_node"] == "FetchData"


def test_crash_reentry_refuses_bypassed_gate_and_bad_shapes(tmp_path):
    bypassed = _crash_corpse_cache(
        tmp_path,
        gates={"CastHexagram": {"gate_kind": "hsaw_pause_with_choice", "user_answer": ""}},
    )
    result = gate.pause_crash_reentry(tmp_path)
    assert result["status"] == "error"
    assert any("UNANSWERED_GATE_BYPASSED" in e for e in result["errors"])
    index = json.loads(bypassed.read_text(encoding="utf-8"))
    index["user_gates_presented"] = {}
    index["engine_file"] = None
    bypassed.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    result = gate.pause_crash_reentry(tmp_path)
    assert result["status"] == "error"
    assert any("NOT_CHECKPOINT_SHAPED" in e for e in result["errors"])


def test_crash_reentry_answer_resolves_or_drifts(tmp_path):
    index_path = _crash_corpse_cache(tmp_path)
    assert gate.pause_crash_reentry(tmp_path)["status"] == "ok"
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    persisted["pending_human_choice"]["delivery_status"] = "OBSERVED"
    persisted["pending_human_choice"]["delivery_channel"] = "web"
    index_path.write_text(json.dumps(persisted, ensure_ascii=False), encoding="utf-8")

    drifted = json.loads(index_path.read_text(encoding="utf-8"))
    drifted["nodes_status"]["ParseSymbol"] = {"status": "PASS"}
    index_path.write_text(json.dumps(drifted, ensure_ascii=False), encoding="utf-8")
    refused = gate.resume_waiting_execution(
        tmp_path, "1", origin_channel="web", session_id="sess-crash"
    )
    assert refused["state"] == "WAITING_USER"
    assert refused["reason_code"] == "CRASH_BINDING_DRIFT"

    clean = json.loads(index_path.read_text(encoding="utf-8"))
    del clean["nodes_status"]["ParseSymbol"]
    index_path.write_text(json.dumps(clean, ensure_ascii=False), encoding="utf-8")
    resolved = gate.resume_waiting_execution(
        tmp_path, "1", origin_channel="web", session_id="sess-crash"
    )
    assert resolved["state"] == "RESOLVED", resolved
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    assert persisted["resume_ticket"]["status"] == "READY"
    assert persisted["resume_ticket"]["entry_node"] == "ParseSymbol"
    assert persisted["human_doubt_gate"]["resolution"]["choice_authority"] == "l2b_observed_menu"


def _bypassed_gate_corpse(tmp_path, *, status="in_progress"):
    import json as _json
    aiap = "soulbot_yijing_divination"
    entry = tmp_path / "entry.aisop.json"
    entry.write_text(
        _json.dumps([
            {"role": "system", "content": {}},
            {"role": "user", "content": {"functions": {"CastHexagram": {
                "user_gate": True,
                "step1": "present the gate and WAITING_USER until answered",
            }}}},
        ]),
        encoding="utf-8",
    )
    (tmp_path / f"{aiap}.CastHexagram.json").write_text(
        _json.dumps({"status": "PASS", "completed": True, "output": "coerced"}),
        encoding="utf-8",
    )
    (tmp_path / "_index.json").write_text(
        _json.dumps(
            {
                "cache_schema_version": "1.0",
                "engine_version": "6.19.48",
                "status": status,
                "pipeline_state": "RUNNING" if status == "in_progress" else "COMPLETED",
                "started_at": "2026-08-18T05:00:00+00:00",
                "origin_channel": "web",
                "session_id": "sess-enforce",
                "user_language": "zh",
                "user_message": "测试",
                "trace_id": "enforce-pin",
                "turn_type": "user_intent",
                "aiap_name": aiap,
                "package_name": aiap,
                "loading_mode": "normal",
                "engine_file": "normal_engine.aisop.json",
                "entry_path": str(entry),
                "nodes_in_path": ["Start", "CastHexagram", "SaveRecord"],
                "current_node": "SaveRecord",
                "last_completed_node": "CastHexagram",
                "nodes_status": {
                    "Start": {"status": "PASS"},
                    "CastHexagram": {"status": "PASS"},
                },
                "user_gates_presented": {
                    "CastHexagram": {"gate_kind": "hsaw_pause_with_choice", "user_answer": ""}
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return aiap, str(entry)


def test_enforce_mints_an_answerable_sovereignty_gate(tmp_path):
    # doc 272: the v6.5.0-era enforce froze without a menu - unanswerable under
    # the hardened authority machine. It now mints a real gate.
    uga = load_tool("execute_engine_uga_modern", "user_gate_audit.py")
    aiap, entry = _bypassed_gate_corpse(tmp_path)

    result = uga.enforce(str(tmp_path), aiap, "CastHexagram", entry)

    assert result["gate_mint"]["status"] == "ok", result["gate_mint"]
    persisted = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    pend = persisted["pending_human_choice"]
    assert pend["pause_scope"] == "sovereignty_enforce"
    assert persisted["status"] == "waiting_user"
    assert persisted["pipeline_state"] == "WAITING_USER"
    assert persisted["current_node"] == "CastHexagram"
    assert persisted["last_completed_node"] != "CastHexagram"
    assert persisted["resume_checkpoint"]["entry_node"] == "CastHexagram"
    cache = json.loads((tmp_path / f"{aiap}.CastHexagram.json").read_text(encoding="utf-8"))
    assert cache["status"] == "WAITING_USER"
    assert cache["bypassed_status"] == "PASS"

    persisted["pending_human_choice"]["delivery_status"] = "OBSERVED"
    persisted["pending_human_choice"]["delivery_channel"] = "web"
    (tmp_path / "_index.json").write_text(
        json.dumps(persisted, ensure_ascii=False), encoding="utf-8"
    )
    resolved = gate.resume_waiting_execution(
        tmp_path, "1", origin_channel="web", session_id="sess-enforce"
    )
    assert resolved["state"] == "RESOLVED", resolved
    final = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    assert final["resume_ticket"]["status"] == "READY"
    assert final["resume_ticket"]["entry_node"] == "CastHexagram"


def test_enforce_on_terminal_run_keeps_legacy_freeze_only(tmp_path):
    uga = load_tool("execute_engine_uga_modern2", "user_gate_audit.py")
    aiap, entry = _bypassed_gate_corpse(tmp_path, status="completed")

    result = uga.enforce(str(tmp_path), aiap, "CastHexagram", entry)

    assert result["gate_mint"]["status"] == "refused"
    persisted = json.loads((tmp_path / "_index.json").read_text(encoding="utf-8"))
    assert "pending_human_choice" not in persisted
    cache = json.loads((tmp_path / f"{aiap}.CastHexagram.json").read_text(encoding="utf-8"))
    assert cache["status"] == "WAITING_USER"  # forensic freeze preserved


def test_audit_names_the_cacheless_gate_shape(tmp_path):
    uga = load_tool("execute_engine_uga_modern3", "user_gate_audit.py")
    aiap, entry = _bypassed_gate_corpse(tmp_path)
    (tmp_path / f"{aiap}.CastHexagram.json").unlink()

    verdict = uga.audit(str(tmp_path), aiap, "CastHexagram", entry)

    assert verdict["status"] == "NO_NODE_CACHE"


def test_a_paused_dispatched_node_lands_pause_evidence_without_a_plan(tmp_path):
    # DEF-6764 (cache/252, doc 310): dispatched -> gate unanswered -> doorway
    # refuses the PLAN -> the node lawfully pauses. Its pause evidence must land
    # through the same machine-backed WAITING_USER lane that bypasses the freeze.
    # The freeze stops business progress, not audit evidence; terminal results
    # still require the projected PLAN.
    target = tmp_path / "main.aisop.json"
    write_json(
        target,
        [
            {"role": "system", "content": {}},
            {
                "role": "user",
                "content": {
                    "aisop": {"main": "graph TD"},
                    "functions": {"EvolveStep": {"user_gate": True, "step1": "run"}},
                },
            },
        ],
    )
    pending = menu()
    cache_dir = index(
        tmp_path,
        90,
        "使用creator进化 demo",
        channel="web",
        entry_path=str(target),
        aiap_name="demo",
        dispatch_plan={
            "EvolveStep": {"execute_mode": "agent", "expected_agent_id": "auto-deadbeef"}
        },
        human_doubt_gate={"state": "WAITING_USER", "execution_frozen": True},
        pending_human_choice=pending,
        user_gates_presented={
            "EvolveStep": {"presented_at": "2026-08-25T00:00:00Z"}
        },
    )

    refused_pass = writer.write_node_cache(
        cache_dir,
        "demo",
        "EvolveStep",
        {
            "status": "PASS",
            "output": "business result",
            "user_summary": "结果",
            "tool_calls": 3,
            "agent_id": "auto-deadbeef",
        },
    )
    assert refused_pass["status"] == "error"

    landed = writer.write_node_cache(
        cache_dir,
        "demo",
        "EvolveStep",
        {
            "status": "WAITING_USER",
            "question": pending["question"],
            "completed": False,
            "output": "paused at the sovereignty gate",
            "user_summary": "等待用户裁决",
            "tool_calls": 3,
            "agent_id": "auto-deadbeef",
        },
    )
    assert landed["status"] == "ok", landed["errors"]
    stored = json.loads((cache_dir / "demo.EvolveStep.json").read_text(encoding="utf-8"))
    assert stored["status"] == "WAITING_USER"
    assert stored["completed"] is False


def test_the_pause_evidence_lane_still_requires_the_live_pending_choice(tmp_path):
    # Without a live pending choice there is no machine-backed pause to record:
    # a WAITING_USER write with no projection stays refused at the PLAN barrier.
    target = tmp_path / "main.aisop.json"
    write_json(
        target,
        [
            {"role": "system", "content": {}},
            {
                "role": "user",
                "content": {
                    "aisop": {"main": "graph TD"},
                    "functions": {"EvolveStep": {"step1": "run"}},
                },
            },
        ],
    )
    cache_dir = index(
        tmp_path,
        91,
        "使用creator进化 demo",
        channel="web",
        entry_path=str(target),
        aiap_name="demo",
        dispatch_plan={
            "EvolveStep": {"execute_mode": "agent", "expected_agent_id": "auto-deadbeef"}
        },
    )

    refused = writer.write_node_cache(
        cache_dir,
        "demo",
        "EvolveStep",
        {
            "status": "WAITING_USER",
            "question": "🤖 一个没有登记在案的问题",
            "completed": False,
            "output": "paused",
            "user_summary": "等待",
            "tool_calls": 1,
            "agent_id": "auto-deadbeef",
        },
    )
    assert refused["status"] == "error"
    assert any("PLAN_NOT_PERSISTED_BEFORE_EXECUTION" in e for e in refused["errors"])


def _cache256_shape(tmp_path, *, delivery: str, cache_name: str = "256") -> Path:
    # The full same-session provenance chain of cache/256: gate and pending are
    # question-linked, menu_presented, and source_turn-bound to the cache name.
    cache_dir = tmp_path / cache_name
    cache_dir.mkdir(parents=True, exist_ok=True)
    index_path = cache_dir / "_index.json"
    index_path.write_text(
        json.dumps(
            {
                "cache_schema_version": "1.0",
                "engine_version": "6.20.17",
                "status": "waiting_user",
                "pipeline_state": "WAITING_USER",
                "started_at": "2026-08-25T20:43:14+00:00",
                "origin_channel": "web",
                "session_id": "sess-256",
                "user_language": "zh",
                "user_message": "使用creator进化 demo",
                "trace_id": "livelock-pin",
                "turn_type": "user_intent",
                "aiap_name": "demo",
                "entry_path": "D:/fixture/main.aisop.json",
                "nodes_in_path": ["Start", "PipelineStart"],
                "current_node": "PipelineStart",
                "last_completed_node": "Start",
                "nodes_status": {
                    "Start": {"status": "PASS"},
                    "PipelineStart": {"status": "WAITING_USER"},
                },
                "pending_human_choice": {
                    "question_id": "choice-256-pin",
                    "status": "WAITING_USER",
                    "pause_scope": "business_gate",
                    "question": "🤖 Critical 缺陷需您裁决",
                    "public_prompt": guarded_prompt(
                        "🤖 Critical 缺陷需您裁决\\n"
                        "1. 重新捕获基线并继续\\n"
                        "2. 记录缺陷但按现状继续\\n"
                        "3. 中止本次进化运行\\n"
                        "也可以直接用自己的话说明具体要求。"
                    ),
                    "delivery_status": delivery,
                    "delivery_channel": "web" if delivery == "OBSERVED" else None,
                    "presented_at": "2026-08-25T21:11:14+00:00",
                    "origin_channel": "web",
                    "source_turn_id": int(cache_name),
                    "execution_frozen": True,
                    "provenance_owner": "human_intent_gate",
                    "numeric_reply_enabled": True,
                    "allow_free_text": True,
                    "options": [
                        {
                            "index": 1,
                            "kind": "execute",
                            "label": "重新捕获基线并继续",
                            "intent": "authorize_defect_fix:recapture",
                            "aliases": ["1", "重新捕获", "recapture", "fix"],
                        },
                        {
                            "index": 2,
                            "kind": "resume",
                            "label": "记录缺陷但按现状继续",
                            "intent": "defer_defect",
                            "aliases": ["2", "继续", "defer"],
                        },
                        {
                            "index": 3,
                            "kind": "cancel",
                            "label": "中止本次进化运行",
                            "intent": "abort_run",
                            "aliases": ["3", "中止", "abort"],
                        },
                    ],
                },
                "human_doubt_gate": {
                    "contract_version": "1.0",
                    "state": "WAITING_USER",
                    "reason_code": "CRITICAL_DEFECT_DISCOVERED",
                    "execution_frozen": True,
                    "requires_human_answer": True,
                    "menu_presented": True,
                    "question_id": "choice-256-pin",
                    "source_turn_id": int(cache_name),
                    "origin_channel": "web",
                    "provenance_owner": "human_intent_gate",
                    "principle": "doubt_analyze_options_stop_wait",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return index_path


def test_full_same_session_provenance_binds_without_l2b_observation(tmp_path):
    # cache/256 livelock (doc 317): every human answer was refused because the
    # same-session authority conjunction required delivery_status=OBSERVED -
    # contra runtime_contract context_boundary, which rules that same-session/
    # channel/question provenance authorizes WITHOUT waiting for L2B. The
    # OBSERVED prerequisite made the whole authority dead code: observation only
    # runs at a turn boundary the waiting host never opens.
    index_path = _cache256_shape(tmp_path, delivery="NOT_OBSERVED")

    result = gate.resume_waiting_execution(
        index_path.parent, "1", origin_channel="web", session_id="sess-256",
    )

    assert result["state"] == "RESOLVED", result
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    resolution = persisted["human_doubt_gate"]["resolution"]
    assert resolution["choice_authority"] == "same_session_machine_menu"


def test_cross_channel_unobserved_menu_still_refuses(tmp_path):
    # The OBSERVED authority remains the only cross-channel key: an answer from
    # another channel cannot bind an unobserved menu.
    index_path = _cache256_shape(tmp_path, delivery="NOT_OBSERVED")

    result = gate.resume_waiting_execution(
        index_path.parent, "1", origin_channel="telegram", session_id="sess-256",
    )

    assert result["state"] == "WAITING_USER"
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    assert persisted["pending_human_choice"]["status"] == "WAITING_USER"


def test_foreign_session_unobserved_menu_still_refuses(tmp_path):
    index_path = _cache256_shape(tmp_path, delivery="NOT_OBSERVED")

    result = gate.resume_waiting_execution(
        index_path.parent, "1", origin_channel="web", session_id="sess-other",
    )

    assert result["state"] == "WAITING_USER"
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    assert persisted["pending_human_choice"]["status"] == "WAITING_USER"
