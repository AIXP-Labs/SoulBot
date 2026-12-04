"""One-shot ACP diagnostic capture: arming, scrubbing, and containment."""
from __future__ import annotations

import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from soulacp import RPCError

from soulbot.models import quota_capture
from soulbot.models.quota_capture import (
    CAPTURE_FILE_ENV,
    maybe_capture_acp_payload,
    scrub_text,
)


@pytest.fixture(autouse=True)
def _rearm(monkeypatch):
    """Each test starts disarmed and with a fresh process-level shot."""
    monkeypatch.delenv(CAPTURE_FILE_ENV, raising=False)
    monkeypatch.setattr(quota_capture, "_captured_this_process", False)


def _arm(monkeypatch, tmp_path: Path) -> Path:
    target = tmp_path / "capture.json"
    monkeypatch.setenv(CAPTURE_FILE_ENV, str(target))
    return target


def _prompt_error(message: str = "Usage limit reached; resets at 4am", **kw):
    kw.setdefault("code", -32603)
    kw.setdefault("method", "session/prompt")
    return RPCError(message=message, **kw)


class TestArming:
    def test_disarmed_by_default(self, tmp_path):
        assert maybe_capture_acp_payload(_prompt_error()) is False

    def test_armed_captures_matching_error(self, monkeypatch, tmp_path):
        target = _arm(monkeypatch, tmp_path)

        assert maybe_capture_acp_payload(_prompt_error()) is True

        record = json.loads(target.read_text(encoding="utf-8"))
        assert record["code"] == -32603
        assert record["method"] == "session/prompt"
        assert "Usage limit reached" in record["message_scrubbed"]

    def test_single_shot_within_process(self, monkeypatch, tmp_path):
        target = _arm(monkeypatch, tmp_path)

        assert maybe_capture_acp_payload(_prompt_error()) is True
        target.unlink()  # even with the file gone...
        assert maybe_capture_acp_payload(_prompt_error()) is False

    def test_existing_file_means_disarmed_across_restarts(
        self, monkeypatch, tmp_path
    ):
        target = _arm(monkeypatch, tmp_path)
        target.write_text("{}", encoding="utf-8")  # a previous run captured

        assert maybe_capture_acp_payload(_prompt_error()) is False
        assert target.read_text(encoding="utf-8") == "{}"  # untouched

    def test_unwritable_path_never_raises(self, monkeypatch, tmp_path):
        monkeypatch.setenv(
            CAPTURE_FILE_ENV, str(tmp_path / "no_dir" / "capture.json")
        )

        assert maybe_capture_acp_payload(_prompt_error()) is False


class TestPortablePath:
    def test_relative_name_anchors_at_agents_data_dir(
        self, monkeypatch, tmp_path
    ):
        """A bare file name must land in <agents_dir>/data regardless of CWD."""
        agents_dir = tmp_path / "deploy" / "agents"
        agents_dir.mkdir(parents=True)
        monkeypatch.setenv("SOULBOT_AGENTS_DIR", str(agents_dir))
        monkeypatch.setenv(CAPTURE_FILE_ENV, "quota_capture.json")
        monkeypatch.chdir(tmp_path)  # CWD elsewhere on purpose

        assert maybe_capture_acp_payload(
            _prompt_error(), provider="gemini", model="gemini-acp/gemini-3"
        ) is True

        target = agents_dir / "data" / "quota_capture.json"
        record = json.loads(target.read_text(encoding="utf-8"))
        assert record["provider"] == "gemini"
        assert record["model"] == "gemini-acp/gemini-3"

    def test_relative_name_without_runtime_anchor_uses_cwd_data_dir(
        self, monkeypatch, tmp_path
    ):
        """Ad-hoc embeddings must not drop diagnostics in a repository root."""
        monkeypatch.delenv("SOULBOT_AGENTS_DIR", raising=False)
        monkeypatch.setenv(CAPTURE_FILE_ENV, "quota_capture.json")
        monkeypatch.chdir(tmp_path)

        assert maybe_capture_acp_payload(_prompt_error()) is True
        assert (tmp_path / "data" / "quota_capture.json").is_file()
        assert not (tmp_path / "quota_capture.json").exists()

    def test_absolute_path_is_honoured_verbatim(self, monkeypatch, tmp_path):
        target = _arm(monkeypatch, tmp_path)
        monkeypatch.setenv("SOULBOT_AGENTS_DIR", str(tmp_path / "unused"))

        assert maybe_capture_acp_payload(_prompt_error()) is True
        assert target.exists()


