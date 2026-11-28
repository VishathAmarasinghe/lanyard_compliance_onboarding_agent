"""Mask personal data on every span before it leaves the process (RULES rule 12, R21-3).

`MaskingSpanExporter` wraps the OTLP exporter: each span is copied with its attribute values,
event attributes and status message passed through `py_common.masking`, so a NIC, passport
number, bank account, date of birth, email address or phone number written into a span by any
library (the Langfuse callback handler records prompts and tool results) is masked here, the
first layer. The collector's redaction processor (`deploy/otel/collector.yaml`) is the second.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import Status
from opentelemetry.util.types import AttributeValue

from py_common.masking import REDACTED, is_sensitive_key, mask


def _key_is_sensitive(key: str) -> bool:
    # `lanyard.candidate.email` -> `email`; `langfuse.observation.input` -> `input`.
    return is_sensitive_key(key.rsplit(".", 1)[-1])


def mask_attribute(key: str, value: AttributeValue) -> AttributeValue:
    """One attribute value with personal data masked."""
    if _key_is_sensitive(key):
        return REDACTED
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        items = list(value)
        if items and all(isinstance(item, str) for item in items):
            return [mask(str(item)) for item in items]
    return value


def mask_attributes(attributes: Mapping[str, Any] | None) -> dict[str, AttributeValue]:
    """Every attribute of a span or event, masked."""
    return {key: mask_attribute(key, value) for key, value in (attributes or {}).items()}


def masked_span(span: ReadableSpan) -> ReadableSpan:
    """A copy of `span` with every attribute, event attribute and status message masked."""
    status = span.status
    if status.description:
        status = Status(status.status_code, mask(status.description))
    events = [
        Event(event.name, mask_attributes(event.attributes), event.timestamp)
        for event in span.events
    ]
    return ReadableSpan(
        name=span.name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=mask_attributes(span.attributes),
        events=events,
        links=span.links,
        kind=span.kind,
        status=status,
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class MaskingSpanExporter(SpanExporter):
    """Masks each span, then hands the batch to the wrapped exporter."""

    def __init__(self, exporter: SpanExporter) -> None:
        self._exporter = exporter

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self._exporter.export([masked_span(span) for span in spans])

    def shutdown(self) -> None:
        self._exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return self._exporter.force_flush(timeout_millis)


class NullSpanExporter(SpanExporter):
    """Exports nothing. Langfuse's own span processor gets this one (see `langfuse.py`)."""

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True
