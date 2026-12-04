from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
ENGINE_DIR = ROOT / "examples/simple/Soul_Agent/soulrun_aiap"
ENGINE_TOOLS = ENGINE_DIR / "python_tools"
TEMPLATE_TOOLS = (
    ROOT / "src/soulbot/templates/basic/soulrun_aiap/python_tools"
)
sys.path.insert(0, str(ENGINE_TOOLS))

from checkpoint_recovery import (  # noqa: E402
    STATE_FILE_NAME,
    cancel_recovery,
    capacity_checkpoint,
    close_recovery_state,
    find_cache_dir,
    plan_recovery,
    recovery_execution_context,
    resolve_recovery,
    start_recovery,
)
from human_intent_gate import execution_block_reason  # noqa: E402
from prepare_cache import finalize_execution_context  # noqa: E402
from public_delivery_observer import observe_persisted_response  # noqa: E402
from resume_plan import build_resume_plan  # noqa: E402


NOW = datetime(2026, 7, 28, 12, 0, tzinfo=timezone.utc)


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def _cache(tmp_path: Path, *, status="in_progress", pipeline_state="RUNNING") -> Path:
    cache_dir = tmp_path / ".execution_cache" / "63"
    _write_json(
        cache_dir / "_index.json",
        {
            "engine_version": "6.14.17",
            "user_message": "分析测试标的",
            "status": status,
            "started_at": "2026-07-28T11:59:00+00:00",
            "cache_schema_version": "1.0",
            "trace_id": "checkpoint-test-trace",
            "pipeline_state": pipeline_state,
            "session_id": "session-1",
            "aiap_name": "stock",
            "current_node": "FetchData",
            "last_completed_node": "ParseSymbol",
            "nodes_in_path": ["ParseSymbol", "FetchData", "Report"],
            "nodes_status": {"ParseSymbol": {"status": "PASS"}},
        },
    )
    return cache_dir


def _plan(cache_dir: Path, *, now=NOW, error_code=-32603):
    return plan_recovery(
        cache_dir,
        session_id="session-1",
        error_class="prompt_rpc_error",
        error_code=error_code,
        now=now,
    )


def _set_hsaw_wait(
    cache_dir: Path,
    *,
    pending: dict | None = None,
) -> None:
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(
        status="waiting_user",
        pipeline_state="WAITING_USER",
        origin_channel="web",
        human_doubt_gate={
            "contract_version": "1.0",
            "state": "WAITING_USER",
            "reason_code": "CONTEXT_DEPENDENT_INPUT_WITHOUT_VISIBLE_PENDING_CHOICE",
            "execution_frozen": True,
            "source_turn_id": 63,
            "provenance_owner": "human_intent_gate",
        },
    )
    if pending is not None:
        index["pending_human_choice"] = pending
    _write_json(index_path, index)


def _pending_choice(*, delivery_status: str, delivery_channel: str) -> dict:
    return {
        "question_id": "choice-test",
        "status": "WAITING_USER",
        "question": "请确认。",
        "public_prompt": "请确认：\n1. 继续\n2. 取消",
        "options": [
            {"index": 1, "kind": "resume", "intent": "resume", "label": "继续"},
            {"index": 2, "kind": "cancel", "intent": "cancel", "label": "取消"},
        ],
        "allow_free_text": True,
        "numeric_reply_enabled": True,
        "recommendation_is_binding": False,
        "origin_channel": "web",
        "source_turn_id": 63,
        "execution_frozen": True,
        "delivery_status": delivery_status,
        "delivery_channel": delivery_channel,
        "provenance_owner": "human_intent_gate",
    }


