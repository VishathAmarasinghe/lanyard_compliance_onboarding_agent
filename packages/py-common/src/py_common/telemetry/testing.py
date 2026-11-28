"""Collect finished spans in memory, for tests in any package.

    exporter = capture_spans()      # cleared; the same exporter for the whole test process
    ... run the code ...
    names = [s.name for s in exporter.get_finished_spans()]

The global tracer provider can be set only once per process, so the first call installs the SDK
(with no OTLP export) and every later call reuses it. Spans pass through `masked_span` exactly as
they would on their way to the collector, so tests see what would be exported.
"""

from __future__ import annotations

from collections.abc import Sequence

from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult

from py_common.telemetry.masking import masked_span
from py_common.telemetry.setup import TelemetrySettings, init_telemetry


class MemorySpanExporter(SpanExporter):
    """Keeps every exported span, masked, until `clear()`."""

    def __init__(self) -> None:
        self._spans: list[ReadableSpan] = []

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        self._spans.extend(masked_span(span) for span in spans)
        return SpanExportResult.SUCCESS

    def get_finished_spans(self) -> tuple[ReadableSpan, ...]:
        return tuple(self._spans)

    def clear(self) -> None:
        self._spans.clear()

    def shutdown(self) -> None:
        return None


class _Holder:
    exporter: MemorySpanExporter | None = None


def capture_spans() -> MemorySpanExporter:
    """The process-wide in-memory exporter, cleared."""
    if _Holder.exporter is None:
        exporter = MemorySpanExporter()
        processor = SimpleSpanProcessor(exporter)
        provider = trace.get_tracer_provider()
        if isinstance(provider, TracerProvider):
            provider.add_span_processor(processor)
        else:
            init_telemetry(
                "lanyard-tests",
                settings=TelemetrySettings(otlp_endpoint=""),
                span_processor=processor,
                langfuse=False,
            )
        _Holder.exporter = exporter
    _Holder.exporter.clear()
    return _Holder.exporter
