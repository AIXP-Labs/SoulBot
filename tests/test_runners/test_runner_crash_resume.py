"""Runner integration tests for Agent-owned checkpoint recovery."""

import asyncio

import pytest

from soulbot.agents import (
    LlmAgent,
    RecoveryDecision,
    RecoveryRequest,
    RunConfig,
)
from soulbot.events.event import Content, Part
from soulbot.models.base_llm import BaseLlm
from soulbot.models.llm_request import LlmResponse
from soulbot.models.registry import ModelRegistry
from soulbot.runners import Runner
from soulbot.sessions import InMemorySessionService


_PROMPT = (
    "Execution was interrupted.\n"
    "Interruption reason: subprocess_crash; error code: ACP_CRASH.\n"
    "Recovery attempt: {attempt}/3.\n"
    "Physically read the Execute Engine and strictly follow its native resume flow."
)


class CrashMockLlm(BaseLlm):
    _responses: list = []

    @classmethod
    def set_responses(cls, responses):
        cls._responses = list(responses)

    @classmethod
    def supported_models(cls):
        return [r"crash-mock-.*"]

    async def generate_content_async(self, llm_request, *, stream=False):
        if self._responses:
            yield self._responses.pop(0)
        else:
            yield LlmResponse(content=Content(role="model", parts=[Part(text="default")]))


class RecoveryPolicy:
    """Deterministic stand-in for the Engine-owned persistent policy."""

    def __init__(self, mid_run_resumes: int = 0):
        self.attempts_started = 0
        self.requests: list[RecoveryRequest] = []
        # doc 18 H1: how many turn-end probes (TURN_ENDED_MID_RUN) the Engine stand-in answers with
        # resume; the real Engine answers stop unless the run is still RUNNING with no gate.
        self.mid_run_resumes = mid_run_resumes

    async def __call__(self, request: RecoveryRequest) -> RecoveryDecision:
        self.requests.append(request)
        if request.phase == "plan" and request.error_code == "TURN_ENDED_MID_RUN":
            if self.mid_run_resumes <= 0:
                return RecoveryDecision(action="stop", reason="no_active_engine_run")
            self.mid_run_resumes -= 1
        if request.phase == "plan":
            if self.attempts_started >= 3:
                return RecoveryDecision(
                    action="stop",
                    reason="recovery_attempts_exhausted",
                    failure_point_id="point-1",
                    attempt=self.attempts_started,
                )
            attempt = self.attempts_started + 1
            return RecoveryDecision(
                action="resume",
                reason="recovery_scheduled",
                failure_point_id="point-1",
                recovery_token=f"token-{attempt}",
                attempt=attempt,
                delay_seconds=(10, 30, 60)[attempt - 1],
            )
        if request.phase == "cancel":
            return RecoveryDecision(
                action="stop",
                reason="recovery_cancelled",
                failure_point_id="point-1",
                attempt=self.attempts_started,
            )
        if request.phase == "complete":
            return RecoveryDecision(
                action="completed",
                reason="recovery_resolved",
                failure_point_id="point-1",
                attempt=self.attempts_started,
            )
        self.attempts_started += 1
        return RecoveryDecision(
            action="resume",
            reason="recovery_started",
            failure_point_id="point-1",
            recovery_token=request.recovery_token,
            attempt=self.attempts_started,
            prompt=_PROMPT.format(attempt=self.attempts_started),
        )


@pytest.fixture(autouse=True)
def setup_crash_mock():
    ModelRegistry.reset()
    ModelRegistry.register(r"crash-mock-.*", CrashMockLlm)
    yield
    ModelRegistry.reset()


@pytest.fixture
def captured_backoffs(monkeypatch):
    delays = []

    async def _capture(delay):
        delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", _capture)
    return delays


def _agent(policy=None):
    return LlmAgent(
        name="crash_agent",
        model="crash-mock-model",
        instruction="test",
        recovery_callback=policy,
    )


def _crash(*, zero_progress=False):
    return LlmResponse(
        error_code="ACP_CRASH",
        error_message="V8 OOM exit 3221226505",
        crash_zero_progress=zero_progress,
    )


def _text(text):
    return LlmResponse(content=Content(role="model", parts=[Part(text=text)]))


