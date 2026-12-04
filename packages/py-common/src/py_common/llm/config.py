"""`config/models.yaml`: roles, pinned snapshots, prices, retries, rate limits, circuit breaker.

    config = load_models_config()            # LANYARD_MODELS_CONFIG, or config/models.yaml
    config.role("agent").primary.model       # "gpt-6.1-sol"
    config.spec("claude-opus-5-5").provider  # "anthropic"

Loading fails with `ModelConfigError` when a role names a model that is not pinned: a "latest"
alias, an undated OpenAI alias that is not in `pinned_undated`, a model with no price, a fallback
from the same provider as its primary, or an effort the model does not accept (architecture
section 13, SPEC-10 R10-1).
"""

from __future__ import annotations

import os
import re
from datetime import date
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    StringConstraints,
    ValidationError,
    model_validator,
)

from py_common.llm.errors import ModelConfigError

CONFIG_ENV = "LANYARD_MODELS_CONFIG"


class Provider(StrEnum):
    OPENAI = "openai"
    ANTHROPIC = "anthropic"


class Role(StrEnum):
    AGENT = "agent"
    READER = "reader"
    UTILITY = "utility"
    VERIFIER = "verifier"
    """The second check before Ready (SPEC-34): optional; without it the check is unavailable."""
    JUDGE = "judge"


Effort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]
ModelId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9._-]{1,120}$")]
Usd = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=6)]

_DATED = re.compile(r"-\d{4}-\d{2}-\d{2}$")
_LATEST = re.compile(r"(^|[-._])latest($|[-._])")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Price(_Strict):
    """USD per 1M tokens."""

    input: Usd
    output: Usd = Decimal(0)
    cached_input: Usd | None = None
    cache_write: Usd | None = None


class ModelEntry(_Strict):
    """One pinned snapshot: who serves it, what it costs and what it accepts."""

    provider: Provider
    price: Price
    accepts_temperature: bool = True
    vision: bool = False
    efforts: tuple[Effort, ...] | None = None


class PinnedUndated(_Strict):
    """An OpenAI ID with no date suffix that OpenAI publishes as its only snapshot."""

    id: ModelId
    source: HttpUrl
    checked: date


class ModelChoice(_Strict):
    """How a role calls one model."""

    model: ModelId
    effort: Effort | None = None
    max_tokens: int = Field(ge=1, le=128_000)
    timeout_s: float = Field(default=120.0, gt=0, le=1800)
    streaming: bool = False
    temperature: float | None = Field(default=None, ge=0, le=2)
    use_responses_api: bool = False
    """OpenAI only: call the Responses API, which can return reasoning summaries (SPEC-33)."""
    reasoning_summary: Literal["auto", "concise", "detailed"] | None = None
    """OpenAI reasoning models only: ask for a summary of the model's reasoning."""
    store: bool | None = None
    """OpenAI Responses API only: whether OpenAI keeps the response. Lanyard sets False."""


class RetryPolicy(_Strict):
    """Retry with backoff and jitter on infrastructure errors, before any fallback."""

    max_retries: int = Field(default=2, ge=0, le=10)
    initial_delay_s: float = Field(default=1.0, ge=0)
    backoff_factor: float = Field(default=2.0, ge=0)
    max_delay_s: float = Field(default=30.0, ge=0)
    jitter: bool = True


class RoleConfig(_Strict):
    primary: ModelChoice
    fallback: ModelChoice
    retry: RetryPolicy = RetryPolicy()


class JudgeConfig(_Strict):
    when_openai_under_test: ModelChoice
    when_anthropic_under_test: ModelChoice

    def for_provider_under_test(self, provider: Provider) -> ModelChoice:
        if provider is Provider.OPENAI:
            return self.when_openai_under_test
        return self.when_anthropic_under_test


