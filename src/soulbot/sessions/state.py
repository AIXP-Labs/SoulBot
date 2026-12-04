"""State — delta-aware dictionary for session state management.

Writes are automatically tracked in an internal ``_delta`` dict so they can
be flushed into ``EventActions.state_delta`` at commit time.
"""

from __future__ import annotations

from collections.abc import Iterator
from copy import deepcopy
import math


class State:
    """Session state with automatic change tracking.

    Prefixes label the intended scope of a key:

    * ``app:`` and ``user:`` are reserved labels.  Bundled session services
      currently persist them inside the owning session; they do not provide
      cross-session shared storage.
    * ``temp:`` remains available on the live ``Session`` object but is never
      written to durable state or persisted event deltas.
    * *(none)* is durable state scoped to the current session.
    """

    APP_PREFIX = "app:"
    USER_PREFIX = "user:"
    TEMP_PREFIX = "temp:"

    def __init__(self, initial: dict[str, object] | None = None):
        self._value: dict[str, object] = deepcopy(initial) if initial else {}
        self._delta: dict[str, object] = {}
        # A detached committed snapshot lets commit_delta() detect in-place
        # mutations such as state["profile"]["tags"].append(...).
        self._committed: dict[str, object] = deepcopy(self._value)

    # -- dict-like interface ------------------------------------------------

    def __getitem__(self, key: str) -> object:
        return self._value[key]

    def __setitem__(self, key: str, value: object) -> None:
        self._value[key] = value
        self._delta[key] = value

    def __delitem__(self, key: str) -> None:
        del self._value[key]
        self._delta[key] = None  # signal deletion

    def __contains__(self, key: str) -> bool:
        return key in self._value

    def __iter__(self) -> Iterator[str]:
        return iter(self._value)

    def __len__(self) -> int:
        return len(self._value)

    def get(self, key: str, default: object = None) -> object:
        return self._value.get(key, default)

    def keys(self):
        return self._value.keys()

    def values(self):
        return self._value.values()

    def items(self):
        return self._value.items()

    def to_dict(self) -> dict[str, object]:
        """Return a plain dict snapshot (for serialization)."""
        return deepcopy(self._value)

    # -- delta management ---------------------------------------------------

    @property
    def has_delta(self) -> bool:
        return bool(
            self._delta
            or self._diff_values(self._committed, self._value)
        )

    def commit_delta(self) -> dict[str, object]:
        """Return a detached delta and advance the committed snapshot."""
        detached = self._peek_delta()
        self._delta.clear()
        self._committed = deepcopy(self._value)
        return detached

    def _peek_delta(self) -> dict[str, object]:
        """Return a detached pending delta without advancing its owner."""
        delta = self._diff_values(self._committed, self._value)
        # Explicit top-level writes retain their existing semantics, including
        # idempotent assignments that intentionally emit a delta.
        delta.update(self._delta)
        return deepcopy(delta)

    def apply_delta(self, delta: dict[str, object]) -> None:
        """Apply an external delta (e.g. from an Event) to the state.

        Keys with value ``None`` are deleted.  Keys prefixed with
        ``temp:`` are stored but will **not** be persisted by the session
        service.
        """
        for key, value in delta.items():
            if value is None:
                self._value.pop(key, None)
                self._committed.pop(key, None)
            else:
                detached = deepcopy(value)
                self._value[key] = detached
                self._committed[key] = deepcopy(detached)
            # External Event actions are already committed and take precedence
            # over an earlier local write to the same key.
            self._delta.pop(key, None)

    def _checkpoint(
        self,
    ) -> tuple[
        dict[str, object],
        dict[str, object],
        dict[str, object],
    ]:
        """Capture values, pending deltas, and the committed baseline."""
        return (
            deepcopy(self._value),
            deepcopy(self._delta),
            deepcopy(self._committed),
        )

    def _restore_checkpoint(
        self,
        checkpoint: tuple[
            dict[str, object],
            dict[str, object],
            dict[str, object],
        ],
    ) -> None:
        """Restore one internal checkpoint without creating a new delta."""
        values, delta, committed = checkpoint
        self._value = deepcopy(values)
        self._delta = deepcopy(delta)
        self._committed = deepcopy(committed)

    def _replace_committed_values(self, values: dict[str, object]) -> None:
        """Replace live values after an external durable commit."""
        self._value = deepcopy(values)
        self._delta.clear()
        self._committed = deepcopy(self._value)

    @classmethod
    def _diff_values(
        cls,
        previous: dict[str, object],
        current: dict[str, object],
    ) -> dict[str, object]:
        """Return changed values plus ``None`` deletion markers."""
        delta = {
            key: value
            for key, value in current.items()
            if key not in previous
            or not cls._values_equal(previous[key], value)
        }
        delta.update({key: None for key in previous.keys() - current.keys()})
        return delta

    @staticmethod
    def _values_equal(left: object, right: object) -> bool:
        """Compare JSON-like values robustly, including unchanged NaN."""
        if left is right:
            return True
        if (
            isinstance(left, float)
            and isinstance(right, float)
            and math.isnan(left)
            and math.isnan(right)
        ):
            return True
        try:
            result = left == right
            return result if isinstance(result, bool) else bool(result)
        except (TypeError, ValueError):
            return False

    def __repr__(self) -> str:
        return f"State({self._value!r})"
