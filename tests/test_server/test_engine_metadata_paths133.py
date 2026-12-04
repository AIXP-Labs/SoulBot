"""Reject pre-existing links in the Host sidecar namespace before reads/writes."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import subprocess
from contextlib import asynccontextmanager

import pytest

from soulbot import engine_identity as identity
from tests.test_server.test_engine_physical_identity133 import context, old_binding


def junction(link, target):
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == 'nt':
        result = subprocess.run([str(Path(os.environ['SYSTEMROOT']) / 'System32/cmd.exe'),
                                 '/d', '/c', 'mklink', '/J', str(link), str(target)],
                                capture_output=True, timeout=10, check=False)
        assert result.returncode == 0, result.stderr.decode(errors='replace')
        assert link.lstat().st_file_attributes & 0x400
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('shape', ['metadata', 'digest', 'owners', 'locks'])
async def test_sidecar_ancestor_links_refuse_claim_before_external_write(tmp_path, shape):
    root = tmp_path / 'managed/Agent133/.soulrun_cache'
    root.mkdir(parents=True)
    outside = tmp_path / 'synthetic_external'
    outside.mkdir()
    (outside / 'canary').write_bytes(b'synthetic133')
    state = identity.host_state_root(root)
    link = {'metadata': state.parent, 'digest': state, 'owners': state / 'owners',
            'locks': state / '.host_sessions.lifecycle'}[shape]
    junction(link, outside)
    before = {str(p.relative_to(outside)): p.read_bytes() for p in outside.rglob('*') if p.is_file()}
    with pytest.raises(identity.EngineOwnershipError):
        await identity.claim_context(await context(root))
    assert identity.binding_user(root, 'same133', 'app') is None
    assert {str(p.relative_to(outside)): p.read_bytes() for p in outside.rglob('*') if p.is_file()} == before
    assert list(root.iterdir()) == []


@pytest.mark.parametrize('shape', ['metadata', 'digest', 'owners'])
def test_sidecar_ancestor_links_cannot_supply_an_existing_owner(tmp_path, shape):
    root = tmp_path / 'managed/Agent133/.soulrun_cache'
    root.mkdir(parents=True)
    outside = tmp_path / 'synthetic_external'
    outside.mkdir()
    original = old_binding(root)
    raw = original.read_bytes()
    state = identity.host_state_root(root)
    location = {'metadata': state.parent, 'digest': state, 'owners': state / 'owners'}[shape]
    # Move only the synthetic, inactive metadata subtree; no lifecycle fence exists.
    assert not list(location.rglob('*.lock'))
    moved = outside / location.name
    location.rename(moved)
    junction(location, moved)
    assert identity.binding_user(root, 'same133', 'app') is None
    assert next(moved.rglob('*.json')).read_bytes() == raw


@pytest.mark.asyncio
async def test_plain_sidecar_claim_and_existing_fence_inode_are_preserved(tmp_path):
    root = tmp_path / 'managed/Agent133/.soulrun_cache'
    root.mkdir(parents=True)
    await identity.claim_context(await context(root))
    locks = list(identity.host_state_root(root).glob('.host_sessions.lifecycle/*.lock'))
    assert len(locks) == 1
    before = locks[0].stat()
    await identity.claim_context(await context(root))
    after = locks[0].stat()
    assert (before.st_dev, before.st_ino) == (after.st_dev, after.st_ino)
    assert identity.binding_user(root, 'same133', 'app') == 'alice'
    assert list(root.iterdir()) == []


@pytest.mark.asyncio
async def test_metadata_is_rechecked_after_waiting_for_the_fence(tmp_path, monkeypatch):
    root = tmp_path / 'managed/Agent133/.soulrun_cache'
    root.mkdir(parents=True)
    outside = tmp_path / 'synthetic_external'
    outside.mkdir()
    (outside / 'canary').write_bytes(b'synthetic133')
    original = identity.session_lifecycle_lock
    waiting = asyncio.Event()

    @asynccontextmanager
    async def observed(*args, **kwargs):
        waiting.set()
        async with original(*args, **kwargs):
            yield

    async with identity.engine_session_lock(root, 'same133'):
        monkeypatch.setattr(identity, 'session_lifecycle_lock', observed)
        task = asyncio.create_task(identity.claim_context(await context(root)))
        await asyncio.wait_for(waiting.wait(), 2)
        junction(identity.host_state_root(root) / 'owners', outside)
    with pytest.raises(identity.EngineOwnershipError):
        await asyncio.wait_for(task, 2)
    assert [p.name for p in outside.iterdir()] == ['canary']
    assert (outside / 'canary').read_bytes() == b'synthetic133'


@pytest.mark.asyncio
async def test_existing_binding_read_io_failure_is_retryable_storage_error(tmp_path, monkeypatch):
    root = tmp_path / 'managed/Agent133/.soulrun_cache'
    root.mkdir(parents=True)
    target = old_binding(root)
    raw = target.read_bytes()
    original = Path.read_text

    def fail(path, *args, **kwargs):
        if path == target:
            raise PermissionError('synthetic read unavailable')
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', fail)
    with pytest.raises(identity.EngineOwnerStorageError) as failure:
        await identity.claim_context(await context(root))
    assert isinstance(failure.value.__cause__, OSError)
    assert identity.binding_user(root, 'same133', 'app') is None
    assert target.read_bytes() == raw
