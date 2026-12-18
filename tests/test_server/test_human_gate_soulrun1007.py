"""The stock Host-to-SoulRun boundary using a real, model-free executor."""

import importlib.util
import json
import os
from pathlib import Path
import tarfile

import pytest
from soulrun import host
from soulrun import run as prepare_turn
from soulrun.errors import UsageError

from soulbot.agents import LlmAgent
from soulbot.agents.invocation_context import RunConfig
from soulbot.engine_hooks import _last_user_text, build_engine_question_callback
from soulbot.events import Content, Event, Part
from soulbot.runners import Runner
from soulbot.sessions import InMemorySessionService
from tests.test_aisop.test_execute_engine_v7_host_contract import (
    MINI_AIAP_MD,
    MINI_PROGRAM,
    _drive_running,
    _drive_to_gate,
)
from tests.test_aisop.test_inline_publication import installed_engine_namespace


TEMPLATE = Path(__file__).resolve().parents[2] / 'src/soulbot/templates/basic'


class PrepareOnlyAgent(LlmAgent):
    """Render the Host instruction once and expose its result without a model."""

    async def _run_async_impl(self, ctx):
        prompt = await self._render_instruction(ctx)
        assert prompt
        yield Event(author=self.name, content=Content(role='model', parts=[Part(text='Prepared locally')]))


