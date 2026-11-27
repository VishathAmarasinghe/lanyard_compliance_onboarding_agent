"""`ScriptedFakeChatModel`: replays a scripted list of tool calls, answers and failures.

    fake = ScriptedFakeChatModel(script=[
        tool_call("lookup_rule", {"client": "lumio"}, input_tokens=120, output_tokens=20),
        answer("Ready", input_tokens=200, output_tokens=10),
    ])
    layer = ModelLayer(config, overrides={"gpt-6.1-sol": fake})

Each step is an `AIMessage` (returned as is, with scripted usage), an exception (raised, for
example `provider_error(503)`), or a callable that receives the messages and returns either.
IDs are numbered per model, so a script gives the same transcript on every run. Real model
calls happen only in `make eval` (rules 5); every other test drives agents with this model.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import anthropic
import httpx2
import openai
from langchain_core.callbacks import (
    AsyncCallbackManagerForLLMRun,
    CallbackManagerForLLMRun,
)
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.messages.ai import InputTokenDetails, UsageMetadata
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field, PrivateAttr

Step = AIMessage | BaseException | Callable[[list[BaseMessage]], "AIMessage | BaseException"]


class ScriptExhausted(AssertionError):  # noqa: N818 - reads as a test failure
    """The model was called more times than the script has steps."""


@dataclass(frozen=True)
class FakeCall:
    """One call the fake received: the messages and the bound kwargs (tools, tool_choice...)."""

    messages: list[BaseMessage]
    kwargs: dict[str, Any]


@dataclass
class _ScriptState:
    cursor: int = 0
    calls: list[FakeCall] = field(default_factory=list)


class ScriptedFakeChatModel(BaseChatModel):
    """A deterministic chat model for tests."""

    script: list[Any] = Field(default_factory=list)
    model_name: str = "scripted-fake"
    _state: _ScriptState = PrivateAttr(default_factory=_ScriptState)

    @property
    def _llm_type(self) -> str:
        return "scripted-fake"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        return {"model_name": self.model_name}

    @property
    def calls(self) -> list[FakeCall]:
        return self._state.calls

    @property
    def remaining(self) -> int:
        return len(self.script) - self._state.cursor

    def bind_tools(
        self,
        tools: Sequence[Any],
        *,
        tool_choice: Any = None,
        **kwargs: Any,
    ) -> Runnable[LanguageModelInput, AIMessage]:
        formatted = [convert_to_openai_tool(tool) for tool in tools]
        return self.bind(tools=formatted, tool_choice=tool_choice, **kwargs)

    def _next(self, messages: list[BaseMessage], kwargs: dict[str, Any]) -> ChatResult:
        state = self._state
        state.calls.append(FakeCall(messages=list(messages), kwargs=dict(kwargs)))
        if state.cursor >= len(self.script):
            raise ScriptExhausted(
                f"{self.model_name} was called {len(state.calls)} times; "
                f"the script has {len(self.script)} steps"
            )
        step = self.script[state.cursor]
        state.cursor += 1
        result = step(list(messages)) if callable(step) else step
        if isinstance(result, BaseException):
            raise result
        if not isinstance(result, AIMessage):
            raise TypeError(f"script step {state.cursor} returned {type(result).__name__}")
        message = result.model_copy(deep=True)
        if message.id is None:
            message.id = f"{self.model_name}-{state.cursor}"
        message.response_metadata = {"model_name": self.model_name, **message.response_metadata}
        return ChatResult(
            generations=[ChatGeneration(message=message)],
            llm_output={"model_name": self.model_name},
        )

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        return self._next(messages, kwargs)

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        return self._next(messages, kwargs)


# --------------------------------------------------------------------------------- step builders


def _usage(input_tokens: int, output_tokens: int, cache_read: int) -> UsageMetadata | None:
    if not (input_tokens or output_tokens or cache_read):
        return None
    usage = UsageMetadata(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=input_tokens + output_tokens,
    )
    if cache_read:
        usage["input_token_details"] = InputTokenDetails(cache_read=cache_read)
    return usage


def answer(
    text: str, *, input_tokens: int = 0, output_tokens: int = 0, cache_read: int = 0
) -> AIMessage:
    """A final text answer with scripted usage."""
    return AIMessage(content=text, usage_metadata=_usage(input_tokens, output_tokens, cache_read))


def tool_call(
    name: str,
    args: dict[str, Any],
    *,
    call_id: str | None = None,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read: int = 0,
) -> AIMessage:
    """A turn that calls one tool. The ID defaults to a stable hash of the name and args."""
    digest = hashlib.sha256(json.dumps([name, args], sort_keys=True, default=str).encode())
    ident = call_id or f"call_{name}_{digest.hexdigest()[:8]}"
    return AIMessage(
        content="",
        tool_calls=[{"name": name, "args": args, "id": ident, "type": "tool_call"}],
        usage_metadata=_usage(input_tokens, output_tokens, cache_read),
    )


def refusal(category: str | None = None, *, input_tokens: int = 0) -> AIMessage:
    """A response the provider marked as a refusal (Anthropic's `stop_reason: refusal`)."""
    return AIMessage(
        content="",
        response_metadata={
            "stop_reason": "refusal",
            "stop_details": {"type": "refusal", "category": category},
        },
        usage_metadata=_usage(input_tokens, 0, 0),
    )


def provider_error(status: int = 503, provider: str = "openai") -> Exception:
    """The SDK error a provider raises for an HTTP status (503 by default)."""
    url = (
        "https://api.openai.com/v1/chat/completions"
        if provider == "openai"
        else "https://api.anthropic.com/v1/messages"
    )
    response = httpx2.Response(status, request=httpx2.Request("POST", url))
    message = f"simulated {status}"
    if provider == "openai":
        openai_errors: dict[int, type[openai.APIStatusError]] = {
            400: openai.BadRequestError,
            429: openai.RateLimitError,
        }
        cls = openai_errors.get(
            status, openai.InternalServerError if status >= 500 else openai.APIStatusError
        )
        return cls(message, response=response, body=None)
    anthropic_errors: dict[int, type[anthropic.APIStatusError]] = {
        400: anthropic.BadRequestError,
        429: anthropic.RateLimitError,
    }
    acls = anthropic_errors.get(
        status, anthropic.InternalServerError if status >= 500 else anthropic.APIStatusError
    )
    return acls(message, response=response, body=None)
