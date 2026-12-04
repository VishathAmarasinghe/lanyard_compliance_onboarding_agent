"""Telemetry for every Python process (architecture section 23, SPEC-21).

- `init_telemetry(service)` installs the OpenTelemetry SDK: masked spans, metrics and log lines
  to the collector over OTLP/HTTP, and the Langfuse client for the agent's callback handler.
- `context`: `traceparent` in and out of message envelopes, so one case is one trace.
- `spans`: the section 23 spans (`invoke_workflow`, `scan`, `invoke_agent`, `chat`,
  `execute_tool`, `retrieval`, `policy_gate`, `action`) with their attributes.
- `metrics`: the instruments behind the Grafana dashboard and alert rules.
- `langfuse`: the callback handler and review scores.
"""

from py_common.telemetry.context import (
    continue_trace,
    current_trace_id,
    current_trace_ids,
    current_traceparent,
    trace_id_of,
)
from py_common.telemetry.io import set_error, set_io
from py_common.telemetry.setup import (
    TelemetrySettings,
    force_flush,
    init_telemetry,
    shutdown_telemetry,
)
from py_common.telemetry.spans import (
    action_span,
    agent_span,
    clean_attributes,
    gate_span,
    retrieval_span,
    scan_span,
    set_attributes,
    start_span,
    tool_span,
    tracer,
    verifier_span,
    workflow_span,
)

__all__ = [
    "TelemetrySettings",
    "action_span",
    "agent_span",
    "clean_attributes",
    "continue_trace",
    "current_trace_id",
    "current_trace_ids",
    "current_traceparent",
    "force_flush",
    "gate_span",
    "init_telemetry",
    "retrieval_span",
    "scan_span",
    "set_attributes",
    "set_error",
    "set_io",
    "shutdown_telemetry",
    "start_span",
    "tool_span",
    "trace_id_of",
    "tracer",
    "verifier_span",
    "workflow_span",
]
