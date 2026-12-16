"""A token bucket per provider and model, shared by every process through Valkey.

Architecture section 22: throughput is limited by provider rate limits, so the budget lives in
one place and adding workers never breaks a provider limit. Each provider and model has two
buckets, tokens per minute and requests per minute, taken together in one Lua script, so a call
either gets both or neither. The script reads the server clock, so processes on different hosts
agree on time.

A call reserves its estimated tokens (prompt plus the output cap, as the providers count them)
before it is sent, and settles to the real usage after. Non-urgent callers may not dig into the
urgent lane's reserved share; urgent callers may (set with `urgent_priority()`).
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol

from langchain_core.messages import BaseMessage

from py_common.llm.config import RateLimit, RateLimits
from py_common.llm.errors import RateLimitWaitExceeded

KEY_PREFIX = "llm:rl"


@dataclass(frozen=True)
class Bucket:
    """One bucket in one take: its key, size, refill per second, cost and protected floor."""

    key: str
    capacity: float
    refill_per_s: float
    cost: float
    floor: float = 0.0


class TokenBucketStore(Protocol):
    async def take(self, buckets: Sequence[Bucket]) -> float:
        """Take every bucket's cost, or none; return 0 on success, else seconds to wait."""
        ...

    async def give_back(self, bucket: Bucket, amount: float) -> None:
        """Return tokens to a bucket (negative takes more), capped at its capacity."""
        ...


# KEYS: one per bucket. ARGV: capacity, refill per ms, cost, floor per bucket; then the TTL in ms.
_TAKE = """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local n = #KEYS
local levels = {}
local wait = 0
for i = 1, n do
  local b = (i - 1) * 4
  local cap = tonumber(ARGV[b + 1])
  local rate = tonumber(ARGV[b + 2])
  local cost = tonumber(ARGV[b + 3])
  local floor = tonumber(ARGV[b + 4])
  local h = redis.call('HMGET', KEYS[i], 'level', 'ts')
  local level = tonumber(h[1])
  local ts = tonumber(h[2])
  if level == nil or ts == nil then
    level = cap
    ts = now
  end
  level = math.min(cap, level + math.max(0, now - ts) * rate)
  levels[i] = level
  local need = math.min(cost + floor, cap)
  if level < need then
    local w = math.ceil((need - level) / rate)
    if w > wait then wait = w end
  end
end
if wait == 0 then
  for i = 1, n do
    levels[i] = levels[i] - tonumber(ARGV[(i - 1) * 4 + 3])
  end
end
for i = 1, n do
  redis.call('HSET', KEYS[i], 'level', tostring(levels[i]), 'ts', tostring(now))
  redis.call('PEXPIRE', KEYS[i], ARGV[n * 4 + 1])
end
return wait
"""

# KEYS[1]: the bucket. ARGV: capacity, refill per ms, amount, TTL in ms.
_GIVE_BACK = """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local cap = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local h = redis.call('HMGET', KEYS[1], 'level', 'ts')
local level = tonumber(h[1])
local ts = tonumber(h[2])
if level == nil or ts == nil then
  return 0
end
level = math.min(cap, level + math.max(0, now - ts) * rate)
level = math.min(cap, level + tonumber(ARGV[3]))
redis.call('HSET', KEYS[1], 'level', tostring(level), 'ts', tostring(now))
redis.call('PEXPIRE', KEYS[1], ARGV[4])
return 1
"""


def _ttl_ms(buckets: Sequence[Bucket]) -> int:
    # Long enough to refill completely, so an expired key is the same as a full bucket.
    longest = max(b.capacity / b.refill_per_s for b in buckets)
    return int(longest * 1000 * 2) + 1000


class ValkeyTokenBucket:
    """The shared store: one Lua script per take, so concurrent processes never overspend."""

    def __init__(self, client: Any) -> None:
        self._take = client.register_script(_TAKE)
        self._give_back = client.register_script(_GIVE_BACK)

    async def take(self, buckets: Sequence[Bucket]) -> float:
        args: list[Any] = []
        for b in buckets:
            args += [b.capacity, b.refill_per_s / 1000, b.cost, b.floor]
        args.append(_ttl_ms(buckets))
        wait_ms = await self._take(keys=[b.key for b in buckets], args=args)
        return int(wait_ms) / 1000

    async def give_back(self, bucket: Bucket, amount: float) -> None:
        await self._give_back(
            keys=[bucket.key],
            args=[bucket.capacity, bucket.refill_per_s / 1000, amount, _ttl_ms([bucket])],
        )


