"""Deterministic token-estimator contract for bounded prompt projection."""

from __future__ import annotations

import json
import math
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class TokenEstimator(Protocol):
    """Provider/model-aware estimator used for prompt budgeting, not billing."""

    def estimate_text(self, text: str, *, model: str) -> int:
        """Estimate tokens for plain text."""

    def estimate_json(self, value: Any, *, model: str) -> int:
        """Estimate tokens for a JSON-compatible value."""


class ConservativeTokenEstimator:
    """Portable fallback that deliberately rounds input size upward."""

    @staticmethod
    def _estimate_serialized(serialized: str) -> int:
        if not serialized:
            return 0
        ascii_count = sum(ord(char) < 128 for char in serialized)
        non_ascii_count = len(serialized) - ascii_count
        return max(1, math.ceil(ascii_count / 3) + non_ascii_count)

    def estimate_text(self, text: str, *, model: str) -> int:
        del model
        return self._estimate_serialized(text)

    def estimate_json(self, value: Any, *, model: str) -> int:
        del model
        serialized = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=lambda _value: "<opaque>",
        )
        return self._estimate_serialized(serialized)


__all__ = ["ConservativeTokenEstimator", "TokenEstimator"]
