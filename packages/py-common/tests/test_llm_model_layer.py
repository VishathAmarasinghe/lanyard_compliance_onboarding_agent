"""Retry, fallback, degraded, refusals, the circuit breaker, usage and the scripted fake
(SPEC-10 acceptance, R10-2, R10-3, R10-4)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from langchain.agents.structured_output import StructuredOutputValidationError, ToolStrategy
from langchain_core.tools import tool
from llm_testkit import fast_config
from py_common.llm import (
    ModelLayer,
    ModelRefused,
    ModelsConfig,
    ModelUnavailable,
    model_run,
)
from py_common.llm.breaker import MemoryCircuitBreaker
from py_common.llm.fake import (
    ScriptedFakeChatModel,
    ScriptExhausted,
    answer,
    provider_error,
    refusal,
    tool_call,
)
from pydantic import BaseModel

PRIMARY, FALLBACK = "gpt-6.1-sol", "claude-opus-5-5"


@tool
def lookup_rule(client: str) -> str:
    """Look up one client's right-to-work rule."""
    return f"{client}: a share code check is required"


class Route(BaseModel):
    route: str


def _layer(
    primary: list[Any],
    fallback: list[Any],
    *,
    config: ModelsConfig | None = None,
    breaker: MemoryCircuitBreaker | None = None,
) -> tuple[ModelLayer, ScriptedFakeChatModel, ScriptedFakeChatModel]:
    p = ScriptedFakeChatModel(model_name="primary", script=primary)
    f = ScriptedFakeChatModel(model_name="fallback", script=fallback)
    layer = ModelLayer(
        config or fast_config(),
        overrides={PRIMARY: p, FALLBACK: f},
        breaker=breaker,
    )
    return layer, p, f


async def _run(
    layer: ModelLayer, *, config: dict[str, Any] | None = None, **agent_kwargs: Any
) -> Any:
    agent = layer.create_agent(
        "agent", tools=[lookup_rule], system_prompt="You check onboarding cases.", **agent_kwargs
    )
    return await agent.ainvoke(
        {"messages": [{"role": "user", "content": "Check case LY-1."}]}, config=config
    )


def _errors(n: int, status: int = 503) -> list[Any]:
    return [provider_error(status) for _ in range(n)]


# --------------------------------------------------------------------------------- fallback


async def test_a_503_from_the_primary_switches_to_the_fallback_and_sets_degraded() -> None:
    layer, primary, fallback = _layer(_errors(3), [answer("Needs review")])
    with model_run() as run:
        result = await _run(layer)
    assert result["messages"][-1].content == "Needs review"
    assert len(primary.calls) == 3  # first call plus two retries
    assert len(fallback.calls) == 1
    assert run.degraded
    assert result["model_degraded"] is True
    assert run.calls[-1].attempt == "fallback"
    assert run.calls[-1].model == FALLBACK


async def test_a_retry_that_succeeds_on_the_primary_is_not_degraded() -> None:
    layer, primary, fallback = _layer([provider_error(503), answer("Ready")], [])
    with model_run() as run:
        result = await _run(layer)
    assert result["messages"][-1].content == "Ready"
    assert len(primary.calls) == 2 and not fallback.calls
    assert not run.degraded
    assert "model_degraded" not in result


async def test_a_schema_validation_failure_does_not_trigger_a_fallback() -> None:
    bad = tool_call("Route", {"route": 7, "unexpected": True})
    layer, primary, fallback = _layer([bad], [answer("never used")])
    with model_run() as run, pytest.raises(StructuredOutputValidationError):
        await _run(layer, response_format=ToolStrategy(Route, handle_errors=False))
    assert len(primary.calls) == 1
    assert not fallback.calls
    assert not run.degraded


@pytest.mark.parametrize("status", [400, 401, 404])
async def test_a_bad_request_is_neither_retried_nor_fallen_back(status: int) -> None:
    layer, primary, fallback = _layer([provider_error(status)], [answer("never used")])
    with pytest.raises(Exception, match=f"simulated {status}"):
        await _run(layer)
    assert len(primary.calls) == 1
    assert not fallback.calls


async def test_a_scripted_refusal_does_not_call_the_fallback_model() -> None:
    layer, primary, fallback = _layer([refusal("cyber")], [answer("never used")])
    with model_run() as run, pytest.raises(ModelRefused) as raised:
        await _run(layer)
    assert raised.value.category == "cyber"
    assert raised.value.role == "agent"
    assert len(primary.calls) == 1
    assert not fallback.calls
    assert not run.degraded


async def test_a_refusal_from_the_fallback_is_not_shopped_further() -> None:
    layer, _, fallback = _layer(_errors(3), [refusal()])
    with pytest.raises(ModelRefused):
        await _run(layer)
    assert len(fallback.calls) == 1


async def test_when_every_model_fails_model_unavailable_names_each_attempt() -> None:
    layer, primary, fallback = _layer(_errors(3), [provider_error(529, "anthropic")] * 3)
    with model_run() as run, pytest.raises(ModelUnavailable) as raised:
        await _run(layer)
    assert [a.provider for a in raised.value.attempts] == ["openai", "anthropic"]
    assert raised.value.role == "agent"
    assert len(primary.calls) == 3 and len(fallback.calls) == 3
    assert run.degraded  # the fallback was tried


# --------------------------------------------------------------------------------- circuit breaker


