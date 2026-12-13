"""The provider rate limiter and circuit breaker, in memory (SPEC-10 commit 3)."""

from __future__ import annotations

import pytest
from llm_testkit import fast_config
from py_common.llm import (
    ModelLayer,
    RateLimitWaitExceeded,
    model_run,
    patient,
    urgent_priority,
)
from py_common.llm.breaker import MemoryCircuitBreaker
from py_common.llm.config import CircuitBreakerConfig, RateLimit, RateLimitOverride, RateLimits
from py_common.llm.fake import ScriptedFakeChatModel, answer, provider_error
from py_common.llm.limiter import Bucket, MemoryTokenBucket, ProviderRateLimiter


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def _limits(**kw: float) -> RateLimits:
    base = {
        "tokens_per_minute": 600,
        "requests_per_minute": 600,
        "urgent_reserve": 0.0,
        "max_wait_s": 30.0,
    }
    return RateLimits(default=RateLimit.model_validate({**base, **kw}))


def _limiter(clock: Clock, **kw: float) -> ProviderRateLimiter:
    return ProviderRateLimiter(
        MemoryTokenBucket(clock=clock), _limits(**kw), sleep=clock.sleep, clock=clock
    )


async def test_a_bucket_grants_its_capacity_then_asks_the_caller_to_wait() -> None:
    clock = Clock()
    store = MemoryTokenBucket(clock=clock)
    bucket = Bucket("k", capacity=100, refill_per_s=10, cost=60)
    assert await store.take([bucket]) == 0
    assert await store.take([bucket]) == pytest.approx(2.0)  # 20 left, needs 60, 10/s
    clock.now += 2
    assert await store.take([bucket]) == 0


async def test_both_buckets_are_taken_together_or_not_at_all() -> None:
    clock = Clock()
    store = MemoryTokenBucket(clock=clock)
    tokens = Bucket("t", capacity=100, refill_per_s=1, cost=10)
    requests = Bucket("r", capacity=1, refill_per_s=1, cost=1)
    assert await store.take([tokens, requests]) == 0
    assert await store.take([tokens, requests]) > 0  # no request left
    clock.now += 1
    assert await store.take([tokens, requests]) == 0
    await store.give_back(tokens, 0)
    # 100 - 10 - 10 + 1 s of refill on the token bucket
    assert store._level(tokens, clock.now) == pytest.approx(81)


async def test_the_limiter_waits_for_room_and_then_proceeds() -> None:
    clock = Clock()
    limiter = _limiter(clock)  # 600 tokens a minute: 10 a second
    await limiter.acquire("openai", "m", 600)
    await limiter.acquire("openai", "m", 100)
    assert clock.slept == [pytest.approx(10.0)]


async def test_a_wait_longer_than_the_limit_raises_rate_limit_wait_exceeded() -> None:
    clock = Clock()
    limiter = _limiter(clock, max_wait_s=5)
    await limiter.acquire("openai", "m", 600)
    with pytest.raises(RateLimitWaitExceeded):
        await limiter.acquire("openai", "m", 600)


async def test_a_patient_caller_waits_past_the_models_limit() -> None:
    """Background work (indexing a long policy) waits minutes rather than failing (SPEC-12)."""
    clock = Clock()
    limiter = _limiter(clock, max_wait_s=5)  # 10 tokens a second
    await limiter.acquire("openai", "m", 600)
    with patient(120):
        await limiter.acquire("openai", "m", 600)  # needs 60 seconds, over the model's 5
    assert clock.slept == [pytest.approx(60.0)]
    with pytest.raises(RateLimitWaitExceeded):  # outside the block, the model's limit applies
        await limiter.acquire("openai", "m", 600)


async def test_patience_has_a_limit_too() -> None:
    clock = Clock()
    limiter = _limiter(clock, max_wait_s=5)
    await limiter.acquire("openai", "m", 600)
    with patient(30), pytest.raises(RateLimitWaitExceeded):
        await limiter.acquire("openai", "m", 600)


async def test_settling_returns_unused_tokens() -> None:
    clock = Clock()
    limiter = _limiter(clock)
    reservation = await limiter.acquire("openai", "m", 600)
    await limiter.settle(reservation, 100)  # used 100 of 600
    await limiter.acquire("openai", "m", 500)
    assert clock.slept == []


async def test_only_the_urgent_lane_may_spend_the_reserved_share() -> None:
    clock = Clock()
    limiter = _limiter(clock, urgent_reserve=0.5, max_wait_s=0)
    await limiter.acquire("openai", "m", 300)  # 300 left: exactly the reserve
    with pytest.raises(RateLimitWaitExceeded):
        await limiter.acquire("openai", "m", 10)
    with urgent_priority():
        await limiter.acquire("openai", "m", 10)


