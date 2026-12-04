"""Cache385/386: strict projection, composable candidates and derived PLAN metadata."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_aisop.test_execute_engine_cache361_hardening import _business_block, _ready_cache
from tests.test_aisop.test_execute_engine_claim_semantics import write_runtime_index

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / 'examples/simple/Soul_Agent/soulrun_aiap/python_tools'
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
import agent_update_index as updater  # noqa: E402
import prepare_cache  # noqa: E402
import public_delivery_observer as observer  # noqa: E402
from json_schema_validator import SchemaValidator, validate_data  # noqa: E402


@pytest.mark.parametrize('suffix,valid', [('', True), ('\n', True), ('\n\n', True),
                                         ('\n\n\n', False), (' text', False), ('\nextra', False)])
@pytest.mark.parametrize('kind', ['business', 'engine'])
def test_candidate_suffix_is_bounded_and_read_only(tmp_path, suffix, valid, kind):
    _ready_cache(tmp_path)
    text = _business_block().rstrip('\n') + suffix
    if kind == 'engine':
        text = text.replace('━━━━━━━━━━ [1/1] Start ━━━━━━━━━━', '═══ [engine] Router.cache-setup ═══')
        text = text.replace('[1/1] Start PASS', '[engine] Router.cache-setup PASS')
        text = text.replace('━━━━━━━━━━ end [1/1] Start ━━━━━━━━━━', '═══ end [engine] Router.cache-setup ═══')
        text = text.replace('**Node Message:**\n\nN/A\n\n', '')
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    result = (observer.validate_engine_block_text(text, 'Router.cache-setup') if kind == 'engine'
              else observer.validate_business_block_text(text, 'Start', cache_dir=tmp_path))
    assert (result['status'] == 'PASS') == valid, result
    assert result['mutates_public_text'] is False
    assert before == {p.name: p.read_bytes() for p in tmp_path.iterdir()}


def test_all_delivery_producer_codes_validate_without_open_enum():
    schema = json.loads((TOOLS / 'schemas/_index.schema.json').read_text(encoding='utf-8'))
    values = [
        {'invocation_entry_failures': 1}, {'partial_engine_blocks': ['x']},
        {'duplicate_engine_blocks': ['x']}, {'render_claim_delivery_mismatches': ['x']},
        {'boundary_evidence': ['x']},
        *({'substep_receipt_status': s} for s in
          ['MISSING', 'UNEXPECTED', 'DUPLICATE', 'STALE_HASH', 'NO_ANCHOR', 'OFFSET', 'unknown']),
    ]
    produced = set()
    for delivery in values:
        codes = prepare_cache._delivery_failure_codes(delivery)
        assert len(codes) == 1
        produced.update(codes)
        index = {'functional_execution_status': 'PASS'}
        assert prepare_cache._apply_delivery_functional_failure(index, codes)
        for key in ('failure_code', 'delivery_failure_code'):
            validator = SchemaValidator({**schema['properties'][key], '$defs': schema['$defs']})
            assert validator.validate(index[key]) == []
            assert validator.validate('UNREGISTERED_FAILURE')
    assert produced == set(schema['$defs']['deliveryFailureCode']['enum'])
    assert prepare_cache._delivery_failure_codes({'substep_receipt_status': 'PASS'}) == []


def plan_cache(tmp_path):
    write_runtime_index(tmp_path, later_started=True)
    path = tmp_path / '_index.json'
    value = json.loads(path.read_text(encoding='utf-8'))
    value.update(engine_version='6.21.19', current_node='Start', last_completed_node='Start')
    value['nodes_status']['NLU'] = {}
    path.write_text(json.dumps(value), encoding='utf-8')
    return path, value


def test_derived_plan_is_atomic_idempotent_and_dispatch_bound(tmp_path):
    path, _ = plan_cache(tmp_path)
    minimal = {'node': 'NLU', 'planned_action': 'Classify the selected request.'}
    first = updater.persist_next_node_plan(tmp_path, minimal, derive=True)
    assert first['status'] == 'ok', first
    plan = first['plan']
    assert (plan['position'], plan['total'], plan['expected_agent_id']) == (2, 2, 'inline_planned')
    assert plan['User_Language'] == plan['Thought_Output_MUST_USE'] == '中文'
    assert plan['RULE'] == 'MUST ALL BE YES'
    assert plan['align_axiom_0'] == 'Human Sovereignty and Wellbeing'
    committed = path.read_bytes()
    again = updater.persist_next_node_plan(tmp_path, minimal, derive=True)
    assert again['idempotent'] and again['plan'] == plan
    assert path.read_bytes() == committed
    changed = updater.persist_next_node_plan(tmp_path, {**minimal, 'planned_action': 'Different'}, derive=True)
    assert 'PLAN_WRITE_ONCE_VIOLATION' in str(changed['errors'])
    assert path.read_bytes() == committed
    assert validate_data(json.loads(committed), '_index') == []


@pytest.mark.parametrize('mutate,payload', [
    (lambda i: None, {'node': 'NLU', 'planned_action': 'Do work', 'RULE': 'override'}),
    (lambda i: None, {'node': 'NLU', 'planned_action': ''}),
    (lambda i: i['dispatch_plan'].pop('NLU'), {'node': 'NLU', 'planned_action': 'Do work'}),
    (lambda i: i['dispatch_plan'].update(NLU={'execute_mode': 'agent'}), {'node': 'NLU', 'planned_action': 'Do work'}),
    (lambda i: i['nodes_status']['NLU'].update(status='PASS'), {'node': 'NLU', 'planned_action': 'Do work'}),
    (lambda i: i.update(human_doubt_gate={'state': 'WAITING_USER', 'execution_frozen': True}), {'node': 'NLU', 'planned_action': 'Do work'}),
])
def test_derivation_never_bypasses_existing_guards(tmp_path, mutate, payload):
    path, index = plan_cache(tmp_path)
    mutate(index)
    path.write_text(json.dumps(index), encoding='utf-8')
    before = path.read_bytes()
    result = updater.persist_next_node_plan(tmp_path, payload, derive=True)
    assert result['status'] == 'error', result
    assert path.read_bytes() == before


def test_derive_cli_requires_dedicated_writer(tmp_path):
    result = subprocess.run([sys.executable, '-B', str(TOOLS / 'agent_update_index.py'),
                             '--cache_dir', str(tmp_path), '--derive-plan'], capture_output=True, text=True)
    assert result.returncode == 2
    assert '--derive-plan requires' in result.stdout


def test_derived_agent_plan_uses_landed_identity_and_english_label(tmp_path):
    path, index = plan_cache(tmp_path)
    index['user_language'] = 'en'
    index['dispatch_plan']['NLU'] = {'execute_mode': 'agent', 'expected_agent_id': 'auto-12345678'}
    path.write_text(json.dumps(index), encoding='utf-8')
    result = updater.persist_next_node_plan(tmp_path, {'node': 'NLU', 'planned_action': 'Classify.'}, derive=True)
    assert result['status'] == 'ok', result
    assert result['plan']['expected_agent_id'] == 'auto-12345678'
    assert result['plan']['execute_mode'] == 'agent'
    assert result['plan']['Thought_Output_MUST_USE'] == 'English'


def test_derived_plan_cannot_substitute_for_resume_authority(tmp_path):
    path, index = plan_cache(tmp_path)
    index['resume_ticket'] = {'status': 'READY', 'entry_node': 'NLU'}
    path.write_text(json.dumps(index), encoding='utf-8')
    before = path.read_bytes()
    result = updater.persist_next_node_plan(tmp_path, {'node': 'NLU', 'planned_action': 'Classify.'}, derive=True)
    assert result['status'] == 'error', result
    assert path.read_bytes() == before


def test_derived_plan_cli_matches_contract_command(tmp_path):
    path, _ = plan_cache(tmp_path)
    payload = tmp_path / 'plan-input.json'
    payload.write_text(json.dumps({'node': 'NLU', 'planned_action': 'Classify.'}), encoding='utf-8')
    result = subprocess.run([sys.executable, '-B', str(TOOLS / 'agent_update_index.py'),
        '--cache_dir', str(tmp_path), '--persist-next-node-plan', '--derive-plan',
        '--plan-file', str(payload)], capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stdout + result.stderr
    value = json.loads(result.stdout)
    assert value['plan']['node'] == 'NLU'
    stored = json.loads(path.read_text(encoding='utf-8'))
    assert stored['nodes_status']['NLU']['next_node_plan'] == value['plan']


def test_derived_plan_requires_opted_in_engine_version(tmp_path):
    path, index = plan_cache(tmp_path)
    index['engine_version'] = '6.21.18'
    path.write_text(json.dumps(index), encoding='utf-8')
    before = path.read_bytes()
    result = updater.persist_next_node_plan(tmp_path, {'node': 'NLU', 'planned_action': 'Classify.'}, derive=True)
    assert result['status'] == 'error'
    assert path.read_bytes() == before
