"""Host retains real connector pools whose synthetic transport cleanup failed."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from soulacp import ACPConfig, ACPConnectionPool

from soulbot.models.acp_llm import ACPLlm


class Transport:
    def __init__(self, config, *, fail=True):
        self.config = config
        self.fail = fail
        self.connected = False
        self.session_id = None
        self.disconnect_calls = 0

    @property
    def is_connected(self):
        return self.connected

    async def connect(self):
        self.connected = True

    async def ensure_session(self):
        self.session_id = 'offline-owned-session'

    async def ping(self):
        return self.connected

    async def disconnect(self):
        self.disconnect_calls += 1
        if self.fail:
            raise OSError('DO_NOT_EXPORT_SYNTHETIC_SECRET')
        self.connected = False


@pytest.fixture
def isolated(monkeypatch):
    for name in ('_pools', '_pool_loops', '_pool_descriptors', '_retiring_pools'):
        monkeypatch.setattr(ACPLlm, name, {}, raising=False)


async def build(tmp_path, *, fail=True):
    clients = []
    config = ACPConfig(provider='codex', model='codex-acp/offline', cwd=str(tmp_path),
        inherit_parent_env=False, pool_keepalive_interval=0, pool_size=1, pool_max_connections=1)

    def factory(value):
        client = Transport(value, fail=fail)
        clients.append(client)
        return client

    pool = ACPConnectionPool(config, factory)
    async with pool.acquire():
        pass
    return pool, clients[0], config, factory


def register(key, pool, loop):
    ACPLlm._pools[key] = pool
    ACPLlm._pool_loops[key] = loop


@pytest.mark.asyncio
async def test_failed_real_pool_stays_owned_and_second_host_close_retries(isolated, tmp_path):
    pool, client, _, _ = await build(tmp_path)
    loop = asyncio.get_running_loop()
    register(f'{id(loop)}:codex:offline', pool, loop)
    try:
        with pytest.raises(RuntimeError, match='cleanup is incomplete'):
            await ACPLlm.close_current_loop_pools()
        assert not ACPLlm._pools
        assert len(ACPLlm._retiring_pools) == 1
        diagnostic = ACPLlm.get_pool_diagnostics()
        assert len(diagnostic) == 1 and diagnostic[0]['lifecycle_state'] == 'retiring'
        assert diagnostic[0]['state']['unreaped'] == 1
        assert 'DO_NOT_EXPORT' not in str(diagnostic)
        assert client.is_connected
        client.fail = False
        await ACPLlm.close_current_loop_pools()
        assert not ACPLlm._retiring_pools and not ACPLlm.get_pool_diagnostics()
        assert not client.is_connected and pool.get_stats()['total_reserved'] == 0
    finally:
        client.fail = False
        await pool.close_all()


@pytest.mark.asyncio
async def test_failed_pool_does_not_block_healthy_or_touch_foreign_loop(isolated, tmp_path):
    failed, client, _, _ = await build(tmp_path)
    healthy, healthy_client, _, _ = await build(tmp_path, fail=False)
    foreign, foreign_client, _, _ = await build(tmp_path, fail=False)
    loop = asyncio.get_running_loop()
    other_loop = asyncio.new_event_loop()
    register(f'{id(loop)}:codex:failed', failed, loop)
    register(f'{id(loop)}:codex:healthy', healthy, loop)
    foreign_key = f'{id(other_loop)}:codex:foreign'
    register(foreign_key, foreign, other_loop)
    try:
        with pytest.raises(RuntimeError, match='cleanup is incomplete'):
            await ACPLlm.close_current_loop_pools()
        assert not healthy_client.is_connected
        assert foreign_client.is_connected and ACPLlm._pools[foreign_key] is foreign
        assert len(ACPLlm._retiring_pools) == 1
        client.fail = False
        await ACPLlm.close_current_loop_pools()
        assert not ACPLlm._retiring_pools
        assert foreign_client.is_connected
    finally:
        client.fail = False
        await asyncio.gather(failed.close_all(), healthy.close_all(), foreign.close_all())
        other_loop.close()


@pytest.mark.asyncio
async def test_same_logical_key_cannot_replace_unreaped_closed_pool(isolated, tmp_path):
    pool, client, config, factory = await build(tmp_path)
    loop = asyncio.get_running_loop()
    key = f'{id(loop)}:codex:{config.model}:offline-config'
    register(key, pool, loop)
    snapshot = SimpleNamespace(ref_for=lambda *args: 'offline-config',
        build_config=lambda **kwargs: config, config_source='test', credential_source='none')
    try:
        with pytest.raises(RuntimeError, match='cleanup is incomplete'):
            await ACPLlm.close_current_loop_pools()
        with pytest.raises(RuntimeError, match='cleanup is incomplete'):
            ACPLlm._get_pool_for('codex', config.model, settings_snapshot=snapshot, client_factory=factory)
        assert not ACPLlm._pools and len(ACPLlm._retiring_pools) == 1
        client.fail = False
        await ACPLlm.close_current_loop_pools()
        fresh = ACPLlm._get_pool_for('codex', config.model, settings_snapshot=snapshot, client_factory=factory)
        assert fresh is not pool
        await ACPLlm.close_current_loop_pools()
    finally:
        client.fail = False
        await pool.close_all()


@pytest.mark.asyncio
async def test_repeated_failure_is_visible_and_preserved_across_global_close(isolated, tmp_path):
    pool, client, _, _ = await build(tmp_path)
    loop = asyncio.get_running_loop()
    register(f'{id(loop)}:codex:offline', pool, loop)
    try:
        for _ in range(2):
            with pytest.raises(RuntimeError, match='cleanup is incomplete'):
                await ACPLlm.close_all_pools()
            assert len(ACPLlm._retiring_pools) == 1
        assert client.disconnect_calls >= 4
        client.fail = False
        await ACPLlm.close_all_pools()
        assert not ACPLlm._retiring_pools
    finally:
        client.fail = False
        await pool.close_all()


@pytest.mark.asyncio
async def test_cancelled_cleanup_records_failure_before_propagating_and_can_retry(isolated, tmp_path):
    pool, client, _, _ = await build(tmp_path)
    loop = asyncio.get_running_loop()
    register(f'{id(loop)}:codex:offline', pool, loop)
    entered, release = asyncio.Event(), asyncio.Event()
    original = client.disconnect

    async def gated():
        entered.set()
        await release.wait()
        await original()

    client.disconnect = gated
    closing = asyncio.create_task(ACPLlm.close_current_loop_pools())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        closing.cancel()
        await asyncio.sleep(0)
        closing.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(closing, 1)
        assert len(ACPLlm._retiring_pools) == 1
        assert ACPLlm.get_pool_diagnostics()[0]['cleanup_error_kind'] == 'ACPPoolError'
        client.fail = False
        await ACPLlm.close_current_loop_pools()
        assert not ACPLlm._retiring_pools and not client.connected
    finally:
        release.set()
        client.fail = False
        await pool.close_all()


@pytest.mark.asyncio
async def test_two_cleanup_callers_keep_one_physical_owner(isolated, tmp_path):
    pool, client, _, _ = await build(tmp_path)
    loop = asyncio.get_running_loop()
    register(f'{id(loop)}:codex:offline', pool, loop)
    entered, release = asyncio.Event(), asyncio.Event()
    original = client.disconnect

    async def gated():
        entered.set()
        await release.wait()
        await original()

    client.disconnect = gated
    one = asyncio.create_task(ACPLlm.close_current_loop_pools())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        two = asyncio.create_task(ACPLlm.close_current_loop_pools())
        await asyncio.sleep(0)
        release.set()
        results = await asyncio.gather(one, two, return_exceptions=True)
        assert all(isinstance(result, RuntimeError) for result in results)
        assert len(ACPLlm._retiring_pools) == 1
        client.fail = False
        await ACPLlm.close_current_loop_pools()
        assert not ACPLlm._retiring_pools
    finally:
        release.set()
        client.fail = False
        await pool.close_all()


@pytest.mark.asyncio
async def test_pending_pool_refusal_is_structured_not_an_automatic_fallback(isolated, monkeypatch, tmp_path):
    from soulbot.models.acp_llm import _ACPPoolCleanupPending
    from .conftest import make_request

    def refuse(*args, **kwargs):
        raise _ACPPoolCleanupPending()

    monkeypatch.setattr(ACPLlm, '_get_pool', refuse)
    monkeypatch.setattr(ACPLlm, '_get_claude_pool', refuse)
    llm = ACPLlm(model='claude-acp/offline')
    responses = [response async for response in llm.generate_content_async(make_request(), stream=True)]
    assert len(responses) == 1
    assert responses[0].error_code == 'ACP_POOL_CLEANUP_PENDING'
    assert responses[0].error_details['request_may_have_started'] is False


@pytest.mark.asyncio
async def test_cleanup_task_creation_failure_keeps_owner_and_closes_unstarted_coroutine(isolated, monkeypatch, tmp_path):
    import inspect

    pool, client, _, _ = await build(tmp_path, fail=False)
    loop = asyncio.get_running_loop()
    register(f'{id(loop)}:codex:offline', pool, loop)
    captured = []

    def refuse(coro):
        captured.append(coro)
        raise RuntimeError('SYNTHETIC_CLEANUP_FACTORY_FAILURE')

    try:
        with monkeypatch.context() as patch:
            patch.setattr(asyncio, 'create_task', refuse)
            with pytest.raises(RuntimeError, match='FACTORY_FAILURE'):
                await ACPLlm.close_current_loop_pools()
        assert len(ACPLlm._retiring_pools) == 1 and client.connected
        assert len(captured) == 1 and inspect.getcoroutinestate(captured[0]) == inspect.CORO_CLOSED
        await ACPLlm.close_current_loop_pools()
        assert not ACPLlm._retiring_pools and not client.connected
    finally:
        for coro in captured:
            coro.close()
        await pool.close_all()
