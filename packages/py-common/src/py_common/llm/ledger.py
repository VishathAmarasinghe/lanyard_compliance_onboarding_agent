"""Usage, cost and the degraded flag for one run (SPEC-10 R10-2, R10-3; architecture section 13).

    with model_run() as run:
        await agent.ainvoke(...)
    run.degraded        # True if any call used a fallback model
    run.cost_summary()  # lanyard_contracts.case.CostSummary for agent_runs and the case view

`UsageCallback` is attached to every chat model the factory builds. On each finished call it
records role, provider, snapshot, prompt name and version (when the caller passes them in the
run config's metadata), tokens, cost and latency, and adds them to the current run. The run is a
context variable, so concurrent runs in one process never mix their totals. Content never
reaches the ledger or the log line, only counts.

Each call is also a `chat` span (architecture section 23: snapshot, prompt name and version,
tokens, cost, latency) under the caller's current span, and adds to the cost and token metrics
behind the dashboard's cost per client (SPEC-21 R21-1, R21-2).
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from lanyard_contracts.case import CostSummary
from opentelemetry.trace import Span, SpanKind, Status, StatusCode

from py_common.llm.config import Price
from py_common.telemetry import genai as g
from py_common.telemetry import metrics as m
from py_common.telemetry.io import chat_input, chat_output, model_parameters, set_error, set_io
from py_common.telemetry.spans import clean_attributes, tracer

log = logging.getLogger(__name__)

_MILLION = Decimal(1_000_000)
_COST_PLACES = Decimal("0.000001")

# Metadata keys the factory stamps on every model it builds.
META_ROLE = "lanyard_role"
META_PROVIDER = "lanyard_provider"
META_MODEL = "lanyard_model"
META_ATTEMPT = "lanyard_attempt"  # "primary" or "fallback"
META_PROMPT_NAME = "prompt_name"
META_PROMPT_VERSION = "prompt_version"


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens


def usage_of(message: BaseMessage) -> TokenUsage:
    """Token counts from a LangChain message (`usage_metadata`, provider-neutral)."""
    usage = getattr(message, "usage_metadata", None)
    if not usage:
        return TokenUsage()
    details = usage.get("input_token_details") or {}
    return TokenUsage(
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
        cache_read_tokens=int(details.get("cache_read") or 0),
        # langchain-anthropic moves cache writes to the per-TTL keys when Anthropic reports them,
        # leaving `cache_creation` at 0; sum every form. (We cache with the 5-minute TTL.)
        cache_write_tokens=sum(
            int(details.get(key) or 0)
            for key in ("cache_creation", "ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens")
        ),
    )


def _or(value: Decimal | None, default: Decimal) -> Decimal:
    return value if value is not None else default


def split_input(usage: TokenUsage) -> tuple[int, int, int]:
    """(fresh, cache read, cache write): `input_tokens` includes both cache forms (LangChain)."""
    cache_read = min(usage.cache_read_tokens, usage.input_tokens)
    cache_write = min(usage.cache_write_tokens, usage.input_tokens - cache_read)
    return usage.input_tokens - cache_read - cache_write, cache_read, cache_write


def cost_of(usage: TokenUsage, price: Price) -> Decimal:
    """USD for one call."""
    fresh, cache_read, cache_write = split_input(usage)
    total = (
        Decimal(fresh) * price.input
        + Decimal(cache_read) * _or(price.cached_input, price.input)
        + Decimal(cache_write) * _or(price.cache_write, price.input)
        + Decimal(usage.output_tokens) * price.output
    )
    return (total / _MILLION).quantize(_COST_PLACES)


@dataclass(frozen=True)
class ModelCall:
    """One finished model call, as it is added to the run."""

    role: str | None
    provider: str | None
    model: str | None
    attempt: str | None
    prompt_name: str | None
    prompt_version: int | None
    usage: TokenUsage
    cost_usd: Decimal
    latency_ms: int

    @property
    def degraded(self) -> bool:
        return self.attempt == "fallback"


@dataclass
class RunLedger:
    """Everything the model layer learned during one run."""

    calls: list[ModelCall] = field(default_factory=list)
    degraded_reasons: list[str] = field(default_factory=list)
    snapshots: dict[str, str] = field(default_factory=dict)
    prompt_versions: dict[str, int] = field(default_factory=dict)
    client_id: str | None = None

    @property
    def degraded(self) -> bool:
        return bool(self.degraded_reasons) or any(call.degraded for call in self.calls)

    def mark_degraded(self, reason: str) -> None:
        if reason not in self.degraded_reasons:
            self.degraded_reasons.append(reason)

    def add(self, call: ModelCall) -> None:
        self.calls.append(call)
        if call.role and call.model:
            self.snapshots[call.role] = call.model
        if call.prompt_name and call.prompt_version is not None:
            self.prompt_versions[call.prompt_name] = call.prompt_version

    @property
    def tokens_in(self) -> int:
        return sum(call.usage.input_tokens for call in self.calls)

    @property
    def tokens_out(self) -> int:
        return sum(call.usage.output_tokens for call in self.calls)

    @property
    def cost_usd(self) -> Decimal:
        return sum((call.cost_usd for call in self.calls), Decimal(0))

    def cost_summary(self, *, tool_calls: int = 0, duration_ms: int = 0) -> CostSummary:
        return CostSummary(
            model_calls=len(self.calls),
            tool_calls=tool_calls,
            tokens_in=self.tokens_in,
            tokens_out=self.tokens_out,
            cost_usd=format(self.cost_usd.quantize(_COST_PLACES), "f"),
            duration_ms=duration_ms,
        )


_current: ContextVar[RunLedger | None] = ContextVar("lanyard_model_run", default=None)


@contextmanager
def model_run(ledger: RunLedger | None = None) -> Iterator[RunLedger]:
    """Collect every model call inside the block into one ledger."""
    run = ledger if ledger is not None else RunLedger()
    token = _current.set(run)
    try:
        yield run
    finally:
        _current.reset(token)


def current_run() -> RunLedger | None:
    return _current.get()


def mark_degraded(reason: str) -> None:
    """Mark the current run degraded (a fallback model or prompt was used)."""
    run = _current.get()
    if run is not None:
        run.mark_degraded(reason)
    else:
        log.warning("degraded outside a model run", extra={"reason": reason})


@dataclass
class _Started:
    at: float
    metadata: Mapping[str, Any]
    run: RunLedger | None
    span: Span | None = None


def _start_chat_span(metadata: Mapping[str, Any], run: RunLedger | None) -> Span:
    """A `chat` span under the caller's current span; ended by `on_llm_end` or `on_llm_error`."""
    version = _as_version(metadata.get(META_PROMPT_VERSION))
    attributes = {
        g.SPAN_TYPE: g.SPAN_CHAT,
        g.GEN_AI_OPERATION_NAME: g.OP_CHAT,
        g.GEN_AI_PROVIDER_NAME: metadata.get(META_PROVIDER),
        g.GEN_AI_REQUEST_MODEL: metadata.get(META_MODEL),
        "lanyard.llm.role": metadata.get(META_ROLE),
        "lanyard.llm.attempt": metadata.get(META_ATTEMPT),
        "lanyard.prompt.name": metadata.get(META_PROMPT_NAME),
        "lanyard.prompt.version": version,
        g.LF_PROMPT_NAME: metadata.get(META_PROMPT_NAME),
        g.LF_PROMPT_VERSION: version,
        g.CLIENT_ID: run.client_id if run is not None else None,
    }
    return tracer("lanyard.llm").start_span(
        g.SPAN_CHAT, kind=SpanKind.CLIENT, attributes=clean_attributes(attributes)
    )


