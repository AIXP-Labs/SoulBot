"""Read-only PLAN projection versus the existing real write boundary."""
import copy
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOLS = Path(os.environ.get('ENGINE_PROJECTION_TOOLS', str(
    ROOT / 'examples/simple/Soul_Agent/soulrun_aiap/python_tools')))
sys.path.insert(0, str(TOOLS))
import resume_plan as plans  # noqa: E402
from tests.test_aisop.test_execute_engine_engine_step_plans import workspace  # noqa: E402,F401

spec = importlib.util.spec_from_file_location('projection_gate', TOOLS / 'human_intent_gate.py')
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def index_fixture(node='Start', mode='inline'):
    return dict(engine_version='6.21.22', trace_id='projection-trace', status='in_progress',
        pipeline_state='RUNNING', user_language='zh', current_node=node,
        nodes_in_path=[node], nodes_status={},
        dispatch_plan={node: {'execute_mode': mode}},
        resume_ticket=dict(ticket_id='ticket-projection', status='READY', entry_node=node,
            trace_id='projection-trace', provenance_owner='human_intent_gate',
            selected_intent='Only complete the authorized remaining work.'))


def projection(index):
    return gate.build_resume_projection(index)['expected_resume_plan']


@pytest.mark.parametrize('language,label', [('zh', '中文'), ('en', 'English'),
    ('ja', '日本語'), ('ko', '한국어')])
@pytest.mark.parametrize('node', ['Start', 'generate.ApplyFixes__at__Generate2', 'CastHexagram__visit__2'])
def test_projection_is_pure_and_writer_uses_same_expected(node, language, label, monkeypatch):
    index = index_fixture(node)
    index['user_language'] = language
    before = copy.deepcopy(index)
    with monkeypatch.context() as m:
        def forbidden(*args, **kwargs):
            pytest.fail('read-only projection called a writer/random source')
        m.setattr(plans.secrets, 'token_hex', forbidden)
        m.setattr(plans, 'atomic_write_json', forbidden)
        value = projection(index)
        assert value == projection(index)
    assert index == before
    assert value['state'] == 'AVAILABLE'
    assert value['plan']['User_Language'] == label
    event = plans.append_resume_plan_event(index, value['plan'])
    assert event['plan'] == value['plan']
    snapshot = copy.deepcopy(index)
    assert projection(index)['state'] == 'EXISTING_ATTEMPT'
    assert index == snapshot


def test_current_catalog_over_ticket_snapshot_without_mutation():
    index = index_fixture()
    index['execution_strategy'] = 'outer_jit_subflow_v1'
    index['nodes_in_path'] = ['Start', 'NLU', 'ShowHelp']
    index['outer_workflow_catalog'] = {'logical_node_count': 3, 'nodes': [
        {'occurrence_id': n, 'logical_node_id': n, 'ordinal': i, 'visit': 1}
        for i, n in enumerate(index['nodes_in_path'], 1)]}
    index['resume_ticket']['resume_plan_fields'] = plans.build_resume_plan(
        'Start', 'inline', 'inline_planned', total=6, user_language='zh', engine_version='6.21.22')
    before = copy.deepcopy(index)
    value = projection(index)
    assert value['state'] == 'AVAILABLE' and value['plan']['total'] == 3
    assert index == before and index['resume_ticket']['resume_plan_fields']['total'] == 6


def test_ticket_entry_is_not_current_terminal_node():
    index = index_fixture('Generate2')
    index.update(current_node='ModifyStep', nodes_status={'ModifyStep': {'status': 'PASS', 'completed': True}})
    assert projection(index)['node'] == 'Generate2'
    assert projection(index)['state'] == 'AVAILABLE'


@pytest.mark.parametrize('kind', ['gate', 'pending', 'frozen'])
def test_waiting_never_projects_an_executable_plan(kind):
    index = index_fixture()
    if kind == 'pending':
        index['pending_human_choice'] = {'status': 'WAITING_USER', 'public_prompt': 'exact menu'}
    else:
        index['human_doubt_gate'] = {'state': 'WAITING_USER'} if kind == 'gate' else {'execution_frozen': True}
    before = copy.deepcopy(index)
    assert projection(index)['state'] == 'WAITING_USER_MENU_ONLY'
    assert projection(index)['plan'] is None and index == before


