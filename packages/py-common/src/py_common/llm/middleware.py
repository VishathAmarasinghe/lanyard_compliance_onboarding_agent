"""Agent middleware that gives every role retry, fallback, refusal handling, provider request rules,
prompt caching and the shared rate limit (architecture section 13, SPEC-10 R10-3, R10-4, R10-6).

The factory stacks them outermost first:

    RoleFallbackMiddleware      infrastructure errors only -> next provider; degraded; breaker
      RefusalGuardMiddleware    a refusal raises ModelRefused, so it is never retried or fallen back
        ProviderRulesMiddleware Anthropic: no sampling params, no forced tool_choice, no prefill
          AnthropicPromptCachingMiddleware   cache_control after the system prompt and tools
            ModelRetryMiddleware             backoff and jitter on infrastructure errors
              RateLimitMiddleware            shared token bucket per provider and model

Everything inside the fallback runs again for the fallback model, so the fallback request gets
its own rules, cache breakpoints, retries and rate limit.

LangChain's own `ModelFallbackMiddleware` falls back on every exception, including schema
failures and refusals; that is the answer shopping section 13 rules out, so the fallback here
is our own.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from types import UnionType
from typing import Any, NotRequired

from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    ExtendedModelResponse,
    ModelRequest,
    ModelResponse,
)
from langchain.agents.structured_output import (
    ProviderStrategy,
    StructuredOutputValidationError,
    ToolStrategy,
)
from langchain_core.exceptions import ModelRefusalError
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langgraph.errors import GraphBubbleUp
from langgraph.types import Command

from py_common.llm.breaker import CircuitBreaker, breaker_key
from py_common.llm.errors import (
    FailedAttempt,
    ModelRefused,
    ModelRequestInvalid,
    ModelUnavailable,
    is_infrastructure_error,
)
from py_common.llm.ledger import (
    META_MODEL,
    META_PROVIDER,
    META_ROLE,
    mark_degraded,
    usage_of,
)
from py_common.llm.limiter import ProviderRateLimiter, estimate_tokens

log = logging.getLogger(__name__)

META_MAX_TOKENS = "lanyard_max_tokens"
META_ACCEPTS_TEMPERATURE = "lanyard_accepts_temperature"

_SAMPLING = ("temperature", "top_p", "top_k")
_ANTHROPIC_LLM_TYPES = frozenset({"anthropic-chat"})

Handler = Callable[[ModelRequest[Any]], ModelResponse[Any]]
AsyncHandler = Callable[[ModelRequest[Any]], Awaitable[ModelResponse[Any]]]


def _meta(model: BaseChatModel) -> dict[str, Any]:
    return dict(getattr(model, "metadata", None) or {})


def provider_of(model: BaseChatModel) -> str | None:
    """The provider the factory stamped on a model; falls back to the model's LangChain type."""
    provider = _meta(model).get(META_PROVIDER)
    if isinstance(provider, str):
        return provider
    if getattr(model, "_llm_type", None) in _ANTHROPIC_LLM_TYPES:
        return "anthropic"
    return None


def _label(model: BaseChatModel) -> tuple[str, str]:
    meta = _meta(model)
    return str(meta.get(META_PROVIDER, "unknown")), str(meta.get(META_MODEL, "unknown"))


# --------------------------------------------------------------------------------- fallback


class DegradedState(AgentState[Any]):
    """Agent state key set when any model call in the run used a fallback model."""

    model_degraded: NotRequired[bool]


