"""alpha.105 resume fallback at runner level (04 series doc 259, isolated acceptance finding; evidence/259_alpha105_release/supply_t1.log).

The fake supply answered the first session/prompt of a fresh CLI session with the quota error. Recovery attempt 1 re-entered the run,
acp_llm tried session/resume of that stored session, the CLI had no transcript for it (it never received a prompt), soulacp raised
ACPResumeError, acp_llm answered ACP_ERROR - not in the runner's recovery whitelist - and the host run ended FAILED after 17 s: the chain
died at attempt 1, no wait / ask, the engine run left RUNNING. The same shape follows a real power loss (missing / corrupt transcript).

With the fallback (acp_llm.py, ``except ACPResumeError``): the unresumable session is dropped and the same prompt is retried once in a
fresh session inside the same call. Here the whole chain runs through the real ACPLlm against a fake pool + store: the re-entry's resume
fails -> fresh session -> the quota error on it feeds the normal chain (ACP_PROMPT_INTERRUPTED + supply signal) -> three quick retries
-> the engine's exit: wait (mode true) / ask (mode false). And the direct case: resume failure -> the fresh session answers -> the run
continues, no error event at all."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest
from soulacp import ACPResumeError, RPCError

from soulbot.agents import LlmAgent, RecoveryDecision, RecoveryRequest, RunConfig
from soulbot.models import acp_llm as acp_module
from soulbot.models.acp_llm import ACPLlm, _provider_session_owner
from soulbot.models.registry import ModelRegistry
from soulbot.runners import Runner
from soulbot.sessions import InMemorySessionService

QUOTA_TEXT = "You've hit your session limit · resets 2:50pm (America/New_York)"   # the bridge's text, as the harness sends it
REF = "⟦engine:1/menu.supply-1.txt⟧"
NOTICE = "模型供给中断（session limit; resets 2:50pm (America/New_York)），这一场停在 Router.match（第 1/10 步），已自动重试 3 次未成功，预计 14:50 恢复。按设置（SOULBOT_RESUME_INTERRUPTED_RUNS=true）自动等待。"
async def _owner(service):
    session = await service.get_session_metadata("app", "u1", "s1")
    return _provider_session_owner("acp_agent", "u1", "s1", app_name="app",
                                   lifecycle_id=session.lifecycle_id)


class _Config:
    max_retries = 3
    retry_base_delay = 0.001
    provider = "claude"
    enable_fallback = False


class _Client:
    """one leased CLI: answers the prompt, or - while the fake supply is down - fails it with the quota error"""

    def __init__(self, pool: "_Pool", sid: str):
        self.pool = pool
        self.sid = sid

    def _answer(self, prompt: str) -> str:
        self.pool.prompts.append((self.sid, prompt))
        if self.pool.supply_down:
            # the CLI never saw this prompt: a fresh session whose only prompt was intercepted has no transcript to resume
            self.pool.unresumable.add(self.sid)
            raise RPCError(code=-32603, message=QUOTA_TEXT, method="session/prompt")
        return "recovered"

    async def query(self, prompt: str) -> str:
        return self._answer(prompt)

    async def query_stream(self, prompt: str):
        yield self._answer(prompt)


class _Pool:
    """soulacp's pool stand-in: acquire(session_id) resumes a stored session or opens a fresh one; a session the CLI cannot
    resume raises ACPResumeError in acquire, before any prompt is sent (pool._prepare_entry)"""

    def __init__(self):
        self._config = _Config()
        self.requested_sids: list[str | None] = []
        self.prompts: list[tuple[str, str]] = []
        self.unresumable: set[str] = set()
        self.supply_down = False
        self.opened = 0

    def acquire(self, session_id=None):
        pool = self

        @asynccontextmanager
        async def _cm():
            pool.requested_sids.append(session_id)
            if session_id is not None and session_id in pool.unresumable:
                raise ACPResumeError(session_id)
            sid = session_id
            if sid is None:
                pool.opened += 1
                sid = f"sid-{pool.opened}"
            yield (_Client(pool, sid), sid)

        return _cm()


class _Store:
    def __init__(self, session_id: str | None = None):
        self.stored = session_id
        self.cleared: list[tuple[str, str | None]] = []

    async def get_session_id(self, user_id: str, provider: str) -> str | None:
        return self.stored

    async def set_session_id(self, user_id: str, provider: str, session_id: str) -> None:
        self.stored = session_id

    async def clear(self, user_id: str, provider: str | None = None) -> None:
        self.cleared.append((user_id, provider))
        self.stored = None


class _EnginePolicy:
    """checkpoint_recovery's stand-in: three quick retries (10 / 30 / 60 s) at one progress mark, then the alpha.105 exit"""

    def __init__(self, exhausted: RecoveryDecision):
        self.exhausted = exhausted
        self.requests: list[RecoveryRequest] = []
        self.attempts_started = 0

    async def __call__(self, request: RecoveryRequest) -> RecoveryDecision:
        self.requests.append(request)
        if request.phase == "plan":
            if request.error_code == "TURN_ENDED_MID_RUN":
                return RecoveryDecision(action="stop", reason="no_active_engine_run")
            if self.attempts_started >= 3:
                return self.exhausted
            attempt = self.attempts_started + 1
            return RecoveryDecision(action="resume", reason="engine_checkpoint_resume:Router.match", failure_point_id="Router.match",
                                    recovery_token=f"rt-{attempt}", attempt=attempt, delay_seconds=(10, 30, 60)[attempt - 1])
        if request.phase == "start":
            self.attempts_started += 1
            prompt = f"[EXECUTE ENGINE RECOVERY]\ninterrupted_by: {request.error_code} (attempt {self.attempts_started}/3)\n"
            return RecoveryDecision(action="resume", reason="engine_checkpoint_start:Router.match", failure_point_id="Router.match",
                                    recovery_token=request.recovery_token, attempt=self.attempts_started, prompt=prompt)
        if request.phase == "delivered":
            return RecoveryDecision(action="completed", reason="question_delivered:DELIVERED", question_id=request.error_details.get("question_id"))
        if request.phase == "cancel":
            return RecoveryDecision(action="stop", reason=f"recovery_cancelled:{request.cancel_reason}", failure_point_id="Router.match")
        return RecoveryDecision(action="completed", reason="engine_checkpoint_recovered", failure_point_id="Router.match")


