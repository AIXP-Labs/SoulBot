"""SQLite spellings share Session admission without changing I/O paths."""
from __future__ import annotations
from contextlib import closing

import asyncio
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading

import pytest

from soulbot._path_identity import resolved_path_key, windows_root_key
from soulbot.sessions import DatabaseSessionService
from soulbot.sessions.base_session_service import BaseSessionService


APP, USER, OTHER, SID = 'identity136', 'alice', 'bob', 'same-sid'
WINDOWS = pytest.mark.skipif(os.name != 'nt', reason='Actual Windows filesystem aliases')
ALIASES = ['normalized', pytest.param('extended', marks=WINDOWS),
           pytest.param('case', marks=WINDOWS), pytest.param('extended-case', marks=WINDOWS)]


def _extended(path: Path) -> str:
    return '\\\\?\\' + str(path)


def _pair(tmp_path: Path, spelling: str):
    database = tmp_path / 'sessions.db'
    if spelling == 'normalized':
        (tmp_path / 'alias').mkdir(exist_ok=True)
        alias = os.path.join(str(tmp_path), 'alias', '..', 'sessions.db')
    elif spelling == 'extended':
        alias = _extended(database)
    elif spelling == 'case':
        alias = str(database).upper()
    elif spelling == 'extended-case':
        alias = _extended(database).upper()
    else:
        raise ValueError(spelling)
    return DatabaseSessionService(str(database)), DatabaseSessionService(alias)


@pytest.mark.parametrize(('plain', 'alias'), [
    ('C:\\Agents\\sessions.db', '\\\\?\\c:\\agents\\sessions.db'),
    ('\\\\server\\share\\sessions.db', '\\\\?\\UNC\\SERVER\\SHARE\\sessions.db'),
])
def test_windows_identity_folds_only_dos_and_unc_aliases(plain, alias):
    # UNC is a string-key check; no network share is required or contacted.
    assert windows_root_key(plain) == windows_root_key(alias)
    assert windows_root_key('\\\\?\\Volume{136}\\sessions.db').startswith('\\\\?\\volume{136}\\')
    assert windows_root_key('\\\\.\\C:\\sessions.db') != windows_root_key('C:\\sessions.db')
    assert windows_root_key('\\\\?\\C:\\sessions.db.').endswith('sessions.db.')
    assert windows_root_key('\\\\?\\C:\\sessions.db ').endswith('sessions.db ')


def test_host_helper_imports_remain_compatible():
    from soulbot import _host_engine_paths as host
    from soulbot import _path_identity as common

    assert host.windows_root_key is common.windows_root_key
    assert host.path_key is common.path_key


@pytest.mark.parametrize('spelling', ALIASES)
@pytest.mark.parametrize('operation', ['create', 'delete'])
async def test_public_history_alias_same_task_crud_progresses(tmp_path, spelling, operation):
    service, other = _pair(tmp_path, spelling)
    if operation == 'delete':
        await service.create_session(APP, USER, agent_name='Agent', session_id=SID)
    await service._prepare_history_commit()
    # Deliberately leave the other service cold: its first CRUD initialization
    # must finish before recognizing this task's membership/History admission.
    before_paths = list(tmp_path.glob('.*.lifecycle/*.lock'))
    before = {path: (path.stat().st_dev, path.stat().st_ino) for path in before_paths}
    with closing(sqlite3.connect(service.db_path)) as db, db:
        schema = db.execute('SELECT type,name,sql FROM sqlite_master ORDER BY type,name').fetchall()
    async with service.session_history_lock(APP, USER, SID):
        async with asyncio.timeout(3):
            if operation == 'create':
                await other.create_session(APP, USER, agent_name='Agent', session_id=SID)
            else:
                await other.delete_session(APP, USER, SID)
    assert await service.get_session_users(APP, SID) == ({USER} if operation == 'create' else set())
    assert Path(service.db_path).samefile(other.db_path)
    assert service._session_run_lock_namespace() == other._session_run_lock_namespace()
    first_identity, first_path = service._history_commit_identity()
    second_identity, second_path = other._history_commit_identity()
    assert first_identity == second_identity
    assert first_path.parent.samefile(second_path.parent)
    assert first_identity[1] == service._session_run_lock_namespace()[1] == resolved_path_key(service.db_path)
    with closing(sqlite3.connect(service.db_path)) as db, db:
        assert db.execute('SELECT type,name,sql FROM sqlite_master ORDER BY type,name').fetchall() == schema
    assert all((path.stat().st_dev, path.stat().st_ino) == inode for path, inode in before.items())


