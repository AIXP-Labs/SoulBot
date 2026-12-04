"""alpha.105 (04 series doc 259; interface_spec §2.3): the Runner consumes the engine's ask / hold / wait decisions.

ask (mode false): the runner posts the menu reference as the agent's visible reply, asks the policy to stamp its delivery (phase
"delivered") and ends the host run INTERRUPTED with SUPPLY_INTERRUPTED; wait (mode true) and hold: the notice (when any) is posted and the
run ends with SUPPLY_WAITING - the runner never retries by itself, the host waiter does. Every plan request tells the engine which turn it
was (error_details.host_turn), a probe turn's prompt is not a user bubble (synthetic) and is not written to history, and
Runner.post_host_message appends an agent message without a model turn (the restart question, a host notice)."""

from __future__ import annotations

import pytest

from soulbot.agents import LlmAgent, RecoveryDecision, RecoveryRequest, RunConfig
from soulbot.bus.events import AGENT_RESPONSE
from soulbot.events.event import Content, Part
from soulbot.models.base_llm import BaseLlm
from soulbot.models.llm_request import LlmResponse
from soulbot.models.registry import ModelRegistry
from soulbot.runners import Runner
from soulbot.sessions import InMemorySessionService

REF = "⟦engine:1/menu.supply-1.txt⟧"
NOTICE = "模型供给中断（session limit; resets 2:50pm (America/New_York)），这一场停在 SaveRecord（第 7/10 步），已自动重试 3 次未成功，预计 14:50 恢复。按设置（SOULBOT_RESUME_INTERRUPTED_RUNS=true）自动等待。"
HOLD_NOTICE = "供给仍未恢复，预计 14:50 恢复；已授权，恢复后自动接回。"


class SupplyMockLlm(BaseLlm):
    _responses: list = []

    @classmethod
    def set_responses(cls, responses):
        cls._responses = list(responses)

    @classmethod
    def supported_models(cls):
        return [r"supply-mock-.*"]

    async def generate_content_async(self, llm_request, *, stream=False):
        if self._responses:
            yield self._responses.pop(0)
        else:
            yield LlmResponse(content=Content(role="model", parts=[Part(text="default")]))


class SupplyPolicy:
    """the engine's recovery policy after the quick retries: the first plan already answers the decision under test"""

    def __init__(self, decision: RecoveryDecision):
        self.decision = decision
        self.requests: list[RecoveryRequest] = []

    async def __call__(self, request: RecoveryRequest) -> RecoveryDecision:
        self.requests.append(request)
        if request.phase == "delivered":
            return RecoveryDecision(action="completed", reason="question_delivered:DELIVERED", question_id=request.error_details.get("question_id"))
        if request.phase == "plan" and request.error_code == "TURN_ENDED_MID_RUN":
            return RecoveryDecision(action="stop", reason="no_active_engine_run")
        return self.decision


class _FakeBus:
    def __init__(self):
        self.events = []

    async def publish(self, event):
        self.events.append(event)
        return 1


class _FakeHistory:
    def __init__(self):
        self.messages = []

    async def add_message(self, user_id, agent_name, session_id, role, text, **kwargs):
        self.messages.append({"user_id": user_id, "session_id": session_id, "role": role, "text": text})


@pytest.fixture(autouse=True)
def setup_supply_mock():
    ModelRegistry.reset()
    ModelRegistry.register(r"supply-mock-.*", SupplyMockLlm)
    yield
    ModelRegistry.reset()


@pytest.fixture
def captured_backoffs(monkeypatch):
    import asyncio

    delays = []

    async def _capture(delay):
        delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", _capture)
    return delays


def _agent(policy=None):
    return LlmAgent(name="supply_agent", model="supply-mock-model", instruction="test", recovery_callback=policy)


def _crash():
    return LlmResponse(error_code="ACP_PROMPT_INTERRUPTED", error_message="prompt interrupted",
                       error_details={"provider": "claude", "error_class": "prompt_rpc_error", "supply_interruption": True, "supply_kind": "session_limit",
                                      "supply_text": "session limit; resets 2:50pm (America/New_York)", "supply_reset_text": "resets 2:50pm (America/New_York)"})


async def _run(runner, message="hello", run_config=None):
    return [event async for event in runner.run(user_id="u1", session_id="s1", message=message, run_config=run_config)]


