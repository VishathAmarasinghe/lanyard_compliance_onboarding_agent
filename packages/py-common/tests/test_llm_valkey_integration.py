"""The shared limiter and circuit breaker against a real Valkey (SPEC-10 commit 3).

Two OS processes hammer one token bucket; together they never take more than the configured
budget: the bucket's capacity plus what it refills during the test.
"""

from __future__ import annotations

import asyncio
import multiprocessing
import time
import uuid

import pytest
from py_common.llm.breaker import ValkeyCircuitBreaker, breaker_key
from py_common.llm.config import CircuitBreakerConfig, RateLimit, RateLimits
from py_common.llm.limiter import ProviderRateLimiter, ValkeyTokenBucket

pytestmark = pytest.mark.integration

CAPACITY = 60  # tokens a minute: a 60-token bucket that refills 1 token a second
COST = 5
DURATION_S = 4.0


def _limits() -> RateLimits:
    return RateLimits(
        default=RateLimit(tokens_per_minute=CAPACITY, requests_per_minute=10_000, max_wait_s=60)
    )


def _hammer(
    host: str, port: int, model: str, start_at: float, out: multiprocessing.Queue[list[float]]
) -> None:
    """One worker process: take COST tokens again and again until the deadline."""
    from valkey.asyncio import Valkey

    async def run() -> list[float]:
        client = Valkey(host=host, port=port)
        limiter = ProviderRateLimiter(ValkeyTokenBucket(client), _limits())
        grants: list[float] = []
        while time.time() < start_at:
            await asyncio.sleep(0.005)
        while time.time() < start_at + DURATION_S:
            try:
                await limiter.acquire("openai", model, COST)
            except Exception:  # noqa: S112 - a wait past the deadline; try again
                continue
            if time.time() <= start_at + DURATION_S:
                grants.append(time.time())
        await client.aclose()
        return grants

    out.put(asyncio.run(run()))


def test_two_processes_sharing_the_limiter_never_exceed_the_configured_budget(
    valkey_server: tuple[str, int],
) -> None:
    host, port = valkey_server
    model = f"model-{uuid.uuid4().hex[:8]}"
    ctx = multiprocessing.get_context("spawn")
    out: multiprocessing.Queue[list[float]] = ctx.Queue()
    start_at = time.time() + 3.0  # both processes are up before the clock starts
    workers = [
        ctx.Process(target=_hammer, args=(host, port, model, start_at, out)) for _ in range(2)
    ]
    for worker in workers:
        worker.start()
    results = [out.get(timeout=60) for _ in workers]
    for worker in workers:
        worker.join(timeout=10)
        assert worker.exitcode == 0

    grants = sorted(t for result in results for t in result)
    taken = len(grants) * COST
    window = grants[-1] - start_at
    budget = CAPACITY + window * (CAPACITY / 60)
    assert taken <= budget + COST, f"{taken} tokens taken; budget {budget:.1f}"
    # Both processes really competed for the same bucket and used it up.
    assert all(results), "a process got nothing"
    assert taken >= CAPACITY


async def test_the_breaker_opened_by_one_process_is_seen_by_another(
    valkey_server: tuple[str, int],
) -> None:
    from valkey.asyncio import Valkey

    host, port = valkey_server
    config = CircuitBreakerConfig(window_s=60, min_calls=3, failure_rate=1.0, cooldown_s=1)
    one, two = Valkey(host=host, port=port), Valkey(host=host, port=port)
    try:
        writer, reader = ValkeyCircuitBreaker(one, config), ValkeyCircuitBreaker(two, config)
        key = breaker_key("openai", f"model-{uuid.uuid4().hex[:8]}")
        assert not await writer.record(key, ok=False)
        assert not await writer.record(key, ok=False)
        assert await writer.record(key, ok=False)
        assert await reader.is_open(key)
        await asyncio.sleep(1.2)
        assert not await reader.is_open(key)  # the cool-down expired
    finally:
        await one.aclose()
        await two.aclose()


async def test_settling_in_valkey_gives_back_unused_tokens(
    valkey_server: tuple[str, int],
) -> None:
    from valkey.asyncio import Valkey

    host, port = valkey_server
    client = Valkey(host=host, port=port)
    try:
        limits = RateLimits(
            default=RateLimit(tokens_per_minute=600, requests_per_minute=600, max_wait_s=0)
        )
        limiter = ProviderRateLimiter(ValkeyTokenBucket(client), limits)
        model = f"model-{uuid.uuid4().hex[:8]}"
        reservation = await limiter.acquire("openai", model, 600)
        await limiter.settle(reservation, 100)
        await limiter.acquire("openai", model, 450)  # fits only because 500 came back
    finally:
        await client.aclose()
