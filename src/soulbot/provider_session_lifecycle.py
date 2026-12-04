"""Confirmed provider-binding retirement inside the Host Session lifecycle fence."""
from __future__ import annotations

import asyncio
import inspect


class ProviderSessionRetirementError(RuntimeError):
    """The deleted generation's mapping absence could not be confirmed."""

    code = "PROVIDER_SESSION_RETIREMENT_PENDING"


async def _drain(awaitable):
    try:
        task = asyncio.ensure_future(awaitable)
    except BaseException:
        if inspect.iscoroutine(awaitable):
            awaitable.close()
        raise
    cancelled = False
    while True:
        try:
            return await asyncio.shield(task), cancelled
        except asyncio.CancelledError:
            if task.cancelled():
                raise ProviderSessionRetirementError("Provider Store operation was cancelled") from None
            cancelled = True


async def retire_bindings(store, *, owners: set[str], providers: tuple[str, ...]) -> None:
    """Use only the injected Store's public clear/get API, with exact keys."""
    cancelled = False
    for owner in sorted(owners):
        for provider in providers:
            try:
                _, interrupted = await _drain(store.clear(owner, provider))
                cancelled |= interrupted
            except Exception:  # noqa: BLE001 - confirm a possibly committed clear via the public read
                pass
            try:
                remaining, interrupted = await _drain(store.get_session_id(owner, provider))
                cancelled |= interrupted
            except Exception as exc:
                raise ProviderSessionRetirementError("Provider binding absence is unknown") from exc
            if remaining is not None:
                raise ProviderSessionRetirementError("Provider binding is still present")
    if cancelled:
        raise asyncio.CancelledError
