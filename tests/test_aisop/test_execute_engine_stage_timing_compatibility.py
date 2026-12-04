"""R2: exercise the real writer without treating caller timing as machine truth."""
from __future__ import annotations

import json

import pytest

from tests.test_aisop.test_execute_engine_step_coverage import (
    enable_v6_14_18_plan,
    load_tool,
    node_payload,
    write_aisop,
    write_index,
)


@pytest.fixture
def case(tmp_path):
    writer = load_tool('stage_timing_writer_compat', 'agent_write_node_cache.py')
    target = tmp_path / 'main.aisop.json'
    write_aisop(target, {'Start': {'step1': 'one', 'step2': 'two'}})
    write_index(tmp_path, target, ['Start'])
    index = enable_v6_14_18_plan(tmp_path, 'Start')
    index['engine_version'] = '6.25.0'
    index['entry_path'] = str(target)
    (tmp_path / '_index.json').write_text(json.dumps(index), encoding='utf-8')
    return writer, tmp_path


def stage(**updates):
    value = {'node': 'Start', 'started_at': '2026-07-29T00:00:01+00:00',
             'ended_at': '2026-07-29T00:00:02+00:00', 'elapsed_ms': 1000,
             'status': 'PASS'}
    value.update(updates)
    return value


@pytest.mark.parametrize('row', [stage(), stage(ended_at=None, elapsed_ms=None, status='UNOBSERVED')])
def test_existing_structured_extension_survives_real_writer(case, row):
    writer, directory = case
    result = writer.write_node_cache(directory, 'demo', 'Start', node_payload(stage_timings=[row]))
    assert result['status'] == 'ok', result
    cache = json.loads((directory / 'demo.Start.json').read_bytes())
    index = json.loads((directory / '_index.json').read_bytes())
    assert cache['stage_timings'] == [row]
    assert cache['status'] == 'PASS'
    # Persistence is not engine attestation or automatic aggregation to the package consumer.
    assert 'pipeline_metadata' not in cache
    assert 'stage_timings' not in index
    assert 'stage_timings' not in index['nodes_status']['Start']
    assert 'node_render_readiness' not in index['nodes_status']['Start']


@pytest.mark.parametrize(('start', 'error'), [
    ('2026-07-28T23:59:59+00:00', 'PLAN_PERSISTED_AFTER_EXECUTION'),
    ('2026-07-29T00:00:01', 'STAGE_TIMING_INVALID'),
    ('invalid', 'STAGE_TIMING_INVALID'),
])
def test_ordering_rejection_is_prewrite_and_preserves_index(case, start, error):
    writer, directory = case
    original = (directory / '_index.json').read_bytes()
    result = writer.write_node_cache(directory, 'demo', 'Start', node_payload(stage_timings=[stage(started_at=start)]))
    assert result['status'] == 'error'
    assert error in ' '.join(result['errors'])
    assert not (directory / 'demo.Start.json').exists()
    assert (directory / '_index.json').read_bytes() == original


@pytest.mark.parametrize('field', ['output', 'user_summary', 'user_messages'])
def test_structured_extension_does_not_waive_numeric_prose_guard(case, field):
    writer, directory = case
    value = 'elapsed_ms=1000'
    updates = {field: value if field != 'user_messages' else [{'text': value}]}
    result = writer.write_node_cache(directory, 'demo', 'Start', node_payload(stage_timings=[stage()], **updates))
    assert result['status'] == 'error'
    assert 'UNTRUSTED_TIMING_CLAIM' in ' '.join(result['errors'])
    assert not (directory / 'demo.Start.json').exists()


def test_ready_machine_observation_does_not_authorize_prose_rewrite(case):
    writer, directory = case
    index_path = directory / '_index.json'
    index = json.loads(index_path.read_bytes())
    index['nodes_status']['Start']['node_render_readiness'] = {
        'timing_observation': {'elapsed_ms': 1000, 'scope': 'plan_persisted_to_render_ready'}}
    index_path.write_text(json.dumps(index), encoding='utf-8')
    result = writer.write_node_cache(directory, 'demo', 'Start', node_payload(user_summary='elapsed_ms=1000'))
    assert result['status'] == 'error'
    assert 'UNTRUSTED_TIMING_CLAIM' in ' '.join(result['errors'])
