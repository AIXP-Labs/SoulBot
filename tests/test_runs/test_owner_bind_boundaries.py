"""Local bind spellings must keep actual live owners protected, remote stays timed."""
import os

import pytest

from soulbot.runs import SQLiteRunStore, SessionKey, RunStatus
from soulbot.runs import sqlite_run_store as stores
from soulbot.runs import process_identity as identity
from soulbot.runs.run_manager import SessionRunManager


@pytest.mark.parametrize('host', ['LOCALHOST', ' localhost. ', '[::1]', '::ffff:127.0.0.1',
                                  '127.0.0.2', '0.0.0.0', '::', 'DESKTOP.EXAMPLE.'])
def test_local_bind_forms_do_not_depend_on_remote_dns(monkeypatch, host):
    monkeypatch.setattr(stores.socket, 'gethostbyname_ex', lambda name: pytest.fail('Fast local identity must not need DNS'))
    assert stores._is_local_host(host, 'desktop.example')


def test_local_machine_aliases_and_ipv6_but_no_remote_resolution(monkeypatch):
    queried = []
    def ipv4(name):
        queried.append(name)
        return 'desktop.example', ['DeskAlias'], ['10.2.3.4']
    def addresses(name, *args):
        queried.append(name)
        return [(stores.socket.AF_INET6, 1, 6, '', ('2001:db8::8', 0, 0, 0))]
    monkeypatch.setattr(stores.socket, 'gethostbyname_ex', ipv4)
    monkeypatch.setattr(stores.socket, 'getaddrinfo', addresses)
    assert stores._is_local_host('DESKALIAS.', 'desktop.example')
    assert stores._is_local_host('10.2.3.4', 'desktop.example')
    assert stores._is_local_host('2001:0db8:0:0:0:0:0:8', 'desktop.example')
    assert not stores._is_local_host('remote.example', 'desktop.example')
    assert not stores._is_local_host('2001:db8::9', 'desktop.example')
    assert set(queried) == {'desktop.example'}


def test_ipv6_only_machine_is_local_when_ipv4_lookup_unavailable(monkeypatch):
    monkeypatch.setattr(stores.socket, 'gethostbyname_ex', lambda name: (_ for _ in ()).throw(OSError()))
    monkeypatch.setattr(stores.socket, 'getaddrinfo', lambda *args: [(stores.socket.AF_INET6, 1, 6, '', ('fe80::2', 0, 0, 2))])
    assert stores._is_local_host('fe80::2%2', 'desktop')
    assert not stores._is_local_host('fe80::3%2', 'desktop')


@pytest.mark.asyncio
@pytest.mark.parametrize('legacy', [False, True])
async def test_uppercase_live_owner_cannot_be_reclaimed_for_old_heartbeat(tmp_path, legacy):
    store = SQLiteRunStore(tmp_path / 'local.db')
    try:
        await store.initialize()
        await store.register_instance('old', pid=os.getpid(), host='LOCALHOST', port=29991, now=10)
        if legacy:
            await store._call(lambda: store._connect().execute('UPDATE runtime_instances SET process_identity=NULL'))
        await store.create_run(run_id='r', key=SessionKey('a', 'u', 's'), source_channel='synthetic',
                               owner_instance_id='old', now=11, stale_before=1)
        await store.register_instance('new', pid=os.getpid(), host='127.0.0.1', port=29992, now=20)
        assert await store.recover_stale_runs(current_instance_id='new', stale_before=15, now=20) == 0
        assert await store.prune_runtime_instances(older_than=15) == 0
        assert (await store.get_run('r')).status is RunStatus.STARTING
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_real_remote_claim_keeps_existing_stale_heartbeat_policy(tmp_path, monkeypatch):
    monkeypatch.setattr(stores.socket, 'gethostbyname_ex', lambda name: ('local', [], ['10.0.0.1']))
    store = SQLiteRunStore(tmp_path / 'remote.db')
    try:
        await store.initialize()
        await store.register_instance('remote', pid=9999, host='remote.invalid', port=29991, now=10)
        await store.create_run(run_id='r', key=SessionKey('a', 'u', 's'), source_channel='synthetic',
                               owner_instance_id='remote', now=11, stale_before=1)
        assert await store.recover_stale_runs(current_instance_id='local', stale_before=15, now=20) == 1
    finally:
        await store.close()


def test_unknown_birth_is_retried_and_only_success_is_cached(monkeypatch):
    probes = []
    values = iter([None, 'own-established', 'other-A', 'other-B'])
    identity._own_identity.cache_clear()
    monkeypatch.setattr(identity, '_read_identity', lambda pid: probes.append(pid) or next(values))
    try:
        assert identity.process_identity(os.getpid()) is None
        assert identity.process_identity(os.getpid()) == 'own-established'
        assert identity.process_identity(os.getpid()) == 'own-established'
        assert identity.process_identity(os.getpid() + 1) == 'other-A'
        assert identity.process_identity(os.getpid() + 1) == 'other-B'
        assert len(probes) == 4
    finally:
        identity._own_identity.cache_clear()


@pytest.mark.asyncio
async def test_manager_start_retries_transient_unknown_birth_without_restart(tmp_path, monkeypatch):
    from soulbot.runs.models import RunOwnershipError
    manager = SessionRunManager(SQLiteRunStore(tmp_path / 'retry.db'), host='LOCALHOST', enable_heartbeat=False)
    values = iter([None, 'synthetic-verified-own-birth'])
    identity._own_identity.cache_clear()
    monkeypatch.setattr(identity, '_read_identity', lambda pid: next(values))
    try:
        with pytest.raises(RunOwnershipError, match='Cannot establish'):
            await manager.start()
        await manager.start()
        assert manager._started and not manager._lease_lost
    finally:
        await manager.shutdown()
        identity._own_identity.cache_clear()