def _text(event) -> str:
    return " ".join(part.text for part in event.content.parts if part.text) if event.content else ""


def _ask_decision(**over):
    base = dict(action="ask", reason="SUPPLY_INTERRUPTED", failure_point_id="SaveRecord", attempt=4, question_id="supply-1", public_text=REF,
                supply={"state": "ASKED", "question_id": "supply-1", "authorized_by": None, "resume_mode": False})
    base.update(over)
    return RecoveryDecision(**base)


async def test_ask_posts_the_menu_reference_stamps_delivery_and_ends_interrupted(captured_backoffs):
    policy = SupplyPolicy(_ask_decision())
    SupplyMockLlm.set_responses([_crash()])
    service = InMemorySessionService()
    runner = Runner(agent=_agent(policy), app_name="app", session_service=service)
    events = await _run(runner)
    assert captured_backoffs == []   # the runner never retries by itself
    assert len(events) >= 2 and _text(events[-2]) == REF and events[-2].is_final_response() and not events[-2].internal and not events[-2].synthetic
    terminal = events[-1]
    assert terminal.error_code == "SUPPLY_INTERRUPTED" and terminal.error_message is None and terminal.content is None
    assert terminal.error_details["question_id"] == "supply-1" and terminal.error_details["recovery_reason"] == "SUPPLY_INTERRUPTED"
    assert terminal.error_details["recovery_attempt"] == 4 and terminal.error_details["failure_point_id"] == "SaveRecord"
    assert terminal.error_details["next_probe_seconds"] is None and terminal.error_details["supply"] == {"state": "ASKED", "question_id": "supply-1", "authorized_by": None, "resume_mode": False}
    assert terminal.error_details["supply_kind"] == "session_limit"   # the interruption's own details travel with the terminal event
    assert [r.phase for r in policy.requests] == ["plan", "delivered"]
    plan, delivered = policy.requests
    assert plan.error_details["host_turn"] == {"type": "user", "invocation_id": events[-1].invocation_id} and plan.error_details["supply_kind"] == "session_limit"
    assert delivered.error_details["question_id"] == "supply-1" and delivered.error_code == "ACP_PROMPT_INTERRUPTED" and delivered.invocation_id == events[-1].invocation_id
    session = await service.get_session("app", "u1", "s1")
    assert [e.error_code for e in session.events if e.error_code] == ["ACP_PROMPT_INTERRUPTED", "SUPPLY_INTERRUPTED"]
    assert session.events[-1].id == terminal.id and any(_text(e) == REF for e in session.events if e.author == "supply_agent")
    assert not [e for e in session.events if e.author == "user" and e.synthetic]   # a human turn: the user event is a bubble


async def test_hold_without_a_notice_only_ends_waiting(captured_backoffs):
    policy = SupplyPolicy(RecoveryDecision(action="hold", reason="SUPPLY_WAITING", failure_point_id="SaveRecord", attempt=4, question_id="supply-1",
                                           public_text="", next_probe_seconds=300.0, supply={"state": "AUTHORIZED"}))
    SupplyMockLlm.set_responses([_crash()])
    service = InMemorySessionService()
    runner = Runner(agent=_agent(policy), app_name="app", session_service=service)
    events = await _run(runner)
    assert len(events) == 1 and events[0].error_code == "SUPPLY_WAITING" and events[0].error_message is None and events[0].content is None
    assert events[0].error_details["next_probe_seconds"] == 300.0 and events[0].error_details["question_id"] == "supply-1"
    assert [r.phase for r in policy.requests] == ["plan"] and captured_backoffs == []
    session = await service.get_session("app", "u1", "s1")
    assert not [e for e in session.events if e.author == "supply_agent" and e.content]