class UsageCallback(BaseCallbackHandler):
    """Records tokens, cost and latency of each chat-model call into the current run."""

    # Inline, so the context variable that holds the run is the caller's.
    run_inline = True
    raise_error = False

    def __init__(self, prices: Mapping[str, Price]) -> None:
        self._prices = dict(prices)
        self._started: dict[UUID, _Started] = {}

    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        *,
        run_id: UUID,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        meta, run = dict(metadata or {}), _current.get()
        span = _start_chat_span(meta, run)
        invocation = kwargs.get("invocation_params") or {}
        # The whole prompt as the model saw it (system prompt, conversation, tool results) and
        # the tools it was offered: the LangSmith-style view of the call (masked first).
        set_io(
            span,
            input=chat_input(
                messages[0] if messages else [],
                invocation.get("tools"),
                reasoning=_trace_thoughts(),
            ),
        )
        parameters = model_parameters(invocation)
        if parameters and span.is_recording():
            span.set_attribute(g.LF_MODEL_PARAMETERS, parameters)
        self._started[run_id] = _Started(time.monotonic(), meta, run, span)

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        started = self._started.pop(run_id, None)
        if started is None:
            return
        message = _first_message(response)
        usage = usage_of(message) if message is not None else TokenUsage()
        meta = started.metadata
        model = meta.get(META_MODEL)
        price = self._prices.get(model) if isinstance(model, str) else None
        version = meta.get(META_PROMPT_VERSION)
        call = ModelCall(
            role=meta.get(META_ROLE),
            provider=meta.get(META_PROVIDER),
            model=model,
            attempt=meta.get(META_ATTEMPT),
            prompt_name=meta.get(META_PROMPT_NAME),
            prompt_version=_as_version(version),
            usage=usage,
            cost_usd=cost_of(usage, price) if price is not None else Decimal(0),
            latency_ms=int((time.monotonic() - started.at) * 1000),
        )
        if started.run is not None:
            started.run.add(call)
        _finish_chat(started, call, message)
        log.info(
            "model call",
            extra={
                "role": call.role,
                "provider": call.provider,
                "model": call.model,
                "attempt": call.attempt,
                "prompt_name": call.prompt_name,
                "prompt_version": call.prompt_version,
                "tokens_in": usage.input_tokens,
                "tokens_out": usage.output_tokens,
                "cache_read_tokens": usage.cache_read_tokens,
                "cost_usd": str(call.cost_usd),
                "latency_ms": call.latency_ms,
            },
        )

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        started = self._started.pop(run_id, None)
        if started is not None and started.span is not None:
            started.span.record_exception(error)
            started.span.set_status(Status(StatusCode.ERROR, type(error).__name__))
            set_error(started.span, error)
            started.span.end()


