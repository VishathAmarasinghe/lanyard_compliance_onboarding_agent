"""The one way Lanyard gets a chat model: by role, through LangChain's provider packages.

    async with open_model_layer("WORKFLOW") as layer:      # Valkey-backed limiter and breaker
        agent = layer.create_agent("agent", tools=[...], system_prompt=...)
        with model_run() as run:
            result = await agent.ainvoke({"messages": [...]})
        run.degraded, run.cost_summary()

    layer.chat_model("reader")                 # the primary chat model for a role
    layer.middleware("reader")                 # retry, fallback, rules, caching, rate limit
    layer.judge_model(under_test=Provider.OPENAI)
    layer.embeddings()

Tests build a layer with `ModelLayer(config, overrides={"gpt-6.1-sol": fake, ...})`: each fake
stands in for one snapshot, and gets the same metadata, usage callback and middleware a real
model would, so the whole stack runs without a network.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal

import anthropic
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, ModelRetryMiddleware
from langchain_anthropic import ChatAnthropic
from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI
from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from py_common.llm.breaker import CircuitBreaker, ValkeyCircuitBreaker
from py_common.llm.config import (
    ModelChoice,
    ModelsConfig,
    Provider,
    Role,
    load_models_config,
)
from py_common.llm.embeddings import EmbeddingsClient
from py_common.llm.errors import ModelConfigError, is_retryable
from py_common.llm.ledger import (
    META_ATTEMPT,
    META_MODEL,
    META_PROVIDER,
    META_ROLE,
    UsageCallback,
)
from py_common.llm.limiter import ProviderRateLimiter, ValkeyTokenBucket
from py_common.llm.middleware import (
    META_ACCEPTS_TEMPERATURE,
    META_MAX_TOKENS,
    ProviderRulesMiddleware,
    RateLimitMiddleware,
    RefusalGuardMiddleware,
    RoleFallbackMiddleware,
)
from py_common.llm.valkey import valkey_client

log = logging.getLogger(__name__)

Attempt = Literal["primary", "fallback"]


class ProviderKeys(BaseSettings):
    """API keys from the environment (`.env` locally, SOPS on the VM)."""

    model_config = SettingsConfigDict(extra="ignore")

    openai_api_key: SecretStr = Field(
        default=SecretStr(""), validation_alias=AliasChoices("OPENAI_API_KEY")
    )
    anthropic_api_key: SecretStr = Field(
        default=SecretStr(""), validation_alias=AliasChoices("ANTHROPIC_API_KEY")
    )

    def for_provider(self, provider: Provider) -> SecretStr:
        return self.openai_api_key if provider is Provider.OPENAI else self.anthropic_api_key


@dataclass(frozen=True)
class HttpClients:
    """HTTP clients to send a provider's requests through (tests use a mock transport)."""

    sync: Any
    async_: Any


