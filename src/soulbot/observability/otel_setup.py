"""Initialize OTel SDK with a private JSONL exporter and bounded runtime settings.

Provides init_otel() + shutdown_otel() to be called from FastAPI lifespan.

Production-grade changes (cumulative since v1.0):
- B1: FileSpanExporter forces indent=None (JSONL integrity)
- B5: MeterProvider + 6 bounded histograms (metrics.py singleton)
- B8: Traces and metrics share one privacy-minimized Resource identity
- B9: PII redaction inlined in FileSpanExporter
       (OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT env controls)
- B15: Thread-safe idempotent init (_INITIALIZED flag + process lock)

Environment variables consumed:
    OTEL_SERVICE_NAME                                 default "soulbot"
    SOULBOT_VERSION                                    default "dev"
    DEPLOY_ENV                                         default "dev"
    OTEL_SERVICE_INSTANCE_ID                           random process id by default
    SOULBOT_SPANS_FILE                                 default local path
    SOULBOT_SAMPLE_RATE                                default 1.0 (head sampler)
    SOULBOT_METRIC_CONSOLE                             "1" enables stderr metric
    OTEL_EXPORTER_OTLP_ENDPOINT                        if set, OTLP export enabled
    OTEL_EXPORTER_OTLP_PROTOCOL                        "http/protobuf" | "grpc"
    OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT default false (redact)
    OTEL_BSP_MAX_QUEUE_SIZE                            default 16384
    OTEL_BSP_SCHEDULE_DELAY                            default 2000 ms
    OTEL_BSP_MAX_EXPORT_BATCH_SIZE                     default 2048
    OTEL_BSP_EXPORT_TIMEOUT                            default 30000 ms
    SOULBOT_OTEL_RETENTION_ENABLED                     default false
    SOULBOT_OTEL_COMPRESS_AFTER_DAYS                   default 7 when enabled
    SOULBOT_OTEL_RETENTION_DAYS                        default 30 when enabled
    SOULBOT_OTEL_RETENTION_MAX_BYTES                   default 1 GiB when enabled
"""
from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from opentelemetry import metrics, trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import (
    ConsoleMetricExporter,
    PeriodicExportingMetricReader,
)
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
from opentelemetry.sdk.resources import (
    Resource,
)
from opentelemetry.sdk.trace import Event, ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

from ..privacy import public_exception_summary
from . import semconv as sc
from .otel_sampler import AlwaysKeepCriticalSampler
from .retention import load_retention_policy, run_retention_once_per_day

logger = logging.getLogger(__name__)

_INITIALIZED = False
_INIT_LOCK = threading.Lock()

_MAX_BSP_QUEUE_SIZE = 100_000
_MAX_BSP_SCHEDULE_DELAY_MILLIS = 3_600_000
_MAX_BSP_EXPORT_BATCH_SIZE = 10_000
_MAX_BSP_EXPORT_TIMEOUT_MILLIS = 600_000

# PII-sensitive attributes (filtered from exported spans by default).
_CAPTURE_CONTENT_ENV = "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"
_SENSITIVE_ATTRS = (
    "gen_ai.input.messages",
    "gen_ai.output.messages",
    "gen_ai.prompt",      # deprecated but safety net
    "gen_ai.completion",  # deprecated but safety net
)
_SENSITIVE_EVENT_ATTRS = frozenset({
    "exception.message",
    "exception.stacktrace",
    "exception.escaped",
})
_SENSITIVE_RESOURCE_ATTRS = frozenset({
    'host.name', 'process.command_args', 'process.executable.path',
    'process.owner', 'user.id', 'user.name',
})


def _safe_export_attributes(attributes, *, capture_content: bool, resource: bool = False) -> dict:
    denied = _SENSITIVE_EVENT_ATTRS | (_SENSITIVE_RESOURCE_ATTRS if resource else frozenset())
    if not capture_content:
        denied = denied | frozenset(_SENSITIVE_ATTRS)
    return {key: value for key, value in (attributes or {}).items() if key not in denied}


