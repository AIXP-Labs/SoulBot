"""Real standalone tools under filesystem failure, process death and concurrent processes; no model calls."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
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
def writer(request, tmp_path):
    program = tmp_path / 'program'
    (program / 'tool_dirs').mkdir(parents=True)
    tool = program / 'tool_dirs/save_record.py'
    shutil.copyfile(request.param, tool)
    spec = importlib.util.spec_from_file_location('isolated_storage_writer', tool)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, program, tool


def payload(program, name='request', question='Synthetic storage test'):
    value = dict(question=question, hexagram=dict(name='Test', symbol='T', upper='U', lower='L'),
                 changed_hexagram=None, changing_lines=[], interpretation_summary='Synthetic',
                 five_hexagram_synthesis='Synthetic', advice_summary='Synthetic',
                 topic_keyword='STORAGE_TEST', advice_gist='Synthetic')
    path = program / f'_tmp_{name}.json'
    path.write_text(json.dumps(value), encoding='utf-8')
    return path


def save(writer, path, **kwargs):
    module, program, _ = writer
    return module.save(program, path, session_id='session', memory_enabled=True, now=NOW, **kwargs)


def history(program):
    return sorted((program / 'yijing_history').glob('[!.]*.json'))


def memory(program):
    root = program / 'yijing_memory'
    return json.loads((root / 'recent_episodes.json').read_bytes()), json.loads((root / 'recurring_topics.json').read_bytes())


def test_concurrent_processes_keep_every_record_and_memory_increment(writer):
    _, program, tool = writer
    paths = [payload(program, str(i), f'Synthetic {i}') for i in range(8)]

    def run(item):
        index, path = item
        result = subprocess.run([sys.executable, '-B', str(tool), '--program-dir', str(program), '--payload-file', str(path),
                                 '--session-id', f's-{index}', '--now', NOW.isoformat()], capture_output=True, timeout=30)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(run, enumerate(paths)))
    assert len({row['record_path'] for row in results}) == len(history(program)) == 8
    assert {json.loads(path.read_bytes())['question'] for path in history(program)} == {f'Synthetic {i}' for i in range(8)}
    episodes, topics = memory(program)
    assert len(episodes) == topics['recurring_topics'][0]['occurrence_count'] == 8
    audit = json.loads((program / 'yijing_history/.audit_log.json').read_bytes())
    assert len([row for row in audit if row['event_type'] == 'write']) == 8


@pytest.mark.parametrize('scope', ('episode', 'topic', 'audit'))
def test_transient_existing_state_read_failure_preserves_all_old_data(writer, monkeypatch, scope):
    module, program, _ = writer
    first = payload(program, 'first')
    save(writer, first)
    second = payload(program, 'second')
    targets = {'episode': program / 'yijing_memory/recent_episodes.json', 'topic': program / 'yijing_memory/recurring_topics.json',
               'audit': program / 'yijing_history/.audit_log.json'}
    target = targets[scope]
    before = {path: path.read_bytes() for folder in ('yijing_history', 'yijing_memory') for path in (program / folder).glob('*.json')}
    original = Path.read_bytes
    failed = False

    def fail_once(path):
        nonlocal failed
        if path == target and not failed:
            failed = True
            raise OSError('injected transient read failure')
        return original(path)

    monkeypatch.setattr(Path, 'read_bytes', fail_once)
    with pytest.raises(OSError, match='transient read'):
        save(writer, second)
    assert failed and second.exists()
    assert all(path.read_bytes() == raw for path, raw in before.items())
    assert len(history(program)) == 1
    assert not (program / 'yijing_history' / module.STATE_DIR / 'pending.json').exists()


@pytest.mark.parametrize('name,content', [('recent_episodes.json', b'{broken'), ('recurring_topics.json', b'[]')])
def test_corrupt_existing_memory_is_never_reinitialized(writer, name, content):
    module, program, _ = writer
    root = program / 'yijing_memory'
    root.mkdir()
    target = root / name
    target.write_bytes(content)
    path = payload(program)
    with pytest.raises(module.PayloadError, match='INVALID'):
        save(writer, path)
    assert target.read_bytes() == content and path.exists() and history(program) == []


@pytest.mark.parametrize('scope', ('episode', 'topic', 'audit', 'record'))
def test_failed_commit_then_retry_is_exactly_one_save(writer, monkeypatch, scope):
    module, program, _ = writer
    path = payload(program)
    original = module._atomic_write
    failed = False

    def fail_once(target, raw):
        nonlocal failed
        match = {'episode': target.name == module.EPISODES_FILE, 'topic': target.name == module.TOPICS_FILE,
                 'audit': target.name == module.AUDIT_FILE,
                 'record': target.parent.name == module.HISTORY_DIR and not target.name.startswith('.')}[scope]
        if match and not failed:
            failed = True
            raise OSError('injected commit failure')
        return original(target, raw)

    monkeypatch.setattr(module, '_atomic_write', fail_once)
    with pytest.raises(OSError, match='commit failure'):
        save(writer, path, operation_id='stable-operation')
    assert failed and path.exists() and history(program) == []
    result = save(writer, path, operation_id='stable-operation')
    episodes, topics = memory(program)
    assert result['save_status'] == 'success' and len(history(program)) == len(episodes) == 1
    assert topics['recurring_topics'][0]['occurrence_count'] == 1


def test_failed_new_record_never_removes_existing_retained_history(writer, monkeypatch):
    module, program, _ = writer
    path = payload(program)
    root = program / 'yijing_history'
    root.mkdir()
    base = module.validate_record(json.loads(path.read_bytes()))
    base.update(module.AI_FLAGS)
    before = {}
    for i in range(100):
        old = root / f'old_{i:03}.json'
        raw = json.dumps(dict(base, timestamp=(NOW - timedelta(days=1, seconds=i)).isoformat())).encode()
        old.write_bytes(raw)
        before[old] = raw
    original = module._atomic_write

    def fail_record(target, raw):
        if target.parent == root and not target.name.startswith(('.', 'old_')):
            raise OSError('injected disk full')
        return original(target, raw)

    monkeypatch.setattr(module, '_atomic_write', fail_record)
    with pytest.raises(OSError, match='disk full'):
        save(writer, path)
    assert len(history(program)) == 100 and all(old.read_bytes() == raw for old, raw in before.items())


@pytest.mark.parametrize('failure', ('prepared-process-death', 'committed-process-death', 'commit-marker-uncertain', 'receipt-write'))
def test_recover_after_process_death_or_uncertain_commit(writer, failure):
    _, program, tool = writer
    path = payload(program)
    script = '''
import importlib.util,json,os,sys
from pathlib import Path
from datetime import datetime,timezone
spec=importlib.util.spec_from_file_location('writer',sys.argv[1]);w=importlib.util.module_from_spec(spec);spec.loader.exec_module(w)
original=w._atomic_write;mode=sys.argv[4]
def injected(target,raw):
    if mode=='receipt-write' and target.parent.name=='receipts': raise OSError('receipt unavailable')
    result=original(target,raw)
    if mode=='prepared-process-death' and target.name==w.EPISODES_FILE: os._exit(91)
    if target.name=='pending.json' and json.loads(raw)['phase']=='committed':
        if mode=='committed-process-death': os._exit(92)
        if mode=='commit-marker-uncertain': raise OSError('marker response lost')
    return result
w._atomic_write=injected
w.save(Path(sys.argv[2]),Path(sys.argv[3]),session_id='session',memory_enabled=True,now=datetime(2026,11,5,12,tzinfo=timezone.utc),operation_id='crash-test')
'''
    killed = subprocess.run([sys.executable, '-B', '-c', script, str(tool), str(program), str(path), failure], capture_output=True, timeout=20)
    assert killed.returncode != 0
    result = save(writer, path, operation_id='crash-test')
    episodes, topics = memory(program)
    assert result['save_status'] == 'success' and len(history(program)) == len(episodes) == 1
    assert topics['recurring_topics'][0]['occurrence_count'] == 1
    assert not path.exists()
    assert not (program / 'yijing_history/._save_record/pending.json').exists()


def test_replay_after_consumed_payload_and_recreated_request(writer):
    _, program, _ = writer
    path = payload(program)
    first = save(writer, path, operation_id='once')
    second = save(writer, path, operation_id='once')
    again = payload(program, 'retry-name')
    third = save(writer, again, operation_id='once')
    assert first['record_path'] == second['record_path'] == third['record_path']
    assert second['idempotent_replay'] and third['idempotent_replay'] and not again.exists()
    assert len(history(program)) == len(memory(program)[0]) == 1


def test_operation_id_conflict_preserves_new_payload(writer):
    module, program, _ = writer
    save(writer, payload(program), operation_id='once')
    newer = payload(program, question='Different logical operation')
    with pytest.raises(module.PayloadError, match='OPERATION_ID_CONFLICT'):
        save(writer, newer, operation_id='once')
    assert newer.exists() and len(history(program)) == 1


def test_default_consumed_payload_replays_but_new_request_is_distinct(writer):
    _, program, _ = writer
    path = payload(program)
    first = save(writer, path)
    replay = save(writer, path)
    assert replay['idempotent_replay'] and replay['record_path'] == first['record_path']
    payload(program)
    new = save(writer, path)
    assert not new['idempotent_replay'] and len(history(program)) == 2


def test_payload_cleanup_failure_is_committed_and_retryable(writer, monkeypatch):
    _, program, _ = writer
    path = payload(program)
    original = Path.unlink
    failed = False

    def fail_once(target, *args, **kwargs):
        nonlocal failed
        if target == path and not failed:
            failed = True
            raise PermissionError('payload temporarily locked')
        return original(target, *args, **kwargs)

    monkeypatch.setattr(Path, 'unlink', fail_once)
    first = save(writer, path, operation_id='cleanup')
    assert first['save_status'] == 'success' and not first['payload_consumed']
    assert any('PAYLOAD_CLEANUP_PENDING' in item for item in first['warnings'])
    second = save(writer, path, operation_id='cleanup')
    assert second['idempotent_replay'] and not path.exists() and len(history(program)) == 1


def test_version_capacity_and_receipt_contract(writer):
    module, program, _ = writer
    result = save(writer, payload(program))
    assert module.MAX_RECORD_BYTES == (16 * 1024 if module.HAS_RECEIPTS else 10 * 1024)
    assert ('artifacts' in result) is module.HAS_RECEIPTS
    assert all(row['ai_generated'] and row['ai_provider'] == 'soulbot' for row in memory(program)[0])


def test_busy_first_lock_does_not_write_before_acquisition(writer, monkeypatch):
    module, program, _ = writer
    history = program / "yijing_history"
    history.mkdir()
    path = history / ".save_record.lock"

    def occupied(*_):
        raise PermissionError("busy synthetic lock")

    if module.os.name == "nt":
        monkeypatch.setattr("msvcrt.locking", occupied)
    else:
        monkeypatch.setattr("fcntl.flock", occupied)
    monkeypatch.setattr(module, "LOCK_TIMEOUT_SECONDS", 0)
    with pytest.raises(RuntimeError, match="SAVE_RECORD_BUSY"):
        with module._package_lock(history):
            pytest.fail("busy lock admitted")
    assert path.stat().st_size == 0


def test_concurrent_retries_of_one_request_commit_once(writer):
    _, program, tool = writer
    path = payload(program)

    def retry(_):
        result = subprocess.run([sys.executable, '-B', str(tool), '--program-dir', str(program), '--payload-file', str(path),
                                 '--session-id', 'shared', '--operation-id', 'shared-request'], capture_output=True, timeout=30)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(retry, range(6)))
    assert len({row['record_path'] for row in results}) == len(history(program)) == len(memory(program)[0]) == 1
    assert sum(not row['idempotent_replay'] for row in results) == 1
    assert (program / "yijing_history" / ".save_record.lock").read_bytes() == b"\0"


def test_retention_delete_failure_restores_all_old_files(writer, monkeypatch):
    module, program, _ = writer
    monkeypatch.setattr(module, 'MAX_RECORDS', 2)
    first = save(writer, payload(program, 'first', 'First'))
    save(writer, payload(program, 'second', 'Second'))
    old = Path(first['record_path'])
    before = {path: path.read_bytes() for folder in ('yijing_history', 'yijing_memory') for path in (program / folder).glob('*.json')}
    path = payload(program, 'third')
    original = Path.unlink

    def fail_delete(target, *args, **kwargs):
        if target == old:
            raise PermissionError('retention candidate locked')
        return original(target, *args, **kwargs)

    monkeypatch.setattr(Path, 'unlink', fail_delete)
    with pytest.raises(PermissionError, match='candidate locked'):
        save(writer, path)
    assert len(history(program)) == 2 and path.exists()
    assert all(target.read_bytes() == raw for target, raw in before.items())


def test_existing_audit_corruption_is_preserved(writer):
    module, program, _ = writer
    root = program / 'yijing_history'
    root.mkdir()
    audit = root / '.audit_log.json'
    audit.write_bytes(b'[{"old":true},BROKEN')
    path = payload(program)
    with pytest.raises(module.PayloadError, match='INVALID'):
        save(writer, path)
    assert audit.read_bytes() == b'[{"old":true},BROKEN' and path.exists() and history(program) == []


def test_writer_lock_has_a_bounded_wait(writer, monkeypatch):
    module, program, _ = writer
    root = program / 'yijing_history'
    root.mkdir()
    path = payload(program)
    monkeypatch.setattr(module, 'LOCK_TIMEOUT_SECONDS', 0.05)
    with module._package_lock(root):
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(save, writer, path)
            with pytest.raises(RuntimeError, match='SAVE_RECORD_BUSY'):
                future.result(timeout=3)
    assert path.exists() and history(program) == []


def test_operation_replay_never_overwrites_a_changed_committed_record(writer):
    _, program, _ = writer
    result = save(writer, payload(program), operation_id='committed')
    target = Path(result['record_path'])
    target.write_bytes(b'{"external_change":true}')
    with pytest.raises(RuntimeError, match='COMMITTED_RECORD_UNAVAILABLE'):
        save(writer, program / '_tmp_request.json', operation_id='committed')
    assert target.read_bytes() == b'{"external_change":true}' and len(history(program)) == 1


def test_receipt_retention_is_bounded(writer, monkeypatch):
    module, program, _ = writer
    monkeypatch.setattr(module, 'MAX_OPERATION_RECEIPTS', 3)
    for index in range(5):
        save(writer, payload(program, str(index)), operation_id=f'operation-{index}')
    assert len(list((program / 'yijing_history' / module.STATE_DIR / 'receipts').glob('*.json'))) == 3


def test_receipt_rejects_paths_outside_the_managed_data_scopes(writer, tmp_path):
    module, program, _ = writer
    save(writer, payload(program), operation_id='guard')
    receipt_path = next((program / 'yijing_history' / module.STATE_DIR / 'receipts').glob('*.json'))
    receipt = json.loads(receipt_path.read_bytes())
    outside = tmp_path / 'outside.json'
    outside.write_bytes(b'private fixture')
    receipt['result']['record_path'] = str(outside)
    receipt_path.write_text(json.dumps(receipt), encoding='utf-8')
    with pytest.raises(module.PayloadError, match='receipt record path'):
        save(writer, program / '_tmp_request.json', operation_id='guard')
    assert outside.read_bytes() == b'private fixture'


def test_pending_payload_receipt_survives_budget_pressure(writer, monkeypatch):
    module, program, _ = writer
    monkeypatch.setattr(module, 'MAX_OPERATION_RECEIPTS', 2)
    held = payload(program, 'held')
    original = Path.unlink

    def locked(target, *args, **kwargs):
        if target == held:
            raise PermissionError('held request')
        return original(target, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'unlink', locked)
        first = save(writer, held, operation_id='held')
        assert not first['payload_consumed']
        save(writer, payload(program, 'second'), operation_id='second')
        save(writer, payload(program, 'third'), operation_id='third')
        receipts = list((program / 'yijing_history' / module.STATE_DIR / 'receipts').glob('*.json'))
        assert len(receipts) == 2 and any(json.loads(path.read_bytes())['result']['payload_consumed'] is False for path in receipts)
    replay = save(writer, held, operation_id='held')
    assert replay['idempotent_replay'] and replay['payload_consumed'] and len(history(program)) == 3


def test_evicted_receipt_cannot_cause_a_second_business_write(writer, monkeypatch):
    module, program, _ = writer
    monkeypatch.setattr(module, 'MAX_OPERATION_RECEIPTS', 2)
    save(writer, payload(program, 'first'), operation_id='first')
    save(writer, payload(program, 'second'), operation_id='second')
    save(writer, payload(program, 'third'), operation_id='third')
    retry = payload(program, 'first')
    with pytest.raises(RuntimeError, match='OPERATION_ALREADY_COMMITTED'):
        save(writer, retry, operation_id='first')
    assert len(history(program)) == len(memory(program)[0]) == 3 and retry.exists()


def test_full_receipt_budget_of_locked_payloads_fails_before_a_new_commit(writer, monkeypatch):
    module, program, _ = writer
    monkeypatch.setattr(module, 'MAX_OPERATION_RECEIPTS', 1)
    held = payload(program, 'held')
    original = Path.unlink

    def locked(target, *args, **kwargs):
        if target == held:
            raise PermissionError('held request')
        return original(target, *args, **kwargs)

    monkeypatch.setattr(Path, 'unlink', locked)
    save(writer, held, operation_id='held')
    newer = payload(program, 'new')
    with pytest.raises(RuntimeError, match='PAYLOAD_CLEANUP_REQUIRED'):
        save(writer, newer, operation_id='new')
    assert newer.exists() and len(history(program)) == len(memory(program)[0]) == 1


def test_retained_receipt_has_no_copy_of_user_text_or_memory_topic(writer):
    _, program, _ = writer
    result = save(writer, payload(program, question='PRIVATE_QUESTION_BODY'), operation_id='metadata')
    assert result['memory']['topic_keyword'] == 'STORAGE_TEST'
    root = program / 'yijing_history/._save_record'
    assert not (root / 'pending.json').exists()
    raw = next((root / 'receipts').glob('*.json')).read_text(encoding='utf-8')
    assert 'PRIVATE_QUESTION_BODY' not in raw and 'STORAGE_TEST' not in raw
    assert json.loads(raw)['result']['memory']['topic_keyword'] is None


@pytest.mark.parametrize('enabled', (True, False))
def test_confirmed_clear_serializes_history_and_enabled_memory_and_preserves_audit(writer, enabled):
    module, program, _ = writer
    first = save(writer, payload(program), operation_id='first')
    before_memory = {path: path.read_bytes() for path in (program / 'yijing_memory').glob('*.json')}
    result = module.clear_history(program, session_id='session', confirmed=False, confirmation_response='approve',
                                  memory_enabled=enabled, now=NOW)
    assert result['clear_status'] == 'success' and result['records_deleted'] == 1 and history(program) == []
    if enabled:
        episodes, topics = memory(program)
        assert episodes == [] and topics['recurring_topics'] == []
    else:
        assert all(path.read_bytes() == raw for path, raw in before_memory.items())
    audit = json.loads((program / 'yijing_history/.audit_log.json').read_bytes())
    assert [row['event_type'] for row in audit] == ['write', 'confirm', 'clear']
    with pytest.raises(RuntimeError, match='COMMITTED_RECORD_UNAVAILABLE'):
        save(writer, program / '_tmp_request.json', operation_id='first')
    assert history(program) == [] and not Path(first['record_path']).exists()


@pytest.mark.parametrize('response', ('reject', 'timeout'))
def test_rejected_or_timed_out_clear_only_records_confirmation(writer, response):
    module, program, _ = writer
    save(writer, payload(program))
    before = {path: path.read_bytes() for folder in ('yijing_history', 'yijing_memory') for path in (program / folder).glob('*.json')
              if path.name != '.audit_log.json'}
    result = module.clear_history(program, session_id='session', confirmed=False, confirmation_response=response, now=NOW)
    assert result['clear_status'] == 'cancelled' and result['records_deleted'] == 0
    assert all(path.read_bytes() == raw for path, raw in before.items())
    audit = json.loads((program / 'yijing_history/.audit_log.json').read_bytes())
    assert audit[-1]['event_type'] == 'confirm' and audit[-1]['user_response'] == response


def test_clear_without_confirmation_has_no_business_effect(writer):
    module, program, _ = writer
    save(writer, payload(program))
    with pytest.raises(module.PayloadError, match='CLEAR_CONFIRMATION_REQUIRED'):
        module.clear_history(program, session_id='session', confirmed=False)
    assert len(history(program)) == len(memory(program)[0]) == 1


def test_clear_delete_failure_rolls_back_memory_audits_and_history(writer, monkeypatch):
    module, program, _ = writer
    result = save(writer, payload(program))
    old = Path(result['record_path'])
    before = {path: path.read_bytes() for folder in ('yijing_history', 'yijing_memory') for path in (program / folder).glob('*.json')}
    original = Path.unlink

    def locked(target, *args, **kwargs):
        if target == old:
            raise PermissionError('record locked')
        return original(target, *args, **kwargs)

    monkeypatch.setattr(Path, 'unlink', locked)
    with pytest.raises(PermissionError, match='record locked'):
        module.clear_history(program, session_id='session', confirmed=True, now=NOW)
    assert all(path.read_bytes() == raw for path, raw in before.items())


@pytest.mark.parametrize('options', (['--clear-history', '--operation-id', 'ignored'], ['--payload-file', '_tmp_missing.json', '--confirmed']))
def test_cli_rejects_options_for_the_wrong_action_before_writing(writer, options, capsys):
    module, program, _ = writer
    assert module.main(['--program-dir', str(program), *options]) == module.EXIT_USAGE
    assert 'appl' in capsys.readouterr().err
    assert not (program / 'yijing_history').exists()


def test_clear_reports_locked_request_payload_without_claiming_full_deletion(writer, monkeypatch):
    module, program, _ = writer
    path = payload(program)
    original = Path.unlink

    def locked(target, *args, **kwargs):
        if target == path:
            raise PermissionError('payload held')
        return original(target, *args, **kwargs)

    monkeypatch.setattr(Path, 'unlink', locked)
    save(writer, path)
    with pytest.raises(RuntimeError, match='CLEAR_PAYLOAD_CLEANUP_PENDING'):
        module.clear_history(program, session_id='session', confirmed=True, now=NOW)
    assert path.exists() and len(history(program)) == len(memory(program)[0]) == 1


@pytest.mark.parametrize('phase', ('prepared', 'committed'))
def test_clear_process_death_recovers_without_reviving_deleted_records(writer, phase):
    module, program, tool = writer
    save(writer, payload(program), operation_id='original')
    script = '''
import importlib.util,json,os,sys
from pathlib import Path
spec=importlib.util.spec_from_file_location('writer',sys.argv[1]);w=importlib.util.module_from_spec(spec);spec.loader.exec_module(w)
original=w._atomic_write;phase=sys.argv[3]
def injected(target,raw):
    result=original(target,raw)
    if phase=='prepared' and target.name==w.EPISODES_FILE: os._exit(95)
    if phase=='committed' and target.name=='pending.json' and json.loads(raw)['phase']=='committed': os._exit(96)
    return result
w._atomic_write=injected
w.clear_history(Path(sys.argv[2]),session_id='session',confirmed=True)
'''
    interrupted = subprocess.run([sys.executable, '-B', '-c', script, str(tool), str(program), phase], capture_output=True, timeout=20)
    assert interrupted.returncode in (95, 96), interrupted.stderr
    result = module.clear_history(program, session_id='session', confirmed=True)
    assert result['clear_status'] == 'success' and history(program) == []
    episodes, topics = memory(program)
    assert episodes == [] and topics['recurring_topics'] == []
    audit = json.loads((program / 'yijing_history/.audit_log.json').read_bytes())
    assert [row['event_type'] for row in audit] == ['write', 'confirm', 'clear']
    if phase == 'committed':
        assert result['idempotent_replay']


def test_concurrent_save_and_confirmed_clear_share_one_consistent_order(writer):
    _, program, tool = writer
    paths = [payload(program, str(i), f'Concurrent {i}') for i in range(5)]

    def run(index):
        args = ['--clear-history', '--confirmed'] if index == 5 else ['--payload-file', str(paths[index]), '--operation-id', f'save-{index}']
        result = subprocess.run([sys.executable, '-B', str(tool), '--program-dir', str(program), '--session-id', 'session', *args],
                                capture_output=True, timeout=30)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(run, range(6)))
    episodes, topics = memory(program)
    assert len(history(program)) == len(episodes)
    counts = topics['recurring_topics']
    assert (counts[0]['occurrence_count'] if counts else 0) == len(episodes)
    audit = json.loads((program / 'yijing_history/.audit_log.json').read_bytes())
    last_clear = next(index for index, row in enumerate(audit) if row['event_type'] == 'clear')
    assert len([row for row in audit[last_clear + 1:] if row['event_type'] == 'write']) == len(episodes)