class RoleFallbackMiddleware(AgentMiddleware[DegradedState, Any, Any]):
    """Primary first; on an infrastructure error (after retries) the fallback, marked degraded.

    Any other error (schema validation, refusal, bad request) propagates unchanged: it is not
    the primary's availability that failed. When every model fails, raises `ModelUnavailable`.
    With a circuit breaker, an open breaker skips the primary for its cool-down (async only;
    Lanyard's workers are async).
    """

    state_schema = DegradedState

    def __init__(
        self,
        *,
        role: str,
        fallbacks: Sequence[BaseChatModel],
        breaker: CircuitBreaker | None = None,
    ) -> None:
        super().__init__()
        self.role = role
        self.fallbacks = list(fallbacks)
        self.breaker = breaker
        self.tools = []

    @property
    def name(self) -> str:
        return f"RoleFallbackMiddleware[{self.role}]"

    def _switching(self, reason: str) -> None:
        # Degraded as soon as a fallback is tried, whether or not it then succeeds.
        mark_degraded(reason)
        log.warning("model fallback used", extra={"role": self.role, "reason": reason})

    @staticmethod
    def _degraded(response: ModelResponse[Any]) -> ExtendedModelResponse[Any]:
        return ExtendedModelResponse(
            model_response=response, command=Command(update={"model_degraded": True})
        )

    def _attempt(self, model: BaseChatModel, exc: BaseException) -> FailedAttempt:
        provider, name = _label(model)
        return FailedAttempt(provider=provider, model=name, error=type(exc).__name__)

    def wrap_model_call(
        self, request: ModelRequest[Any], handler: Handler
    ) -> ModelResponse[Any] | ExtendedModelResponse[Any]:
        failures: list[FailedAttempt] = []
        last: BaseException
        try:
            return handler(request)
        except GraphBubbleUp:
            raise
        except Exception as exc:
            if not is_infrastructure_error(exc):
                raise
            failures.append(self._attempt(request.model, exc))
            last = exc
        self._switching(f"{self.role}: primary failed ({failures[0].error})")
        for model in self.fallbacks:
            try:
                return self._degraded(handler(request.override(model=model)))
            except GraphBubbleUp:
                raise
            except Exception as exc:
                if not is_infrastructure_error(exc):
                    raise
                failures.append(self._attempt(model, exc))
                last = exc
        raise ModelUnavailable(self.role, failures) from last

    async def awrap_model_call(
        self, request: ModelRequest[Any], handler: AsyncHandler
    ) -> ModelResponse[Any] | ExtendedModelResponse[Any]:
        failures: list[FailedAttempt] = []
        last: BaseException | None = None
        key = breaker_key(*_label(request.model))
        skip_primary = self.breaker is not None and await self.breaker.is_open(key)
        if skip_primary:
            reason = f"{self.role}: circuit open for {key}"
        else:
            try:
                response = await handler(request)
            except GraphBubbleUp:
                raise
            except Exception as exc:
                if not is_infrastructure_error(exc):
                    if self.breaker is not None:
                        await self.breaker.record(key, ok=True)  # the provider answered
                    raise
                failures.append(self._attempt(request.model, exc))
                last = exc
                if self.breaker is not None and await self.breaker.record(key, ok=False):
                    log.warning("circuit opened", extra={"role": self.role, "breaker": key})
                reason = f"{self.role}: primary failed ({failures[0].error})"
            else:
                if self.breaker is not None:
                    await self.breaker.record(key, ok=True)
                return response
        self._switching(reason)
        for model in self.fallbacks:
            try:
                return self._degraded(await handler(request.override(model=model)))
            except GraphBubbleUp:
                raise
            except Exception as exc:
                if not is_infrastructure_error(exc):
                    raise
                failures.append(self._attempt(model, exc))
                last = exc
        raise ModelUnavailable(self.role, failures) from last


# --------------------------------------------------------------------------------- refusals


def refusal_category(message: BaseMessage) -> tuple[bool, str | None]:
    """Whether a response is a refusal, and its category when the provider gives one."""
    meta = getattr(message, "response_metadata", None) or {}
    if meta.get("stop_reason") == "refusal":
        details = meta.get("stop_details") or {}
        return True, details.get("category") if isinstance(details, dict) else None
    if (getattr(message, "additional_kwargs", None) or {}).get("refusal"):
        return True, None
    try:
        blocks = message.content_blocks
    except Exception:  # an unusual content shape is not a refusal
        return False, None
    for block in blocks:
        if block.get("type") == "refusal":
            extras = block.get("extras") or {}
            return True, extras.get("category") if isinstance(extras, dict) else None
    return False, None


class RefusalGuardMiddleware(AgentMiddleware[AgentState[Any], Any, Any]):
    """A refusal raises `ModelRefused`; the case goes to Needs review (Arch section 13)."""

    def __init__(self, *, role: str) -> None:
        super().__init__()
        self.role = role
        self.tools = []

    @property
    def name(self) -> str:
        return f"RefusalGuardMiddleware[{self.role}]"

    def _refused(self, model: BaseChatModel, category: str | None) -> ModelRefused:
        provider, name = _label(model)
        return ModelRefused(self.role, provider, name, category)

    def _check(self, request: ModelRequest[Any], response: ModelResponse[Any]) -> None:
        for message in response.result:
            refused, category = refusal_category(message)
            if refused:
                raise self._refused(request.model, category)

    def _translate(self, request: ModelRequest[Any], exc: Exception) -> Exception:
        if isinstance(exc, ModelRefusalError):
            return self._refused(request.model, None)
        if isinstance(exc, StructuredOutputValidationError):
            refused, category = refusal_category(exc.ai_message)
            if refused:
                return self._refused(request.model, category)
        return exc

    def wrap_model_call(self, request: ModelRequest[Any], handler: Handler) -> ModelResponse[Any]:
        try:
            response = handler(request)
        except (ModelRefusalError, StructuredOutputValidationError) as exc:
            raise self._translate(request, exc) from exc
        self._check(request, response)
        return response

    async def awrap_model_call(
        self, request: ModelRequest[Any], handler: AsyncHandler
    ) -> ModelResponse[Any]:
        try:
            response = await handler(request)
        except (ModelRefusalError, StructuredOutputValidationError) as exc:
            raise self._translate(request, exc) from exc
        self._check(request, response)
        return response