WAIT = RecoveryDecision(action="wait", reason="SUPPLY_WAITING", failure_point_id="Router.match", attempt=4, question_id=None, public_text=NOTICE,
                        next_probe_seconds=120.0, supply={"state": "AUTHORIZED", "authorized_by": "switch", "resume_mode": True})
ASK = RecoveryDecision(action="ask", reason="SUPPLY_INTERRUPTED", failure_point_id="Router.match", attempt=4, question_id="supply-1", public_text=REF,
                       supply={"state": "ASKED", "question_id": "supply-1", "authorized_by": None, "resume_mode": False})


@pytest.fixture
def acp(monkeypatch):
    """the real ACPLlm on a fake pool and a fake store (other runner test files reset the registry: register the adapter again)"""
    ModelRegistry.register(r"claude-acp/.*", ACPLlm)
    pool = _Pool()
    store = _Store()
    monkeypatch.setattr(acp_module.ACPLlm, "_get_pool", lambda self, **kwargs: pool)
    monkeypatch.setattr(acp_module.ACPLlm, "_get_claude_pool", classmethod(lambda cls, **kwargs: pool))
    monkeypatch.setattr(acp_module.ACPLlm, "_get_config", lambda self, **kwargs: _Config())
    previous = ACPLlm._provider_session_store
    ACPLlm.set_provider_session_store(store)
    try:
        yield pool, store
    finally:
        ACPLlm.set_provider_session_store(previous)


@pytest.fixture
def captured_backoffs(monkeypatch):
    delays = []

    async def _capture(delay):
        delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", _capture)
    return delays


def _agent(policy):
    return LlmAgent(name="acp_agent", model="claude-acp/sonnet-4.5", recovery_callback=policy)   # no instruction: the plain pool path


async def _run(runner, message="hello"):
    return [event async for event in runner.run(user_id="u1", session_id="s1", message=message, run_config=RunConfig(max_llm_calls=10))]


def _text(event) -> str:
    return " ".join(part.text for part in event.content.parts if part.text) if event.content else ""


