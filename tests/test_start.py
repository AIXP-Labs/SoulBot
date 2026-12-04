"""Tests for the repository one-click launcher."""

import sys
from types import SimpleNamespace

import pytest

import start
from soulbot.naming import AGENT_NAME_RE, RESERVED_AGENT_NAMES


def test_default_agent_path_exists():
    assert start.os.path.isdir(start.DEFAULT_AGENT_PATH)
    assert start.os.path.isfile(
        start.os.path.join(start.DEFAULT_AGENT_PATH, "agent.py"),
    )


def test_launcher_agent_name_contract_matches_runtime():
    assert start._AGENT_NAME_RE.pattern == AGENT_NAME_RE.pattern
    assert start._RESERVED_AGENT_NAMES == RESERVED_AGENT_NAMES


def test_check_mode_uses_default_agents_dir(monkeypatch):
    checked = []
    monkeypatch.setattr(start, "_check_python", lambda: True)
    monkeypatch.setattr(start, "_check_soulbot", lambda: True)
    monkeypatch.setattr(start, "_check_runtime_dependencies", lambda: True)
    monkeypatch.setattr(start, "_check_llm_tools", lambda: ["Codex CLI"])
    monkeypatch.setattr(
        start,
        "_check_agents_dir",
        lambda path: checked.append(path) or True,
    )

    result = start._run_checks({"agents_dir": None})

    assert result["agents"] is True
    assert checked == [start.DEFAULT_AGENTS_DIR]


@pytest.mark.parametrize("layout", ["single_file", "package_init"])
def test_agents_check_accepts_every_loader_supported_shape(
    tmp_path,
    layout,
):
    if layout == "single_file":
        (tmp_path / "ValidAgent.py").write_text("root_agent = None\n")
    else:
        package = tmp_path / "ValidAgent"
        package.mkdir()
        (package / "__init__.py").write_text("root_agent = None\n")

    assert start._check_agents_dir(str(tmp_path)) is True


@pytest.mark.parametrize("name", ["bad-name", "user", "_hidden"])
def test_agents_check_rejects_names_the_loader_will_skip(tmp_path, name):
    package = tmp_path / name
    package.mkdir()
    (package / "agent.py").write_text("root_agent = None\n")

    assert start._check_agents_dir(str(tmp_path)) is False


def test_soulbot_source_check_rejects_another_installed_package(
    monkeypatch,
    tmp_path,
):
    other_init = tmp_path / "site-packages" / "soulbot" / "__init__.py"
    monkeypatch.setattr(
        start.importlib.util,
        "find_spec",
        lambda name: SimpleNamespace(origin=str(other_init)),
    )

    assert start._check_soulbot() is False


def test_soulbot_source_check_accepts_this_checkout(monkeypatch):
    local_init = start.EXPECTED_SOULBOT_DIR / "__init__.py"
    monkeypatch.setattr(
        start.importlib.util,
        "find_spec",
        lambda name: SimpleNamespace(origin=str(local_init)),
    )

    assert start._check_soulbot() is True


def test_soulbot_source_check_fails_closed_when_finder_breaks(monkeypatch):
    def broken_finder(name):
        raise RuntimeError("broken import hook")

    monkeypatch.setattr(start.importlib.util, "find_spec", broken_finder)

    assert start._check_soulbot() is False


def test_runtime_check_rejects_legacy_process_global_sse_event(monkeypatch):
    from sse_starlette.sse import AppStatus

    monkeypatch.setattr(AppStatus, "should_exit_event", None, raising=False)

    assert start._check_runtime_dependencies() is False


def test_runtime_check_rejects_a_missing_core_module(monkeypatch):
    real_find_spec = start.importlib.util.find_spec

    def find_spec(name):
        if name == "soulacp":
            return None
        return real_find_spec(name)

    monkeypatch.setattr(start.importlib.util, "find_spec", find_spec)

    assert start._check_runtime_dependencies() is False


def test_runtime_check_fails_closed_when_finder_breaks(monkeypatch):
    def broken_finder(name):
        raise RuntimeError("broken import hook")

    monkeypatch.setattr(start.importlib.util, "find_spec", broken_finder)

    assert start._check_runtime_dependencies() is False


