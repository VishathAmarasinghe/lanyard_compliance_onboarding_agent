"""Inputs and outputs of observations, for Langfuse (the LangSmith-style view of each step).

Langfuse shows a step's input and output from `langfuse.observation.input` and
`langfuse.observation.output`, JSON strings it reads before any other convention. Without them
every step shows "undefined". With them a model call shows its full prompt (system prompt,
conversation, tool results) and the tools it was offered, and its reply with the tool calls it
made; a tool call shows its arguments and its result.

    set_io(span, input=chat_input(messages, tools), output=chat_output(message))
    set_io(span, output=result.model_dump(mode="json"))

Personal data is masked first (`mask_value`: identity, passport and bank numbers, dates of
birth, emails, phones; sensitive keys redacted), and the collector masks again before anything
leaves the app VM. Long text is shortened string by string, so the JSON stays valid and the
view stays readable. `LANYARD_TRACE_IO=false` turns capture off; `LANYARD_TRACE_IO_MAX_CHARS`
caps one value (default 200,000 characters).
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping, Sequence
from typing import Any

from opentelemetry.trace import Span

from py_common.masking import mask_value
from py_common.telemetry import genai as g

log = logging.getLogger(__name__)

_UNSET: Any = object()
DEFAULT_MAX_CHARS = 200_000
_MIN_STRING = 500


def trace_io_enabled() -> bool:
    return os.environ.get("LANYARD_TRACE_IO", "true").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


def max_io_chars() -> int:
    try:
        return max(1_000, int(os.environ.get("LANYARD_TRACE_IO_MAX_CHARS", DEFAULT_MAX_CHARS)))
    except ValueError:
        return DEFAULT_MAX_CHARS


def _shorten(value: Any, limit: int) -> Any:
    """Every string in `value` cut to `limit` characters, with a note of how much was cut."""
    if isinstance(value, str):
        if len(value) <= limit:
            return value
        return value[:limit] + f" …[{len(value) - limit} more characters]"
    if isinstance(value, Mapping):
        return {key: _shorten(item, limit) for key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        return [_shorten(item, limit) for item in value]
    return value


def io_json(value: Any, *, max_chars: int | None = None) -> str:
    """`value` masked and written as JSON no longer than `max_chars`, still valid JSON."""
    cap = max_chars or max_io_chars()
    masked = mask_value(value)
    text = json.dumps(masked, default=str, ensure_ascii=False)
    limit = cap
    while len(text) > cap and limit > _MIN_STRING:
        limit = max(_MIN_STRING, limit // 2)
        text = json.dumps(_shorten(masked, limit), default=str, ensure_ascii=False)
    if len(text) > cap:  # many short strings: fall back to a cut string, clearly marked
        text = json.dumps(text[: cap - 100] + " …[truncated]", ensure_ascii=False)
    return text


def set_io(span: Span, *, input: Any = _UNSET, output: Any = _UNSET) -> None:
    """Set an observation's input and/or output (None values are skipped); never raises."""
    if not span.is_recording() or not trace_io_enabled():
        return
    try:
        if input is not _UNSET and input is not None:
            span.set_attribute(g.LF_INPUT, io_json(input))
        if output is not _UNSET and output is not None:
            span.set_attribute(g.LF_OUTPUT, io_json(output))
    except Exception:  # telemetry must never break the work it describes
        log.warning("could not record a span's input or output", exc_info=True)


def set_error(span: Span, error: BaseException) -> None:
    """Mark the observation as failed in Langfuse, with the error as its output."""
    if not span.is_recording():
        return
    message = f"{type(error).__name__}: {error}"
    span.set_attribute(g.LF_LEVEL, "ERROR")
    span.set_attribute(g.LF_STATUS_MESSAGE, io_json(message, max_chars=2_000).strip('"'))
    set_io(span, output={"error": message})


# ------------------------------------------------------------------------------ model calls


def _text_of(content: Any) -> tuple[str, str]:
    """(visible text, reasoning text) of an OpenAI-format content value."""
    if isinstance(content, str):
        return content, ""
    visible, reasoning = [], []
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, Mapping):
            continue
        kind = block.get("type")
        if kind == "text":
            visible.append(str(block.get("text", "")))
        elif kind in {"reasoning", "thinking"}:
            reasoning.append(str(block.get("reasoning") or block.get("thinking") or ""))
            for part in block.get("summary") or []:
                if isinstance(part, Mapping) and part.get("text"):
                    reasoning.append(str(part["text"]))
    return "\n".join(t for t in visible if t), "\n".join(t for t in reasoning if t)


def _flatten(message: Mapping[str, Any], *, reasoning: bool) -> dict[str, Any]:
    """An OpenAI-format message with its content as plain text (how Langfuse renders a chat),
    and the model's reasoning, if any and if wanted, under `reasoning`."""
    out = dict(message)
    text, thought = _text_of(message.get("content"))
    if not isinstance(message.get("content"), str):
        out["content"] = text
    if reasoning and thought:
        out["reasoning"] = thought
    return out


def _openai(messages: Any) -> Any:
    from langchain_core.messages import convert_to_openai_messages

    return convert_to_openai_messages(messages)


def chat_input(
    messages: Sequence[Any], tools: Sequence[Any] | None = None, *, reasoning: bool = True
) -> Any:
    """A model call's input as Langfuse renders it: the messages in OpenAI chat format (system
    prompt first, tool results as `tool` messages) and, when the model was offered tools, their
    definitions beside them, so the view lists the tools and the calls link to them."""
    try:
        converted = [_flatten(m, reasoning=reasoning) for m in _openai(list(messages))]
    except Exception:
        converted = [{"role": "user", "content": str(m)} for m in messages]
    if tools:
        return {"messages": converted, "tools": list(tools)}
    return converted


def chat_output(message: Any, *, reasoning: bool = True) -> Any:
    """A model call's reply: the assistant message, its text and its `tool_calls` (arguments as
    JSON strings), which Langfuse shows as tool-call cards."""
    if message is None:
        return None
    try:
        return _flatten(_openai(message), reasoning=reasoning)
    except Exception:
        return {"role": "assistant", "content": str(getattr(message, "content", message))}


MODEL_PARAMETER_KEYS = frozenset(
    {
        "temperature",
        "top_p",
        "max_tokens",
        "max_completion_tokens",
        "max_output_tokens",
        "reasoning_effort",
        "reasoning",
        "tool_choice",
        "parallel_tool_calls",
        "seed",
        "stop",
        "service_tier",
    }
)


def model_parameters(invocation: Mapping[str, Any] | None) -> str | None:
    """The request's sampling settings as Langfuse's model parameters (never keys or URLs)."""
    if not invocation:
        return None
    chosen = {k: v for k, v in invocation.items() if k in MODEL_PARAMETER_KEYS and v is not None}
    return json.dumps(chosen, default=str) if chosen else None
