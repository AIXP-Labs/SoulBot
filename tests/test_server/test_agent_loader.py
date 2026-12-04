"""Tests for AgentLoader."""

import os
import sys

import pytest

from soulbot.server.agent_loader import AgentLoader


@pytest.fixture
def agents_dir(tmp_path):
    """Create a temporary agents directory with sample agents."""
    # Package-style agent
    pkg = tmp_path / "hello_agent"
    pkg.mkdir()
    (pkg / "__init__.py").write_text(
        "from .agent import root_agent\n", encoding="utf-8"
    )
    (pkg / "agent.py").write_text(
        """
from soulbot.agents import BaseAgent
from soulbot.events.event import Content, Event, Part

class _HelloAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            content=Content(role="model", parts=[Part(text="hello")])
        )

root_agent = _HelloAgent(name="hello_agent", description="Says hello")
""",
        encoding="utf-8",
    )

    # Single-file agent
    (tmp_path / "simple_agent.py").write_text(
        """
from soulbot.agents import BaseAgent
from soulbot.events.event import Content, Event, Part

class _SimpleAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            content=Content(role="model", parts=[Part(text="simple")])
        )

root_agent = _SimpleAgent(name="simple_agent")
""",
        encoding="utf-8",
    )

    # agent.py style (no __init__.py)
    bare = tmp_path / "bare_agent"
    bare.mkdir()
    (bare / "agent.py").write_text(
        """
from soulbot.agents import BaseAgent
from soulbot.events.event import Content, Event, Part

class _BareAgent(BaseAgent):
    async def _run_async_impl(self, ctx):
        yield Event(
            author=self.name,
            invocation_id=ctx.invocation_id,
            content=Content(role="model", parts=[Part(text="bare")])
        )

root_agent = _BareAgent(name="bare_agent")
""",
        encoding="utf-8",
    )

    # Hidden/ignored directory
    hidden = tmp_path / "_internal"
    hidden.mkdir()
    (hidden / "agent.py").write_text("root_agent = None\n", encoding="utf-8")

    return tmp_path


class TestAgentLoader:
    def test_list_agents(self, agents_dir):
        loader = AgentLoader(agents_dir)
        names = loader.list_agents()
        assert "hello_agent" in names
        assert "simple_agent" in names
        assert "bare_agent" in names
        assert "_internal" not in names

    def test_load_package_agent(self, agents_dir):
        loader = AgentLoader(agents_dir)
        agent = loader.load_agent("hello_agent")
        assert agent.name == "hello_agent"
        assert agent.description == "Says hello"

    def test_load_single_file_agent(self, agents_dir):
        loader = AgentLoader(agents_dir)
        agent = loader.load_agent("simple_agent")
        assert agent.name == "simple_agent"

    def test_load_bare_agent(self, agents_dir):
        loader = AgentLoader(agents_dir)
        agent = loader.load_agent("bare_agent")
        assert agent.name == "bare_agent"

    def test_load_nonexistent(self, agents_dir):
        loader = AgentLoader(agents_dir)
        with pytest.raises(FileNotFoundError):
            loader.load_agent("nonexistent")

    def test_invalid_agents_dir(self):
        with pytest.raises(FileNotFoundError):
            AgentLoader("/nonexistent/path/to/agents")

    def test_missing_root_agent(self, tmp_path):
        (tmp_path / "bad_agent.py").write_text(
            "x = 42\n", encoding="utf-8"
        )
        loader = AgentLoader(tmp_path)
        with pytest.raises(AttributeError, match="root_agent"):
            loader.load_agent("bad_agent")

    def test_root_agent_wrong_type(self, tmp_path):
        (tmp_path / "wrong_type.py").write_text(
            'root_agent = "not an agent"\n', encoding="utf-8"
        )
        loader = AgentLoader(tmp_path)
        with pytest.raises(TypeError, match="BaseAgent"):
            loader.load_agent("wrong_type")

    def test_clear_agent_cache_removes_only_the_owned_module(self, tmp_path):
        source = (
            "from soulbot.agents import BaseAgent\n"
            "class _Agent(BaseAgent):\n"
            "    async def _run_async_impl(self, ctx):\n"
            "        if False:\n"
            "            yield\n"
            "root_agent = _Agent(name={name!r})\n"
        )
        for name in ("agent", "other_agent"):
            directory = tmp_path / name
            directory.mkdir()
            (directory / "agent.py").write_text(
                source.format(name=name),
                encoding="utf-8",
            )
            (directory / ".env").write_text(
                f"PRIVATE_VALUE={name}\n",
                encoding="utf-8",
            )

        loader = AgentLoader(tmp_path)
        target = loader.load_agent("agent")
        other = loader.load_agent("other_agent")
        target_module = type(target).__module__
        other_module = type(other).__module__

        loader.clear_agent_cache("agent")

        assert "agent" not in loader._agent_envs
        assert loader._agent_envs["other_agent"]["PRIVATE_VALUE"] == "other_agent"
        assert target_module not in sys.modules
        assert other_module in sys.modules


