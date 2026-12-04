"""The staged standalone readers never expose uncommitted storage projections."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tests.public_programs import public_program_path

ROOT = Path(__file__).resolve().parents[2]
PACKAGES = dict(zip(('active', 'stock'), (
    public_program_path('examples/simple/Soul_Agent/aiap/soulbot_yijing_divination_aiap'),
    ROOT / 'examples/simple/aiap_store/soulbot_yijing_divination_aiap',
), strict=True))
if os.environ.get('SOULBOT_STORAGE_STAGE'):
    PACKAGES = {name: Path(os.environ['SOULBOT_STORAGE_STAGE']) / name for name in PACKAGES}
NOW = datetime(2026, 11, 5, 12, tzinfo=timezone.utc)


def imported(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    # The fixture imports these standalones before checking the child loader's writes.
    exec(compile(path.read_bytes(), str(path), 'exec', dont_inherit=True), module.__dict__)
    return module


@pytest.fixture(params=('active', 'stock'))
def storage(request, tmp_path):
    program = tmp_path / 'program'
    tools = program / 'tool_dirs'
    tools.mkdir(parents=True)
    for name in ('save_record.py', 'repeat_guard.py'):
        shutil.copyfile(PACKAGES[request.param] / 'tool_dirs' / name, tools / name)
    writer = imported(tools / 'save_record.py', 'snapshot_writer_' + request.param)
    guard = imported(tools / 'repeat_guard.py', 'snapshot_guard_' + request.param)
    return writer, guard, program


def payload(program, name, question):
    value = dict(question=question, hexagram=dict(name='Test', symbol='T', upper='U', lower='L'),
                 changed_hexagram=None, changing_lines=[], interpretation_summary='Synthetic',
                 five_hexagram_synthesis=None, advice_summary='Synthetic',
                 topic_keyword='Snapshot test', advice_gist='Synthetic')
    path = program / ('_tmp_' + name + '.json')
    path.write_text(json.dumps(value), encoding='utf-8')
    return path


def save(writer, program, name, question):
    return writer.save(program, payload(program, name, question), session_id='test', memory_enabled=True,
                       now=NOW, operation_id=name)


def interrupt_save(program, phase):
    incoming = payload(program, 'interrupted', 'UNCOMMITTED_PRIVATE_QUESTION')
    script = '''
import importlib.util,json,os,sys
from pathlib import Path
from datetime import datetime,timezone
spec=importlib.util.spec_from_file_location('writer',sys.argv[1]);w=importlib.util.module_from_spec(spec);spec.loader.exec_module(w)
original=w._atomic_write;phase=sys.argv[4]
def interrupted(target,raw):
    result=original(target,raw)
    if phase=='prepared' and target.parent.name==w.HISTORY_DIR and not target.name.startswith('.'): os._exit(93)
    if phase=='committed' and target.name=='pending.json' and json.loads(raw)['phase']=='committed': os._exit(94)
    return result
w._atomic_write=interrupted
w.save(Path(sys.argv[2]),Path(sys.argv[3]),session_id='test',memory_enabled=True,now=datetime(2026,11,5,12,tzinfo=timezone.utc),operation_id='interrupted')
'''
    result = subprocess.run([sys.executable, '-B', '-c', script, str(program / 'tool_dirs/save_record.py'),
                             str(program), str(incoming), phase], capture_output=True, timeout=20)
    assert result.returncode == (93 if phase == 'prepared' else 94), result.stderr


def test_snapshot_contains_detached_committed_history_and_enabled_memory(storage):
    writer, _, program = storage
    result = save(writer, program, 'one', 'Committed synthetic question')
    audit = program / 'yijing_history/.audit_log.json'
    audit.write_text('[{"private_audit":"AUDIT_BODY_MUST_NOT_BE_EXPORTED"}]', encoding='utf-8')
    (program / 'yijing_history/.private.json').write_text('{"private":"HIDDEN_BODY"}', encoding='utf-8')
    before = {path: path.read_bytes() for folder in ('yijing_history', 'yijing_memory')
              for path in (program / folder).glob('*.json')}
    snapshot = writer.read_snapshot(program)
    assert snapshot['status'] == 'ok' and snapshot['snapshot_status'] == 'success' and snapshot['complete'] is True
    assert snapshot['history_file_count'] == len(snapshot['history']) == 1
    assert snapshot['history'][0]['file'] == Path(result['record_path']).name
    assert snapshot['history'][0]['record']['question'] == 'Committed synthetic question'
    assert snapshot['history'][0]['sha256'] == result['record_sha256']
    assert len(snapshot['memory']['recent_episodes']) == 1
    assert snapshot['memory']['present'] == {'recurring_topics': True, 'recent_episodes': True}
    assert snapshot['audit_excluded'] is True and snapshot['excluded']['audit'] == 1
    assert 'AUDIT_BODY_MUST_NOT_BE_EXPORTED' not in json.dumps(snapshot)
    assert 'HIDDEN_BODY' not in json.dumps(snapshot)
    assert all(path.read_bytes() == raw for path, raw in before.items())
    snapshot['history'][0]['record']['question'] = 'Changed in memory only'
    assert json.loads(Path(result['record_path']).read_bytes())['question'] == 'Committed synthetic question'


@pytest.mark.parametrize('phase', ('prepared', 'committed'))
def test_pending_snapshot_and_guard_require_recovery_without_reading_or_recovering(storage, phase):
    writer, guard, program = storage
    save(writer, program, 'old', 'Old committed question')
    interrupt_save(program, phase)
    pending = program / 'yijing_history/._save_record/pending.json'
    raw = pending.read_bytes()
    assert json.loads(raw)['phase'] == phase
    snapshot = writer.read_snapshot(program)
    assert snapshot['status'] == 'degraded' and snapshot['snapshot_status'] == 'RECOVERY_REQUIRED'
    assert snapshot['complete'] is False and snapshot['history'] == []
    assert 'UNCOMMITTED_PRIVATE_QUESTION' not in json.dumps(snapshot)
    assert pending.read_bytes() == raw
    command = [sys.executable, '-B', str(program / 'tool_dirs/save_record.py'), '--read-snapshot', '--program-dir', str(program)]
    cli = subprocess.run(command, capture_output=True, timeout=10)
    assert cli.returncode == writer.EXIT_USAGE
    assert json.loads(cli.stdout)['snapshot_status'] == 'RECOVERY_REQUIRED'
    assert b'UNCOMMITTED_PRIVATE_QUESTION' not in cli.stdout and pending.read_bytes() == raw
    inventory = guard.inspect_history(program / 'yijing_history', 'UNCOMMITTED_PRIVATE_QUESTION', now=NOW)
    assert inventory['status'] == 'degraded' and 'RECOVERY_REQUIRED' in inventory['warnings']
    assert inventory['exact_matches'] == []
    assert inventory['exact_match_count'] is inventory['valid_record_count'] is inventory['business_file_count'] is None
    assert pending.read_bytes() == raw
    audit_before_recover = (program / 'yijing_history/.audit_log.json').read_bytes()
    recovery = writer.recover_storage(program)
    assert recovery['status'] == 'ok' and recovery['recovery_status'] == 'recovered'
    assert recovery['phase'] == phase and recovery['kind'] == 'save' and recovery['pending_remaining'] is False
    assert 'UNCOMMITTED_PRIVATE_QUESTION' not in json.dumps(recovery)
    assert (program / 'yijing_history/.audit_log.json').read_bytes() == audit_before_recover
    recovered = writer.read_snapshot(program)
    assert recovered['status'] == 'ok'
    assert len(recovered['history']) == len(recovered['memory']['recent_episodes']) == (1 if phase == 'prepared' else 2)


@pytest.mark.parametrize('rollback', (False, True))
def test_concurrent_snapshot_waits_for_complete_commit_or_rollback(storage, monkeypatch, rollback):
    writer, _, program = storage
    save(writer, program, 'old', 'Old committed question')
    incoming = payload(program, 'new', 'New pending question')
    entered, release = threading.Event(), threading.Event()
    original = writer._atomic_write
    def pause_after_history(target, raw):
        result = original(target, raw)
        if target.parent.name == writer.HISTORY_DIR and not target.name.startswith('.'):
            entered.set()
            assert release.wait(5), 'Test failed to release writer'
            if rollback:
                raise OSError('Injected failure after history publication')
        return result
    monkeypatch.setattr(writer, '_atomic_write', pause_after_history)
    with ThreadPoolExecutor(max_workers=2) as pool:
        write = pool.submit(writer.save, program, incoming, session_id='test', memory_enabled=True,
                            now=NOW, operation_id='new')
        assert entered.wait(3)
        read = pool.submit(writer.read_snapshot, program)
        try:
            with pytest.raises(TimeoutError):
                read.result(timeout=0.1)
        finally:
            release.set()
        if rollback:
            with pytest.raises(OSError, match='Injected failure'):
                write.result(timeout=5)
        else:
            write.result(timeout=5)
        snapshot = read.result(timeout=5)
    assert snapshot['status'] == 'ok'
    expected = 1 if rollback else 2
    assert len(snapshot['history']) == len(snapshot['memory']['recent_episodes']) == expected


@pytest.mark.parametrize('rollback', (False, True))
def test_guard_in_another_process_waits_for_commit_or_rollback(storage, monkeypatch, rollback):
    writer, _, program = storage
    save(writer, program, 'old', 'Old committed question')
    incoming = payload(program, 'new', 'New question')
    entered, release = threading.Event(), threading.Event()
    original = writer._atomic_write
    def pause_after_history(target, raw):
        result = original(target, raw)
        if target.parent.name == writer.HISTORY_DIR and not target.name.startswith('.'):
            entered.set()
            assert release.wait(5)
            if rollback:
                raise OSError('Injected rollback')
        return result
    monkeypatch.setattr(writer, '_atomic_write', pause_after_history)
    with ThreadPoolExecutor(max_workers=1) as pool:
        write = pool.submit(writer.save, program, incoming, session_id='test', memory_enabled=True,
                            now=NOW, operation_id='new')
        assert entered.wait(3)
        reader = subprocess.Popen([sys.executable, '-B', str(program / 'tool_dirs/repeat_guard.py'),
                                   '--history-dir', str(program / 'yijing_history'), '--question', 'New question',
                                   '--now', NOW.isoformat()], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            try:
                with pytest.raises(subprocess.TimeoutExpired):
                    reader.communicate(timeout=0.15)
            finally:
                release.set()
            if rollback:
                with pytest.raises(OSError, match='Injected rollback'):
                    write.result(timeout=5)
            else:
                write.result(timeout=5)
            stdout, stderr = reader.communicate(timeout=5)
            assert reader.returncode == 0, stderr
            assert json.loads(stdout)['exact_match_count'] == (0 if rollback else 1)
        finally:
            if reader.poll() is None:
                reader.terminate()
                reader.communicate(timeout=5)


def test_snapshot_lock_timeout_is_explicit_without_unbounded_wait(storage, monkeypatch):
    writer, _, program = storage
    save(writer, program, 'one', 'Synthetic question')
    monkeypatch.setattr(writer, 'LOCK_TIMEOUT_SECONDS', 0.05)
    with writer._package_lock(program / 'yijing_history'):
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(writer.read_snapshot, program).result(timeout=3)
    assert result['status'] == 'degraded' and result['snapshot_status'] == 'LOCK_BUSY'
    assert result['history'] == [] and result['complete'] is False


def test_snapshot_cli_and_action_arguments_are_unambiguous(storage):
    writer, _, program = storage
    save(writer, program, 'one', 'Synthetic question')
    command = [sys.executable, '-B', str(program / 'tool_dirs/save_record.py'), '--program-dir', str(program), '--read-snapshot']
    result = subprocess.run(command, capture_output=True, text=True, encoding='utf-8', timeout=10)
    assert result.returncode == 0, result.stderr
    value = json.loads(result.stdout)
    assert value['status'] == 'ok' and len(value['history']) == 1
    assert value['memory']['enabled'] is True and value['audit_excluded'] is True
    for extra in (['--operation-id', 'forbidden'], ['--session-id', 'forbidden'], ['--confirmed'],
                  ['--confirmation-response', 'approve'], ['--now', NOW.isoformat()],
                  ['--payload-file', str(program / '_tmp_missing.json')], ['--clear-history']):
        rejected = subprocess.run([*command, *extra], capture_output=True, timeout=10)
        assert rejected.returncode == writer.EXIT_USAGE
    recover = [sys.executable, '-B', str(program / 'tool_dirs/save_record.py'), '--program-dir', str(program), '--recover-storage']
    no_pending = subprocess.run(recover, capture_output=True, timeout=10)
    assert no_pending.returncode == 0 and json.loads(no_pending.stdout)['recovery_status'] == 'no_pending'
    for extra in (['--operation-id', 'forbidden'], ['--session-id', 'forbidden'], ['--confirmed'],
                  ['--confirmation-response', 'approve'], ['--now', NOW.isoformat()],
                  ['--memory-enabled', 'false'], ['--memory-enabled', 'true'],
                  ['--payload-file', str(program / '_tmp_missing.json')], ['--clear-history'], ['--read-snapshot']):
        rejected = subprocess.run([*recover, *extra], capture_output=True, timeout=10)
        assert rejected.returncode == writer.EXIT_USAGE


def test_guard_without_sibling_writer_fails_closed(storage, tmp_path):
    _, _, program = storage
    tools = tmp_path / 'guard_only'
    tools.mkdir()
    shutil.copyfile(program / 'tool_dirs/repeat_guard.py', tools / 'repeat_guard.py')
    guard = imported(tools / 'repeat_guard.py', 'guard_without_snapshot_writer')
    history = tmp_path / 'standalone_history'
    history.mkdir()
    (history / 'one.json').write_text(json.dumps(dict(question='same', timestamp=NOW.isoformat(),
                                                    hexagram={'name': 'Test'})), encoding='utf-8')
    result = guard.inspect_history(history, 'same', now=NOW)
    assert result['status'] == 'degraded' and 'STORAGE_SNAPSHOT_UNAVAILABLE' in result['warnings']
    assert result['exact_match_count'] is None and result['exact_matches'] == []


def test_guard_sibling_loading_never_creates_package_bytecode(storage):
    writer, _, program = storage
    save(writer, program, 'one', 'same')
    assert not (program / 'tool_dirs/__pycache__').exists(), 'fixture must start without bytecode'
    # -B remains on the process; this deliberate local toggle checks the loader independently of that protection.
    script = "import runpy,sys;sys.dont_write_bytecode=False;sys.argv=sys.argv[1:];runpy.run_path(sys.argv[0],run_name='__main__')"
    result = subprocess.run([sys.executable, '-B', '-c', script, str(program / 'tool_dirs/repeat_guard.py'),
                             '--history-dir', str(program / 'yijing_history'), '--question', 'same', '--now', NOW.isoformat()],
                            capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['exact_match_count'] == 1
    assert not (program / 'tool_dirs/__pycache__').exists()


def test_missing_history_and_absent_memory_are_distinct_from_empty_committed_state(storage):
    writer, guard, program = storage
    memory = program / 'yijing_memory'
    memory.mkdir()
    (memory / 'recent_episodes.json').write_text('[{"private":"MEMORY_WITHOUT_HISTORY"}]', encoding='utf-8')
    missing = writer.read_snapshot(program)
    assert missing['status'] == 'degraded' and missing['snapshot_status'] == 'HISTORY_DIRECTORY_MISSING'
    assert missing['complete'] is False and not (program / 'yijing_history').exists()
    assert missing['history_file_count'] is None and 'MEMORY_WITHOUT_HISTORY' not in json.dumps(missing)
    unavailable = guard.inspect_history(program / 'yijing_history', 'same', now=NOW)
    assert unavailable['status'] == 'degraded' and unavailable['exact_match_count'] is None
    before_memory = (memory / 'recent_episodes.json').read_bytes()
    initialization = writer.recover_storage(program)
    assert initialization['recovery_status'] == 'no_pending' and initialization['history_directory_was_missing'] is True
    assert initialization['recovery_action'] == 'no_op' and initialization['recovered'] is False
    assert (memory / 'recent_episodes.json').read_bytes() == before_memory
    assert not (program / 'yijing_history/.audit_log.json').exists()
    (memory / 'recent_episodes.json').unlink()
    empty = writer.read_snapshot(program)
    assert empty['status'] == 'ok' and empty['history'] == []
    assert empty['memory']['recurring_topics'] is None and empty['memory']['recent_episodes'] is None
    assert empty['memory']['present'] == {'recurring_topics': False, 'recent_episodes': False}
    disabled = writer.read_snapshot(program, memory_enabled=False)
    assert disabled['status'] == 'ok' and disabled['memory']['enabled'] is False


@pytest.mark.parametrize('failure', ('corrupt_memory', 'read_limit'))
def test_snapshot_failure_never_returns_a_partial_history_projection(storage, monkeypatch, failure):
    writer, _, program = storage
    save(writer, program, 'one', 'PRIVATE_HISTORY_BODY')
    if failure == 'corrupt_memory':
        target = program / 'yijing_memory/recent_episodes.json'
        target.write_bytes(b'{broken')
        before = target.read_bytes()
    else:
        monkeypatch.setattr(writer, 'MAX_STATE_BYTES', 8)
    result = writer.read_snapshot(program)
    assert result['status'] == 'degraded' and result['snapshot_status'] == 'READ_FAILED'
    assert result['history'] == [] and result['history_file_count'] is None and result['complete'] is False
    assert 'PRIVATE_HISTORY_BODY' not in json.dumps(result)
    if failure == 'corrupt_memory':
        assert target.read_bytes() == before


def test_recovery_without_pending_is_a_business_and_audit_noop(storage):
    writer, _, program = storage
    empty = writer.recover_storage(program)
    assert empty['status'] == 'ok' and empty['recovery_status'] == 'no_pending'
    assert empty['history_directory_was_missing'] is True
    assert empty['pending_before'] is empty['pending_remaining'] is False and empty['recovered'] is False
    assert not (program / 'yijing_history/.audit_log.json').exists()
    assert not (program / 'yijing_memory').exists()
    save(writer, program, 'one', 'Existing private question')
    before = {path: path.read_bytes() for folder in ('yijing_history', 'yijing_memory')
              for path in (program / folder).glob('*.json')}
    again = writer.recover_storage(program)
    assert again['recovery_status'] == 'no_pending' and 'Existing private question' not in json.dumps(again)
    assert again['history_directory_was_missing'] is False
    assert all(path.read_bytes() == raw for path, raw in before.items())


@pytest.mark.parametrize('phase', ('prepared', 'committed'))
def test_explicit_recovery_respects_interrupted_clear_without_a_new_confirmation(storage, phase):
    writer, _, program = storage
    save(writer, program, 'one', 'Existing private question')
    old_audit = (program / 'yijing_history/.audit_log.json').read_bytes()
    script = '''
import importlib.util,json,os,sys
from pathlib import Path
spec=importlib.util.spec_from_file_location('writer',sys.argv[1]);w=importlib.util.module_from_spec(spec);spec.loader.exec_module(w)
original=w._atomic_write;phase=sys.argv[3]
def interrupted(target,raw):
    result=original(target,raw)
    if phase=='prepared' and target.name==w.EPISODES_FILE: os._exit(95)
    if phase=='committed' and target.name=='pending.json' and json.loads(raw)['phase']=='committed': os._exit(96)
    return result
w._atomic_write=interrupted
w.clear_history(Path(sys.argv[2]),session_id='test',confirmed=True)
'''
    interrupted = subprocess.run([sys.executable, '-B', '-c', script, str(program / 'tool_dirs/save_record.py'),
                                 str(program), phase], capture_output=True, timeout=10)
    assert interrupted.returncode == (95 if phase == 'prepared' else 96), interrupted.stderr
    interrupted_audit = (program / 'yijing_history/.audit_log.json').read_bytes()
    before = writer.read_snapshot(program)
    assert before['snapshot_status'] == 'RECOVERY_REQUIRED'
    recovery = writer.recover_storage(program)
    assert recovery['status'] == 'ok' and recovery['phase'] == phase and recovery['kind'] == 'clear'
    assert recovery['operation_key'] is None and recovery['pending_remaining'] is False
    assert 'Existing private question' not in json.dumps(recovery)
    after = writer.read_snapshot(program)
    assert after['status'] == 'ok'
    assert len(after['history']) == len(after['memory']['recent_episodes']) == (1 if phase == 'prepared' else 0)
    audit = program / 'yijing_history/.audit_log.json'
    assert audit.read_bytes() == (old_audit if phase == 'prepared' else interrupted_audit)
    assert [row['event_type'] for row in json.loads(audit.read_bytes())] == (
        ['write'] if phase == 'prepared' else ['write', 'confirm', 'clear'])
    assert writer.recover_storage(program)['recovery_status'] == 'no_pending'
    assert audit.read_bytes() == (old_audit if phase == 'prepared' else interrupted_audit)


@pytest.mark.parametrize('phase', ('prepared', 'committed'))
def test_recovery_failure_is_content_free_and_keeps_pending_for_another_attempt(storage, monkeypatch, phase):
    writer, _, program = storage
    save(writer, program, 'old', 'Old committed question')
    interrupt_save(program, phase)
    pending = program / 'yijing_history/._save_record/pending.json'
    raw = pending.read_bytes()
    with monkeypatch.context() as patch:
        target = '_restore_transaction' if phase == 'prepared' else '_publish_receipt'
        def failure(*args):
            raise OSError('Synthetic recovery IO failure with PRIVATE_MESSAGE')
        patch.setattr(writer, target, failure)
        result = writer.recover_storage(program)
    assert result['status'] == 'degraded' and result['recovery_status'] == 'RECOVERY_FAILED'
    assert result['complete'] is False and result['pending_remaining'] is True and pending.read_bytes() == raw
    assert 'PRIVATE_MESSAGE' not in json.dumps(result) and 'UNCOMMITTED_PRIVATE_QUESTION' not in json.dumps(result)
    assert writer.read_snapshot(program)['snapshot_status'] == 'RECOVERY_REQUIRED'
    assert writer.recover_storage(program)['status'] == 'ok'


@pytest.mark.parametrize('raw', (b'null', b'[]', b'false', b'{broken'))
def test_invalid_pending_is_not_confused_with_absence_or_replaced_by_a_new_action(storage, raw):
    writer, guard, program = storage
    save(writer, program, 'old', 'Old committed question')
    pending = program / 'yijing_history/._save_record/pending.json'
    pending.write_bytes(raw)
    old_files = {path: path.read_bytes() for folder in ('yijing_history', 'yijing_memory')
                 for path in (program / folder).glob('*.json')}
    assert writer.read_snapshot(program)['snapshot_status'] == 'RECOVERY_REQUIRED'
    recovered = writer.recover_storage(program)
    assert recovered['status'] == 'degraded' and recovered['recovery_status'] == 'RECOVERY_FAILED'
    assert recovered['pending_before'] is not False and recovered['pending_remaining'] is True
    assert pending.read_bytes() == raw
    assert guard.inspect_history(program / 'yijing_history', 'same', now=NOW)['exact_match_count'] is None
    with pytest.raises(writer.PayloadError):
        writer.save(program, payload(program, 'new', 'New question'), session_id='test', memory_enabled=True,
                    now=NOW, operation_id='new')
    with pytest.raises(writer.PayloadError):
        writer.clear_history(program, session_id='test', confirmed=False, confirmation_response='reject', now=NOW)
    assert pending.read_bytes() == raw and all(path.read_bytes() == value for path, value in old_files.items())
