"""Regression tests for the observability extra remaining truly optional."""

from __future__ import annotations

import subprocess
import sys
import textwrap


def test_core_api_imports_when_opentelemetry_is_unavailable():
    # The API has a core security floor, while SoulBot keeps telemetry imports
    # lazy and provides the SDK and exporters through the ``observability`` extra.
    # FastAPI 0.139.2 does not import OpenTelemetry. Newer FastAPI releases may
    # import it during initialization, so preload FastAPI in that case and clear
    # its OpenTelemetry modules before checking SoulBot's own import path.
    script = textwrap.dedent(
        """
        import importlib.abc
        import importlib.metadata
        import sys

        def is_opentelemetry(name):
            return name == "opentelemetry" or name.startswith("opentelemetry.")

        def required_without_extra(requirement):
            name, _, marker = requirement.partition(";")
            return name.strip().lower().startswith("opentelemetry") and "extra" not in marker

        if any(required_without_extra(r) for r in importlib.metadata.requires("fastapi") or []):
            import fastapi  # fastapi's own required opentelemetry-api loads here
            for name in [name for name in sys.modules if is_opentelemetry(name)]:
                del sys.modules[name]

        class BlockOpenTelemetry(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if is_opentelemetry(fullname):
                    raise ModuleNotFoundError("OpenTelemetry blocked by regression test")
                return None

        sys.meta_path.insert(0, BlockOpenTelemetry())

        from soulbot.observability.span_reader import read_spans_jsonl
        from soulbot.server.api_server import create_app

        assert callable(read_spans_jsonl)
        assert callable(create_app)
        assert not [name for name in sys.modules if is_opentelemetry(name)]
        """
    )

    result = subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
