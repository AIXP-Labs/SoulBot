"""Tests for CLI commands."""

import atexit
import os
import shutil
import socket
import subprocess
from pathlib import Path

import pytest
from click import ClickException
from click.testing import CliRunner

from soulbot.cli import (
    _auto_build_frontend,
    _configure_runtime_agents_dir,
    _init_observability,
    _load_dotenv_checked,
    _load_dotenv_hierarchical,
    _require_authenticated_remote_bind,
    _reserve_server_socket,
    main,
)


@pytest.fixture
def runner():
    return CliRunner()


def test_multi_agent_dotenv_bootstrap_loads_only_shared_layers(
    tmp_path, monkeypatch,
):
    # Exercise both trusted shared layers even when this suite imports a wheel.
    source_cli = tmp_path / "checkout" / "src" / "soulbot" / "cli.py"
    source_cli.parent.mkdir(parents=True)
    source_cli.write_text("# synthetic source layout\n", encoding="utf-8")
    (source_cli.parents[2] / "pyproject.toml").write_text(
        '[project]\nname = "soulbot"\n', encoding="utf-8",
    )
    monkeypatch.setattr("soulbot.cli.__file__", str(source_cli))
    agent_dir = tmp_path / "private_agent"
    agent_dir.mkdir()
    (agent_dir / ".env").write_text("PRIVATE=value\n", encoding="utf-8")
    loaded: list[str] = []
    monkeypatch.setattr("soulbot.cli.load_dotenv", lambda path: loaded.append(path))

    _load_dotenv_hierarchical(tmp_path)

    assert loaded[0] == str(tmp_path.resolve())
    assert len(loaded) == 2
    assert str(agent_dir.resolve()) not in loaded


def test_multi_agent_dotenv_persists_shared_late_bound_settings(
    tmp_path, monkeypatch,
):
    monkeypatch.delenv("SOULBOT_QUOTA_CAPTURE_FILE", raising=False)
    (tmp_path / ".env").write_text(
        "SOULBOT_QUOTA_CAPTURE_FILE=quota_payload_capture.json\n",
        encoding="utf-8",
    )

    _load_dotenv_hierarchical(tmp_path)

    assert os.environ["SOULBOT_QUOTA_CAPTURE_FILE"] == (
        "quota_payload_capture.json"
    )


def test_runtime_agents_dir_anchors_diagnostics_without_observability(
    tmp_path, monkeypatch,
):
    from soulbot.models.quota_capture import _resolve_target

    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    monkeypatch.setenv("SOULBOT_AGENTS_DIR", str(tmp_path / "stale"))

    resolved = _configure_runtime_agents_dir(agents_dir)

    assert resolved == agents_dir.resolve()
    assert os.environ["SOULBOT_AGENTS_DIR"] == str(agents_dir.resolve())
    assert _resolve_target("quota.json") == (
        agents_dir.resolve() / "data" / "quota.json"
    )


@pytest.mark.parametrize("command", ["web", "api-server"])
def test_multi_agent_runtime_commands_configure_agents_dir_first(
    command, runner, tmp_path, monkeypatch,
):
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    configured: list[Path] = []

    def stop_after_configure(path):
        configured.append(Path(path).resolve())
        raise ClickException("stopped after runtime root")

    monkeypatch.setattr(
        "soulbot.cli._configure_runtime_agents_dir",
        stop_after_configure,
    )

    result = runner.invoke(main, [command, "--agents-dir", str(agents_dir)])

    assert result.exit_code != 0
    assert "stopped after runtime root" in result.output
    assert configured == [agents_dir.resolve()]


def test_api_server_disables_request_access_log(runner, tmp_path, monkeypatch):
    from unittest.mock import Mock

    socket_stub = Mock()
    server_stub = Mock()
    build_server = Mock(return_value=server_stub)
    monkeypatch.setenv("SOULBOT_AGENTS_DIR", str(tmp_path))
    monkeypatch.setattr("soulbot.cli._load_dotenv_hierarchical", lambda *_: None)
    monkeypatch.setattr("soulbot.cli._reserve_server_socket", lambda *_: socket_stub)
    monkeypatch.setattr("soulbot.cli._init_observability", lambda *_: None)
    monkeypatch.setattr("soulbot.cli._setup_provider_session_store", lambda: None)
    monkeypatch.setattr("soulbot.cli._build_history_service", lambda *_: None)
    monkeypatch.setattr("soulbot.cli._build_schedule_pipeline", lambda **_: (None,) * 6)
    monkeypatch.setattr("soulbot.sessions.DatabaseSessionService", Mock())
    monkeypatch.setattr("soulbot.server.api_server.create_app", Mock())
    monkeypatch.setattr("soulbot.cli._build_prebound_uvicorn_server", build_server)

    result = runner.invoke(main, ["api-server", "--agents-dir", str(tmp_path)])

    assert result.exit_code == 0, result.exception
    assert build_server.call_args.args[0].access_log is False
    server_stub.run.assert_called_once_with(sockets=[socket_stub])
    socket_stub.close.assert_called_once()