async def test_the_layer_reserves_before_each_call_and_settles_to_real_usage() -> None:
    clock = Clock()
    limiter = _limiter(clock, tokens_per_minute=100_000)
    fake = ScriptedFakeChatModel(script=[answer("ok", input_tokens=40, output_tokens=2)])
    layer = ModelLayer(fast_config(), overrides={"gpt-6-luna": fake}, limiter=limiter)
    agent = layer.create_agent("utility")
    with model_run():
        await agent.ainvoke({"messages": [{"role": "user", "content": "hi"}]})
    bucket = limiter._buckets("openai", "gpt-6-luna", 1)[0]
    store = limiter._store
    assert isinstance(store, MemoryTokenBucket)
    assert store._level(bucket, clock.now) == pytest.approx(100_000 - 42)


async def test_a_full_bucket_on_the_primary_falls_back_to_the_other_provider() -> None:
    clock = Clock()
    limits = RateLimits(
        default=RateLimit(tokens_per_minute=1_000_000, requests_per_minute=1000, max_wait_s=0),
        per_model={"gpt-6-luna": RateLimitOverride(tokens_per_minute=10)},
    )
    limiter = ProviderRateLimiter(
        MemoryTokenBucket(clock=clock), limits, sleep=clock.sleep, clock=clock
    )
    primary = ScriptedFakeChatModel(script=[answer("never")])
    fallback = ScriptedFakeChatModel(script=[answer("served by the fallback")])
    layer = ModelLayer(
        fast_config(),
        overrides={"gpt-6-luna": primary, "claude-haiku-5-5": fallback},
        limiter=limiter,
    )
    await limiter.acquire("openai", "gpt-6-luna", 10)  # another worker spent the primary's budget
    agent = layer.create_agent("utility")
    with model_run() as run:
        result = await agent.ainvoke({"messages": [{"role": "user", "content": "hi"}]})
    assert result["messages"][-1].content == "served by the fallback"
    assert not primary.calls
    assert run.degraded


async def test_the_memory_breaker_opens_at_the_threshold_and_closes_after_cool_down() -> None:
    clock = Clock()
    breaker = MemoryCircuitBreaker(
        CircuitBreakerConfig(window_s=60, min_calls=3, failure_rate=0.6, cooldown_s=30),
        clock=clock,
    )
    assert not await breaker.record("k", ok=True)
    assert not await breaker.record("k", ok=False)  # 2 calls: below min_calls
    assert await breaker.record("k", ok=False)  # 2 failures in 3 calls: 0.67 >= 0.6
    assert await breaker.is_open("k")
    clock.now += 31
    assert not await breaker.is_open("k")


async def test_failures_spread_over_windows_do_not_open_the_breaker() -> None:
    clock = Clock()
    breaker = MemoryCircuitBreaker(
        CircuitBreakerConfig(window_s=10, min_calls=2, failure_rate=1.0, cooldown_s=30),
        clock=clock,
    )
    assert not await breaker.record("k", ok=False)
    clock.now += 11
    assert not await breaker.record("k", ok=False)  # a new window
    assert not await breaker.is_open("k")


def test_provider_error_builds_the_sdk_errors_the_classifier_expects() -> None:
    from py_common.llm import is_infrastructure_error

    assert is_infrastructure_error(provider_error(503))
    assert is_infrastructure_error(provider_error(429, "anthropic"))
    assert is_infrastructure_error(provider_error(529, "anthropic"))
    assert not is_infrastructure_error(provider_error(400))
    assert not is_infrastructure_error(provider_error(401, "anthropic"))
    assert not is_infrastructure_error(ValueError("schema"))


def test_an_image_block_is_estimated_by_its_pixels_not_its_base64_length() -> None:
    from langchain_core.messages import HumanMessage
    from py_common.llm.limiter import IMAGE_TOKENS, estimate_tokens

    photo = "A" * 600_000  # about a 450 KB JPEG, base64-encoded
    message = HumanMessage(
        content=[
            {"type": "text", "text": "x" * 400},
            {"type": "image", "base64": photo, "mime_type": "image/jpeg"},
        ]
    )
    estimate = estimate_tokens([message], max_output=8000)
    assert IMAGE_TOKENS + 8000 < estimate < IMAGE_TOKENS + 8000 + 200
    assert estimate_tokens([HumanMessage(content="x" * 400)]) == 100
