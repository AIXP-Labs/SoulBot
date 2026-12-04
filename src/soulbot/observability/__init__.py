"""SoulBot observability helpers with optional OpenTelemetry integration.

The core package can read sanitized span files and run the Web API without the
``observability`` extra. OTel-backed exports are loaded only when requested.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_MODULE_EXPORTS = {
    "agent_tool_metrics": ".agent_tool_metrics",
    "invocation_budget_metrics": ".invocation_budget_metrics",
    "metrics": ".metrics",
    "otel_setup": ".otel_setup",
    "retention": ".retention",
    "selection": ".selection",
    "semconv": ".semconv",
}

_SYMBOL_EXPORTS = {
    "AgentToolMetrics": (".agent_tool_metrics", "AgentToolMetrics"),
    "get_agent_tool_metrics": (
        ".agent_tool_metrics",
        "get_agent_tool_metrics",
    ),
    "record_agent_tool_internal_events": (
        ".agent_tool_metrics",
        "record_agent_tool_internal_events",
    ),
    "record_invocation_budget_decision": (
        ".invocation_budget_metrics",
        "record_invocation_budget_decision",
    ),
    "RetentionPolicy": (".retention", "RetentionPolicy"),
    "load_retention_policy": (".retention", "load_retention_policy"),
    "run_retention_once_per_day": (
        ".retention",
        "run_retention_once_per_day",
    ),
    "estimate_tokens": (".acp_usage", "estimate_tokens"),
    "resolve_gen_ai_provider": (".acp_usage", "resolve_gen_ai_provider"),
    "resolve_provider_from_model": (".acp_usage", "resolve_provider_from_model"),
    "LLMHistograms": (".metrics", "LLMHistograms"),
    "get_llm_histograms": (".metrics", "get_llm_histograms"),
    "ALWAYS_KEEP_OPERATION_NAMES": (
        ".otel_sampler",
        "ALWAYS_KEEP_OPERATION_NAMES",
    ),
    "ALWAYS_KEEP_PREFIXES": (".otel_sampler", "ALWAYS_KEEP_PREFIXES"),
    "AlwaysKeepCriticalSampler": (".otel_sampler", "AlwaysKeepCriticalSampler"),
    "FileSpanExporter": (".otel_setup", "FileSpanExporter"),
    "init_otel": (".otel_setup", "init_otel"),
    "shutdown_otel": (".otel_setup", "shutdown_otel"),
    "AgentCapabilityFlags": (".security", "AgentCapabilityFlags"),
    "scan_for_injection": (".security", "scan_for_injection"),
    "record_speaker_selection": (".selection", "record_speaker_selection"),
    "build_traceparent": (".trace_context", "build_traceparent"),
    "extract_to_context": (".trace_context", "extract_to_context"),
    "inject_current": (".trace_context", "inject_current"),
    "new_span_id": (".trace_context", "new_span_id"),
    "new_trace_id": (".trace_context", "new_trace_id"),
    "parse_traceparent": (".trace_context", "parse_traceparent"),
}


def __getattr__(name: str) -> Any:
    module_path = _MODULE_EXPORTS.get(name)
    if module_path is not None:
        value = import_module(module_path, __name__)
        globals()[name] = value
        return value

    symbol = _SYMBOL_EXPORTS.get(name)
    if symbol is not None:
        module_path, attribute = symbol
        value = getattr(import_module(module_path, __name__), attribute)
        globals()[name] = value
        return value

    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted({*globals(), *_MODULE_EXPORTS, *_SYMBOL_EXPORTS})


__all__ = [
    "semconv",
    "agent_tool_metrics",
    "invocation_budget_metrics",
    "retention",
    "init_otel",
    "shutdown_otel",
    "FileSpanExporter",
    "get_llm_histograms",
    "LLMHistograms",
    "AgentToolMetrics",
    "get_agent_tool_metrics",
    "record_agent_tool_internal_events",
    "record_invocation_budget_decision",
    "RetentionPolicy",
    "load_retention_policy",
    "run_retention_once_per_day",
    "estimate_tokens",
    "resolve_provider_from_model",
    "resolve_gen_ai_provider",
    "inject_current",
    "extract_to_context",
    "new_trace_id",
    "new_span_id",
    "build_traceparent",
    "parse_traceparent",
    "AlwaysKeepCriticalSampler",
    "ALWAYS_KEEP_PREFIXES",
    "ALWAYS_KEEP_OPERATION_NAMES",
    "scan_for_injection",
    "AgentCapabilityFlags",
    "record_speaker_selection",
]