class ModelLayer:
    """Builds chat models per role, the middleware stack around them, and the embeddings client."""

    def __init__(
        self,
        config: ModelsConfig,
        *,
        keys: ProviderKeys | None = None,
        limiter: ProviderRateLimiter | None = None,
        breaker: CircuitBreaker | None = None,
        overrides: Mapping[str, BaseChatModel] | None = None,
        http_clients: Mapping[Provider, HttpClients] | None = None,
    ) -> None:
        self.config = config
        self._keys = keys or ProviderKeys()
        self._limiter = limiter
        self._breaker = breaker
        self._overrides = dict(overrides or {})
        self._http = dict(http_clients or {})
        prices = {model_id: entry.price for model_id, entry in config.models.items()}
        self.usage = UsageCallback(prices)
        self._built: dict[tuple[str, str], BaseChatModel] = {}

    # ----------------------------------------------------------------------------- models

    def chat_model(self, role: Role | str, *, attempt: Attempt = "primary") -> BaseChatModel:
        """The chat model for a role. Use it through `create_agent` with `middleware(role)`."""
        role = Role(role)
        if role is Role.JUDGE:
            return self.judge_model()
        config = self.config.role(role)
        choice = config.primary if attempt == "primary" else config.fallback
        return self._model(choice, str(role), attempt)

    def judge_model(self, under_test: Provider | None = None) -> BaseChatModel:
        """The evaluation judge, from the provider not under test (default: the agent's)."""
        agent_primary = self.config.role(Role.AGENT).primary.model
        provider = under_test or self.config.spec(agent_primary).provider
        choice = self.config.judge.for_provider_under_test(provider)
        return self._model(choice, str(Role.JUDGE), "primary")

    def _model(self, choice: ModelChoice, role: str, attempt: Attempt) -> BaseChatModel:
        key = (role, f"{attempt}:{choice.model}")
        if key not in self._built:
            self._built[key] = self._build(choice, role, attempt)
        return self._built[key]

    def _build(self, choice: ModelChoice, role: str, attempt: Attempt) -> BaseChatModel:
        entry = self.config.spec(choice.model)
        metadata = {
            META_ROLE: role,
            META_PROVIDER: str(entry.provider),
            META_MODEL: choice.model,
            META_ATTEMPT: attempt,
            META_MAX_TOKENS: choice.max_tokens,
            META_ACCEPTS_TEMPERATURE: entry.accepts_temperature,
        }
        override = self._overrides.get(choice.model)
        if override is not None:
            override.metadata = {**(override.metadata or {}), **metadata}
            override.callbacks = [self.usage]
            return override
        kwargs: dict[str, Any] = {
            "model": choice.model,
            "max_tokens": choice.max_tokens,
            "timeout": choice.timeout_s,
            "max_retries": 0,  # ModelRetryMiddleware retries; SDK retries would multiply them
            "api_key": self._keys.for_provider(entry.provider),
            "streaming": choice.streaming,
            "stream_usage": True,
            "metadata": metadata,
            "callbacks": [self.usage],
        }
        http = self._http.get(entry.provider)
        if http is not None:
            kwargs["http_client"] = http.sync
            kwargs["http_async_client"] = http.async_
        if choice.temperature is not None:
            if entry.accepts_temperature and entry.provider is Provider.OPENAI:
                kwargs["temperature"] = choice.temperature
            else:
                log.warning(
                    "temperature dropped; the model rejects it",
                    extra={"role": role, "model": choice.model},
                )
        if entry.provider is Provider.OPENAI:
            if choice.use_responses_api:
                # The Responses API (SPEC-33): effort goes inside `reasoning`, since
                # `reasoning_effort` is folded in only when `reasoning` is absent. With
                # `store=False` OpenAI keeps nothing, and the encrypted reasoning carries the
                # model's thinking across the run's turns.
                kwargs["use_responses_api"] = True
                reasoning: dict[str, Any] = {}
                if choice.effort is not None:
                    reasoning["effort"] = choice.effort
                if choice.reasoning_summary is not None:
                    reasoning["summary"] = choice.reasoning_summary
                if reasoning:
                    kwargs["reasoning"] = reasoning
                kwargs["store"] = bool(choice.store)
                if not choice.store:
                    kwargs["include"] = ["reasoning.encrypted_content"]
                return ChatOpenAI(**kwargs)
            if choice.effort is not None:
                kwargs["reasoning_effort"] = choice.effort
            return ChatOpenAI(**kwargs)
        if choice.effort is None:  # also rejected when the config loads
            raise ModelConfigError(f"{choice.model}: Anthropic models need an explicit effort")
        # Thinking stays adaptive (never disabled, never budget_tokens): ChatAnthropic turns it
        # on when effort is set, and Claude Opus 5.5 cannot run without it.
        kwargs["effort"] = choice.effort
        kwargs.update(self._anthropic_clients(choice, http))
        return ChatAnthropic(**kwargs)

    def _anthropic_clients(self, choice: ModelChoice, http: HttpClients | None) -> dict[str, Any]:
        """The Anthropic SDK clients, built here so the SDK can resolve credentials itself.

        With `ANTHROPIC_API_KEY` set, that key is used. Without it, the SDK's own chain runs:
        `ANTHROPIC_AUTH_TOKEN`, then the `ant auth login` profile (`ANTHROPIC_PROFILE`, or the
        active profile in `~/.config/anthropic`), then workload identity federation. ChatAnthropic
        would always pass `api_key=`, even empty, which switches that chain off.
        """
        key = self._keys.anthropic_api_key.get_secret_value()
        common: dict[str, Any] = {"timeout": choice.timeout_s, "max_retries": 0}
        if key:
            common["api_key"] = key
        try:
            return {
                "client": anthropic.Anthropic(
                    **common, http_client=http.sync if http is not None else None
                ),
                "async_client": anthropic.AsyncAnthropic(
                    **common, http_client=http.async_ if http is not None else None
                ),
                "api_key": SecretStr(""),
                "http_client": None,
                "http_async_client": None,
            }
        except anthropic.CredentialsError as exc:
            # Workers still start on the OpenAI primary; the fallback fails loudly if it is used.
            log.warning(
                "no Anthropic credentials; the fallback will fail until you set "
                "ANTHROPIC_API_KEY or run `ant auth login`",
                extra={"model": choice.model, "error": type(exc).__name__},
            )
            return {}

    # ----------------------------------------------------------------------------- middleware

    def middleware(self, role: Role | str) -> list[AgentMiddleware[Any, Any, Any]]:
        """Fallback, refusal guard, provider rules, prompt caching, retry and rate limit."""
        role = Role(role)
        if role is Role.JUDGE:
            raise ModelConfigError("the judge has no fallback; call judge_model() directly")
        config = self.config.role(role)
        retry = config.retry
        stack: list[AgentMiddleware[Any, Any, Any]] = [
            RoleFallbackMiddleware(
                role=str(role),
                fallbacks=[self.chat_model(role, attempt="fallback")],
                breaker=self._breaker,
            ),
            RefusalGuardMiddleware(role=str(role)),
            ProviderRulesMiddleware(),
            AnthropicPromptCachingMiddleware(unsupported_model_behavior="ignore"),
            ModelRetryMiddleware(
                max_retries=retry.max_retries,
                retry_on=is_retryable,
                on_failure="error",
                backoff_factor=retry.backoff_factor,
                initial_delay=retry.initial_delay_s,
                max_delay=retry.max_delay_s,
                jitter=retry.jitter,
            ),
        ]
        if self._limiter is not None:
            stack.append(RateLimitMiddleware(self._limiter))
        return stack

    def create_agent(
        self,
        role: Role | str,
        *,
        tools: Sequence[Any] = (),
        system_prompt: str | None = None,
        response_format: Any = None,
        middleware: Sequence[AgentMiddleware[Any, Any, Any]] = (),
        **kwargs: Any,
    ) -> Any:
        """`langchain.agents.create_agent` with the role's model and middleware.

        Extra middleware runs outside the model layer's, so it sees one call per model step
        whatever retries or fallbacks happened underneath.
        """
        return create_agent(
            model=self.chat_model(role),
            tools=list(tools),
            system_prompt=system_prompt,
            response_format=response_format,
            middleware=[*middleware, *self.middleware(role)],
            **kwargs,
        )

    # ----------------------------------------------------------------------------- embeddings

    def embeddings(self) -> EmbeddingsClient:
        http = self._http.get(Provider.OPENAI)
        return EmbeddingsClient(
            self.config.embeddings,
            api_key=self._keys.openai_api_key,
            limiter=self._limiter,
            http_client=http.sync if http else None,
            http_async_client=http.async_ if http else None,
        )


@asynccontextmanager
async def open_model_layer(
    valkey_role: str, *, config: ModelsConfig | None = None
) -> AsyncIterator[ModelLayer]:
    """A production layer: the shared limiter and breaker live in Valkey."""
    config = config or load_models_config()
    client = valkey_client(valkey_role)
    try:
        yield ModelLayer(
            config,
            limiter=ProviderRateLimiter(ValkeyTokenBucket(client), config.rate_limits),
            breaker=ValkeyCircuitBreaker(client, config.circuit_breaker),
        )
    finally:
        await client.aclose()
