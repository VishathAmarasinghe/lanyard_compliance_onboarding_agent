"""OpenTelemetry bootstrap: a no-op until SPEC-21 wires the SDK and the exporters.

What already works: the W3C `traceparent` travels in every envelope (architecture section 17),
so one trace will follow a case across processes as soon as SPEC-21 installs the SDK, and the
current trace and span IDs appear on every log line. With only the API installed, spans are
non-recording and IDs are empty, so nothing here costs anything.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from opentelemetry import context, trace
from opentelemetry.trace import Tracer, format_span_id, format_trace_id
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

_PROPAGATOR = TraceContextTextMapPropagator()
_started: set[str] = set()


def init_telemetry(service_name: str) -> None:
    """Start telemetry for a process. A no-op until SPEC-21 configures the SDK."""
    _started.add(service_name)


def tracer(name: str = "lanyard") -> Tracer:
    """A tracer for spans around operations (no-op until the SDK is configured)."""
    return trace.get_tracer(name)


def current_trace_ids() -> tuple[str | None, str | None]:
    """The current trace and span IDs as hex, or (None, None) outside a recorded span."""
    span_context = trace.get_current_span().get_span_context()
    if not span_context.is_valid:
        return None, None
    return format_trace_id(span_context.trace_id), format_span_id(span_context.span_id)


def current_traceparent() -> str | None:
    """The `traceparent` to put in an outgoing envelope, or None when there is no trace."""
    carrier: dict[str, str] = {}
    _PROPAGATOR.inject(carrier)
    return carrier.get("traceparent")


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
