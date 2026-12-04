"""Outer Host metadata I/O shares atomic publication's pre-admission error contract."""
from __future__ import annotations

import errno
from pathlib import Path

import pytest

from tests.test_server.test_engine_owner_publication import _context
from tests.test_server.test_engine_user_ownership import (
    BASE, agents_dir as agents_dir, client as client, engine as engine, stop_engine as stop_engine,
)


@pytest.mark.parametrize('phase', ['root', 'state', 'owners', 'fence'])
@pytest.mark.asyncio
async def test_outer_owner_directory_failure_is_retryable_and_never_publishes(tmp_path, monkeypatch, phase):
    from soulbot import engine_identity as identity
    ctx = await _context(tmp_path)
    root = ctx.agent._engine_data_root
    target = identity._binding_path(root, ctx.session.id)
    state = identity.host_state_root(root)
    bad = {'root': root, 'state': state, 'owners': target.parent,
           'fence': state / '.host_sessions.lifecycle'}[phase]
    original = Path.mkdir

    def fail(path, *args, **kwargs):
        if path == bad:
            raise OSError(errno.ENOSPC, 'synthetic Host directory failure')
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'mkdir', fail)
    with pytest.raises(identity.EngineOwnerStorageError, match='ENGINE_OWNER_PUBLICATION_FAILED') as failure:
        await identity.claim_context(ctx)
    assert isinstance(failure.value.__cause__, OSError)
    assert not target.exists()
    monkeypatch.setattr(Path, 'mkdir', original)
    await identity.claim_context(ctx)
    assert identity.binding_user(root, ctx.session.id, ctx.session.app_name) == ctx.session.user_id


@pytest.mark.parametrize('action', ['delete', 'end'])
def test_deletion_reconciliation_refusal_is_503_without_session_mutation(client, stop_engine, monkeypatch, action):
    from soulbot.runs import RunDeletionReconciliationPendingError
    runtime = client.app.state.soulbot_runtime

    async def refuse(*args, **kwargs):
        raise RunDeletionReconciliationPendingError('synthetic reservation reconciliation pending')

    monkeypatch.setattr(runtime.run_manager, 'run_session_action', refuse)
    response = client.delete(BASE) if action == 'delete' else client.post(BASE + '/engine/stopped/end')
    assert response.status_code == 503
    assert response.json() == {'detail': {'code': 'RUN_DELETION_RECONCILIATION_PENDING'}}
    assert client.get(BASE).status_code == 200
    assert client.get(BASE + '/runs').json() == []