def _redact_export_payload(obj: dict, *, capture_content: bool) -> dict:
    """Remove durable free-form exception/content fields from a serialized span."""
    attrs = obj.get("attributes")
    if isinstance(attrs, dict):
        obj['attributes'] = _safe_export_attributes(attrs, capture_content=capture_content)

    status = obj.get("status")
    if isinstance(status, dict):
        # Status descriptions may be populated from arbitrary provider exceptions.
        status["description"] = ""

    for collection in ('events', 'links'):
        events = obj.get(collection)
        if not isinstance(events, list):
            continue
        for event in events:
            if not isinstance(event, dict):
                continue
            event_attrs = event.get("attributes")
            if not isinstance(event_attrs, dict):
                continue
            event['attributes'] = _safe_export_attributes(event_attrs, capture_content=capture_content)

    resource = obj.get("resource")
    if isinstance(resource, dict):
        resource_attrs = resource.get("attributes")
        if isinstance(resource_attrs, dict):
            resource['attributes'] = _safe_export_attributes(
                resource_attrs, capture_content=capture_content, resource=True,
            )
    return obj


class _ExportEvent(Event):
    def __init__(self, source: Event, attributes: dict) -> None:
        super().__init__(source.name, attributes, timestamp=source.timestamp, limit=None)
        self._export_dropped_attributes = source.dropped_attributes

    @property
    def dropped_attributes(self) -> int:
        return self._export_dropped_attributes


class _ExportLink(trace.Link):
    def __init__(self, source: trace.Link, attributes: dict) -> None:
        super().__init__(source.context, attributes)
        self._export_dropped_attributes = source.dropped_attributes

    @property
    def dropped_attributes(self) -> int:
        return self._export_dropped_attributes


class _ExportSpan(ReadableSpan):
    def __init__(self, source: ReadableSpan, **kwargs) -> None:
        super().__init__(**kwargs)
        self._export_dropped = (source.dropped_attributes, source.dropped_events, source.dropped_links)

    @property
    def dropped_attributes(self) -> int:
        return self._export_dropped[0]

    @property
    def dropped_events(self) -> int:
        return self._export_dropped[1]

    @property
    def dropped_links(self) -> int:
        return self._export_dropped[2]