async def test_after_n_503s_the_next_call_skips_the_primary_and_is_degraded() -> None:
    config = fast_config(
        **{
            "roles.agent.retry.max_retries": 0,
            "circuit_breaker": {
                "window_s": 60,
                "min_calls": 3,
                "failure_rate": 1.0,
                "cooldown_s": 60,
            },
        }
    )
    breaker = MemoryCircuitBreaker(config.circuit_breaker)
    layer, primary, fallback = _layer(
        _errors(3), [answer(f"fallback {i}") for i in range(4)], config=config, breaker=breaker
    )
    for _ in range(3):
        await _run(layer)
    assert len(primary.calls) == 3
    with model_run() as run:
        result = await _run(layer)
    assert len(primary.calls) == 3  # skipped: the breaker is open
    assert result["messages"][-1].content == "fallback 3"
    assert len(fallback.calls) == 4
    assert run.degraded
    assert any("circuit open" in reason for reason in run.degraded_reasons)


async def test_successful_primary_calls_keep_the_breaker_closed() -> None:
    config = fast_config(
        **{
            "circuit_breaker": {
                "window_s": 60,
                "min_calls": 2,
                "failure_rate": 0.5,
                "cooldown_s": 60,
            }
        }
    )
    breaker = MemoryCircuitBreaker(config.circuit_breaker)
    layer, primary, _ = _layer(
        [answer("a"), answer("b"), answer("c")], [], config=config, breaker=breaker
    )
    for _ in range(3):
        await _run(layer)
    assert len(primary.calls) == 3


# --------------------------------------------------------------------------------- usage and cost


async def test_a_fake_run_reports_token_and_cost_totals_that_match_the_scripted_usage() -> None:
    layer, _, _ = _layer(
        [
            tool_call(
                "lookup_rule",
                {"client": "lumio"},
                input_tokens=1200,
                output_tokens=80,
                cache_read=1000,
            ),
            answer("Ready", input_tokens=1500, output_tokens=40),
        ],
        [],
    )
    with model_run() as run:
        await _run(layer, config={"metadata": {"prompt_name": "agent-system", "prompt_version": 7}})
    # gpt-6.1-sol: input $2.00, cached input $0.10, output $10.00 per 1M tokens.
    expected = (
        Decimal(200) * Decimal("2.00")
        + Decimal(1000) * Decimal("0.10")
        + Decimal(80) * Decimal("10.00")
        + Decimal(1500) * Decimal("2.00")
        + Decimal(40) * Decimal("10.00")
    ) / Decimal(1_000_000)
    summary = run.cost_summary(tool_calls=1, duration_ms=5)
    assert summary.model_calls == 2
    assert summary.tokens_in == 2700
    assert summary.tokens_out == 120
    assert Decimal(summary.cost_usd) == expected
    assert run.snapshots == {"agent": PRIMARY}
    assert run.prompt_versions == {"agent-system": 7}
    assert {call.provider for call in run.calls} == {"openai"}


async def test_concurrent_runs_keep_separate_totals() -> None:
    import asyncio

    async def one(tokens: int) -> int:
        layer, _, _ = _layer([answer("x", input_tokens=tokens, output_tokens=1)], [])
        with model_run() as run:
            await _run(layer)
        return run.tokens_in

    assert await asyncio.gather(one(10), one(20), one(30)) == [10, 20, 30]


# --------------------------------------------------------------------------------- the fake model


def _script() -> list[Any]:
    return [
        tool_call("lookup_rule", {"client": "lumio"}, input_tokens=100, output_tokens=10),
        tool_call("lookup_rule", {"client": "northbank"}, input_tokens=150, output_tokens=10),
        answer("Lumio: Ready. Northbank: Needs review.", input_tokens=200, output_tokens=20),
    ]


async def test_the_fake_model_drives_a_small_agent_to_the_same_result_every_run() -> None:
    transcripts = []
    costs = []
    for _ in range(3):
        layer, _, _ = _layer(_script(), [])
        with model_run() as run:
            result = await _run(layer)
        transcripts.append(
            [
                (type(m).__name__, m.content, getattr(m, "tool_calls", None))
                for m in result["messages"]
            ]
        )
        costs.append(run.cost_summary())
    assert transcripts[0] == transcripts[1] == transcripts[2]
    assert costs[0] == costs[1] == costs[2]
    assert transcripts[0][-1][1] == "Lumio: Ready. Northbank: Needs review."
    tool_results = [content for kind, content, _ in transcripts[0] if kind == "ToolMessage"]
    assert tool_results == [
        "lumio: a share code check is required",
        "northbank: a share code check is required",
    ]


async def test_the_fake_records_bound_tools_and_fails_loudly_when_the_script_runs_out() -> None:
    layer, primary, _ = _layer([tool_call("lookup_rule", {"client": "orbit"})], [])
    with pytest.raises(ScriptExhausted):
        await _run(layer)
    tools = primary.calls[0].kwargs["tools"]
    assert [t["function"]["name"] for t in tools] == ["lookup_rule"]


def test_anthropic_cache_writes_are_counted_and_priced_in_every_reported_form() -> None:
    from langchain_core.messages import AIMessage
    from py_common.llm.config import Price
    from py_common.llm.ledger import cost_of, usage_of

    message = AIMessage(
        content="ok",
        usage_metadata={
            "input_tokens": 10_000,
            "output_tokens": 0,
            "total_tokens": 10_000,
            "input_token_details": {
                "cache_read": 0,
                "cache_creation": 0,
                "ephemeral_5m_input_tokens": 9_000,
            },
        },
    )
    usage = usage_of(message)
    assert usage.cache_write_tokens == 9_000
    # claude-haiku-5-5: input $0.10, cache writes $0.125 per 1M tokens.
    price = Price(input=Decimal("0.10"), cache_write=Decimal("0.125"), output=Decimal("0.50"))
    assert cost_of(usage, price) == (
        Decimal(1_000) * Decimal("0.10") + Decimal(9_000) * Decimal("0.125")
    ) / Decimal(1_000_000)
