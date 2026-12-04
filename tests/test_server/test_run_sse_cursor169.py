"""SSE cursors must fit the journal integer before response headers are sent."""
import asyncio
import logging
import os
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from soulbot.runs import RunStatus, SessionKey, SessionRunManager, SQLiteRunStore
from soulbot.server.routes.sessions import create_session_router


MAX_CURSOR = (1 << 63) - 1
RUN_ID = 'synthetic-run'
KEY = SessionKey('synthetic-app', 'synthetic-user', 'synthetic-session')
URL = '/apps/synthetic-app/users/synthetic-user/sessions/synthetic-session/runs/synthetic-run/events'


class MemoryReadStore:
    async def get_run(self, run_id, *, key):
        assert run_id == RUN_ID and key == KEY
        return SimpleNamespace(status=RunStatus.COMPLETED, owner_instance_id='synthetic-owner', last_seq=0)

    async def list_events(self, run_id, *, key, after_seq):
        assert run_id == RUN_ID and key == KEY
        return []


@pytest.fixture(params=['memory', 'sqlite'])
async def scene(request):
    if request.param == 'sqlite':
        store = SQLiteRunStore(':memory:')
        await store.initialize()
        await store.register_instance('synthetic-owner', pid=os.getpid(), host='synthetic', port=None)
        await store.create_run(run_id=RUN_ID, key=KEY, source_channel='web', owner_instance_id='synthetic-owner')
        await store.finish_run(RUN_ID, owner_instance_id='synthetic-owner', status=RunStatus.COMPLETED)
    else:
        store = MemoryReadStore()
    manager = SessionRunManager(store, instance_id='synthetic-owner', enable_heartbeat=False)
    # These read-only fixtures already own their store and need no background
    # initialization, lease sweeping or heartbeat thread.
    manager._started = True
    cursors = []
    original_list = store.list_events

    async def list_events(*args, **kwargs):
        cursors.append(kwargs['after_seq'])
        return await original_list(*args, **kwargs)

    store.list_events = list_events

    async def get_session(*_args, **_kwargs):
        return SimpleNamespace(lifecycle_id='synthetic-lifecycle')

    runtime = SimpleNamespace(session_service=None, run_manager=manager, bus=None,
        get_routed_session=get_session, session_key=lambda *_args: KEY)
    app = FastAPI()
    app.include_router(create_session_router(runtime=runtime, max_message_parts=10,
        max_message_bytes=1000, max_stream_queue=2, logger=logging.getLogger(__name__)))
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url='http://synthetic') as client:
            yield client, manager, cursors
    finally:
        assert manager._subscribers == {}
        if request.param == 'sqlite':
            await store.close()


def selectors(entry, value):
    return ({'after_seq': str(value)} if entry in {'query', 'both'} else {},
            {'Last-Event-ID': str(value)} if entry in {'header', 'both'} else {})


@pytest.mark.asyncio
@pytest.mark.parametrize('entry', ['query', 'header'])
@pytest.mark.parametrize('value', [MAX_CURSOR + 1, 1 << 64, 10 ** 100])
async def test_oversized_cursor_rejected_before_sse_subscription(scene, entry, value):
    client, manager, cursors = scene
    params, headers = selectors(entry, value)
    response = await asyncio.wait_for(client.get(URL, params=params, headers=headers), timeout=2)
    assert response.status_code == 400
    assert response.headers['content-type'].startswith('application/json')
    assert 'x-soulbot-run-id' not in response.headers
    assert 'detail' in response.json()
    assert cursors == []
    assert manager._subscribers == {}


@pytest.mark.asyncio
@pytest.mark.parametrize('entry', ['query', 'header', 'both'])
async def test_maximum_legal_cursor_streams_and_cleans_up(scene, entry):
    client, manager, cursors = scene
    params, headers = selectors(entry, MAX_CURSOR)
    response = await asyncio.wait_for(client.get(URL, params=params, headers=headers), timeout=2)
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/event-stream')
    assert response.headers['x-soulbot-run-id'] == RUN_ID
    assert cursors == [MAX_CURSOR]
    assert manager._subscribers == {}


@pytest.mark.asyncio
@pytest.mark.parametrize('params,headers,status', [
    ({'after_seq': '-1'}, {}, 422),
    ({}, {'Last-Event-ID': '-1'}, 400),
    ({}, {'Last-Event-ID': 'not-an-integer'}, 400),
    ({'after_seq': '0'}, {'Last-Event-ID': '1'}, 400),
])
async def test_existing_negative_malformed_and_conflict_statuses(scene, params, headers, status):
    client, manager, cursors = scene
    response = await asyncio.wait_for(client.get(URL, params=params, headers=headers), timeout=2)
    assert response.status_code == status
    assert 'x-soulbot-run-id' not in response.headers
    assert cursors == []
    assert manager._subscribers == {}