@pytest.mark.parametrize('status', ['completed', 'failed', 'abandoned', 'cancelled'])
def test_terminal_run_never_revives_a_ready_ticket(status):
    index = index_fixture()
    index['status'] = status
    assert projection(index)['state'] == 'UNAVAILABLE'
    assert projection(index)['plan'] is None


@pytest.mark.parametrize('with_id', [False, True])
def test_agent_uses_identity_owner_not_inline_submission(with_id):
    index = index_fixture(mode='agent')
    if with_id:
        index['dispatch_plan']['Start']['expected_agent_id'] = 'auto-12345678'
    result = projection(index)
    assert result['state'] == 'IDENTITY_WRITER_REQUIRED'
    assert result['plan'] is None
    assert result['next_operation']['tool'] == 'agent_id_generator.py'


@pytest.mark.parametrize('case', ['wrong_trace', 'retired', 'no_ticket', 'ambiguous', 'prohibited', 'terminal_node'])
def test_unavailable_does_not_guess_authority(case):
    index = index_fixture()
    if case == 'wrong_trace':
        index['resume_ticket']['trace_id'] = 'other'
    elif case == 'retired':
        index['resume_ticket']['status'] = 'RETIRED'
    elif case == 'no_ticket':
        del index['resume_ticket']
    elif case == 'ambiguous':
        index['checkpoint_resume_ticket'] = {**index['resume_ticket'], 'entry_node': 'NLU', 'ticket_id': 'other'}
    elif case == 'prohibited':
        index['resume_prohibited'] = True
    else:
        index['nodes_status']['Start'] = {'status': 'PASS', 'completed': True}
    before = copy.deepcopy(index)
    value = projection(index)
    assert value['state'] == 'UNAVAILABLE' and value['plan'] is None
    assert value['reasons'] and index == before


def test_bootstrap_cannot_omit_required_setup_claim():
    index = index_fixture()
    index['resume_ticket']['route_selection'] = True
    value = projection(index)
    assert value['state'] == 'BOOTSTRAP_REQUIRED' and value['plan'] is None


def test_read_cli_does_not_create_a_missing_cache(tmp_path):
    missing = tmp_path / 'absent'
    result = subprocess.run([sys.executable, '-B', '-X', 'utf8', str(TOOLS / 'human_intent_gate.py'),
        '--cache-dir', str(missing), '--inspect'], capture_output=True, text=True, encoding='utf-8')
    assert not missing.exists()
    if result.returncode == 0:
        assert json.loads(result.stdout)['resume_projection']['expected_resume_plan']['plan'] is None