async def test_rpc_failure_preserves_visible_parts_and_adds_only_machine_wait_marker(monkeypatch,captured_backoffs):
    from soulbot import engine_hooks
    from soulbot.runs.models import ENGINE_FUNCTIONAL_OUTCOME_STATE_KEY
    original=['original thought\n','original public text\n']
    async def stream(self,llm_request,*,stream=False):
        for n,text in enumerate(original):
            yield LlmResponse(content=Content(role='model',parts=[Part(text=text,thought=n==0)]),partial=True)
        yield _crash()
    monkeypatch.setattr(SupplyMockLlm,'generate_content_async',stream)
    observed=dict(functional_status='WAITING_USER',functional_error_code=None,cache_name='1',engine_version='7.0.0-alpha.148',
        trace_id='t',provenance_owner='execute_engine_recovery_checkpoint')
    monkeypatch.setattr(engine_hooks,'interrupted_engine_outcome',lambda *args:observed)
    policy=SupplyPolicy(RecoveryDecision(action='stop',reason='engine_waiting_user'))
    service=InMemorySessionService()
    runner=Runner(agent=_agent(policy),app_name='app',session_service=service)
    events=await _run(runner,run_config=RunConfig(streaming=True))
    visible=[p.text for e in events if e.content for p in e.content.parts if p.text]
    assert visible==original
    assert [e.error_code for e in events if e.error_code][-1]=='ACP_PROMPT_INTERRUPTED'
    assert events[-1].internal and events[-1].content is None
    assert events[-1].actions.state_delta[ENGINE_FUNCTIONAL_OUTCOME_STATE_KEY]==observed
    session=await service.get_session('app','u1','s1')
    # Partial events live in the Run Journal, not the finalized session history.
    assert session.events[-1].actions.state_delta[ENGINE_FUNCTIONAL_OUTCOME_STATE_KEY]==observed
    assert captured_backoffs==[]


async def test_hold_with_a_notice_posts_it_first(captured_backoffs):
    policy = SupplyPolicy(RecoveryDecision(action="hold", reason="SUPPLY_WAITING", failure_point_id="SaveRecord", attempt=4, question_id="supply-1",
                                           public_text=HOLD_NOTICE, next_probe_seconds=120.0))
    SupplyMockLlm.set_responses([_crash()])
    runner = Runner(agent=_agent(policy), app_name="app", session_service=InMemorySessionService())
    events = await _run(runner)
    assert [(_text(e), e.error_code) for e in events[-2:]] == [(HOLD_NOTICE, None), ("", "SUPPLY_WAITING")]
    assert [r.phase for r in policy.requests] == ["plan"]   # a hold has no menu to stamp


async def test_wait_posts_the_notice_and_ends_waiting_with_the_probe_time(captured_backoffs):
    policy = SupplyPolicy(RecoveryDecision(action="wait", reason="SUPPLY_WAITING", failure_point_id="SaveRecord", attempt=4, question_id=None,
                                           public_text=NOTICE, next_probe_seconds=120.0, supply={"state": "AUTHORIZED", "authorized_by": "switch", "resume_mode": True}))
    SupplyMockLlm.set_responses([_crash()])
    service = InMemorySessionService()
    runner = Runner(agent=_agent(policy), app_name="app", session_service=service)
    events = await _run(runner)
    assert _text(events[-2]) == NOTICE and events[-2].is_final_response()
    terminal = events[-1]
    assert terminal.error_code == "SUPPLY_WAITING" and terminal.error_message is None
    assert terminal.error_details["next_probe_seconds"] == 120.0 and terminal.error_details["question_id"] is None
    assert terminal.error_details["supply"] == {"state": "AUTHORIZED", "authorized_by": "switch", "resume_mode": True}
    assert [r.phase for r in policy.requests] == ["plan"] and captured_backoffs == []


async def test_a_probe_turn_is_not_a_bubble_and_names_itself_to_the_engine(captured_backoffs):
    policy = SupplyPolicy(RecoveryDecision(action="hold", reason="SUPPLY_WAITING", failure_point_id="SaveRecord", attempt=4, public_text="", next_probe_seconds=300.0))
    SupplyMockLlm.set_responses([_crash()])
    service = InMemorySessionService()
    history = _FakeHistory()
    runner = Runner(agent=_agent(policy), app_name="app", session_service=service, history_service=history)
    prompt = "[EXECUTE ENGINE RECOVERY]\nengine_dir: x\ncache_dir: y\ninterrupted_by: SUPPLY_PROBE (attempt 1/3)\n"
    events = await _run(runner, message=prompt, run_config=RunConfig(context={"channel": "web", "user_id": "u1", "type": "supply_probe"}))
    assert events[-1].error_code == "SUPPLY_WAITING"
    assert policy.requests[0].error_details["host_turn"]["type"] == "supply_probe"
    session = await service.get_session("app", "u1", "s1")
    user_events = [e for e in session.events if e.author == "user"]
    assert len(user_events) == 1 and user_events[0].synthetic is True and _text(user_events[0]) == prompt
    assert [m["role"] for m in history.messages] == []   # no history write for a probe turn
    # the same for the mode-true H3 re-entry; a human turn stays a bubble
    SupplyMockLlm.set_responses([_crash()])
    await _run(runner, message=prompt, run_config=RunConfig(context={"channel": "web", "user_id": "u1", "type": "engine_recovery"}))
    assert policy.requests[-1].error_details["host_turn"]["type"] == "engine_recovery"
    SupplyMockLlm.set_responses([_crash()])
    await _run(runner, message="继续")
    session = await service.get_session("app", "u1", "s1")
    assert [e.synthetic for e in session.events if e.author == "user"] == [True, True, False]
    assert [m for m in history.messages if m["role"] == "user"] == [{"user_id": "u1", "session_id": "s1", "role": "user", "text": "继续"}]
    assert policy.requests[-1].error_details["host_turn"]["type"] == "user"