def test_auto_repair_refreshes_editable_dependencies(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(start, "_resolve_soulbot_dir", lambda: tmp_path)
    monkeypatch.setattr(start, "_runtime_dependency_issue", lambda: None)
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    monkeypatch.setattr(
        start.subprocess,
        "call",
        lambda command, **kwargs: calls.append((command, kwargs)) or 0,
    )

    assert start._check_and_install() is True
    assert calls[0] == (
        [
            start.sys.executable,
            "-m",
            "pip",
            "install",
            "--upgrade",
            "-e",
            ".[sqlite]",
        ],
        {},
    )
    assert calls[1] == (
        [start.sys.executable, "-c", start._VERIFY_ENVIRONMENT_CODE],
        {"cwd": str(start.SCRIPT_DIR)},
    )


def test_auto_repair_fails_closed_when_fresh_verification_fails(
    monkeypatch,
    tmp_path,
):
    return_codes = iter((0, 1))
    monkeypatch.setattr(start, "_resolve_soulbot_dir", lambda: tmp_path)
    monkeypatch.setattr(start, "_runtime_dependency_issue", lambda: None)
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    monkeypatch.setattr(
        start.subprocess,
        "call",
        lambda command, **kwargs: next(return_codes),
    )

    assert start._check_and_install() is False


def test_check_result_requires_every_required_component():
    passing = {
        "python": True,
        "soulbot": True,
        "runtime": True,
        "llm_tools": ["Codex CLI"],
        "agents": True,
    }
    assert start._checks_passed(passing) is True

    for key in ("python", "soulbot", "runtime", "agents"):
        failing = {**passing, key: False}
        assert start._checks_passed(failing) is False
    assert start._checks_passed({**passing, "llm_tools": []}) is False


@pytest.mark.parametrize(("ready", "exit_code"), [(True, 0), (False, 1)])
def test_check_mode_returns_real_process_status(
    monkeypatch,
    ready,
    exit_code,
):
    results = {
        "python": ready,
        "soulbot": ready,
        "runtime": ready,
        "llm_tools": ["Codex CLI"] if ready else [],
        "agents": ready,
    }
    monkeypatch.setattr(sys, "argv", ["start.py", "--check"])
    monkeypatch.setattr(start.os, "chdir", lambda path: None)
    monkeypatch.setattr(start, "_run_checks", lambda config: results)

    with pytest.raises(SystemExit) as exc_info:
        start.main()

    assert exc_info.value.code == exit_code


@pytest.mark.parametrize("port", ["0", "65536", "-1"])
def test_parse_args_rejects_out_of_range_port(monkeypatch, port):
    monkeypatch.setattr(sys, "argv", ["start.py", "--port", port])

    with pytest.raises(SystemExit) as exc_info:
        start._parse_args()

    assert exc_info.value.code == 1


def test_parse_args_accepts_maximum_port(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["start.py", "--port", "65535"])

    config = start._parse_args()

    assert config["port"] == 65535
    assert config["agents_dir"] == start.DEFAULT_AGENTS_DIR


def test_parse_args_accepts_frontend_watch(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["start.py", "--frontend-watch"])

    config = start._parse_args()

    assert config["frontend_watch"] is True


def test_launch_forwards_frontend_watch(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(start, "_resolve_port_conflict", lambda config: True)
    monkeypatch.setattr(start.subprocess, "call", lambda cmd: calls.append(cmd) or 0)
    config = {
        "mode": "web",
        "agents_dir": str(tmp_path),
        "agent_path": None,
        "host": "127.0.0.1",
        "port": 2026,
        "frontend_watch": True,
    }

    with pytest.raises(SystemExit) as exc_info:
        start._launch(config)

    assert exc_info.value.code == 0
    assert calls[0][-1] == "--frontend-watch"


@pytest.mark.parametrize("policy", ["prompt", "next", "replace", "exit"])
def test_parse_args_accepts_port_conflict_policies(monkeypatch, policy):
    monkeypatch.setattr(
        sys,
        "argv",
        ["start.py", "--on-port-conflict", policy],
    )

    config = start._parse_args()

    assert config["port_conflict"] == policy


def test_force_replace_implies_replace_policy(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["start.py", "--force-replace"])

    config = start._parse_args()

    assert config["port_conflict"] == "replace"
    assert config["force_replace"] is True


def test_parse_args_rejects_incompatible_force_policy(monkeypatch):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "start.py",
            "--on-port-conflict",
            "next",
            "--force-replace",
        ],
    )

    with pytest.raises(SystemExit) as exc_info:
        start._parse_args()

    assert exc_info.value.code == 1


