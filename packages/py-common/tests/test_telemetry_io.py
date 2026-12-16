"""Every step shows its input and output in Langfuse (asked for 2026-11-30: "like LangSmith").

A model call shows its whole prompt (system prompt, conversation, tool results) and the tools it
was offered, and its reply with the tool calls it made; a tool call shows its arguments and its
result. Langfuse reads `langfuse.observation.input` / `.output` (JSON) and parses tool
definitions from `{"messages": [...], "tools": [...]}` and tool calls from the assistant
message's `tool_calls` (checked against Langfuse 4.79). Personal data is masked first.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from opentelemetry.sdk.trace import ReadableSpan
from py_common.llm.ledger import META_MODEL, META_PROVIDER, META_ROLE, UsageCallback, model_run
from py_common.telemetry import genai as g
from py_common.telemetry import set_error, set_io, tool_span
from py_common.telemetry.io import chat_input, chat_output, io_json
from py_common.telemetry.testing import MemorySpanExporter, capture_spans

NIC = "199712345678"
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "check_dates",
            "description": "Check a document's dates.",
            "parameters": {"type": "object", "properties": {"document_id": {"type": "string"}}},
        },
    }
]


@pytest.fixture
def spans() -> MemorySpanExporter:
    return capture_spans()


def _span(exporter: MemorySpanExporter, name: str) -> ReadableSpan:
    found = [s for s in exporter.get_finished_spans() if s.name == name]
    assert found, f"no {name} span in {[s.name for s in exporter.get_finished_spans()]}"
    return found[-1]


def _json(span: ReadableSpan, key: str) -> Any:
    return json.loads(str((span.attributes or {})[key]))


def test_a_chat_input_is_the_openai_conversation_with_the_tools_beside_it() -> None:
    messages = [
        SystemMessage("You check onboarding documents."),
        HumanMessage("Check case TB-0001."),
        AIMessage(
            "", tool_calls=[{"name": "check_dates", "args": {"document_id": "d1"}, "id": "c1"}]
        ),
        ToolMessage('{"checks": []}', tool_call_id="c1"),
    ]
    value = chat_input(messages, TOOLS)
    assert value["tools"] == TOOLS
    roles = [m["role"] for m in value["messages"]]
    assert roles == ["system", "user", "assistant", "tool"]
    call = value["messages"][2]["tool_calls"][0]
    assert call["function"]["name"] == "check_dates"
    assert json.loads(call["function"]["arguments"]) == {"document_id": "d1"}  # a JSON string
    assert value["messages"][3]["tool_call_id"] == "c1"
    assert chat_input(messages[:2]) == value["messages"][:2]  # no tools: just the messages


def test_a_reply_keeps_its_text_and_tool_calls_and_its_reasoning_only_when_wanted() -> None:
    reply = AIMessage(
        content=[{"type": "reasoning", "reasoning": "dates first"}, {"type": "text", "text": "ok"}],
        tool_calls=[{"name": "check_dates", "args": {}, "id": "c2"}],
    )
    shown = chat_output(reply)
    assert shown["content"] == "ok" and shown["reasoning"] == "dates first"
    assert shown["tool_calls"][0]["function"]["name"] == "check_dates"
    assert "reasoning" not in chat_output(reply, reasoning=False)


def test_long_values_are_shortened_and_stay_valid_json() -> None:
    text = io_json({"messages": [{"role": "user", "content": "x" * 50_000}]}, max_chars=5_000)
    assert len(text) <= 5_000
    assert json.loads(text)["messages"][0]["content"].endswith("more characters]")


def test_personal_data_is_masked_in_inputs_and_outputs() -> None:
    text = io_json({"messages": [{"role": "user", "content": f"NIC {NIC}"}], "email": "a@b.test"})
    assert NIC not in text and "a@b.test" not in text


async def test_a_model_call_records_its_prompt_tools_parameters_and_reply(
    spans: MemorySpanExporter,
) -> None:
    callback = UsageCallback({})
    run_id = uuid.uuid4()
    with model_run():
        callback.on_chat_model_start(
            {},
            [[SystemMessage("You check onboarding documents."), HumanMessage(f"NIC {NIC}")]],
            run_id=run_id,
            metadata={META_ROLE: "agent", META_PROVIDER: "openai", META_MODEL: "gpt-test"},
            invocation_params={"tools": TOOLS, "temperature": 0, "api_key": "sk-never"},
        )
        reply = AIMessage(
            "", tool_calls=[{"name": "check_dates", "args": {"document_id": "d1"}, "id": "c1"}]
        )
        callback.on_llm_end(LLMResult(generations=[[ChatGeneration(message=reply)]]), run_id=run_id)
    chat = _span(spans, g.SPAN_CHAT)
    shown_in = _json(chat, g.LF_INPUT)
    assert shown_in["messages"][0] == {
        "role": "system",
        "content": "You check onboarding documents.",
    }
    assert NIC not in json.dumps(shown_in)
    assert shown_in["tools"][0]["function"]["name"] == "check_dates"
    assert _json(chat, g.LF_MODEL_PARAMETERS) == {"temperature": 0}  # never the key
    shown_out = _json(chat, g.LF_OUTPUT)
    assert shown_out["tool_calls"][0]["function"]["name"] == "check_dates"


def test_a_tool_span_records_its_full_arguments_and_its_result(spans: MemorySpanExporter) -> None:
    arguments = {"document_id": "d1", "note": "y" * 6_000}
    with tool_span("check_dates", arguments=arguments) as span:
        set_io(span, output={"checks": [{"check": "issue_age", "outcome": "pass"}]})
    tool = _span(spans, g.SPAN_TOOL)
    assert _json(tool, g.LF_INPUT) == arguments  # not cut at 4,000 characters
    assert _json(tool, g.LF_OUTPUT)["checks"][0]["outcome"] == "pass"


def test_a_failed_step_is_an_error_with_its_message(spans: MemorySpanExporter) -> None:
    with tool_span("find_past_placement") as span:
        set_error(span, RuntimeError("database down"))
    attributes = _span(spans, g.SPAN_TOOL).attributes or {}
    assert attributes[g.LF_LEVEL] == "ERROR"
    assert "database down" in str(attributes[g.LF_OUTPUT])


def test_io_capture_can_be_turned_off(
    spans: MemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LANYARD_TRACE_IO", "false")
    with tool_span("check_dates", arguments={"document_id": "d1"}):
        pass
    assert g.LF_INPUT not in (_span(spans, g.SPAN_TOOL).attributes or {})
