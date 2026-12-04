"""Date/count topic retention and the real multi-file rollback, in private temporary packages."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.public_programs import public_program_path

ROOT = Path(__file__).resolve().parents[2]
STAGE = os.environ.get('SOULBOT_STORAGE_STAGE')
TOOLS = [Path(STAGE) / name / 'tool_dirs/save_record.py' for name in ('active', 'stock')] if STAGE else [
    public_program_path('examples/simple/Soul_Agent/aiap/soulbot_yijing_divination_aiap/tool_dirs/save_record.py'),
    ROOT / 'examples/simple/aiap_store/soulbot_yijing_divination_aiap/tool_dirs/save_record.py',
]
NOW = datetime(2026, 11, 5, 12, tzinfo=timezone.utc)


@pytest.fixture(params=TOOLS, ids=('active', 'stock'))
def setup(request, tmp_path):
    root = tmp_path / 'program'
    (root / 'tool_dirs').mkdir(parents=True)
    tool = root / 'tool_dirs/save_record.py'
    shutil.copyfile(request.param, tool)
    spec = importlib.util.spec_from_file_location('topic_writer', tool)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, root


def seed(root, topics):
    memory = root / 'yijing_memory'
    memory.mkdir()
    (memory / 'recurring_topics.json').write_text(json.dumps({'scope': 'episodic', 'recurring_topics': topics}), encoding='utf-8')
    (memory / 'recent_episodes.json').write_text('[]', encoding='utf-8')
    return memory


def topic(name, date, count=1):
    return dict(topic_keyword=name, last_seen_date=date, occurrence_count=count)


def save(module, root, name='NEW', now=NOW):
    path = root / '_tmp_request.json'
    data = dict(question='Synthetic retention probe', hexagram=dict(name='Test', symbol='T', upper='U', lower='L'),
                changed_hexagram=None, changing_lines=[], interpretation_summary='Synthetic', five_hexagram_synthesis='Synthetic',
                advice_summary='Synthetic', topic_keyword=name, advice_gist='Synthetic')
    path.write_text(json.dumps(data), encoding='utf-8')
    return module.save(root, path, session_id='topic-test', memory_enabled=True, now=now, operation_id='retention-probe')


def rows(memory):
    return json.loads((memory / 'recurring_topics.json').read_bytes())['recurring_topics']


def test_expired_topic_removed_and_audited(setup):
    module, root = setup
    memory = seed(root, [topic('OLD', (NOW - timedelta(days=366)).date().isoformat(), 99)])
    result = save(module, root)
    assert [row['topic_keyword'] for row in rows(memory)] == ['NEW']
    report = result['memory']['topic_retention']
    assert report['expired'] == report['topics_purged'] == 1 and report['topics_after'] == 1
    audit = json.loads((memory / '.audit_log.json').read_bytes())
    assert audit[-1]['topics_purged'] == 1 and audit[-1]['records_purged'] == 0


def test_hundred_topic_cap_evicts_oldest_and_keeps_current(setup):
    module, root = setup
    recent = NOW.date().isoformat()
    memory = seed(root, [topic(f'T{i:03}', recent) for i in range(100)])
    result = save(module, root)
    kept = rows(memory)
    assert len(kept) == 100 and kept[-1]['topic_keyword'] == 'NEW'
    assert 'T000' not in {row['topic_keyword'] for row in kept}
    assert result['memory']['topic_retention']['over_cap'] == 1


def test_oldest_selection_uses_date_then_stable_lru_tie(setup):
    module, root = setup
    module.MAX_EPISODES = 3
    memory = seed(root, [topic('YESTERDAY', (NOW - timedelta(days=1)).date().isoformat()),
                         topic('OLDEST', (NOW - timedelta(days=3)).date().isoformat()), topic('TODAY', NOW.date().isoformat())])
    save(module, root)
    assert {row['topic_keyword'] for row in rows(memory)} == {'YESTERDAY', 'TODAY', 'NEW'}


def test_expired_revisit_resets_count_and_recent_revisit_increments(setup):
    module, root = setup
    memory = seed(root, [topic('OLD', (NOW - timedelta(days=366)).date().isoformat(), 99)])
    result = save(module, root, 'OLD')
    assert result['memory']['occurrence_count_before'] == 0 and rows(memory)[0]['occurrence_count'] == 1
    second = root / '_tmp_second.json'
    value = dict(question='Second', hexagram=dict(name='Test', symbol='T', upper='U', lower='L'), changed_hexagram=None,
                 changing_lines=[], interpretation_summary='Synthetic', five_hexagram_synthesis='Synthetic', advice_summary='Synthetic',
                 topic_keyword='OLD', advice_gist='Synthetic')
    second.write_text(json.dumps(value), encoding='utf-8')
    result = module.save(root, second, session_id='topic-test', memory_enabled=True, now=NOW, operation_id='second')
    assert result['memory']['occurrence_count_before'] == 1 and rows(memory)[0]['occurrence_count'] == 2


def test_updated_current_topic_is_not_evicted_on_same_day_tie(setup):
    module, root = setup
    module.MAX_EPISODES = 2
    memory = seed(root, [topic('CURRENT', NOW.date().isoformat(), 4), topic('OTHER', NOW.date().isoformat())])
    result = save(module, root, 'CURRENT')
    assert [row['topic_keyword'] for row in rows(memory)] == ['OTHER', 'CURRENT']
    assert result['memory']['topic_retention']['topics_purged'] == 0 and rows(memory)[-1]['occurrence_count'] == 5


@pytest.mark.parametrize('bad', [topic('OLD', 'invalid'), topic('OLD', '2025-1-1'), {'topic_keyword': 'OLD', 'occurrence_count': 1}])
def test_invalid_date_preserved_without_new_record(setup, bad):
    module, root = setup
    memory = seed(root, [bad])
    before = (memory / 'recurring_topics.json').read_bytes()
    with pytest.raises(module.PayloadError, match='EXISTING_MEMORY_INVALID'):
        save(module, root)
    assert (memory / 'recurring_topics.json').read_bytes() == before
    assert not list((root / 'yijing_history').glob('[!.]*.json'))


def test_date_only_boundary_uses_utc_day_start(setup):
    module, root = setup
    midnight = NOW.replace(hour=0)
    edge = (midnight - timedelta(days=365)).date().isoformat()
    memory = seed(root, [topic('EDGE', edge)])
    result = save(module, root, now=midnight)
    assert 'EDGE' in {row['topic_keyword'] for row in rows(memory)}
    assert result['memory']['topic_retention']['expired'] == 0
    another = root / '_tmp_later.json'
    another.write_text(json.dumps(dict(question='Later', hexagram=dict(name='Test', symbol='T', upper='U', lower='L'),
        changed_hexagram=None, changing_lines=[], interpretation_summary='Synthetic', five_hexagram_synthesis='Synthetic',
        advice_summary='Synthetic', topic_keyword='LATER', advice_gist='Synthetic')), encoding='utf-8')
    result = module.save(root, another, session_id='topic-test', memory_enabled=True, now=midnight + timedelta(seconds=1), operation_id='later')
    assert 'EDGE' not in {row['topic_keyword'] for row in rows(memory)}
    assert result['memory']['topic_retention']['date_precision'] == 'start_of_utc_day'


def test_audit_failure_rolls_back_topic_purge_and_new_record(setup, monkeypatch):
    module, root = setup
    memory = seed(root, [topic('OLD', (NOW - timedelta(days=366)).date().isoformat())])
    before = {path: path.read_bytes() for path in memory.glob('*.json')}
    original = module._atomic_write

    def fail(target, data):
        if target.name == '.audit_log.json' and target.parent == memory:
            raise OSError('injected topic audit failure')
        return original(target, data)

    monkeypatch.setattr(module, '_atomic_write', fail)
    with pytest.raises(OSError, match='topic audit'):
        save(module, root)
    assert all(path.read_bytes() == raw for path, raw in before.items())
    assert not list((root / 'yijing_history').glob('[!.]*.json'))


def test_memory_disabled_does_not_touch_topic_index(setup):
    module, root = setup
    memory = seed(root, [topic('OLD', '2020-01-01')])
    before = (memory / 'recurring_topics.json').read_bytes()
    path = root / '_tmp_disabled.json'
    path.write_text(json.dumps(dict(question='No memory', hexagram=dict(name='Test', symbol='T', upper='U', lower='L'),
        changed_hexagram=None, changing_lines=[], interpretation_summary='Synthetic', five_hexagram_synthesis='Synthetic',
        advice_summary='Synthetic')), encoding='utf-8')
    result = module.save(root, path, session_id='topic-test', memory_enabled=False, now=NOW)
    assert result['save_status'] == 'success' and (memory / 'recurring_topics.json').read_bytes() == before


@pytest.mark.parametrize('bad_rows', [
    [topic('DUPLICATE', '2026-11-05'), topic('DUPLICATE', '2026-11-04')],
    [topic('', '2026-11-05')],
    [topic('EXPIRED', '2020-01-01', -1)],
    [topic('OTHER', '2026-11-05', True)],
    [topic('OTHER', '2026-11-05', '1')],
])
def test_suspect_topic_identity_or_count_is_not_silently_purged(setup, bad_rows):
    module, root = setup
    memory = seed(root, bad_rows)
    before = {path: path.read_bytes() for path in memory.glob('*.json')}
    with pytest.raises(module.PayloadError, match='EXISTING_MEMORY_INVALID'):
        save(module, root)
    assert all(path.read_bytes() == raw for path, raw in before.items())
    assert not list((root / 'yijing_history').glob('[!.]*.json'))