class TestTargetSelection:
    def test_non_prompt_method_is_ignored(self, monkeypatch, tmp_path):
        _arm(monkeypatch, tmp_path)
        error = _prompt_error(method="initialize")

        assert maybe_capture_acp_payload(error) is False

    def test_context_overflow_is_ignored(self, monkeypatch, tmp_path):
        """The known-classified failure must not spend the single shot."""
        _arm(monkeypatch, tmp_path)

        assert maybe_capture_acp_payload(
            _prompt_error(message="Prompt is too long")
        ) is False

    def test_plain_exception_is_ignored(self, monkeypatch, tmp_path):
        _arm(monkeypatch, tmp_path)

        assert maybe_capture_acp_payload(ValueError("boom")) is False


class TestScrubbing:
    def test_session_id_is_dropped_and_paths_tokens_scrubbed(
        self, monkeypatch, tmp_path
    ):
        target = _arm(monkeypatch, tmp_path)
        error = _prompt_error(
            message=(
                r"limit hit for C:\Users\alice\proj and /home/alice/x "
                "contact ops@example.com token sk-abc123456789"
            ),
            session_id="sid-secret-abcdef",
            data={
                "details": "resets at 4am",
                "api_key": "raw-secret-value",
                "trace": "deadbeefdeadbeefdeadbeefdeadbeef",
            },
        )

        assert maybe_capture_acp_payload(error) is True

        raw = target.read_text(encoding="utf-8")
        assert "sid-secret-abcdef" not in raw
        assert "alice" not in raw
        assert "ops@example.com" not in raw
        assert "sk-abc123456789" not in raw
        assert "raw-secret-value" not in raw
        assert "deadbeefdeadbeefdeadbeefdeadbeef" not in raw
        record = json.loads(raw)
        assert record["data_scrubbed"]["details"] == "resets at 4am"
        assert record["data_scrubbed"]["api_key"] == "<redacted>"

    def test_stderr_recorded_as_count_only(self, monkeypatch, tmp_path):
        target = _arm(monkeypatch, tmp_path)
        error = _prompt_error(
            stderr_tail=["secret line one", "secret line two"]
        )

        assert maybe_capture_acp_payload(error) is True

        raw = target.read_text(encoding="utf-8")
        assert "secret line" not in raw
        assert json.loads(raw)["stderr_line_count"] == 2

    def test_scrub_text_keeps_ordinary_sentences(self):
        text = "Usage limit reached. Your limit will reset at 3pm."

        assert scrub_text(text) == text

    def test_keys_provider_and_model_are_scrubbed(
        self,
        monkeypatch,
        tmp_path,
    ):
        target = _arm(monkeypatch, tmp_path)
        error = _prompt_error(
            data={r"C:\Users\alice\secret-sk-abc123456789": "shape"},
        )

        assert maybe_capture_acp_payload(
            error,
            provider="ops@example.com",
            model=r"C:\Users\alice\models\private",
        ) is True

        raw = target.read_text(encoding="utf-8")
        assert "alice" not in raw
        assert "ops@example.com" not in raw
        assert "sk-abc123456789" not in raw

    def test_long_secretish_key_is_classified_before_key_scrubbing(
        self,
        monkeypatch,
        tmp_path,
    ):
        target = _arm(monkeypatch, tmp_path)
        secret = "short-private-value"
        long_key = "provider_internal_authorization_token_" + ("x" * 300)

        assert maybe_capture_acp_payload(
            _prompt_error(data={long_key: secret})
        ) is True

        raw = target.read_text(encoding="utf-8")
        assert secret not in raw
        assert "<redacted>" in raw

    def test_forward_slash_windows_paths_and_type_names_are_scrubbed(
        self,
        monkeypatch,
        tmp_path,
    ):
        target = _arm(monkeypatch, tmp_path)
        private_type = type("D:/newworkspace/private/provider_type", (), {})

        assert maybe_capture_acp_payload(
            _prompt_error(
                message="provider failed under D:/newworkspace/private/runtime",
                data={"object": private_type()},
            )
        ) is True

        raw = target.read_text(encoding="utf-8")
        assert "newworkspace" not in raw
        assert "provider_type" not in raw

    def test_nonfinite_diagnostic_values_do_not_spend_capture(
        self,
        monkeypatch,
        tmp_path,
    ):
        target = _arm(monkeypatch, tmp_path)
        error = _prompt_error(
            data={"nan": float("nan"), "infinity": float("inf")},
            elapsed_ms=float("nan"),
        )

        assert maybe_capture_acp_payload(error) is True

        record = json.loads(target.read_text(encoding="utf-8"))
        assert record["elapsed_ms"] is None
        assert record["data_scrubbed"] == {
            "nan": "<non-finite>",
            "infinity": "<non-finite>",
        }

    def test_wide_nested_data_is_globally_bounded(
        self,
        monkeypatch,
        tmp_path,
    ):
        target = _arm(monkeypatch, tmp_path)
        data = {
            f"branch-{branch}": {
                f"item-{item}": "x" * 2_000
                for item in range(30)
            }
            for branch in range(30)
        }

        assert maybe_capture_acp_payload(_prompt_error(data=data)) is True

        payload = target.read_bytes()
        record = json.loads(payload)
        assert len(payload) <= quota_capture.MAX_CAPTURE_BYTES
        assert record["data_truncated"] is True


