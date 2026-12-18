"""Exercise Telegram's real logging sources with an entirely local transport."""

import io
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from soulbot.connect.telegram import TelegramBridge


@pytest.mark.asyncio
@pytest.mark.parametrize("level", [logging.INFO, logging.DEBUG], ids=["info", "debug"])
async def test_bridge_redacts_api_urls_before_direct_and_propagated_logs(level, monkeypatch, caplog):
    httpx = pytest.importorskip("httpx")
    pytest.importorskip("telegram")
    from telegram import request as telegram_request
    from telegram.error import InvalidToken

    monkeypatch.delenv("TELEGRAM_PROXY", raising=False)
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    direct_output = io.StringIO()
    handler = logging.StreamHandler(direct_output)
    handler.setFormatter(logging.Formatter("%(message)s | %(args)r"))
    for name in ("httpx", "telegram.Bot", "telegram.ext.ExtBot"):
        emitter = logging.getLogger(name)
        monkeypatch.setattr(emitter, "filters", emitter.filters.copy())
        monkeypatch.setattr(emitter, "handlers", [*emitter.handlers, handler])
        caplog.set_level(level, emitter.name)

    accepted_token = "1000000000:" + "A" * 35
    rejected_token = "1000000001:" + "B" * 35
    request_count = 0

    def respond(request):
        nonlocal request_count
        request_count += 1
        if request.url.host == "example.invalid":
            return httpx.Response(200)
        assert request.url.host == "api.telegram.org"
        if request.url.path == f"/bot{rejected_token}/getMe":
            return httpx.Response(401, json={"ok": False, "description": "Unauthorized"})
        assert request.url.path == f"/bot{accepted_token}/getMe"
        return httpx.Response(200, json={
            "ok": True,
            "result": {
                "id": 1000000000,
                "is_bot": True,
                "first_name": "fixture",
                "username": "fixture_bot",
            },
        })

    transport = httpx.MockTransport(respond)
    request_type = telegram_request.HTTPXRequest

    def mock_httpx_request(**options):
        return request_type(**options, httpx_kwargs={"transport": transport, "trust_env": False})

    monkeypatch.setattr(telegram_request, "HTTPXRequest", mock_httpx_request)
    runner = SimpleNamespace(agent=SimpleNamespace(name="fixture"))
    for token in (accepted_token, rejected_token):
        bridge = TelegramBridge(runner, token, MagicMock(), config_env={}, run_manager=MagicMock())
        app = bridge.build_application()
        try:
            if token == rejected_token:
                with pytest.raises(InvalidToken):
                    await app.bot.initialize()
            else:
                await app.bot.initialize()
        finally:
            await app.bot.shutdown()

    async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
        await client.get("https://example.invalid/botpublic/status")
    assert request_count == 3

    for output in (caplog.text, direct_output.getvalue()):
        assert all(token not in output for token in (accepted_token, rejected_token)), (
            "Bot token reached a handler"
        )
        assert 'bot[REDACTED]/getMe "HTTP/1.1 200 OK"' in output
        assert 'bot[REDACTED]/getMe "HTTP/1.1 401 Unauthorized"' in output
        assert "https://example.invalid/botpublic/status" in output
        if level == logging.DEBUG:
            assert "Set Bot API URL: https://api.telegram.org/bot[REDACTED]" in output
            assert "Set Bot API File URL: https://api.telegram.org/file/bot[REDACTED]" in output
