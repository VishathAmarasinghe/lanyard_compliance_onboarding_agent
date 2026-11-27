"""Typed failures of the model layer, and the one rule that decides what may fall back.

Only infrastructure errors (timeouts, rate limits, server errors, overloaded providers, broken
connections) are retried and may switch to the fallback model. Quality failures (a schema that
does not validate, a refusal, a bad request) escalate instead: trying other models until one
gives the wanted answer is answer shopping (architecture section 13).
"""

from __future__ import annotations

from dataclasses import dataclass

import anthropic
import httpx2
import openai
from langchain_core.exceptions import ModelError

# Statuses that mean "the provider could not serve this now", not "the request is wrong".
_INFRA_STATUSES = frozenset({408, 409, 429, 500, 502, 503, 504, 529})


class LlmError(Exception):
    """Base class for every model-layer error."""


class ModelConfigError(LlmError, ValueError):
    """`models.yaml` is invalid: an unpinned model, an unknown role, a bad price or limit."""


@dataclass(frozen=True)
class FailedAttempt:
    """One model that failed during a call: which model, and the error type (never the text)."""

    provider: str
    model: str
    error: str


class ModelUnavailable(LlmError):  # noqa: N818 - names from SPEC-10
    """The primary and every fallback failed with infrastructure errors.

    The workflow keeps the case in Checking as "model unavailable" and requeues it on a delay
    queue (REVIEW G31); an alert fires if it waits too long.
    """

    def __init__(self, role: str, attempts: list[FailedAttempt]) -> None:
        self.role = role
        self.attempts = attempts
        tried = ", ".join(f"{a.provider}:{a.model} ({a.error})" for a in attempts) or "none"
        super().__init__(f"every model for role {role!r} failed: {tried}")


class ModelRefused(LlmError):  # noqa: N818 - names from SPEC-10
    """The model declined the request. Never retried on another model; the case goes to review."""

    def __init__(
        self, role: str | None, provider: str | None, model: str | None, category: str | None
    ) -> None:
        self.role = role
        self.provider = provider
        self.model = model
        self.category = category
        where = f"{provider}:{model}" if provider and model else "the model"
        detail = f" (category={category})" if category else ""
        super().__init__(f"{where} refused the request for role {role!r}{detail}")


class ModelRequestInvalid(LlmError):  # noqa: N818 - names from SPEC-10
    """A request the provider would reject, caught before sending (for example a prefill)."""


class RateLimitWaitExceeded(LlmError):  # noqa: N818 - names from SPEC-10
    """Our shared token bucket had no room within the wait limit.

    This is an infrastructure condition: the fallback provider has its own budget, so it may
    serve the call. It is not retried in place, because the wait was already spent.
    """

    def __init__(self, provider: str, model: str, waited_s: float) -> None:
        self.provider = provider
        self.model = model
        self.waited_s = waited_s
        super().__init__(f"rate limit for {provider}:{model} still full after {waited_s:.1f}s")


class EmbeddingsUnavailable(LlmError):  # noqa: N818 - names from SPEC-10
    """The embeddings API failed. There is no fallback model; SPEC-13 switches to BM25 only."""


class EmbeddingModelMismatch(LlmError):  # noqa: N818 - names from SPEC-10
    """A collection was built with a different embedding model or size than the query model."""


def is_infrastructure_error(exc: BaseException) -> bool:
    """True when the provider could not serve the call: the only errors that may fall back."""
    if isinstance(exc, RateLimitWaitExceeded):
        return True
    if isinstance(exc, LlmError):
        return False
    if isinstance(exc, ModelError):
        # LangChain's provider-neutral errors: rate limit, 5xx, connection and timeout are
        # retryable; refusals, bad requests, auth and context overflow are not.
        return exc.is_retryable
    if isinstance(exc, openai.APIStatusError | anthropic.APIStatusError):
        return exc.status_code in _INFRA_STATUSES
    if isinstance(exc, openai.APIConnectionError | anthropic.APIConnectionError):
        return True  # includes the SDKs' timeout errors
    if isinstance(exc, httpx2.TransportError):
        return True
    return isinstance(exc, TimeoutError | ConnectionError)


def is_retryable(exc: BaseException) -> bool:
    """Infrastructure errors worth retrying on the same model (our own rate-limit wait is not)."""
    return is_infrastructure_error(exc) and not isinstance(exc, RateLimitWaitExceeded)
