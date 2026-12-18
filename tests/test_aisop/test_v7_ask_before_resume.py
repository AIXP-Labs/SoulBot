"""alpha.105 (04 series doc 259; interface_spec §2.2, §2.4, §2.11): the host half of "after an interruption the switch decides", against the
real engine.

- engine_hooks.build_engine_recovery_callback passes the switch (prepare_cache.resume_interrupted_enabled) to handle_runner_recovery and maps
  the new decisions: ask (mode false: a question was opened), wait (mode true: the wait is on, the waiter is woken), hold (a failed probe);
  an alpha.104 engine without the resume_mode parameter is called as before.
- engine_hooks.build_engine_question_callback answers a supply / restart question, or a message during an authorized wait, WITHOUT a model
  call (the model may be exactly what is unavailable); a plain restart continue is left to the model path (dry).
- agent.py (a SoulRun entry, docs/05SoulRun 80 C2) treats a host probe as a machine turn; the supply-wait blocks, the question sentences
  per source and the text-only assertion are SoulRun's and tested there.
The engine-backed cases skip without lib.supply_flow (SOULBOT_ENGINE_TEST_DIR, doc 256 §8.3 skip policy). The file is named test_v7_* because
tests/conftest.py ignores every test_aisop/test_execute_engine_*.py except the host contract while the live engine is v7.
"""
from __future__ import annotations

import json
import sys
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from soulbot import engine_hooks
from soulbot.agents.recovery import RecoveryRequest
from tests import thin_entry
from tests.test_aisop.test_execute_engine_v7_host_contract import (  # noqa: F401 - fixture re-export
    _drive_running, _index, _payload, _sha, agent_dir as agent_dir, engine as engine)

ROOT = Path(__file__).resolve().parents[2]
RESUME = "SOULBOT_RESUME_INTERRUPTED_RUNS"
# The wait and authorization cases require a reset still in the future.
RESET_TEXT = "resets in 10m"
SESSION_LIMIT = {"supply_interruption": True, "supply_kind": "session_limit", "supply_text": f"session limit; {RESET_TEXT}",
                 "supply_reset_text": RESET_TEXT}
NO_RESET = {"supply_interruption": True, "supply_kind": "rate_limit", "supply_text": "rate limit; 429", "supply_reset_text": None}


@pytest.fixture(scope="module")
def supply_engine(engine):
    """the alpha.105 engine modules; the engine fixture put the engine's python_tools on sys.path first"""
    pytest.importorskip("lib.supply_flow")
    from lib import stop_flow, stop_state, supply_flow
    return SimpleNamespace(prepare=engine.prepare, core=engine.core, checkpoint=engine.checkpoint, stop_flow=stop_flow, stop_state=stop_state, supply_flow=supply_flow)


class _WaiterDouble:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def schedule(self, app_name, cache_dir, *, probe_now: bool = False) -> None:
        self.calls.append({"app_name": app_name, "cache_dir": Path(cache_dir), "probe_now": probe_now})


@pytest.fixture
def waiter():
    double = _WaiterDouble()
    engine_hooks.set_supply_waiter(double)
    yield double
    engine_hooks.set_supply_waiter(None)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _running(supply_engine, eng: Path, session: str = "s1") -> Path:
    ctx = supply_engine.prepare.prepare_execution_context("请做 mini", engine_aiap_dir=eng, session_id=session, origin_channel="web", user_id="u1")
    cache_dir = Path(ctx["cache_dir"])
    assert _drive_running(supply_engine.core, cache_dir)["node"]["name"] == "Ask"
    return cache_dir


def _plan(session: str, details: dict, *, turn_type: str | None = None, phase: str = "plan", invocation_id: str = "inv") -> RecoveryRequest:
    details = dict(details)
    if turn_type:
        details["host_turn"] = {"type": turn_type, "invocation_id": invocation_id}
    return RecoveryRequest(phase=phase, session_id=session, invocation_id=invocation_id, error_code="ACP_PROMPT_INTERRUPTED", error_details=details)