def test_three_attempts_use_10_30_60_then_exhaust(tmp_path):
    cache_dir = _cache(tmp_path)
    observed = []

    for expected_attempt, expected_delay in enumerate((10, 30, 60), start=1):
        planned = _plan(cache_dir, now=NOW + timedelta(minutes=expected_attempt))
        observed.append(planned["delay_seconds"])
        assert planned["attempt"] == expected_attempt
        started = start_recovery(
            cache_dir,
            recovery_token=planned["recovery_token"],
            now=NOW + timedelta(minutes=expected_attempt, seconds=expected_delay),
        )
        assert started["attempt"] == expected_attempt
        assert f"Recovery attempt: {expected_attempt}/3." in started["prompt"]

    exhausted = _plan(cache_dir, now=NOW + timedelta(hours=1))

    assert observed == [10.0, 30.0, 60.0]
    assert exhausted["action"] == "stop"
    assert exhausted["reason"] == "recovery_attempts_exhausted"
    assert exhausted["attempt"] == 3
    assert exhausted["cache_terminalized"] is True
    assert exhausted["cache_terminalization_error"] is None
    index = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))
    assert index["status"] == "failed"
    assert index["pipeline_state"] == "FAILED"
    assert index["execution_complete"] is False
    assert index["failure_code"] == "ACP_RECOVERY_EXHAUSTED"
    assert index["terminal_reason"] == "ACP_RECOVERY_EXHAUSTED"
    assert index["resume_prohibited"] is True
    assert index["host_lifecycle"]["response_persisted"] is False
    assert index["host_lifecycle"]["completion_authority"] == (
        "engine_recovery_exhaustion"
    )
    assert index["recovery_observation"]["state"] == "EXHAUSTED"
    assert index["recovery_observation"]["attempt"] == 3
    assert index["run_termination"]["recovery_attempts"] == 3


def test_recovery_exhaustion_retires_human_resume_authority(tmp_path):
    cache_dir = _cache(tmp_path)
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["resume_ticket"] = {
        "ticket_id": "resume_exhaustion_test",
        "kind": "human_answer",
        "status": "READY",
        "entry_node": "FetchData",
        "trace_id": index["trace_id"],
        "resume_plan_required": True,
    }
    index["active_resume_attempt"] = {
        "event_id": "resume_plan_exhaustion_test",
        "status": "PAUSED_AGAIN",
        "node": "FetchData",
        "provenance_owner": "resume_plan",
    }
    _write_json(index_path, index)

    for attempt, delay in enumerate((10, 30, 60), start=1):
        planned = _plan(cache_dir, now=NOW + timedelta(minutes=attempt))
        start_recovery(
            cache_dir,
            recovery_token=planned["recovery_token"],
            now=NOW + timedelta(minutes=attempt, seconds=delay),
        )
    exhausted = _plan(cache_dir, now=NOW + timedelta(hours=1))
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert exhausted["cache_terminalized"] is True
    assert stored["resume_ticket"]["status"] == "RETIRED"
    assert stored["resume_ticket"]["previous_status"] == "READY"
    assert stored["active_resume_attempt"]["status"] == "RETIRED"
    assert stored["active_resume_attempt"]["previous_status"] == "PAUSED_AGAIN"
    assert stored["resume_ticket"]["resume_plan_required"] is False


def test_prompt_contains_only_the_four_approved_lines(tmp_path):
    cache_dir = _cache(tmp_path)
    planned = _plan(cache_dir)

    started = start_recovery(
        cache_dir,
        recovery_token=planned["recovery_token"],
        now=NOW + timedelta(seconds=10),
    )

    assert started["prompt"].splitlines() == [
        "Execution was interrupted.",
        "Interruption reason: prompt_rpc_error; error code: -32603.",
        "Recovery attempt: 1/3.",
        "Physically read the Execute Engine and strictly follow its native resume flow.",
    ]


def test_recovery_start_persists_tool_owned_delivery_scope(tmp_path):
    cache_dir = _cache(tmp_path)
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["render_claim_events"] = {
        "business": [{"node": "ParseSymbol"}],
        "engine_self": [
            {"node": "Router.match"},
            {"node": "Router.cache-setup"},
            {"node": "programExec.dispatch-plan"},
        ],
    }
    index_path.write_text(json.dumps(index), encoding="utf-8")
    planned = _plan(cache_dir)

    started = start_recovery(
        cache_dir,
        recovery_token=planned["recovery_token"],
        now=NOW + timedelta(seconds=10),
    )
    persisted = json.loads(index_path.read_text(encoding="utf-8"))
    observation = persisted["recovery_observation"]

    assert started["recovery_observation_recorded"] is True
    assert started["recovery_observation_error"] is None
    assert observation["provenance_owner"] == "checkpoint_recovery"
    assert observation["attempt"] == 1
    assert observation["recovery_scope"] == "active_node_missing_cache"
    assert observation["resume_entry_node"] == "FetchData"
    assert observation["business_claims_before_recovery"] == ["ParseSymbol"]
    assert observation["engine_claims_before_recovery"] == [
        "Router.match",
        "Router.cache-setup",
        "programExec.dispatch-plan",
    ]


