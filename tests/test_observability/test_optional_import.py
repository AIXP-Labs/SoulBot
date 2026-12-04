"""Regression tests for the observability extra remaining truly optional."""

from __future__ import annotations

import subprocess
import sys
import textwrap


def test_core_api_imports_when_opentelemetry_is_unavailable():
    # OpenTelemetry is only in SoulBot's ``observability`` extra, so SoulBot's own
    # import path must not need it. fastapi 0.139.2 (uv.lock, production) does not
    # import OpenTelemetry: there every ``opentelemetry`` module is blocked for the
    # whole import chain. Newer fastapi releases (0.162.0 is one) list
    # ``opentelemetry-api`` as a required dependency and import it from
    # ``import fastapi`` itself. That is fastapi's requirement, not SoulBot's: when
    # the installed fastapi declares it, fastapi is imported first, the OpenTelemetry
    # modules it loaded are dropped from ``sys.modules`` and only then is the block
    # installed, so SoulBot's own imports still find no OpenTelemetry at all.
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