def _exhaust(callback, session: str, details: dict) -> list:
    return [callback(_plan(session, details)) for _ in range(4)]


def _lifecycle(cache_dir: Path) -> dict:
    return json.loads((cache_dir / "_host_lifecycle.json").read_text(encoding="utf-8"))


def _ctx_ns(text: str, invocation_id: str = "inv-2", session: str = "s1", context: dict | None = None,
            *, human_turn: bool = True) -> SimpleNamespace:
    """A callback facade after the Runner has classified the input."""
    event = SimpleNamespace(author="user", synthetic=False, internal=False, invocation_id=invocation_id, content=SimpleNamespace(parts=[SimpleNamespace(text=text)]))
    return SimpleNamespace(session=SimpleNamespace(id=session, user_id="u1", events=[event]), invocation_id=invocation_id,
                           human_turn=human_turn,
                           run_config=SimpleNamespace(context=context if context is not None else {"channel": "web", "user_id": "u1"}),
                           agent=SimpleNamespace(model="claude-acp/claude-opus-5"))


def _text(content) -> str:
    return "".join(part.text for part in content.parts if part.text)


# --- §2.2 the recovery callback --------------------------------------------------------------------------------------------------------


def test_recovery_callback_asks_in_mode_false(supply_engine, agent_dir, monkeypatch, waiter):
    monkeypatch.setenv(RESUME, "false")
    eng = agent_dir / "soulrun_aiap"
    cache_dir = _running(supply_engine, eng)
    callback = engine_hooks.build_engine_recovery_callback(eng, "demo")
    decisions = _exhaust(callback, "s1", SESSION_LIMIT)
    assert [d.action for d in decisions[:3]] == ["resume"] * 3 and [d.delay_seconds for d in decisions[:3]] == [10.0, 30.0, 60.0]
    ask = decisions[3]
    assert ask.action == "ask" and ask.reason == "SUPPLY_INTERRUPTED" and ask.attempt == 4 and ask.failure_point_id == "Ask"
    assert ask.question_id == "supply-1" and ask.public_text == supply_engine.core._ref(supply_engine.core.RunStore(cache_dir), 'menu.supply-1.txt') and ask.next_probe_seconds is None
    assert ask.supply["state"] == "ASKED" and ask.supply["resume_mode"] is False and ask.supply["question_id"] == "supply-1" and ask.supply["authorized_by"] is None
    assert _index(cache_dir)["run_state"] == "RUNNING" and _index(cache_dir)["run_termination"]["kind"] is None
    assert _lifecycle(cache_dir)["stop"]["requested_by"] == "supply" and (cache_dir / "_public" / "menu.supply-1.txt").is_file()
    assert waiter.calls == []   # a question wakes nobody
    delivered = callback(RecoveryRequest(phase="delivered", session_id="s1", invocation_id="inv", error_code="ACP_PROMPT_INTERRUPTED",
                                         error_details={**SESSION_LIMIT, "question_id": "supply-1"}))
    assert delivered.action == "completed" and delivered.reason == "question_delivered:DELIVERED" and delivered.question_id == "supply-1"
    assert _lifecycle(cache_dir)["stop"]["gate"]["delivered_at"]
    held = callback(_plan("s1", SESSION_LIMIT))
    assert held.action == "stop" and held.reason == "run_question_open"


