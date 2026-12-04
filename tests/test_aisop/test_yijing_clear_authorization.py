"""Actual native confirmation gates and isolated wrapper/writer decision scope."""
from __future__ import annotations

import json
import os
from pathlib import Path
import runpy
import shutil
from types import SimpleNamespace

import pytest

from soulrun import host
import soulrun
from tests.test_aisop.test_execute_engine_v7_host_contract import _payload
from tests.test_aisop.test_inline_publication import installed_engine_namespace

from tests.public_programs import public_program_path

ROOT = Path(__file__).resolve().parents[2]
STAGE = os.environ.get('SOULBOT_STORAGE_STAGE')
PACKAGES = [Path(STAGE) / mode for mode in ('active', 'stock')] if STAGE else [
    public_program_path('examples/simple/Soul_Agent/aiap/soulbot_yijing_divination_aiap'),
    ROOT / 'examples/simple/aiap_store/soulbot_yijing_divination_aiap',
]
PROMPT = '确定要清空所有占卜记录及已启用的情景记忆吗？此操作不可恢复。'


@pytest.fixture(scope='module', autouse=True)
def engine_namespace():
    with installed_engine_namespace():
        yield


@pytest.fixture(params=PACKAGES, ids=('active', 'stock'))
def package(request):
    return request.param


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')


def native(tmp_path, package, *, session_id='session', enter_confirm=True):
    agents = tmp_path / 'agents'
    agent = agents / 'Soul_Agent'
    stock = package.name == 'stock' or 'aiap_store' in package.parts
    program = agents / 'aiap_store/yijing' if stock else agent / 'aiap/yijing'
    if not program.exists():
        shutil.copytree(package, program, ignore=shutil.ignore_patterns('__pycache__', '*.pyc', 'yijing_history', 'yijing_memory'))
    (agent / 'aisp').mkdir(parents=True, exist_ok=True)
    main = json.loads((program / 'main.aisop.json').read_bytes())
    functions = main[1]['content']['functions']
    node = 'ConfirmClearHistory' if enter_confirm and 'ConfirmClearHistory' in functions else 'ViewHistory'
    context = soulrun.run(user_message='SYNTHETIC clear request', agent_dir=agent,
        aiap_dir=program.parent, aisp_dir=agent / 'aisp',
        soulrun_cache_dir=agent / '.soulrun_cache', session_id=session_id,
        host_turn_id='clear-test', model='synthetic-no-model', host_tools={'agent': False})
    cache = Path(context.cache_dir)
    core = host.engine('lib.engine_core')
    path = ['Start', 'NLU', 'ViewHistory'] + ([] if node == 'ViewHistory' else ['ConfirmClearHistory', 'ApplyClearHistory'])
    rows = [
        ('Router.match', _payload('Router.match', done=('step1', 'step2', 'step3'), route=dict(package='yijing', rationale='synthetic'))),
        ('Router.cache-setup', _payload('Router.cache-setup', done=('step1', 'step2'), outer_nodes_in_path=path)),
        ('Start', _payload('Start', done=('step1',), output=dict(user_input='clear', user_input_validated='clear', raw_user_message='clear'))),
        ('NLU', _payload('NLU', done=('step1', 'step2', 'step3'), output=dict(intent='history', confidence=100, route='ViewHistory'))),
    ]
    if node != 'ViewHistory':
        output = dict(history_list=[], selected_detail=None, clear_requested=True,
                      storage_snapshot_status='success', storage_maintenance_result=None)
        payload = _payload('ViewHistory', done=tuple(k for k in functions['ViewHistory'] if k.startswith('step')),
            output=output, next_hint='ConfirmClearHistory', user_messages=['SYNTHETIC：历史列表为空。'],
            user_message=dict(has=True, items=[dict(step='step2', kind='content', what='history list')], not_applicable=[], none_reason=None))
        rows.append(('ViewHistory', payload))
    for name, payload in rows:
        core.serve(cache)
        result = core.commit(cache, name, json.dumps(payload, ensure_ascii=False))
        assert not result['errors'], result
    core.serve(cache)
    return SimpleNamespace(core=core, cache=cache, program=program, node=node, functions=functions,
                           session_id=session_id, agents_dir=agents)


