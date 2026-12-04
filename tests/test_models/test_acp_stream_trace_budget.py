"""Budgeted diagnostics must remain useful after the prefix and never gate text."""
import hashlib
import json
import os
import threading

import pytest

from soulbot.models import acp_llm as module
from soulbot.models import _stream_trace_writer as writer_module
from soulbot.models._stream_trace_writer import StreamTraceWriter, write_trace_payload
from soulbot.privacy import opaque_runtime_ref


def test_long_trace_has_complete_hashes_anonymous_identity_and_bounded_tail(tmp_path, monkeypatch):
    path = tmp_path / 'trace.jsonl'
    monkeypatch.setenv('SOULBOT_ACP_STREAM_TRACE', str(path))
    trace = module._StreamBoundaryTrace(session='private-session', agent='private-agent',
        provider_session='private-native', model='private-model', provider='codex',
        root='private-root', invocation='private-invocation', branch='private-branch',
        unknown='private-extra')
    chunks = [f'第{i}\r\n' if i % 3 else '━' * 5 for i in range(6201)]
    boundary_digest = hashlib.sha256()
    metadata_digest = hashlib.sha256()
    for index, chunk in enumerate(chunks):
        trace.note('message_text', chunk)
        boundary_digest.update(len(chunk).to_bytes(8, 'big'))
        boundary_digest.update(chunk.encode('utf-8'))
        metadata_digest.update(b'\x01')
        for value in (len(chunk), len(chunk) - len(chunk.lstrip('\r\n')),
                      len(chunk) - len(chunk.rstrip('\r\n')), index % 3 == 0):
            metadata_digest.update(int(value).to_bytes(8, 'big'))
    trace.note('thought_text', 'private-thought')
    metadata_digest.update(b'\x02')
    for value in (len('private-thought'), 0, 0, 0):
        metadata_digest.update(value.to_bytes(8, 'big'))
    assert len(trace._records) == 4000
    assert len(trace._tail) == 128
    trace.flush()
    data = json.loads(path.read_text())
    assert data['schema'] == 'acp_stream_boundary.v1'
    assert data['chunks_recorded'] == 4000 and data['chunks_dropped'] == 2202
    assert data['total_chunks'] == 6202
    assert data['kinds'] == {'message_text': 6201, 'thought_text': 1}
    assert data['text_chars'] == len(''.join(chunks)) + len('private-thought')
    assert data['message_chars'] == len(''.join(chunks))
    assert data['message_content_sha256'] == hashlib.sha256(''.join(chunks).encode()).hexdigest()
    assert data['message_boundaries_sha256'] == boundary_digest.hexdigest()
    assert data['boundary_metadata_sha256'] == metadata_digest.hexdigest()
    assert data['tail_records'][0]['seq'] == 6075
    assert data['tail_records'][-1]['seq'] == 6202
    assert data['chunks_without_boundary_record'] == 2074
    assert data['capture_state'] == 'head_tail'
    assert data['correlation']['provider'] == 'codex'
    assert data['correlation']['session_ref'] == opaque_runtime_ref('private-session')
    assert data['correlation']['provider_session_ref'] == opaque_runtime_ref('private-native')
    assert 'private-' not in path.read_text()
    first_id = data['trace_id']
    trace.note('message_text', 'next reply')
    trace.flush()
    second = json.loads(path.read_text().splitlines()[1])
    assert first_id != second['trace_id']
    assert second['total_chunks'] == 1
    assert second['tail_records'] == []


def test_content_hash_ignores_chunking_but_boundary_hash_detects_it(tmp_path, monkeypatch):
    monkeypatch.setenv('SOULBOT_ACP_STREAM_TRACE', str(tmp_path / 'trace.jsonl'))
    first, second = module._StreamBoundaryTrace(), module._StreamBoundaryTrace()
    for chunk in ('a', '😀\ud800', 'b'):
        first.note('message_text', chunk)
    second.note('message_text', 'a😀\ud800b')
    a, b = first._snapshot(), second._snapshot()
    assert a['message_content_sha256'] == b['message_content_sha256']
    assert a['message_boundaries_sha256'] != b['message_boundaries_sha256']