def test_recovery_callback_waits_in_mode_true_and_wakes_the_waiter(supply_engine, agent_dir, monkeypatch, waiter):
    monkeypatch.setenv(RESUME, "true")
    eng = agent_dir / "soulrun_aiap"
    cache_dir = _running(supply_engine, eng)
    callback = engine_hooks.build_engine_recovery_callback(eng, "demo")
    wait = _exhaust(callback, "s1", SESSION_LIMIT)[3]
    assert wait.action == "wait" and wait.reason == "SUPPLY_WAITING" and wait.question_id is None and wait.attempt == 4
    assert wait.public_text.startswith("模型供给中断") and "SOULBOT_RESUME_INTERRUPTED_RUNS=true" in wait.public_text
    reset_at = datetime.fromisoformat(wait.supply["reset_at"])
    authorized_at = datetime.fromisoformat(wait.supply["authorized_at"])
    next_at = datetime.fromisoformat(wait.supply["probe"]["next_at"])
    assert authorized_at < reset_at and next_at == reset_at + timedelta(seconds=30)
    expected = (next_at - authorized_at).total_seconds()
    assert isinstance(wait.next_probe_seconds, float) and wait.next_probe_seconds == pytest.approx(expected, abs=0.001)
    assert wait.supply["state"] == "AUTHORIZED" and wait.supply["authorized_by"] == "switch" and wait.supply["resume_mode"] is True
    assert waiter.calls == [{"app_name": "demo", "cache_dir": cache_dir, "probe_now": False}]
    assert _index(cache_dir)["run_state"] == "RUNNING" and _lifecycle(cache_dir).get("stop") is None and not (cache_dir / "_public" / "menu.supply-1.txt").exists()
    # a failed probe: hold, the waiter is told again
    hold = callback(_plan("s1", SESSION_LIMIT, turn_type="supply_probe", invocation_id="inv-p1"))
    assert hold.action == "hold" and hold.reason == "SUPPLY_WAITING" and hold.attempt == 4 and hold.public_text == ""
    assert isinstance(hold.next_probe_seconds, float) and hold.next_probe_seconds > 0 and hold.supply["probe"]["attempts"] == 1
    assert len(waiter.calls) == 2 and waiter.calls[1]["cache_dir"] == cache_dir and waiter.calls[1]["app_name"] == "demo"
    # the switch's record survives a change of the switch until a restart suspends it: a later hold reads the record, not the mode
    monkeypatch.setenv(RESUME, "false")
    again = callback(_plan("s1", SESSION_LIMIT, turn_type="supply_probe", invocation_id="inv-p2"))
    assert again.action == "hold" and again.supply["authorized_by"] == "switch" and _lifecycle(cache_dir)["supply"]["probe"]["attempts"] == 2


def test_an_alpha104_engine_without_the_mode_parameter_is_called_as_before(supply_engine, agent_dir, monkeypatch):
    stub = types.ModuleType("checkpoint_recovery")
    calls: list[tuple] = []
    answers = [{"action": "stop", "reason": "stub_stop"}, {"action": "bogus", "reason": "x"}, {"action": "resume", "reason": "r", "recovery_token": "t", "attempt": 1, "delay_seconds": 10}]

    def handle_runner_recovery(root, request):   # no resume_mode parameter (alpha.104)
        calls.append((Path(root), request))
        return answers[len(calls) - 1]

    stub.handle_runner_recovery = handle_runner_recovery
    stub.find_cache_dir = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, "checkpoint_recovery", stub)
    eng = agent_dir / "soulrun_aiap"
    callback = engine_hooks.build_engine_recovery_callback(eng, "demo")
    request = RecoveryRequest(phase="plan", session_id="s1", invocation_id="inv", error_code="ACP_CRASH")
    first = callback(request)
    assert first.action == "stop" and first.reason == "stub_stop" and first.question_id is None and first.public_text == ""
    assert first.next_probe_seconds is None and first.supply is None and calls[0] == (eng.resolve(), request)
    assert callback(request).action == "stop"   # an unknown action is a stop, as before
    third = callback(request)
    assert third.action == "resume" and third.recovery_token == "t" and third.delay_seconds == 10.0 and len(calls) == 3


# --- §2.4 the question shortcut ------------------------------------------------------------------------------------------------------------