class MemoryTokenBucket:
    """The same algorithm in one process, for unit tests."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._state: dict[str, tuple[float, float]] = {}
        self._lock = asyncio.Lock()

    def _level(self, b: Bucket, now: float) -> float:
        level, ts = self._state.get(b.key, (b.capacity, now))
        return min(b.capacity, level + max(0.0, now - ts) * b.refill_per_s)

    async def take(self, buckets: Sequence[Bucket]) -> float:
        async with self._lock:
            now = self._clock()
            levels = [self._level(b, now) for b in buckets]
            wait = 0.0
            for b, level in zip(buckets, levels, strict=True):
                need = min(b.cost + b.floor, b.capacity)
                if level < need:
                    wait = max(wait, (need - level) / b.refill_per_s)
            for b, level in zip(buckets, levels, strict=True):
                self._state[b.key] = (level - b.cost if wait == 0 else level, now)
            return wait

    async def give_back(self, bucket: Bucket, amount: float) -> None:
        async with self._lock:
            if bucket.key not in self._state:
                return
            now = self._clock()
            level = min(bucket.capacity, self._level(bucket, now) + amount)
            self._state[bucket.key] = (level, now)


_urgent: ContextVar[bool] = ContextVar("lanyard_llm_urgent", default=False)


@contextmanager
def urgent_priority(urgent: bool = True) -> Iterator[None]:
    """Calls inside the block may spend the urgent lane's reserved share."""
    token = _urgent.set(urgent)
    try:
        yield
    finally:
        _urgent.reset(token)


_max_wait: ContextVar[float | None] = ContextVar("lanyard_llm_max_wait", default=None)


@contextmanager
def patient(max_wait_s: float) -> Iterator[None]:
    """Calls inside the block wait up to `max_wait_s` for room in the shared buckets, instead of
    the model's `max_wait_s`. For background work, such as indexing a long policy, that would
    rather wait minutes than fail; the urgent lane's reserve still protects live cases."""
    token = _max_wait.set(max_wait_s)
    try:
        yield
    finally:
        _max_wait.reset(token)


@dataclass(frozen=True)
class Reservation:
    tokens: Bucket
    reserved: int


class ProviderRateLimiter:
    """Waits for room in the shared buckets before each call, and settles after it."""

    def __init__(
        self,
        store: TokenBucketStore,
        limits: RateLimits,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._limits = limits
        self._sleep = sleep
        self._clock = clock

    def _buckets(self, provider: str, model: str, tokens: int) -> tuple[Bucket, Bucket]:
        limit: RateLimit = self._limits.for_model(model)
        reserve = 0.0 if _urgent.get() else limit.urgent_reserve
        tpm, rpm = float(limit.tokens_per_minute), float(limit.requests_per_minute)
        return (
            Bucket(f"{KEY_PREFIX}:{provider}:{model}:tpm", tpm, tpm / 60, tokens, tpm * reserve),
            Bucket(f"{KEY_PREFIX}:{provider}:{model}:rpm", rpm, rpm / 60, 1, rpm * reserve),
        )

    async def acquire(self, provider: str, model: str, tokens: int) -> Reservation:
        tokens = max(1, tokens)
        buckets = self._buckets(provider, model, tokens)
        patience = _max_wait.get()
        max_wait = self._limits.for_model(model).max_wait_s if patience is None else patience
        started = self._clock()
        while True:
            wait = await self._store.take(buckets)
            if wait <= 0:
                return Reservation(tokens=buckets[0], reserved=tokens)
            waited = self._clock() - started
            if waited + wait > max_wait:
                raise RateLimitWaitExceeded(provider, model, waited + wait)
            await self._sleep(wait)

    async def settle(self, reservation: Reservation, actual_tokens: int) -> None:
        """Give back what the call did not use, or take what it used beyond the estimate."""
        delta = reservation.reserved - max(0, actual_tokens)
        if delta:
            await self._store.give_back(reservation.tokens, float(delta))


IMAGE_TOKENS = 1600
"""Upper estimate for one image: Anthropic's largest image is about 1,600 tokens; OpenAI's
high-detail tiling of a resized photo is under that."""
_IMAGE_BLOCKS = frozenset({"image", "image_url", "input_image"})


def estimate_tokens(
    messages: Sequence[BaseMessage], tools: Sequence[Any] = (), *, max_output: int = 0
) -> int:
    """A cheap upper estimate: about four characters a token, plus the output cap.

    An image block counts as `IMAGE_TOKENS`, not as the length of its base64 text: providers
    bill an image by its pixels (both resize to about 1.2 megapixels at most), so counting the
    encoded bytes would reserve a hundred times too much and stall the bucket (SPEC-11).
    """
    chars = 0
    for message in messages:
        content = message.content
        if isinstance(content, str):
            chars += len(content)
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") in _IMAGE_BLOCKS:
                chars += IMAGE_TOKENS * 4
            elif isinstance(block, dict) and block.get("type") == "reasoning":
                # Encrypted reasoning (SPEC-33) is opaque bytes, not billed as its length.
                visible = {k: v for k, v in block.items() if k != "encrypted_content"}
                chars += len(json.dumps(visible, default=str))
            else:
                text = block if isinstance(block, str) else json.dumps(block, default=str)
                chars += len(text)
    for tool in tools:
        chars += (
            len(json.dumps(tool, default=str))
            if isinstance(tool, dict)
            else len(getattr(tool, "description", "") or "") + 200
        )
    return math.ceil(chars / 4) + max_output
