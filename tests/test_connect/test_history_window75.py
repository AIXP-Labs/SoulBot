"""Real Telegram history handler, no bot construction/network/model execution."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from soulbot.agents import BaseAgent
from soulbot.connect.telegram import TelegramBridge
from soulbot.events import Content, Event, Part
from soulbot.history import InMemoryChatHistoryService, SqliteChatHistoryService
from soulbot.runners import Runner
from soulbot.sessions import InMemorySessionService


class NeverAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        raise AssertionError('The /history handler must never execute an Agent/model')
        yield  # pragma: no cover


async def invoke(tmp_path, kind, count, history_override=None):
    service = InMemorySessionService()
    session = await service.create_session('App', 'telegram:42', agent_name='Agent', session_id='same')
    history = (
        SqliteChatHistoryService(str(tmp_path / 'history.db')) if kind == 'sqlite'
        else InMemoryChatHistoryService() if kind == 'memory' else history_override
    )
    for index in range(count):
        text = f'SYNTHETIC_RECORD_{index:03d}'
        await service.append_event(session, Event(author='user', invocation_id=f'fixture-{index}',
            content=Content(role='user', parts=[Part(text=text)])))
        if kind in ('sqlite', 'memory'):
            await history.for_app('App').add_message('telegram:42', 'Agent', 'same', 'user', text)
    runner = Runner(agent=NeverAgent(name='Agent', engine_backend=None), app_name='App',
        session_service=service, history_service=history)
    bridge = TelegramBridge(runner=runner, bot_token='synthetic-never-started',
        session_service=service, history_service=history, allowed_user_ids={42})
    bridge._user_session['telegram:42'] = 'same'
    reply = AsyncMock()
    update = SimpleNamespace(effective_user=SimpleNamespace(id=42), message=SimpleNamespace(reply_text=reply))
    await bridge._handle_history(update, SimpleNamespace())
    reply.assert_awaited_once()
    return reply.await_args.args[0], service


@pytest.mark.parametrize(('kind', 'count', 'start'), [
    ('sqlite', 19, 0), ('sqlite', 20, 0), ('sqlite', 21, 1),
    ('memory', 21, 1), ('none', 21, 11),
])
async def test_actual_handler_displays_the_recent_window(tmp_path, kind, count, start):
    text, service = await invoke(tmp_path, kind, count)
    shown = [index for index in range(count) if f'SYNTHETIC_RECORD_{index:03d}' in text]
    assert shown == list(range(start, count))
    assert len((await service.get_session('App', 'telegram:42', 'same')).events) == count


async def test_empty_recent_history_is_reported_as_empty(tmp_path):
    text, _ = await invoke(tmp_path, 'sqlite', 0)
    assert text == 'No conversation history.'


@pytest.mark.parametrize('failure', ['unsupported', 'database'])
async def test_unsupported_or_failed_tail_never_uses_a_broader_fallback(tmp_path, failure):
    from soulbot.history import HistoryRecentSessionUnsupportedError

    view = SimpleNamespace(app_name='App', validate_app_scope=AsyncMock(), add_message=AsyncMock(),
        get_session_history=AsyncMock(), get_agent_history=AsyncMock(), search=AsyncMock(),
        delete_agent_history=AsyncMock(), delete_session_history=AsyncMock(), count=AsyncMock())
    if failure == 'database':
        view.get_recent_session_history = AsyncMock(side_effect=RuntimeError('synthetic database failure'))
    else:
        view.get_recent_session_history = AsyncMock(side_effect=HistoryRecentSessionUnsupportedError())
    history = SimpleNamespace(for_app=lambda app: view)
    text, _ = await invoke(tmp_path, 'custom', 1, history)
    assert text == 'Unable to read conversation history. Please try again.'
    for name in ('get_session_history', 'get_agent_history', 'search', 'count'):
        getattr(view, name).assert_not_awaited()
    view.get_recent_session_history.assert_awaited_once_with(
        'same', user_id='telegram:42', agent='Agent', limit=20,
    )
