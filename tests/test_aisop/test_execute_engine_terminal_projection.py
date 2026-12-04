"""Terminal input is a read-only cache projection, never a completion bypass."""
import copy
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOLS = Path(os.environ.get('ENGINE_TERMINAL_TOOLS', str(
    ROOT / 'examples/simple/Soul_Agent/soulrun_aiap/python_tools')))
sys.path.insert(0, str(TOOLS))
spec = importlib.util.spec_from_file_location('terminal_projection_writer', TOOLS / 'agent_update_index.py')
writer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(writer)


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def snapshot(path):
    return {str(p.relative_to(path)): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in path.rglob('*') if p.is_file()}


@pytest.fixture
def cache(tmp_path):
    accounting = dict(static_function_inventory=2, path_node_count=2, outer_node_count=2,
        nested_descendant_count=0, agent_spawn_count=0, inline_count=2,
        nested_execution_policy='same_executor_no_recursive_spawn',
        agent_spawn_budget={'warning_threshold': 24, 'hard_limit': 32, 'status': 'OK'},
        outer_agent_spawns=0, outer_inline_executions=2, internal_inline_steps=0,
        sub_subagent_spawns=0, sub_node_anomalies=0, max_sub_node_depth=0)
    index = dict(engine_version='6.23.0', cache_schema_version='1.0', trace_id='terminal-fixture',
        status='in_progress', pipeline_state='RUNNING', execution_mode='normal', loading_mode='normal',
        route='fixture', package_name='fixture', aiap_name='fixture',
        entry_path='/fixture/main.aisop.json', engine_file='normal_engine.aisop.json',
        source_evidence_audit={'status': 'NOT_APPLICABLE'},
        nodes_in_path=['Start', 'Start__visit__2'], selected_outer_occurrences=['Start', 'Start__visit__2'],
        nodes_status={}, dispatch_accounting=accounting)
    for i, node in enumerate(index['nodes_in_path']):
        payload = dict(node=node, status='PASS' if not i else 'DEGRADED', completed=True,
            tool_calls=i, artifacts=[{'path': 'output.json', 'mutation': 'created'}] if i else [],
            modifications=[], anomalies=['known gap'] if i else [])
        path = tmp_path / f'fixture.{node}.json'
        write(path, payload)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        index['nodes_status'][node] = dict(status=payload['status'], completed=True, tool_calls=i,
            user_gate_audit={'node_cache_sha256': digest},
            node_render_readiness={'node_cache_sha256': digest})
    write(tmp_path / '_index.json', index)
    return tmp_path


def complete(projected):
    updates = copy.deepcopy(projected['updates'])
    updates.update(intent='Complete the authorized fixture.', result_summary='One known gap remains.',
                   circuit_breaker_state='closed', functional_execution_status='DEGRADED')
    metrics = updates['execution_metrics']
    metrics.update(nodes_skipped=0, execution_depth_metric={'scope': 'fixture evidence only'})
    for item in metrics['per_node_summary']:
        item.update(material_action='Executed declared fixture work.', material_result='See immutable cache.')
    return updates


def test_read_only_complete_mirror_and_no_semantic_fabrication(cache):
    before = snapshot(cache)
    value = writer.inspect_terminal_input(cache)
    assert value['status'] == 'ok', value
    assert snapshot(cache) == before
    assert value == writer.inspect_terminal_input(cache)
    updates = value['updates']
    metrics = updates['execution_metrics']
    assert len(metrics['dispatch_accounting']) == 14
    assert metrics['dispatch_accounting'] == json.loads((cache / '_index.json').read_bytes())['dispatch_accounting']
    assert metrics['nodes_executed'] == updates['nodes_complete'] == 2
    assert metrics['nodes_passed'] == metrics['nodes_degraded'] == metrics['logical_node_tool_calls'] == 1
    assert metrics['physical_provider_tool_calls'] is None
    assert [s['node'] for s in metrics['per_node_summary']] == ['Start', 'Start__visit__2']
    assert 'intent' not in updates and 'functional_execution_status' not in updates
    assert 'execution_depth_metric' not in metrics and 'nodes_skipped' not in metrics
    assert metrics['per_node_summary'][1]['artifacts'][0]['mutation'] == 'created'
    assert 'execution_depth_metric must be a non-empty evidence object' in value['input_reference']['rules']


