"""Opt-in, whole-tool Host authorization independent of ACP permissions."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
import inspect
from types import MappingProxyType
from typing import Any


class HostToolAuthorizationDenied(PermissionError):
    """A Host function was denied before callbacks or execution."""

    def __init__(self) -> None:
        super().__init__("Host tool authorization denied")


def authorize_host_tools(
    decisions: Mapping[str, bool],
    *,
    before_tool_callback: Callable[..., Any] | None = None,
) -> Callable[[Any, str, dict[str, Any]], Awaitable[Any]]:
    """Compose a strict static policy with an existing before-tool callback.

    Install the returned callback on one Agent explicitly. Only an exact tool
    name mapped to True proceeds; False and missing names raise a sanitized
    denial. The copied policy never reads model arguments or Session state.
    Without this helper, an Agent retains its existing behavior.

    An allow delegates to the existing callback without changing its result,
    exception, cache, or argument-mutation semantics. This is a whole-tool
    capability, not parameter-level, single-use, or human business consent.
    """
    message = "Host tool decisions must map non-empty string names to bool values"
    if not isinstance(decisions, Mapping):
        raise TypeError(message)
    try:
        snapshot = dict(decisions)
    except Exception:
        raise TypeError(message) from None
    if any(
        type(name) is not str or not name.strip() or type(allowed) is not bool
        for name, allowed in snapshot.items()
    ):
        raise TypeError(message)
    if before_tool_callback is not None and not callable(before_tool_callback):
        raise TypeError("before_tool_callback must be callable or None")
    policy = MappingProxyType(snapshot)

    async def authorized(context: Any, name: str, args: dict[str, Any]) -> Any:
        if policy.get(name) is not True:
            raise HostToolAuthorizationDenied()
        if not before_tool_callback:
            return None
        result = before_tool_callback(context, name, args)
        return await result if inspect.isawaitable(result) else result

    return authorized


__all__ = ["HostToolAuthorizationDenied", "authorize_host_tools"]
