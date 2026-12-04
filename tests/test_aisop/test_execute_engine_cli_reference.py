"""CLI-owned input references must match real parsers and write validators."""
import json
import os
import subprocess
import sys
from copy import deepcopy

import pytest

from tests.test_aisop.test_execute_engine_outer_jit import CREATOR, CREATOR_OUTER_NODES, TOOLS, load_tool, write_index


def cli(tool, *args, cwd):
    return subprocess.run([sys.executable, '-B', '-X', 'utf8', str(TOOLS / tool), *args],
                          cwd=cwd, capture_output=True, text=True, encoding='utf-8',
                          env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}, timeout=30)


@pytest.mark.parametrize('tool', ['generate_dispatch_plan.py', 'agent_write_node_cache.py',
                                 'agent_update_index.py', 'user_gate_audit.py'])
def test_help_is_read_only_and_needs_no_cache(tool, tmp_path):
    (tmp_path / 'sentinel').write_bytes(b'unchanged')
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    result = cli(tool, '--help', cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    assert '--cache_dir' in result.stdout


def reference(tool, tmp_path):
    result = cli(tool, '--help', cwd=tmp_path)
    assert result.returncode == 0
    return json.loads(result.stdout.split('INPUT_CONTRACT_JSON:\n', 1)[1])


def test_node_help_types_are_from_the_writer_schema(tmp_path):
    value = reference('agent_write_node_cache.py', tmp_path)
    schema = json.loads((TOOLS / 'schemas/node_cache.schema.json').read_bytes())
    assert value['required'] == schema['required']
    for key in schema['required']:
        assert value['properties'][key] == schema['properties'][key]
    assert value['properties']['output']['type'] == 'string'
    assert 'steps_done' in value['required'] and 'steps_remaining' in value['required']


def test_terminal_help_uses_validator_constants_not_aliases(tmp_path):
    value = reference('agent_update_index.py', tmp_path)
    module = load_tool('cli_ref_update', 'agent_update_index.py')
    assert set(value['execution_metrics']) == module._REQUIRED_EXECUTION_METRICS
    assert set(value['dispatch_accounting']) == module._REQUIRED_DISPATCH_ACCOUNTING
    assert set(value['per_node_summary']) == module._REQUIRED_PER_NODE_SUMMARY
    assert {'material_action', 'material_result'} <= set(value['per_node_summary'])
    assert 'action' not in value['per_node_summary']


@pytest.mark.parametrize('policy', ['normal_inline', 'declared'])
def test_documented_outer_jit_command_really_persists_without_start(tmp_path, policy):
    value = reference('generate_dispatch_plan.py', tmp_path)
    assert value['path_spec'] == {'outer_nodes_in_path': ['<selected outer node>']}
    cache = tmp_path / 'cache'
    cache.mkdir()
    write_index(cache, CREATOR, aiap_name='soulbot_aiap_creator_evolution', engine_version='6.21.20')
    spec = tmp_path / 'path.json'
    spec.write_text(json.dumps({'outer_nodes_in_path': CREATOR_OUTER_NODES}), encoding='utf-8')
    args = [a.replace('<entry>', str(CREATOR)).replace('<cache>', str(cache))
             .replace('<path.json>', str(spec)).replace('<policy>', policy) for a in value['argv']]
    result = cli('generate_dispatch_plan.py', *args, cwd=tmp_path)
    assert result.returncode == 0, (result.stdout, result.stderr)
    index = json.loads((cache / '_index.json').read_bytes())
    assert index['nodes_in_path'] == CREATOR_OUTER_NODES
    assert index['selected_outer_occurrences'] == []
    assert not index.get('current_node')


@pytest.mark.parametrize('flag', ['--dispatch-mode', '--selected-path'])
def test_unknown_arguments_still_fail_without_writes(tmp_path, flag):
    result = cli('generate_dispatch_plan.py', '--entry_path=x', '--cache_dir=x', flag, 'x', cwd=tmp_path)
    assert result.returncode == 2 and 'unrecognized arguments' in result.stderr
    assert not list(tmp_path.iterdir())


def test_prior_wrong_path_spec_still_rejected(tmp_path):
    spec = tmp_path / 'path.json'
    spec.write_text('{"nodes_in_path":["Start"]}', encoding='utf-8')
    result = cli('generate_dispatch_plan.py', '--entry_path=x', '--cache_dir=x',
                 '--outer-jit-init', '--path-spec-file', str(spec), cwd=tmp_path)
    assert result.returncode == 3 and 'PATH_SPEC_OUTER_NODES_INVALID' in result.stdout
    assert not (tmp_path / 'x').exists()


def test_user_gate_help_documents_all_required_arguments(tmp_path):
    text = cli('user_gate_audit.py', '--help', cwd=tmp_path).stdout
    for flag in ['--cache_dir', '--aiap', '--node', '--entry_path', '--enforce']:
        assert flag in text


def test_engine_allows_bounded_help_before_guessing():
    engine = TOOLS.parent
    runtime = json.loads((engine / 'runtime_contract.json').read_bytes())
    assert 'once' in runtime['authority']['cli_argument_reference']
    normal = (engine / 'normal_engine.aisop.json').read_text(encoding='utf-8')
    assert 'except one correction after an actual argument error' not in normal
    assert 'cli_argument_reference' in normal


def test_resume_reference_uses_real_versioned_keys(tmp_path):
    module = load_tool('resume_reference_update', 'agent_update_index.py')
    value = reference('agent_update_index.py', tmp_path)['resume_plan']
    for key, fields in [('base', module._PLAN_BASE_KEYS),
                        ('since_6.19.15', module._PLAN_V6_19_15_KEYS),
                        ('since_6.19.16_replaces_6.19.15', module._PLAN_V6_19_16_KEYS),
                        ('optional_since_6.21.14', module._PLAN_V6_21_14_OPTIONAL_KEYS)]:
        assert set(value[key]) == fields
    assert '--persist-resume-attempt-plan --plan-file' in value['transport']
    assert '--derive-plan is fresh-only' in value['rules']
    assert 'resume_plan_fields' in value['source']
    assert 'non-empty object' in reference('agent_update_index.py', tmp_path)['execution_depth_metric']


def test_gate_help_has_owner_constants_and_no_cache_writes(tmp_path):
    from tests.test_aisop.test_execute_engine_human_resume import gate
    sentinel = tmp_path / 'sentinel'
    sentinel.write_bytes(b'unchanged')
    value = reference('human_intent_gate.py', tmp_path)
    assert set(value['option_kinds']) == gate._ALLOWED_OPTION_KINDS
    assert value['free_form_phrases'] == list(gate._FREE_FORM_PHRASES)
    assert value['output_envelope_version'] == gate.HUMAN_OUTPUT_ENVELOPE_VERSION
    assert value['public_prefix'] == gate._PUBLIC_PREFIX
    assert value['footer_zh'] == gate.human_output_v5_footer('zh')
    assert value['footer_en'] == gate.human_output_v5_footer('en')
    assert '--cache-dir' in value['transport']
    assert 'omit route_binding' in value['router']
    assert list(tmp_path.iterdir()) == [sentinel]
    assert sentinel.read_bytes() == b'unchanged'


def input_choice(language='zh'):
    from tests.test_aisop.test_execute_engine_human_resume import gate
    question = '🤖 如何继续？' if language == 'zh' else '🤖 How should we continue?'
    labels = ['继续', '取消'] if language == 'zh' else ['Continue', 'Cancel']
    body = question + '\n' + '\n'.join(f'{n}. {label}' for n, label in enumerate(labels, 1))
    body += '\n具体要求' if language == 'zh' else '\nYou may give an exact free-form request.'
    return dict(question=question, public_prompt=gate._PUBLIC_PREFIX + body + gate.human_output_v5_footer(language),
                output_envelope_version=gate.HUMAN_OUTPUT_ENVELOPE_VERSION,
                options=[dict(index=n, kind=kind, label=label, intent=kind)
                         for n, (kind, label) in enumerate(zip(['resume', 'cancel'], labels, strict=True), 1)],
                allow_free_text=True, numeric_reply_enabled=True, recommendation=None,
                pause_scope='business_node', reason_code='NODE_RUNTIME_DOUBT')


@pytest.mark.parametrize('language', ['zh', 'en'])
def test_help_envelope_can_be_used_with_real_pause_cli(tmp_path, language):
    from tests.test_aisop.test_execute_engine_human_resume import prepared_cache, write_json
    _, cache = prepared_cache(tmp_path)
    index = json.loads((cache / '_index.json').read_bytes())
    index.update(engine_version='6.21.21', user_language=language)
    write_json(cache / '_index.json', index)
    value = reference('human_intent_gate.py', tmp_path)
    payload = input_choice(language)
    assert payload['public_prompt'].endswith(value['footer_' + language])
    file = tmp_path / 'choice.json'
    write_json(file, payload)
    result = cli('human_intent_gate.py', '--cache-dir', str(cache), '--pause-with-choice', str(file), cwd=tmp_path)
    assert result.returncode == 0, result.stdout
    stored = json.loads((cache / '_index.json').read_bytes())
    assert stored['pipeline_state'] == stored['human_doubt_gate']['state'] == 'WAITING_USER'
    assert stored['human_doubt_gate']['execution_frozen'] is True
    assert stored['pending_human_choice']['public_prompt'] == payload['public_prompt']


@pytest.mark.parametrize('case', ['question', 'label', 'free_form', 'envelope', 'aliases',
                                'indexes', 'cancel', 'recommendation'])
def test_gate_reference_never_weakens_prior_rejections(tmp_path, case):
    from tests.test_aisop.test_execute_engine_human_resume import gate
    payload = input_choice()
    if case == 'question':
        payload['question'] += ' Changed'
    elif case == 'label':
        payload['options'][0]['label'] = 'not-present'
    elif case == 'free_form':
        payload['public_prompt'] = payload['public_prompt'].replace('具体要求', '')
    elif case == 'envelope':
        payload['public_prompt'] = payload['public_prompt'].rstrip()
    elif case == 'aliases':
        payload['options'][0]['aliases'] = ['AIAP', 'aiap']
    elif case == 'indexes':
        payload['options'][0]['index'] = 7
    elif case == 'cancel':
        payload['options'][0]['kind'] = 'cancel'
    else:
        payload['recommendation'] = dict(index=1, rationale='reason', binding=True)
    before = deepcopy(payload)
    assert gate._validate_choice_payload(payload, user_language='zh', required_envelope_version=gate.HUMAN_OUTPUT_ENVELOPE_VERSION)
    assert payload == before


def test_router_help_uses_package_identity_not_model_binding(tmp_path):
    from tests.test_aisop.test_execute_engine_router_selection_resume import (
        prepared_router_cache, choice_payload, write_json)
    value = reference('human_intent_gate.py', tmp_path)
    cache, bindings = prepared_router_cache(tmp_path, engine_version='6.21.21')
    payload = choice_payload(bindings, engine_version='6.21.21')
    payload.pop('pause_scope')
    for option in payload['options']:
        binding = option.pop('route_binding', None)
        if binding:
            option['package_name'] = binding['package_name']
    assert 'package_name' in value['router']
    file = tmp_path / 'router.json'
    write_json(file, payload)
    result = cli('human_intent_gate.py', '--cache-dir', str(cache), '--pause-router-selection', str(file), cwd=tmp_path)
    assert result.returncode == 0, result.stdout
    index = json.loads((cache / '_index.json').read_bytes())
    assert index['human_doubt_gate']['execution_frozen'] is True
    for option in index['pending_human_choice']['options'][:-1]:
        assert option['route_binding']['registry_snapshot_sha256'] == index['router_registry_snapshot']['sha256']


@pytest.mark.parametrize('text', ['双引号 "quoted"', r'D:\newworkspace\aiap\recurring_topics.json',
                                '真实换行\nNext line', '中文 English 日本語'])
def test_json_file_transport_preserves_payload_strings(tmp_path, text):
    from tests.test_aisop.test_execute_engine_human_resume import gate
    payload = {'output': text, 'nested': {'question': text}}
    file = tmp_path / 'payload.json'
    file.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    assert gate._read_payload(file) == payload
    for tool in ['human_intent_gate.py', 'agent_update_index.py', 'agent_write_node_cache.py']:
        assert 'serializer' in reference(tool, tmp_path)['json_file']


def test_invalid_json_is_rejected_without_repair(tmp_path):
    from tests.test_aisop.test_execute_engine_human_resume import gate
    file = tmp_path / 'bad.json'
    raw = b'{"question":"unescaped "quote""}'
    file.write_bytes(raw)
    with pytest.raises(json.JSONDecodeError):
        gate._read_payload(file)
    result = cli('human_intent_gate.py', '--cache-dir', str(tmp_path / 'absent'),
                 '--pause-with-choice', str(file), cwd=tmp_path)
    assert result.returncode == 1 and 'JSONDecodeError' in result.stdout
    assert file.read_bytes() == raw and not (tmp_path / 'absent').exists()


def test_checkpoint_projection_gap_is_explicit_not_mocked_as_complete(tmp_path):
    from tests.test_aisop.test_execute_engine_human_resume import prepared_cache, prepare, gate
    _, cache = prepared_cache(tmp_path)
    resumed = prepare.prepare_execution_context('', engine_aiap_dir=tmp_path,
        session_id='session-resume', origin_channel='web')
    assert resumed['resume_kind'] == 'checkpoint_recovery'
    before = (cache / '_index.json').read_bytes()
    projection = gate.build_resume_projection(json.loads(before))
    assert projection['resume_ticket']['status'] == 'READY'
    assert not projection['resume_ticket'].get('resume_plan_fields')
    assert projection['current_dispatch']['execute_mode'] == 'agent'
    assert not projection['current_dispatch'].get('expected_agent_id')
    assert (cache / '_index.json').read_bytes() == before


def test_derive_resume_remains_rejected_before_writes(tmp_path):
    result = cli('agent_update_index.py', '--cache_dir', str(tmp_path / 'absent'),
                 '--persist-resume-attempt-plan', '--derive-plan', '--plan-file', 'unused.json', cwd=tmp_path)
    assert result.returncode == 2 and 'resume uses its dedicated writer' in result.stdout
    assert not list(tmp_path.iterdir())


def continuation_cache(tmp_path, language):
    from tests.test_aisop.test_execute_engine_human_resume import (
        prepared_cache, gate, resume_plans, write_json, observe_choice)
    _, cache = prepared_cache(tmp_path)
    index = json.loads((cache / '_index.json').read_bytes())
    index.update(engine_version='6.21.21', user_language=language, current_node='Start',
                 last_completed_node=None, loading_mode='normal', engine_file='normal_engine.aisop.json',
                 dispatch_plan=None, nodes_in_path=None, nodes_status={})
    index['route_selection_resume'] = {'resume_plan_fields': resume_plans.build_resume_plan(
        'Start', 'inline', 'inline_planned', user_language=language, position=1, total=6,
        engine_version=index['engine_version'])}
    write_json(cache / '_index.json', index)
    assert gate.pause_with_choice(cache, input_choice(language))['status'] == 'ok'
    observe_choice(cache)
    assert gate.resume_waiting_execution(cache, '1', origin_channel='web')['status'] == 'ok'
    return cache


@pytest.mark.parametrize('language', ['zh', 'en'])
def test_current_bound_continuation_fields_persist_via_real_cli(tmp_path, language):
    from tests.test_aisop.test_execute_engine_human_resume import gate, write_json
    cache = continuation_cache(tmp_path, language)
    before = (cache / '_index.json').read_bytes()
    projection = gate.build_resume_projection(json.loads(before))
    plan = projection['resume_ticket']['resume_plan_fields']
    fields = reference('agent_update_index.py', tmp_path)['resume_plan']
    assert set(plan) == set(fields['base']) | set(fields['since_6.19.16_replaces_6.19.15'])
    assert plan['position'] == 1 and plan['total'] == 6 and 'visit' not in plan
    assert plan['User_Language'] == ('中文' if language == 'zh' else 'English')
    assert (cache / '_index.json').read_bytes() == before
    file = tmp_path / 'resume.json'
    write_json(file, plan)
    result = cli('agent_update_index.py', '--cache_dir', str(cache),
                 '--persist-resume-attempt-plan', '--plan-file', str(file), cwd=tmp_path)
    assert result.returncode == 0, result.stdout
    index = json.loads((cache / '_index.json').read_bytes())
    assert index['active_resume_attempt']['plan'] == plan
    assert index['resume_ticket']['status'] == 'CONSUMED'


@pytest.mark.parametrize('case', ['minimal', 'node', 'agent', 'position', 'trace', 'retired', 'terminal'])
def test_resume_help_preserves_authority_rejection_without_writes(tmp_path, case):
    from tests.test_aisop.test_execute_engine_human_resume import write_json
    cache = continuation_cache(tmp_path, 'en')
    index = json.loads((cache / '_index.json').read_bytes())
    plan = deepcopy(index['resume_ticket']['resume_plan_fields'])
    if case == 'minimal':
        plan = {key: plan[key] for key in ['node', 'planned_action']}
    elif case == 'node':
        plan['node'] = 'Different'
    elif case == 'agent':
        plan['expected_agent_id'] = 'invented'
    elif case == 'position':
        plan['position'] = 2
    elif case == 'trace':
        index['resume_ticket']['trace_id'] = 'wrong-trace'
    elif case == 'retired':
        index['resume_ticket']['status'] = 'RETIRED'
    else:
        index['nodes_status']['Start'] = {'status': 'PASS', 'completed': True}
    write_json(cache / '_index.json', index)
    before = (cache / '_index.json').read_bytes()
    file = tmp_path / 'resume.json'
    write_json(file, plan)
    result = cli('agent_update_index.py', '--cache_dir', str(cache),
                 '--persist-resume-attempt-plan', '--plan-file', str(file), cwd=tmp_path)
    assert result.returncode != 0, result.stdout
    assert (cache / '_index.json').read_bytes() == before
