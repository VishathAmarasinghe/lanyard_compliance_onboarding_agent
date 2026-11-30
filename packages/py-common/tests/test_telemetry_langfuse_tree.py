"""Traces reach Langfuse whole (found 2026-11-30).

Langfuse showed most case traces as nameless ("undefined") pieces: the collector passes only
spans with a GenAI operation or a Langfuse type, and the spans that carry a case between
processes (the API request, each queue delivery, the scan) had neither, so every step after
them lost its parent. Langfuse needs a trace's root and an unbroken chain of parents, and in v4
the session and tags on every observation, not only on the workflow span.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from opentelemetry.sdk.trace import ReadableSpan
from py_common.telemetry import (
    agent_span,
    current_traceparent,
    scan_span,
    tool_span,
    workflow_span,
)
from py_common.telemetry import genai as g
from py_common.telemetry.genai import langfuse_hop
from py_common.telemetry.testing import MemorySpanExporter, capture_spans


@pytest.fixture
def spans() -> MemorySpanExporter:
    return capture_spans()


def _span(exporter: MemorySpanExporter, name: str) -> ReadableSpan:
    found = [s for s in exporter.get_finished_spans() if s.name == name]
    assert found, f"no {name} span in {[s.name for s in exporter.get_finished_spans()]}"
    return found[-1]


def _attrs(span: ReadableSpan) -> dict[str, object]:
    return dict(span.attributes or {})


def test_a_hop_that_starts_a_trace_names_it_and_one_that_continues_does_not() -> None:
    root = langfuse_hop(trace_name="case.timer_fired", case_id="TB-2026-0007")
    assert root == {
        g.LF_OBSERVATION_TYPE: "span",
        g.LF_TRACE_NAME: "case.timer_fired",
        g.LF_SESSION_ID: "TB-2026-0007",
        g.GEN_AI_CONVERSATION_ID: "TB-2026-0007",
    }
    assert langfuse_hop(trace_name=None) == {g.LF_OBSERVATION_TYPE: "span"}


def test_tool_and_agent_spans_inherit_the_cases_session_and_tags(
    spans: MemorySpanExporter,
) -> None:
    with (
        workflow_span("checking", case_id="TB-2026-0007", client_id="harbour-health"),
        agent_span(case_id="TB-2026-0007", client_id="harbour-health"),
        tool_span("check_dates", version="1.1.0"),
    ):
        pass
    tool = _attrs(_span(spans, g.SPAN_TOOL))
    assert tool[g.LF_SESSION_ID] == "TB-2026-0007"
    assert tool[g.GEN_AI_CONVERSATION_ID] == "TB-2026-0007"
    assert tuple(tool[g.LF_TRACE_TAGS]) == ("client:harbour-health",)  # type: ignore[arg-type]
    assert tool[g.CLIENT_ID] == "harbour-health"


def test_a_span_keeps_its_own_value_over_its_parents(spans: MemorySpanExporter) -> None:
    with (
        workflow_span("checking", case_id="TB-2026-0007", client_id="lumio"),
        workflow_span("split", case_id="TB-2026-0008", client_id="lumio"),
    ):
        pass
    inner = next(s for s in spans.get_finished_spans() if s.name == g.SPAN_WORKFLOW)
    assert _attrs(inner)[g.LF_SESSION_ID] == "TB-2026-0008"


def test_the_scan_is_a_guardrail_in_langfuse(spans: MemorySpanExporter) -> None:
    with scan_span(file_id="f-1", upload_id="u-1"):
        pass
    assert _attrs(_span(spans, g.SPAN_SCAN))[g.LF_OBSERVATION_TYPE] == "guardrail"


async def test_an_rpc_hop_reaches_langfuse_and_names_a_trace_it_starts(
    spans: MemorySpanExporter,
) -> None:
    from py_common.messaging.rpc import TENANT_HEADER, TRACEPARENT_HEADER, RpcServer

    async def handler(tenant: str, body: bytes) -> bytes:
        return b"{}"

    server = RpcServer(name="search", queue="rpc.search", handler=handler, channel=None)  # type: ignore[arg-type]
    with workflow_span("admin"):
        traceparent = current_traceparent()
    continued = SimpleNamespace(
        headers={TENANT_HEADER: "talentbridge", TRACEPARENT_HEADER: traceparent},
        user_id=None,
        body=b"{}",
    )
    await server.answer(continued)  # type: ignore[arg-type]
    hop = _attrs(_span(spans, "rpc.search process"))
    assert hop[g.LF_OBSERVATION_TYPE] == "span" and g.LF_TRACE_NAME not in hop

    spans.clear()
    fresh = SimpleNamespace(headers={TENANT_HEADER: "talentbridge"}, user_id=None, body=b"{}")
    await server.answer(fresh)  # type: ignore[arg-type]
    root = _span(spans, "rpc.search process")
    assert root.parent is None
    assert _attrs(root)[g.LF_TRACE_NAME] == "search"
