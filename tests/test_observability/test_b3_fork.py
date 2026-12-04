"""Test B3 — fork-safety: child process after fork must re-init TracerProvider
and flush spans to its own _spans.jsonl.

Skipped on Windows (os.register_at_fork unavailable).
"""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap

import pytest


@pytest.mark.skipif(
    not hasattr(os, "register_at_fork"),
    reason="os.register_at_fork unavailable (Windows)",
)
def test_b3_post_fork_reinit(tmp_path, monkeypatch):
    """SDK fork hooks keep the file exporter live in the child process."""
    spans_file = tmp_path / "spans.jsonl"
    env = os.environ.copy()
    env["SOULBOT_SPANS_FILE"] = str(spans_file)
    script = textwrap.dedent(
        """
        import os
        import traceback

        from opentelemetry import trace
        from soulbot.observability.otel_setup import init_otel, shutdown_otel

        tracer, _ = init_otel()
        with tracer.start_as_current_span("parent_span"):
            pass

        pid = os.fork()
        if pid == 0:
            try:
                with trace.get_tracer("child").start_as_current_span("child_span"):
                    pass
                shutdown_otel(timeout_millis=5000)
            except BaseException:
                traceback.print_exc()
                os._exit(2)
            os._exit(0)

        _, status = os.waitpid(pid, 0)
        shutdown_otel(timeout_millis=5000)
        if not os.WIFEXITED(status) or os.WEXITSTATUS(status) != 0:
            raise SystemExit(3)
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 0, result.stderr

    content = spans_file.read_text(encoding="utf-8")
    assert "parent_span" in content, "parent span missing"
    assert "child_span" in content, "child span missing - fork reset failed"
