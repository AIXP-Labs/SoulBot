"""Fixed release artifacts must never depend on future live-log appends."""
import copy
import hashlib
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

import pytest

from tools import release_evidence as logs


@pytest.fixture
def captured(tmp_path):
    runtime, snapshot = tmp_path / "runtime.log", tmp_path / "startup.snapshot.log"
    runtime.write_bytes(b"startup\r\n")
    return runtime, snapshot, logs.snapshot_runtime_log(runtime, snapshot)


def test_actual95_append_shape_no_longer_changes_sealed_snapshot(captured):
    runtime, snapshot, evidence = captured
    initial = snapshot.read_bytes()
    old_whole_log_hash = hashlib.sha256(runtime.read_bytes()).hexdigest()
    with runtime.open("ab") as stream:
        stream.write(b"later network diagnostic\n")
    assert hashlib.sha256(runtime.read_bytes()).hexdigest() != old_whole_log_hash
    assert snapshot.read_bytes() == initial
    assert logs.verify_runtime_log_snapshot(evidence)["status"] == "PASS"
    observed = logs.verify_runtime_log_prefix(evidence)
    assert observed["prefix_unchanged"] and observed["appended_bytes"] == 25
    assert evidence["runtime_observation"]["mutable"] is True


def test_snapshot_verification_is_independent_of_removed_runtime(captured):
    runtime, _, evidence = captured
    runtime.unlink()
    assert logs.verify_runtime_log_snapshot(evidence)["status"] == "PASS"
    with pytest.raises(FileNotFoundError):
        logs.verify_runtime_log_prefix(evidence)


@pytest.mark.parametrize("mutation", ["truncate", "rewrite", "replace"])
def test_live_prefix_guard_rejects_unknown_changes(captured, mutation):
    runtime, snapshot, evidence = captured
    original = snapshot.read_bytes()
    if mutation == "truncate":
        runtime.write_bytes(b"s")
    elif mutation == "rewrite":
        runtime.write_bytes(b"different")
    else:
        replacement = runtime.with_name("replacement.log")
        replacement.write_bytes(original)
        os.replace(replacement, runtime)
    with pytest.raises(ValueError):
        logs.verify_runtime_log_prefix(evidence)
    assert snapshot.read_bytes() == original


@pytest.mark.parametrize("mutation", ["append", "rewrite"])
def test_snapshot_itself_must_remain_exact(captured, mutation):
    _, snapshot, evidence = captured
    snapshot.write_bytes(snapshot.read_bytes() + b"x" if mutation == "append" else b"different")
    with pytest.raises(ValueError):
        logs.verify_runtime_log_snapshot(evidence)


@pytest.mark.parametrize("payload,limit,success", [(b"", 1, True), (b"1234", 4, True), (b"12345", 4, False)])
def test_exact_byte_budget_and_empty_log(tmp_path, payload, limit, success):
    runtime, snapshot = tmp_path / "runtime.log", tmp_path / "snapshot.log"
    runtime.write_bytes(payload)
    if success:
        evidence = logs.snapshot_runtime_log(runtime, snapshot, max_bytes=limit)
        assert snapshot.read_bytes() == payload and evidence["snapshot"]["bytes"] == len(payload)
    else:
        with pytest.raises(ValueError, match="byte limit"):
            logs.snapshot_runtime_log(runtime, snapshot, max_bytes=limit)
        assert not snapshot.exists()


@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
def test_invalid_budget_does_not_create_output(tmp_path, limit):
    runtime, snapshot = tmp_path / "runtime.log", tmp_path / "snapshot.log"
    runtime.write_bytes(b"x")
    with pytest.raises(ValueError, match="positive integer"):
        logs.snapshot_runtime_log(runtime, snapshot, max_bytes=limit)
    assert not snapshot.exists()


def test_same_path_and_existing_snapshot_never_overwritten(captured):
    runtime, snapshot, _ = captured
    original = snapshot.read_bytes()
    with pytest.raises(ValueError, match="separate"):
        logs.snapshot_runtime_log(runtime, runtime)
    with pytest.raises(FileExistsError):
        logs.snapshot_runtime_log(runtime, snapshot)
    assert snapshot.read_bytes() == runtime.read_bytes() == original


def test_non_file_or_missing_parent_refused(tmp_path):
    directory = tmp_path / "directory"
    directory.mkdir()
    runtime = tmp_path / "runtime.log"
    runtime.write_bytes(b"x")
    with pytest.raises(ValueError):
        logs.snapshot_runtime_log(directory, tmp_path / "snapshot.log")
    with pytest.raises(FileNotFoundError):
        logs.snapshot_runtime_log(runtime, tmp_path / "absent" / "snapshot.log")