async def test_question_shortcut_answers_the_supply_question_without_a_model_call(supply_engine, agent_dir, monkeypatch, waiter):
    monkeypatch.setenv(RESUME, "false")
    eng = agent_dir / "soulrun_aiap"
    callback = engine_hooks.build_engine_recovery_callback(eng, "demo")
    shortcut = engine_hooks.build_engine_question_callback(eng, "demo")
    cache_dir = _running(supply_engine, eng)
    assert _exhaust(callback, "s1", SESSION_LIMIT)[3].action == "ask"
    assert supply_engine.stop_flow.mark_stop_menu_delivered(cache_dir, "s-1")["status"] == "DELIVERED"
    index_sha = _sha(cache_dir / "_index.json")
    content = await shortcut(_ctx_ns("1", "inv-2"))
    assert content is not None and content.role == "model" and _text(content).startswith("已授权继续") and "{" not in _text(content)
    life = _lifecycle(cache_dir)
    assert life["supply"]["state"] == "AUTHORIZED" and life["supply"]["authorized_by"] == "human:supply-1" and life["stop"] is None
    assert life["stops"][-1]["resolution"]["kind"] == "continue" and life["stops"][-1]["resolution"]["resume_when_supply_returns"] is True
    assert waiter.calls[-1] == {"app_name": "demo", "cache_dir": cache_dir, "probe_now": False}   # the fixture's reset time is in the future
    assert _index(cache_dir)["run_state"] == "RUNNING" and _index(cache_dir)["host"]["entry_mode"] == "supply_wait"
    # a message during the wait: a note, the waiter woken (re-reads next_at)
    noted = await shortcut(_ctx_ns("随便说一句", "inv-3"))
    assert _text(noted).startswith("供给仍未恢复") and [n["text"] for n in _lifecycle(cache_dir)["supply"]["pending_notes"]] == ["随便说一句"]
    assert waiter.calls[-1]["probe_now"] is False and len(waiter.calls) == 2
    # the same question answered "2": ended by the human
    ended_dir = _running(supply_engine, eng, "s2")
    assert _exhaust(callback, "s2", SESSION_LIMIT)[3].action == "ask"
    supply_engine.stop_flow.mark_stop_menu_delivered(ended_dir, "s-1")
    ended = await shortcut(_ctx_ns("2", "inv-2", session="s2"))
    assert _text(ended).startswith("这一场已结束") and _index(ended_dir)["run_state"] == "ABANDONED" and _lifecycle(ended_dir)["supplies"][-1]["state"] == "ENDED"
    # Returning Content does not prove delivery; the real Runner tests cover the saved-menu observation.
    shown_dir = _running(supply_engine, eng, "s3")
    assert _exhaust(callback, "s3", SESSION_LIMIT)[3].action == "ask"
    shown = await shortcut(_ctx_ns("乱写", "inv-2", session="s3"))
    assert "未识别的回复" in _text(shown) and "question_id: supply-1" in _text(shown)
    assert _lifecycle(shown_dir)["stop"]["gate"]["delivered_at"] is None
    assert [a["text"] for a in _lifecycle(shown_dir)["stop"]["gate"]["invalid_answers"]] == ["乱写"]
    supply_engine.stop_flow.mark_stop_menu_delivered(shown_dir, "s-1")
    reshown = await shortcut(_ctx_ns("1", "inv-3", session="s3"))
    assert _text(reshown).startswith("已授权继续")
    # a machine turn never takes the shortcut; an unknown session neither
    held = await shortcut(_ctx_ns("1", "inv-9", session="s3", human_turn=False,
                                context={"type": "scheduled", "channel": "web", "user_id": "u1"}))
    assert held is None
    assert await shortcut(_ctx_ns("1", "inv-9", session="nope")) is None
    assert "ENGINE_RECOVERY_INPUT_REQUIRED" in _text(await shortcut(
        _ctx_ns("[EXECUTE ENGINE RECOVERY]\ncache_dir: x\n", "inv-9", session="s3")))
    # no reset time on file: the first probe is due at once
    due_dir = _running(supply_engine, eng, "s4")
    assert _exhaust(callback, "s4", NO_RESET)[3].action == "ask"
    supply_engine.stop_flow.mark_stop_menu_delivered(due_dir, "s-1")
    assert _text(await shortcut(_ctx_ns("1", "inv-2", session="s4"))).startswith("已授权继续")
    assert waiter.calls[-1] == {"app_name": "demo", "cache_dir": due_dir, "probe_now": True}
    assert _sha(cache_dir / "_index.json") != index_sha or _index(cache_dir)["host"]["entry_mode"] == "supply_wait"


