"""Execute Engine staging cleanup and cache-retention regressions."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
ENGINE = Path(
    os.environ.get(
        "SOULBOT_ENGINE_TEST_DIR",
        ROOT / "examples/simple/Soul_Agent/soulrun_aiap",
    )
).resolve()
TOOLS = ENGINE / "python_tools"
sys.path.insert(0, str(TOOLS))

import agent_write_node_cache as writer  # noqa: E402
import cache_tool_lib as cache_tools  # noqa: E402
import human_intent_gate as gate  # noqa: E402
import prepare_cache as prepare  # noqa: E402


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def guarded_prompt(body: str) -> str:
    return f"·····\n\n{body}\n\n·····\n"


def write_index(cache: Path, **updates: object) -> dict:
    value = {
        "engine_version": "6.19.1",
        "user_message": "执行缓存清理测试",
        "status": "in_progress",
        "pipeline_state": "RUNNING",
        "execution_complete": False,
        "started_at": "2026-08-12T00:00:00Z",
        "cache_schema_version": "1.0",
        "trace_id": f"trace-{cache.name}",
        "origin_channel": "web",
        "session_id": "session-cleanup",
        "current_node": "Start",
        "nodes_in_path": ["Start"],
        "dispatch_plan": {
            "Start": {
                "execute_mode": "inline",
                "expected_agent_id": "inline_planned",
            }
        },
        "nodes_status": {},
    }
    value.update(updates)
    write_json(cache / "_index.json", value)
    return value


def persist_plan(cache: Path) -> None:
    index_path = cache / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["nodes_status"]["Start"] = {
        "next_node_plan": {
            "node": "Start",
            "execute_mode": "inline",
            "expected_agent_id": "inline_planned",
            "planned_action": "Execute Start",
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
            "persisted_at": "2026-08-12T00:00:00+00:00",
            "provenance_owner": "agent_update_index",
            "dispatch_bound": True,
        },
    }
    write_json(index_path, index)


def node_payload() -> dict:
    return {
        "status": "PASS",
        "completed": True,
        "output": "result",
        "user_summary": "Start completed.",
        "tool_calls": 1,
        "steps_done": ["step1"],
        "steps_remaining": [],
    }


def choice_payload() -> dict:
    prompt = guarded_prompt(
        "🤖 请选择。\n1. 继续执行\n2. 取消任务\n也可以输入准确的具体要求。"
    )
    return {
        "question": "🤖 请选择。",
        "public_prompt": prompt,
        "options": [
            {
                "index": 1,
                "kind": "resume",
                "label": "继续执行",
                "intent": "resume",
                "aliases": ["继续"],
            },
            {
                "index": 2,
                "kind": "cancel",
                "label": "取消任务",
                "intent": "cancel",
                "aliases": ["取消"],
            },
        ],
        "allow_free_text": True,
        "numeric_reply_enabled": True,
        "recommendation": {
            "index": 1,
            "rationale": "继续既定任务。",
            "binding": False,
        },
        "reason_code": "NODE_RUNTIME_DOUBT",
        "pause_scope": "business_node",
    }


def critical_hard_fail() -> dict:
    return {
        "scope": "sovereignty_toolset",
        "severity": "critical",
        "classification_uncertain": False,
        "escalated_from": None,
        "impact_classes": ["sovereignty", "authorization"],
        "disposition": "HARD_FAIL",
        "title": "不可安全恢复的主权缺陷",
        "description": "固定夹具证明不存在安全恢复路径。",
        "evidence_refs": ["fixture://cleanup/hard-fail"],
        "discovered_at_occurrence": "Start",
        "affected_files": ["fixture.aisop.json"],
        "reversible": False,
        "touches_sovereignty_toolset": True,
        "affects_sovereignty_markers": True,
        "proposed_fix": "终止并保留证据。",
        "classification_rationale": "继续会扩大主权风险。",
    }


def test_c1_consumed_cleanup_is_exact_and_node_writer_preserves_other_staging(
    tmp_path: Path,
) -> None:
    (tmp_path / "main.aisop.json").write_text(
        json.dumps(
            [
                {"role": "system", "content": {"version": "6.19.1"}},
                {
                    "role": "user",
                    "content": {"functions": {"Start": {"step1": "one"}}},
                },
            ]
        ),
        encoding="utf-8",
    )
    write_index(tmp_path, target=str(tmp_path / "main.aisop.json"), aiap_name="demo")
    persist_plan(tmp_path)
    consumed = tmp_path / "_tmp_Start.json"
    other = tmp_path / "_tmp_Other.json"
    consumed.write_text("consumed", encoding="utf-8")
    other.write_text("other", encoding="utf-8")

    result = writer.write_node_cache(tmp_path, "demo", "Start", node_payload())

    assert result["status"] == "ok"
    assert not consumed.exists()
    assert other.exists()
    assert (tmp_path / "_index.json").is_file()
    assert result["staging_cleanup"]["removed_files"] == 1


def test_c5_terminal_cleanup_refuses_link_like_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "_index.json"
    alias = tmp_path / "_tmp_alias"
    target.write_text("authority", encoding="utf-8")
    alias.write_text("stand-in", encoding="utf-8")
    monkeypatch.setattr(
        cache_tools,
        "_is_link_like",
        lambda path: path.name == "_tmp_alias",
    )

    result = cache_tools.clean_staging(tmp_path)

    assert target.read_text(encoding="utf-8") == "authority"
    assert alias.exists()
    assert result["removed_files"] == 0
    assert any("LINK_OR_REPARSE" in item for item in result["failures"])


def test_c5_real_symlink_never_deletes_authority(tmp_path: Path) -> None:
    target = tmp_path / "_index.json"
    alias = tmp_path / "_tmp_alias"
    target.write_text("authority", encoding="utf-8")
    try:
        alias.symlink_to(target)
    except OSError as exc:
        pytest.skip(f"symlink unavailable: {exc}")

    result = cache_tools.clean_staging(tmp_path)

    assert target.read_text(encoding="utf-8") == "authority"
    assert alias.is_symlink()
    assert result["removed_files"] == 0
    assert result["failures"]


def test_c5_linked_cache_root_never_deletes_authority(tmp_path: Path) -> None:
    target = tmp_path / "real-cache"
    alias = tmp_path / "linked-cache"
    target.mkdir()
    staging = target / "_tmp_authority.json"
    staging.write_text("authority", encoding="utf-8")
    try:
        alias.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"directory symlink unavailable: {exc}")

    result = cache_tools.clean_staging(alias)

    assert staging.read_text(encoding="utf-8") == "authority"
    assert result["removed_files"] == 0
    assert result["removed_bytes"] == 0
    assert result["failures"] == [
        "linked-cache:CACHE_DIR_LINK_OR_REPARSE_REJECTED"
    ]


def test_c3_abandon_and_hard_fail_cleanup_after_terminal_commit(tmp_path: Path) -> None:
    abandoned = tmp_path / "1"
    failed = tmp_path / "2"
    abandoned.mkdir()
    failed.mkdir()
    write_index(abandoned)
    write_index(failed)
    (abandoned / "_tmp_plan.txt").write_text("x", encoding="utf-8")
    (failed / "_tmp_claim.json").write_text("y", encoding="utf-8")

    abandoned_result = gate.abandon_run(abandoned, "test_abandon")
    failed_result = gate.hard_fail_defect(failed, critical_hard_fail())

    assert abandoned_result["status"] == "ok"
    assert failed_result["status"] == "ok"
    assert not (abandoned / "_tmp_plan.txt").exists()
    assert not (failed / "_tmp_claim.json").exists()
    assert json.loads((abandoned / "_index.json").read_text(encoding="utf-8"))[
        "status"
    ] == "abandoned"
    assert json.loads((failed / "_index.json").read_text(encoding="utf-8"))[
        "status"
    ] == "failed"


def test_c3_same_cache_hsaw_cancel_cleans_staging(tmp_path: Path) -> None:
    cache = tmp_path / "1"
    cache.mkdir()
    write_index(cache)
    assert gate.pause_with_choice(cache, choice_payload())["status"] == "ok"
    index_path = cache / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["pending_human_choice"].update(
        delivery_status="OBSERVED",
        delivery_channel="web",
    )
    write_json(index_path, index)
    staging = cache / "_tmp_choice.txt"
    staging.write_text("choice", encoding="utf-8")

    result = gate.resume_waiting_execution(cache, "2", origin_channel="web")

    assert result["state"] == "CANCELLED"
    assert not staging.exists()
    assert json.loads(index_path.read_text(encoding="utf-8"))["status"] == "abandoned"


def test_c3_new_turn_hsaw_cancel_and_stale_abandon_cleanup(tmp_path: Path) -> None:
    root = tmp_path / ".execution_cache"
    prior = root / "1"
    current = root / "2"
    stale = root / "3"
    for path in (prior, current, stale):
        path.mkdir(parents=True)
    write_index(prior)
    assert gate.pause_with_choice(prior, choice_payload())["status"] == "ok"
    prior_index = json.loads((prior / "_index.json").read_text(encoding="utf-8"))
    prior_index["pending_human_choice"].update(
        delivery_status="OBSERVED",
        delivery_channel="web",
    )
    write_json(prior / "_index.json", prior_index)
    write_index(current, user_message="2")
    write_index(stale, session_id="stale-session")
    (current / "_tmp_reply.txt").write_text("reply", encoding="utf-8")
    (stale / "_tmp_stale.json").write_text("stale", encoding="utf-8")

    cancelled = gate.evaluate_turn_doubt(current)
    stale_state = prepare._abandon_cache_turn(
        root,
        {"turn_id": 3},
        "2026-08-12T01:00:00+00:00",
    )

    assert cancelled["state"] == "CANCELLED"
    assert stale_state == "abandoned"
    assert not (current / "_tmp_reply.txt").exists()
    assert not (stale / "_tmp_stale.json").exists()


def test_c6_cleanup_failure_is_reported_without_rolling_back_terminal_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "1"
    cache.mkdir()
    write_index(cache)
    staging = cache / "_tmp_locked.json"
    staging.write_text("locked", encoding="utf-8")
    original_unlink = Path.unlink

    def guarded_unlink(path: Path, *args, **kwargs):
        if path.name == staging.name:
            raise OSError("fixture lock")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", guarded_unlink)

    result = gate.abandon_run(cache, "test_cleanup_failure")
    persisted = json.loads((cache / "_index.json").read_text(encoding="utf-8"))

    assert result["status"] == "ok"
    assert persisted["status"] == "abandoned"
    assert staging.exists()
    assert result["staging_cleanup"]["failures"]


def make_cache(root: Path, name: str, value: object | None) -> Path:
    cache = root / name
    cache.mkdir(parents=True)
    if value is not None:
        if isinstance(value, dict):
            write_json(cache / "_index.json", value)
        else:
            (cache / "_index.json").write_text(str(value), encoding="utf-8")
    return cache


def test_c7_retention_deletes_only_empty_or_terminal_nonresumable_cache(
    tmp_path: Path,
) -> None:
    root = tmp_path / ".execution_cache"
    waiting = make_cache(
        root,
        "1",
        {
            "status": "waiting_user",
            "pipeline_state": "WAITING_USER",
            "human_doubt_gate": {"state": "WAITING_USER", "execution_frozen": True},
        },
    )
    active = make_cache(root, "2", {"status": "in_progress", "pipeline_state": "RUNNING"})
    completed = make_cache(root, "3", {"status": "completed", "pipeline_state": "COMPLETED"})
    failed = make_cache(root, "4", {"status": "failed", "pipeline_state": "FAILED"})
    resumable = make_cache(
        root,
        "5",
        {
            "status": "failed",
            "pipeline_state": "FAILED",
            "resume_ticket": {"status": "READY"},
        },
    )
    corrupt = make_cache(root, "6", "{broken")
    (corrupt / "evidence.json").write_text("{}", encoding="utf-8")
    empty = make_cache(root, "7", None)

    result = prepare.cleanup_cache(engine_aiap_dir=tmp_path, cache_num=2)

    assert waiting.exists() and active.exists() and resumable.exists() and corrupt.exists()
    assert not completed.exists() and not failed.exists() and not empty.exists()
    assert result["deleted_dirs"] == 3
    assert result["kept_dirs"] == 4
    assert result["protected_over_limit"] == 2
    assert result["retention_warnings"]


def set_old(path: Path) -> None:
    old = time.time() - 600
    os.utime(path, (old, old))


def test_c8_ttl_preserves_active_staging_and_cleans_terminal_staging(
    tmp_path: Path,
) -> None:
    root = tmp_path / ".execution_cache"
    active = make_cache(root, "1", {"status": "in_progress", "pipeline_state": "RUNNING"})
    terminal = make_cache(root, "2", {"status": "completed", "pipeline_state": "COMPLETED"})
    active_files = [active / "_tmp_active.txt", active / "_index.json.tmp"]
    terminal_files = [
        terminal / "_tmp_claim.json",
        terminal / "_tmp_plan.txt",
        terminal / "_index.json.tmp",
    ]
    for path in active_files + terminal_files:
        path.write_text("temporary", encoding="utf-8")
        set_old(path)

    result = prepare.cleanup_cache(engine_aiap_dir=tmp_path, cache_num=10)

    assert all(path.exists() for path in active_files)
    assert all(not path.exists() for path in terminal_files)
    assert result["tmp_deleted"] == 3


def _coherent_corpse_fields():
    return {
        "engine_file": "normal_engine.aisop.json",
        "aiap_name": "soulbot_stock_analyzer",
        "package_name": "soulbot_stock_analyzer",
        "loading_mode": "normal",
        "current_node": "ParseSymbol",
        "nodes_in_path": ["Start", "ParseSymbol", "FetchData"],
        "nodes_status": {"Start": {"status": "PASS"}},
        "last_completed_node": "Start",
    }


def _ctx_with_turn(root: Path, *, turn_id=1, status="in_progress", age_s=7 * 3600, session="s-d2"):
    from datetime import datetime, timedelta, timezone
    ts = (datetime.now(timezone.utc) - timedelta(seconds=age_s)).isoformat()
    write_json(root / "conversation_context.json", {
        "turns": [{"turn_id": turn_id, "status": status, "timestamp": ts,
                   "session_id": session, "user_message": "原始请求"}],
    })


def test_d2_sweep_converts_coherent_corpse_to_offer_gate(tmp_path: Path) -> None:
    root = tmp_path / ".execution_cache"
    corpse = root / "1"
    corpse.mkdir(parents=True)
    write_index(corpse, **_coherent_corpse_fields())
    _ctx_with_turn(root)

    prepare.cleanup_cache(engine_aiap_dir=tmp_path, cache_num=10)

    ctx = json.loads((root / "conversation_context.json").read_text(encoding="utf-8"))
    assert ctx["turns"][0]["status"] == "waiting_user"
    index = json.loads((corpse / "_index.json").read_text(encoding="utf-8"))
    assert index["status"] == "waiting_user"
    pend = index["pending_human_choice"]
    assert pend["pause_scope"] == "crash_reentry"
    assert pend["delivery_status"] == "PENDING"
    assert pend["crash_binding"]["entry_node"] == "ParseSymbol"


def test_d2_sweep_still_abandons_incoherent_corpse(tmp_path: Path) -> None:
    root = tmp_path / ".execution_cache"
    corpse = root / "1"
    corpse.mkdir(parents=True)
    write_index(corpse)  # no engine_file/loading_mode: not checkpoint-shaped
    _ctx_with_turn(root)

    prepare.cleanup_cache(engine_aiap_dir=tmp_path, cache_num=10)

    ctx = json.loads((root / "conversation_context.json").read_text(encoding="utf-8"))
    assert ctx["turns"][0]["status"] == "abandoned"
    index = json.loads((corpse / "_index.json").read_text(encoding="utf-8"))
    assert index["status"] == "abandoned"


def test_d2_expired_machine_gate_abandons_but_human_gate_survives(tmp_path: Path) -> None:
    root = tmp_path / ".execution_cache"
    machine = root / "1"
    machine.mkdir(parents=True)
    write_index(machine, **_coherent_corpse_fields())
    assert gate.pause_crash_reentry(machine)["status"] == "ok"
    index = json.loads((machine / "_index.json").read_text(encoding="utf-8"))
    index["pending_human_choice"]["crash_binding"]["expires_at"] = "2026-08-01T00:00:00+00:00"
    write_json(machine / "_index.json", index)

    human = root / "2"
    human.mkdir(parents=True)
    write_index(human)
    assert gate.pause_with_choice(human, choice_payload())["status"] == "ok"

    from datetime import datetime, timedelta, timezone
    old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    write_json(root / "conversation_context.json", {"turns": [
        {"turn_id": 1, "status": "waiting_user", "timestamp": old, "session_id": "m"},
        {"turn_id": 2, "status": "waiting_user", "timestamp": old, "session_id": "h"},
    ]})

    prepare.cleanup_cache(engine_aiap_dir=tmp_path, cache_num=10)

    ctx = json.loads((root / "conversation_context.json").read_text(encoding="utf-8"))
    assert ctx["turns"][0]["status"] == "abandoned"
    assert ctx["turns"][0]["terminal_reason"] == "crash_reentry_offer_expired"
    assert ctx["turns"][1]["status"] == "waiting_user"
    machine_index = json.loads((machine / "_index.json").read_text(encoding="utf-8"))
    assert machine_index["status"] == "abandoned"
    assert machine_index["pending_human_choice"]["status"] == "CANCELLED"
    human_index = json.loads((human / "_index.json").read_text(encoding="utf-8"))
    assert human_index["pending_human_choice"]["status"] == "WAITING_USER"


def test_d1_filelock_breaks_stale_lock(tmp_path: Path) -> None:
    import os as _os
    from cache_tool_lib import _FileLock
    index_path = tmp_path / "_index.json"
    index_path.write_text("{}", encoding="utf-8")
    lock = tmp_path / "_index.json.lock"
    lock.write_text("dead", encoding="utf-8")
    old = __import__("time").time() - 60
    _os.utime(lock, (old, old))
    with _FileLock(index_path, timeout=2.0):
        pass  # stale lock (60s) must be broken instead of raising


def test_d2_same_session_reuse_offers_instead_of_silent_arm(tmp_path: Path) -> None:
    root = tmp_path / ".execution_cache"
    corpse = root / "1"
    corpse.mkdir(parents=True)
    write_index(corpse, **_coherent_corpse_fields())
    _ctx_with_turn(root, age_s=600, session="s-d2")  # fresh corpse, <6h

    context = prepare.prepare_execution_context(
        "帮我看看别的股票",
        engine_aiap_dir=tmp_path,
        session_id="s-d2",
        origin_channel="web",
    )

    assert context["entry_mode"] == "waiting_user"
    assert context["router_entry_required"] is False
    assert context["resume_ticket_id"] is None
    index = json.loads((corpse / "_index.json").read_text(encoding="utf-8"))
    assert index["pending_human_choice"]["pause_scope"] == "crash_reentry"
    assert "checkpoint_resume_ticket" not in index
    ctx = json.loads((root / "conversation_context.json").read_text(encoding="utf-8"))
    assert ctx["turns"][0]["status"] == "waiting_user"
    assert ctx["turns"][0]["last_resume_message"] == "帮我看看别的股票"


def test_d2_capacity_yield_keeps_silent_arm(tmp_path: Path) -> None:
    root = tmp_path / ".execution_cache"
    corpse = root / "1"
    corpse.mkdir(parents=True)
    write_index(
        corpse,
        **_coherent_corpse_fields(),
        capacity_checkpoint={"status": "CAPACITY_YIELD", "resumable": True, "node": "ParseSymbol"},
    )
    _ctx_with_turn(root, age_s=600, session="s-cap")

    context = prepare.prepare_execution_context(
        "继续",
        engine_aiap_dir=tmp_path,
        session_id="s-cap",
        origin_channel="web",
    )

    assert context["entry_mode"] == "resume"
    assert context["resume_kind"] == "checkpoint_recovery"
    index = json.loads((corpse / "_index.json").read_text(encoding="utf-8"))
    assert index["checkpoint_resume_ticket"]["status"] == "READY"
