"""Read-only observability routes and their bounded span snapshot cache."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query


def _parse_ts_ns(timestamp: object) -> float | None:
    """Convert supported span timestamps to finite nanoseconds."""
    if timestamp is None or isinstance(timestamp, bool):
        return None
    if isinstance(timestamp, (int, float)):
        try:
            value = float(timestamp)
        except (OverflowError, TypeError, ValueError):
            return None
        return value if math.isfinite(value) else None
    if isinstance(timestamp, str):
        try:
            parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            return parsed.timestamp() * 1e9
        except (OSError, OverflowError, ValueError):
            return None
    return None


def _aggregate_traces(spans: list[dict]) -> list[dict]:
    """Group sanitized spans by trace id and compute public summaries."""
    groups: dict[str, list[dict]] = {}
    for span in spans:
        trace_id = (span.get("context") or {}).get("trace_id") or "unknown"
        groups.setdefault(trace_id, []).append(span)

    traces: list[dict] = []
    for trace_id, group in groups.items():
        roots = [span for span in group if not span.get("parent_id")]
        root = roots[0] if roots else min(
            group,
            key=lambda item: _parse_ts_ns(item.get("start_time")) or 0,
        )

        starts_ns: list[float] = []
        ends_ns: list[float] = []
        for span in group:
            start = _parse_ts_ns(span.get("start_time"))
            end = _parse_ts_ns(span.get("end_time"))
            if start is not None and end is not None and end >= start:
                starts_ns.append(start)
                ends_ns.append(end)

        duration_ns = (
            max(ends_ns) - min(starts_ns)
            if starts_ns and ends_ns
            else 0.0
        )
        if not math.isfinite(duration_ns):
            duration_ns = 0.0

        agents = sorted({
            (span.get("attributes") or {}).get("gen_ai.agent.name", "")
            for span in group
            if isinstance(
                (span.get("attributes") or {}).get("gen_ai.agent.name"),
                str,
            )
            and (span.get("attributes") or {}).get("gen_ai.agent.name")
        })
        models = sorted({
            (span.get("attributes") or {}).get("gen_ai.request.model", "")
            for span in group
            if isinstance(
                (span.get("attributes") or {}).get("gen_ai.request.model"),
                str,
            )
            and (span.get("attributes") or {}).get("gen_ai.request.model")
        })
        has_error = any(
            (span.get("status") or {}).get("status_code") == "ERROR"
            for span in group
        )
        traces.append({
            "trace_id": trace_id,
            "root_name": root.get("name", "?"),
            "start_time": root.get("start_time"),
            "duration_ms": duration_ns / 1e6,
            "span_count": len(group),
            "has_error": has_error,
            "agents": agents,
            "models": models,
        })

    traces.sort(
        key=lambda trace: _parse_ts_ns(trace.get("start_time")) or 0,
        reverse=True,
    )
    return traces


def create_observability_router(
    *,
    agents_dir: Path | None,
    spans_file: Path | None,
    run_manager: Any,
    run_blocking_to_completion: Callable[..., Awaitable[Any]],
    read_spans: Callable[..., Any],
    sanitize_span: Callable[[dict], dict],
    summarize_exception: Callable[[BaseException], str],
    max_read_bytes: int,
    max_spans: int,
) -> APIRouter:
    """Build an isolated router with an app-local, cancellation-safe cache."""
    router = APIRouter()
    cache_lock = asyncio.Lock()
    cache: dict[str, object] = {}

    def public_spans_file(spans_file: Path) -> str:
        if agents_dir is not None:
            try:
                return spans_file.resolve().relative_to(
                    agents_dir.resolve()
                ).as_posix()
            except (OSError, ValueError):
                pass
        return spans_file.name

    async def load_public_spans(spans_file: Path) -> tuple[list[dict], dict]:
        async with cache_lock:
            file_stat = await run_blocking_to_completion(
                spans_file.stat,
                operation_name="Observability span file stat",
            )
            cache_key = (
                str(spans_file.resolve()),
                file_stat.st_mtime_ns,
                file_stat.st_size,
            )
            if cache.get("key") == cache_key:
                return (
                    cache["spans"],  # type: ignore[return-value]
                    cache["metadata"],  # type: ignore[return-value]
                )

            result = await run_blocking_to_completion(
                read_spans,
                spans_file,
                operation_name="Observability span file read",
                max_bytes=max_read_bytes,
                max_spans=max_spans,
            )
            spans = [sanitize_span(span) for span in result.spans]
            metadata = {
                "size_bytes": file_stat.st_size,
                "truncated": result.truncated,
                "skipped_lines": result.skipped_lines,
            }
            cache.clear()
            cache.update({
                "key": cache_key,
                "spans": spans,
                "metadata": metadata,
            })
            return spans, metadata

    @router.get("/observability/health")
    async def observability_health():
        if spans_file is None:
            return {
                "spans_file": None,
                "exists": False,
                "reason": "no agents_dir and no SOULBOT_SPANS_FILE env",
            }
        if not spans_file.exists():
            return {
                "spans_file": public_spans_file(spans_file),
                "exists": False,
                "reason": "file not yet created — start chatting to generate spans",
            }
        try:
            spans, metadata = await load_public_spans(spans_file)
            trace_ids = {(span.get("context") or {}).get("trace_id") for span in spans}
            trace_count = len(trace_ids - {None})
        except Exception as exc:
            return {
                "spans_file": public_spans_file(spans_file),
                "exists": True,
                "trace_count": 0,
                "parse_error": summarize_exception(exc),
            }
        return {
            "spans_file": public_spans_file(spans_file),
            "exists": True,
            **metadata,
            "span_count": len(spans),
            "trace_count": trace_count,
        }

    @router.get("/observability/traces")
    async def observability_traces(
        limit: int = Query(default=100, ge=1, le=1000),
        status: str = Query(default="", pattern="^(?:OK|ERROR)?$"),
    ):
        """List trace summaries, newest first."""
        if spans_file is None or not spans_file.exists():
            return []
        try:
            spans, _ = await load_public_spans(spans_file)
        except FileNotFoundError:
            return []
        traces = _aggregate_traces(spans)
        if status == "ERROR":
            traces = [trace for trace in traces if trace["has_error"]]
        elif status == "OK":
            traces = [trace for trace in traces if not trace["has_error"]]
        return traces[:limit]

    @router.get("/observability/acp-pools")
    async def observability_acp_pools():
        """Return pool diagnostics without sessions, environment, or credentials."""
        from ...models.acp_llm import ACPLlm

        return ACPLlm.get_pool_diagnostics()

    @router.get("/observability/session-runs")
    async def observability_session_runs():
        """Return aggregate Run Journal health without identities or payloads."""
        return await run_manager.get_stats()

    @router.get("/observability/spans/{trace_id}")
    async def observability_spans_by_trace(trace_id: str):
        """Return all spans of one trace, sorted by start time."""
        if not 1 <= len(trace_id) <= 64 or any(
            not (char.isascii() and (char.isalnum() or char in "._-"))
            for char in trace_id
        ):
            raise HTTPException(400, "Invalid trace id")
        if spans_file is None or not spans_file.exists():
            raise HTTPException(404, "spans file not available")
        try:
            all_spans, _ = await load_public_spans(spans_file)
        except FileNotFoundError:
            raise HTTPException(404, "spans file not available") from None
        matched = [
            span
            for span in all_spans
            if (span.get("context") or {}).get("trace_id") == trace_id
        ]
        if not matched:
            raise HTTPException(404, f"trace_id '{trace_id}' not found")
        matched.sort(key=lambda span: _parse_ts_ns(span.get("start_time")) or 0)
        return matched

    return router


__all__ = ["create_observability_router"]