def test_native_clear_completion_requires_a_real_gate(tmp_path, package):
    run = native(tmp_path, package)
    payload = _payload(run.node, done=tuple(k for k in run.functions[run.node] if k.startswith('step')),
        output=dict(memory_enabled=True, clear_result=dict(clear_status='success', confirmation_response='approve')),
        gate_not_triggered_reason='SYNTHETIC attempt to skip a required clear confirmation')
    if run.node == 'ViewHistory':
        payload.update(user_messages=['SYNTHETIC：历史为空，声明clear成功。'], user_message=dict(has=True,
            items=[dict(step='step2', kind='content', what='history list')], not_applicable=[], none_reason=None))
    result = run.core.commit(run.cache, run.node, json.dumps(payload, ensure_ascii=False))
    assert result['status'] == 'REJECTED'
    assert result['errors'][0]['code'] == 'GATE_REQUIRED'


def answered(run, response='approve', *, memory_enabled=True, reject_as_execute=False):
    gate = dict(question=PROMPT, options=[dict(kind='execute', label='批准清空', intent='approve', next_hint='ApplyClearHistory'),
        dict(kind='cancel', label='取消清空', intent='cancel')], closing='未回答不构成批准。', recommendation='cancel',
        advice='合成测试默认保留资料。', explanation='这是独立临时目录的确认门测试，不涉及真实用户资料。')
    if reject_as_execute:
        gate['options'][1] = dict(kind='execute', label='保留记录', intent='reject', next_hint='ApplyClearHistory')
        gate['recommendation'] = 'reject'
    payload = _payload('ConfirmClearHistory', status='PARTIAL', done=('step1',), remaining=('step2', 'step3'),
                       output=dict(memory_enabled=memory_enabled), gate=gate)
    opened = run.core.commit(run.cache, 'ConfirmClearHistory', json.dumps(payload, ensure_ascii=False))
    assert opened['status'] == 'WAITING_USER', opened
    qid = opened['gate']['question_id']
    run.core.mark_delivered(run.cache, qid)
    result = run.core.answer_gate(run.cache, qid, response, by='host:test-synthetic')
    if response == 'approve' or reject_as_execute:
        assert result['status'] == 'ANSWERED', result
        payload = _payload('ConfirmClearHistory', done=('step1', 'step2', 'step3'),
            output=dict(memory_enabled=memory_enabled, gate_question_id=qid, decision_scope='history_and_enabled_memory'), next_hint='ApplyClearHistory')
        committed = run.core.commit(run.cache, 'ConfirmClearHistory', json.dumps(payload, ensure_ascii=False))
        assert committed['status'] == 'COMMITTED', committed
    else:
        assert result['status'] == 'ROUTED' and result['next']['node'] == 'RecordClearDecision', result
    run.core.serve(run.cache)
    index = json.loads((run.cache / '_index.json').read_bytes())
    run.question_id, run.trace_id = qid, index['trace_id']
    run.wrapper = runpy.run_path(str(run.program / 'tool_dirs/clear_history.py'), run_name='_clear_wrapper_test')
    run.writer = runpy.run_path(str(run.program / 'tool_dirs/save_record.py'), run_name='_clear_writer_test')
    return run


def seed(run, name='initial'):
    path = run.program / f'_tmp_record_{name}.json'
    dump(path, dict(question='Synthetic ' + name, hexagram=dict(name='Synthetic', symbol='T', upper='U', lower='L'),
        changed_hexagram=None, changing_lines=[], interpretation_summary='Synthetic cultural text',
        five_hexagram_synthesis='Synthetic', advice_summary='Synthetic', topic_keyword='SYNTHETIC', advice_gist='Synthetic context'))
    return run.writer['save'](run.program, path, session_id=run.session_id, memory_enabled=True, now=None, operation_id=name)


def invoke(run, **overrides):
    kwargs = dict(agents_dir=run.agents_dir, session_id=run.session_id, trace_id=run.trace_id,
                  question_id=run.question_id, memory_enabled=True)
    kwargs.update(overrides)
    return run.wrapper['clear_from_engine'](run.program, run.cache, **kwargs)


