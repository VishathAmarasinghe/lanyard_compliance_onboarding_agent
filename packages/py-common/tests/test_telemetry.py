"""Telemetry (SPEC-21): spans and their attributes, masking before export, trace context across
messages, model-call spans and Langfuse's callback handler joining the case's trace."""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.semconv._incubating.attributes import gen_ai_attributes as semconv
from opentelemetry.semconv.schemas import Schemas
from py_common.llm.config import Price
from py_common.llm.fake import ScriptedFakeChatModel
from py_common.llm.ledger import (
    META_MODEL,
    META_PROMPT_NAME,
    META_PROMPT_VERSION,
    META_PROVIDER,
    META_ROLE,
    UsageCallback,
    model_run,
)
from py_common.telemetry import (
    action_span,
    agent_span,
    clean_attributes,
    continue_trace,
    current_trace_id,
    current_traceparent,
    gate_span,
    retrieval_span,
    scan_span,
    set_attributes,
    tool_span,
    trace_id_of,
    workflow_span,
)
from py_common.telemetry import genai as g
from py_common.telemetry.masking import masked_span
from py_common.telemetry.testing import MemorySpanExporter, capture_spans

# Synthetic values only ("SPECIMEN - SYNTHETIC").
NIC_OLD = "912345678V"
NIC_NEW = "199112345678"
PASSPORT = "N1234567"
PHONE = "+94 77 123 4567"
EMAIL = "kasun.perera@example.test"
ACCOUNT = "0012 3456 7890"
DOB = "1991-04-17"


@pytest.fixture
def spans() -> MemorySpanExporter:
    return capture_spans()


def by_name(exporter: MemorySpanExporter, name: str) -> ReadableSpan:
    found = [s for s in exporter.get_finished_spans() if s.name == name]
    assert found, f"no {name} span in {[s.name for s in exporter.get_finished_spans()]}"
    return found[-1]


def exported_text(span: ReadableSpan) -> str:
    parts = [json.dumps(dict(span.attributes or {}), default=str)]
    parts += [json.dumps(dict(e.attributes or {}), default=str) for e in span.events]
    parts.append(span.status.description or "")
    return " ".join(parts)


# ---------------------------------------------------------------------------- conventions


def test_telemetry_genai_keys_match_the_pinned_version() -> None:
    """The keys are those of the pinned GenAI conventions; an upgrade that renames one fails."""
    assert Schemas.V1_44_0.value == g.GENAI_SCHEMA_URL
    pairs = {
        g.GEN_AI_OPERATION_NAME: semconv.GEN_AI_OPERATION_NAME,
        g.GEN_AI_PROVIDER_NAME: semconv.GEN_AI_PROVIDER_NAME,
        g.GEN_AI_REQUEST_MODEL: semconv.GEN_AI_REQUEST_MODEL,
        g.GEN_AI_RESPONSE_MODEL: semconv.GEN_AI_RESPONSE_MODEL,
        g.GEN_AI_USAGE_INPUT_TOKENS: semconv.GEN_AI_USAGE_INPUT_TOKENS,
        g.GEN_AI_USAGE_OUTPUT_TOKENS: semconv.GEN_AI_USAGE_OUTPUT_TOKENS,
        g.GEN_AI_AGENT_NAME: semconv.GEN_AI_AGENT_NAME,
        g.GEN_AI_AGENT_ID: semconv.GEN_AI_AGENT_ID,
        g.GEN_AI_CONVERSATION_ID: semconv.GEN_AI_CONVERSATION_ID,
        g.GEN_AI_TOOL_NAME: semconv.GEN_AI_TOOL_NAME,
        g.GEN_AI_TOOL_CALL_ARGUMENTS: semconv.GEN_AI_TOOL_CALL_ARGUMENTS,
        g.GEN_AI_DATA_SOURCE_ID: semconv.GEN_AI_DATA_SOURCE_ID,
    }
    for ours, pinned in pairs.items():
        assert ours == pinned
    operations = {v.value for v in semconv.GenAiOperationNameValues}
    for op in (g.OP_CHAT, g.OP_INVOKE_AGENT, g.OP_EXECUTE_TOOL, g.OP_RETRIEVAL):
        assert op in operations
    assert g.OP_INVOKE_WORKFLOW in operations


