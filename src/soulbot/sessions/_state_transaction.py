"""Internal state snapshot and event-delta transaction support."""

from __future__ import annotations

import copy

from .state import State


class _StateTransaction:
    """Track one isolated State and commit changes onto ordered events."""

    def __init__(self, state: State) -> None:
        self._state = state
        self._committed = self._snapshot()

    @property
    def has_changes(self) -> bool:
        return bool(self._delta(self._committed, self._snapshot()))

    def commit(self, explicit_delta: dict[str, object]) -> dict[str, object]:
        """Merge local writes and explicit actions, then advance the snapshot."""
        current = self._snapshot()
        merged_delta = self._delta(self._committed, current)

        # Explicit Event actions retain SessionService precedence over direct
        # State writes and must be visible to subsequent local steps.
        detached_explicit = copy.deepcopy(explicit_delta)
        if detached_explicit:
            self._state.apply_delta(copy.deepcopy(detached_explicit))
            merged_delta.update(detached_explicit)

        self._state.commit_delta()
        self._committed = self._snapshot()
        return merged_delta

    def _snapshot(self) -> dict[str, object]:
        return self._state.to_dict()

    @classmethod
    def _delta(
        cls,
        previous: dict[str, object],
        current: dict[str, object],
    ) -> dict[str, object]:
        return State._diff_values(previous, current)