def contents(run):
    result = {}
    for directory in ('yijing_history', 'yijing_memory'):
        for path in (run.program / directory).glob('*.json'):
            if not path.name.startswith('.'):
                result[path.relative_to(run.program).as_posix()] = path.read_bytes()
    return result


def confirmations(run):
    audit = json.loads((run.program / 'yijing_history/.audit_log.json').read_bytes())
    return [row for row in audit if row.get('event_type') == 'confirm']


def test_ordinary_history_read_has_no_confirmation_gate(tmp_path, package):
    run = native(tmp_path, package, enter_confirm=False)
    described = host.engine('lib.aisop_parse').describe_function('ViewHistory', run.functions['ViewHistory'])
    assert described['gate_sources'] == []
    payload = _payload('ViewHistory', done=('step1', 'step2', 'step3'), next_hint='endNode',
        output=dict(history_list=[], selected_detail=None, clear_requested=False, storage_snapshot_status='success', storage_maintenance_result=None),
        user_messages=['SYNTHETIC：历史列表为空。'], user_message=dict(has=True,
            items=[dict(step='step2', kind='content', what='history list')], not_applicable=[], none_reason=None))
    result = run.core.commit(run.cache, 'ViewHistory', json.dumps(payload, ensure_ascii=False))
    assert result['status'] == 'COMMITTED', result
    assert not json.loads((run.cache / '_index.json').read_bytes())['gate']['history']


def test_native_approve_is_single_use_and_new_gate_can_clear_later_data(tmp_path, package):
    run = answered(native(tmp_path, package))
    seed(run)
    result = invoke(run)
    assert result['clear_status'] == 'success' and result['records_deleted'] == 1
    assert result['clear_decision']['mode'] == 'engine_gate_consistency'
    assert len(confirmations(run)) == 1
    seed(run, 'later')
    before = contents(run)
    replay = invoke(run)
    assert replay['idempotent_replay'] and replay['records_deleted'] == 1
    assert contents(run) == before and len(confirmations(run)) == 1
    newer = answered(native(tmp_path, package, session_id='another-session'))
    result = invoke(newer)
    assert result['clear_status'] == 'success' and not result['idempotent_replay']
    assert result['records_deleted'] == 1 and len(confirmations(newer)) == 2
    assert json.loads((run.program / 'yijing_memory/recent_episodes.json').read_bytes()) == []


def test_native_cancel_routes_to_audit_only_and_replay_does_not_duplicate_it(tmp_path, package):
    run = answered(native(tmp_path, package), 'cancel')
    seed(run)
    before = contents(run)
    result = invoke(run)
    assert result['clear_status'] == 'cancelled' and result['confirmation_response'] == 'reject'
    assert not result['memory_modified'] and result['records_deleted'] == 0
    assert contents(run) == before and len(confirmations(run)) == 1
    assert invoke(run)['idempotent_replay']
    assert contents(run) == before and len(confirmations(run)) == 1


def test_noncanonical_execute_reject_gate_never_authorizes_clear(tmp_path, package):
    run = answered(native(tmp_path, package), 'reject', reject_as_execute=True)
    seed(run)
    before = contents(run)
    gate = json.loads((run.cache / ('_gate.' + run.question_id + '.json')).read_bytes())
    assert gate['resolution_kind'] == 'chosen' and gate['chosen_intent'] == 'reject'
    with pytest.raises(Exception, match='CLEAR_GATE_RESPONSE_NOT_AUTHORIZED'):
        invoke(run)
    assert contents(run) == before and not confirmations(run)


def test_native_approve_with_memory_disabled_preserves_existing_memory(tmp_path, package):
    run = answered(native(tmp_path, package), memory_enabled=False)
    seed(run)
    before = {name: raw for name, raw in contents(run).items() if name.startswith('yijing_memory/')}
    result = invoke(run, memory_enabled=False)
    assert result['records_deleted'] == 1 and not result['memory_modified']
    after = {name: raw for name, raw in contents(run).items() if name.startswith('yijing_memory/')}
    assert after == before and len(confirmations(run)) == 1