async def _run(runner, message="hello", run_config=None):
    return [
        event
        async for event in runner.run(
            user_id="u1",
            session_id="s1",
            message=message,
            run_config=run_config,
        )
    ]


def _texts(events):
    return [
        " ".join(part.text for part in event.content.parts if part.text)
        for event in events
        if event.content
    ]


async def _session(service):
    return await service.get_session("app", "u1", "s1")


async def test_auto_resume_uses_agent_prompt_in_same_invocation(captured_backoffs):
    policy = RecoveryPolicy()
    CrashMockLlm.set_responses([_crash(), _text("recovered")])
    service = InMemorySessionService()
    runner = Runner(agent=_agent(policy), app_name="app", session_service=service)

    events = await _run(runner)
    session = await _session(service)

    assert "recovered" in _texts(events)
    assert all(event.error_code != "ACP_CRASH" for event in events)
    assert captured_backoffs == [10]
    synthetic = [event for event in session.events if event.synthetic]
    assert len(synthetic) == 1
    assert synthetic[0].content.parts[0].text == _PROMPT.format(attempt=1)
    assert len({event.invocation_id for event in session.events if event.invocation_id}) == 1
    assert [request.phase for request in policy.requests] == [
        "plan",
        "start",
        "complete",
        "plan",   # doc 18 H1: the clean end of the recovered run is probed (TURN_ENDED_MID_RUN -> stop)
    ]
    assert policy.requests[-1].error_code == "TURN_ENDED_MID_RUN"
    assert policy.requests[0].error_details['provider_error_message'] == policy.requests[0].error_message
    assert [event.recovery.state for event in events if event.recovery] == [
        "scheduled",
        "running",
    ]
    assert all(event.internal for event in events if event.recovery)


async def test_recovered_run_error_is_not_resolved_as_success(captured_backoffs):
    policy = RecoveryPolicy()
    CrashMockLlm.set_responses(
        [
            _crash(),
            LlmResponse(error_code="ACP_ERROR", error_message="terminal failure"),
        ]
    )
    service = InMemorySessionService()
    runner = Runner(agent=_agent(policy), app_name="app", session_service=service)

    events = await _run(runner)

    assert events[-1].error_code == "ACP_ERROR"
    assert [request.phase for request in policy.requests] == [
        "plan",
        "start",
        "cancel",
    ]
    assert policy.requests[-1].cancel_reason == "recovery_run_failed"


async def test_persistent_point_exhausts_after_three_recoveries(captured_backoffs):
    policy = RecoveryPolicy()
    CrashMockLlm.set_responses([_crash()] * 5)
    service = InMemorySessionService()
    runner = Runner(agent=_agent(policy), app_name="app", session_service=service)

    events = await _run(runner, run_config=RunConfig(max_llm_calls=10))
    session = await _session(service)

    assert captured_backoffs == [10, 30, 60]
    assert events[-1].error_code == "ACP_RECOVERY_EXHAUSTED"
    assert events[-1].content is None
    assert session.events[-1].id == events[-1].id
    assert policy.attempts_started == 3
    assert len([event for event in session.events if event.synthetic]) == 3


async def test_recovery_cannot_reset_invocation_llm_budget(captured_backoffs):
    policy = RecoveryPolicy()
    CrashMockLlm.set_responses([_crash()] * 4)
    service = InMemorySessionService()
    runner = Runner(agent=_agent(policy), app_name="app", session_service=service)

    events = await _run(runner, run_config=RunConfig(max_llm_calls=2))
    session = await _session(service)

    assert events[-1].error_code == "LLM_CALL_LIMIT"
    assert policy.attempts_started == 1
    assert [request.phase for request in policy.requests] == [
        "plan",
        "start",
        "plan",
        "cancel",
    ]
    assert len([event for event in session.events if event.synthetic]) == 1