def test_every_section_23_span_has_its_name_and_type(spans: MemorySpanExporter) -> None:
    """R21-1: each helper names its span after the operation and tags its type and attributes."""
    with workflow_span("checking", case_id="TB-2026-0001", client_id="lumio", tenant_id="tb"):
        with agent_span(case_id="TB-2026-0001", client_id="lumio"):
            with tool_span("validate_nic", version="1.0.0", arguments={"document_id": "d1"}):
                pass
            with retrieval_span(client_id="lumio", filters={"country": "LK"}, top_k=5):
                pass
        with gate_span(case_id="TB-2026-0001"):
            pass
    with scan_span(file_id="f1", upload_id="u1"):
        pass
    with action_span("append_sheet_row", idempotency_key="k1", case_id="TB-2026-0001"):
        pass
    names = {s.name for s in spans.get_finished_spans()}
    assert set(g.SPAN_TYPES) - {g.SPAN_CHAT} <= names
    for span in spans.get_finished_spans():
        assert (span.attributes or {})[g.SPAN_TYPE] == span.name
    workflow = by_name(spans, g.SPAN_WORKFLOW).attributes or {}
    assert workflow[g.GEN_AI_OPERATION_NAME] == "invoke_workflow"
    assert workflow[g.LF_SESSION_ID] == "TB-2026-0001"
    assert workflow[g.CLIENT_ID] == "lumio"
    tool = by_name(spans, g.SPAN_TOOL).attributes or {}
    assert tool[g.GEN_AI_TOOL_NAME] == "validate_nic"
    assert json.loads(str(tool[g.GEN_AI_TOOL_CALL_ARGUMENTS])) == {"document_id": "d1"}
    retrieval = by_name(spans, g.SPAN_RETRIEVAL).attributes or {}
    assert json.loads(str(retrieval["lanyard.retrieval.filters"])) == {"country": "LK"}
    assert retrieval["lanyard.retrieval.top_k"] == 5
    # The agent's span is a child of the workflow's, in one trace.
    agent, flow = by_name(spans, g.SPAN_AGENT), by_name(spans, g.SPAN_WORKFLOW)
    assert agent.parent is not None and agent.parent.span_id == flow.context.span_id
    assert agent.context.trace_id == flow.context.trace_id


def test_a_failing_block_records_the_error(spans: MemorySpanExporter) -> None:
    with pytest.raises(RuntimeError), action_span("notify_slack", idempotency_key="k"):
        raise RuntimeError(f"slack refused for {EMAIL}")
    span = by_name(spans, g.SPAN_ACTION)
    assert span.status.status_code is trace.StatusCode.ERROR
    assert EMAIL not in exported_text(span)


def test_clean_attributes_keeps_primitives_and_drops_none() -> None:
    out = clean_attributes(
        {"a": None, "b": 3, "c": ["x", "y"], "d": {"k": "v"}, "e": [{"k": 1}], "f": (1, 2.5)}
    )
    assert out == {"b": 3, "c": ["x", "y"], "d": '{"k": "v"}', "e": '[{"k": 1}]', "f": [1.0, 2.5]}


# ---------------------------------------------------------------------------- masking (R21-3)


def test_a_nic_never_leaves_the_process(spans: MemorySpanExporter) -> None:
    """Acceptance: a fixture containing a NIC produces exported spans without it."""
    with tool_span("read_document", arguments={"text": f"NIC {NIC_OLD} and {NIC_NEW}"}) as span:
        set_attributes(span, {"lanyard.note": f"the NIC {NIC_OLD} was read"})
        span.add_event("reading", {"text": f"NIC {NIC_NEW}"})
    text = exported_text(by_name(spans, g.SPAN_TOOL))
    assert NIC_OLD not in text and NIC_NEW not in text
    assert "[NIC]" in text


def test_a_passport_phone_and_other_personal_data_are_masked(spans: MemorySpanExporter) -> None:
    """R21-3: the same set as `mask()`, here at the first layer, on every exported attribute,
    including values written straight onto the span by a library (no helper involved)."""
    raw = f"{PASSPORT} {PHONE} {EMAIL} {ACCOUNT} born {DOB}"
    with trace.get_tracer("some.library").start_as_current_span("library") as span:
        span.set_attribute("langfuse.observation.input", raw)
        span.set_attribute("free.text", raw)
        span.set_attribute("lanyard.candidate.email", EMAIL)
        span.set_attribute("list.text", [raw, "fine"])
        span.set_status(trace.Status(trace.StatusCode.ERROR, raw))
    exported = by_name(spans, "library")
    text = exported_text(exported)
    for value in (PASSPORT, PHONE, EMAIL, ACCOUNT, DOB):
        assert value not in text, value
    attributes = exported.attributes or {}
    assert attributes["lanyard.candidate.email"] == "[REDACTED]"
    assert "[PASSPORT]" in str(attributes["free.text"])
    assert "[PHONE]" in str(attributes["free.text"])
    assert "***@example.test" in str(attributes["free.text"])