async def test_question_shortcut_on_a_restart_question(supply_engine, agent_dir, monkeypatch, waiter):
    monkeypatch.setenv(RESUME, "false")
    eng = agent_dir / "soulrun_aiap"
    prepare = supply_engine.prepare
    shortcut = engine_hooks.build_engine_question_callback(eng, "demo")
    # a plain restart continue is left to the model path (dry): the model is available after a plain restart
    cache_dir = _running(supply_engine, eng)
    prepare._write_lifecycle(cache_dir, created_at=_iso(datetime.now(timezone.utc) - timedelta(minutes=5)))
    opened = prepare.open_restart_question(cache_dir, instance_started_at=_iso(datetime.now(timezone.utc)), resume_mode=False)
    assert opened["status"] == "OPENED" and opened["question_id"] == "restart-1" and opened["supply_suspended"] is False
    assert supply_engine.stop_flow.mark_stop_menu_delivered(cache_dir, "s-1")["status"] == "DELIVERED"
    sha = _sha(cache_dir / "_host_lifecycle.json")
    assert await shortcut(_ctx_ns("1", "inv-2")) is None and _sha(cache_dir / "_host_lifecycle.json") == sha and waiter.calls == []
    ctx = prepare.prepare_execution_context("1", engine_aiap_dir=eng, session_id="s1", origin_channel="web", user_id="u1", host_turn_id="inv-2")
    assert ctx["cache_dir"] == str(cache_dir) and ctx["entry_mode"] == "stopped_continue" and ctx["continued_by"] == "human:restart-1"
    assert [a["code"] for a in _index(cache_dir)["anomalies_summary"] if a["code"] == "RESTART_WAIT"] == ["RESTART_WAIT"]
    # a restart question on a run with a suspended wait: the host re-authorizes without a model turn
    callback = engine_hooks.build_engine_recovery_callback(eng, "demo")
    waiting = _running(supply_engine, eng, "s2")
    assert _exhaust(callback, "s2", SESSION_LIMIT)[3].action == "ask"
    supply_engine.stop_flow.mark_stop_menu_delivered(waiting, "s-1")
    assert _text(await shortcut(_ctx_ns("1", "inv-2", session="s2"))).startswith("已授权继续")
    prepare._write_lifecycle(waiting, created_at=_iso(datetime.now(timezone.utc) - timedelta(minutes=5)))
    suspended = prepare.open_restart_question(waiting, instance_started_at=_iso(datetime.now(timezone.utc)), resume_mode=False)
    assert suspended["status"] == "OPENED" and suspended["supply_suspended"] is True and _lifecycle(waiting)["supply"]["probe"]["next_at"] is None
    assert suspended["question_id"] == "restart-2" and suspended["stop_id"] == "s-2"   # N = the stop number: supply-1 was s-1 (spec §1.5)
    supply_engine.stop_flow.mark_stop_menu_delivered(waiting, suspended["stop_id"])
    content = await shortcut(_ctx_ns("1", "inv-4", session="s2"))
    assert content is not None and _text(content).startswith("已再次授权")
    life = _lifecycle(waiting)
    assert life["supply"]["probe"]["next_at"] and life["supply"]["restart_question_id"] is None and life["supply"]["authorized_by"] == "human:restart-2"
    assert life["stop"] is None and waiter.calls[-1] == {"app_name": "demo", "cache_dir": waiting, "probe_now": False}
    assert [a["code"] for a in _index(waiting)["anomalies_summary"] if a["code"] in ("RESTART_WAIT", "SUPPLY_WAIT")] == []   # no re-entry


