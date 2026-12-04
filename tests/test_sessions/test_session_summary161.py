"""Metadata pagination preserves old stateful APIs and excludes other owners."""
import base64
import json

import pytest

from soulbot.sessions import DatabaseSessionService, InMemorySessionService
from soulbot.sessions.base_session_service import BaseSessionService
from soulbot.sessions.session_summary import page_position


@pytest.fixture(params=['memory', 'sqlite'])
def service(request, tmp_path):
    return (InMemorySessionService() if request.param == 'memory'
            else DatabaseSessionService(str(tmp_path / 'sessions.db')))


async def seed(service):
    for app, user, agent, sid in [
        ('app', 'user', 'agent', 'c'), ('app', 'user', 'agent', 'b'),
        ('app', 'user', 'agent', 'a'), ('app', 'user', 'other', 'other-agent'),
        ('app', 'other-user', 'agent', 'other-user'), ('other-app', 'user', 'agent', 'other-app'),
    ]:
        session = await service.create_session(app, user, agent_name=agent, session_id=sid,
                                               state={'blob': 'SYNTHETIC' * 64000}, title=sid)
        if isinstance(service, InMemorySessionService):
            session.last_update_time = session.created_at = 7.5
    if isinstance(service, DatabaseSessionService):
        db = await service._get_db()
        try:
            await db.execute('UPDATE sessions SET last_update_time=7.5, created_at=7.5')
            await db.commit()
        finally:
            await db.close()


@pytest.mark.asyncio
async def test_bounded_keyset_summary_and_legacy_state_contract(service):
    await seed(service)
    first = await service.list_session_summaries('app', 'user', 'agent', limit=2)
    second = await service.list_session_summaries('app', 'user', 'agent', limit=2,
                                                 cursor=first.next_cursor)
    assert [item.id for item in first.items] == ['c', 'b']
    assert [item.id for item in second.items] == ['a']
    assert first.next_cursor and second.next_cursor is None
    assert all('state' not in item.as_dict() and 'events' not in item.as_dict()
               for item in first.items + second.items)
    assert [item.id for item in (await service.list_session_summaries('app', 'user', 'agent')).items] == ['c', 'b', 'a']
    legacy = await service.list_sessions('app', 'user', 'agent')
    assert len(legacy) == 3 and legacy[0].state['blob'] == 'SYNTHETIC' * 64000
    with pytest.raises(ValueError, match='cursor'):
        await service.list_session_summaries('app', 'other-user', 'agent', limit=2,
                                             cursor=first.next_cursor)
    with pytest.raises(ValueError, match='cursor'):
        await service.list_session_summaries('other-app', 'user', 'agent', limit=2,
                                             cursor=first.next_cursor)
    with pytest.raises(ValueError, match='cursor'):
        await service.list_session_summaries('app', 'user', 'other', limit=2,
                                             cursor=first.next_cursor)


@pytest.mark.asyncio
async def test_sqlite_projection_never_decodes_state_or_constructs_stateful_session(tmp_path, monkeypatch):
    service = DatabaseSessionService(str(tmp_path / 'sessions.db'))
    await seed(service)

    def forbidden(*_args):
        raise AssertionError('metadata list decoded state')

    monkeypatch.setattr('soulbot.sessions.database_session_service._decode_state', forbidden)
    monkeypatch.setattr(service, '_session_from_row', forbidden)
    assert len((await service.list_session_summaries('app', 'user', 'agent')).items) == 3
    assert len((await service.list_session_summaries('app', 'user', 'agent', limit=1)).items) == 1


@pytest.mark.asyncio
async def test_old_custom_backend_nonabstract_fallback(service):
    await seed(service)
    page = await BaseSessionService.list_session_summaries(service, 'app', 'user', 'agent', limit=2)
    assert [item.id for item in page.items] == ['c', 'b'] and page.next_cursor


@pytest.mark.parametrize('limit', [0, -1, 501, True, 1.5])
def test_direct_page_contract_rejects_invalid_limit(limit):
    with pytest.raises(ValueError):
        page_position('app', 'user', 'agent', limit=limit, cursor=None)


@pytest.mark.parametrize('cursor', ['', '*bad', 'x' * 4097, 'e30', 'W10', 'bnVsbA'])
def test_invalid_cursors_are_bounded(cursor):
    with pytest.raises(ValueError):
        page_position('app', 'user', 'agent', limit=2, cursor=cursor)


@pytest.mark.parametrize('value', [float('inf'), float('nan'), True, '1', 10 ** 1000])
def test_cursor_rejects_nonfinite_or_invalid_order_keys(value):
    from soulbot.sessions.session_summary import _scope
    raw = json.dumps([1, _scope('app', 'user', 'agent'), value, 1, 'id']).encode()
    cursor = base64.urlsafe_b64encode(raw).decode().rstrip('=')
    with pytest.raises(ValueError):
        page_position('app', 'user', 'agent', limit=2, cursor=cursor)
