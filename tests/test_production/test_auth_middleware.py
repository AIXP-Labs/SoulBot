"""Tests for API key authentication and server-key configuration."""

import pytest

from soulbot.server.middleware import check_api_key, validate_api_key_config


class TestCheckApiKey:
    def test_valid_key(self):
        assert check_api_key("my-secret", expected_key="my-secret") is True

    def test_invalid_key(self):
        assert check_api_key("wrong-key", expected_key="my-secret") is False

    def test_empty_provided(self):
        assert check_api_key("", expected_key="my-secret") is False

    def test_auth_disabled_no_key_set(self):
        assert check_api_key("anything", expected_key=None) is True

    def test_auth_disabled_empty_string(self):
        assert check_api_key("anything", expected_key="") is True

    def test_auth_disabled_no_provided_key(self):
        assert check_api_key("", expected_key=None) is True

    def test_exact_match_required(self):
        assert check_api_key("MY-SECRET", expected_key="my-secret") is False

    def test_whitespace_not_trimmed(self):
        assert check_api_key(" key ", expected_key="key") is False


class TestValidateApiKeyConfig:
    def test_accepts_empty_or_long_random_key(self):
        assert validate_api_key_config("") == ""
        key = "a" * 32
        assert validate_api_key_config(key) == key

    @pytest.mark.parametrize("key", ["short", "x" * 31, "x" * 31 + " ", "x" * 16 + "\n" + "y" * 16])
    def test_rejects_weak_or_whitespace_key(self, key):
        with pytest.raises(ValueError, match="SOULBOT_API_KEY"):
            validate_api_key_config(key)

    def test_rejects_unreasonably_large_key(self):
        with pytest.raises(ValueError, match="at most"):
            validate_api_key_config("x" * 4097)
