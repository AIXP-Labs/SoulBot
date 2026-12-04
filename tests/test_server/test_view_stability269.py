"""Same-FD verification preserves logical capacity and meters actual requests."""

import hashlib
import os

import pytest

from soulbot.server import host_view_io as module


def test_inplace_rewrite_with_restored_mtime_is_rejected(tmp_path, monkeypatch):
    path = tmp_path / 'card'
    path.write_bytes(b'a' * (128 * 1024))
    original = module._chunks

    def rewrite(reader, info, budget):
        for number, chunk in enumerate(original(reader, info, budget)):
            if number == 0:
                path.write_bytes(b'b' * info.st_size)
                os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
            yield chunk

    monkeypatch.setattr(module, '_chunks', rewrite)
    with pytest.raises(OSError, match='changed'):
        module.digest_prefix(path, 128 * 1024)


def test_two_full_reads_and_eof_requests_share_one_budget(tmp_path):
    path = tmp_path / 'card'
    path.write_bytes(b'header\nbody')
    budget = module.ViewReadBudget()
    token = module._BUDGET.set(budget)
    try:
        module.digest_prefix(path, 4)
        assert getattr(budget, 'requested_bytes', 0) == 2 * path.stat().st_size + 2
        assert budget.bytes_read == path.stat().st_size
    finally:
        module._BUDGET.reset(token)


def test_eight_MiB_file_and_metadata_keep_original_logical_capacity(tmp_path):
    path = tmp_path / 'card'
    raw = b'header\n' + b'x' * (8 * 1024 * 1024 - 7)
    path.write_bytes(raw)
    meta = tmp_path / 'meta'
    meta.write_bytes(b'{}')
    budget = module.ViewReadBudget()
    token = module._BUDGET.set(budget)
    try:
        assert module.read_metadata(meta) == b'{}'
        size, digest, *_ = module.digest_prefix(path, 16)
        assert size == 8 * 1024 * 1024 and digest == hashlib.sha256(raw).hexdigest()
    finally:
        module._BUDGET.reset(token)


def test_verification_uses_shared_logical_quota_without_refunding(tmp_path):
    path = tmp_path / 'card'
    path.write_bytes(b'header\nbody')
    size = path.stat().st_size
    budget = module.ViewReadBudget(total_limit=size)
    token = module._BUDGET.set(budget)
    try:
        module.digest_prefix(path, 4)
        assert budget.requested_bytes == 2 * (size + 1)
        with pytest.raises(module.HostViewResourceLimit, match='total-bytes'):
            module.digest_prefix(path, 4)
        assert budget.bytes_reserved == size
        assert budget.requested_bytes == 2 * (size + 1)
    finally:
        module._BUDGET.reset(token)


def test_empty_file_reads_have_a_finite_attempt_budget(tmp_path, monkeypatch):
    path = tmp_path / 'empty'
    path.write_bytes(b'')
    assert module.MAX_VIEW_FILE_READS == 4096
    monkeypatch.setattr(module, 'MAX_VIEW_FILE_READS', 2)
    budget = module.ViewReadBudget()
    token = module._BUDGET.set(budget)
    try:
        module.digest_prefix(path, 1)
        module.digest_prefix(path, 1)
        with pytest.raises(module.HostViewResourceLimit, match='file-read-count'):
            module.digest_prefix(path, 1)
        assert budget.requested_bytes == 4 and budget.file_reads == 2
    finally:
        module._BUDGET.reset(token)
