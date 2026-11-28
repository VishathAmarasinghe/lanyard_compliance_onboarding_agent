"""Trace context across processes (architecture sections 17 and 23).

The W3C `traceparent` travels in every message envelope, so one trace follows a case from the
webhook through the scan worker and the workflow to its last action. A producer stamps the
current `traceparent` on the envelope it writes; a consumer continues the trace it carries.
Without the SDK (unit tests, scripts) spans are non-recording and the IDs are empty, so nothing
here costs anything.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from opentelemetry import context, trace
from opentelemetry.trace import format_span_id, format_trace_id
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

_PROPAGATOR = TraceContextTextMapPropagator()


def current_trace_ids() -> tuple[str | None, str | None]:
    """The current trace and span IDs as hex, or (None, None) outside a recorded span."""
    span_context = trace.get_current_span().get_span_context()
    if not span_context.is_valid:
        return None, None
    return format_trace_id(span_context.trace_id), format_span_id(span_context.span_id)


def current_trace_id() -> str | None:
    """The current trace ID as 32 hex characters, or None outside a trace."""
    return current_trace_ids()[0]


def current_traceparent() -> str | None:
    """The `traceparent` to put in an outgoing envelope, or None when there is no trace."""
    carrier: dict[str, str] = {}
    _PROPAGATOR.inject(carrier)
    return carrier.get("traceparent")


def trace_id_of(traceparent: str | None) -> str | None:
    """The trace ID inside a `traceparent` header, or None when it is missing or malformed."""
    if not traceparent:
        return None
    parts = traceparent.split("-")
    if len(parts) != 4 or len(parts[1]) != 32 or parts[1] == "0" * 32:
        return None
    try:
        int(parts[1], 16)
    except ValueError:
        return None
    return parts[1].lower()


@contextmanager
def continue_trace(traceparent: str | None) -> Iterator[None]:
    """Run the block inside the trace an incoming envelope belongs to."""
    if not traceparent:
        yield
        return
    token = context.attach(_PROPAGATOR.extract({"traceparent": traceparent}))
    try:
        yield
    finally:
        context.detach(token)
