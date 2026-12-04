"""Tests for privacy-safe agent environment editing."""

from __future__ import annotations

import asyncio
import threading

import pytest
from httpx2 import ASGITransport, AsyncClient

from soulbot.agents import BaseAgent
from soulbot.server import api_server
from soulbot.server.api_server import create_app
from soulbot.server.env_secrets import (
    REDACTED_VALUE,
    mask_env_content,
    merge_redacted_env,
)
from soulbot.sessions import InMemorySessionService


class _EnvAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        if False:
            yield ctx


def test_mask_and_merge_preserve_raw_secret_syntax():
    current = (
        "CODEX_MODEL=codex-acp/claude\n"
        "export OPENAI_API_KEY='secret # value'\r\n"
        "EMPTY_TOKEN=\n"
    )

    masked, keys = mask_env_content(current)
    merged = merge_redacted_env(masked.replace("CODEX_MODEL=codex-acp/claude", "CODEX_MODEL=codex-acp/sonnet"), current)

    assert "secret # value" not in masked
    assert REDACTED_VALUE in masked
    assert keys == ["OPENAI_API_KEY"]
    assert merged == current.replace("CODEX_MODEL=codex-acp/claude", "CODEX_MODEL=codex-acp/sonnet")


def test_rejects_placeholder_without_existing_secret():
    with pytest.raises(ValueError, match="no stored value"):
        merge_redacted_env(f"NEW_API_KEY={REDACTED_VALUE}\n", "CODEX_MODEL=codex-acp/x\n")


def test_masks_multiline_private_key_and_restores_it_exactly():
    private_key_header = "-----BEGIN " + "PRIVATE KEY-----"
    private_key_footer = "-----END " + "PRIVATE KEY-----"
    current = (
        f'SIGNING_PRIVATE_KEY="{private_key_header}\n'
        "line-one\n"
        "line-two\n"
        f'{private_key_footer}"\n'
        "DATABASE_URL=postgres://user:password@example/db\n"
        "AWS_ACCESS_KEY_ID=AKIAEXAMPLEVALUE\n"
    )

    masked, keys = mask_env_content(current)
    merged = merge_redacted_env(masked, current)

    assert "BEGIN PRIVATE KEY" not in masked
    assert "postgres://" not in masked
    assert "AKIAEXAMPLEVALUE" not in masked
    assert keys == ["AWS_ACCESS_KEY_ID", "DATABASE_URL", "SIGNING_PRIVATE_KEY"]
    assert masked.count(REDACTED_VALUE) == 3
    assert merged == current


def test_masks_passwords_and_values_of_unlisted_settings():
    current = (
        "SMTP_PASS=hunter2\n"
        "SESSION_COOKIE=session-value\n"
        "BROKER_URL=amqp://worker:secret@example.invalid/vhost\n"
        "PUBLIC_URL=https://example.invalid/docs\n"
    )

    masked, keys = mask_env_content(current)

    assert "hunter2" not in masked
    assert "session-value" not in masked
    assert "worker:secret" not in masked
    assert "https://example.invalid/docs" not in masked
    assert keys == ["BROKER_URL", "PUBLIC_URL", "SESSION_COOKIE", "SMTP_PASS"]
    assert merge_redacted_env(masked, current) == current


def test_duplicate_secret_assignments_round_trip_without_value_collapse():
    current = "API_KEY=first\nAPI_KEY=second\n"

    masked, keys = mask_env_content(current)
    merged = merge_redacted_env(masked, current)

    assert keys == ["API_KEY"]
    assert masked.count(REDACTED_VALUE) == 2
    assert merged == current


@pytest.mark.parametrize("quote", ["'", '"'])
@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_multiline_credential_url_is_masked_and_restored(quote, ending):
    current = (
        f"SERVICE_URL={quote}{ending}"
        f"https://worker:synthetic-pass@example.invalid/api{ending}{quote}{ending}"
        "PUBLIC_URL=https://example.invalid/docs\n"
    )
    masked, keys = mask_env_content(current)
    assert "synthetic-pass" not in masked
    assert keys == ["PUBLIC_URL", "SERVICE_URL"]
    assert "https://example.invalid/docs" not in masked
    assert merge_redacted_env(masked, current) == current