@pytest.mark.parametrize('bad', [1.0, {}, [], False])
def test_depth_shape_rejection_preserves_state_and_declared_hint(cache, bad):
    value = writer.inspect_terminal_input(cache)
    updates = complete(value)
    updates['execution_metrics']['execution_depth_metric'] = bad
    before = snapshot(cache)
    result = writer.update_index(cache, updates, terminal_source_sha256=value['source_sha256'])
    assert result['status'] == 'error'
    assert any('execution_depth_metric must be a non-empty object' in error for error in result['errors'])
    assert snapshot(cache) == before


def test_real_locked_submission_then_old_terminal_gates_still_apply(cache):
    value = writer.inspect_terminal_input(cache)
    result = writer.update_index(cache, complete(value), terminal_source_sha256=value['source_sha256'])
    assert result['status'] == 'ok', result
    index = json.loads((cache / '_index.json').read_bytes())
    assert index['status'] == 'in_progress' and index.get('execution_complete') is not True
    assert index['execution_metrics']['dispatch_accounting'] == index['dispatch_accounting']
    assert index['functional_execution_status'] == 'DEGRADED'
    blocked = writer.prepare_terminal_accounting(cache)
    assert blocked['status'] == 'error'
    assert any('TERMINAL_CLAIM_ACCOUNTING_NOT_READY' in e for e in blocked['errors'])


@pytest.mark.parametrize('field', ['index', 'cache', 'unknown_index_field'])
def test_stale_query_refused_without_write(cache, field):
    value = writer.inspect_terminal_input(cache)
    path = cache / ('fixture.Start.json' if field == 'cache' else '_index.json')
    data = json.loads(path.read_bytes())
    data['unknown_index_field' if field == 'unknown_index_field' else 'test_revision'] = 2
    write(path, data)
    before = snapshot(cache)
    result = writer.update_index(cache, complete(value), terminal_source_sha256=value['source_sha256'])
    assert result['status'] == 'error', result
    assert snapshot(cache) == before


@pytest.mark.parametrize('field', ['nodes_complete', 'last_completed_node', 'dispatch_accounting',
    'nodes_executed', 'nodes_passed', 'logical_node_tool_calls', 'cache_schema_version',
    'node', 'status', 'logical_tool_calls', 'artifacts', 'modifications', 'anomalies'])
def test_machine_field_changes_are_rejected(cache, field):
    value = writer.inspect_terminal_input(cache)
    updates = complete(value)
    if field in updates:
        updates[field] = 'changed'
    elif field in updates['execution_metrics']:
        updates['execution_metrics'][field] = 'changed'
    else:
        updates['execution_metrics']['per_node_summary'][0][field] = 'changed'
    before = snapshot(cache)
    result = writer.update_index(cache, updates, terminal_source_sha256=value['source_sha256'])
    assert result['status'] == 'error'
    assert snapshot(cache) == before


@pytest.mark.parametrize('kind', ['waiting', 'frozen', 'failed', 'completed', 'abandoned',
    'lite', 'direct_reply', 'unknown_mode', 'missing_cache', 'missing_schema', 'pending_node',
    'completed_false', 'cache_count_mismatch', 'cache_status_mismatch', 'missing_array', 'duplicate'])
def test_unavailable_source_never_guesses(cache, kind):
    path = cache / '_index.json'
    data = json.loads(path.read_bytes())
    node_path = cache / 'fixture.Start.json'
    if kind == 'waiting':
        data['human_doubt_gate'] = {'state': 'WAITING_USER'}
    elif kind == 'frozen':
        data['human_doubt_gate'] = {'execution_frozen': True}
    elif kind in {'failed', 'completed', 'abandoned'}:
        data['status'] = kind
    elif kind in {'lite', 'direct_reply', 'unknown_mode'}:
        data['loading_mode'] = data['execution_mode'] = kind
    elif kind == 'missing_cache':
        node_path.unlink()
    elif kind == 'missing_schema':
        data.pop('cache_schema_version')
    elif kind == 'pending_node':
        data['nodes_status']['Start']['status'] = 'WAITING_USER'
    elif kind == 'duplicate':
        data['selected_outer_occurrences'].append('Start')
    else:
        document = json.loads(node_path.read_bytes())
        if kind == 'completed_false':
            document['completed'] = False
        elif kind == 'cache_count_mismatch':
            document['tool_calls'] = 99
        elif kind == 'cache_status_mismatch':
            document['status'] = 'FAIL'
        else:
            document.pop('artifacts')
        write(node_path, document)
    write(path, data)
    before = snapshot(cache)
    result = writer.inspect_terminal_input(cache)
    assert result['status'] == 'error', result
    assert 'updates' not in result and snapshot(cache) == before