def test_masked_span_keeps_ids_readable() -> None:
    """Case IDs, UUIDs and trace IDs stay as they are, so traces can still be searched."""
    with trace.get_tracer("t").start_as_current_span("ids") as live:
        live.set_attribute("lanyard.case_id", "TB-2026-0001")
        live.set_attribute("lanyard.file_id", "550e8400-e29b-41d4-a716-446655440000")
    exporter = capture_spans()
    with trace.get_tracer("t").start_as_current_span("ids"):
        trace.get_current_span().set_attributes(
            {"lanyard.case_id": "TB-2026-0001", "lanyard.file_id": str(uuid.UUID(int=7))}
        )
    span = masked_span(by_name(exporter, "ids"))
    assert (span.attributes or {})["lanyard.case_id"] == "TB-2026-0001"
    assert (span.attributes or {})["lanyard.file_id"] == str(uuid.UUID(int=7))


# ---------------------------------------------------------------------------- context


def test_traceparent_carries_the_trace_to_the_next_process(spans: MemorySpanExporter) -> None:
    """Commit 2: a producer stamps `traceparent`; the consumer's spans join the same trace."""
    with workflow_span("intake", case_id="TB-2026-0001"):
        traceparent = current_traceparent()
        producer_trace = current_trace_id()
    assert traceparent is not None and trace_id_of(traceparent) == producer_trace
    with continue_trace(traceparent), action_span("save_record", idempotency_key="k2"):
        assert current_trace_id() == producer_trace
    assert by_name(spans, g.SPAN_ACTION).context.trace_id == int(str(producer_trace), 16)


@pytest.mark.parametrize(
    "value", [None, "", "garbage", "00-" + "0" * 32 + "-" + "1" * 16 + "-01", "00-xyz-1-01"]
)
def test_trace_id_of_rejects_malformed_headers(value: str | None) -> None:
    assert trace_id_of(value) is None


def test_continue_trace_without_a_header_starts_fresh(spans: MemorySpanExporter) -> None:
    with continue_trace(None), scan_span(file_id="f", upload_id="u"):
        assert current_trace_id() is not None
    assert by_name(spans, g.SPAN_SCAN).parent is None


# ---------------------------------------------------------------------------- model calls


async def test_each_model_call_is_a_chat_span_with_prompt_and_cost(
    spans: MemorySpanExporter,
) -> None:
    """R21-1: `chat` with snapshot, prompt name and version, tokens and cost, under the
    caller's span, and the run's client on it for cost per client."""
    model = ScriptedFakeChatModel(
        script=[AIMessage(content="ok", usage_metadata=usage(1200, 80))]
    ).with_config(
        callbacks=[
            UsageCallback({"gpt-test-2026-01-01": Price(input=Decimal(2), output=Decimal(8))})
        ],
        metadata={
            META_ROLE: "agent",
            META_PROVIDER: "openai",
            META_MODEL: "gpt-test-2026-01-01",
            META_PROMPT_NAME: "lanyard/agent/system",
            META_PROMPT_VERSION: 4,
        },
    )
    with agent_span(case_id="TB-2026-0001", client_id="lumio"), model_run() as run:
        run.client_id = "lumio"
        await model.ainvoke([HumanMessage(f"NIC {NIC_OLD}")])
    chat, agent = by_name(spans, g.SPAN_CHAT), by_name(spans, g.SPAN_AGENT)
    attributes = chat.attributes or {}
    assert chat.parent is not None and chat.parent.span_id == agent.context.span_id
    assert attributes[g.GEN_AI_OPERATION_NAME] == "chat"
    assert attributes[g.GEN_AI_REQUEST_MODEL] == "gpt-test-2026-01-01"
    assert attributes[g.GEN_AI_PROVIDER_NAME] == "openai"
    assert attributes["lanyard.prompt.name"] == "lanyard/agent/system"
    assert attributes[g.LF_PROMPT_VERSION] == 4
    assert attributes[g.GEN_AI_USAGE_INPUT_TOKENS] == 1200
    assert attributes[g.GEN_AI_USAGE_OUTPUT_TOKENS] == 80
    assert float(str(attributes["lanyard.llm.cost_usd"])) == pytest.approx(0.00304)
    assert attributes[g.CLIENT_ID] == "lumio"