def test_successful_recovery_resolves_active_point_and_observation(tmp_path):
    cache_dir = _cache(tmp_path)
    planned = _plan(cache_dir)
    started = start_recovery(
        cache_dir,
        recovery_token=planned["recovery_token"],
        now=NOW + timedelta(seconds=10),
    )

    resolved = resolve_recovery(
        cache_dir,
        recovery_token=planned["recovery_token"],
        now=NOW + timedelta(seconds=20),
    )
    state = json.loads((cache_dir / STATE_FILE_NAME).read_text(encoding="utf-8"))
    point = state["points"][planned["failure_point_id"]]
    index = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))

    assert started["action"] == "resume"
    assert resolved["action"] == "completed"
    assert resolved["reason"] == "recovery_resolved"
    assert resolved["attempt"] == 1
    assert state["active_point_id"] is None
    assert point["state"] == "RESOLVED"
    assert point["recovery_token"] is None
    assert point["next_retry_at"] is None
    assert index["recovery_observation"]["state"] == "RESOLVED"
    assert index["recovery_observation"]["outcome"] == "provider_run_completed"

    duplicate = resolve_recovery(
        cache_dir,
        recovery_token=planned["recovery_token"],
        now=NOW + timedelta(seconds=30),
    )
    assert duplicate["action"] == "completed"
    assert duplicate["reason"] == "recovery_already_resolved"


def test_terminal_callback_closes_stale_running_recovery_state(tmp_path):
    cache_dir = _cache(tmp_path, status="abandoned", pipeline_state="ABANDONED")
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(execution_complete=False, abandoned_at=NOW.isoformat())
    index["host_lifecycle"] = {"response_persisted": True}
    _write_json(index_path, index)
    _write_json(
        cache_dir / STATE_FILE_NAME,
        {
            "schema_version": "1.0",
            "active_point_id": "point-stale",
            "points": {
                "point-stale": {
                    "state": "RUNNING",
                    "recovery_token": "secret",
                    "next_retry_at": NOW.isoformat(),
                }
            },
        },
    )

    finalized = finalize_execution_context(cache_dir, response_persisted=True)
    state = json.loads((cache_dir / STATE_FILE_NAME).read_text(encoding="utf-8"))

    assert finalized["status"] == "abandoned"
    assert finalized["recovery_state_closure"]["action"] == "completed"
    assert state["active_point_id"] is None
    assert state["points"]["point-stale"]["state"] == "TERMINALIZED"
    assert state["points"]["point-stale"]["recovery_token"] is None
    assert state["terminal_state"] == "ABANDONED"


def test_close_recovery_state_is_noop_without_state_file(tmp_path):
    cache_dir = _cache(tmp_path)

    result = close_recovery_state(
        cache_dir,
        terminal_state="FAILED",
        reason="test_terminal",
        now=NOW,
    )

    assert result == {
        "action": "not_applicable",
        "reason": "recovery_state_missing",
        "closed_points": [],
    }


def test_resolve_recovery_rejects_wrong_token_without_mutation(tmp_path):
    cache_dir = _cache(tmp_path)
    planned = _plan(cache_dir)
    start_recovery(
        cache_dir,
        recovery_token=planned["recovery_token"],
        now=NOW + timedelta(seconds=10),
    )

    rejected = resolve_recovery(
        cache_dir,
        recovery_token="wrong-token",
        now=NOW + timedelta(seconds=20),
    )
    state = json.loads((cache_dir / STATE_FILE_NAME).read_text(encoding="utf-8"))
    point = state["points"][state["active_point_id"]]

    assert rejected == {"action": "stop", "reason": "recovery_token_invalid"}
    assert point["state"] == "RUNNING"


def test_cancelled_wait_does_not_consume_attempt(tmp_path):
    cache_dir = _cache(tmp_path)
    first = _plan(cache_dir)

    cancelled = cancel_recovery(
        cache_dir,
        recovery_token=first["recovery_token"],
        reason="shutdown_requested",
        now=NOW + timedelta(seconds=2),
    )
    second = _plan(cache_dir, now=NOW + timedelta(seconds=3))

    assert cancelled["attempt"] == 0
    assert second["attempt"] == 1
    assert second["delay_seconds"] == 10
    state = json.loads((cache_dir / STATE_FILE_NAME).read_text(encoding="utf-8"))
    point = state["points"][state["active_point_id"]]
    assert point["attempts_started"] == 0