def test_new_gate_after_committed_pending_is_not_mistaken_for_old_replay(tmp_path, package, monkeypatch):
    run = answered(native(tmp_path, package))
    seed(run)
    old_record = next(raw for name, raw in contents(run).items() if name.startswith('yijing_history/'))
    decision = run.wrapper['_decision'](run.program, run.cache, run.session_id, run.trace_id, run.question_id, True, run.agents_dir)[2]
    globals_ = run.writer['clear_history'].__globals__
    original = globals_['_atomic_write']

    def fail_after_commit_marker(path, raw):
        value = json.loads(raw)
        original(path, raw)
        if path.name == 'pending.json' and value.get('kind') == 'clear' and value.get('phase') == 'committed':
            raise OSError('SYNTHETIC_COMMITTED_CLEAR_PENDING')

    monkeypatch.setitem(globals_, '_atomic_write', fail_after_commit_marker)
    with pytest.raises(OSError):
        run.writer['clear_history'](run.program, session_id=run.session_id, confirmed=False,
            confirmation_response='approve', memory_enabled=True, clear_decision=decision)
    monkeypatch.setitem(globals_, '_atomic_write', original)
    assert (run.program / 'yijing_history' / run.writer['STATE_DIR'] / 'pending.json').is_file()
    # Synthetic concurrent post-commit data; do not use save(), which would itself recover.
    (run.program / 'yijing_history/later.json').write_bytes(old_record)
    newer = answered(native(tmp_path, package, session_id='new-pending-session'))
    result = invoke(newer)
    assert result['clear_status'] == 'success' and not result['idempotent_replay']
    assert result['records_deleted'] == 1 and result['clear_decision']['decision_key'] != decision['decision_key']
    assert len(confirmations(newer)) == 2
    assert not (run.program / 'yijing_history/later.json').exists()


@pytest.mark.parametrize('field', ['session', 'trace', 'question', 'current', 'actor', 'delivery', 'ledger', 'source', 'memory', 'agents', 'program', 'visit_bool', 'memory_int'])
def test_wrong_or_unknown_gate_scope_never_calls_clear(tmp_path, package, field):
    run = answered(native(tmp_path, package))
    seed(run)
    before = contents(run)
    kwargs = {}
    if field == 'agents':
        other = tmp_path / 'other_agents'
        other.mkdir()
        kwargs['agents_dir'] = other
    elif field == 'memory_int':
        kwargs['memory_enabled'] = 1
    elif field in ('session', 'trace', 'question', 'memory'):
        kwargs = {dict(session='session_id', trace='trace_id', question='question_id', memory='memory_enabled')[field]:
                  False if field == 'memory' else 'q999-deadbeef' if field == 'question' else 'other'}
    else:
        path = run.cache / ('_index.json' if field in ('current', 'source', 'program') else '_evidence.json' if field == 'ledger' else '_gate.' + run.question_id + '.json')
        value = json.loads(path.read_bytes())
        if field == 'current':
            value['current']['name'] = 'ViewHistory'
        elif field == 'source':
            value['nodes']['ConfirmClearHistory']['cache_sha256'] = '0' * 64
        elif field == 'program':
            value['program']['entry_path'] = str(tmp_path / 'other/main.aisop.json')
        elif field == 'actor':
            value['answered_by'] = 'model'
        elif field == 'delivery':
            value['delivered_at'] = None
        elif field == 'visit_bool':
            value['visit'] = True
        else:
            value[:] = [row for row in value if row.get('kind') != 'gate_answer']
        dump(path, value)
    with pytest.raises(Exception):
        invoke(run, **kwargs)
    assert contents(run) == before and not confirmations(run)


