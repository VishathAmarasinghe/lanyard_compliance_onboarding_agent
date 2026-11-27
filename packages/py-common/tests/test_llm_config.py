"""models.yaml loading and pinning rules (SPEC-10 commit 1, R10-1)."""

from __future__ import annotations

import copy
from decimal import Decimal
from typing import Any

import pytest
from llm_testkit import MODELS_YAML, models_data
from py_common.llm import ModelConfigError, Provider, Role, load_models_config, parse_models_config


def _with(change: Any) -> dict[str, Any]:
    data = copy.deepcopy(models_data())
    change(data)
    return data


def test_the_real_config_loads_with_openai_primary_and_anthropic_fallback() -> None:
    config = load_models_config(MODELS_YAML)
    for role in (Role.AGENT, Role.READER, Role.UTILITY):
        rc = config.role(role)
        assert config.spec(rc.primary.model).provider is Provider.OPENAI
        assert config.spec(rc.fallback.model).provider is Provider.ANTHROPIC
    assert config.role("agent").fallback.model == "claude-opus-5-5"
    assert config.role("reader").fallback.model == "claude-sonnet-5-5"
    assert config.role("utility").fallback.model == "claude-haiku-5-5"
    assert config.embeddings.model == "text-embedding-3-large"
    assert config.spec("claude-opus-5-5").price.input == Decimal("4.00")


def test_the_judge_never_comes_from_the_provider_under_test() -> None:
    config = load_models_config(MODELS_YAML)
    for under_test in Provider:
        judge = config.judge.for_provider_under_test(under_test)
        assert config.spec(judge.model).provider is not under_test


@pytest.mark.parametrize("alias", ["gpt-4o", "gpt-6", "gpt-6.1-sol-mini"])
def test_an_undated_openai_alias_fails_with_a_clear_error(alias: str) -> None:
    def change(data: dict[str, Any]) -> None:
        data["models"][alias] = copy.deepcopy(data["models"]["gpt-6.1-sol"])
        data["roles"]["agent"]["primary"]["model"] = alias

    with pytest.raises(ModelConfigError, match=rf"'{alias}' is an undated OpenAI alias"):
        parse_models_config(_with(change))


def test_a_dated_openai_snapshot_loads() -> None:
    def change(data: dict[str, Any]) -> None:
        data["models"]["gpt-5-2025-08-07"] = copy.deepcopy(data["models"]["gpt-6.1-sol"])
        data["roles"]["agent"]["primary"]["model"] = "gpt-5-2025-08-07"

    assert parse_models_config(_with(change)).role("agent").primary.model == "gpt-5-2025-08-07"


@pytest.mark.parametrize("model", ["chatgpt-4o-latest", "claude-opus-latest", "gpt-6-latest"])
def test_latest_aliases_never_load_even_when_allowlisted(model: str) -> None:
    def change(data: dict[str, Any]) -> None:
        provider = "anthropic" if model.startswith("claude") else "openai"
        entry = copy.deepcopy(
            data["models"]["claude-opus-5-5" if provider == "anthropic" else "gpt-6.1-sol"]
        )
        data["models"][model] = entry
        data["pinned_undated"].append(
            {"id": model, "source": "https://example.test/models", "checked": "2026-11-27"}
        )

    with pytest.raises(ModelConfigError, match="alias"):
        parse_models_config(_with(change))


def test_the_anthropic_ids_load_as_written() -> None:
    config = load_models_config(MODELS_YAML)
    for model in ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"):
        assert config.spec(model).provider is Provider.ANTHROPIC


def test_a_fallback_from_the_same_provider_is_rejected() -> None:
    def change(data: dict[str, Any]) -> None:
        data["roles"]["agent"]["fallback"] = {"model": "gpt-6-luna", "max_tokens": 100}

    with pytest.raises(ModelConfigError, match="second provider"):
        parse_models_config(_with(change))


def test_an_anthropic_choice_must_set_effort_explicitly() -> None:
    def change(data: dict[str, Any]) -> None:
        del data["roles"]["reader"]["fallback"]["effort"]

    with pytest.raises(ModelConfigError, match="set `effort` explicitly"):
        parse_models_config(_with(change))


def test_an_effort_the_model_does_not_accept_is_rejected() -> None:
    def change(data: dict[str, Any]) -> None:
        data["roles"]["agent"]["primary"]["effort"] = "none"  # gpt-6.1-sol rejects none

    with pytest.raises(ModelConfigError, match="does not accept effort 'none'"):
        parse_models_config(_with(change))


def test_a_role_model_without_a_price_is_rejected() -> None:
    def change(data: dict[str, Any]) -> None:
        data["roles"]["utility"]["primary"]["model"] = "gpt-9-2027-01-01"

    with pytest.raises(ModelConfigError, match="not in `models:`"):
        parse_models_config(_with(change))


def test_unknown_keys_are_rejected() -> None:
    with pytest.raises(ModelConfigError, match="Extra inputs"):
        parse_models_config(_with(lambda d: d.update(surprise=True)))


def test_rate_limits_merge_per_model_overrides_onto_the_default() -> None:
    config = load_models_config(MODELS_YAML)
    sol = config.rate_limits.for_model("gpt-6.1-sol")
    assert sol.tokens_per_minute == 400_000
    assert sol.urgent_reserve == config.rate_limits.default.urgent_reserve
    assert config.rate_limits.for_model("claude-opus-5-5") == config.rate_limits.default