def test_prompt_defaults_to_safe_exit(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt: "")

    action = start._prompt_port_conflict_action(
        port=2026,
        suggested_port=2027,
        managed_pid=123,
    )

    assert action == "exit"


def test_prompt_rejects_replace_for_unmanaged_owner(monkeypatch):
    answers = iter(("2", "3"))
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))

    action = start._prompt_port_conflict_action(
        port=2026,
        suggested_port=2027,
        managed_pid=None,
    )

    assert action == "exit"


def test_noninteractive_conflict_exits_without_prompt(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "soulbot.server.runtime_instance.port_is_available",
        lambda host, port: False,
    )
    monkeypatch.setattr(
        "soulbot.server.runtime_instance.find_available_port",
        lambda host, port: 2027,
    )
    monkeypatch.setattr(start, "_load_managed_runtime", lambda config: None)
    monkeypatch.setattr(start, "_stdin_is_interactive", lambda: False)
    monkeypatch.setattr(
        "builtins.input",
        lambda prompt: pytest.fail("noninteractive startup must not prompt"),
    )
    config = {
        "agents_dir": str(tmp_path),
        "host": "127.0.0.1",
        "port": 2026,
        "port_conflict": None,
    }

    assert start._resolve_port_conflict(config) is False
    assert config["port"] == 2026


def test_next_policy_updates_port_and_disables_duplicate_telegram(
    monkeypatch,
    tmp_path,
):
    lease = SimpleNamespace(pid=4321)
    monkeypatch.setattr(
        "soulbot.server.runtime_instance.port_is_available",
        lambda host, port: False,
    )
    monkeypatch.setattr(
        "soulbot.server.runtime_instance.find_available_port",
        lambda host, port: 2027,
    )
    monkeypatch.setattr(start, "_load_managed_runtime", lambda config: lease)
    config = {
        "agents_dir": str(tmp_path),
        "host": "127.0.0.1",
        "port": 2026,
        "port_conflict": "next",
        "telegram": None,
    }

    assert start._resolve_port_conflict(config) is True
    assert config["port"] == 2027
    assert config["telegram"] is False


def test_replace_policy_refuses_unmanaged_process(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "soulbot.server.runtime_instance.port_is_available",
        lambda host, port: False,
    )
    monkeypatch.setattr(
        "soulbot.server.runtime_instance.find_available_port",
        lambda host, port: 2027,
    )
    monkeypatch.setattr(start, "_load_managed_runtime", lambda config: None)
    config = {
        "agents_dir": str(tmp_path),
        "host": "127.0.0.1",
        "port": 2026,
        "port_conflict": "replace",
        "force_replace": True,
    }

    assert start._resolve_port_conflict(config) is False


def test_replace_requests_graceful_shutdown_before_force(monkeypatch, tmp_path):
    lease = SimpleNamespace(pid=4321)
    requests = []
    monkeypatch.setattr(
        "soulbot.server.runtime_instance.request_runtime_shutdown",
        lambda value: requests.append(value),
    )
    monkeypatch.setattr(start, "_wait_for_port_release", lambda *args: True)
    monkeypatch.setattr("soulbot.server.runtime_instance.lease_matches_process", lambda value: True)
    config = {
        "host": "127.0.0.1",
        "port": 2026,
        "force_replace": True,
    }

    result = start._replace_managed_runtime(
        config,
        lease,
        allow_force_prompt=False,
    )

    assert result is True
    assert requests == [lease]


def test_force_fallback_fails_closed_when_identity_changes(monkeypatch):
    lease = SimpleNamespace(pid=4321)
    identities = iter((True, False))
    monkeypatch.setattr(
        "soulbot.server.runtime_instance.request_runtime_shutdown",
        lambda value: None,
    )
    monkeypatch.setattr(start, "_wait_for_port_release", lambda *args: False)
    monkeypatch.setattr(
        "soulbot.server.runtime_instance.lease_matches_process",
        lambda value: next(identities),
    )
    monkeypatch.setattr(
        "soulbot.server.runtime_instance.force_terminate_runtime",
        lambda *args, **kwargs: pytest.fail("unverified process must not be killed"),
    )
    config = {
        "host": "127.0.0.1",
        "port": 2026,
        "force_replace": True,
    }

    assert start._replace_managed_runtime(
        config,
        lease,
        allow_force_prompt=False,
    ) is False