@pytest.mark.parametrize('language', ['zh', 'en'])
def test_real_inspect_then_real_writer_first_submission(tmp_path, language):
    from tests.test_aisop.test_execute_engine_cli_reference import continuation_cache
    cache = continuation_cache(tmp_path, language)
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in cache.iterdir() if p.is_file()}
    result = subprocess.run([sys.executable, '-B', '-X', 'utf8', str(TOOLS / 'human_intent_gate.py'),
        '--cache-dir', str(cache), '--inspect'], capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stdout + result.stderr
    value = json.loads(result.stdout)['resume_projection']['expected_resume_plan']
    assert value['state'] == 'AVAILABLE'
    assert before == {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in cache.iterdir() if p.is_file()}
    payload = tmp_path / 'plan.json'
    payload.write_text(json.dumps(value['plan'], ensure_ascii=False), encoding='utf-8')
    write = subprocess.run([sys.executable, '-B', '-X', 'utf8', str(TOOLS / 'agent_update_index.py'),
        '--cache_dir', str(cache), '--persist-resume-attempt-plan', '--plan-file', str(payload)],
        capture_output=True, text=True, encoding='utf-8')
    assert write.returncode == 0, write.stdout + write.stderr
    assert json.loads(write.stdout)['event']['plan'] == value['plan']


@pytest.mark.parametrize('mode', ['normal', 'node', 'lite'])
def test_setup_states_use_real_begin_governance_and_claim(workspace, mode):  # noqa: F811
    from tests.test_aisop.test_execute_engine_selection_projection import (
        selected_index, admit, write_index, read_index, update, SETUP, claim_payload)
    cache, _, _ = workspace
    write_index(cache, selected_index(mode))
    assert projection(read_index(cache))['state'] == 'BOOTSTRAP_REQUIRED'
    admit(workspace)
    assert update.begin_engine_step(cache, SETUP)['status'] == 'ok'
    index = read_index(cache)
    assert plans._route_selection_bootstrap_error(
        index, 'Start', index['resume_ticket'], require_setup_claim=False) is None
    assert projection(index)['state'] == 'BOOTSTRAP_REQUIRED'
    assert update.append_render_claim(cache, claim_payload(SETUP))['status'] == 'ok'
    result = projection(read_index(cache))
    assert result['state'] == ('IDENTITY_WRITER_REQUIRED' if mode == 'node' else 'AVAILABLE')
    if mode != 'node':
        assert update.persist_resume_attempt_plan(cache, result['plan'])['status'] == 'ok'


@pytest.mark.parametrize('change', ['retire', 'pause', 'language', 'dispatch', 'terminal'])
def test_query_is_not_a_lease_for_later_locked_submission(tmp_path, change):
    from tests.test_aisop.test_execute_engine_cli_reference import continuation_cache
    cache = continuation_cache(tmp_path, 'en')
    path = cache / '_index.json'
    index = json.loads(path.read_bytes())
    plan = projection(index)['plan']
    if change == 'retire':
        index['resume_ticket']['status'] = 'RETIRED'
    elif change == 'pause':
        index['human_doubt_gate']['execution_frozen'] = True
    elif change == 'language':
        index['user_language'] = 'zh'
    elif change == 'dispatch':
        index['dispatch_plan'] = {'Start': {'execute_mode': 'agent', 'expected_agent_id': 'auto-other'}}
    else:
        index['nodes_status']['Start'] = {'status': 'PASS', 'completed': True}
    before = json.dumps(index).encode()
    path.write_bytes(before)
    file = tmp_path / 'stale.json'
    file.write_text(json.dumps(plan), encoding='utf-8')
    result = subprocess.run([sys.executable, '-B', '-X', 'utf8', str(TOOLS / 'agent_update_index.py'),
        '--cache_dir', str(cache), '--persist-resume-attempt-plan', '--plan-file', str(file)],
        capture_output=True, text=True, encoding='utf-8')
    assert result.returncode != 0 and path.read_bytes() == before


@pytest.mark.parametrize('body', ['[]', 'null', '42', '{broken'])
def test_inspect_bad_index_is_structured_error_not_mutation(tmp_path, body):
    file = tmp_path / '_index.json'
    file.write_text(body, encoding='utf-8')
    before = file.read_bytes()
    result = subprocess.run([sys.executable, '-B', '-X', 'utf8', str(TOOLS / 'human_intent_gate.py'),
        '--cache-dir', str(tmp_path), '--inspect'], capture_output=True, text=True, encoding='utf-8')
    value = json.loads(result.stdout)
    assert value['status'] == 'error' or value['resume_projection']['expected_resume_plan']['state'] == 'UNAVAILABLE'
    assert file.read_bytes() == before


def test_transport_then_terminal_continuation_never_replays_terminal_business():
    index = index_fixture()
    del index['resume_ticket']
    index['recovery_observation'] = {'resumed_from_crash': True, 'provenance_owner': 'checkpoint_recovery',
        'resume_entry_node': 'Start', 'recovery_point_id': 'recovery-1'}
    value = projection(index)
    assert value['state'] == 'AVAILABLE' and value['source']['source_kind'] == 'transport_recovery'
    plans.append_resume_plan_event(index, value['plan'])
    assert projection(index)['state'] == 'EXISTING_ATTEMPT'
    index.pop('active_resume_attempt')
    index['nodes_status']['Start']['status'] = 'PASS'
    index['recovery_observation'] = {'resumed_from_crash': True, 'provenance_owner': 'checkpoint_recovery',
        'resume_entry_node': 'Router.execution-summary', 'recovery_scope': 'terminal_cache'}
    assert projection(index)['state'] == 'TERMINAL_CONTINUATION'
    assert projection(index)['plan'] is None


def test_visit_keeps_logical_coordinate_and_original_plan():
    node = 'CastHexagram__visit__2'
    index = index_fixture(node)
    index['execution_strategy'] = 'outer_jit_subflow_v1'
    index['outer_workflow_catalog'] = {'logical_node_count': 6, 'nodes': [
        {'occurrence_id': 'CastHexagram', 'ordinal': 3}]}
    index['nodes_status'][node] = {'next_node_plan': {'original': 'immutable'}}
    result = projection(index)
    assert (result['plan']['position'], result['plan']['total'], result['plan']['visit']) == (3, 6, 2)
    plans.append_resume_plan_event(index, result['plan'])
    assert index['nodes_status'][node]['next_node_plan'] == {'original': 'immutable'}


@pytest.mark.parametrize('version', ['6.19.14', '6.19.15', '6.19.16', '6.22.0'])
def test_versioned_plan_fields_are_unchanged(version):
    index = index_fixture()
    index['engine_version'] = version
    value = projection(index)
    assert value['plan'] == plans.build_index_plan(index, 'Start', 'inline', 'inline_planned')
    if version in {'6.19.14', '6.19.15'}:
        assert value['plan']['thought_must_use_user_language'] == 'yes'
    else:
        assert 'thought_must_use_user_language' not in value['plan']


def test_malformed_legacy_attempt_does_not_crash_inspection():
    index = index_fixture()
    index['engine_version'] = '6.19.14'
    index['active_resume_attempt'] = {'status': 'PERSISTED'}
    assert projection(index)['state'] == 'AVAILABLE'


def run_cli(tool, *args):
    return subprocess.run([sys.executable, '-B', '-X', 'utf8', str(TOOLS / tool), *args],
        capture_output=True, text=True, encoding='utf-8', timeout=30)


@pytest.mark.parametrize('case', ['question', 'label', 'free_form', 'aliases', 'indexes', 'cancel', 'recommendation', 'json'])
def test_error_carries_owner_help_without_repair_or_new_writes(tmp_path, case):
    from tests.test_aisop.test_execute_engine_cli_reference import input_choice
    from tests.test_aisop.test_execute_engine_human_resume import prepared_cache
    _, cache = prepared_cache(tmp_path)
    path = cache / '_index.json'
    index = json.loads(path.read_bytes())
    index.update(engine_version='6.22.0', user_language='zh')
    path.write_text(json.dumps(index), encoding='utf-8')
    payload = input_choice()
    if case == 'question':
        payload['question'] += ' Changed'
    elif case == 'label':
        payload['options'][0]['label'] = 'missing label'
    elif case == 'free_form':
        payload['public_prompt'] = payload['public_prompt'].replace('具体要求', '')
    elif case == 'aliases':
        payload['options'][0]['aliases'] = ['AIAP', 'aiap']
    elif case == 'indexes':
        payload['options'][0]['index'] = 7
    elif case == 'cancel':
        payload['options'][0]['kind'] = 'cancel'
    elif case == 'recommendation':
        payload['recommendation'] = dict(index=1, rationale='reason', binding=True)
    body = '{broken' if case == 'json' else json.dumps(payload, ensure_ascii=False)
    file = tmp_path / 'input.json'
    file.write_text(body, encoding='utf-8')
    before = path.read_bytes()
    result = run_cli('human_intent_gate.py', '--cache-dir', str(cache), '--pause-with-choice', str(file))
    assert result.returncode == 1
    value = json.loads(result.stdout)
    assert value['status'] == 'error' and value['errors']
    help_result = run_cli('human_intent_gate.py', '--help')
    reference = json.loads(help_result.stdout.split('INPUT_CONTRACT_JSON:\n', 1)[1])
    assert value['input_reference'] == reference
    assert path.read_bytes() == before and file.read_text(encoding='utf-8') == body
    assert 'options' not in value and 'public_prompt' not in value
    if case != 'json':
        direct = gate.pause_with_choice(cache, copy.deepcopy(payload))
        assert value['errors'] == direct['errors']


@pytest.mark.parametrize('language', ['zh', 'en'])
def test_success_and_exact_menu_stdout_have_no_help(tmp_path, language):
    from tests.test_aisop.test_execute_engine_cli_reference import input_choice
    from tests.test_aisop.test_execute_engine_human_resume import prepared_cache
    _, cache = prepared_cache(tmp_path)
    path = cache / '_index.json'
    index = json.loads(path.read_bytes())
    index.update(engine_version='6.22.0', user_language=language)
    path.write_text(json.dumps(index), encoding='utf-8')
    payload = input_choice(language)
    file = tmp_path / 'valid.json'
    file.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    result = run_cli('human_intent_gate.py', '--cache-dir', str(cache), '--pause-with-choice', str(file))
    assert result.returncode == 0, result.stdout
    assert 'input_reference' not in json.loads(result.stdout)
    result = run_cli('human_intent_gate.py', '--cache-dir', str(cache), '--emit-prompt')
    assert result.returncode == 0 and result.stdout == payload['public_prompt']


@pytest.mark.parametrize('body', ['{}', '[]', '{broken'])
def test_resume_rejection_points_to_query_not_a_fabricated_plan(tmp_path, body):
    from tests.test_aisop.test_execute_engine_cli_reference import continuation_cache
    cache = continuation_cache(tmp_path, 'en')
    before = (cache / '_index.json').read_bytes()
    file = tmp_path / 'bad-plan.json'
    file.write_text(body, encoding='utf-8')
    result = run_cli('agent_update_index.py', '--cache_dir', str(cache),
        '--persist-resume-attempt-plan', '--plan-file', str(file))
    value = json.loads(result.stdout)
    assert result.returncode in {1, 2} and value['errors']
    assert 'expected_resume_plan' in value['input_reference']['source']
    assert 'plan' not in value['input_reference']
    assert before == (cache / '_index.json').read_bytes()


@pytest.mark.parametrize('case', ['package', 'label', 'aliases'])
def test_router_errors_keep_validation_and_only_existing_snapshot_effect(tmp_path, case):
    from tests.test_aisop.test_execute_engine_router_selection_resume import prepared_router_cache, choice_payload
    cache, bindings = prepared_router_cache(tmp_path, engine_version='6.22.0')
    payload = choice_payload(bindings, engine_version='6.22.0')
    payload.pop('pause_scope')
    for option in payload['options']:
        binding = option.pop('route_binding', None)
        if binding:
            option['package_name'] = binding['package_name']
    if case == 'package':
        payload['options'][0]['package_name'] = 'not-in-catalog'
    elif case == 'label':
        payload['options'][0]['label'] = 'missing'
    else:
        payload['options'][0]['aliases'] = ['AIAP', 'aiap']
    file = tmp_path / 'router-input.json'
    file.write_text(json.dumps(payload), encoding='utf-8')
    result = run_cli('human_intent_gate.py', '--cache-dir', str(cache), '--pause-router-selection', str(file))
    value = json.loads(result.stdout)
    assert result.returncode == 1 and 'input_reference' in value
    index = json.loads((cache / '_index.json').read_bytes())
    assert not index.get('resume_ticket')
    assert (index.get('pending_human_choice') or {}).get('status') != 'WAITING_USER'
    direct = gate.pause_router_selection(cache, copy.deepcopy(payload))
    assert value['errors'] == direct['errors']