async def test_a_mid_run_turn_end_names_the_turn_too(captured_backoffs):
    """review fix (spec §2.3 b2): the TURN_ENDED_MID_RUN plan carries error_details.host_turn like the interruption branch, so a fourth
    mid-run end inside a probe turn is booked by the engine as a machine turn (no still_down notice for a message nobody sent)"""
    policy = SupplyPolicy(RecoveryDecision(action="hold", reason="SUPPLY_WAITING", failure_point_id="SaveRecord", attempt=4, public_text="", next_probe_seconds=300.0))
    SupplyMockLlm.set_responses([LlmResponse(content=Content(role="model", parts=[Part(text="停在这里")]))])
    service = InMemorySessionService()
    runner = Runner(agent=_agent(policy), app_name="app", session_service=service)
    prompt = "[EXECUTE ENGINE RECOVERY]\nengine_dir: x\ncache_dir: y\ninterrupted_by: SUPPLY_PROBE (attempt 1/3)\n"
    events = await _run(runner, message=prompt, run_config=RunConfig(context={"channel": "web", "user_id": "u1", "type": "supply_probe"}))
    mid = [r for r in policy.requests if r.phase == "plan" and r.error_code == "TURN_ENDED_MID_RUN"]
    assert len(mid) == 1 and mid[0].error_details["host_turn"] == {"type": "supply_probe", "invocation_id": events[-1].invocation_id}
    assert mid[0].error_details["recovery_action"] == "engine_native_resume" and mid[0].error_details["fresh_provider_session"] is True
    SupplyMockLlm.set_responses([LlmResponse(content=Content(role="model", parts=[Part(text="好的")]))])
    await _run(runner, message="继续")
    assert policy.requests[-1].error_code == "TURN_ENDED_MID_RUN" and policy.requests[-1].error_details["host_turn"]["type"] == "user"


async def test_post_host_message_appends_an_agent_message_without_a_model_turn():
    service = InMemorySessionService()
    bus = _FakeBus()
    history = _FakeHistory()
    runner = Runner(agent=_agent(), app_name="app", session_service=service, bus=bus, history_service=history)
    assert await runner.post_host_message(user_id="u1", session_id="nope", text=REF, kind="engine") is None
    await service.create_session("app", "u1", agent_name="supply_agent", session_id="s1", title="t")
    event = await runner.post_host_message(user_id="u1", session_id="s1", text="⟦engine:1/menu.restart-1.txt⟧", kind="engine")
    assert event is not None and event.author == "supply_agent" and event.invocation_id.startswith("host-engine-") and event.is_final_response()
    assert _text(event) == "⟦engine:1/menu.restart-1.txt⟧" and not event.internal and not event.synthetic and event.error_code is None
    session = await service.get_session("app", "u1", "s1")
    assert [e.id for e in session.events] == [event.id]   # persisted, no user event
    assert len(bus.events) == 1 and bus.events[0].type == AGENT_RESPONSE
    data = bus.events[0].data
    assert data["trigger_type"] == "engine" and data["agent"] == "supply_agent" and data["session_id"] == "s1" and data["user_id"] == "u1" and data["app_name"] == "app"
    assert history.messages == [{"user_id": "u1", "session_id": "s1", "role": "assistant", "text": "⟦engine:1/menu.restart-1.txt⟧"}]
    notice = await runner.post_host_message(user_id="u1", session_id="s1", text="等待已超过 0 小时，不再自动探测。", kind="engine")
    assert notice.invocation_id != event.invocation_id and len(bus.events) == 2