def _final_event(text: str, invocation_id: str) -> SimpleNamespace:
    """the agent's final reply of a turn as the after-agent callback sees it (test_v7_stop_is_pause._final_event, author demo)"""
    part = SimpleNamespace(text=text, thought=False, function_call=None, function_response=None)
    return SimpleNamespace(author="demo", partial=False, internal=False, synthetic=False, invocation_id=invocation_id, timestamp=time.time() + 1,
                           actions=None, content=SimpleNamespace(role="model", parts=[part]))


async def test_after_agent_callback_hands_a_wait_back_to_the_waiter(supply_engine, agent_dir, monkeypatch, waiter):
    """review finding (scenarios, major): Stop on the probe run, then 继续 with the supply back - the model turn re-enters through the alpha.104
    rules; when it delivers a final response without progress the record is still AUTHORIZED and nobody scheduled a probe (the waiter's loop
    returned on the human stop). The after-agent callback hands the wait back to the waiter (engine_hooks._reschedule_supply_wait)."""
    monkeypatch.setenv(RESUME, "false")
    eng = agent_dir / "soulrun_aiap"
    prepare, stop_flow, supply_flow = supply_engine.prepare, supply_engine.stop_flow, supply_engine.supply_flow
    callback = engine_hooks.build_engine_recovery_callback(eng, "demo")
    shortcut = engine_hooks.build_engine_question_callback(eng, "demo")
    after = engine_hooks.build_engine_after_agent_callback(eng, "demo")
    cache_dir = _running(supply_engine, eng)
    assert _exhaust(callback, "s1", SESSION_LIMIT)[3].action == "ask"
    stop_flow.mark_stop_menu_delivered(cache_dir, "s-1")
    assert _text(await shortcut(_ctx_ns("1", "inv-2"))).startswith("已授权继续") and len(waiter.calls) == 1
    # the waiter's probe re-entered (started_at set); the human pressed Stop on it (cancel_run -> mark_stop); the waiter booked the cancelled probe
    probe = prepare.prepare_execution_context(prepare.resume_prompt_for(cache_dir, eng, "SUPPLY_PROBE"), engine_aiap_dir=eng, session_id="s1", origin_channel="web",
                                              user_id="u1", human_turn=False, origin_type="supply_probe", host_turn_id="inv-p1")
    assert probe["entry_mode"] == "supply_resume" and _lifecycle(cache_dir)["supply"]["probe"]["started_at"]
    assert stop_flow.mark_stop(cache_dir, "run-p1")["action"] == "STOPPED"
    booked = supply_flow.note_probe_end(cache_dir, run_status="CANCELLED", error_code="RUN_CANCELLED", run_id="run-p1")
    assert booked["attempts"] == 1 and _lifecycle(cache_dir)["supply"]["probe"]["started_at"] is None
    # 继续: dry for the shortcut (a human stop), the model turn re-enters; its final response makes no progress
    assert await shortcut(_ctx_ns("继续", "inv-3")) is None
    ctx = prepare.prepare_execution_context("继续", engine_aiap_dir=eng, session_id="s1", origin_channel="web", user_id="u1", host_turn_id="inv-3")
    assert ctx["entry_mode"] == "stopped_continue" and _lifecycle(cache_dir)["stop"] is None
    after(SimpleNamespace(session=SimpleNamespace(id="s1", events=[_final_event("我先停在这里。", "inv-3")]), invocation_id="inv-3", state={}))
    life = _lifecycle(cache_dir)
    assert life["supply"]["state"] == "AUTHORIZED" and life["supply"]["probe"]["next_at"] and _index(cache_dir)["run_state"] == "RUNNING"
    assert waiter.calls[-1] == {"app_name": "demo", "cache_dir": cache_dir, "probe_now": False} and len(waiter.calls) == 2
    # every later final-response turn hands it back again (schedule is idempotent per cache); an open human stop or no record hands back nothing
    after(SimpleNamespace(session=SimpleNamespace(id="s1", events=[_final_event("再说一句。", "inv-4")]), invocation_id="inv-4", state={}))
    assert len(waiter.calls) == 3
    assert stop_flow.mark_stop(cache_dir, "run-h")["action"] == "STOPPED"
    after(SimpleNamespace(session=SimpleNamespace(id="s1", events=[_final_event("停。", "inv-5")]), invocation_id="inv-5", state={}))
    assert len(waiter.calls) == 3
    plain = _running(supply_engine, eng, "s2")
    after(SimpleNamespace(session=SimpleNamespace(id="s2", events=[_final_event("好的。", "inv-6")]), invocation_id="inv-6", state={}))
    assert len(waiter.calls) == 3 and _index(plain)["run_state"] == "RUNNING"


