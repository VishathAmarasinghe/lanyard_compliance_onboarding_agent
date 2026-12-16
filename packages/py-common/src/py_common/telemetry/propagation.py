"""Copy a case's trace-level attributes from a span to the spans it starts, in one process.

Langfuse v4 queries observations, not traces: an attribute that sits only on the workflow or
agent span is missing when you filter or aggregate its tool calls, model calls and searches by
session, client or case. The Langfuse SDK solves this with `propagate_attributes()`; spans that
reach Langfuse through the collector need the same, so this processor gives every new span the
case attributes of its parent when it does not set them itself.

Only a parent in this process can be read (a remote parent is just an ID), so each process
sets the attributes again where a case enters it: the queue delivery span and the workflow span.
"""

from __future__ import annotations

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor

from py_common.telemetry import genai as g

PROPAGATED_KEYS = (
    g.LF_SESSION_ID,
    g.GEN_AI_CONVERSATION_ID,
    g.LF_TRACE_TAGS,
    g.CASE_ID,
    g.CLIENT_ID,
    g.TENANT_ID,
)


class TraceAttributeProcessor(SpanProcessor):
    """Fills each new span's missing case attributes from its in-process parent."""

    def on_start(self, span: Span, parent_context: otel_context.Context | None = None) -> None:
        parent = trace.get_current_span(parent_context)
        if not isinstance(parent, ReadableSpan):
            return
        inherited = parent.attributes or {}
        own = span.attributes or {}
        for key in PROPAGATED_KEYS:
            value = inherited.get(key)
            if value is not None and key not in own:
                span.set_attribute(key, value)

    def on_end(self, span: ReadableSpan) -> None:
        return None

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True