@pytest.mark.asyncio
@pytest.mark.parametrize('callback', [False, True])
@pytest.mark.parametrize('writer_result', [False, 'error'])
async def test_over_six_thousand_chunks_survive_failed_diagnostic_delivery(
        tmp_path, monkeypatch, callback, writer_result):
    monkeypatch.setenv('SOULBOT_ACP_STREAM_TRACE', str(tmp_path / 'trace.jsonl'))
    captured = []

    def submit(path, payload):
        captured.append(payload)
        if writer_result == 'error':
            raise OSError('private failure text')
        return False

    monkeypatch.setattr(module, 'submit_stream_trace', submit)
    monkeypatch.setattr(module._StreamBoundaryTrace, 'flush', lambda self: pytest.fail('sync disk on stream'))
    chunks = [f'{i}\n' for i in range(6203)]

    class Client:
        async def query_stream(self, prompt):
            for chunk in chunks:
                if callback:
                    self.callback({'sessionUpdate': 'agent_message_chunk',
                                   'content': {'type': 'text', 'text': chunk}})
                yield chunk

    client = Client()
    if callback:
        client.set_update_callback = lambda value: setattr(client, 'callback', value)
    output = [value async for kind, value in module._query_stream_with_activity(
        client, 'secret prompt', engine_session_id='secret-session',
        provider_session_id='secret-native', trace_context={'provider': 'codex', 'model': 'secret-model'})
        if kind == 'message_text']
    assert output == chunks
    assert captured[0]['total_chunks'] == len(chunks)
    assert captured[0]['stream_outcome'] == 'completed'
    assert captured[0]['message_content_sha256'] == hashlib.sha256(''.join(chunks).encode()).hexdigest()
    assert 'secret' not in json.dumps(captured)
    assert not (tmp_path / 'trace.jsonl').exists()


@pytest.mark.asyncio
async def test_cancelled_consumer_still_submits_bounded_interrupted_summary(tmp_path, monkeypatch):
    monkeypatch.setenv('SOULBOT_ACP_STREAM_TRACE', str(tmp_path / 'trace.jsonl'))
    captured = []
    monkeypatch.setattr(module, 'submit_stream_trace', lambda path, payload: captured.append(payload))

    class Client:
        async def query_stream(self, prompt):
            yield 'first'
            yield 'unconsumed'

    stream = module._query_stream_with_activity(Client(), 'prompt')
    assert await anext(stream) == ('message_text', 'first')
    await stream.aclose()
    assert captured[0]['stream_outcome'] == 'interrupted'
    assert captured[0]['total_chunks'] == 1


@pytest.mark.asyncio
async def test_snapshot_failure_cannot_replace_a_successful_stream(tmp_path, monkeypatch):
    monkeypatch.setenv('SOULBOT_ACP_STREAM_TRACE', str(tmp_path / 'trace.jsonl'))

    def fail(self, **kwargs):
        raise RuntimeError('diagnostic snapshot failure')

    monkeypatch.setattr(module._StreamBoundaryTrace, '_snapshot', fail)

    class Client:
        async def query_stream(self, prompt):
            yield 'complete answer'

    assert [item async for item in module._query_stream_with_activity(Client(), 'prompt')] == [
        ('message_text', 'complete answer')]


def test_rotation_keeps_complete_json_lines_inside_fixed_disk_budget(tmp_path):
    path = tmp_path / 'trace.jsonl'
    for index in range(40):
        assert write_trace_payload(path, {'i': index, 'metadata': 'x' * 80}, max_bytes=250, backups=2)
    files = [path, tmp_path / 'trace.jsonl.1', tmp_path / 'trace.jsonl.2']
    assert all(item.stat().st_size <= 250 for item in files)
    rows = [json.loads(line) for item in reversed(files) for line in item.read_text().splitlines()]
    assert [row['i'] for row in rows] == list(range(34, 40))
    assert not (tmp_path / 'trace.jsonl.3').exists()
    before = path.read_bytes()
    assert not write_trace_payload(path, {'large': 'x' * 400}, max_bytes=250)
    assert path.read_bytes() == before
    assert not write_trace_payload(tmp_path / 'invalid.jsonl', {'bad': object()})


