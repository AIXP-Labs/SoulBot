"""Optional OTLP exports the same safe projection, without network endpoints."""
import json
import sys
from types import SimpleNamespace

import pytest
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanLimits, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult

from soulbot.observability import otel_setup as setup

MARKER = 'SYNTHETIC_CONTENT_161'


class Sink(SpanExporter):
    def __init__(self):
        self.spans = []
        self.stops = 0
        self.flushes = []

    def export(self, spans):
        self.spans.extend(spans)
        return SpanExportResult.SUCCESS

    def shutdown(self):
        self.stops += 1

    def force_flush(self, timeout_millis=30000):
        self.flushes.append(timeout_millis)
        return True


@pytest.mark.parametrize('protocol', ['http/protobuf', 'grpc'])
@pytest.mark.parametrize('capture', [False, True])
def test_actual_provider_setup_filters_every_sink_and_keeps_original_spans(tmp_path, monkeypatch, protocol, capture):
    sink = Sink()
    captured = []
    module = 'opentelemetry.exporter.otlp.proto.' + ('http' if protocol.startswith('http') else 'grpc') + '.trace_exporter'
    monkeypatch.setitem(sys.modules, module, SimpleNamespace(OTLPSpanExporter=lambda: sink))
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_ENDPOINT', 'http://synthetic.invalid:4318')
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_PROTOCOL', protocol)
    monkeypatch.setenv('OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT', str(capture).lower())
    monkeypatch.delenv('SOULBOT_SPANS_FILE', raising=False)
    monkeypatch.setenv('SOULBOT_OTEL_RETENTION_ENABLED', 'false')
    monkeypatch.setattr(setup, 'BatchSpanProcessor', lambda exporter, **kwargs: SimpleSpanProcessor(exporter))
    monkeypatch.setattr(setup.trace, 'set_tracer_provider', captured.append)
    local = tmp_path / 'safe.jsonl'
    resource = Resource({'service.name': 'synthetic', 'host.name': MARKER, 'user.id': MARKER})
    setup._install_trace_provider(str(local), resource=resource)
    provider = captured[0]
    original = Sink()
    provider.add_span_processor(SimpleSpanProcessor(original))
    context = trace.SpanContext(123, 456, False)
    tracer = provider.get_tracer('synthetic.instrumentation', '1')
    try:
        with tracer.start_as_current_span('metadata', links=[trace.Link(context, {'gen_ai.prompt': MARKER, 'link.safe': 1})]) as span:
            span.set_attribute('gen_ai.input.messages', MARKER)
            span.set_attribute('gen_ai.output.messages', MARKER)
            span.set_attribute('safe.count', 7)
            span.add_event('content', {'gen_ai.prompt': MARKER, 'event.safe': True})
        with pytest.raises(ValueError):
            with tracer.start_as_current_span('exception'):
                raise ValueError(MARKER)
        assert provider.force_flush()
        assert len(sink.spans) == len(original.spans) == 2
        safe, raw = sink.spans[0], original.spans[0]
        assert ('gen_ai.input.messages' in safe.attributes) is capture
        assert safe.attributes['safe.count'] == 7
        assert ('gen_ai.prompt' in safe.events[0].attributes) is capture
        assert ('gen_ai.prompt' in safe.links[0].attributes) is capture
        assert MARKER not in str(dict(safe.resource.attributes))
        assert raw.attributes['gen_ai.input.messages'] == MARKER
        assert raw.events[0].attributes['gen_ai.prompt'] == MARKER
        assert raw.links[0].attributes['gen_ai.prompt'] == MARKER
        assert raw.resource.attributes['host.name'] == MARKER
        assert safe is not raw and safe.context == raw.context
        assert (safe.start_time, safe.end_time, safe.kind, safe.instrumentation_scope) == (
            raw.start_time, raw.end_time, raw.kind, raw.instrumentation_scope)
        error = sink.spans[1]
        assert not error.status.description
        assert error.status.status_code is trace.StatusCode.ERROR
        assert MARKER not in error.to_json()
        assert MARKER in original.spans[1].to_json()
        payloads = [json.loads(line) for line in local.read_text(encoding='utf-8').splitlines()]
        assert ('gen_ai.input.messages' in payloads[0]['attributes']) is capture
        assert ('gen_ai.prompt' in payloads[0]['events'][0]['attributes']) is capture
        assert ('gen_ai.prompt' in payloads[0]['links'][0]['attributes']) is capture
        assert MARKER not in json.dumps(payloads[1])
    finally:
        provider.shutdown()
    assert sink.stops == 1


