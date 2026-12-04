"""Offline parity for the actual thin Agent, without a model or a production run."""
import ast
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
ENTRY = ROOT / 'src/soulbot/templates/basic/agent.py'


def load():
    spec = importlib.util.spec_from_file_location('isolated_soulrun_entry', ENTRY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.root_agent._engine_data_root = ENTRY.parent / '.soulrun_cache'
    return module


def context(kind='', channel='web'):
    return SimpleNamespace(agent=SimpleNamespace(model='codex-acp/test-current'), invocation_id='turn-current',
        run_config=SimpleNamespace(context={'type': kind, 'channel': channel, 'user_id': 'user'}),
        session=SimpleNamespace(id='same', events=[
            SimpleNamespace(author='user', invocation_id='older', synthetic=False,
                content=SimpleNamespace(parts=[SimpleNamespace(text='old wrong input')])),
            SimpleNamespace(author='user', invocation_id='turn-current', synthetic=False,
                content=SimpleNamespace(parts=[SimpleNamespace(text='current '), SimpleNamespace(text='two parts')])),
            SimpleNamespace(author='user', invocation_id='turn-current', synthetic=True,
                content=SimpleNamespace(parts=[SimpleNamespace(text='synthetic not human')]))]))


def test_thin_entry_has_no_local_engine_or_test_only_shortcuts():
    module = load()
    source = ENTRY.read_text(encoding='utf-8')
    tree = ast.parse(source)
    assert module.root_agent.engine_backend == 'soulrun'
    assert module.root_agent.heartbeat == {'cron': '0 0 * * *', 'aisop': 'heartbeat'}
    assert 'SOULRUN_T1_NO_WORDS_AIAP' not in source
    assert 'sys.path.insert' not in source
    assert not any(isinstance(n, ast.ImportFrom) and n.module == 'prepare_cache' for n in ast.walk(tree))


@pytest.mark.parametrize(('provider', 'model', 'expected'), [
    ('CLAUDE', 'claude-acp/test', 'default'),
    ('CODEX', 'codex-acp/test', 'default'),
    ('OPENCODE', 'opencode-acp/test', 'current_turn'),
    ('GEMINI', 'gemini-acp/test', 'current_turn'),
])
def test_thin_entry_history_scope_matches_provider(monkeypatch, provider, model, expected):
    for flag in ('CODEX_CLI', 'OPENCODE_CLI', 'GEMINI_CLI'):
        monkeypatch.delenv(flag, raising=False)
    if provider != 'CLAUDE':
        monkeypatch.setenv(f'{provider}_CLI', '1')
    monkeypatch.setenv(f'{provider}_MODEL', model)

    agent = load().root_agent
    assert agent.model == model
    assert agent.include_contents == expected


@pytest.mark.parametrize('kind', ['', 'scheduled', 'message', 'supply_probe', 'engine_recovery'])
def test_one_prepare_receives_exact_current_facts_and_actual_model(kind):
    module = load()
    calls = []
    module._soulrun = lambda **kw: calls.append(kw) or SimpleNamespace(
        blocks=['EXACT_BLOCK_ONE', 'EXACT_BLOCK_TWO'], system_prompt='EXACT_PACKAGE_POLICY')
    prompt = module._router_instruction(context(kind))
    assert len(calls) == 1
    assert calls[0]['user_message'] == ('synthetic not human' if kind in ('supply_probe', 'engine_recovery') else 'current two parts')
    assert calls[0]['human_turn'] == (kind == '')
    assert calls[0]['host_turn_id'] == 'turn-current'
    assert calls[0]['session_id'] == 'same'
    assert calls[0]['soulrun_cache_dir'] == ENTRY.parent / '.soulrun_cache'
    assert calls[0]['user_id'] == 'user'
    assert calls[0]['model'] == 'codex-acp/test-current'
    assert calls[0]['host_tools'] == {'agent': False}
    doc=json.loads(prompt)
    assert doc[1]['content']['x_soulbot']['soulrun']=={
        'opening':'EXACT_PACKAGE_POLICY','blocks':['EXACT_BLOCK_ONE','EXACT_BLOCK_TWO']}
    assert '[SCHEDULE]' in prompt and '[AGENT MESSAGING]' in prompt and '[MCP]' in prompt


def test_no_system_policy_is_not_filled_with_old_engine_read_instruction():
    module = load()
    module._soulrun = lambda **kw: SimpleNamespace(blocks=['UNRESOLVED_QUESTION'], system_prompt=None)
    prompt = module._router_instruction(context())
    assert 'UNRESOLVED_QUESTION' in prompt
    assert 'physically read the Execute Engine entry' not in prompt
    assert '[EXECUTE ENGINE ENTRY]' not in prompt
    assert 'without running Engine or business tools' in prompt


@pytest.mark.parametrize('missing', [False, True])
def test_heartbeat_never_prepares_engine(missing):
    module = load()
    def no_call(**kw):
        raise AssertionError('Heartbeat entered SoulRun')
    module._soulrun = no_call
    module.read_heartbeat_program = lambda directory: None if missing else (
        directory / 'heartbeat.aisp.aisop.json', {'heartbeat': True})
    prompt = module._router_instruction(context('scheduled', 'heartbeat'))
    assert '[EXECUTION CONTEXT]' not in prompt and '[EXECUTE ENGINE ENTRY]' not in prompt
    doc=json.loads(prompt)
    if missing:
        assert 'heartbeat.aisp.aisop.json' in prompt
        assert 'selected heartbeat program is missing, unreadable, or invalid' in prompt
        assert doc[0]['content']['params']['host_mode']=='heartbeat_missing'
        assert 'heartbeat' not in doc[1]['content']['x_soulbot']
    else:
        assert doc[1]['content']['x_soulbot']['heartbeat']['program'] == json.dumps(
            {'heartbeat': True}, ensure_ascii=False, indent=2)


def test_claude_agent_capability_is_derived_from_actual_model():
    module = load()
    assert module._host_tools('claude-acp/actual') == {'agent': True}
    assert module._host_tools('codex-acp/actual') == {'agent': False}


def test_recovery_can_receive_host_message_without_reclassifying_it_as_human():
    module = load()
    calls = []
    module._soulrun = lambda **kw: calls.append(kw) or SimpleNamespace(blocks=['HOLD'], system_prompt=None)
    module._router_instruction(context('engine_recovery'))
    assert calls[0]['user_message'] == 'synthetic not human'
    assert calls[0]['human_turn'] is False
    assert calls[0]['origin_type'] == 'engine_recovery'


def test_unbound_agent_does_not_guess_a_data_root_or_prepare():
    module = load()
    module.root_agent._engine_data_root = None
    module._soulrun = lambda **kw: pytest.fail('Unbound Agent prepared a run')
    with pytest.raises(RuntimeError, match='must be bound'):
        module._router_instruction(context())