# ---------------------------------------------------------------------------
# Hierarchical env tests
# ---------------------------------------------------------------------------


class TestAgentEnv:
    """Tests for the hierarchical .env caching system."""

    def test_root_env_cached_at_init(self, tmp_path):
        """Root .env is parsed and cached during __init__."""
        (tmp_path / ".env").write_text(
            "KEY_A=root_a\nKEY_B=root_b\n", encoding="utf-8"
        )
        loader = AgentLoader(tmp_path)
        assert loader._root_env == {"KEY_A": "root_a", "KEY_B": "root_b"}

    def test_no_root_env(self, tmp_path):
        """No root .env → _root_env is empty dict."""
        loader = AgentLoader(tmp_path)
        assert loader._root_env == {}

    def test_agent_env_inherits_root(self, tmp_path):
        """Agent without .env inherits all root values."""
        (tmp_path / ".env").write_text(
            "MODEL=sonnet\nCLI=true\n", encoding="utf-8"
        )
        agent_dir = tmp_path / "my_agent"
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_text("x = 1\n", encoding="utf-8")

        loader = AgentLoader(tmp_path)
        env = loader.get_agent_env("my_agent")
        assert env == {"MODEL": "sonnet", "CLI": "true"}

    def test_agent_env_overrides_root(self, tmp_path):
        """Agent .env fully overrides root values for matching keys."""
        (tmp_path / ".env").write_text(
            "MODEL=sonnet\nCLI=true\n", encoding="utf-8"
        )
        agent_dir = tmp_path / "my_agent"
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_text("x = 1\n", encoding="utf-8")
        (agent_dir / ".env").write_text(
            "MODEL=opus\nCLI=false\n", encoding="utf-8"
        )

        loader = AgentLoader(tmp_path)
        env = loader.get_agent_env("my_agent")
        assert env["MODEL"] == "opus"
        assert env["CLI"] == "false"

    def test_agent_env_partial_override(self, tmp_path):
        """Agent .env overrides some keys; missing keys come from root."""
        (tmp_path / ".env").write_text(
            "MODEL=sonnet\nCLI=true\nTOKEN=root_tok\n", encoding="utf-8"
        )
        agent_dir = tmp_path / "my_agent"
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_text("x = 1\n", encoding="utf-8")
        (agent_dir / ".env").write_text("TOKEN=agent_tok\n", encoding="utf-8")

        loader = AgentLoader(tmp_path)
        env = loader.get_agent_env("my_agent")
        assert env["TOKEN"] == "agent_tok"   # overridden
        assert env["MODEL"] == "sonnet"      # inherited from root
        assert env["CLI"] == "true"          # inherited from root

    def test_agent_env_cached(self, tmp_path):
        """Multiple calls return the same cached dict object."""
        (tmp_path / ".env").write_text("K=V\n", encoding="utf-8")
        agent_dir = tmp_path / "my_agent"
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_text("x = 1\n", encoding="utf-8")

        loader = AgentLoader(tmp_path)
        env1 = loader.get_agent_env("my_agent")
        env2 = loader.get_agent_env("my_agent")
        assert env1 is env2  # same object, not re-parsed

    def test_agent_env_no_root_env(self, tmp_path):
        """No root .env → agent gets only its own values."""
        agent_dir = tmp_path / "my_agent"
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_text("x = 1\n", encoding="utf-8")
        (agent_dir / ".env").write_text("MY_KEY=my_val\n", encoding="utf-8")

        loader = AgentLoader(tmp_path)
        env = loader.get_agent_env("my_agent")
        assert env == {"MY_KEY": "my_val"}

    def test_agent_env_isolation(self, tmp_path):
        """Agent A's env does not leak into Agent B's env."""
        (tmp_path / ".env").write_text("SHARED=root\n", encoding="utf-8")

        for name, token in [("agent_a", "tok_a"), ("agent_b", "tok_b")]:
            d = tmp_path / name
            d.mkdir()
            (d / "agent.py").write_text("x = 1\n", encoding="utf-8")
            (d / ".env").write_text(f"TOKEN={token}\n", encoding="utf-8")

        loader = AgentLoader(tmp_path)
        env_a = loader.get_agent_env("agent_a")
        env_b = loader.get_agent_env("agent_b")

        assert env_a["TOKEN"] == "tok_a"
        assert env_b["TOKEN"] == "tok_b"
        assert env_a["SHARED"] == "root"
        assert env_b["SHARED"] == "root"

    def test_agent_env_overlay_applies_and_restores_os(self, tmp_path, monkeypatch):
        """The import overlay is visible temporarily and restores prior values."""
        (tmp_path / ".env").write_text(
            "ROOT_KEY=root_val\n", encoding="utf-8"
        )
        agent_dir = tmp_path / "my_agent"
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_text("x = 1\n", encoding="utf-8")
        (agent_dir / ".env").write_text(
            "AGENT_KEY=agent_val\n", encoding="utf-8"
        )

        # Clean env to avoid interference
        monkeypatch.setenv("ROOT_KEY", "process_val")
        monkeypatch.delenv("AGENT_KEY", raising=False)

        loader = AgentLoader(tmp_path)
        with loader._agent_env_overlay("my_agent"):
            assert os.environ["ROOT_KEY"] == "root_val"
            assert os.environ["AGENT_KEY"] == "agent_val"

        assert os.environ["ROOT_KEY"] == "process_val"
        assert "AGENT_KEY" not in os.environ

    def test_load_agent_sees_private_env_without_leaking(self, tmp_path, monkeypatch):
        monkeypatch.setenv("PRIVATE_MODEL", "process_default")
        agent_dir = tmp_path / "private_agent"
        agent_dir.mkdir()
        (agent_dir / ".env").write_text(
            "PRIVATE_MODEL=agent_secret\n", encoding="utf-8"
        )
        (agent_dir / "agent.py").write_text(
            """
import os
from soulbot.agents import BaseAgent

class _Agent(BaseAgent):
    async def _run_async_impl(self, ctx):
        if False:
            yield

root_agent = _Agent(
    name="private_agent",
    description=os.environ["PRIVATE_MODEL"],
)
""",
            encoding="utf-8",
        )

        agent = AgentLoader(tmp_path).load_agent("private_agent")

        assert agent.description == "agent_secret"
        assert os.environ["PRIVATE_MODEL"] == "process_default"

    def test_failed_import_restores_environment(self, tmp_path, monkeypatch):
        monkeypatch.setenv("PRIVATE_MODEL", "process_default")
        agent_dir = tmp_path / "broken_agent"
        agent_dir.mkdir()
        (agent_dir / ".env").write_text(
            "PRIVATE_MODEL=agent_secret\n", encoding="utf-8"
        )
        (agent_dir / "agent.py").write_text(
            "raise RuntimeError('import failed')\n", encoding="utf-8"
        )

        loader = AgentLoader(tmp_path)
        with pytest.raises(RuntimeError, match="import failed"):
            loader.load_agent("broken_agent")

        assert os.environ["PRIVATE_MODEL"] == "process_default"

    def test_symbolic_link_agent_env_is_rejected(self, tmp_path):
        agent_dir = tmp_path / "linked_env_agent"
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_text(
            "from soulbot.agents import LlmAgent\n"
            "root_agent = LlmAgent(name='linked_env_agent', model='test')\n",
            encoding="utf-8",
        )
        outside = tmp_path / "outside.env"
        outside.write_text("SECRET=outside\n", encoding="utf-8")
        try:
            (agent_dir / ".env").symlink_to(outside)
        except (NotImplementedError, OSError):
            pytest.skip("symbolic-link creation is unavailable")

        with pytest.raises(ValueError, match="Symbolic-link .env"):
            AgentLoader(tmp_path).load_agent("linked_env_agent")

    @pytest.mark.parametrize(
        "name", ["../outside", "..", ".hidden", "bad-name", "a/b", "a\\b", ""],
    )
    def test_invalid_agent_name_rejected(self, agents_dir, name):
        loader = AgentLoader(agents_dir)
        with pytest.raises(ValueError, match="Invalid agent name"):
            loader.load_agent(name)

    def test_symbolic_link_agent_is_not_discovered(self, tmp_path):
        outside = tmp_path.parent / f"{tmp_path.name}_outside_agent"
        outside.mkdir()
        (outside / "agent.py").write_text("root_agent = None\n", encoding="utf-8")
        link = tmp_path / "linked_agent"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (NotImplementedError, OSError):
            pytest.skip("symbolic-link creation is unavailable")

        loader = AgentLoader(tmp_path)
        assert "linked_agent" not in loader.list_agents()
        with pytest.raises(FileNotFoundError):
            loader.load_agent("linked_agent")

    def test_single_file_agent_uses_root(self, tmp_path):
        """Single-file agent (no directory) inherits root env."""
        (tmp_path / ".env").write_text("K=V\n", encoding="utf-8")
        (tmp_path / "solo.py").write_text("x = 1\n", encoding="utf-8")

        loader = AgentLoader(tmp_path)
        env = loader.get_agent_env("solo")
        assert env == {"K": "V"}

    def test_parse_env_missing_file(self, tmp_path):
        """_parse_env returns {} for non-existent file."""
        result = AgentLoader._parse_env(tmp_path / "nonexistent.env")
        assert result == {}
