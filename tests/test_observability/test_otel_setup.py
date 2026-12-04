"""Tests for otel_setup.py — init_otel, FileSpanExporter, shutdown_otel.

Covers:
- B1: FileSpanExporter writes single-line JSONL
- B8: Resource has expected attributes (service.name/version/instance.id/env)
- B9: PII redaction (default strips gen_ai.input.messages / .output.messages)
- B15: init_otel is idempotent (second call is a no-op)
- Phase 1: Metrics singleton records to InMemoryMetricReader
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor

from soulbot.observability import semconv as sc
from soulbot.observability.otel_setup import (
    FileSpanExporter,
    _build_resource,
    init_otel,
    shutdown_otel,
)


class TestFileSpanExporter:
    """FileSpanExporter tests use a local TracerProvider (not set as global) so
    that they don't collide with other tests — OTel global tracer provider can
    only be set once per process."""

    def _make_tracer(self, exporter):
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        return provider.get_tracer("test")

    def test_b1_single_line_jsonl(self, tmp_path, monkeypatch):
        """B1: each span serialized to exactly one line (indent=None forced)."""
        monkeypatch.setenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "false")
        out = tmp_path / "spans.jsonl"
        tracer = self._make_tracer(FileSpanExporter(out))

        for name in ("test1", "test2"):
            with tracer.start_as_current_span(name):
                pass

        lines = out.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 2, f"expected 2 spans, got {len(lines)}"
        for line in lines:
            obj = json.loads(line)  # valid JSON each
            assert "name" in obj

    def test_retention_is_disabled_by_default(self, tmp_path, monkeypatch):
        monkeypatch.delenv("SOULBOT_OTEL_RETENTION_ENABLED", raising=False)
        out = tmp_path / "spans.jsonl"
        out.write_text('{"name":"existing"}\n', encoding="utf-8")
        tracer = self._make_tracer(FileSpanExporter(out))

        with tracer.start_as_current_span("new"):
            pass

        assert len(out.read_text(encoding="utf-8").splitlines()) == 2
        assert list(tmp_path.glob(".soulbot-otel-retention-*.done")) == []

    def test_explicit_retention_rotates_before_append(self, tmp_path, monkeypatch):
        monkeypatch.setenv("SOULBOT_OTEL_RETENTION_ENABLED", "true")
        monkeypatch.setenv("SOULBOT_OTEL_COMPRESS_AFTER_DAYS", "7")
        monkeypatch.setenv("SOULBOT_OTEL_RETENTION_DAYS", "30")
        monkeypatch.setenv("SOULBOT_OTEL_RETENTION_MAX_BYTES", "1000000")
        out = tmp_path / "spans.jsonl"
        out.write_text('{"name":"existing"}\n', encoding="utf-8")
        tracer = self._make_tracer(FileSpanExporter(out))

        with tracer.start_as_current_span("new"):
            pass

        archives = list(tmp_path.glob("spans-*.jsonl"))
        assert len(archives) == 1
        assert json.loads(archives[0].read_text(encoding="utf-8"))["name"] == (
            "existing"
        )
        assert json.loads(out.read_text(encoding="utf-8"))["name"] == "new"

    def test_b9_pii_stripped_by_default(self, tmp_path, monkeypatch):
        """B9: gen_ai.input.messages absent when capture-content flag off (default)."""
        monkeypatch.setenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "false")
        out = tmp_path / "spans.jsonl"
        tracer = self._make_tracer(FileSpanExporter(out))

        with tracer.start_as_current_span("call") as span:
            span.set_attribute(sc.GEN_AI_INPUT_MESSAGES, "user: secret prompt")
            span.set_attribute(sc.GEN_AI_OUTPUT_MESSAGES, "assistant: secret reply")
            span.set_attribute(sc.GEN_AI_AGENT_NAME, "test-agent")  # should pass through

        obj = json.loads(out.read_text(encoding="utf-8").strip())
        attrs = obj.get("attributes", {})
        assert sc.GEN_AI_AGENT_NAME in attrs
        assert sc.GEN_AI_INPUT_MESSAGES not in attrs, "PII not redacted!"
        assert sc.GEN_AI_OUTPUT_MESSAGES not in attrs, "PII not redacted!"

    def test_b9_pii_kept_when_opt_in(self, tmp_path, monkeypatch):
        """B9 opt-in: when env flag = true, input/output messages preserved."""
        monkeypatch.setenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "true")
        out = tmp_path / "spans.jsonl"
        tracer = self._make_tracer(FileSpanExporter(out))

        with tracer.start_as_current_span("call") as span:
            span.set_attribute(sc.GEN_AI_INPUT_MESSAGES, "keep me")

        obj = json.loads(out.read_text(encoding="utf-8").strip())
        assert obj["attributes"][sc.GEN_AI_INPUT_MESSAGES] == "keep me"

    def test_exception_text_and_stack_are_never_persisted(self, tmp_path, monkeypatch):
        monkeypatch.setenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "true")
        out = tmp_path / "spans.jsonl"
        tracer = self._make_tracer(FileSpanExporter(out))
        secret = "private-provider-message"

        with pytest.raises(RuntimeError, match=secret):
            with tracer.start_as_current_span("call"):
                raise RuntimeError(secret)

        raw = out.read_text(encoding="utf-8")
        obj = json.loads(raw)
        assert secret not in raw
        assert obj["status"]["description"] == ""
        exception_event = next(event for event in obj["events"] if event["name"] == "exception")
        assert "exception.message" not in exception_event["attributes"]
        assert "exception.stacktrace" not in exception_event["attributes"]

    def test_concurrent_exports_do_not_overlap_file_writes(
        self,
        tmp_path,
        monkeypatch,
    ):
        exporter = FileSpanExporter(tmp_path / "spans.jsonl")
        write_started = threading.Event()
        release_write = threading.Event()
        state_lock = threading.Lock()
        active_writes = 0
        overlap_detected = False

        class FakeSpan:
            @staticmethod
            def to_json(indent=None):
                return json.dumps({
                    "name": "concurrent",
                    "attributes": {},
                    "status": {},
                    "events": [],
                })

        class BlockingFile:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def write(self, value):
                nonlocal active_writes, overlap_detected
                with state_lock:
                    active_writes += 1
                    overlap_detected = overlap_detected or active_writes > 1
                    write_started.set()
                try:
                    assert release_write.wait(timeout=1)
                finally:
                    with state_lock:
                        active_writes -= 1
                return len(value)

        monkeypatch.setattr("builtins.open", lambda *args, **kwargs: BlockingFile())

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(exporter.export, (FakeSpan(),))
            assert write_started.wait(timeout=1)
            second = pool.submit(exporter.export, (FakeSpan(),))
            time.sleep(0.05)
            release_write.set()
            assert first.result(timeout=1).name == "SUCCESS"
            assert second.result(timeout=1).name == "SUCCESS"

        assert overlap_detected is False


class TestBuildResource:
    def test_b8_required_resource_attrs(self, monkeypatch):
        monkeypatch.setenv("OTEL_SERVICE_NAME", "soulbot-test")
        monkeypatch.setenv("SOULBOT_VERSION", "9.9.9")
        monkeypatch.setenv("DEPLOY_ENV", "ci")

        resource = _build_resource()
        attrs = dict(resource.attributes)

        assert attrs.get("service.name") == "soulbot-test"
        assert attrs.get("service.version") == "9.9.9"
        assert attrs.get("deployment.environment.name") == "ci"
        assert "service.instance.id" in attrs
        assert attrs["service.instance.id"].startswith("soulbot-")
        assert "process.pid" not in attrs

    def test_explicit_instance_id_is_supported(self, monkeypatch):
        monkeypatch.setenv("OTEL_SERVICE_INSTANCE_ID", "deployment-instance-1")

        attrs = dict(_build_resource().attributes)

        assert attrs["service.instance.id"] == "deployment-instance-1"

    def test_init_shares_one_resource_between_metrics_and_traces(
        self,
        monkeypatch,
    ):
        from soulbot.observability import otel_setup as setup_mod

        captured = {}

        def install_metrics(*, resource):
            captured["metrics"] = resource

        def install_traces(spans_file=None, *, resource, settings):
            captured["traces"] = resource

        monkeypatch.setattr(setup_mod, "_INITIALIZED", False)
        monkeypatch.setattr(setup_mod, "_install_metric_provider", install_metrics)
        monkeypatch.setattr(setup_mod, "_install_trace_provider", install_traces)

        setup_mod.init_otel()

        assert captured["metrics"] is captured["traces"]
        assert (
            captured["metrics"].attributes["service.instance.id"]
            == captured["traces"].attributes["service.instance.id"]
        )
        setup_mod._INITIALIZED = False


class TestTraceExportSettings:
    _ENV_NAMES = (
        "SOULBOT_SAMPLE_RATE",
        "OTEL_BSP_MAX_QUEUE_SIZE",
        "OTEL_BSP_SCHEDULE_DELAY",
        "OTEL_BSP_MAX_EXPORT_BATCH_SIZE",
        "OTEL_BSP_EXPORT_TIMEOUT",
    )

    def _clear(self, monkeypatch):
        for name in self._ENV_NAMES:
            monkeypatch.delenv(name, raising=False)

    def test_defaults_match_documented_runtime(self, monkeypatch):
        from soulbot.observability import otel_setup as setup_mod

        self._clear(monkeypatch)
        settings = setup_mod._load_trace_export_settings()

        assert settings.sample_rate == 1.0
        assert settings.max_queue_size == 16_384
        assert settings.schedule_delay_millis == 2_000
        assert settings.max_export_batch_size == 2_048
        assert settings.export_timeout_millis == 30_000

    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("SOULBOT_SAMPLE_RATE", "nan"),
            ("SOULBOT_SAMPLE_RATE", "-0.1"),
            ("SOULBOT_SAMPLE_RATE", "1.1"),
            ("SOULBOT_SAMPLE_RATE", "not-a-number"),
            ("OTEL_BSP_MAX_QUEUE_SIZE", "0"),
            ("OTEL_BSP_MAX_QUEUE_SIZE", "100001"),
            ("OTEL_BSP_SCHEDULE_DELAY", "0"),
            ("OTEL_BSP_SCHEDULE_DELAY", "3600001"),
            ("OTEL_BSP_MAX_EXPORT_BATCH_SIZE", "0"),
            ("OTEL_BSP_EXPORT_TIMEOUT", "0"),
            ("OTEL_BSP_EXPORT_TIMEOUT", "600001"),
        ],
    )
    def test_rejects_invalid_or_unsafe_values(self, monkeypatch, name, value):
        from soulbot.observability import otel_setup as setup_mod

        self._clear(monkeypatch)
        monkeypatch.setenv(name, value)

        with pytest.raises(ValueError, match=name):
            setup_mod._load_trace_export_settings()

    def test_export_batch_cannot_exceed_queue(self, monkeypatch):
        from soulbot.observability import otel_setup as setup_mod

        self._clear(monkeypatch)
        monkeypatch.setenv("OTEL_BSP_MAX_QUEUE_SIZE", "100")
        monkeypatch.setenv("OTEL_BSP_MAX_EXPORT_BATCH_SIZE", "101")

        with pytest.raises(ValueError, match="MAX_EXPORT_BATCH_SIZE"):
            setup_mod._load_trace_export_settings()

    def test_accepts_bounded_custom_values(self, monkeypatch):
        from soulbot.observability import otel_setup as setup_mod

        self._clear(monkeypatch)
        monkeypatch.setenv("SOULBOT_SAMPLE_RATE", "0.25")
        monkeypatch.setenv("OTEL_BSP_MAX_QUEUE_SIZE", "100")
        monkeypatch.setenv("OTEL_BSP_SCHEDULE_DELAY", "250")
        monkeypatch.setenv("OTEL_BSP_MAX_EXPORT_BATCH_SIZE", "50")
        monkeypatch.setenv("OTEL_BSP_EXPORT_TIMEOUT", "1000")

        settings = setup_mod._load_trace_export_settings()

        assert settings.sample_rate == 0.25
        assert settings.max_queue_size == 100
        assert settings.schedule_delay_millis == 250
        assert settings.max_export_batch_size == 50
        assert settings.export_timeout_millis == 1_000


class TestInitOtel:
    def test_concurrent_initialization_installs_providers_once(self, monkeypatch):
        from soulbot.observability import otel_setup as setup_mod

        metric_started = threading.Event()
        release_metric = threading.Event()
        metric_calls = []
        trace_calls = []

        def install_metrics(*, resource):
            metric_calls.append(resource)
            metric_started.set()
            assert release_metric.wait(timeout=1)

        def install_traces(spans_file=None, *, resource, settings):
            trace_calls.append(resource)

        monkeypatch.setattr(setup_mod, "_INITIALIZED", False)
        monkeypatch.setattr(setup_mod, "_install_metric_provider", install_metrics)
        monkeypatch.setattr(setup_mod, "_install_trace_provider", install_traces)

        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(setup_mod.init_otel)
                assert metric_started.wait(timeout=1)
                second = pool.submit(setup_mod.init_otel)
                time.sleep(0.05)
                release_metric.set()
                first.result(timeout=1)
                second.result(timeout=1)

            assert len(metric_calls) == 1
            assert len(trace_calls) == 1
        finally:
            release_metric.set()
            setup_mod._INITIALIZED = False

    def test_idempotent(self, monkeypatch, tmp_path):
        """B15: calling init_otel twice does not produce dupe providers or error."""
        monkeypatch.setenv("SOULBOT_SPANS_FILE", str(tmp_path / "spans.jsonl"))
        # Reset internal flag to simulate fresh import
        from soulbot.observability import otel_setup as setup_mod

        setup_mod._INITIALIZED = False

        try:
            tracer1, meter1 = init_otel()
            tracer2, meter2 = init_otel()
            # No exception; singleton flag respected
            assert setup_mod._INITIALIZED is True
        finally:
            shutdown_otel(timeout_millis=2000)
            setup_mod._INITIALIZED = False

    def test_writes_spans_file(self, tmp_path):
        """Smoke test file export in a fresh process with an unset provider."""
        spans_file = tmp_path / "spans.jsonl"
        env = os.environ.copy()
        env["SOULBOT_SPANS_FILE"] = str(spans_file)
        script = textwrap.dedent(
            """
            from opentelemetry import trace
            from soulbot.observability.otel_setup import init_otel, shutdown_otel

            tracer, _ = init_otel()
            with tracer.start_as_current_span("test_init_span"):
                pass
            trace.get_tracer_provider().force_flush(timeout_millis=5000)
            shutdown_otel(timeout_millis=2000)
            """
        )

        result = subprocess.run(
            [sys.executable, "-c", script],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )

        assert result.returncode == 0, result.stderr
        assert "test_init_span" in spans_file.read_text(encoding="utf-8")


class TestShutdown:
    def test_shutdown_no_crash_on_repeat(self, monkeypatch, tmp_path):
        """shutdown_otel is safe to call multiple times or without init."""
        # Without init → should not crash
        shutdown_otel(timeout_millis=1000)
        # After init then double shutdown
        monkeypatch.setenv("SOULBOT_SPANS_FILE", str(tmp_path / "s.jsonl"))
        from soulbot.observability import otel_setup as setup_mod

        setup_mod._INITIALIZED = False
        init_otel()
        shutdown_otel(timeout_millis=1000)
        shutdown_otel(timeout_millis=1000)  # double shutdown
        setup_mod._INITIALIZED = False
