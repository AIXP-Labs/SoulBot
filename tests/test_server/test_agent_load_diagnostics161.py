"""Loading diagnostics must remain bounded and cannot stop another Agent."""

import logging

import pytest

from soulbot.server.agent_loader import AgentLoader, load_error_record


SENTINEL = "SYNTHETIC_PRIVATE_LOAD_DIAGNOSTIC_161"


@pytest.mark.parametrize(
    "code",
    [
        "AGENT_ERROR: " + SENTINEL,
        "AGENT_ERROR: /synthetic/private/" + SENTINEL,
        "AGENT_ERROR\n" + SENTINEL,
        "AGENT_ERROR: " + SENTINEL * 2048,
        "A" * 65,
        "agent_error",
        "AGENT_ÉRROR",
        123,
        None,
    ],
    ids=["tail", "path", "newline", "long-tail", "long-identifier", "lowercase", "unicode", "integer", "none"],
)
def test_invalid_code_does_not_reach_public_record(code):
    exc = ValueError(SENTINEL)
    exc.code = code

    record = load_error_record(exc)

    assert record == {"error": "ValueError", "code": None, "hint": None}
    assert SENTINEL not in repr(record)


@pytest.mark.parametrize("code", ["ENGINE_NAME_CLASH", "SOULRUN_HOST_BINDING_REQUIRED", "A" * 64])
def test_valid_bounded_code_is_preserved_without_exception_message(code):
    exc = ValueError(SENTINEL)
    exc.code = code

    record = load_error_record(exc)

    assert record["error"] == "ValueError"
    assert record["code"] == code
    assert SENTINEL not in repr(record)
    assert bool(record["hint"]) == (code != "A" * 64)


@pytest.mark.parametrize("getter_raises", [False, True], ids=["missing-code", "broken-code"])
def test_message_prefix_fallback_only_keeps_the_identifier(getter_raises):
    class Error(ValueError):
        @property
        def code(self):
            if getter_raises:
                raise LookupError(SENTINEL)
            return None

    record = load_error_record(Error("ENGINE_NAME_CLASH: " + SENTINEL))

    assert record["code"] == "ENGINE_NAME_CLASH"
    assert record["hint"]
    assert SENTINEL not in repr(record)


def test_broken_code_and_text_use_safe_type_summary():
    class BrokenMetadataError(ValueError):
        @property
        def code(self):
            raise LookupError(SENTINEL)

        def __str__(self):
            raise RuntimeError(SENTINEL)

    assert load_error_record(BrokenMetadataError()) == {
        "error": "BrokenMetadataError", "code": None, "hint": None,
    }


@pytest.mark.parametrize("formatter_raises", [False, True], ids=["free-text", "broken-formatter"])
def test_loading_diagnostic_does_not_call_extension_formatter(formatter_raises):
    calls = []

    class ExtensionError(ValueError):
        code = "ENGINE_NAME_CLASH"

        def format_diagnostic(self, **kwargs):
            calls.append(kwargs)
            if formatter_raises:
                raise RuntimeError(SENTINEL)
            return SENTINEL

    record = load_error_record(ExtensionError(SENTINEL))

    assert calls == []
    assert record["error"] == "ExtensionError"
    assert record["code"] == "ENGINE_NAME_CLASH"
    assert SENTINEL not in repr(record)


@pytest.mark.parametrize("body", [
    "class BrokenMetadataError(ValueError):\n"
    "    @property\n"
    "    def code(self):\n"
    "        raise LookupError('" + SENTINEL + "')\n"
    "    def __str__(self):\n"
    "        raise RuntimeError('" + SENTINEL + "')\n"
    "raise BrokenMetadataError()\n",
    "class BrokenMetadataError(ValueError):\n"
    "    code = 'AGENT_ERROR: " + SENTINEL + "'\n"
    "raise BrokenMetadataError('synthetic non-code message')\n",
    "class BrokenMetadataError(ValueError):\n"
    "    code = 'ENGINE_NAME_CLASH'\n"
    "    def format_diagnostic(self, **kwargs):\n"
    "        return '" + SENTINEL + "'\n"
    "raise BrokenMetadataError('synthetic non-code message')\n",
], ids=["broken-getter-and-text", "noncanonical-code", "extension-formatter"])
def test_real_batch_loader_continues_and_warning_uses_safe_record(tmp_path, caplog, body):
    bad = tmp_path / "BadDiagnostic161"
    good = tmp_path / "HealthyDiagnostic161"
    bad.mkdir()
    good.mkdir()
    (bad / "agent.py").write_text(body, encoding="utf-8")
    (good / "agent.py").write_text(
        "from soulbot.agents import BaseAgent\n"
        "class HealthyAgent(BaseAgent):\n"
        "    async def _run_async_impl(self, ctx):\n"
        "        if False: yield None\n"
        "root_agent = HealthyAgent(name='HealthyDiagnostic161')\n",
        encoding="utf-8",
    )
    loader = AgentLoader(tmp_path)

    with caplog.at_level(logging.WARNING, logger="soulbot.server.agent_loader"):
        loaded = loader.load_agents(["BadDiagnostic161", "HealthyDiagnostic161"])

    assert set(loaded) == {"HealthyDiagnostic161"}
    assert loader.load_errors["BadDiagnostic161"]["error"] == "BrokenMetadataError"
    assert SENTINEL not in repr(loader.load_errors)
    assert SENTINEL not in caplog.text
    assert "Skipping agent 'BadDiagnostic161'" in caplog.text
