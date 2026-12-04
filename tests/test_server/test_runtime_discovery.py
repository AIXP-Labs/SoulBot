"""Recover only a missing managed lease, never trust an arbitrary listener."""

from __future__ import annotations

import copy
import os
import subprocess
import sys
import time

import pytest

from soulbot.server import runtime_instance as runtime


def listener(tmp_path):
    agents = tmp_path / "agents with space"
    agents.mkdir()
    path = runtime.runtime_lease_path(agents, "127.0.0.1", 2026)
    argv = [sys.executable, "-m", "soulbot", "web", "--agents-dir", str(agents),
            "--host", "127.0.0.1", "--port", "2026", "--launcher-lease", str(path),
            "--launcher-token", "a" * 32, "--no-telegram"]
    record = {"pid": 43210, "address": "127.0.0.1", "port": 2026, "executable": sys.executable,
              "command_line": subprocess.list2cmdline(argv), "started_at": time.time() - 10}
    return agents, path, argv, record


def test_missing_lease_recovers_stable_owner_without_writing(monkeypatch, tmp_path):
    agents, path, argv, record = listener(tmp_path)
    queries = []

    def records(port):
        queries.append(port)
        return [copy.deepcopy(record)]

    monkeypatch.setattr(runtime, "_windows_listener_processes", records)
    monkeypatch.setattr(runtime, "_windows_argv", lambda raw: argv)
    recovered = runtime.recover_runtime_lease(agents, "127.0.0.1", 2026)
    assert recovered is not None
    assert recovered.pid == record["pid"] and recovered.token == "a" * 32
    assert recovered.started_at == record["started_at"]
    assert recovered.path == path and recovered.agents_dir == agents.resolve()
    assert queries == [2026, 2026]
    assert not path.exists() and not path.parent.exists()


@pytest.mark.parametrize("bad", ["pid_bool", "wrong_address", "wrong_port", "other_python", "no_start_time",
                                 "nan_start", "negative_start", "script_not_module", "bad_token", "missing_token",
                                 "other_agents", "other_lease", "other_host", "other_port", "duplicate_option",
                                 "unknown_option", "conflicting_telegram", "wrong_argv_python"])
def test_listener_metadata_and_argv_fail_closed(tmp_path, bad):
    agents, path, argv, record = listener(tmp_path)
    if bad == "pid_bool":
        record["pid"] = True
    elif bad == "wrong_address":
        record["address"] = "127.0.0.2"
    elif bad == "wrong_port":
        record["port"] = 2027
    elif bad == "other_python":
        record["executable"] = str(tmp_path / "other-python.exe")
    elif bad == "no_start_time":
        record.pop("started_at")
    elif bad == "nan_start":
        record["started_at"] = float("nan")
    elif bad == "negative_start":
        record["started_at"] = -1
    elif bad == "script_not_module":
        argv[1:4] = ["-c", "print('-m soulbot web')"]
    elif bad == "bad_token":
        argv[argv.index("--launcher-token") + 1] = "not-a-control-token"
    elif bad == "missing_token":
        index = argv.index("--launcher-token")
        del argv[index:index + 2]
    elif bad == "other_agents":
        argv[argv.index("--agents-dir") + 1] = str(tmp_path / "another-agent")
    elif bad == "other_lease":
        argv[argv.index("--launcher-lease") + 1] = str(tmp_path / "wrong.json")
    elif bad == "other_host":
        argv[argv.index("--host") + 1] = "0.0.0.0"
    elif bad == "other_port":
        argv[argv.index("--port") + 1] = "2027"
    elif bad == "duplicate_option":
        argv += ["--port", "2026"]
    elif bad == "unknown_option":
        argv += ["--unknown", "value"]
    elif bad == "conflicting_telegram":
        argv += ["--telegram"]
    elif bad == "wrong_argv_python":
        argv[0] = str(tmp_path / "other-python.exe")
    assert runtime._lease_from_listener(record, argv, agents, "127.0.0.1", 2026) is None
    assert not path.exists()


@pytest.mark.parametrize("changed", ["pid", "command_line", "started_at", "executable"])
def test_recovery_refuses_owner_change_during_probe(monkeypatch, tmp_path, changed):
    agents, path, argv, record = listener(tmp_path)
    second = dict(record)
    second[changed] = "different" if isinstance(second[changed], str) else second[changed] + 1
    snapshots = iter(([record], [second]))
    monkeypatch.setattr(runtime, "_windows_listener_processes", lambda port: next(snapshots))
    monkeypatch.setattr(runtime, "_windows_argv", lambda raw: argv)
    assert runtime.recover_runtime_lease(agents, "127.0.0.1", 2026) is None
    assert not path.exists()


def test_existing_invalid_record_is_not_bypassed(monkeypatch, tmp_path):
    agents, path, _, _ = listener(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("invalid", encoding="utf-8")
    monkeypatch.setattr(runtime, "_windows_listener_processes", lambda port: pytest.fail("Must not bypass an existing record"))
    assert runtime.recover_runtime_lease(agents, "127.0.0.1", 2026) is None
    assert path.read_text(encoding="utf-8") == "invalid"


def test_ambiguous_listener_is_not_managed(monkeypatch, tmp_path):
    agents, path, argv, record = listener(tmp_path)
    other = dict(record, pid=54321)
    monkeypatch.setattr(runtime, "_windows_listener_processes", lambda port: [record, other])
    monkeypatch.setattr(runtime, "_windows_argv", lambda raw: argv)
    assert runtime.recover_runtime_lease(agents, "127.0.0.1", 2026) is None
    assert not path.exists()


def test_relative_agents_argument_cannot_prove_listener_working_directory(monkeypatch, tmp_path):
    agents, _, argv, record = listener(tmp_path)
    monkeypatch.chdir(tmp_path)
    argv[argv.index("--agents-dir") + 1] = agents.name
    assert runtime._lease_from_listener(record, argv, agents, "127.0.0.1", 2026) is None


def test_record_created_during_probe_is_not_overwritten(monkeypatch, tmp_path):
    agents, path, argv, record = listener(tmp_path)
    reads = []

    def records(port):
        reads.append(port)
        if len(reads) == 2:
            path.parent.mkdir(parents=True)
            path.write_text("new-owner-record", encoding="utf-8")
        return [copy.deepcopy(record)]

    monkeypatch.setattr(runtime, "_windows_listener_processes", records)
    monkeypatch.setattr(runtime, "_windows_argv", lambda raw: argv)
    assert runtime.recover_runtime_lease(agents, "127.0.0.1", 2026) is None
    assert path.read_text(encoding="utf-8") == "new-owner-record"


@pytest.mark.skipif(os.name != "nt", reason="Windows command-line API")
@pytest.mark.parametrize("extra", [[], ["--frontend-watch"], ["--label", "a b"], ["--label", "\u6d4b\u8bd5"]])
def test_windows_commandline_round_trip(extra):
    argv = [sys.executable, "-m", "soulbot", "web", *extra]
    assert runtime._windows_argv(subprocess.list2cmdline(argv)) == argv


def test_listener_query_errors_are_private_and_fail_closed(monkeypatch, capsys):
    monkeypatch.setattr(runtime.shutil, "which", lambda value: "powershell")
    monkeypatch.setattr(runtime.subprocess, "run", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("private-detail")))
    assert runtime._windows_listener_processes(2026) == []
    assert "private-detail" not in capsys.readouterr().out
