"""Preserve public Runner failures at non-interactive delivery boundaries.

Runner owns recovery. Successfully recovered errors are internal audit events,
not failures for these consumers. A public typed error cannot be erased merely
by an earlier child final or by parsing a later model's explanation.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import re
from typing import Any

_PUBLIC_CODE = re.compile(r'^[A-Z][A-Z0-9_]{0,95}$')


@dataclass(frozen=True, slots=True)
class RunnerFailure:
    code: str
    request_may_have_started: bool | None = None

    @property
    def summary(self) -> str:
        # Never forward error_message, provider text, task text or arbitrary details.
        suffix = '; request_may_have_started=true' if self.request_may_have_started is True else ''
        return self.code + suffix


class RunnerOutcomeError(RuntimeError):
    """The Runner ended with an outward typed error/unknown, not a business verdict."""

    def __init__(self, failure: RunnerFailure):
        self.failure = failure
        self.summary = failure.summary
        super().__init__(self.summary)


class RunnerOutcomeCollector:
    """Constant-space failure facts; consume the entire stream before raising."""

    def __init__(self) -> None:
        self.failure: RunnerFailure | None = None

    def observe(self, event: Any) -> None:
        if (getattr(event, 'internal', False) or getattr(event, 'synthetic', False)
                or getattr(event, 'partial', False) or getattr(event, 'host_publication', None) is not None):
            return
        code = getattr(event, 'error_code', None)
        if not code:
            return
        safe_code = code if isinstance(code, str) and _PUBLIC_CODE.fullmatch(code) else 'RUNNER_TYPED_ERROR'
        details = getattr(event, 'error_details', None)
        started = details.get('request_may_have_started') if isinstance(details, Mapping) else None
        started = started if type(started) is bool else None
        failure = RunnerFailure(safe_code, started)
        if self.failure is None or started is True and self.failure.request_may_have_started is not True:
            self.failure = failure

    def raise_for_error(self) -> None:
        if self.failure is not None:
            raise RunnerOutcomeError(self.failure)
