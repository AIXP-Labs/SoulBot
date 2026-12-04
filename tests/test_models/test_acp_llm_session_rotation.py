"""doc 18 H1: ACPLlm.rotate_provider_session forgets one conversation's provider session so the next prompt
opens a fresh CLI session (empty context)."""
from __future__ import annotations

import pytest

from soulbot.models import acp_llm as acp_module
from soulbot.models.acp_llm import ACPLlm, resolve_provider


class _FakeStore:
    def __init__(self):
        self.cleared: list[tuple[str, str | None]] = []

    async def clear(self, user_id: str, provider: str | None = None) -> None:
        self.cleared.append((user_id, provider))


@pytest.fixture
def fake_store():
    previous = ACPLlm._provider_session_store
    store = _FakeStore()
    ACPLlm.set_provider_session_store(store)
    try:
        yield store
    finally:
        ACPLlm.set_provider_session_store(previous)


async def test_rotation_clears_exactly_the_conversation_owner_key(fake_store):
    model = next(iter(ACPLlm.supported_models()))
    model = "claude-acp/claude-opus-5" if "claude" in model else model
    ok = await ACPLlm.rotate_provider_session(
        agent_name="Soul_Agent", user_id="u1", soulbot_session_id="s1", model="claude-acp/claude-opus-5",
    )
    assert ok is True
    owner = acp_module._provider_session_owner("Soul_Agent", "u1", "s1")
    assert owner and owner.startswith("soulbot-session:v1:")
    assert fake_store.cleared == [(owner, resolve_provider("claude-acp/claude-opus-5"))]


async def test_rotation_is_a_noop_for_non_acp_models_and_missing_store(fake_store):
    assert await ACPLlm.rotate_provider_session(
        agent_name="a", user_id="u1", soulbot_session_id="s1", model="crash-mock-model",
    ) is False
    assert fake_store.cleared == []
    ACPLlm.set_provider_session_store(None)
    assert await ACPLlm.rotate_provider_session(
        agent_name="a", user_id="u1", soulbot_session_id="s1", model="claude-acp/claude-opus-5",
    ) is False
    # no owner key without a user id
    ACPLlm.set_provider_session_store(fake_store)
    assert await ACPLlm.rotate_provider_session(
        agent_name="a", user_id=None, soulbot_session_id="s1", model="claude-acp/claude-opus-5",
    ) is False
    assert fake_store.cleared == []