@pytest.mark.parametrize('spelling', ALIASES)
async def test_alias_turns_serialize_across_independent_tasks(tmp_path, spelling):
    service, other = _pair(tmp_path, spelling)
    entered, attempted, release = (asyncio.Event() for _ in range(3))
    events = []

    async def holder():
        async with service.session_run_lock(APP, USER, SID):
            events.append('A_entered')
            entered.set()
            await release.wait()
            events.append('A_leaving')

    async def waiter():
        attempted.set()
        async with other.session_run_lock(APP, USER, SID):
            events.append('B_entered')

    holding = asyncio.create_task(holder())
    waiting = None
    try:
        await asyncio.wait_for(entered.wait(), 3)
        waiting = asyncio.create_task(waiter())
        await asyncio.wait_for(attempted.wait(), 3)
        await asyncio.sleep(.06)
        assert events == ['A_entered']
    finally:
        release.set()
        await asyncio.wait_for(holding, 3)
        if waiting is not None:
            await asyncio.wait_for(waiting, 3)
    assert events == ['A_entered', 'A_leaving', 'B_entered']
    assert not any(key[0] == service._session_run_lock_namespace() for key in BaseSessionService._session_run_locks)


async def test_different_database_files_keep_independent_admission(tmp_path):
    first = DatabaseSessionService(str(tmp_path / 'first.db'))
    second = DatabaseSessionService(str(tmp_path / 'second.db'))
    for service in (first, second):
        await service.create_session(APP, USER, agent_name='Agent', session_id=SID)
    assert not Path(first.db_path).samefile(second.db_path)
    assert first._session_run_lock_namespace() != second._session_run_lock_namespace()
    assert first._history_commit_identity()[0] != second._history_commit_identity()[0]

    async def independent():
        async with second.session_run_lock(APP, USER, SID):
            await second.delete_session(APP, USER, SID)

    async with first.session_run_lock(APP, USER, SID):
        async with first.session_history_lock(APP, USER, SID):
            await asyncio.wait_for(asyncio.create_task(independent()), 3)
    assert await first.get_session_users(APP, SID) == {USER}
    assert await second.get_session_users(APP, SID) == set()


@WINDOWS
@pytest.mark.parametrize('admission', ['turn', 'history'])
async def test_cancelled_alias_waiter_returns_admission(tmp_path, admission):
    service, other = _pair(tmp_path, 'extended')
    await service.create_session(APP, USER, agent_name='Agent', session_id=SID)
    await other._prepare_history_commit()
    entered, release = asyncio.Event(), asyncio.Event()
    method = 'session_run_lock' if admission == 'turn' else 'session_history_lock'

    async def holder():
        async with getattr(service, method)(APP, USER, SID):
            entered.set()
            await release.wait()

    async def waiter():
        async with getattr(other, method)(APP, USER, SID):
            pytest.fail('cancelled alias waiter entered admission')

    holding = asyncio.create_task(holder())
    waiting = None
    try:
        await asyncio.wait_for(entered.wait(), 3)
        waiting = asyncio.create_task(waiter())
        await asyncio.sleep(.06)
        assert not waiting.done()
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
    finally:
        release.set()
        await asyncio.wait_for(holding, 3)
        if waiting is not None:
            await asyncio.gather(waiting, return_exceptions=True)
    async with asyncio.timeout(3):
        async with getattr(other, method)(APP, USER, SID):
            pass
    await other.delete_session(APP, USER, SID)


@WINDOWS
async def test_alias_child_cannot_inherit_ticket_but_can_acquire_after_release(tmp_path):
    service, other = _pair(tmp_path, 'extended')
    await service.create_session(APP, USER, agent_name='Agent', session_id=SID)
    delayed = asyncio.Event()

    async def later():
        await delayed.wait()
        await other.delete_session(APP, USER, SID)

    async with service.session_history_lock(APP, USER, SID):
        async with asyncio.timeout(3):
            with pytest.raises(RuntimeError, match='child task cannot inherit'):
                await asyncio.create_task(other.delete_session(APP, USER, SID))
        child = asyncio.create_task(later())
    delayed.set()
    await asyncio.wait_for(child, 3)
    assert await service.get_session_users(APP, SID) == set()