def test_cancelled_running_recovery_is_paused_not_resolved(tmp_path):
    cache_dir = _cache(tmp_path)
    planned = _plan(cache_dir)
    start_recovery(
        cache_dir,
        recovery_token=planned["recovery_token"],
        now=NOW + timedelta(seconds=10),
    )

    cancelled = cancel_recovery(
        cache_dir,
        recovery_token=planned["recovery_token"],
        reason="recovery_run_failed",
        now=NOW + timedelta(seconds=20),
    )
    state = json.loads((cache_dir / STATE_FILE_NAME).read_text(encoding="utf-8"))
    point = state["points"][state["active_point_id"]]

    assert cancelled["reason"] == "recovery_cancelled"
    assert cancelled["attempt"] == 1
    assert point["state"] == "PAUSED"
    assert point["recovery_token"] is None
    assert point["cancel_reason"] == "recovery_run_failed"


def test_duplicate_plan_reuses_pending_attempt_and_token(tmp_path):
    cache_dir = _cache(tmp_path)
    first = _plan(cache_dir)
    duplicate = _plan(cache_dir, now=NOW + timedelta(seconds=4))

    assert duplicate["reason"] == "recovery_already_scheduled"
    assert duplicate["attempt"] == 1
    assert duplicate["recovery_token"] == first["recovery_token"]
    assert duplicate["delay_seconds"] == 6


def test_new_durable_progress_creates_a_new_point_with_fresh_budget(tmp_path):
    cache_dir = _cache(tmp_path)
    first = _plan(cache_dir)
    start_recovery(
        cache_dir,
        recovery_token=first["recovery_token"],
        now=NOW + timedelta(seconds=10),
    )

    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(current_node="Report", last_completed_node="FetchData")
    index["nodes_status"]["FetchData"] = {"status": "PASS"}
    _write_json(index_path, index)
    second_point = _plan(cache_dir, now=NOW + timedelta(minutes=1))

    assert second_point["failure_point_id"] != first["failure_point_id"]
    assert second_point["attempt"] == 1
    assert second_point["delay_seconds"] == 10


def test_terminal_cache_recovery_closes_prior_transport_attempt_and_enters_summary(
    tmp_path,
):
    cache_dir = _cache(tmp_path)
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(
        engine_version="6.21.14",
        current_node="Report",
        last_completed_node="Report",
        nodes_status={
            "ParseSymbol": {"status": "PASS"},
            "FetchData": {"status": "PASS"},
            "Report": {"status": "PASS"},
        },
    )
    plan = build_resume_plan(
        "FetchData",
        "inline",
        "inline_planned",
        user_language="zh",
        position=2,
        total=3,
        engine_version="6.21.14",
    )
    event = {
        "event_id": "resume_plan_transport_old",
        "sequence": 1,
        "attempt": 1,
        "source_kind": "transport_recovery",
        "source_id": "checkpoint_recovery",
        "node": "FetchData",
        "execute_mode": "inline",
        "expected_agent_id": "inline_planned",
        "plan": plan,
        "original_logical_plan_preserved": True,
        "completed_nodes_before_resume": ["ParseSymbol"],
        "engine_claims_before_resume": ["Router.cache-setup"],
        "status": "PERSISTED",
        "boundary_delivery_status": "UNVERIFIED",
        "persisted_at": "2026-07-28T12:00:00+00:00",
        "provenance_owner": "resume_plan",
    }
    index["resume_plan_events"] = [event]
    index["active_resume_attempt"] = dict(event)
    index["recovery_observation"] = {
        "resumed_from_crash": True,
        "failure_point_id": "old-point",
        "attempt": 1,
        "started_at": "2026-07-28T12:00:00+00:00",
        "recovery_scope": "active_node_missing_cache",
        "resume_entry_node": "FetchData",
        "status": "CONSUMED",
        "resume_plan_event_id": event["event_id"],
        "provenance_owner": "checkpoint_recovery",
    }
    _write_json(index_path, index)

    planned = _plan(cache_dir, now=NOW + timedelta(minutes=2))
    started = start_recovery(
        cache_dir,
        recovery_token=planned["recovery_token"],
        now=NOW + timedelta(minutes=2, seconds=10),
    )
    stored = json.loads(index_path.read_text(encoding="utf-8"))

    assert planned["recovery_scope"] == "terminal_cache"
    assert started["recovery_observation_recorded"] is True, started
    assert stored["recovery_observation"]["resume_entry_node"] == "Router.execution-summary"
    assert stored["recovery_observation"]["failure_point_node"] == "Report"
    assert stored["recovery_observation_history"][-1]["failure_point_id"] == "old-point"
    assert "active_resume_attempt" not in stored
    assert stored["resume_plan_events"][0]["status"] == "COMPLETED"
    assert execution_block_reason(
        stored,
        "append_render_claim",
        node="Router.execution-summary",
    ) is None