def test_legacy_oversized_segments_are_migrated_with_complete_recent_lines(tmp_path):
    path = tmp_path / 'trace.jsonl'
    legacy = ''.join(json.dumps({'i': i}) + '\n' for i in range(100))
    path.write_text(legacy, encoding='utf-8')
    (tmp_path / 'trace.jsonl.1').write_text(legacy, encoding='utf-8')
    assert write_trace_payload(path, {'new': True}, max_bytes=100, backups=2)
    segments = [path, tmp_path / 'trace.jsonl.1', tmp_path / 'trace.jsonl.2']
    for segment in segments:
        if segment.exists():
            assert segment.stat().st_size <= 100
            assert all(isinstance(json.loads(line), dict) for line in segment.read_text().splitlines())
    assert json.loads(path.read_text().splitlines()[-1]) == {'new': True}
    assert not list(tmp_path.glob('*.tmp'))


def test_bounded_writer_drops_without_waiting_and_shutdown_never_blocks(tmp_path):
    entered, release = threading.Event(), threading.Event()

    def slow_write(path, payload):
        entered.set()
        release.wait(2)
        return True

    writer = StreamTraceWriter(max_pending=1, write=slow_write)
    try:
        assert writer.submit(tmp_path / 'trace', {})
        assert entered.wait(1)
        assert writer.submit(tmp_path / 'trace', {})
        assert not writer.submit(tmp_path / 'trace', {})
        assert writer.stats()['dropped_queue_full'] == 1
        assert writer.stats()['pending'] == 2  # one worker + one queue slot
        assert not writer.drain(timeout=0)
        assert not writer.close(timeout=0)
        assert writer._thread.daemon
        assert not writer.submit(tmp_path / 'trace', {})
        assert writer.stats()['dropped_closed'] == 1
    finally:
        release.set()
        assert writer.drain(timeout=2)
        assert writer.close(timeout=1)
    assert writer.stats()['written'] == 2


def test_background_io_failure_is_counted_and_worker_can_close(tmp_path):
    def fail(path, payload):
        raise PermissionError('private diagnostic')

    writer = StreamTraceWriter(write=fail)
    try:
        assert writer.submit(tmp_path / 'trace', {})
        assert writer.drain(timeout=1)
        assert writer.stats()['write_failed'] == 1
        assert writer.stats()['written'] == 0
    finally:
        assert writer.close(timeout=1)


def test_cross_process_lock_contention_loses_only_the_diagnostic(tmp_path):
    path = tmp_path / 'trace.jsonl'
    assert write_trace_payload(path, {'before': True})
    before = path.read_bytes()
    with (tmp_path / 'trace.jsonl.lock').open('r+b') as lock:
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            assert not write_trace_payload(path, {'contended': True})
            assert path.read_bytes() == before
        finally:
            lock.seek(0)
            if os.name == 'nt':
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
    assert write_trace_payload(path, {'after': True})
    assert [json.loads(line) for line in path.read_text().splitlines()] == [
        {'before': True}, {'after': True}]


def test_queue_loss_counter_is_queryable_and_carried_into_later_records(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    captured = []

    def write(path, payload):
        entered.set()
        release.wait(2)
        captured.append(payload)
        return True

    writer = StreamTraceWriter(max_pending=1, write=write)
    monkeypatch.setattr(writer_module, '_writer', writer)
    try:
        assert writer_module.submit_stream_trace(tmp_path / 'trace', {})
        assert entered.wait(1)
        assert writer_module.submit_stream_trace(tmp_path / 'trace', {})
        assert not writer_module.submit_stream_trace(tmp_path / 'trace', {})
        assert writer_module.stream_trace_stats()['dropped_queue_full'] == 1
        release.set()
        assert writer_module.drain_stream_traces(timeout=1)
        assert writer_module.submit_stream_trace(tmp_path / 'trace', {})
        assert writer_module.drain_stream_traces(timeout=1)
        assert captured[-1]['writer_stats_before_submit']['dropped_queue_full'] == 1
    finally:
        release.set()
        assert writer.close(timeout=1)