# --------------------------------------------------------------------------------- provider rules


def _forced(tool_choice: Any) -> bool:
    if tool_choice is None:
        return False
    if isinstance(tool_choice, str):
        return tool_choice not in ("auto", "none")
    if isinstance(tool_choice, dict):
        return tool_choice.get("type") not in ("auto", "none")
    return True


def apply_provider_rules(request: ModelRequest[Any]) -> ModelRequest[Any]:
    """Make a request valid for the model it is about to go to (SPEC-10 R10-6).

    - No `temperature`, `top_p` or `top_k` on Anthropic, or on a model that rejects them.
    - Anthropic: no forced `tool_choice` (`any`, `required` or a named tool) -> `auto`; a
      `ToolStrategy` response format (which forces a tool) -> `ProviderStrategy`, so the schema
      goes in `output_config.format`.
    - Anthropic: no assistant-message prefill; raised before sending instead of a 400.
    """
    model = request.model
    anthropic = provider_of(model) == "anthropic"
    accepts_temperature = _meta(model).get(META_ACCEPTS_TEMPERATURE, True) and not anthropic
    overrides: dict[str, Any] = {}
    if not accepts_temperature and any(key in request.model_settings for key in _SAMPLING):
        overrides["model_settings"] = {
            k: v for k, v in request.model_settings.items() if k not in _SAMPLING
        }
    if anthropic:
        if _forced(request.tool_choice):
            overrides["tool_choice"] = "auto"
        response_format = request.response_format
        if isinstance(response_format, ToolStrategy):
            schema = response_format.schema
            if isinstance(schema, UnionType):
                raise ModelRequestInvalid(
                    "a union ToolStrategy forces a tool, which Anthropic rejects; "
                    "use one schema so it can run as structured output"
                )
            overrides["response_format"] = ProviderStrategy(schema=schema)
        if request.messages and isinstance(request.messages[-1], AIMessage):
            raise ModelRequestInvalid("assistant-message prefill is not accepted by Anthropic")
    return request.override(**overrides) if overrides else request


class ProviderRulesMiddleware(AgentMiddleware[AgentState[Any], Any, Any]):
    """Applies `apply_provider_rules` to every attempt, primary and fallback."""

    def __init__(self) -> None:
        super().__init__()
        self.tools = []

    def wrap_model_call(self, request: ModelRequest[Any], handler: Handler) -> ModelResponse[Any]:
        return handler(apply_provider_rules(request))

    async def awrap_model_call(
        self, request: ModelRequest[Any], handler: AsyncHandler
    ) -> ModelResponse[Any]:
        return await handler(apply_provider_rules(request))


# --------------------------------------------------------------------------------- rate limit


class RateLimitMiddleware(AgentMiddleware[AgentState[Any], Any, Any]):
    """Reserves room in the shared bucket before each call and settles to the real usage after.

    Async only: Lanyard's workers are async and the shared store is the asyncio Valkey client.
    """

    def __init__(self, limiter: ProviderRateLimiter) -> None:
        super().__init__()
        self.limiter = limiter
        self.tools = []

    async def awrap_model_call(
        self, request: ModelRequest[Any], handler: AsyncHandler
    ) -> ModelResponse[Any]:
        meta = _meta(request.model)
        provider, model = meta.get(META_PROVIDER), meta.get(META_MODEL)
        if not isinstance(provider, str) or not isinstance(model, str):
            return await handler(request)
        max_output = int(meta.get(META_MAX_TOKENS) or 0)
        messages: list[BaseMessage] = list(request.messages)
        if request.system_message is not None:
            messages.insert(0, request.system_message)
        estimate = estimate_tokens(messages, request.tools, max_output=max_output)
        reservation = await self.limiter.acquire(provider, model, estimate)
        try:
            response = await handler(request)
        except BaseException:
            # Nothing came back, so the output part of the reservation was not used.
            await self.limiter.settle(reservation, estimate - max_output)
            raise
        used = sum(usage_of(message).total for message in response.result)
        await self.limiter.settle(reservation, used if used > 0 else reservation.reserved)
        return response


__all__ = [
    "META_ACCEPTS_TEMPERATURE",
    "META_MAX_TOKENS",
    "META_ROLE",
    "DegradedState",
    "ProviderRulesMiddleware",
    "RateLimitMiddleware",
    "RefusalGuardMiddleware",
    "RoleFallbackMiddleware",
    "apply_provider_rules",
    "provider_of",
    "refusal_category",
]
