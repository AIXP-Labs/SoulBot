"""Tests for AgentMessageService._RateLimiter."""

import pytest

from soulbot.messaging.message_service import _RateLimiter


@pytest.fixture
def limiter():
    return _RateLimiter(max_per_second=10)


class TestAllow:
    def test_under_limit_passes(self, limiter):
        for _ in range(10):
            assert limiter.allow("alice") is True

    def test_exceeds_limit_blocks(self, limiter):
        for _ in range(10):
            limiter.allow("alice")
        assert limiter.allow("alice") is False

    def test_per_sender_independent(self, limiter):
        for _ in range(10):
            limiter.allow("alice")
        # alice maxed out, bob should still be fine
        assert limiter.allow("alice") is False
        assert limiter.allow("bob") is True

    def test_window_slides(self, limiter):
        now = [100.0]
        limiter = _RateLimiter(max_per_second=10, clock=lambda: now[0])
        # Saturate alice
        for _ in range(10):
            limiter.allow("alice")
        assert limiter.allow("alice") is False

        now[0] += 1.05
        assert limiter.allow("alice") is True

    def test_wall_clock_changes_do_not_affect_injected_monotonic_clock(self):
        now = [50.0]
        limiter = _RateLimiter(max_per_second=1, clock=lambda: now[0])

        assert limiter.allow("alice") is True
        assert limiter.allow("alice") is False
        now[0] += 1.01
        assert limiter.allow("alice") is True


class TestCustomLimit:
    def test_custom_max(self):
        lim = _RateLimiter(max_per_second=3)
        assert lim.allow("a") is True
        assert lim.allow("a") is True
        assert lim.allow("a") is True
        assert lim.allow("a") is False

    def test_zero_max_blocks_all(self):
        lim = _RateLimiter(max_per_second=0)
        assert lim.allow("a") is False

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"max_per_second": -1}, "non-negative"),
            ({"max_senders": 0}, "positive"),
        ],
    )
    def test_invalid_limits_rejected(self, kwargs, message):
        with pytest.raises(ValueError, match=message):
            _RateLimiter(**kwargs)