def test_runtime_metadata_churn_does_not_reset_failure_point(tmp_path):
    cache_dir = _cache(tmp_path)
    node_path = cache_dir / "stock.FetchData.json"
    _write_json(
        node_path,
        {
            "status": "PARTIAL",
            "output": "durable partial result",
            "steps_done": ["step1"],
            "updated_at": "2026-07-28T12:00:00Z",
            "trace_id": "trace-1",
            "tool_calls": 4,
            "step_coverage_audit": {"status": "WARN", "audited_at": "old"},
        },
    )
    first = _plan(cache_dir)
    start_recovery(
        cache_dir,
        recovery_token=first["recovery_token"],
        now=NOW + timedelta(seconds=10),
    )

    node = json.loads(node_path.read_text(encoding="utf-8"))
    node.update(
        updated_at="2026-07-28T12:01:00Z",
        trace_id="trace-2",
        tool_calls=99,
        render_claim_events={"claimed_at": "new"},
    )
    node["step_coverage_audit"] = {"status": "PASS", "audited_at": "new"}
    _write_json(node_path, node)
    second = _plan(cache_dir, now=NOW + timedelta(minutes=1))

    assert second["failure_point_id"] == first["failure_point_id"]
    assert second["attempt"] == 2

    start_recovery(
        cache_dir,
        recovery_token=second["recovery_token"],
        now=NOW + timedelta(minutes=1, seconds=30),
    )
    node["output"] = "new durable result"
    _write_json(node_path, node)
    progressed = _plan(cache_dir, now=NOW + timedelta(minutes=2))

    assert progressed["failure_point_id"] != first["failure_point_id"]
    assert progressed["attempt"] == 1


def test_changed_error_code_does_not_reset_same_point(tmp_path):
    cache_dir = _cache(tmp_path)
    first = _plan(cache_dir, error_code=-32603)
    start_recovery(
        cache_dir,
        recovery_token=first["recovery_token"],
        now=NOW + timedelta(seconds=10),
    )

    second = _plan(cache_dir, now=NOW + timedelta(minutes=1), error_code=-32000)

    assert second["failure_point_id"] == first["failure_point_id"]
    assert second["attempt"] == 2
    assert second["delay_seconds"] == 30


def test_waiting_user_and_delivered_terminal_runs_are_not_resumed(tmp_path):
    waiting = _cache(tmp_path / "waiting", status="waiting_user", pipeline_state="WAITING_USER")
    completed = _cache(tmp_path / "done", status="completed", pipeline_state="COMPLETED")
    index_path = completed / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["host_lifecycle"] = {"response_persisted": True}
    _write_json(index_path, index)

    assert _plan(waiting)["reason"] == "engine_waiting_for_user"
    assert _plan(completed)["action"] == "completed"
    assert not (waiting / STATE_FILE_NAME).exists()
    assert not (completed / STATE_FILE_NAME).exists()


def test_undelivered_hsaw_choice_recovers_only_choice_delivery(tmp_path):
    waiting = _cache(tmp_path, status="waiting_user", pipeline_state="WAITING_USER")
    _set_hsaw_wait(waiting)

    planned = _plan(waiting)
    started = start_recovery(
        waiting,
        recovery_token=planned["recovery_token"],
        now=NOW + timedelta(seconds=10),
    )
    context = recovery_execution_context(waiting, "session-1")

    assert planned["action"] == "resume"
    assert planned["recovery_scope"] == "hsaw_choice_delivery"
    assert planned["delay_seconds"] == 10
    assert started["recovery_scope"] == "hsaw_choice_delivery"
    assert context is not None
    assert context["human_doubt_gate_state"] == "WAITING_USER"
    assert context["execution_frozen"] is True
    assert context["recovery_scope"] == "hsaw_choice_delivery"