def test_multiline_unlisted_url_and_variable_are_hidden_without_interpolation(monkeypatch):
    monkeypatch.setenv("SYNTHETIC_CREDENTIAL", "https://user:pass@example.invalid")
    current = 'SERVICE_URL="\nhttps://example.invalid/api\n"\nREF="${SYNTHETIC_CREDENTIAL}"\n'
    masked, keys = mask_env_content(current)
    assert "example.invalid" not in masked and "SYNTHETIC_CREDENTIAL" not in masked
    assert keys == ["REF", "SERVICE_URL"]
    assert merge_redacted_env(masked, current) == current


def test_duplicate_multiline_credential_urls_round_trip():
    current = 'URL="\nhttps://a:one@example.invalid\n"\nURL=\'\nhttps://b:two@example.invalid\n\'\n'
    masked, keys = mask_env_content(current)
    assert keys == ["URL"]
    assert masked.count(REDACTED_VALUE) == 2
    assert merge_redacted_env(masked, current) == current


def test_private_records_round_trip_when_public_setting_is_edited():
    current = (
        "\r\n# private note here\r\n"
        "CLAUDE_CLI=true\n"
        "SOME_CONFIG='{\"header\": \"local-private-value\"}'\n"
        "'local-only name without a value'\r\n"
        "CODEX_CLI=false # local-inline-note\n"
        "TELEGRAM_ALLOWED_USER_IDS=10101,20202"
    )
    masked, keys = mask_env_content(current)
    assert all(word not in masked for word in (
        "private note", "local-private-value", "local-only name",
        "local-inline-note", "10101,20202",
    ))
    assert keys == ["SOME_CONFIG", "TELEGRAM_ALLOWED_USER_IDS"]
    assert merge_redacted_env(masked, current) == current
    edited = masked.replace("CLAUDE_CLI=true", "CLAUDE_CLI=false")
    assert merge_redacted_env(edited, current) == current.replace(
        "CLAUDE_CLI=true", "CLAUDE_CLI=false",
    )
    with pytest.raises(ValueError, match="reload settings"):
        merge_redacted_env(masked, current.replace('private note here', 'private note changed'))
    rows = masked.splitlines(keepends=True)
    with pytest.raises(ValueError, match="Keep the local .env placeholders"):
        merge_redacted_env("".join(rows[1:]), current)