@pytest.mark.parametrize('mode', ['normal', 'node'])
def test_cli_projection_is_submit_ready_after_semantic_fields(cache, mode):
    path = cache / '_index.json'
    index = json.loads(path.read_bytes())
    index.update(loading_mode=mode, execution_mode=mode, engine_file=f'{mode}_engine.aisop.json')
    write(path, index)
    argv = [sys.executable, '-B', '-X', 'utf8', str(TOOLS / 'agent_update_index.py'), '--cache_dir', str(cache)]
    before = snapshot(cache)
    query = subprocess.run(argv + ['--inspect-terminal-input'], capture_output=True, text=True, encoding='utf-8')
    assert query.returncode == 0, query.stdout + query.stderr
    assert snapshot(cache) == before
    value = json.loads(query.stdout)
    payload = cache / '_tmp_terminal.json'
    write(payload, complete(value))
    result = subprocess.run(argv + ['--updates-file', str(payload), '--terminal-source-sha256', value['source_sha256']],
        capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stdout + result.stderr


def test_legacy_generic_update_remains_compatible(cache):
    result = writer.update_index(cache, {'result_summary': 'Legacy interface remains available.'})
    assert result['status'] == 'ok', result


@pytest.mark.parametrize('shape', [[], None, 3, 'bad'])
def test_damaged_index_has_structured_error(cache, shape):
    write(cache / '_index.json', shape)
    before = snapshot(cache)
    assert writer.inspect_terminal_input(cache)['status'] == 'error'
    assert snapshot(cache) == before


@pytest.mark.parametrize('field', ['intent', 'result_summary', 'functional_execution_status', 'circuit_breaker_state',
    'nodes_skipped', 'execution_depth_metric', 'material_action', 'material_result'])
def test_semantic_fields_are_not_defaulted(cache, field):
    value = writer.inspect_terminal_input(cache)
    updates = complete(value)
    owner = (updates if field in updates else updates['execution_metrics'] if field in updates['execution_metrics']
             else updates['execution_metrics']['per_node_summary'][0])
    owner.pop(field)
    before = snapshot(cache)
    result = writer.update_index(cache, updates, terminal_source_sha256=value['source_sha256'])
    assert result['status'] == 'error', result
    assert snapshot(cache) == before


@pytest.mark.parametrize('kind', ['audit_missing', 'extra_update', 'extra_metric', 'receipts', 'bool_number'])
def test_extra_updates_and_audit_gaps_do_not_bypass_ownership(cache, kind):
    if kind == 'audit_missing':
        path = cache / '_index.json'
        data = json.loads(path.read_bytes())
        data.pop('source_evidence_audit')
        write(path, data)
    value = writer.inspect_terminal_input(cache)
    updates = complete(value)
    if kind == 'extra_update':
        updates['ai_response'] = 'Not an input projection field.'
    elif kind == 'extra_metric':
        updates['execution_metrics']['invented_diagnostic'] = 1
    elif kind == 'receipts':
        updates['execution_metrics']['per_node_summary'][0]['receipt_refs'] = {}
    elif kind == 'bool_number':
        updates['execution_metrics']['per_node_summary'][0]['logical_tool_calls'] = False
    before = snapshot(cache)
    result = writer.update_index(cache, updates, terminal_source_sha256=value['source_sha256'])
    assert result['status'] == 'error'
    assert snapshot(cache) == before


@pytest.mark.parametrize('status', ['PASS', 'PARTIAL', 'DEGRADED', 'FAIL', 'ABORTED'])
def test_all_terminal_statuses_preserved_not_promoted(cache, status):
    node_path = cache / 'fixture.Start.json'
    data = json.loads(node_path.read_bytes())
    data['status'] = status
    write(node_path, data)
    path = cache / '_index.json'
    index = json.loads(path.read_bytes())
    entry = index['nodes_status']['Start']
    entry['status'] = status
    for key in ['user_gate_audit', 'node_render_readiness']:
        entry[key]['node_cache_sha256'] = hashlib.sha256(node_path.read_bytes()).hexdigest()
    write(path, index)
    value = writer.inspect_terminal_input(cache)
    assert value['status'] == 'ok', value
    assert value['updates']['execution_metrics']['per_node_summary'][0]['status'] == status
    updates = complete(value)
    updates['functional_execution_status'] = 'FAIL'
    result = writer.update_index(cache, updates, terminal_source_sha256=value['source_sha256'])
    assert result['status'] == 'ok', result
    assert json.loads(path.read_bytes())['functional_execution_status'] == 'FAIL'


@pytest.mark.parametrize('extra', [['--updates', '{}'], ['--mark-completed'], ['--dry-run'],
    ['--prepare-terminal-accounting'], ['--terminal-source-sha256', 'bad']])
def test_inspect_cli_rejects_mutating_combinations(cache, extra):
    before = snapshot(cache)
    result = subprocess.run([sys.executable, '-B', '-X', 'utf8', str(TOOLS / 'agent_update_index.py'),
        '--cache_dir', str(cache), '--inspect-terminal-input', *extra], capture_output=True, encoding='utf-8')
    assert result.returncode == 2 and json.loads(result.stdout)['status'] == 'error'
    assert snapshot(cache) == before


def semantic_payload(projected):
    full = complete(projected)
    return {**{k: full[k] for k in projected['required_semantic_fields']['top_level']},
        'execution_metrics': {
            'nodes_skipped': 0, 'execution_depth_metric': {'scope': 'fixture evidence only'},
            'per_node_summary': {row['node']: {k: row[k] for k in ('material_action', 'material_result')}
                                 for row in full['execution_metrics']['per_node_summary']}}}


def submit_semantics(cache, value, payload=None, **kwargs):
    return writer.update_index(cache, semantic_payload(value) if payload is None else payload,
        terminal_source_sha256=value['source_sha256'], terminal_semantics=True, **kwargs)


def test_semantic_query_template_is_read_only_and_has_no_default_decisions(cache):
    before = snapshot(cache)
    value = writer.inspect_terminal_input(cache)
    template = value['semantic_input']
    assert snapshot(cache) == before and template == writer.inspect_terminal_input(cache)['semantic_input']
    assert set(template) == set(semantic_payload(value))
    assert all(template[k] is None for k in value['required_semantic_fields']['top_level'])
    metrics = template['execution_metrics']
    assert metrics['nodes_skipped'] is None and metrics['execution_depth_metric'] is None
    assert metrics['per_node_summary'] == {
        node: dict(material_action=None, material_result=None) for node in ('Start', 'Start__visit__2')}
    assert '--terminal-semantics' in value['input_reference']['semantic_submit']
    assert 'object' in value['input_reference']['semantic_types']['execution_depth_metric']


@pytest.mark.parametrize('mode', ['normal', 'node'])
def test_semantic_locked_merge_and_original_completion_gate(cache, mode):
    path = cache / '_index.json'
    index = json.loads(path.read_bytes())
    index.update(loading_mode=mode, execution_mode=mode, engine_file=f'{mode}_engine.aisop.json')
    write(path, index)
    value = writer.inspect_terminal_input(cache)
    payload = semantic_payload(value)
    payload['execution_metrics']['per_node_summary'] = dict(reversed(
        list(payload['execution_metrics']['per_node_summary'].items())))
    before = copy.deepcopy(payload)
    assert submit_semantics(cache, value, payload)['status'] == 'ok'
    assert payload == before
    stored = json.loads(path.read_bytes())
    for key, item in complete(value).items():
        assert stored[key] == item, key
    assert stored['status'] == 'in_progress' and stored.get('execution_complete') is not True
    assert len(stored['dispatch_accounting']) == 14
    assert 'semantic_input' not in stored
    blocked = writer.prepare_terminal_accounting(cache)
    assert blocked['status'] == 'error'
    assert any('TERMINAL_CLAIM_ACCOUNTING_NOT_READY' in e for e in blocked['errors'])


@pytest.mark.parametrize('where,key,value', [
    ('top', 'nodes_complete', 2), ('top', 'dispatch_accounting', {}), ('top', 'current_node', None),
    ('top', 'execution_metrics.nodes_skipped', 0), ('top', 'status', 'completed'),
    ('metrics', 'physical_provider_tool_calls', None), ('metrics', 'nodes_executed', 2),
    ('metrics', 'functional_execution_status', 'DEGRADED'), ('metrics', 'dispatch_accounting', {}),
    ('node', 'anomalies', []), ('node', 'artifacts', []), ('node', 'modifications', []),
    ('node', 'node', 'Start'), ('node', 'logical_tool_calls', 0), ('node', 'status', 'PASS'),
    ('node', 'receipt_refs', {}),
])
def test_semantic_machine_injection_rejected_even_for_equal_values(cache, where, key, value):
    projected = writer.inspect_terminal_input(cache)
    payload = semantic_payload(projected)
    target = payload if where == 'top' else payload['execution_metrics']
    if where == 'node':
        target = target['per_node_summary']['Start']
    target[key] = value
    before = snapshot(cache)
    result = submit_semantics(cache, projected, payload)
    assert result['status'] == 'error', result
    assert snapshot(cache) == before


@pytest.mark.parametrize('field', ['intent', 'result_summary', 'functional_execution_status',
    'circuit_breaker_state', 'nodes_skipped', 'execution_depth_metric', 'material_action', 'material_result'])
@pytest.mark.parametrize('bad', ['missing', 'null'])
def test_semantic_required_fields_never_inherit_or_default(cache, field, bad):
    value = writer.inspect_terminal_input(cache)
    payload = semantic_payload(value)
    target = payload if field in payload else payload['execution_metrics']
    if field not in target:
        target = target['per_node_summary']['Start']
    if bad == 'missing':
        target.pop(field)
    else:
        target[field] = None
    before = snapshot(cache)
    result = submit_semantics(cache, value, payload)
    assert result['status'] == 'error', result
    assert snapshot(cache) == before


@pytest.mark.parametrize('change', ['missing', 'extra', 'array', 'object_null', 'row_null', 'alias'])
def test_semantic_occurrence_mapping_exactness(cache, change):
    value = writer.inspect_terminal_input(cache)
    payload = semantic_payload(value)
    metrics = payload['execution_metrics']
    rows = metrics['per_node_summary']
    if change == 'missing':
        rows.pop('Start__visit__2')
    elif change == 'extra':
        rows['Unknown'] = rows['Start'].copy()
    elif change == 'array':
        metrics['per_node_summary'] = list(rows.values())
    elif change == 'object_null':
        metrics['per_node_summary'] = None
    elif change == 'row_null':
        rows['Start'] = None
    else:
        rows['Start__visit__3'] = rows.pop('Start__visit__2')
    before = snapshot(cache)
    assert submit_semantics(cache, value, payload)['status'] == 'error'
    assert snapshot(cache) == before


@pytest.mark.parametrize('kind', ['stale_index', 'stale_cache', 'waiting', 'frozen', 'failed', 'completed'])
def test_semantic_submission_rechecks_state_under_the_original_lock(cache, kind, monkeypatch):
    value = writer.inspect_terminal_input(cache)
    lock = writer._FileLock
    seen = []
    class ChangedAtLock:
        def __init__(self, *args, **kwargs):
            self.lock = lock(*args, **kwargs)

        def __enter__(self):
            self.lock.__enter__()
            path = cache / ('fixture.Start.json' if kind == 'stale_cache' else '_index.json')
            data = json.loads(path.read_bytes())
            if kind == 'waiting':
                data['human_doubt_gate'] = {'state': 'WAITING_USER'}
            elif kind == 'frozen':
                data['human_doubt_gate'] = {'execution_frozen': True}
            elif kind in {'failed', 'completed'}:
                data['status'] = kind
            else:
                data['revision'] = 2
            write(path, data)
            seen.append({k: v for k, v in snapshot(cache).items() if k != '_index.json.lock'})

        def __exit__(self, *args):
            return self.lock.__exit__(*args)
    monkeypatch.setattr(writer, '_FileLock', ChangedAtLock)
    assert submit_semantics(cache, value)['status'] == 'error'
    assert len(seen) == 1 and snapshot(cache) == seen[0]


def test_semantic_merge_uses_one_fresh_projection(cache, monkeypatch):
    value = writer.inspect_terminal_input(cache)
    original = writer._terminal_input_projection
    calls = []
    def tracked(*args):
        calls.append(args)
        return original(*args)
    monkeypatch.setattr(writer, '_terminal_input_projection', tracked)
    assert submit_semantics(cache, value)['status'] == 'ok'
    assert len(calls) == 1


@pytest.mark.parametrize('owner', ['intent', 'execution_depth_metric'])
def test_semantic_merge_retains_recursive_reserved_key_guard(cache, owner):
    value = writer.inspect_terminal_input(cache)
    payload = semantic_payload(value)
    target = payload if owner == 'intent' else payload['execution_metrics']
    target[owner] = {'node_render_readiness': {}}
    before = snapshot(cache)
    result = submit_semantics(cache, value, payload)
    assert result['status'] == 'error', result
    assert snapshot(cache) == before


@pytest.mark.parametrize('field,bad', [('nodes_skipped', True), ('nodes_skipped', -1),
    ('execution_depth_metric', 'Evidence in prose'), ('execution_depth_metric', 1.0),
    ('execution_depth_metric', {}), ('execution_depth_metric', []),
    ('functional_execution_status', 'SUCCESS'), ('circuit_breaker_state', 'unknown'), ('intent', [])])
def test_semantic_wrong_types_reuse_existing_validators(cache, field, bad):
    value = writer.inspect_terminal_input(cache)
    payload = semantic_payload(value)
    (payload if field in payload else payload['execution_metrics'])[field] = bad
    before = snapshot(cache)
    assert submit_semantics(cache, value, payload)['status'] == 'error'
    assert snapshot(cache) == before


def test_semantic_intent_object_and_fail_remain_valid(cache):
    value = writer.inspect_terminal_input(cache)
    payload = semantic_payload(value)
    payload.update(intent={'task': 'fixture'}, functional_execution_status='FAIL', circuit_breaker_state='half-open')
    result = submit_semantics(cache, value, payload)
    assert result['status'] == 'ok', result
    assert json.loads((cache / '_index.json').read_bytes())['functional_execution_status'] == 'FAIL'


@pytest.mark.parametrize('options', [{'terminal_source_sha256': None}, {'mark_completed': True}, {'dry_run': True}])
def test_semantic_python_rejects_unsafe_options(cache, options):
    value = writer.inspect_terminal_input(cache)
    args = dict(terminal_source_sha256=value['source_sha256'], terminal_semantics=True)
    args.update(options)
    before = snapshot(cache)
    result = writer.update_index(cache, semantic_payload(value), **args)
    assert result['status'] == 'error'
    assert snapshot(cache) == before


@pytest.mark.parametrize('kind', ['valid', 'duplicate_top', 'duplicate_node', 'nonfinite',
    'no_source', 'inline', 'mark_completed', 'dry_run', 'inspect', 'prepare', 'empty'])
def test_semantic_real_cli_strict_input_and_option_combinations(cache, kind):
    value = writer.inspect_terminal_input(cache)
    payload = semantic_payload(value)
    raw = json.dumps(payload)
    if kind == 'duplicate_top':
        raw = raw.replace('"intent":', '"intent": "Duplicate", "intent":', 1)
    elif kind == 'duplicate_node':
        raw = raw.replace('"Start":', '"Start": {}, "Start":', 1)
    elif kind == 'nonfinite':
        raw = raw.replace('"nodes_skipped": 0', '"nodes_skipped": NaN')
    elif kind == 'empty':
        raw = ''
    path = cache / '_tmp_terminal_semantics.json'
    path.write_text(raw, encoding='utf-8')
    argv = [sys.executable, '-B', '-X', 'utf8', str(TOOLS / 'agent_update_index.py'),
        '--cache_dir', str(cache), '--terminal-semantics']
    if kind != 'no_source':
        argv += ['--terminal-source-sha256', value['source_sha256']]
    argv += ['--updates', raw] if kind == 'inline' else ['--updates-file', str(path)]
    if kind in {'mark_completed', 'dry_run', 'inspect', 'prepare'}:
        argv += [{'mark_completed': '--mark-completed', 'dry_run': '--dry-run',
                  'inspect': '--inspect-terminal-input', 'prepare': '--prepare-terminal-accounting'}[kind]]
    before = snapshot(cache)
    result = subprocess.run(argv, capture_output=True, encoding='utf-8')
    decoded = json.loads(result.stdout)
    assert result.returncode == (0 if kind == 'valid' else 2), result.stdout + result.stderr
    assert decoded['status'] == ('ok' if kind == 'valid' else 'error')
    if kind != 'valid':
        assert snapshot(cache) == before