@WINDOWS
@pytest.mark.parametrize('admission', ['turn', 'history'])
def test_alias_admission_coordinates_instances_across_loops(tmp_path, admission):
    service, other = _pair(tmp_path, 'extended')
    entered, attempted, finished, release = (threading.Event() for _ in range(4))
    errors = []
    method = 'session_run_lock' if admission == 'turn' else 'session_history_lock'

    def worker(owning):
        async def run():
            instance = service if owning else other
            if not owning:
                attempted.set()
            async with getattr(instance, method)(APP, USER, SID):
                if owning:
                    entered.set()
                    if not await asyncio.to_thread(release.wait, 5):
                        raise TimeoutError('test did not release alias admission')
                else:
                    finished.set()
        try:
            asyncio.run(run())
        except BaseException as exc:
            errors.append(exc)

    holder = threading.Thread(target=worker, args=(True,), daemon=True)
    waiter = threading.Thread(target=worker, args=(False,), daemon=True)
    holder.start()
    try:
        assert entered.wait(3)
        waiter.start()
        assert attempted.wait(3)
        assert not finished.wait(.08), 'another loop crossed the alias admission'
    finally:
        release.set()
        holder.join(5)
        if waiter.ident is not None:
            waiter.join(5)
    assert not holder.is_alive() and not waiter.is_alive()
    assert not errors
    assert finished.is_set()


@WINDOWS
async def test_alias_public_history_membership_is_cross_process_and_preserves_inodes(tmp_path):
    service, other = _pair(tmp_path, 'extended')
    await service.create_session(APP, USER, agent_name='Agent', session_id=SID)
    release = tmp_path / 'release-child'
    source = '''
import asyncio, sys
from pathlib import Path
from soulbot.sessions import DatabaseSessionService
async def main():
    service = DatabaseSessionService(sys.argv[1])
    async with service.session_history_lock(sys.argv[2], sys.argv[3], sys.argv[4]):
        print('ALIAS_HISTORY136', flush=True)
        while not Path(sys.argv[5]).exists():
            await asyncio.sleep(0.01)
asyncio.run(main())
'''
    directories = [tmp_path / '.sessions.db.history-commit.lifecycle',
                   tmp_path / '.sessions.db.history-commit.membership.lifecycle']
    before = {path: (path.stat().st_dev, path.stat().st_ino) for directory in directories for path in directory.iterdir()}
    process = await asyncio.create_subprocess_exec(
        sys.executable, '-B', '-X', 'utf8', '-c', source, other.db_path, APP, USER, SID, str(release),
        cwd=tmp_path, env={**os.environ, 'PYTHONPATH': os.pathsep.join(sys.path), 'PYTHONDONTWRITEBYTECODE': '1'},
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    creating = None
    try:
        assert (await asyncio.wait_for(process.stdout.readline(), 10)).strip() == b'ALIAS_HISTORY136'
        creating = asyncio.create_task(service.create_session(APP, OTHER, agent_name='Agent', session_id=SID))
        await asyncio.sleep(.08)
        assert not creating.done()
        assert await service.get_session_users(APP, SID) == {USER}
        release.write_text('release', encoding='utf-8')
        _, stderr = await asyncio.wait_for(process.communicate(), 10)
        assert process.returncode == 0, stderr.decode(errors='replace')
        await asyncio.wait_for(creating, 3)
    finally:
        release.write_text('release', encoding='utf-8')
        if process.returncode is None:
            process.kill()
            await process.communicate()
        if creating is not None:
            await asyncio.gather(creating, return_exceptions=True)
    assert await service.get_session_users(APP, SID) == {USER, OTHER}
    assert all((path.stat().st_dev, path.stat().st_ino) == inode for path, inode in before.items())
    assert all(len(list(directory.iterdir())) <= 256 for directory in directories)


@WINDOWS
async def test_long_extended_sqlite_io_keeps_prefix_and_one_identity(tmp_path):
    directory = tmp_path / ('long136a' * 10)
    # Keep the >MAX_PATH precondition independent from pytest's base directory.
    while len(str(directory / 'sessions.db')) <= 260:
        directory /= 'long136b'
    database = directory / 'sessions.db'
    assert len(str(database)) > 260
    Path(_extended(directory)).mkdir(parents=True)
    service = DatabaseSessionService(_extended(database))
    other = DatabaseSessionService(_extended(database).upper())
    await service.create_session(APP, USER, agent_name='Agent', session_id=SID)
    assert Path(service.db_path).samefile(other.db_path)
    assert service.db_path.startswith('\\\\?\\')
    assert str(service._history_commit_identity()[1]).startswith('\\\\?\\')
    assert service._session_run_lock_namespace() == other._session_run_lock_namespace()
    assert service._session_run_lock_namespace() == DatabaseSessionService(str(database))._session_run_lock_namespace()
    async with service.session_history_lock(APP, USER, SID):
        async with asyncio.timeout(3):
            await other.delete_session(APP, USER, SID)
    assert await service.get_session_users(APP, SID) == set()
