"""alpha.105 (04 series doc 259; interface_spec §2.5): a host run that ended with the engine's SUPPLY_INTERRUPTED (a question was posted)
or SUPPLY_WAITING (a wait notice / probe) is INTERRUPTED, not FAILED - RunStatus is not extended (the sqlite CHECK constraint cannot be
rewritten in place), the error_code is the discriminator the UI reads."""

import asyncio

import pytest

from soulbot.agents.invocation_context import RunConfig
from soulbot.events import Content, Event, Part
from soulbot.runs import RunStatus, SessionKey, SessionRunManager, SQLiteRunStore


class ErrorRunner:
    class Agent:
        name = "agent"

    agent = Agent()
    app_name = "app"

    def __init__(self, error_code: str, error_details: dict | None = None) -> None:
        self.error_code = error_code
        self.error_details = error_details or {}

    async def run(self, **_kwargs):
        yield Event(author="agent", invocation_id="inv", content=Content(role="model", parts=[Part(text="⟦engine:1/menu.supply-1.txt⟧")]))
        yield Event(author="agent", invocation_id="inv", error_code=self.error_code, error_message=None, error_details=self.error_details)


async def _wait_terminal(manager, run_id, key):
    for _ in range(300):
        record = await manager.get_run(run_id, key=key)
        if record is not None and record.status.terminal:
            return record
        await asyncio.sleep(0.01)
    raise AssertionError("run did not end")


@pytest.fixture
async def manager(tmp_path):
    value = SessionRunManager(SQLiteRunStore(tmp_path / "runs.db"), enable_heartbeat=False)
    yield value
    await value.shutdown()


@pytest.mark.parametrize("error_code, expected", [("SUPPLY_INTERRUPTED", RunStatus.INTERRUPTED), ("SUPPLY_WAITING", RunStatus.INTERRUPTED), ("ACP_ERROR", RunStatus.FAILED)])
async def test_supply_codes_end_the_run_interrupted_and_other_errors_failed(manager, error_code, expected):
    key = SessionKey("app", "user", f"session-{error_code}")
    run = await manager.start_run(runner=ErrorRunner(error_code, {"question_id": "supply-1"}), key=key, message="hello", source_channel="web",
                                  run_config=RunConfig(streaming=True))
    record = await _wait_terminal(manager, run.run_id, key)
    assert record.status is expected and record.error_code == error_code
    assert record.terminal_seq == 2 and record.last_seq == 2
    listed = await manager.list_runs(key)
    assert [(r.run_id, r.status, r.error_code) for r in listed] == [(run.run_id, expected, error_code)]
    assert listed[0].to_dict()["error_code"] == error_code and listed[0].to_dict()["status"] == expected.value
    assert await manager.get_active_run(key) is None


async def test_the_supply_codes_are_exported():
    from soulbot.runs import SUPPLY_INTERRUPTION_CODES
    from soulbot.runs import run_manager as module

    assert SUPPLY_INTERRUPTION_CODES == frozenset({"SUPPLY_INTERRUPTED", "SUPPLY_WAITING"}) and module.SUPPLY_INTERRUPTION_CODES is SUPPLY_INTERRUPTION_CODES
    assert "ACP_RECOVERY_EXHAUSTED" not in SUPPLY_INTERRUPTION_CODES and "RUN_CANCELLED" not in SUPPLY_INTERRUPTION_CODES

async def test_failed_rpc_journal_preserves_partials_and_separate_functional_wait(manager):
    import json
    from soulbot.events.event_actions import EventActions
    from soulbot.runs.models import ENGINE_FUNCTIONAL_OUTCOME_STATE_KEY,FunctionalStatus
    class PartialRunner(ErrorRunner):
        async def run(self,**kwargs):
            yield Event(author='agent',invocation_id='inv',partial=True,content=Content(role='model',parts=[Part(text='原始思考\n',thought=True)]))
            yield Event(author='agent',invocation_id='inv',partial=True,content=Content(role='model',parts=[Part(text='原始正文\n')]))
            yield Event(author='agent',invocation_id='inv',error_code='ACP_PROMPT_INTERRUPTED',error_message='original RPC error')
            yield Event(author='agent',invocation_id='inv',internal=True,actions=EventActions(state_delta={ENGINE_FUNCTIONAL_OUTCOME_STATE_KEY:
                dict(functional_status='WAITING_USER',functional_error_code=None,provenance_owner='execute_engine_recovery_checkpoint')}))
    key=SessionKey('app','user','partial-rpc')
    run=await manager.start_run(runner=PartialRunner('ACP_PROMPT_INTERRUPTED'),key=key,message='hello',source_channel='web',run_config=RunConfig(streaming=True))
    record=await _wait_terminal(manager,run.run_id,key)
    assert record.status is RunStatus.FAILED and record.error_code=='ACP_PROMPT_INTERRUPTED'
    assert record.functional_status is FunctionalStatus.WAITING_USER
    chunks=[chunk async for chunk in manager.subscribe(run.run_id,key=key)]
    events=[json.loads(c.event_json) for c in chunks]
    assert [p['text'] for e in events if e.get('content') for p in e['content']['parts'] if p.get('text')]==['原始思考\n','原始正文\n']
    assert len(chunks)==4
