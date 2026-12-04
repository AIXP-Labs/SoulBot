"""New Yijing memories carry tool-owned AI provenance without rewriting old entries."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.public_programs import public_program_path


ROOT = Path(__file__).resolve().parents[2]
STAGE = os.environ.get('SOULBOT_STORAGE_STAGE')
TOOLS = {
    'active': Path(STAGE) / 'active/tool_dirs/save_record.py' if STAGE else
              public_program_path('examples/simple/Soul_Agent/aiap/soulbot_yijing_divination_aiap/tool_dirs/save_record.py'),
    'stock': Path(STAGE) / 'stock/tool_dirs/save_record.py' if STAGE else
             ROOT / 'examples/simple/aiap_store/soulbot_yijing_divination_aiap/tool_dirs/save_record.py',
}
EXPECTED_FLAGS = {
    'ai_generated': True,
    'ai_provider': 'soulbot',
    'content_type': 'ai_generated_divination_cultural_learning',
}
NOW = datetime(2026, 11, 4, 12, tzinfo=timezone.utc)


@pytest.fixture(params=tuple(TOOLS))
def writer(request, tmp_path):
    path = tmp_path / 'isolated_tool/save_record.py'
    path.parent.mkdir()
    shutil.copyfile(TOOLS[request.param], path)
    spec = importlib.util.spec_from_file_location(f'yijing_memory_flags_{request.param}', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, path


def payload(**overrides):
    value = {
        'question': '今年种菜合适吗？',
        'hexagram': {'name': '雷地豫', 'symbol': '䷏', 'upper': '震☳雷', 'lower': '坤☷地'},
        'changed_hexagram': None,
        'changing_lines': [],
        'interpretation_summary': '顺时而动。',
        'five_hexagram_synthesis': None,
        'advice_summary': '循序准备。',
        'topic_keyword': '种菜',
        'advice_gist': '先准备土壤，再少量试种。',
    }
    value.update(overrides)
    return value


def expected_episode(**overrides):
    value = {
        'date': NOW.isoformat(), 'hexagram_name': '雷地豫',
        'topic_keyword': '种菜', 'advice_gist': '先准备土壤，再少量试种。',
        **EXPECTED_FLAGS,
    }
    value.update(overrides)
    return value


def save_memory(writer, memory):
    program = memory.parent
    payload_file = write_payload(program)
    transaction = writer.save(program, payload_file, session_id='test-session', memory_enabled=True,
                              now=NOW, operation_id='0123456789abcdef0123456789abcdef')
    assert transaction['save_status'] == 'success' and transaction['payload_consumed'] is True
    assert not payload_file.exists()
    return transaction['memory'], transaction


def write_payload(program, value=None):
    program.mkdir(parents=True, exist_ok=True)
    path = program / '_tmp_record_flags.json'
    path.write_text(json.dumps(value if value is not None else payload(), ensure_ascii=False),
                    encoding='utf-8')
    return path


def read_episodes(memory):
    value = json.loads((memory / 'recent_episodes.json').read_text(encoding='utf-8'))
    assert isinstance(value, list)  # Existing readers consume a bare array.
    return value


def assert_receipts(receipts):
    assert receipts
    for receipt in receipts:
        raw = Path(receipt['path']).read_bytes()
        assert receipt['kind'] == 'file'
        assert receipt['bytes'] == len(raw)
        assert receipt['sha256'] == hashlib.sha256(raw).hexdigest()


def assert_no_business_write(program):
    history = program / 'yijing_history'
    if history.exists():
        assert {path.name for path in history.iterdir()} <= {'.save_record.lock', '._save_record'}
        assert not list(history.glob('*.json'))
        assert not (history / '._save_record/pending.json').exists()
        assert not list((history / '._save_record').rglob('*.json'))
    assert not list((program / 'yijing_memory').glob('*.json'))


def test_fresh_memory_episode_has_all_tool_owned_ai_flags(writer, tmp_path):
    module, _ = writer
    memory = tmp_path / 'yijing_memory'
    result, transaction = save_memory(module, memory)
    assert result['written'] is True
    assert result['episodes_total'] == 1 and result['episodes_purged'] == 0
    assert read_episodes(memory) == [expected_episode()]
    assert transaction['warnings'] == []
    assert_receipts(transaction['artifacts'])


def test_old_unmarked_and_quarantined_episodes_are_preserved_verbatim(writer, tmp_path):
    module, _ = writer
    memory = tmp_path / 'yijing_memory'
    memory.mkdir()
    old_entries = [
        {'date': '2026-11-01T01:00:00+00:00', 'advice_gist': 'legacy unmarked',
         'legacy_metadata': {'nested': ['unchanged', 1]}},
        {'date': '2026-11-02T02:00:00+00:00', 'topic_keyword': 'suspect',
         'record_status': 'SUSPECT_MAPPING_V1', 'suspect_reason': 'Synthetic quarantine fixture.'},
        {'date': '2026-11-03T03:00:00+00:00', 'advice_gist': 'old provenance',
         'ai_generated': False, 'ai_provider': 'historical-provider', 'content_type': 'manual'},
    ]
    before = deepcopy(old_entries)
    (memory / 'recent_episodes.json').write_text(json.dumps(old_entries), encoding='utf-8')
    result, transaction = save_memory(module, memory)
    assert result['written'] is True and result['episodes_purged'] == 0
    assert read_episodes(memory) == [*before, expected_episode()]
    assert old_entries == before
    assert_receipts(transaction['artifacts'])


def test_memory_retention_and_cap_do_not_relabel_retained_entries(writer, tmp_path):
    module, _ = writer
    memory = tmp_path / 'yijing_memory'
    memory.mkdir()
    retained = [{'date': (NOW - timedelta(days=1) + timedelta(seconds=i)).isoformat(),
                 'legacy_number': i} for i in range(100)]
    expired = {'date': (NOW - timedelta(days=366)).isoformat(), 'legacy_number': 'expired'}
    (memory / 'recent_episodes.json').write_text(json.dumps([expired, *retained]), encoding='utf-8')
    result, transaction = save_memory(module, memory)
    assert result['written'] is True
    assert result['episodes_total'] == 100 and result['episodes_purged'] == 2
    assert read_episodes(memory) == [*retained[1:], expected_episode()]
    assert_receipts(transaction['artifacts'])


def test_ai_flags_are_counted_in_the_existing_entry_byte_limit(writer, tmp_path):
    module, _ = writer
    program = tmp_path / 'program'
    memory = program / 'yijing_memory'
    # Public save bounds advice_gist to 200 chars. A valid long hexagram name reaches
    # the same 4KB episode guard through the real transaction without bypassing sanitization.
    unflagged = expected_episode(hexagram_name='')
    for key in EXPECTED_FLAGS:
        unflagged.pop(key)
    empty_size = len((json.dumps(unflagged, ensure_ascii=False, indent=2) + '\n').encode())
    name = 'a' * (module.MAX_MEMORY_ENTRY_BYTES - empty_size)
    unflagged['hexagram_name'] = name
    assert len((json.dumps(unflagged, ensure_ascii=False, indent=2) + '\n').encode()) == 4096
    assert len((json.dumps(expected_episode(hexagram_name=name), ensure_ascii=False, indent=2) + '\n').encode()) > 4096
    value = payload()
    value['hexagram']['name'] = name
    payload_file = write_payload(program, value)
    original = payload_file.read_bytes()
    assert len(original) < module.MAX_RECORD_BYTES
    with pytest.raises(module.PayloadError, match='episodic entry.*limit is 4096'):
        module.save(program, payload_file, session_id='test-session', memory_enabled=True, now=NOW,
                    operation_id='0123456789abcdef0123456789abcdef')
    assert payload_file.read_bytes() == original
    assert not (memory / 'recent_episodes.json').exists()
    assert_no_business_write(program)


def test_save_writes_flags_and_receipts_match_the_final_bytes(writer, tmp_path):
    module, _ = writer
    program = tmp_path / 'program'
    payload_file = write_payload(program, payload(**EXPECTED_FLAGS))
    result = module.save(program, payload_file, session_id='test-session', memory_enabled=True, now=NOW)
    assert result['status'] == 'ok' and result['memory_episode_written'] is True
    assert result['payload_consumed'] is True and not payload_file.exists()
    assert read_episodes(program / 'yijing_memory') == [expected_episode()]
    artifacts = result['artifacts']
    record_path = Path(result['record_path'])
    assert len(artifacts) == 4
    assert {Path(receipt['path']) for receipt in artifacts} == {
        record_path,
        program / 'yijing_history/.audit_log.json',
        program / 'yijing_memory/recurring_topics.json',
        program / 'yijing_memory/recent_episodes.json',
    }
    assert all(receipt['operation'] == 'created' for receipt in artifacts)
    assert_receipts(artifacts)
    raw = record_path.read_bytes()
    assert result['record_bytes'] == len(raw)
    assert result['record_sha256'] == hashlib.sha256(raw).hexdigest()
    assert all(json.loads(raw)[key] == value for key, value in EXPECTED_FLAGS.items())


@pytest.mark.parametrize('overrides', [
    {'ai_generated': False}, {'ai_provider': 'payload-provider'}, {'content_type': 'human-authored'},
])
def test_payload_cannot_override_tool_owned_provenance(writer, tmp_path, overrides):
    module, _ = writer
    program = tmp_path / 'program'
    payload_file = write_payload(program, payload(**overrides))
    original = payload_file.read_bytes()
    with pytest.raises(module.PayloadError, match='must be'):
        module.save(program, payload_file, session_id=None, memory_enabled=True, now=NOW)
    assert payload_file.exists() and payload_file.read_bytes() == original
    assert not (program / 'yijing_memory').exists()
    assert_no_business_write(program)


def test_cli_preserves_sanitization_and_marks_the_new_episode(writer, tmp_path):
    _, tool = writer
    program = tmp_path / 'program'
    staged_tool = program / 'tool_dirs/save_record.py'
    staged_tool.parent.mkdir(parents=True)
    shutil.copyfile(tool, staged_tool)
    payload_file = write_payload(program, payload(topic_keyword='种菜 https://example.test/a',
                                                  advice_gist='顺势 & 循序'))
    proc = subprocess.run([
        sys.executable, '-B', '-X', 'utf8', str(staged_tool), '--program-dir', str(program),
        '--payload-file', str(payload_file), '--session-id', 'test-session', '--now', NOW.isoformat(),
    ], capture_output=True, text=True, encoding='utf-8', check=False)
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert result['memory_episode_written'] is True and not payload_file.exists()
    assert read_episodes(program / 'yijing_memory') == [expected_episode(advice_gist='顺势 循序')]
    assert result['memory']['sanitizer'] == {
        'topic': ['url removed'], 'gist': ['shell metacharacters removed'],
    }
    assert_receipts(result['artifacts'])
