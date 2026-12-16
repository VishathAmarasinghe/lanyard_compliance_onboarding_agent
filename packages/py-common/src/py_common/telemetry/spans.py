"""The spans of architecture section 23, with their attributes (SPEC-21 R21-1).

    with workflow_span("checking", case_id=..., client_id=..., tenant_id=...) as span:
        ...
        set_attributes(span, {"lanyard.case.state_to": "ready"})

Every helper starts a span named after its operation (`invoke_workflow`, `scan`, `invoke_agent`,
`execute_tool`, `retrieval`, `policy_gate`, `action`; `chat` spans come from the model layer's
usage callback), sets `gen_ai.operation.name` where the GenAI conventions define one, records an
exception and an error status when the block raises, and masks every string value it sets. A
value that is a mapping or a list of mappings is written as JSON, since span attributes hold only
primitives and lists of primitives.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Span, SpanKind, Tracer
from opentelemetry.util.types import AttributeValue

from py_common.masking import mask_value
from py_common.telemetry import genai as g
from py_common.telemetry.io import set_io
from py_common.telemetry.masking import mask_attribute

_MAX_TEXT = 4_000


def tracer(name: str = "lanyard") -> Tracer:
    """A tracer stamped with the pinned GenAI schema (no-op until the SDK is configured)."""
    return trace.get_tracer(name, schema_url=g.GENAI_SCHEMA_URL)


def _primitive(value: Any) -> AttributeValue | None:
    if value is None:
        return None
    if isinstance(value, bool | int | float | str):
        return value[:_MAX_TEXT] if isinstance(value, str) else value
    if isinstance(value, Mapping):
        return json.dumps(mask_value(dict(value)), default=str, ensure_ascii=False)[:_MAX_TEXT]
    if isinstance(value, Sequence | set | frozenset) and not isinstance(value, bytes | bytearray):
        items = list(value)
        if all(isinstance(item, str) for item in items):
            return [str(item)[:_MAX_TEXT] for item in items]
        if all(isinstance(item, bool) for item in items):
            return [bool(item) for item in items]
        if all(isinstance(item, int | float) and not isinstance(item, bool) for item in items):
            return [float(item) for item in items]
        return json.dumps(mask_value(items), default=str, ensure_ascii=False)[:_MAX_TEXT]
    return str(value)[:_MAX_TEXT]


def clean_attributes(attributes: Mapping[str, Any] | None) -> dict[str, AttributeValue]:
    """Attributes ready for a span: no None values, primitives only, personal data masked."""
    out: dict[str, AttributeValue] = {}
    for key, value in (attributes or {}).items():
        primitive = _primitive(value)
        if primitive is not None:
            out[key] = mask_attribute(key, primitive)
    return out


def set_attributes(span: Span, attributes: Mapping[str, Any]) -> None:
    """Set attributes on a span, cleaned and masked like `clean_attributes`."""
    if span.is_recording():
        span.set_attributes(clean_attributes(attributes))


@contextmanager
def start_span(
    name: str,
    attributes: Mapping[str, Any] | None = None,
    *,
    kind: SpanKind = SpanKind.INTERNAL,
    tracer_name: str = "lanyard",
) -> Iterator[Span]:
    """A current span named `name`, typed with `lanyard.span.type`."""
    with tracer(tracer_name).start_as_current_span(
        name,
        kind=kind,
        attributes=clean_attributes({g.SPAN_TYPE: name, **(attributes or {})}),
        record_exception=True,
        set_status_on_exception=True,
    ) as span:
        yield span


def _case_attributes(
    case_id: str | None, client_id: str | None, tenant_id: str | None
) -> dict[str, Any]:
    return {
        g.CASE_ID: case_id,
        g.CLIENT_ID: client_id,
        g.TENANT_ID: tenant_id,
        # One case is one session in Langfuse, so every trace of a case groups together.
        g.LF_SESSION_ID: case_id,
        g.GEN_AI_CONVERSATION_ID: case_id,
        # Tags are set when a span starts and never change; one per client, for filtering.
        g.LF_TRACE_TAGS: [f"client:{client_id}"] if client_id else None,
    }


@contextmanager
def workflow_span(
    step: str,
    *,
    case_id: str | None = None,
    client_id: str | None = None,
    tenant_id: str | None = None,
    state_from: str | None = None,
    attributes: Mapping[str, Any] | None = None,
) -> Iterator[Span]:
    """`invoke_workflow`: one step of the case workflow (intake, checking, review, a timer)."""
    with start_span(
        g.SPAN_WORKFLOW,
        {
            g.GEN_AI_OPERATION_NAME: g.OP_INVOKE_WORKFLOW,
            "lanyard.workflow.step": step,
            "lanyard.case.state_from": state_from,
            g.LF_OBSERVATION_TYPE: "chain",
            **_case_attributes(case_id, client_id, tenant_id),
            **(attributes or {}),
        },
        tracer_name="lanyard.workflow",
    ) as span:
        set_io(span, input={"step": step, "case_id": case_id, "state_from": state_from})
        try:
            yield span
        finally:
            # Where the step left the case, when the step recorded it.
            moved = (getattr(span, "attributes", None) or {}).get("lanyard.case.state_to")
            if moved is not None:
                set_io(span, output={"state_to": moved})


@contextmanager
def scan_span(*, file_id: str, upload_id: str, tenant_id: str | None = None) -> Iterator[Span]:
    """`scan`: one file through the scan worker; verdict, true type and signature age later."""
    with start_span(
        g.SPAN_SCAN,
        {
            "lanyard.file_id": file_id,
            "lanyard.upload_id": upload_id,
            g.TENANT_ID: tenant_id,
            # The virus and type scan keeps unsafe files away from the agent.
            g.LF_OBSERVATION_TYPE: "guardrail",
        },
        kind=SpanKind.CONSUMER,
        tracer_name="lanyard.scan",
    ) as span:
        yield span


@contextmanager
def agent_span(
    *,
    case_id: str,
    client_id: str,
    tenant_id: str | None = None,
    agent_name: str = "lanyard_agent",
    attributes: Mapping[str, Any] | None = None,
) -> Iterator[Span]:
    """`invoke_agent`: one agent run. Budget used, proposed route and degraded flag at the end."""
    with start_span(
        g.SPAN_AGENT,
        {
            g.GEN_AI_OPERATION_NAME: g.OP_INVOKE_AGENT,
            g.GEN_AI_AGENT_NAME: agent_name,
            g.LF_OBSERVATION_TYPE: "agent",
            **_case_attributes(case_id, client_id, tenant_id),
            **(attributes or {}),
        },
        tracer_name="lanyard.agent",
    ) as span:
        yield span


@contextmanager
def tool_span(
    tool: str, *, version: str | None = None, arguments: Any = None, client_id: str | None = None
) -> Iterator[Span]:
    """`execute_tool`: one tool call, with its arguments masked."""
    with start_span(
        g.SPAN_TOOL,
        {
            g.GEN_AI_OPERATION_NAME: g.OP_EXECUTE_TOOL,
            g.GEN_AI_TOOL_NAME: tool,
            "lanyard.tool.version": version,
            g.GEN_AI_TOOL_CALL_ARGUMENTS: (
                json.dumps(mask_value(arguments), default=str, ensure_ascii=False)[:_MAX_TEXT]
                if arguments is not None
                else None
            ),
            g.CLIENT_ID: client_id,
            g.LF_OBSERVATION_TYPE: "tool",
        },
        tracer_name="lanyard.tools",
    ) as span:
        # The full arguments as the tool's input (the attribute above is cut at 4,000 chars).
        set_io(span, input=arguments)
        yield span


@contextmanager
def retrieval_span(
    *, client_id: str, filters: Mapping[str, Any] | None = None, top_k: int | None = None
) -> Iterator[Span]:
    """`retrieval`: one policy search; collections, rerank scores and "no rule found" later."""
    with start_span(
        g.SPAN_RETRIEVAL,
        {
            g.GEN_AI_OPERATION_NAME: g.OP_RETRIEVAL,
            g.CLIENT_ID: client_id,
            "lanyard.retrieval.filters": filters,
            "lanyard.retrieval.top_k": top_k,
            g.LF_OBSERVATION_TYPE: "retriever",
        },
        tracer_name="lanyard.retrieval",
    ) as span:
        yield span


@contextmanager
def gate_span(
    *,
    case_id: str,
    client_id: str | None = None,
    tenant_id: str | None = None,
    proposed_route: str | None = None,
) -> Iterator[Span]:
    """`policy_gate`: the gate's decision; final route and changed conditions at the end."""
    with start_span(
        g.SPAN_GATE,
        {
            "lanyard.gate.proposed_route": proposed_route,
            g.LF_OBSERVATION_TYPE: "guardrail",
            **_case_attributes(case_id, client_id, tenant_id),
        },
        tracer_name="lanyard.gate",
    ) as span:
        yield span


