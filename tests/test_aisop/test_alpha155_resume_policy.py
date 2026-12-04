"""Policy wiring authored for the a155 revision; execution is deferred."""
from types import SimpleNamespace
import pytest
from soulbot import engine_hooks


@pytest.mark.parametrize('value', [None, {}, {'enabled':'true'}, {'enabled':1}])
def test_malformed_engine_policy_cannot_enable_resume(value):
    engine = SimpleNamespace(resume_interrupted_policy=lambda:value)
    assert engine_hooks._resume_interrupted_mode(engine) is False


def test_policy_error_does_not_call_legacy_true_reader():
    def broken():
        raise RuntimeError('policy unavailable')
    engine = SimpleNamespace(resume_interrupted_policy=broken, resume_interrupted_enabled=lambda:True)
    assert engine_hooks._resume_interrupted_mode(engine) is False


@pytest.mark.parametrize('enabled', [True, False])
def test_host_consumes_engine_bool_without_reinterpreting(enabled):
    calls = []
    def read():
        calls.append(1)
        return dict(enabled=enabled, source='explicit_env')
    engine = SimpleNamespace(resume_interrupted_policy=read)
    assert engine_hooks._resume_interrupted_mode(engine) is enabled
    assert calls == [1]