def test_persisting_pending_choice_does_not_reset_choice_delivery_budget(tmp_path):
    waiting = _cache(tmp_path, status="waiting_user", pipeline_state="WAITING_USER")
    _set_hsaw_wait(waiting)
    first = _plan(waiting)
    start_recovery(
        waiting,
        recovery_token=first["recovery_token"],
        now=NOW + timedelta(seconds=10),
    )

    _set_hsaw_wait(
        waiting,
        pending=_pending_choice(delivery_status="PENDING", delivery_channel=""),
    )
    second = _plan(waiting, now=NOW + timedelta(minutes=1))

    assert second["failure_point_id"] == first["failure_point_id"]
    assert second["attempt"] == 2
    assert second["delay_seconds"] == 30
    assert second["recovery_scope"] == "hsaw_choice_delivery"


def test_observed_hsaw_choice_stays_frozen_without_recovery(tmp_path):
    waiting = _cache(tmp_path, status="waiting_user", pipeline_state="WAITING_USER")
    _set_hsaw_wait(
        waiting,
        pending=_pending_choice(delivery_status="OBSERVED", delivery_channel="web"),
    )

    planned = _plan(waiting)

    assert planned == {"action": "stop", "reason": "engine_waiting_for_user"}
    assert not (waiting / STATE_FILE_NAME).exists()


def test_completed_execution_with_unknown_delivery_resumes_without_replay(tmp_path):
    completed = _cache(tmp_path, status="completed", pipeline_state="COMPLETED")
    index_path = completed / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index.update(
        execution_complete=True,
        completed_at="2026-07-28T12:00:00Z",
        trace_id="trace-complete",
        user_language="zh",
    )
    _write_json(index_path, index)

    planned = _plan(completed)
    started = start_recovery(
        completed,
        recovery_token=planned["recovery_token"],
        now=NOW + timedelta(seconds=10),
    )
    context = recovery_execution_context(completed, "session-1")

    assert planned["action"] == "resume"
    assert planned["attempt"] == 1
    assert started["action"] == "resume"
    assert context == {
        "turn_id": 63,
        "cache_dir": str(completed.resolve()),
        "cache_name": "63",
        "trace_id": "trace-complete",
        "session_id": "session-1",
        "user_language": "zh",
        "conversation_context_path": str(completed / "conversation_context.json"),
        "requested_model": None,
        "human_doubt_gate_state": "UNKNOWN",
        "execution_frozen": False,
        "recovery_scope": "completed_delivery_unknown",
    }


def test_find_cache_dir_uses_session_and_nonterminal_status(tmp_path):
    cache_dir = _cache(tmp_path)

    assert find_cache_dir(tmp_path, "session-1") == cache_dir.resolve()
    assert find_cache_dir(tmp_path, "different") is None


def test_find_cache_dir_hides_terminal_runs_from_recovery_but_not_the_observer(tmp_path):
    """cache/166: the cancel turn produced no observation at all.

    A cancelled run reaches status=abandoned INSIDE the turn, so the post-turn
    L2B callback found no cache and returned silently: the observation on disk
    was the previous turn's and host_lifecycle still claimed WAITING_USER.
    Recovery must still refuse terminal runs, so the observer opts in explicitly.
    """
    for status in ("abandoned", "failed"):
        cache_dir = _cache(tmp_path / status, status=status, pipeline_state="ABANDONED")

        assert find_cache_dir(tmp_path / status, "session-1") is None
        assert (
            find_cache_dir(tmp_path / status, "session-1", include_terminal=True)
            == cache_dir.resolve()
        )

        # Once the observer has run, the lifecycle marks delivery and the same
        # terminal run must not be observed twice.
        index_path = cache_dir / "_index.json"
        index = json.loads(index_path.read_text(encoding="utf-8"))
        index["host_lifecycle"] = {"response_persisted": True}
        index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
        assert find_cache_dir(tmp_path / status, "session-1", include_terminal=True) is None


def test_find_cache_dir_includes_completed_unknown_delivery(tmp_path):
    cache_dir = _cache(tmp_path, status="completed", pipeline_state="COMPLETED")

    assert find_cache_dir(tmp_path, "session-1") == cache_dir.resolve()

    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["host_lifecycle"] = {"response_persisted": True}
    _write_json(index_path, index)

    assert find_cache_dir(tmp_path, "session-1") is None


