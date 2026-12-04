"""Bounded reads retain complete content identity and cancellation ownership."""
import asyncio
import hashlib
import threading

import pytest
from fastapi import HTTPException

from soulbot.server import host_view_io as view_io


def test_complete_hash_and_prefix_use_bounded_reads(tmp_path, monkeypatch):
    raw = b'first header\n' + ('界🙂\n' * 160000).encode()
    path = tmp_path / 'public.txt'
    path.write_bytes(raw)
    opened = view_io._open_plain
    requests = []

    class Reader:
        def __init__(self, reader):
            self.reader = reader

        def read(self, amount):
            assert 0 < amount <= view_io.READ_CHUNK_BYTES
            requests.append(amount)
            return self.reader.read(amount)

        def fileno(self):
            return self.reader.fileno()

        def seek(self, offset):
            return self.reader.seek(offset)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.reader.close()

    def bounded_reader(target):
        reader, info = opened(target)
        return Reader(reader), info

    monkeypatch.setattr(view_io, '_open_plain', bounded_reader)
    size, digest, prefix, _, header, required = view_io.digest_prefix(path, 256 * 1024)
    assert size == len(raw) and digest == hashlib.sha256(raw).hexdigest()
    assert prefix == raw[:256 * 1024] and header == 'first header' and required
    assert len(requests) > 1 and max(requests) == 64 * 1024


def test_required_pause_identity_is_checked_beyond_visible_prefix(tmp_path):
    path = tmp_path / 'public.txt'
    raw = b'header\n' + b'x\n' * 160000 + '⏸ WAITING_USER X/Y gate q1'.encode()
    path.write_bytes(raw)
    size, digest, prefix, _, _, matches = view_io.digest_prefix(path, 256 * 1024,
        required_text=('⏸ WAITING_USER', ' X/Y ', 'gate q1'))
    assert size == len(raw) and digest == hashlib.sha256(raw).hexdigest() and matches
    assert b'gate q1' not in prefix


def test_completed_header_obeys_its_byte_budget(tmp_path):
    path = tmp_path / 'public.txt'
    for text, allowed in [('界界xx', True), ('界界xxx', False)]:
        path.write_text(text + '\nbody', encoding='utf-8')
        token = view_io._BUDGET.set(view_io.ViewReadBudget(metadata_limit=8))
        try:
            if allowed:
                assert view_io.digest_prefix(path, 4)[4] == text
            else:
                with pytest.raises(view_io.HostViewResourceLimit, match='metadata-bytes'):
                    view_io.digest_prefix(path, 4)
        finally:
            view_io._BUDGET.reset(token)


def test_file_metadata_and_aggregate_budgets_are_explicit(tmp_path):
    first, second = tmp_path / 'a', tmp_path / 'b'
    first.write_bytes(b'first\n' + b'a' * 50)
    second.write_bytes(b'second\n' + b'b' * 50)
    token = view_io._BUDGET.set(view_io.ViewReadBudget(total_limit=100, file_limit=80, metadata_limit=20))
    try:
        with pytest.raises(view_io.HostViewResourceLimit, match='metadata-bytes'):
            view_io.read_metadata(first)
        assert view_io.view_budget().bytes_read == 0
        view_io.digest_prefix(first, 16)
        with pytest.raises(view_io.HostViewResourceLimit, match='total-bytes'):
            view_io.digest_prefix(second, 16)
        assert view_io.view_budget().bytes_read == first.stat().st_size
    finally:
        view_io._BUDGET.reset(token)
    token = view_io._BUDGET.set(view_io.ViewReadBudget(file_limit=first.stat().st_size - 1))
    try:
        with pytest.raises(view_io.HostViewResourceLimit, match='file-bytes'):
            view_io.digest_prefix(first, 16)
        assert view_io.view_budget().bytes_read == 0
    finally:
        view_io._BUDGET.reset(token)


def test_unicode_report_window_and_legacy_final_newlines(tmp_path):
    text = 'x' * 65535 + '\r\n界🙂\r尾\n' + '后' * 150
    raw = text.encode()
    path = tmp_path / 'report.txt'
    path.write_bytes(raw)
    offset = 65535
    window, total, digest = view_io.text_window(path, offset, 6)
    assert window == text[offset:offset + 6] and total == len(text)
    assert digest == hashlib.sha256(raw).hexdigest()
    translated = text.replace('\r\n', '\n').replace('\r', '\n')
    window, total, digest = view_io.text_window(path, 0, 65540, translate_newlines=True)
    assert window == translated[:65540] and total == len(translated)
    assert digest == hashlib.sha256(raw).hexdigest()


def test_content_change_during_stream_and_hardlink_are_closed(tmp_path, monkeypatch):
    path = tmp_path / 'block'
    path.write_bytes(b'x\n' * (64 * 1024))
    original = view_io._chunks

    def changed(reader, info, budget):
        for index, chunk in enumerate(original(reader, info, budget)):
            if index == 0:
                with path.open('ab') as writer:
                    writer.write(b'changed')
            yield chunk

    monkeypatch.setattr(view_io, '_chunks', changed)
    with pytest.raises(OSError, match='changed'):
        view_io.digest_prefix(path, 32)
    alias = tmp_path / 'alias'
    alias.hardlink_to(path)
    with pytest.raises(OSError, match='Unsafe'):
        view_io.read_metadata(alias)


@pytest.mark.asyncio
async def test_worker_capacity_and_cancelled_waiter_hold_real_worker_slots():
    entered = [threading.Event(), threading.Event()]
    release = [threading.Event(), threading.Event()]
    tasks = []

    def blocked(index):
        entered[index].set()
        assert release[index].wait(3)
        return index

    async def started():
        while not all(value.is_set() for value in entered):
            await asyncio.sleep(.005)

    try:
        tasks = [asyncio.create_task(view_io.project_host_view(lambda i=i: blocked(i))) for i in range(2)]
        await asyncio.wait_for(started(), 2)
        with pytest.raises(HTTPException) as busy:
            await view_io.project_host_view(lambda: 'must not run')
        assert busy.value.status_code == 503 and busy.value.detail == {'code': 'HOST_VIEW_BUSY'}
        tasks[0].cancel()
        with pytest.raises(asyncio.CancelledError):
            await tasks[0]
        with pytest.raises(HTTPException) as still_busy:
            await view_io.project_host_view(lambda: 'must still not run')
        assert still_busy.value.status_code == 503
    finally:
        for value in release:
            value.set()
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 2)

    async def recovered():
        for _ in range(200):
            try:
                return await view_io.project_host_view(lambda: 'free')
            except HTTPException as exc:
                assert exc.status_code == 503
                await asyncio.sleep(.005)
        raise AssertionError('Finished worker did not release its real capacity')

    assert await recovered() == 'free'


@pytest.mark.asyncio
async def test_limit_exception_is413_and_does_not_leak_context_or_capacity():
    def exceeded():
        assert view_io.has_view_budget()
        raise view_io.HostViewResourceLimit('file-bytes')

    with pytest.raises(HTTPException) as error:
        await view_io.project_host_view(exceeded)
    assert error.value.status_code == 413
    assert error.value.detail == {'code': 'HOST_VIEW_RESOURCE_LIMIT', 'limit': 'file-bytes'}
    assert not view_io.has_view_budget()
    assert await view_io.project_host_view(lambda: view_io.view_budget().bytes_read) == 0


def test_worker_pool_is_usable_from_successive_event_loops():
    assert asyncio.run(view_io.project_host_view(lambda: 'first')) == 'first'
    assert asyncio.run(view_io.project_host_view(lambda: 'second')) == 'second'