class EmbeddingsConfig(_Strict):
    provider: Literal[Provider.OPENAI] = Provider.OPENAI
    model: ModelId
    dimensions: int = Field(ge=1, le=8192)
    price: Price
    batch_size: int = Field(default=64, ge=1, le=2048)
    timeout_s: float = Field(default=60.0, gt=0)
    max_retries: int = Field(default=2, ge=0, le=10)


class RateLimit(_Strict):
    tokens_per_minute: int = Field(ge=1)
    requests_per_minute: int = Field(ge=1)
    urgent_reserve: float = Field(default=0.0, ge=0, lt=1)
    max_wait_s: float = Field(default=30.0, ge=0)


class RateLimitOverride(_Strict):
    tokens_per_minute: int | None = Field(default=None, ge=1)
    requests_per_minute: int | None = Field(default=None, ge=1)
    urgent_reserve: float | None = Field(default=None, ge=0, lt=1)
    max_wait_s: float | None = Field(default=None, ge=0)


class RateLimits(_Strict):
    default: RateLimit
    per_model: dict[ModelId, RateLimitOverride] = Field(default_factory=dict)

    def for_model(self, model: str) -> RateLimit:
        override = self.per_model.get(model)
        if override is None:
            return self.default
        return self.default.model_copy(update=override.model_dump(exclude_none=True))


class CircuitBreakerConfig(_Strict):
    window_s: float = Field(default=60.0, gt=0)
    min_calls: int = Field(default=5, ge=1)
    failure_rate: float = Field(default=0.5, gt=0, le=1)
    cooldown_s: float = Field(default=120.0, gt=0)


class ModelsConfig(_Strict):
    version: Literal[1]
    pinned_undated: tuple[PinnedUndated, ...] = ()
    models: dict[ModelId, ModelEntry]
    roles: dict[Role, RoleConfig]
    judge: JudgeConfig
    embeddings: EmbeddingsConfig
    rate_limits: RateLimits
    circuit_breaker: CircuitBreakerConfig = CircuitBreakerConfig()

    @model_validator(mode="after")
    def _check(self) -> Self:
        problems: list[str] = []
        allowed_undated = {entry.id for entry in self.pinned_undated}
        for model_id, entry in self.models.items():
            problem = _pinning_problem(model_id, entry.provider, allowed_undated)
            if problem:
                problems.append(problem)
        missing_roles = {Role.AGENT, Role.READER, Role.UTILITY} - set(self.roles)
        if missing_roles:
            problems.append(f"roles missing: {', '.join(sorted(missing_roles))}")
        if Role.JUDGE in self.roles:
            problems.append("configure the judge under `judge:`, not under `roles:`")
        for role, config in self.roles.items():
            problems += self._choice_problems(f"roles.{role}.primary", config.primary)
            problems += self._choice_problems(f"roles.{role}.fallback", config.fallback)
            primary = self.models.get(config.primary.model)
            fallback = self.models.get(config.fallback.model)
            if primary and fallback and primary.provider == fallback.provider:
                problems.append(
                    f"roles.{role}: the fallback must come from a second provider "
                    f"(both are {primary.provider})"
                )
        verifier, agent = self.roles.get(Role.VERIFIER), self.roles.get(Role.AGENT)
        if verifier and agent and verifier.primary.model == agent.primary.model:
            problems.append(
                "roles.verifier: the primary must be a different model from the agent's "
                f"({agent.primary.model}); a second check by the same model is not independent"
            )
        for under_test in Provider:
            choice = self.judge.for_provider_under_test(under_test)
            where = f"judge.when_{under_test}_under_test"
            problems += self._choice_problems(where, choice)
            judge = self.models.get(choice.model)
            if judge and judge.provider == under_test:
                problems.append(f"{where}: the judge must not come from {under_test}")
        problem = _pinning_problem(self.embeddings.model, Provider.OPENAI, allowed_undated)
        if problem and not self.embeddings.model.startswith("text-embedding-"):
            problems.append(f"embeddings: {problem}")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def _choice_problems(self, where: str, choice: ModelChoice) -> list[str]:
        entry = self.models.get(choice.model)
        if entry is None:
            return [f"{where}: {choice.model!r} is not in `models:` (it needs a provider, a price)"]
        if entry.provider is Provider.ANTHROPIC and choice.effort is None:
            # Effort defaults differ per Claude model (medium on Opus 5.5, high on Sonnet 5.5),
            # so it is always set explicitly (SPEC-10 R10-6).
            return [f"{where}: set `effort` explicitly for {choice.model}"]
        if choice.effort and entry.efforts is not None and choice.effort not in entry.efforts:
            return [f"{where}: {choice.model} does not accept effort {choice.effort!r}"]
        responses = choice.use_responses_api or choice.reasoning_summary is not None or choice.store
        if responses and entry.provider is not Provider.OPENAI:
            return [
                f"{where}: use_responses_api, reasoning_summary and store are OpenAI settings "
                f"({choice.model} is {entry.provider})"
            ]
        if choice.reasoning_summary is not None and (
            entry.efforts is None or not choice.use_responses_api
        ):
            return [
                f"{where}: reasoning_summary needs a reasoning model and use_responses_api "
                f"({choice.model})"
            ]
        return []

    # ------------------------------------------------------------------------------- lookups

    def role(self, role: Role | str) -> RoleConfig:
        try:
            return self.roles[Role(role)]
        except (KeyError, ValueError) as exc:
            raise ModelConfigError(f"no role {role!r} in models.yaml") from exc

    def spec(self, model: str) -> ModelEntry:
        try:
            return self.models[model]
        except KeyError as exc:
            raise ModelConfigError(f"model {model!r} is not in models.yaml") from exc

    def snapshots(self) -> dict[str, str]:
        """Role to primary snapshot, for `VersionsUsed.model_snapshots`."""
        return {str(role): config.primary.model for role, config in self.roles.items()}