def test_find_cache_dir_keeps_completed_delivery_with_active_recovery(tmp_path):
    cache_dir = _cache(tmp_path, status="completed", pipeline_state="COMPLETED")
    index_path = cache_dir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["host_lifecycle"] = {"response_persisted": True}
    _write_json(index_path, index)
    _write_json(
        cache_dir / STATE_FILE_NAME,
        {
            "schema_version": "1.0",
            "active_point_id": "point-1",
            "points": {"point-1": {"state": "RUNNING"}},
        },
    )

    assert find_cache_dir(tmp_path, "session-1") == cache_dir.resolve()

    state_path = cache_dir / STATE_FILE_NAME
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["active_point_id"] = None
    state["points"]["point-1"]["state"] = "RESOLVED"
    _write_json(state_path, state)

    assert find_cache_dir(tmp_path, "session-1") is None


def test_find_cache_dir_never_falls_back_to_stale_waiting_turn(tmp_path):
    old_wait = _cache(tmp_path, status="waiting_user", pipeline_state="WAITING_USER")
    newer = tmp_path / ".execution_cache" / "64"
    index = json.loads((old_wait / "_index.json").read_text(encoding="utf-8"))
    index.update(status="completed", pipeline_state="COMPLETED")
    index["host_lifecycle"] = {"response_persisted": True}
    _write_json(newer / "_index.json", index)

    assert find_cache_dir(tmp_path, "session-1") is None


def test_orphaned_recovery_lock_is_reclaimed(tmp_path):
    cache_dir = _cache(tmp_path)
    lock_path = (cache_dir / STATE_FILE_NAME).with_suffix(".json.lock")
    lock_path.write_text("", encoding="utf-8")
    old = time.time() - 60
    os.utime(lock_path, (old, old))

    planned = _plan(cache_dir)

    assert planned["action"] == "resume"
    assert not lock_path.exists()


def test_corrupt_recovery_state_fails_closed_without_resetting_budget(tmp_path):
    cache_dir = _cache(tmp_path)
    state_path = cache_dir / STATE_FILE_NAME
    state_path.write_text("[]", encoding="utf-8")

    result = _plan(cache_dir)

    assert result == {"action": "stop", "reason": "recovery_state_invalid"}
    assert state_path.read_text(encoding="utf-8") == "[]"


def test_runtime_and_template_recovery_tools_are_identical():
    runtime = ENGINE_TOOLS / "checkpoint_recovery.py"
    template = TEMPLATE_TOOLS / "checkpoint_recovery.py"

    assert runtime.read_bytes() == template.read_bytes()


# --- B5: machine-endorsed capacity checkpoint (ENGDEF-CAPACITY-YIELD) -------
#
# cache/117 ended failed/ABANDONED/NONTERMINAL_END_TURN after a capacity yield
# because turn_liveness enumerated no lawful terminal for capacity exhaustion.
# These tests drive a real capacity yield end-to-end; the negative controls
# prove they exercise the defect rather than asserting the presence of prose.

_YIELD_TEXT = "**Node Message:** 正在执行 FetchData。"


def _capacity_cache(tmp_path: Path) -> Path:
    cache_dir = _cache(tmp_path)
    index = json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))
    index["steps_remaining"] = ["step2", "step3"]
    _write_json(cache_dir / "_index.json", index)
    return cache_dir


def _index_of(cache_dir: Path) -> dict:
    return json.loads((cache_dir / "_index.json").read_text(encoding="utf-8"))


def test_capacity_checkpoint_persists_lawful_resumable_state(tmp_path):
    cache_dir = _capacity_cache(tmp_path)

    result = capacity_checkpoint(
        cache_dir,
        node="FetchData",
        steps_remaining=["step2", "step3"],
        reason="capacity_yield",
        now=NOW,
    )

    assert result["action"] == "pause"
    assert result["reason"] == "capacity_checkpoint_persisted"

    point = _index_of(cache_dir)["capacity_checkpoint"]
    assert point["status"] == "CAPACITY_YIELD"
    assert point["provenance_owner"] == "checkpoint_recovery"
    assert point["resumable"] is True
    assert point["router_exempt"] is True
    assert point["checkpoint_id"].startswith("capacity_")
    # current_node and steps_remaining are preserved in the SAME cache.
    assert point["node"] == "FetchData"
    assert point["steps_remaining"] == ["step2", "step3"]
    assert _index_of(cache_dir)["current_node"] == "FetchData"