@contextmanager
def verifier_span(
    *, case_id: str, client_id: str, tenant_id: str | None = None, mode: str, items: int
) -> Iterator[Span]:
    """`verify_ready`: the second check of a Ready proposal (SPEC-34), an evaluator in Langfuse,
    a sibling of the agent run under the checking step."""
    with start_span(
        "verify_ready",
        {
            "lanyard.verifier.mode": mode,
            "lanyard.verifier.items": items,
            g.LF_OBSERVATION_TYPE: "evaluator",
            **_case_attributes(case_id, client_id, tenant_id),
        },
        tracer_name="lanyard.verifier",
    ) as span:
        yield span


@contextmanager
def action_span(
    action_type: str,
    *,
    idempotency_key: str,
    case_id: str | None = None,
    tenant_id: str | None = None,
) -> Iterator[Span]:
    """`action`: one outbound action through the action runner; the external ID at the end."""
    with start_span(
        g.SPAN_ACTION,
        {
            "lanyard.action.type": action_type,
            "lanyard.action.idempotency_key": idempotency_key,
            g.CASE_ID: case_id,
            g.TENANT_ID: tenant_id,
            g.LF_SESSION_ID: case_id,
            # An outbound call to another system (email, sheet, client API): a tool in Langfuse.
            g.LF_OBSERVATION_TYPE: "tool",
        },
        kind=SpanKind.CLIENT,
        tracer_name="lanyard.actions",
    ) as span:
        yield span