def _safe_export_span(span: ReadableSpan, *, capture_content: bool) -> ReadableSpan:
    """Project a detached SDK-readable span; never mutate shared ended spans."""
    events = tuple(_ExportEvent(
        event, _safe_export_attributes(event.attributes, capture_content=capture_content),
    ) for event in span.events)
    links = tuple(_ExportLink(
        link, _safe_export_attributes(link.attributes, capture_content=capture_content),
    ) for link in span.links)
    return _ExportSpan(
        span,
        name=span.name, context=span.context, parent=span.parent, kind=span.kind,
        resource=Resource(_safe_export_attributes(
            span.resource.attributes, capture_content=capture_content, resource=True,
        ), schema_url=span.resource.schema_url),
        attributes=_safe_export_attributes(span.attributes, capture_content=capture_content),
        events=events, links=links,
        status=trace.Status(span.status.status_code),
        start_time=span.start_time, end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class PrivacySpanExporter(SpanExporter):
    """Apply the file sink's privacy policy before an optional OTLP exporter."""

    def __init__(self, exporter: SpanExporter) -> None:
        self.exporter = exporter
        self._capture_content = os.environ.get(_CAPTURE_CONTENT_ENV, 'false').lower() in ('true', '1', 'yes')

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        try:
            safe = tuple(_safe_export_span(span, capture_content=self._capture_content) for span in spans)
        except Exception as exc:
            logger.warning('OTLP privacy projection failed: %s', public_exception_summary(exc))
            return SpanExportResult.FAILURE
        return self.exporter.export(safe)

    def shutdown(self) -> None:
        self.exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return self.exporter.force_flush(timeout_millis=timeout_millis)


class FileSpanExporter(SpanExporter):
    """Append spans as JSONL with B1 (indent=None) + B9 (PII redaction).

    v2.3 behaviour:
    - Each span serialized to a single line (`to_json(indent=None)`) so
      downstream `jq -c`, line-based tail, and LLM-viewer all work.
    - If OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT env is not "true",
      strips gen_ai.{input,output}.messages and the deprecated
      gen_ai.prompt/completion attributes from the JSON before writing.
    - Concurrent calls on one exporter instance serialize complete batches so
      SimpleSpanProcessor users cannot interleave JSONL writes.

    Both file and optional OTLP sinks apply the same export privacy policy.
    OTLP receives detached ReadableSpan projections; shared spans are unchanged.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.Lock()
        self._capture_content = os.environ.get(
            _CAPTURE_CONTENT_ENV, "false"
        ).lower() in ("true", "1", "yes")
        self._retention_policy = load_retention_policy()
        self._retention_checked_day: str | None = None

    def _apply_retention_if_due(self) -> None:
        if not self._retention_policy.enabled:
            return
        today = time.strftime("%Y%m%d")
        if self._retention_checked_day == today:
            return
        self._retention_checked_day = today
        try:
            run_retention_once_per_day(
                self.path.parent,
                policy=self._retention_policy,
                live_names=(self.path.name,),
                today=today,
            )
        except Exception as exc:
            logger.warning(
                "OTel retention check failed: %s",
                public_exception_summary(exc),
            )

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        try:
            with self._write_lock:
                self._apply_retention_if_due()
                with open(self.path, "a", encoding="utf-8") as f:
                    for span in spans:
                        line = span.to_json(indent=None)
                        obj = _redact_export_payload(
                            json.loads(line),
                            capture_content=self._capture_content,
                        )
                        line = json.dumps(obj, ensure_ascii=False)
                        f.write(line + "\n")
            return SpanExportResult.SUCCESS
        except Exception as e:
            logger.warning(
                "FileSpanExporter failed: %s",
                public_exception_summary(e),
            )
            return SpanExportResult.FAILURE

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30_000) -> bool:  # noqa: D401
        return True


def _build_resource() -> Resource:
    """Build the privacy-minimized Resource shared by traces and metrics."""
    attrs = {
        "service.name": os.environ.get("OTEL_SERVICE_NAME", "soulbot"),
        "service.version": os.environ.get("SOULBOT_VERSION", "dev"),
        "deployment.environment.name": os.environ.get("DEPLOY_ENV", "dev"),
        "service.instance.id": os.environ.get(
            "OTEL_SERVICE_INSTANCE_ID",
            f"soulbot-{uuid.uuid4().hex[:12]}",
        ),
    }
    return Resource.create(attrs, schema_url=sc.SCHEMA_URL)


@dataclass(frozen=True, slots=True)
class _TraceExportSettings:
    sample_rate: float
    max_queue_size: int
    schedule_delay_millis: int
    max_export_batch_size: int
    export_timeout_millis: int


def _bounded_int_env(name: str, default: int, maximum: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValueError(
            f"{name} must be an integer between 1 and {maximum}"
        ) from None
    if not 1 <= value <= maximum:
        raise ValueError(
            f"{name} must be an integer between 1 and {maximum}"
        )
    return value


def _load_trace_export_settings() -> _TraceExportSettings:
    sample_raw = os.environ.get("SOULBOT_SAMPLE_RATE", "1.0")
    try:
        sample_rate = float(sample_raw)
    except (TypeError, ValueError):
        raise ValueError(
            "SOULBOT_SAMPLE_RATE must be a finite number between 0 and 1"
        ) from None
    if not math.isfinite(sample_rate) or not 0 <= sample_rate <= 1:
        raise ValueError(
            "SOULBOT_SAMPLE_RATE must be a finite number between 0 and 1"
        )

    max_queue_size = _bounded_int_env(
        "OTEL_BSP_MAX_QUEUE_SIZE",
        16_384,
        _MAX_BSP_QUEUE_SIZE,
    )
    schedule_delay_millis = _bounded_int_env(
        "OTEL_BSP_SCHEDULE_DELAY",
        2_000,
        _MAX_BSP_SCHEDULE_DELAY_MILLIS,
    )
    max_export_batch_size = _bounded_int_env(
        "OTEL_BSP_MAX_EXPORT_BATCH_SIZE",
        2_048,
        _MAX_BSP_EXPORT_BATCH_SIZE,
    )
    export_timeout_millis = _bounded_int_env(
        "OTEL_BSP_EXPORT_TIMEOUT",
        30_000,
        _MAX_BSP_EXPORT_TIMEOUT_MILLIS,
    )
    if max_export_batch_size > max_queue_size:
        raise ValueError(
            "OTEL_BSP_MAX_EXPORT_BATCH_SIZE must not exceed "
            "OTEL_BSP_MAX_QUEUE_SIZE"
        )
    return _TraceExportSettings(
        sample_rate=sample_rate,
        max_queue_size=max_queue_size,
        schedule_delay_millis=schedule_delay_millis,
        max_export_batch_size=max_export_batch_size,
        export_timeout_millis=export_timeout_millis,
    )


def _install_metric_provider(*, resource: Resource | None = None) -> None:
    """Install bounded histogram views for LLM, ACP, and AgentTool metrics."""
    views = [
        View(
            instrument_name=sc.METRIC_OPERATION_DURATION,
            aggregation=ExplicitBucketHistogramAggregation(
                boundaries=[0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 25, 50],
            ),
        ),
        View(
            instrument_name=sc.METRIC_ESTIMATED_TOKEN_USAGE,  # v2.3 D1 fix
            aggregation=ExplicitBucketHistogramAggregation(
                boundaries=[1, 10, 100, 1000, 10_000, 100_000, 1_000_000],
            ),
        ),
        View(
            instrument_name=sc.METRIC_ACP_SUBPROCESS_TTFT,
            aggregation=ExplicitBucketHistogramAggregation(
                boundaries=[0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10],
            ),
        ),
        View(
            instrument_name=sc.METRIC_ACP_POOL_QUEUE_TIME,
            aggregation=ExplicitBucketHistogramAggregation(
                boundaries=[0.001, 0.01, 0.05, 0.1, 0.5, 1, 5],
            ),
        ),
        View(
            instrument_name=sc.METRIC_AGENT_TOOL_INTERNAL_EVENT_COUNT,
            aggregation=ExplicitBucketHistogramAggregation(
                boundaries=[1, 2, 5, 10, 25, 50, 100, 250, 500, 1_000],
            ),
        ),
        View(
            instrument_name=sc.METRIC_AGENT_TOOL_INTERNAL_EVENT_BYTES,
            aggregation=ExplicitBucketHistogramAggregation(
                boundaries=[
                    1_024,
                    4_096,
                    16_384,
                    65_536,
                    262_144,
                    1_048_576,
                    4_194_304,
                    16_777_216,
                ],
            ),
        ),
    ]
    readers = []
    if os.environ.get("SOULBOT_METRIC_CONSOLE") == "1":
        readers.append(
            PeriodicExportingMetricReader(
                ConsoleMetricExporter(), export_interval_millis=30_000
            )
        )
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        protocol = os.environ.get("OTEL_EXPORTER_OTLP_PROTOCOL", "grpc")
        if protocol == "http/protobuf":
            from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
                OTLPMetricExporter,
            )
        else:
            from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import (
                OTLPMetricExporter,
            )
        readers.append(PeriodicExportingMetricReader(OTLPMetricExporter()))

    provider = MeterProvider(
        resource=resource or _build_resource(),
        metric_readers=readers,
        views=views,
    )
    metrics.set_meter_provider(provider)


_DEFAULT_SPANS_FILE = "data/_spans.jsonl"  # mirrors soulbot_history.db location


def _install_trace_provider(
    spans_file: str | None = None,
    *,
    resource: Resource | None = None,
    settings: _TraceExportSettings | None = None,
) -> None:
    """Install TracerProvider with sampler + file + optional OTLP exporter.

    Args:
        spans_file: Override path for FileSpanExporter. Resolution order:
            1. ``SOULBOT_SPANS_FILE`` env var (highest)
            2. ``spans_file`` argument
            3. ``_DEFAULT_SPANS_FILE`` (``data/_spans.jsonl``, mirrors
               ``soulbot_history.db`` location)
    """
    settings = settings or _load_trace_export_settings()
    fallback = ParentBased(TraceIdRatioBased(settings.sample_rate))
    # Wrap fallback so critical spans (security.*, cost.*,
    # guardrail.abort, speaker_selection, resume, etc.) are always kept even
    # when SOULBOT_SAMPLE_RATE=0.0.
    sampler = AlwaysKeepCriticalSampler(fallback)

    provider = TracerProvider(
        resource=resource or _build_resource(),
        sampler=sampler,
    )

    spans_path = Path(
        os.environ.get("SOULBOT_SPANS_FILE")
        or spans_file
        or _DEFAULT_SPANS_FILE
    ).absolute()
    provider.add_span_processor(
        BatchSpanProcessor(
            FileSpanExporter(spans_path),
            max_queue_size=settings.max_queue_size,
            schedule_delay_millis=settings.schedule_delay_millis,
            max_export_batch_size=settings.max_export_batch_size,
            export_timeout_millis=settings.export_timeout_millis,
        )
    )

    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        protocol = os.environ.get("OTEL_EXPORTER_OTLP_PROTOCOL", "grpc")
        if protocol == "http/protobuf":
            # v2.2 E1: Langfuse Cloud only supports HTTP
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                OTLPSpanExporter,
            )
        else:
            # Stage 2/3 self-host via local Collector (gRPC)
            from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (
                OTLPSpanExporter,
            )
        provider.add_span_processor(BatchSpanProcessor(PrivacySpanExporter(OTLPSpanExporter())))

    trace.set_tracer_provider(provider)


def init_otel(spans_file: str | None = None) -> tuple[trace.Tracer, metrics.Meter]:
    """Initialize OTel. Idempotent (B15).

    Args:
        spans_file: Override file path for FileSpanExporter. Resolution order:
            1. ``SOULBOT_SPANS_FILE`` env var (highest)
            2. ``spans_file`` argument
            3. ``data/_spans.jsonl`` (default — mirrors ``soulbot_history.db`` location)

    Returns (tracer, meter). Call once from FastAPI lifespan startup.

    ⚠️ B3: DO NOT use `uvicorn --workers N` (fork semantics confuse BSP).
    Use gunicorn+UvicornWorker, or run N containers behind a load balancer.
    SoulBot dev_mode is single-process so this is fine.
    """
    global _INITIALIZED
    with _INIT_LOCK:
        if _INITIALIZED:
            logger.info("init_otel: already initialized, skipping")
            return (trace.get_tracer("soulbot"), metrics.get_meter("soulbot"))

        provider_name = trace.get_tracer_provider().__class__.__name__
        if provider_name not in ("ProxyTracerProvider", "NoOpTracerProvider"):
            logger.warning(
                "init_otel: existing provider=%s; re-init may conflict.",
                provider_name,
            )

        settings = _load_trace_export_settings()
        resource = _build_resource()
        _install_metric_provider(resource=resource)
        _install_trace_provider(
            spans_file=spans_file,
            resource=resource,
            settings=settings,
        )

        _INITIALIZED = True
        return (trace.get_tracer("soulbot"), metrics.get_meter("soulbot"))


def shutdown_otel(timeout_millis: int = 30_000) -> None:
    """Properly flush then shutdown.

    `TracerProvider.shutdown()` has a 30s hard timeout since OTel 1.39+;
    we force_flush explicitly first and log if incomplete.
    """
    tracer_provider = trace.get_tracer_provider()
    meter_provider = metrics.get_meter_provider()

    if hasattr(tracer_provider, "force_flush"):
        success = tracer_provider.force_flush(timeout_millis=timeout_millis)
        if not success:
            logger.warning(
                "OTel trace flush incomplete on shutdown (queued spans may be lost)"
            )
        try:
            tracer_provider.shutdown()
        except Exception as e:
            logger.warning(
                "OTel tracer shutdown error: %s",
                public_exception_summary(e),
            )

    if hasattr(meter_provider, "force_flush"):
        success = meter_provider.force_flush(timeout_millis=timeout_millis)
        if not success:
            logger.warning("OTel metric flush incomplete on shutdown")
        try:
            meter_provider.shutdown()
        except Exception as e:
            logger.warning(
                "OTel meter shutdown error: %s",
                public_exception_summary(e),
            )