def _pinning_problem(model: str, provider: Provider, allowed_undated: set[str]) -> str | None:
    if _LATEST.search(model):
        return f"{model!r} is a 'latest' alias; pin a snapshot"
    if provider is Provider.OPENAI:
        if model.startswith("chatgpt-"):
            return f"{model!r} is a ChatGPT alias that moves; pin an API snapshot"
        if not _DATED.search(model) and model not in allowed_undated:
            return (
                f"{model!r} is an undated OpenAI alias; pin a dated snapshot "
                f"(for example {model}-YYYY-MM-DD) or list it under `pinned_undated` with the "
                "OpenAI page that shows it is the model's only snapshot"
            )
    return None


def default_config_path() -> Path:
    """`LANYARD_MODELS_CONFIG`, else the nearest `config/models.yaml` above cwd or this file."""
    explicit = os.environ.get(CONFIG_ENV)
    if explicit:
        return Path(explicit)
    for start in (Path.cwd(), Path(__file__).resolve().parent):
        for folder in (start, *start.parents):
            candidate = folder / "config" / "models.yaml"
            if candidate.is_file():
                return candidate
    raise ModelConfigError(f"config/models.yaml not found; set {CONFIG_ENV}")


def parse_models_config(data: Any) -> ModelsConfig:
    """Validate an already-parsed YAML document."""
    try:
        return ModelsConfig.model_validate(data)
    except ValidationError as exc:
        lines = []
        for error in exc.errors(include_url=False, include_input=False):
            where = ".".join(str(part) for part in error["loc"]) or "models.yaml"
            lines.append(f"{where}: {error['msg']}")
        raise ModelConfigError("invalid models.yaml: " + "; ".join(lines)) from None


def load_models_config(path: str | Path | None = None) -> ModelsConfig:
    """Read and validate `models.yaml`."""
    location = Path(path) if path is not None else default_config_path()
    try:
        data = yaml.safe_load(location.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ModelConfigError(f"cannot read {location}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise ModelConfigError(f"{location} is not valid YAML: {exc}") from exc
    return parse_models_config(data)