async def test_turn_end_while_engine_run_still_running_is_resumed(captured_backoffs, monkeypatch):
    """doc 18 H1: the model ends its turn with plain text while the Engine run is still RUNNING (cache/15 x4).
    The Runner probes the policy with TURN_ENDED_MID_RUN, backs off, rotates the provider session and re-enters."""
    from soulbot.runners import runner as runner_module

    rotations = []

    async def fake_rotate(agent, *, user_id, session_id, app_name, lifecycle_id=""):
        assert app_name == "app"
        assert lifecycle_id and str(__import__("uuid").UUID(lifecycle_id)) == lifecycle_id
        rotations.append((agent.name, user_id, session_id))
        return True

    monkeypatch.setattr(runner_module, "_rotate_provider_session", fake_rotate)
    policy = RecoveryPolicy(mid_run_resumes=1)
    CrashMockLlm.set_responses([_text("I'm near my context limit; stopping here."), _text("resumed and done")])
    service = InMemorySessionService()
    runner = Runner(agent=_agent(policy), app_name="app", session_service=service)
    events = await _run(runner)
    assert "resumed and done" in " ".join(_texts(events))
    probes = [r for r in policy.requests if r.phase == "plan" and r.error_code == "TURN_ENDED_MID_RUN"]
    assert len(probes) == 2 and probes[0].error_details.get("fresh_provider_session") is True   # resume once, then stop
    assert policy.attempts_started == 1 and captured_backoffs == [10]
    assert rotations == [("crash_agent", "u1", "s1")]
    session = await _session(service)
    synthetic = [e for e in session.events if e.author == "user" and e.synthetic]
    assert len(synthetic) == 1 and synthetic[0].content.parts[0].text == _PROMPT.format(attempt=1)
    audits = [e for e in session.events if e.internal and e.error_code == "TURN_ENDED_MID_RUN"]
    assert len(audits) == 1
    assert [r.phase for r in policy.requests] == ["plan", "start", "complete", "plan"]


async def test_no_recovery_on_normal_completion(captured_backoffs):
    policy = RecoveryPolicy()
    CrashMockLlm.set_responses([_text("done")])
    service = InMemorySessionService()
    runner = Runner(agent=_agent(policy), app_name="app", session_service=service)

    events = await _run(runner)

    assert _texts(events) == ["done"]
    assert captured_backoffs == []
    # doc 18 H1: a clean end is probed once; the Engine stand-in answers stop, so nothing is resumed
    assert [(r.phase, r.error_code) for r in policy.requests] == [("plan", "TURN_ENDED_MID_RUN")]
    assert policy.attempts_started == 0
    session = await _session(service)
    assert not [e for e in session.events if e.synthetic or e.recovery]


async def test_non_candidate_error_is_not_recovered(captured_backoffs):
    policy = RecoveryPolicy()
    CrashMockLlm.set_responses(
        [LlmResponse(error_code="ACP_ERROR", error_message="other")]
    )
    service = InMemorySessionService()
    runner = Runner(agent=_agent(policy), app_name="app", session_service=service)

    events = await _run(runner)

    assert events[-1].error_code == "ACP_ERROR"
    assert captured_backoffs == []
    assert policy.requests == []


async def test_agent_without_policy_is_not_auto_resumed(captured_backoffs):
    CrashMockLlm.set_responses([_crash(), _text("must-not-run")])
    service = InMemorySessionService()
    runner = Runner(agent=_agent(), app_name="app", session_service=service)

    events = await _run(runner)

    assert events[-1].error_code == "ACP_CRASH"
    assert "must-not-run" not in _texts(events)
    assert captured_backoffs == []


async def test_completed_recovery_decision_does_not_append_a_second_error(
    captured_backoffs,
):
    async def completed_policy(_request):
        return RecoveryDecision(
            action="completed",
            reason="engine_run_already_completed",
        )

    CrashMockLlm.set_responses([_crash()])
    service = InMemorySessionService()
    runner = Runner(
        agent=_agent(completed_policy),
        app_name="app",
        session_service=service,
    )

    events = await _run(runner)
    session = await _session(service)

    assert events == []
    assert captured_backoffs == []
    assert session.events[-1].internal is True
    assert session.events[-1].error_code == "ACP_CRASH"


async def test_resume_without_token_fails_visibly(captured_backoffs):
    async def invalid_policy(_request):
        return RecoveryDecision(
            action="resume",
            reason="invalid_test_decision",
            attempt=1,
            delay_seconds=10,
        )

    CrashMockLlm.set_responses([_crash()])
    service = InMemorySessionService()
    runner = Runner(
        agent=_agent(invalid_policy),
        app_name="app",
        session_service=service,
    )

    events = await _run(runner)

    assert events[-1].error_code == "ACP_CRASH"
    assert events[-1].error_details["recovery_reason"] == "recovery_token_missing"
    assert captured_backoffs == []