def test_graceful_shutdown_refuses_changed_identity(monkeypatch):
    monkeypatch.setattr("soulbot.server.runtime_instance.lease_matches_process", lambda value: False)
    monkeypatch.setattr(
        "soulbot.server.runtime_instance.request_runtime_shutdown",
        lambda value: pytest.fail("No control request before identity verification"),
    )
    assert start._replace_managed_runtime(
        {"host": "127.0.0.1", "port": 2026}, SimpleNamespace(pid=4321), allow_force_prompt=False,
    ) is False


def test_launcher_recovers_only_missing_not_invalid_lease(monkeypatch, tmp_path):
    from soulbot.server import runtime_instance

    calls = []
    candidate = SimpleNamespace(pid=4321)
    monkeypatch.setattr(runtime_instance, "recover_runtime_lease", lambda *args: calls.append(args) or candidate)
    config = {"agents_dir": tmp_path, "host": "127.0.0.1", "port": 2026}
    assert start._load_managed_runtime(config) is candidate
    path = runtime_instance.runtime_lease_path(tmp_path, "127.0.0.1", 2026)
    path.parent.mkdir(parents=True)
    path.write_text("invalid", encoding="utf-8")
    assert start._load_managed_runtime(config) is None
    assert path.read_text(encoding="utf-8") == "invalid"
    assert len(calls) == 1


def test_launcher_rejects_live_lease_with_changed_process(monkeypatch, tmp_path):
    from soulbot.server import runtime_instance

    path = runtime_instance.runtime_lease_path(tmp_path, "127.0.0.1", 2026)
    runtime_instance.publish_runtime_lease(
        path, token="a" * 32, agents_dir=tmp_path, host="127.0.0.1", port=2026, pid=4321,
    )
    before = path.read_bytes()
    monkeypatch.setattr(runtime_instance, "pid_is_alive", lambda pid: True)
    monkeypatch.setattr(runtime_instance, "lease_matches_process", lambda lease: False)
    monkeypatch.setattr(runtime_instance, "recover_runtime_lease", lambda *args: pytest.fail("Existing lease must not be bypassed"))
    assert start._load_managed_runtime({"agents_dir": tmp_path, "host": "127.0.0.1", "port": 2026}) is None
    assert path.read_bytes() == before


def test_launch_passes_managed_identity_and_telegram_choice(
    monkeypatch,
    tmp_path,
):
    calls = []
    lease_path = tmp_path / "lease.json"
    monkeypatch.setattr(start, "_resolve_port_conflict", lambda config: True)
    monkeypatch.setattr(start.secrets, "token_hex", lambda size: "a" * 32)
    monkeypatch.setattr(
        "soulbot.server.runtime_instance.runtime_lease_path",
        lambda agents_dir, host, port: lease_path,
    )
    monkeypatch.setattr(start.subprocess, "call", lambda cmd: calls.append(cmd) or 0)
    config = {
        "mode": "web",
        "agents_dir": str(tmp_path),
        "agent_path": None,
        "host": "127.0.0.1",
        "port": 2026,
        "frontend_watch": False,
        "telegram": False,
    }

    with pytest.raises(SystemExit) as exc_info:
        start._launch(config)

    assert exc_info.value.code == 0
    command = calls[0]
    assert command[command.index("--launcher-lease") + 1] == str(lease_path)
    assert command[command.index("--launcher-token") + 1] == "a" * 32
    assert "--no-telegram" in command


def test_launch_makes_relative_web_agents_directory_absolute(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "agents").mkdir()
    calls = []
    monkeypatch.setattr(start, "_resolve_port_conflict", lambda config: True)
    monkeypatch.setattr(start.subprocess, "call", lambda cmd: calls.append(cmd) or 0)
    config = {"mode": "web", "agents_dir": "agents", "agent_path": None,
              "host": "127.0.0.1", "port": 2026, "frontend_watch": False, "telegram": False}
    with pytest.raises(SystemExit) as exc_info:
        start._launch(config)
    assert exc_info.value.code == 0
    command = calls[0]
    assert command[command.index("--agents-dir") + 1] == str((tmp_path / "agents").resolve())