def test_projection_failure_never_falls_back_to_raw_and_lifecycle_delegates(monkeypatch):
    monkeypatch.delenv('OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT', raising=False)
    sink = Sink()
    wrapper_class = getattr(setup, 'PrivacySpanExporter', None)
    assert wrapper_class is not None
    exporter = wrapper_class(sink)
    assert exporter.export([object()]) is SpanExportResult.FAILURE
    assert sink.spans == []
    assert exporter.force_flush(timeout_millis=321)
    assert sink.flushes == [321]
    exporter.shutdown()
    assert sink.stops == 1


def test_opt_in_does_not_allow_free_exception_attributes(monkeypatch):
    monkeypatch.setenv('OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT', 'true')
    sink = Sink()
    wrapper_class = getattr(setup, 'PrivacySpanExporter', None)
    assert wrapper_class is not None
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(wrapper_class(sink)))
    try:
        with provider.get_tracer('synthetic').start_as_current_span('ordinary') as span:
            span.set_attribute('exception.message', MARKER)
            span.set_attribute('gen_ai.prompt', 'explicitly-opted-in')
        assert 'exception.message' not in sink.spans[0].attributes
        assert sink.spans[0].attributes['gen_ai.prompt'] == 'explicitly-opted-in'
    finally:
        provider.shutdown()


def test_sdk_drop_counters_survive_projection_and_real_otlp_encoding():
    from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans

    safe, raw = Sink(), Sink()
    provider = TracerProvider(span_limits=SpanLimits(
        max_attributes=1, max_events=1, max_links=1,
        max_event_attributes=1, max_link_attributes=1,
    ))
    provider.add_span_processor(SimpleSpanProcessor(setup.PrivacySpanExporter(safe)))
    provider.add_span_processor(SimpleSpanProcessor(raw))
    context = trace.SpanContext(123, 456, False)
    try:
        with provider.get_tracer('synthetic').start_as_current_span('bounded', links=[
            trace.Link(context, {'link.a': 1, 'link.b': 2}),
            trace.Link(context, {'link.a': 3, 'link.b': 4}),
        ]) as span:
            for key in ('a', 'b', 'c'):
                span.set_attribute(key, 1)
            span.add_event('first', {'event.a': 1, 'event.b': 2})
            span.add_event('second', {'event.a': 3, 'event.b': 4})
        projected, original = safe.spans[0], raw.spans[0]
        assert (original.dropped_attributes, original.dropped_events, original.dropped_links) == (2, 1, 1)
        assert (projected.dropped_attributes, projected.dropped_events, projected.dropped_links) == (2, 1, 1)
        assert projected.events[0].dropped_attributes == original.events[0].dropped_attributes == 1
        assert projected.links[0].dropped_attributes == original.links[0].dropped_attributes == 1
        encoded = encode_spans([projected]).resource_spans[0].scope_spans[0].spans[0]
        assert (encoded.dropped_attributes_count, encoded.dropped_events_count, encoded.dropped_links_count) == (2, 1, 1)
        assert encoded.events[0].dropped_attributes_count == 1
        assert encoded.links[0].dropped_attributes_count == 1
        assert dict(projected.attributes) == dict(original.attributes)
        assert projected is not original
    finally:
        provider.shutdown()
