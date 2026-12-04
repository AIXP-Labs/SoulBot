"""Tests that example agents can be loaded correctly.

Examples are organized under:
- simple/  — Soul_Agent (AISOP runtime with AIAP package routing)

Opt-in only (04 series doc 262 review, finding 1 - the alpha.105 incident of doc 261): loading ``examples/simple/Soul_Agent`` is
loading the PRODUCTION agent - its ``.env`` files are parsed, its engine's ``python_tools`` goes onto ``sys.path`` and its live
engine is written into the process registry ``engine_hooks._ENGINE_DIRS``. The host suite must never register or scan the live
agent while production runs, so these tests skip unless ``SOULBOT_TEST_LIVE_EXAMPLES=1`` is set on purpose (only with production
idle; doc 262 D).
"""

import os

import pytest
from pathlib import Path

from soulbot.server.agent_loader import AgentLoader
from soulbot.agents import LlmAgent


EXAMPLES_DIR = Path(__file__).parent.parent.parent / "examples"
SIMPLE_DIR = EXAMPLES_DIR / "simple"
LIVE_EXAMPLES_ENV = "SOULBOT_TEST_LIVE_EXAMPLES"


@pytest.fixture
def simple_loader():
    if os.environ.get(LIVE_EXAMPLES_ENV, "").strip().lower() not in ("1", "true", "yes"):
        pytest.skip(f"loads the live examples/simple agent (the production one); set {LIVE_EXAMPLES_ENV}=1 with production idle (doc 262 D)")
    if not SIMPLE_DIR.is_dir():
        pytest.skip("simple example not found")
    return AgentLoader(SIMPLE_DIR)


class TestSimpleExample:
    def test_list_agents(self, simple_loader):
        names = simple_loader.list_agents()
        assert "Soul_Agent" in names

    def test_load_soul_Agent(self, simple_loader):
        # Exact case matters: NTFS tolerates "soul_Agent" but Linux does not.
        agent = simple_loader.load_agent("Soul_Agent")
        assert agent.name == "Soul_Agent"
        assert isinstance(agent, LlmAgent)
        assert agent.model is not None