def test_server_socket_reservation_rejects_an_existing_listener():
    existing = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    existing.bind(("127.0.0.1", 0))
    existing.listen()
    port = existing.getsockname()[1]
    try:
        with pytest.raises(ClickException, match="already in use or unavailable"):
            _reserve_server_socket("127.0.0.1", port)
    finally:
        existing.close()


def test_server_socket_reservation_returns_the_bound_socket():
    reserved = _reserve_server_socket("127.0.0.1", 0)
    try:
        host, port = reserved.getsockname()
        assert host == "127.0.0.1"
        assert port > 0
    finally:
        reserved.close()


@pytest.mark.parametrize("command", ["web", "api-server"])
def test_server_commands_reject_busy_port_before_runtime_side_effects(
    command, runner, tmp_path, monkeypatch,
):
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()

    def reject_bind(host, port):
        raise ClickException("address already in use")

    monkeypatch.setattr("soulbot.cli._reserve_server_socket", reject_bind)
    monkeypatch.setattr(
        "soulbot.cli._init_observability",
        lambda agents_dir: pytest.fail(
            "observability must not start before the server owns its port"
        ),
    )

    result = runner.invoke(
        main,
        [command, "--agents-dir", str(agents_dir), "--port", "2026"],
    )

    assert result.exit_code != 0
    assert "address already in use" in result.output


@pytest.mark.parametrize("command", ["run", "telegram"])
def test_single_agent_runtime_commands_configure_parent_agents_dir(
    command, runner, tmp_path, monkeypatch,
):
    agents_dir = tmp_path / "agents"
    agent_dir = agents_dir / "demo"
    agent_dir.mkdir(parents=True)
    (agent_dir / "agent.py").write_text("# test agent\n", encoding="utf-8")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    configured: list[Path] = []

    def stop_after_configure(path):
        configured.append(Path(path).resolve())
        raise ClickException("stopped after runtime root")

    monkeypatch.setattr(
        "soulbot.cli._configure_runtime_agents_dir",
        stop_after_configure,
    )

    result = runner.invoke(main, [command, str(agent_dir)])

    assert result.exit_code != 0
    assert "stopped after runtime root" in result.output
    assert configured == [agents_dir.resolve()]


def test_dotenv_policy_failure_is_a_click_error(tmp_path, monkeypatch):
    def reject(_path):
        raise ValueError("Symbolic-link .env files are not allowed")

    monkeypatch.setattr("soulbot.cli.load_dotenv", reject)

    with pytest.raises(ClickException, match="Symbolic-link .env"):
        _load_dotenv_checked(tmp_path)


def test_invalid_observability_settings_are_a_click_error(tmp_path, monkeypatch):
    import soulbot.observability as observability

    def reject_configuration(*, spans_file):
        raise ValueError("SOULBOT_SAMPLE_RATE must be between 0 and 1")

    monkeypatch.setattr(observability, "init_otel", reject_configuration)
    monkeypatch.setattr(
        atexit,
        "register",
        lambda *args, **kwargs: pytest.fail("shutdown hook must not be registered"),
    )

    with pytest.raises(
        ClickException,
        match="Invalid observability configuration.*SOULBOT_SAMPLE_RATE",
    ):
        _init_observability(str(tmp_path))


def test_observability_returns_the_writer_path_for_the_host_reader(tmp_path, monkeypatch):
    import soulbot.observability as observability

    selected = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SOULBOT_SPANS_FILE", "logs/spans.jsonl")
    monkeypatch.setattr(observability, "init_otel", lambda *, spans_file: selected.append(Path(spans_file)))
    monkeypatch.setattr(atexit, "register", lambda *args, **kwargs: None)

    host_path = _init_observability(str(tmp_path))
    assert host_path == selected[0] == tmp_path / "logs" / "spans.jsonl"


def _frontend_layout(tmp_path, monkeypatch, *, source_is_newer: bool):
    from soulbot.server import api_server

    frontend_dir = tmp_path / "frontend"
    source_file = frontend_dir / "src" / "App.vue"
    source_file.parent.mkdir(parents=True)
    source_file.write_text("<template />\n", encoding="utf-8")
    (frontend_dir / "package.json").write_text("{}\n", encoding="utf-8")

    static_dir = tmp_path / "src" / "soulbot" / "server" / "static"
    static_dir.mkdir(parents=True)
    static_file = static_dir / "index.html"
    static_file.write_text("<!doctype html>\n", encoding="utf-8")

    older, newer = 1_700_000_000, 1_700_000_100
    os.utime(source_file, (newer if source_is_newer else older,) * 2)
    os.utime(static_file, (older if source_is_newer else newer,) * 2)
    monkeypatch.setattr(api_server, "STATIC_DIR", static_dir)
    return frontend_dir