def test_hardlink_source_alias_refused_before_output(tmp_path):
    runtime = tmp_path / "runtime.log"
    runtime.write_bytes(b"x")
    alias = tmp_path / "alias.log"
    os.link(runtime, alias)
    with pytest.raises(ValueError):
        logs.snapshot_runtime_log(alias, tmp_path / "snapshot.log")
    assert not (tmp_path / "snapshot.log").exists()


def test_source_symlink_refused(tmp_path):
    runtime = tmp_path / "runtime.log"
    runtime.write_bytes(b"x")
    alias = tmp_path / "alias.log"
    try:
        alias.symlink_to(runtime)
    except OSError:
        pytest.skip("This account cannot create a file symlink")
    with pytest.raises(ValueError):
        logs.snapshot_runtime_log(alias, tmp_path / "snapshot.log")


@pytest.mark.skipif(os.name != "nt", reason="Windows reparse-point fixture")
def test_reparse_parent_refused_with_real_junction(tmp_path):
    target, alias = tmp_path / "actual", tmp_path / "junction"
    target.mkdir()
    (target / "runtime.log").write_bytes(b"x")
    result = subprocess.run(["cmd", "/c", "mklink", "/J", str(alias), str(target)],
                            capture_output=True, check=False)
    if result.returncode:
        pytest.skip("This account cannot create a temporary junction")
    try:
        with pytest.raises(ValueError, match="reparse"):
            logs.snapshot_runtime_log(alias / "runtime.log", tmp_path / "snapshot.log")
        with pytest.raises(ValueError, match="reparse"):
            logs.snapshot_runtime_log(target / "runtime.log", alias / "snapshot.log")
        assert not (target / "snapshot.log").exists()
    finally:
        alias.rmdir()


@pytest.mark.parametrize("change", ["schema", "prefix", "cutoff", "identity", "same_path"])
def test_mismatched_observation_metadata_is_rejected(captured, change):
    _, _, original = captured
    evidence = copy.deepcopy(original)
    if change == "schema":
        evidence["schema"] = "unknown"
    elif change == "prefix":
        evidence["runtime_observation"]["prefix_sha256"] = "0" * 64
    elif change == "cutoff":
        evidence["runtime_observation"]["cutoff_bytes"] += 1
    elif change == "identity":
        evidence["runtime_observation"]["inode"] += 1
    else:
        evidence["snapshot"]["path"] = evidence["runtime_observation"]["path"]
    with pytest.raises(ValueError):
        logs.verify_runtime_log_prefix(evidence)


@pytest.mark.parametrize("mutation", ["append", "rewrite", "truncate", "replace"])
def test_source_change_during_capture_has_explicit_cutoff_or_refusal(tmp_path, monkeypatch, mutation):
    runtime, snapshot = tmp_path / "runtime.log", tmp_path / "snapshot.log"
    original = b"startup\r\n"
    runtime.write_bytes(original)
    hasher = logs._hash_prefix

    def after_copy(reader, size, sink=None):
        digest = hasher(reader, size, sink)
        if sink is not None:
            if mutation == "append":
                with runtime.open("ab") as stream:
                    stream.write(b"later")
            elif mutation == "rewrite":
                runtime.write_bytes(b"different")
            elif mutation == "truncate":
                runtime.write_bytes(b"x")
            else:
                replacement = tmp_path / "replacement.log"
                replacement.write_bytes(original)
                os.replace(replacement, runtime)
        return digest

    monkeypatch.setattr(logs, "_hash_prefix", after_copy)
    if mutation == "append":
        evidence = logs.snapshot_runtime_log(runtime, snapshot)
        assert snapshot.read_bytes() == original
        assert logs.verify_runtime_log_prefix(evidence)["appended_bytes"] == 5
    else:
        # Windows can refuse a replacement while the reader is open. Either
        # that OS refusal or our detected mutation must abort the capture.
        with pytest.raises((OSError, ValueError)):
            logs.snapshot_runtime_log(runtime, snapshot)
        assert not snapshot.exists()


def test_module_execution_is_inert_without_file_or_process_operations():
    source = compile(Path(logs.__file__).read_bytes(), logs.__file__, "exec")

    def prohibited(*_args, **_kwargs):
        raise AssertionError("Module import must not perform file/process operations")

    namespace = {"__name__": "release_evidence_import_control"}
    with patch("builtins.open", prohibited), patch("os.open", prohibited), \
            patch("os.mkdir", prohibited), patch("subprocess.Popen", prohibited):
        exec(source, namespace)
    assert callable(namespace["snapshot_runtime_log"])