def _finish_chat(started: _Started, call: ModelCall, message: AIMessage | None) -> None:
    labels = {
        "role": call.role or "unknown",
        "provider": call.provider or "unknown",
        "model": call.model or "unknown",
        "attempt": call.attempt or "primary",
        "client_id": (started.run.client_id if started.run else None) or "none",
    }
    m.llm_calls.add(1, labels)
    m.llm_tokens.add(call.usage.input_tokens, {**labels, "direction": "input"})
    m.llm_tokens.add(call.usage.output_tokens, {**labels, "direction": "output"})
    m.llm_cost.add(float(call.cost_usd), labels)
    span = started.span
    if span is None:
        return
    response_model = None
    if message is not None:
        response_model = (message.response_metadata or {}).get("model_name") or (
            message.response_metadata or {}
        ).get("model")
    span.set_attributes(
        clean_attributes(
            {
                g.GEN_AI_RESPONSE_MODEL: response_model,
                g.GEN_AI_USAGE_INPUT_TOKENS: call.usage.input_tokens,
                g.GEN_AI_USAGE_OUTPUT_TOKENS: call.usage.output_tokens,
                "lanyard.llm.cache_read_tokens": call.usage.cache_read_tokens,
                "lanyard.llm.cost_usd": float(call.cost_usd),
                "lanyard.llm.latency_ms": call.latency_ms,
                # The ledger's own numbers, so Langfuse shows what the run was charged.
                g.LF_USAGE_DETAILS: json.dumps(_usage_details(call.usage)),
                g.LF_COST_DETAILS: json.dumps({"total": float(call.cost_usd)}),
            }
        )
    )
    # The reply as the model gave it: text, tool calls (as Langfuse's tool-call cards) and, with
    # AGENT_TRACE_THOUGHTS on, the reasoning beside it (SPEC-33).
    set_io(span, output=chat_output(message, reasoning=_trace_thoughts()))
    span.end()


def _trace_thoughts() -> bool:
    return os.environ.get("AGENT_TRACE_THOUGHTS", "true").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


def _usage_details(usage: TokenUsage) -> dict[str, int]:
    """Langfuse usage keys; it sums them for the total, which is the call's input plus output."""
    fresh, cache_read, cache_write = split_input(usage)
    details = {"input": fresh, "output": usage.output_tokens}
    if cache_read:
        details["input_cache_read"] = cache_read
    if cache_write:
        details["input_cache_creation"] = cache_write
    return details


def _as_version(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _first_message(response: LLMResult) -> AIMessage | None:
    for generations in response.generations:
        for generation in generations:
            if isinstance(generation, ChatGeneration) and isinstance(generation.message, AIMessage):
                return generation.message
    return None