def test_capacity_yield_is_not_nonterminal_end_turn(tmp_path):
    cache_dir = _capacity_cache(tmp_path)
    capacity_checkpoint(cache_dir, node="FetchData", now=NOW)

    observed = observe_persisted_response(cache_dir, _YIELD_TEXT)
    router = observed["router_execution"]

    assert router["status"] == "PASS"
    assert router["code"] == "CAPACITY_CHECKPOINT_YIELD"


def test_capacity_yield_without_checkpoint_still_fails(tmp_path):
    """Negative control: without the machine endorsement the defect remains."""
    cache_dir = _capacity_cache(tmp_path)

    observed = observe_persisted_response(cache_dir, _YIELD_TEXT)
    router = observed["router_execution"]

    assert router["status"] == "FAIL"
    assert router["code"] == "NONTERMINAL_END_TURN"


def test_capacity_yield_survives_host_reconciliation(tmp_path):
    cache_dir = _capacity_cache(tmp_path)
    capacity_checkpoint(cache_dir, node="FetchData", now=NOW)
    observe_persisted_response(cache_dir, _YIELD_TEXT)

    finalize_execution_context(cache_dir, response_persisted=True)

    index = _index_of(cache_dir)
    assert index["status"] == "in_progress"
    assert index.get("pipeline_state") != "ABANDONED"
    assert index.get("failure_code") is None
    assert index.get("terminal_reason") is None
    assert index.get("execution_complete") is not True


def test_capacity_yield_without_checkpoint_is_abandoned(tmp_path):
    """Negative control for the host lifecycle half of the cascade."""
    cache_dir = _capacity_cache(tmp_path)
    observe_persisted_response(cache_dir, _YIELD_TEXT)

    finalize_execution_context(cache_dir, response_persisted=True)

    index = _index_of(cache_dir)
    assert index["status"] == "failed"
    assert index["pipeline_state"] == "ABANDONED"
    assert index["failure_code"] == "NONTERMINAL_END_TURN"


def test_capacity_yield_resumes_in_place_without_router_replay(tmp_path):
    cache_dir = _capacity_cache(tmp_path)
    capacity_checkpoint(cache_dir, node="FetchData", now=NOW)
    observe_persisted_response(cache_dir, _YIELD_TEXT)
    finalize_execution_context(cache_dir, response_persisted=True)

    planned = _plan(cache_dir)

    assert planned["action"] == "resume"
    # The run re-enters the SAME node in the SAME cache, Router-exempt, and
    # the already-completed node is still PASS (never replayed).
    index = _index_of(cache_dir)
    assert index["current_node"] == "FetchData"
    assert index["capacity_checkpoint"]["node"] == "FetchData"
    assert index["capacity_checkpoint"]["router_exempt"] is True
    assert index["nodes_status"]["ParseSymbol"]["status"] == "PASS"


def test_capacity_checkpoint_never_overrides_a_pending_human_gate(tmp_path):
    cache_dir = _cache(tmp_path, status="waiting_user", pipeline_state="WAITING_USER")
    index = _index_of(cache_dir)
    index["human_doubt_gate"] = {
        "state": "WAITING_USER",
        "execution_frozen": True,
        "provenance_owner": "human_intent_gate",
        "requires_human_answer": True,
    }
    _write_json(cache_dir / "_index.json", index)

    result = capacity_checkpoint(cache_dir, node="FetchData", now=NOW)

    assert result["action"] == "stop"
    assert result["reason"] == "hsaw_human_intent_unresolved"
    assert "capacity_checkpoint" not in _index_of(cache_dir)


def test_capacity_checkpoint_refuses_terminal_runs(tmp_path):
    cache_dir = _cache(tmp_path, status="completed", pipeline_state="COMPLETED")

    result = capacity_checkpoint(cache_dir, node="FetchData", now=NOW)

    assert result == {
        "action": "stop",
        "reason": "engine_run_already_completed",
    }


def test_runtime_and_template_delivery_observers_are_identical():
    runtime = ENGINE_TOOLS / "public_delivery_observer.py"
    template = TEMPLATE_TOOLS / "public_delivery_observer.py"

    assert runtime.read_bytes() == template.read_bytes()
