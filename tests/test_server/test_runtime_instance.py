"""Tests for managed local Web-runtime identity and shutdown control."""

from __future__ import annotations

import json
import os
import threading

import pytest

from soulbot.server import runtime_instance


def _publish(tmp_path, *, token: str = "a" * 32, pid: int | None = None):
    path = runtime_instance.runtime_lease_path(tmp_path, "127.0.0.1", 2026)
    return runtime_instance.publish_runtime_lease(
        path,
        token=token,
        agents_dir=tmp_path,
        host="127.0.0.1",
        port=2026,
        pid=pid,
    )


def test_runtime_lease_round_trip_and_token_owned_cleanup(tmp_path):
    lease = _publish(tmp_path)

    loaded = runtime_instance.load_runtime_lease(
        lease.path,
        agents_dir=tmp_path,
        host="127.0.0.1",
        port=2026,
    )

    assert loaded == lease
    runtime_instance.request_runtime_shutdown(lease)
    assert lease.shutdown_file.read_text(encoding="utf-8").strip() == lease.token
    runtime_instance.release_runtime_lease(lease)
    assert not lease.path.exists()
    assert not lease.shutdown_file.exists()


def test_runtime_lease_rejects_wrong_bind_target(tmp_path):
    wrong = tmp_path / "data" / ".soulbot_runtime" / "wrong.json"

    with pytest.raises(ValueError, match="does not match"):
        runtime_instance.publish_runtime_lease(
            wrong,
            token="a" * 32,
            agents_dir=tmp_path,
            host="127.0.0.1",
            port=2026,
        )


def test_runtime_lease_rejects_tampered_shutdown_path(tmp_path):
    lease = _publish(tmp_path)
    payload = json.loads(lease.path.read_text(encoding="utf-8"))
    payload["shutdown_file"] = str(tmp_path / "untrusted.stop")
    lease.path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = runtime_instance.load_runtime_lease(
        lease.path,
        agents_dir=tmp_path,
        host="127.0.0.1",
        port=2026,
    )

    assert loaded is None


def test_release_does_not_remove_a_new_owner_lease(tmp_path):
    old = _publish(tmp_path, token="a" * 32)
    new = _publish(tmp_path, token="b" * 32)

    runtime_instance.release_runtime_lease(old)

    assert new.path.exists()
    loaded = runtime_instance.load_runtime_lease(
        new.path,
        agents_dir=tmp_path,
        host="127.0.0.1",
        port=2026,
    )
    assert loaded == new


def test_shutdown_watcher_ignores_wrong_token_then_fires_once(tmp_path):
    lease = _publish(tmp_path)
    called = threading.Event()
    stop, watcher = runtime_instance.start_shutdown_watcher(
        lease,
        called.set,
        poll_interval=0.01,
    )
    try:
        lease.shutdown_file.write_text("wrong\n", encoding="utf-8")
        assert not called.wait(timeout=0.05)
        runtime_instance.request_runtime_shutdown(lease)
        assert called.wait(timeout=1)
        watcher.join(timeout=1)
        assert not watcher.is_alive()
    finally:
        stop.set()
        watcher.join(timeout=1)
        runtime_instance.release_runtime_lease(lease)


def test_atomic_write_retries_transient_replace_denial(monkeypatch, tmp_path):
    target = tmp_path / "runtime.json"
    real_replace = os.replace
    attempts = 0

    def flaky_replace(source, destination):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise PermissionError("temporarily locked")
        real_replace(source, destination)

    monkeypatch.setattr(runtime_instance.os, "replace", flaky_replace)

    runtime_instance._atomic_write(target, "ready\n")

    assert attempts == 3
    assert target.read_text(encoding="utf-8") == "ready\n"
    assert list(tmp_path.glob("*.tmp")) == []


def test_find_available_port_uses_next_candidate(monkeypatch):
    checked = []

    def available(host, port):
        checked.append(port)
        return port == 2028

    monkeypatch.setattr(runtime_instance, "port_is_available", available)

    assert runtime_instance.find_available_port("127.0.0.1", 2026) == 2028
    assert checked == [2027, 2028]


def test_pid_is_alive_for_current_process():
    assert runtime_instance.pid_is_alive(os.getpid()) is True


def test_process_identity_requires_launcher_token(monkeypatch, tmp_path):
    lease = _publish(tmp_path, pid=4321)
    monkeypatch.setattr(runtime_instance, "pid_is_alive", lambda pid: True)
    monkeypatch.setattr(
        runtime_instance,
        "_process_command_line",
        lambda pid: "python -m soulbot web --port 2026 --launcher-token wrong",
    )

    assert runtime_instance.lease_matches_process(lease) is False

    monkeypatch.setattr(
        runtime_instance,
        "_process_command_line",
        lambda pid: (
            "python -m soulbot web --port 2026 "
            f"--launcher-token {lease.token}"
        ),
    )
    assert runtime_instance.lease_matches_process(lease) is True


def test_force_termination_refuses_unverified_process(monkeypatch, tmp_path):
    lease = _publish(tmp_path, pid=4321)
    monkeypatch.setattr(
        runtime_instance,
        "lease_matches_process",
        lambda value: False,
    )
    monkeypatch.setattr(
        runtime_instance.os,
        "kill",
        lambda *args: pytest.fail("unverified process must not be signaled"),
    )

    assert runtime_instance.force_terminate_runtime(lease) is False


def test_force_termination_signals_verified_process(monkeypatch, tmp_path):
    lease = _publish(tmp_path, pid=4321)
    signals = []
    states = iter((True, False))
    monkeypatch.setattr(
        runtime_instance,
        "lease_matches_process",
        lambda value: True,
    )
    monkeypatch.setattr(
        runtime_instance,
        "pid_is_alive",
        lambda pid: next(states),
    )
    monkeypatch.setattr(
        runtime_instance.os,
        "kill",
        lambda pid, sent_signal: signals.append((pid, sent_signal)),
    )

    assert runtime_instance.force_terminate_runtime(lease) is True
    assert signals == [(4321, runtime_instance.signal.SIGTERM)]
