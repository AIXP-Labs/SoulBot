"""Read-only human termination projection; never rewrites run outcome."""
import copy

import pytest

from soulbot.server.routes.engine_view import _run_summary


@pytest.mark.parametrize('kind', ['human_termination', 'fatal', 'assertion', 'success'])
def test_termination_projection_preserves_machine_outcome(tmp_path, kind):
    index = dict(run_state='ABANDONED', functional_execution_status='FAIL',
                 run_termination=dict(kind=kind, by='human', at='2026-10-04T03:29:53Z', resume_prohibited=True))
    before = copy.deepcopy(index)
    row = _run_summary(tmp_path, index)
    assert row['termination'] == dict(kind=kind, by='human', at='2026-10-04T03:29:53Z')
    assert row['functional_execution_status'] == 'FAIL' and index == before


@pytest.mark.parametrize('value', [None, 'bad', {}, {'kind': 5, 'by': [], 'at': {}}])
def test_legacy_or_invalid_termination_is_not_inferred(tmp_path, value):
    index = dict(run_termination=value, terminal_reason='ended by human')
    assert _run_summary(tmp_path, index)['termination'] is None
