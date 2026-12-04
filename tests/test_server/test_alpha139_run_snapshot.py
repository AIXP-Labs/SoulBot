"""Read-only, bounded restoration of the actual committed event prefix."""
import logging

import pytest
from fastapi import HTTPException

from types import SimpleNamespace
from soulbot.runs import SessionKey, SQLiteRunStore
from soulbot.server.routes import create_session_router


@pytest.mark.asyncio
@pytest.mark.parametrize('total, page_limit', [(5, 2), (2005, 2000)])
async def test_snapshot_paging_append_race_and_ownership(tmp_path, total, page_limit):
    store = SQLiteRunStore(tmp_path / 'snapshot.db')
    async def get_session(app, user, session, *, metadata_only=False):
        assert metadata_only is True
        return SimpleNamespace(app_name=app, user_id=user, id=session)
    async def get_run(run_id, key):
        return await store.get_run(run_id, key=key)
    runtime = SimpleNamespace(run_manager=SimpleNamespace(store=store, get_run=get_run),
                              session_service=None, bus=None,
                              get_routed_session=get_session,
                              session_key=lambda app, user, session: SessionKey(app, user, session),
                              run_task=None)
    await store.initialize()
    key = SessionKey('agent', 'u1', 's1')
    await store.register_instance('owner', pid=123, host='test', port=None)
    await store.create_run(run_id='r1', key=key, source_channel='web', owner_instance_id='owner')
    router = create_session_router(runtime=runtime, max_message_parts=10, max_message_bytes=1000,
                                   max_stream_queue=8, logger=logging.getLogger(__name__))
    endpoint = next(route.endpoint for route in router.routes if route.path.endswith('/snapshot'))

    async def read(after=0, through=None, limit=page_limit, session='s1'):
        return await endpoint(app_name='agent', user_id='u1', session_id=session,
                              run_id='r1', after_seq=after, through_seq=through, limit=limit)

    assert (await read())['through_seq'] == 0
    for n in range(total):
        await store.append_event('r1', owner_instance_id='owner', invocation_id='iv',
                                 event_id=f'e{n}', event_json=f'{{"text":"raw-{n}"}}'.encode())
    first = await read()
    assert first['through_seq'] == total and first['next_after_seq'] == page_limit
    await store.append_event('r1', owner_instance_id='owner', invocation_id='iv',
                             event_id='later', event_json=b'{"text":"later"}')
    pages = [first]
    while pages[-1]['next_after_seq'] is not None:
        pages.append(await read(pages[-1]['next_after_seq'], total))
    last = pages[-1]
    assert [x['seq'] for page in pages for x in page['events']] == list(range(1, total + 1))
    assert last['next_after_seq'] is None
    assert (await read(total))['events'][0]['event'] == {'text': 'later'}
    before = (await store.get_run('r1', key=key)).to_dict()
    for after, through, status in [(0, total + 2, 400), (total + 1, total, 400), (0, total, 404)]:
        with pytest.raises(HTTPException) as error:
            await read(after, through, session='s2' if status == 404 else 's1')
        assert error.value.status_code == status
    assert (await store.get_run('r1', key=key)).to_dict() == before
    persisted = await store.list_events('r1', key=key, limit=2000)
    persisted += await store.list_events('r1', key=key, after_seq=persisted[-1].seq, limit=2000)
    assert len(persisted) == total + 1
    await store.close()