def test_a_scheduled_turn_during_the_wait_is_held(supply_engine, agent_dir, monkeypatch, waiter):
    monkeypatch.setenv(RESUME, "true")
    eng = agent_dir / "soulrun_aiap"
    cache_dir = _running(supply_engine, eng)
    callback = engine_hooks.build_engine_recovery_callback(eng, "demo")
    assert _exhaust(callback, "s1", SESSION_LIMIT)[3].action == "wait"
    ctx = supply_engine.prepare.prepare_execution_context("定时任务", engine_aiap_dir=eng, session_id="s1", origin_channel="web", user_id="u1",
                                                          human_turn=False, origin_type="scheduled", host_turn_id="inv-m1")
    assert ctx["cache_dir"] == str(cache_dir) and ctx["entry_mode"] == "supply_hold" and ctx["supply_hold"] is True
    assert ctx["hold_reason"] == "supply_wait_machine_message" and [n["text"] for n in _lifecycle(cache_dir)["supply"]["pending_notes"]] == ["定时任务"]
    assert _index(cache_dir)["run_state"] == "RUNNING" and _lifecycle(cache_dir)["supply"]["state"] == "AUTHORIZED"


# --- §2.11 agent.py --------------------------------------------------------------------------------------------------------------------
# docs/05SoulRun 80 C2: the agent template is a SoulRun entry, the same file as the example agent's. The blocks the older
# template rendered itself ([RUN SUPPLY WAIT - AUTHORIZED], the question sentences per source and the text-only assertion) are SoulRun's now, tested in SoulRun case by case against the
# samples recorded from that template (SoulRun tests/test_text.py, tests/soulbot_samples.json). What the entry still decides
# itself is tested here, with its soulrun call recorded (tests/thin_entry.py).


def test_agent_entries_match_their_own_backend_sources():
    from tests.agent_entry_contract import assert_backend_entry_copies
    assert_backend_entry_copies(ROOT)


def test_agent_treats_a_host_probe_as_a_machine_turn():
    agent = thin_entry.load("supply_agent_template")
    calls = thin_entry.recording(agent)
    for turn_type in ("supply_probe", "engine_recovery", "scheduled", "message"):
        agent._router_instruction(thin_entry.context("inv-12", {"type": turn_type, "channel": "web", "user_id": "u1"}))
        assert calls[-1]["human_turn"] is False and calls[-1]["origin_type"] == turn_type and calls[-1]["host_turn_id"] == "inv-12", turn_type
    agent._router_instruction(thin_entry.context("inv-13", human_turn=True))
    assert calls[-1]["human_turn"] is True and calls[-1]["origin_type"] is None
    agent._router_instruction(thin_entry.context("inv-14", {"channel": "telegram", "origin_channel": "telegram", "user_id": "u1"}, human_turn=True))
    assert calls[-1]["human_turn"] is True
