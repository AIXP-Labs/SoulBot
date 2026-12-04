"""Development API coverage; no change to production styling or rendering."""

import re
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("path", [
    "/health", "/version", "/list-apps", "/cli-info", "/apps/a", "/run_sse", "/runs",
    "/schedule", "/aiap-store", "/observability", "/templates", "/agents/a", "/aisop-library",
    "/aisp-library", "/aisp-store", "/users/u/sessions/s/stream",
])
def test_current_api_roots_are_proxied_to_the_local_backend(path):
    text = (ROOT / "frontend/vite.config.ts").read_text(encoding="utf-8")
    proxies = dict(re.findall(r"'(/[^']+)': '(http://[^']+)'", text))
    assert any(path.startswith(prefix) and target == "http://127.0.0.1:2026" for prefix, target in proxies.items())