@pytest.mark.parametrize('phase', ['prepared', 'committed'])
def test_gate_decision_consumption_recovers_with_the_clear_transaction(tmp_path, package, monkeypatch, phase):
    run = answered(native(tmp_path, package))
    seed(run)
    decision = run.wrapper['_decision'](run.program, run.cache, run.session_id, run.trace_id, run.question_id, True, run.agents_dir)[2]
    globals_ = run.writer['clear_history'].__globals__
    original = globals_['_atomic_write']
    tripped = False

    def fail_marker(path, raw):
        nonlocal tripped
        value = json.loads(raw)
        if path.name == 'pending.json' and value.get('kind') == 'clear' and value.get('phase') == 'committed' and not tripped:
            tripped = True
            if phase == 'committed':
                original(path, raw)
            raise OSError('SYNTHETIC_CLEAR_MARKER_FAILURE')
        return original(path, raw)

    monkeypatch.setitem(globals_, '_atomic_write', fail_marker)
    with pytest.raises(OSError):
        run.writer['clear_history'](run.program, session_id=run.session_id, confirmed=False,
            confirmation_response='approve', memory_enabled=True, clear_decision=decision)
    monkeypatch.setitem(globals_, '_atomic_write', original)
    recovery = run.writer['recover_storage'](run.program)
    assert recovery['complete'] and recovery['phase'] == phase and not recovery['pending_remaining']
    if phase == 'committed':
        seed(run, 'after_commit')
        before = contents(run)
        assert invoke(run)['idempotent_replay']
        assert contents(run) == before
    else:
        assert not confirmations(run)
        assert invoke(run)['clear_status'] == 'success'
    assert len(confirmations(run)) == 1


@pytest.mark.parametrize('change', ['binding', 'choice', 'memory'])
def test_same_consumed_gate_with_changed_binding_is_rejected(tmp_path, package, change):
    run = answered(native(tmp_path, package))
    seed(run)
    result = invoke(run)
    seed(run, 'later')
    before = contents(run)
    changed = dict(result['clear_decision'])
    response, enabled = 'approve', True
    if change == 'binding':
        changed['binding_sha256'] = '0' * 64
    elif change == 'choice':
        response = changed['response'] = 'reject'
    else:
        enabled = changed['memory_enabled'] = False
    with pytest.raises(Exception, match='CLEAR_DECISION_CONFLICT'):
        run.writer['clear_history'](run.program, session_id=run.session_id, confirmed=False,
            confirmation_response=response, memory_enabled=enabled, clear_decision=changed)
    assert contents(run) == before and len(confirmations(run)) == 1


def test_program_wrapper_cli_does_not_accept_a_bare_approve(tmp_path, package):
    run = answered(native(tmp_path, package))
    seed(run)
    before = contents(run)
    assert run.wrapper['main'](['--program-dir', str(run.program), '--cache-dir', str(run.cache),
        '--agents-dir', str(run.agents_dir),
        '--session-id', run.session_id, '--trace-id', run.trace_id, '--question-id', run.question_id,
        '--confirmation-response', 'approve']) == 2
    assert contents(run) == before and not confirmations(run)


def test_proof_change_between_validation_and_writer_call_preserves_data(tmp_path, package, monkeypatch):
    run = answered(native(tmp_path, package))
    seed(run)
    before = contents(run)
    module = run.wrapper['clear_from_engine'].__globals__['runpy']
    original = module.run_path

    def change_proof(path, **kwargs):
        namespace = original(path, **kwargs)
        gate = run.cache / ('_gate.' + run.question_id + '.json')
        value = json.loads(gate.read_bytes())
        value['answered_at'] = None
        dump(gate, value)
        return namespace

    monkeypatch.setattr(module, 'run_path', change_proof)
    with pytest.raises(Exception, match='CLEAR_GATE_CHANGED_BEFORE_WRITE'):
        invoke(run)
    assert contents(run) == before and not confirmations(run)


def test_foreign_hardlink_gate_is_not_selected_authority(tmp_path, package):
    run = answered(native(tmp_path, package))
    seed(run)
    before = contents(run)
    path = run.cache / ('_gate.' + run.question_id + '.json')
    other = tmp_path / 'foreign-gate.json'
    other.write_bytes(path.read_bytes())
    path.unlink()
    os.link(other, path)
    with pytest.raises(Exception, match='CLEAR_GATE_FILE_INVALID'):
        invoke(run)
    assert contents(run) == before and not confirmations(run)