class TestDurableWrite:
    def test_short_os_writes_are_completed(self, monkeypatch, tmp_path):
        target = _arm(monkeypatch, tmp_path)
        real_write = os.write
        calls = 0

        def short_write(fd, payload):
            nonlocal calls
            calls += 1
            return real_write(fd, payload[:7])

        monkeypatch.setattr(quota_capture.os, "write", short_write)

        assert maybe_capture_acp_payload(_prompt_error()) is True
        assert calls > 1
        assert json.loads(target.read_text(encoding="utf-8"))["code"] == -32603

    def test_failed_write_removes_incomplete_capture(
        self,
        monkeypatch,
        tmp_path,
    ):
        target = _arm(monkeypatch, tmp_path)
        real_write = os.write

        def failed_write(fd, payload):
            real_write(fd, payload[:1])
            raise OSError("simulated write failure")

        monkeypatch.setattr(quota_capture.os, "write", failed_write)

        assert maybe_capture_acp_payload(_prompt_error()) is False
        assert target.exists() is False
        assert quota_capture._captured_this_process is False

    def test_concurrent_file_exists_does_not_disarm_after_failed_writer(
        self,
        monkeypatch,
        tmp_path,
    ):
        target = _arm(monkeypatch, tmp_path)
        first_write_started = threading.Event()
        release_first_write = threading.Event()
        real_write = os.write
        first_call = True
        call_lock = threading.Lock()

        def fail_first_writer(fd, payload):
            nonlocal first_call
            with call_lock:
                should_fail = first_call
                first_call = False
            if should_fail:
                first_write_started.set()
                assert release_first_write.wait(timeout=1)
                real_write(fd, payload[:1])
                raise OSError("simulated first-writer failure")
            return real_write(fd, payload)

        monkeypatch.setattr(quota_capture.os, "write", fail_first_writer)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(maybe_capture_acp_payload, _prompt_error())
            assert first_write_started.wait(timeout=1)
            second = pool.submit(maybe_capture_acp_payload, _prompt_error())
            time.sleep(0.05)
            release_first_write.set()
            results = [first.result(timeout=1), second.result(timeout=1)]

        assert results == [False, True]
        assert json.loads(target.read_text(encoding="utf-8"))["code"] == -32603
        assert quota_capture._captured_this_process is True

    def test_success_message_does_not_disclose_absolute_path(
        self,
        monkeypatch,
        tmp_path,
        capsys,
    ):
        _arm(monkeypatch, tmp_path)

        assert maybe_capture_acp_payload(_prompt_error()) is True

        stderr = capsys.readouterr().err
        assert tmp_path.name not in stderr
        assert "wrote one scrubbed ACP failure record" in stderr