def test_frontend_startup_does_not_watch_or_require_node_modules(
    tmp_path,
    monkeypatch,
    capsys,
):
    _frontend_layout(tmp_path, monkeypatch, source_is_newer=True)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: pytest.fail("build should not run"),
    )
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda *args, **kwargs: pytest.fail("watcher should not start"),
    )

    _auto_build_frontend()

    assert capsys.readouterr().err == ""


def test_frontend_stale_source_never_installs_missing_dependencies(
    tmp_path,
    monkeypatch,
    capsys,
):
    _frontend_layout(tmp_path, monkeypatch, source_is_newer=True)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: pytest.fail("build should not run"),
    )
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda *args, **kwargs: pytest.fail("watcher should not start"),
    )

    _auto_build_frontend(watch=True)

    assert "npm --prefix frontend ci" in capsys.readouterr().err


def test_frontend_watch_uses_local_vite_and_cleans_up(
    tmp_path,
    monkeypatch,
):
    frontend_dir = _frontend_layout(
        tmp_path,
        monkeypatch,
        source_is_newer=False,
    )
    vite_entry = frontend_dir / "node_modules" / "vite" / "bin" / "vite.js"
    vite_entry.parent.mkdir(parents=True)
    vite_entry.write_text("// local vite\n", encoding="utf-8")
    monkeypatch.setattr(shutil, "which", lambda name: "C:\\node.exe")

    calls = []
    cleanup = []

    class FakeProcess:
        terminated = False

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True

        def wait(self, timeout):
            assert timeout == 5
            return 0

    proc = FakeProcess()

    def fake_popen(args, **kwargs):
        calls.append((args, kwargs))
        return proc

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(atexit, "register", cleanup.append)

    _auto_build_frontend(watch=True)

    assert calls[0][0] == [
        "C:\\node.exe",
        str(vite_entry),
        "build",
        "--watch",
    ]
    assert calls[0][1]["cwd"] == str(frontend_dir)
    assert len(cleanup) == 1
    cleanup[0]()
    assert proc.terminated is True


class TestCLI:
    def test_remote_bind_requires_api_key(self, monkeypatch):
        monkeypatch.delenv("SOULBOT_API_KEY", raising=False)

        with pytest.raises(ClickException, match="SOULBOT_API_KEY"):
            _require_authenticated_remote_bind("0.0.0.0")

    def test_remote_bind_allowed_with_api_key(self, monkeypatch):
        monkeypatch.setenv("SOULBOT_API_KEY", "configured-remote-key-1234567890")

        _require_authenticated_remote_bind("0.0.0.0")

    def test_remote_bind_rejects_weak_api_key(self, monkeypatch):
        monkeypatch.setenv("SOULBOT_API_KEY", "configured")

        with pytest.raises(ClickException, match="at least 32"):
            _require_authenticated_remote_bind("0.0.0.0")

    def test_loopback_bind_needs_no_api_key(self, monkeypatch):
        monkeypatch.delenv("SOULBOT_API_KEY", raising=False)

        _require_authenticated_remote_bind("127.0.0.1")

    def test_help(self, runner):
        result = runner.invoke(main, ["--help"])
        assert result.exit_code == 0
        assert "SoulBot - AI Agent Framework CLI." in result.output
        assert "SoulBot" in result.output

    def test_create_agent(self, runner, tmp_path):
        result = runner.invoke(main, ["create", "my_agent", "--output-dir", str(tmp_path)])
        assert result.exit_code == 0
        assert "Created agent project" in result.output

        agent_dir = tmp_path / "my_agent"
        assert agent_dir.is_dir()
        assert (agent_dir / "agent.py").is_file()
        assert (agent_dir / ".env").is_file()

        # Check agent.py content
        content = (agent_dir / "agent.py").read_text(encoding="utf-8")
        assert "root_agent" in content
        assert "LlmAgent" in content

    def test_create_agent_already_exists(self, runner, tmp_path):
        (tmp_path / "existing").mkdir()
        result = runner.invoke(main, ["create", "existing", "--output-dir", str(tmp_path)])
        assert result.exit_code != 0

    def test_run_missing_agent(self, runner, tmp_path):
        result = runner.invoke(main, ["run", str(tmp_path / "nonexistent")])
        assert result.exit_code != 0

    def test_web_help(self, runner):
        result = runner.invoke(main, ["web", "--help"])
        assert result.exit_code == 0
        assert "agents-dir" in result.output
        assert "--frontend-watch" in result.output

    def test_api_server_help(self, runner):
        result = runner.invoke(main, ["api-server", "--help"])
        assert result.exit_code == 0
        assert "agents-dir" in result.output