@pytest.mark.parametrize("exhausted, terminal_code", [(WAIT, "SUPPLY_WAITING"), (ASK, "SUPPLY_INTERRUPTED")], ids=["mode_true_wait", "mode_false_ask"])
async def test_recovery_re_entry_survives_an_unresumable_session_and_reaches_the_supply_exit(acp, captured_backoffs, exhausted, terminal_code):
    """the isolated finding's shape, end to end: every intercepted prompt lands on a fresh session (the host rotates the CLI session each
    turn), so every re-entry's resume fails; the fallback keeps each attempt alive and the chain ends in the engine's wait / ask"""
    pool, store = acp
    pool.supply_down = True
    policy = _EnginePolicy(exhausted)
    service = InMemorySessionService()
    runner = Runner(agent=_agent(policy), app_name="app", session_service=service)

    events = await _run(runner)
    OWNER = await _owner(service)

    assert captured_backoffs == [10, 30, 60], "three quick retries, none lost to the resume failure"
    assert events[-1].error_code == terminal_code and events[-1].error_details["recovery_attempt"] == 4
    assert events[-1].error_details["supply_kind"] == "session_limit" and _text(events[-2]) == exhausted.public_text
    # each re-entry: resume of the stored (dead) session fails -> fresh session -> the quota error on its prompt
    assert pool.requested_sids == [None, "sid-1", None, "sid-2", None, "sid-3", None]
    assert [sid for sid, _ in pool.prompts] == ["sid-1", "sid-2", "sid-3", "sid-4"]
    assert [p.split("\n")[1] for _, p in pool.prompts[1:]] == [f"interrupted_by: ACP_PROMPT_INTERRUPTED (attempt {n}/3)" for n in (1, 2, 3)]
    assert store.cleared == [(OWNER, "claude")] * 3 and store.stored == "sid-4"
    plans = [r for r in policy.requests if r.phase == "plan"]
    assert [r.error_code for r in plans] == ["ACP_PROMPT_INTERRUPTED"] * 4, "the engine sees the supply error every time, never ACP_ERROR"
    assert all(r.error_details["supply_kind"] == "session_limit" and r.error_details["rpc_method"] == "session/prompt" for r in plans)
    assert [r.phase for r in policy.requests] == ["plan", "start"] * 3 + (["plan", "delivered"] if exhausted is ASK else ["plan"])
    session = await service.get_session("app", "u1", "s1")
    assert "ACP_ERROR" not in {e.error_code for e in session.events if e.error_code}
    assert [e.error_code for e in session.events if e.error_code and not e.internal] == [terminal_code]
    assert len([e for e in session.events if e.synthetic]) == 3


async def test_recovery_re_entry_resumes_in_a_fresh_session_and_continues(acp, monkeypatch):
    """the direct case: the stored session cannot be resumed, the fresh session answers the recovery prompt, the run continues"""
    pool, store = acp
    pool.unresumable.add("S-dead")
    store.stored = "S-dead"
    pool.supply_down = True
    policy = _EnginePolicy(WAIT)
    service = InMemorySessionService()
    runner = Runner(agent=_agent(policy), app_name="app", session_service=service)
    # first call: the dead session is dropped, the fresh one meets the supply error; the supply returns during the first backoff
    delays = []

    async def _sleep_then_restore(delay):
        delays.append(delay)
        pool.supply_down = False

    monkeypatch.setattr(asyncio, "sleep", _sleep_then_restore)

    events = await _run(runner)
    OWNER = await _owner(service)

    assert delays == [10]
    assert [_text(e) for e in events if e.content and not e.internal] == ["recovered"]
    assert not [e for e in events if e.error_code], "no error reaches the caller"
    assert pool.requested_sids == ["S-dead", None, "sid-1", None], "dead stored session -> fresh; dead re-entry session -> fresh"
    assert [sid for sid, _ in pool.prompts] == ["sid-1", "sid-2"] and store.stored == "sid-2"
    assert store.cleared == [(OWNER, "claude")] * 2
    assert [r.phase for r in policy.requests] == ["plan", "start", "complete", "plan"]   # recovered; the clean end is probed (-> stop)
    assert policy.requests[1].error_code == "ACP_PROMPT_INTERRUPTED" and policy.requests[-1].error_code == "TURN_ENDED_MID_RUN"


async def test_a_plain_turn_drops_an_unresumable_session_and_answers(acp):
    """outside recovery too: a human turn whose stored session is dead is answered in a fresh session instead of failing ACP_ERROR"""
    pool, store = acp
    pool.unresumable.add("S-dead")
    store.stored = "S-dead"
    policy = _EnginePolicy(WAIT)
    runner = Runner(agent=_agent(policy), app_name="app", session_service=InMemorySessionService())

    events = await _run(runner)
    OWNER = await _owner(runner.session_service)

    assert [_text(e) for e in events if e.content] == ["recovered"] and not [e for e in events if e.error_code]
    assert pool.requested_sids == ["S-dead", None] and store.cleared == [(OWNER, "claude")] and store.stored == "sid-1"
    assert [r.error_code for r in policy.requests] == ["TURN_ENDED_MID_RUN"]
