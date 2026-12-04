"""Exclusive Host metadata publication: interruption cannot poison a new native SID."""
from __future__ import annotations

import asyncio
import errno
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from tests.test_server.test_engine_user_ownership import (
    APP, BASE, SESSION, USER, agents_dir as agents_dir, client as client,
    engine as engine, stop_engine as stop_engine,
)


async def _context(tmp_path):
    from soulbot.sessions import InMemorySessionService
    service = InMemorySessionService()
    session = await service.create_session('app', 'alice', agent_name='a', session_id='same')
    root = tmp_path / 'agent/.soulrun_cache'
    return SimpleNamespace(agent=SimpleNamespace(_engine_data_root=root, engine_backend='soulrun'),
                           session=session, session_service=service, run_config=None)


@pytest.mark.asyncio
async def test_partial_first_write_never_publishes_and_healthy_retry_claims(tmp_path, monkeypatch):
    from soulbot import engine_identity as identity
    ctx = await _context(tmp_path)
    original = json.dump

    def fail(value, stream, **kwargs):
        stream.write('{"schema": "partial')
        stream.flush()
        raise OSError(errno.ENOSPC, 'synthetic partial owner write')

    monkeypatch.setattr(json, 'dump', fail)
    with pytest.raises(Exception) as failure:
        await identity.claim_context(ctx)
    assert failure.value.__class__.__name__ in {'OSError', 'EngineOwnerStorageError'}
    target = identity._binding_path(ctx.agent._engine_data_root, 'same')
    assert not target.exists(), 'A failed first write must not publish a poisoned owner'
    monkeypatch.setattr(json, 'dump', original)
    await identity.claim_context(ctx)
    assert identity.binding_user(ctx.agent._engine_data_root, 'same', 'app') == 'alice'
    assert target.stat().st_nlink == 1
    assert list(ctx.agent._engine_data_root.iterdir()) == []
    assert [p for p in target.parent.iterdir()] == [target]


@pytest.mark.parametrize('phase', ['write', 'flush', 'fsync', 'fdopen', 'publish'])
@pytest.mark.asyncio
async def test_failure_before_publish_has_no_final_binding_and_can_retry(tmp_path, monkeypatch, phase):
    from soulbot import _owner_publication as publication
    from soulbot import engine_identity as identity
    ctx = await _context(tmp_path)
    original_fdopen = publication.os.fdopen
    original_publish = publication._publish_no_replace
    original_fsync = publication.os.fsync

    def fail(*args, **kwargs):
        raise OSError(errno.ENOSPC, 'synthetic staging failure')

    class BrokenStream:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.stream.close()

        def write(self, text):
            if phase == 'write':
                return fail()
            return self.stream.write(text)

        def flush(self):
            if phase == 'flush':
                return fail()
            return self.stream.flush()

        def fileno(self):
            return self.stream.fileno()

    if phase in {'write', 'flush'}:
        monkeypatch.setattr(publication.os, 'fdopen', lambda *a, **kw: BrokenStream(original_fdopen(*a, **kw)))
    elif phase == 'fdopen':
        monkeypatch.setattr(publication.os, 'fdopen', fail)
    elif phase == 'fsync':
        monkeypatch.setattr(publication.os, 'fsync', fail)
    else:
        monkeypatch.setattr(publication, '_publish_no_replace', fail)
    with pytest.raises(identity.EngineOwnerStorageError, match='ENGINE_OWNER_PUBLICATION_FAILED'):
        await identity.claim_context(ctx)
    target = identity._binding_path(ctx.agent._engine_data_root, 'same')
    assert not target.exists()
    assert list(target.parent.iterdir()) == []
    monkeypatch.setattr(publication.os, 'fdopen', original_fdopen)
    monkeypatch.setattr(publication.os, 'fsync', original_fsync)
    monkeypatch.setattr(publication, '_publish_no_replace', original_publish)
    await identity.claim_context(ctx)
    assert identity.binding_user(ctx.agent._engine_data_root, 'same', 'app') == 'alice'


def test_real_exclusive_publish_does_not_replace_an_existing_file(tmp_path):
    from soulbot._owner_publication import publish_owner
    target = tmp_path / 'owners/owner.json'
    publish_owner(target, {'user': 'alice'})
    raw = target.read_bytes()
    with pytest.raises(FileExistsError):
        publish_owner(target, {'user': 'bob'})
    assert target.read_bytes() == raw
    assert target.stat().st_nlink == 1
    assert list(target.parent.iterdir()) == [target]


@pytest.mark.parametrize('existing', ['foreign', 'corrupt'])
@pytest.mark.asyncio
async def test_publish_race_retains_existing_binding_and_refuses_other_owner(tmp_path, monkeypatch, existing):
    from soulbot import _owner_publication as publication
    from soulbot import engine_identity as identity
    ctx = await _context(tmp_path)
    original = publication._publish_no_replace
    raced = []

    def race(source, target):
        value = json.loads(source.read_text(encoding='utf-8'))
        value['user_id'] = 'bob'
        raw = json.dumps(value).encode('utf-8') if existing == 'foreign' else b'{'
        target.write_bytes(raw)
        raced.append(raw)
        original(source, target)

    monkeypatch.setattr(publication, '_publish_no_replace', race)
    with pytest.raises(identity.EngineOwnershipError):
        await identity.claim_context(ctx)
    target = identity._binding_path(ctx.agent._engine_data_root, 'same')
    assert target.read_bytes() == raced[0]
    assert list(target.parent.iterdir()) == [target]