async def test_a_chat_span_gives_langfuse_the_ledgers_usage_and_cost(
    spans: MemorySpanExporter,
) -> None:
    """Langfuse shows what the run was charged: cached input apart, the ledger's cost, so it
    never prices the call itself (it would bill the cached tokens at the full rate)."""
    price = Price(input=Decimal(2), output=Decimal(8), cached_input=Decimal("0.5"))
    model = ScriptedFakeChatModel(
        script=[AIMessage(content="ok", usage_metadata=usage(1200, 80, cache_read=1000))]
    ).with_config(
        callbacks=[UsageCallback({"gpt-test-2026-01-01": price})],
        metadata={META_ROLE: "agent", META_PROVIDER: "openai", META_MODEL: "gpt-test-2026-01-01"},
    )
    with model_run() as run:
        await model.ainvoke([HumanMessage("hello")])
    attributes = by_name(spans, g.SPAN_CHAT).attributes or {}
    details = json.loads(str(attributes[g.LF_USAGE_DETAILS]))
    assert details == {"input": 200, "input_cache_read": 1000, "output": 80}
    assert sum(details.values()) == 1280  # Langfuse's total: input plus output
    cost = json.loads(str(attributes[g.LF_COST_DETAILS]))
    # 200 x 2 + 1000 x 0.5 + 80 x 8 per million.
    assert cost == {"total": pytest.approx(0.00154)}
    assert Decimal(str(cost["total"])) == run.calls[0].cost_usd


def usage(input_tokens: int, output_tokens: int, *, cache_read: int = 0) -> Any:
    out: dict[str, Any] = {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
    }
    if cache_read:
        out["input_token_details"] = {"cache_read": cache_read}
    return out


# ---------------------------------------------------------------------------- Langfuse


def test_langfuse_steps_join_the_case_trace(
    spans: MemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Commit 3: the callback handler's observations are children of `invoke_agent` in the same
    trace and pass the same masking, so nothing reaches Langfuse except through the collector."""
    from langchain_core.runnables import RunnableLambda
    from py_common.telemetry import langfuse as lf

    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    monkeypatch.setenv("LANGFUSE_BASE_URL", "http://127.0.0.1:9")
    provider = trace.get_tracer_provider()
    assert lf.configure_langfuse(provider, environment="test") is not None  # type: ignore[arg-type]
    try:
        handler = lf.langfuse_callback()
        assert handler is not None
        step = RunnableLambda(lambda text: f"read {text}")
        with agent_span(case_id="TB-2026-0001", client_id="lumio"):
            step.invoke(
                f"passport {PASSPORT}",
                config={
                    "callbacks": [handler],
                    "run_name": "lanyard_agent",
                    "metadata": lf.trace_metadata(case_id="TB-2026-0001", client_id="lumio"),
                },
            )
        agent = by_name(spans, g.SPAN_AGENT)
        steps = [
            s
            for s in spans.get_finished_spans()
            if s.instrumentation_scope is not None
            and s.instrumentation_scope.name == "langfuse-sdk"
        ]
        assert steps, "the callback handler produced no observation"
        assert all(s.context.trace_id == agent.context.trace_id for s in steps)
        assert any(s.parent and s.parent.span_id == agent.context.span_id for s in steps)
        assert all(PASSPORT not in exported_text(s) for s in steps)
        assert any(
            (s.attributes or {}).get("session.id") == "TB-2026-0001"
            or (s.attributes or {}).get("langfuse.session.id") == "TB-2026-0001"
            for s in steps
        )
    finally:
        lf.shutdown_langfuse()


def test_scores_are_not_sent_without_langfuse() -> None:
    from py_common.telemetry import langfuse as lf

    lf.shutdown_langfuse()
    assert lf.send_score(name="review.decision", value="approve", trace_id="a" * 32) is False
    assert lf.langfuse_callback() is None


async def test_an_rpc_request_continues_the_callers_trace(spans: MemorySpanExporter) -> None:
    """An admin's test search shows in the API request's trace: the RPC server continues the
    `traceparent` header the client set (ADR-0040)."""
    from types import SimpleNamespace

    from py_common.messaging.rpc import TENANT_HEADER, TRACEPARENT_HEADER, RpcServer

    seen: list[str | None] = []

    async def handler(tenant: str, body: bytes) -> bytes:
        seen.append(current_trace_id())
        return b"{}"

    server = RpcServer(name="search", queue="rpc.search", handler=handler, channel=None)  # type: ignore[arg-type]
    with workflow_span("admin"):
        traceparent = current_traceparent()
    request = SimpleNamespace(
        headers={TENANT_HEADER: "talentbridge", TRACEPARENT_HEADER: traceparent},
        user_id=None,
        body=b"{}",
    )
    assert await server.answer(request) == ("ok", b"{}")  # type: ignore[arg-type]
    assert seen == [trace_id_of(traceparent)]
    assert by_name(spans, "rpc.search process").parent is not None