@pytest.mark.asyncio
async def test_env_api_never_returns_secret_and_preserves_placeholder(tmp_path, monkeypatch):
    monkeypatch.delenv("SOULBOT_API_KEY", raising=False)
    agent_dir = tmp_path / "greeter"
    agent_dir.mkdir()
    env_file = agent_dir / ".env"
    env_file.write_text(
        "CODEX_MODEL=codex-acp/claude\nTELEGRAM_BOT_TOKEN=super-secret-value\n",
        encoding="utf-8",
    )
    app = create_app(
        agents_dir=tmp_path,
        agents={"greeter": _EnvAgent(name="greeter")},
        session_service=InMemorySessionService(),
        dev_ui=False,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        loaded = await client.get("/agents/greeter/env")
        payload = loaded.json()
        assert loaded.status_code == 200
        assert "super-secret-value" not in loaded.text
        assert payload["redacted_keys"] == ["TELEGRAM_BOT_TOKEN"]
        assert REDACTED_VALUE in payload["content"]

        updated_content = payload["content"].replace("CODEX_MODEL=codex-acp/claude", "CODEX_MODEL=codex-acp/sonnet")
        saved = await client.put(
            "/agents/greeter/env",
            json={"content": updated_content},
        )
        assert saved.status_code == 200

        reloaded = await client.get("/agents/greeter/env")
        assert "super-secret-value" not in reloaded.text

    stored = env_file.read_text(encoding="utf-8")
    assert "CODEX_MODEL=codex-acp/sonnet" in stored
    assert "TELEGRAM_BOT_TOKEN=super-secret-value" in stored
    assert REDACTED_VALUE not in stored


@pytest.mark.asyncio
async def test_env_api_projection_can_exceed_the_persisted_file_byte_limit(tmp_path, monkeypatch):
    monkeypatch.delenv("SOULBOT_API_KEY", raising=False)
    agent_dir = tmp_path / "greeter"
    agent_dir.mkdir()
    env_file = agent_dir / ".env"
    original = b"#\n" * 5_000
    env_file.write_bytes(original)
    app = create_app(
        agents_dir=tmp_path,
        agents={"greeter": _EnvAgent(name="greeter")},
        session_service=InMemorySessionService(),
        dev_ui=False,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        loaded = await client.get("/agents/greeter/env")
        assert loaded.status_code == 200
        projected = loaded.json()["content"]
        assert len(projected.encode("utf-8")) > len(original)
        saved = await client.put("/agents/greeter/env", json={"content": projected})
        assert saved.status_code == 200
        refused = await client.put(
            "/agents/greeter/env",
            json={"content": projected + "CLAUDE_CLI=false\n"},
        )
        assert refused.status_code == 413
    assert env_file.read_bytes() == original


@pytest.mark.asyncio
async def test_env_api_accepts_replacement_but_does_not_echo_it(tmp_path, monkeypatch):
    monkeypatch.delenv("SOULBOT_API_KEY", raising=False)
    agent_dir = tmp_path / "greeter"
    agent_dir.mkdir()
    env_file = agent_dir / ".env"
    env_file.write_text("OPENAI_API_KEY=old-value\n", encoding="utf-8")
    app = create_app(
        agents_dir=tmp_path,
        agents={"greeter": _EnvAgent(name="greeter")},
        session_service=InMemorySessionService(),
        dev_ui=False,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        saved = await client.put(
            "/agents/greeter/env",
            json={"content": "OPENAI_API_KEY=new-value\n"},
        )
        loaded = await client.get("/agents/greeter/env")

    assert saved.status_code == 200
    assert env_file.read_text(encoding="utf-8") == "OPENAI_API_KEY=new-value\n"
    assert "new-value" not in loaded.text


@pytest.mark.asyncio
async def test_env_api_rejects_forged_placeholder(tmp_path, monkeypatch):
    monkeypatch.delenv("SOULBOT_API_KEY", raising=False)
    agent_dir = tmp_path / "greeter"
    agent_dir.mkdir()
    env_file = agent_dir / ".env"
    env_file.write_text("CODEX_MODEL=codex-acp/x\n", encoding="utf-8")
    app = create_app(
        agents_dir=tmp_path,
        agents={"greeter": _EnvAgent(name="greeter")},
        session_service=InMemorySessionService(),
        dev_ui=False,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.put(
            "/agents/greeter/env",
            json={"content": f"CODEX_MODEL=codex-acp/x\nNEW_API_KEY={REDACTED_VALUE}\n"},
        )

    assert response.status_code == 400
    assert REDACTED_VALUE not in env_file.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_env_api_rejects_symbolic_link_file(tmp_path, monkeypatch):
    monkeypatch.delenv("SOULBOT_API_KEY", raising=False)
    agent_dir = tmp_path / "greeter"
    agent_dir.mkdir()
    target = agent_dir / "target.env"
    target.write_text("OPENAI_API_KEY=do-not-touch\n", encoding="utf-8")
    env_file = agent_dir / ".env"
    try:
        env_file.symlink_to(target)
    except OSError:
        pytest.skip("File symlinks are not available in this Windows environment")

    app = create_app(
        agents_dir=tmp_path,
        agents={"greeter": _EnvAgent(name="greeter")},
        session_service=InMemorySessionService(),
        dev_ui=False,
    )
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        loaded = await client.get("/agents/greeter/env")
        saved = await client.put(
            "/agents/greeter/env",
            json={"content": "CODEX_MODEL=codex-acp/x\n"},
        )

    assert loaded.status_code == 400
    assert saved.status_code == 400
    assert target.read_text(encoding="utf-8") == "OPENAI_API_KEY=do-not-touch\n"


@pytest.mark.asyncio
async def test_env_api_rejects_oversized_existing_file(tmp_path, monkeypatch):
    monkeypatch.delenv("SOULBOT_API_KEY", raising=False)
    agent_dir = tmp_path / "greeter"
    agent_dir.mkdir()
    env_file = agent_dir / ".env"
    original = b"CODEX_MODEL=codex-acp/" + (b"x" * 10_000)
    env_file.write_bytes(original)
    app = create_app(
        agents_dir=tmp_path,
        agents={"greeter": _EnvAgent(name="greeter")},
        session_service=InMemorySessionService(),
        dev_ui=False,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        loaded = await client.get("/agents/greeter/env")
        saved = await client.put(
            "/agents/greeter/env",
            json={"content": "CODEX_MODEL=codex-acp/small\n"},
        )

    assert loaded.status_code == 413
    assert saved.status_code == 413
    assert env_file.read_bytes() == original


@pytest.mark.asyncio
async def test_env_api_rejects_invalid_utf8_without_overwriting(tmp_path, monkeypatch):
    monkeypatch.delenv("SOULBOT_API_KEY", raising=False)
    agent_dir = tmp_path / "greeter"
    agent_dir.mkdir()
    env_file = agent_dir / ".env"
    original = b"CODEX_MODEL=codex-acp/\xff\n"
    env_file.write_bytes(original)
    app = create_app(
        agents_dir=tmp_path,
        agents={"greeter": _EnvAgent(name="greeter")},
        session_service=InMemorySessionService(),
        dev_ui=False,
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        loaded = await client.get("/agents/greeter/env")
        saved = await client.put(
            "/agents/greeter/env",
            json={"content": "CODEX_MODEL=codex-acp/small\n"},
        )

    assert loaded.status_code == 400
    assert saved.status_code == 400
    assert env_file.read_bytes() == original


@pytest.mark.asyncio
async def test_cancelled_env_write_holds_agent_lock_until_worker_finishes(
    tmp_path,
    monkeypatch,
):
    agent_dir = tmp_path / "greeter"
    agent_dir.mkdir()
    env_file = agent_dir / ".env"
    env_file.write_text("CODEX_MODEL=codex-acp/zero\n", encoding="utf-8")
    first_started = threading.Event()
    allow_first = threading.Event()
    second_started = threading.Event()
    original_write = api_server.atomic_write_text

    def blocked_write(path, content):
        if "CODEX_MODEL=codex-acp/one" in content:
            first_started.set()
            if not allow_first.wait(timeout=2):
                raise TimeoutError("test did not release environment write")
        elif "CODEX_MODEL=codex-acp/two" in content:
            second_started.set()
        original_write(path, content)

    monkeypatch.setattr(api_server, "atomic_write_text", blocked_write)
    app = create_app(
        agents_dir=tmp_path,
        agents={"greeter": _EnvAgent(name="greeter")},
        session_service=InMemorySessionService(),
        dev_ui=False,
    )
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        first = asyncio.create_task(
            client.put("/agents/greeter/env", json={"content": "CODEX_MODEL=codex-acp/one\n"})
        )
        assert await asyncio.to_thread(first_started.wait, 1)
        first.cancel()
        second = asyncio.create_task(
            client.put("/agents/greeter/env", json={"content": "CODEX_MODEL=codex-acp/two\n"})
        )
        await asyncio.sleep(0.03)
        assert second_started.is_set() is False

        allow_first.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        response = await second

    assert response.status_code == 200
    assert second_started.is_set()
    assert env_file.read_text(encoding="utf-8") == "CODEX_MODEL=codex-acp/two\n"