@pytest.mark.parametrize('when', ['before_publish', 'after_publish'])
def test_process_exit_leaves_absent_or_complete_owner_and_retry_is_safe(tmp_path, when):
    from soulbot import engine_identity as identity
    root = tmp_path / 'agent/.soulrun_cache'
    code = '''
import asyncio,os,sys
from pathlib import Path
from types import SimpleNamespace
from soulbot import _owner_publication as p
from soulbot.engine_identity import claim_context
from soulbot.sessions import InMemorySessionService
original=p._publish_no_replace
def interrupted(source,target):
    if sys.argv[2]=='after_publish':original(source,target)
    os._exit(73)
p._publish_no_replace=interrupted
async def main():
    service=InMemorySessionService()
    session=await service.create_session('app','alice',agent_name='a',session_id='same')
    ctx=SimpleNamespace(agent=SimpleNamespace(_engine_data_root=Path(sys.argv[1]),engine_backend='soulrun'),session=session,session_service=service,run_config=None)
    await claim_context(ctx)
asyncio.run(main())
'''
    env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONPATH': str(Path(identity.__file__).resolve().parents[1])}
    child = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', code, str(root), when],
                           cwd=tmp_path, env=env, capture_output=True, text=True, timeout=15, check=False)
    assert child.returncode == 73, child.stderr
    target = identity._binding_path(root, 'same')
    assert target.exists() == (when == 'after_publish')
    if target.exists():
        assert target.stat().st_nlink == 1
        assert identity.binding_user(root, 'same', 'app') == 'alice'
    ctx = asyncio.run(_context(tmp_path))
    asyncio.run(identity.claim_context(ctx))
    assert identity.binding_user(root, 'same', 'app') == 'alice'
    assert list(root.iterdir()) == []


def test_storage_failure_is_retryable_api_503_before_run_registration(client, stop_engine, monkeypatch):
    from soulbot import _owner_publication as publication

    def fail(*args, **kwargs):
        raise OSError(errno.ENOSPC, 'synthetic staging failure')

    monkeypatch.setattr(publication.json, 'dump', fail)
    response = client.post('/runs', json={'app_name': APP, 'user_id': USER, 'session_id': SESSION,
                                         'new_message': {'parts': [{'text': 'synthetic never dispatched'}]}})
    assert response.status_code == 503
    assert response.json() == {'detail': {'code': 'ENGINE_OWNER_PUBLICATION_FAILED'}}
    assert client.get(BASE + '/runs').json() == []


@pytest.mark.parametrize(('platform', 'flag'), [('linux', 1), ('darwin', 4)])
@pytest.mark.parametrize('collision', [False, True])
def test_posix_exclusive_rename_bridge_uses_no_replace_and_preserves_errors(monkeypatch, platform, flag, collision):
    import ctypes
    from soulbot import _owner_publication as publication
    calls = []

    class NativeCall:
        def __call__(self, *args):
            calls.append(args)
            return -1 if collision else 0

    call = NativeCall()
    library = SimpleNamespace(renameat2=call, renamex_np=call)
    monkeypatch.setattr(publication, 'os', SimpleNamespace(name='posix', fsencode=os.fsencode))
    monkeypatch.setattr(publication, 'sys', SimpleNamespace(platform=platform))
    monkeypatch.setattr(publication, 'ctypes', SimpleNamespace(CDLL=lambda *a, **kw: library,
                        c_int=ctypes.c_int, c_char_p=ctypes.c_char_p, c_uint=ctypes.c_uint,
                        get_errno=lambda: errno.EEXIST))
    if collision:
        with pytest.raises(FileExistsError):
            publication._publish_no_replace(Path('source'), Path('target'))
    else:
        publication._publish_no_replace(Path('source'), Path('target'))
    assert len(calls) == 1 and calls[0][-1] == flag
    if platform == 'linux':
        assert calls[0] == (-100, b'source', -100, b'target', 1)
    else:
        assert calls[0] == (b'source', b'target', 4)


def test_unsupported_atomic_primitive_refuses_without_unsafe_fallback(tmp_path, monkeypatch):
    from soulbot import _owner_publication as publication
    target = tmp_path / 'owner.json'
    target.write_bytes(b'foreign owner')
    monkeypatch.setattr(publication, 'os', SimpleNamespace(name='posix', fsencode=os.fsencode))
    monkeypatch.setattr(publication, 'sys', SimpleNamespace(platform='unsupported-posix'))
    with pytest.raises(OSError) as failure:
        publication._publish_no_replace(tmp_path / 'staged', target)
    assert failure.value.errno == errno.ENOTSUP
    assert target.read_bytes() == b'foreign owner'


@pytest.mark.parametrize('code', ['RUN_TERMINAL_RECONCILIATION_PENDING', 'RUN_DELETION_RECEIPT_CAPACITY'])
@pytest.mark.parametrize('action', ['delete', 'end'])
def test_lifecycle_storage_refusal_has_explicit_503_without_mutation(client, monkeypatch, code, action):
    from soulbot.runs import RunDeletionCapacityError, TerminalReconciliationPendingError
    runtime = client.app.state.soulbot_runtime
    error = TerminalReconciliationPendingError if code == 'RUN_TERMINAL_RECONCILIATION_PENDING' else RunDeletionCapacityError

    async def refuse(*args, **kwargs):
        raise error('synthetic lifecycle refusal')

    monkeypatch.setattr(runtime.run_manager, 'run_session_action', refuse)
    if action == 'delete':
        response = client.delete(BASE)
    else:
        response = client.post(BASE + '/engine/stopped/end')
    assert response.status_code == 503
    assert response.json() == {'detail': {'code': code}}
    assert client.get(BASE).status_code == 200
    assert client.get(BASE + '/runs').json() == []