def stock_instruction(agent_dir, kind, record):
    """Exercise the prior context contract with or without an archived snapshot."""
    if kind == 'legacy':
        archive = os.getenv('SOULBOT_TEST_LEGACY_TEMPLATE_ARCHIVE')
        if not archive:
            # This is the prior template's classification; the acceptance run
            # also supplies the whole archived template below, byte for byte.
            def instruction(ctx):
                context = ctx.run_config.context
                origin = str(context.get('type') or '')
                return record(
                    user_message=_last_user_text(ctx.session, ctx.invocation_id),
                    agent_dir=agent_dir, soulrun_cache_dir=agent_dir / '.soulrun_cache',
                    session_id=ctx.session.id, user_id=ctx.user_id,
                    host_turn_id=ctx.invocation_id, origin_type=origin,
                    human_turn=origin not in ('scheduled', 'message', 'supply_probe', 'engine_recovery'),
                ).text

            return instruction
        with tarfile.open(archive) as source:
            for filename in ('agent.py', 'prompt.aisp.aisop.json'):
                member = source.extractfile(f'src/soulbot/templates/basic/{filename}')
                assert member is not None
                with member:
                    (agent_dir / filename).write_bytes(member.read())
    else:
        for filename in ('agent.py', 'prompt.aisp.aisop.json'):
            (agent_dir / filename).write_bytes((TEMPLATE / filename).read_bytes())

    spec = importlib.util.spec_from_file_location('isolated_stock_agent', agent_dir / 'agent.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.root_agent._engine_data_root = agent_dir / '.soulrun_cache'
    module._soulrun = record
    return module.root_agent.instruction


@pytest.fixture(scope='module', autouse=True)
def installed_package_engine_scope():
    with installed_engine_namespace():
        yield


@pytest.fixture(params=('current', 'legacy'))
def stock_runner(request, tmp_path):
    agent_dir = tmp_path / 'demo'
    mini = agent_dir / 'aiap' / 'mini'
    mini.mkdir(parents=True)
    (mini / 'main.aisop.json').write_text(json.dumps(MINI_PROGRAM, ensure_ascii=False), encoding='utf-8')
    (mini / 'AIAP.md').write_text(MINI_AIAP_MD, encoding='utf-8')
    (agent_dir / 'aisp').mkdir()
    calls = []

    def record(**kwargs):
        calls.append(kwargs)
        result = prepare_turn(**kwargs)
        kwargs['result'] = result
        return result

    agent = PrepareOnlyAgent(
        name='demo', engine_backend='soulrun', model='codex-acp/test-synthetic',
        prompt_format='aisp_host' if request.param == 'current' or os.getenv('SOULBOT_TEST_LEGACY_TEMPLATE_ARCHIVE') else 'text',
        instruction=stock_instruction(agent_dir, request.param, record),
    )
    agent._engine_data_root = agent_dir / '.soulrun_cache'
    runner = Runner(agent=agent, app_name='test-app', session_service=InMemorySessionService())
    return runner, calls


async def run(runner, message, run_config):
    return [event async for event in runner.run(
        user_id='u1', session_id='s1', message=message, run_config=run_config,
    )]


def gate_state(cache, question):
    lifecycle = json.loads((cache / '_host_lifecycle.json').read_bytes())
    return {
        'index': (cache / '_index.json').read_bytes(),
        'gate': (cache / f'_gate.{question}.json').read_bytes(),
        'authority': {key: lifecycle.get(key) for key in ('stop', 'stops', 'supply', 'supplies', 'fault_reentry')},
    }


@pytest.mark.parametrize('origin', (None, 'user', 'unknown', 'scheduled', 'message', 'supply_probe', 'engine_recovery'))
async def test_stock_runner_requires_host_authority_for_executor_gate(stock_runner, origin):
    from soulbot.input_origin import _interactive_run_config

    runner, calls = stock_runner
    context = {'channel': 'web', 'user_id': 'u1'}
    config = RunConfig(context=context)
    await run(runner, '请运行 mini', config)
    first = calls[-1]
    assert first['human_turn'] is False
    assert first['result'].entry_mode == 'fresh'
    cache = Path(first['result'].cache_dir)
    core = host.engine('lib.engine_core')
    paused = _drive_to_gate(core, cache)
    assert paused['status'] == 'WAITING_USER'
    question = paused['gate']['question_id']
    assert core.mark_delivered(cache, question)['status'] == 'DELIVERED'

    before = gate_state(cache, question)
    if origin is not None:
        context['type'] = origin
    with pytest.raises(UsageError, match='HUMAN_REPLY_REQUIRED'):
        await run(runner, '1', RunConfig(context=context))
    assert calls[-1]['human_turn'] is False
    assert before == gate_state(cache, question)

    authorized = _interactive_run_config(runner, user_id='u1', session_id='s1', context=config.context)
    await run(runner, '1', authorized)
    final = calls[-1]
    assert final['human_turn'] is True
    assert final['result'].data['gate_answer']['status'] == 'ANSWERED'
    assert final['result'].cache_dir == str(cache)


async def test_host_supply_answer_keeps_unconfirmed_input_in_l1(stock_runner, monkeypatch):
    from soulbot import engine_hooks
    from soulbot.input_origin import _interactive_run_config

    monkeypatch.setattr(engine_hooks, '_SUPPLY_WAITER', None)
    runner, calls = stock_runner
    context = {'channel': 'web', 'user_id': 'u1'}
    await run(runner, '请运行 mini', RunConfig(context=context))
    cache = Path(calls[-1]['result'].cache_dir)
    core = host.engine('lib.engine_core')
    served = _drive_running(core, cache)
    assert served['node']['name'] == 'Ask'
    stop_state = host.engine('lib.stop_state')
    index = stop_state.read_index_plain(cache)
    supply_flow = host.engine('lib.supply_flow')
    opened = supply_flow.open_supply_question(
        cache, index, error_code='ACP_PROMPT_INTERRUPTED', error_details={},
        invocation_id='synthetic-failure', attempts=4, since=index['updated_at'],
        progress_mark={'completed': len(index['completed']), 'node': 'Ask', 'visit': index['current']['visit']},
    )
    assert opened['status'] == 'OPENED'
    question = opened['question_id']
    assert host.mark_question_delivered(cache, question)['status'] == 'DELIVERED'
    assert stop_state.read_index_plain(cache)['run_state'] == 'RUNNING'
    runner.agent.before_agent_callback = build_engine_question_callback(runner.agent._engine_data_root, runner.agent.name)

    refused = await run(runner, '1', RunConfig(context={**context, 'type': 'supply_probe'}))
    assert len(calls) == 1
    assert refused[-1].content.parts[0].text.startswith('HUMAN_REPLY_REQUIRED')
    assert stop_state.supply_status(cache)['state'] == 'ASKED'
    session = await runner.session_service.get_session('test-app', 'u1', 's1')
    assert session.events[-2].content.parts[0].text == '1'
    assert session.events[-2].author == 'user' and not session.events[-2].synthetic

    # An empty admitted submission must never adopt a legacy history entry.
    await runner.session_service.append_event(session, Event.model_construct(
        author='user', invocation_id=None, content=Content(role='user', parts=[Part(text='1')]),
    ))
    blank = _interactive_run_config(runner, user_id='u1', session_id='s1', context=context)
    refused_blank = await run(runner, '  ', blank)
    assert refused_blank[-1].content.parts[0].text.startswith('HUMAN_REPLY_REQUIRED')
    assert len(calls) == 1 and stop_state.supply_status(cache)['state'] == 'ASKED'

    authorized = _interactive_run_config(runner, user_id='u1', session_id='s1', context=context)
    await run(runner, '1', authorized)
    assert len(calls) == 1
    assert stop_state.supply_status(cache)['state'] == 'AUTHORIZED'
    assert host.open_question(cache) is None
