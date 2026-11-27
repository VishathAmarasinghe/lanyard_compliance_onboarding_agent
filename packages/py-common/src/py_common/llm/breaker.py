"""A circuit breaker per primary model, shared by every process through Valkey (REVIEW G31).

When a primary's infrastructure failures in a window pass `failure_rate` (after at least
`min_calls` calls), the breaker opens for `cooldown_s`: calls go straight to the fallback and
every such run is degraded. When the cool-down key expires, the primary is tried again.
Quality failures (schema, refusal, bad request) are never recorded: the primary served them.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any, Protocol

from py_common.llm.config import CircuitBreakerConfig

KEY_PREFIX = "llm:cb"


class CircuitBreaker(Protocol):
    async def is_open(self, key: str) -> bool: ...

    async def record(self, key: str, *, ok: bool) -> bool:
        """Record one call; return True if this call opened the breaker."""
        ...


def breaker_key(provider: str, model: str) -> str:
    return f"{KEY_PREFIX}:{provider}:{model}"


# KEYS: calls, fails, open. ARGV: ok (1/0), window ms, min calls, failure rate, cool-down ms.
_RECORD = """
local calls = redis.call('INCR', KEYS[1])
if calls == 1 then redis.call('PEXPIRE', KEYS[1], ARGV[2]) end
local fails = tonumber(redis.call('GET', KEYS[2]) or '0')
if ARGV[1] == '0' then
  fails = redis.call('INCR', KEYS[2])
  if fails == 1 then redis.call('PEXPIRE', KEYS[2], ARGV[2]) end
end
if calls >= tonumber(ARGV[3]) and fails / calls >= tonumber(ARGV[4]) then
  redis.call('SET', KEYS[3], '1', 'PX', ARGV[5])
  redis.call('DEL', KEYS[1], KEYS[2])
  return 1
end
return 0
"""


class ValkeyCircuitBreaker:
    def __init__(self, client: Any, config: CircuitBreakerConfig) -> None:
        self._client = client
        self._config = config
        self._record = client.register_script(_RECORD)

    async def is_open(self, key: str) -> bool:
        return bool(await self._client.exists(f"{key}:open"))

    async def record(self, key: str, *, ok: bool) -> bool:
        c = self._config
        opened = await self._record(
            keys=[f"{key}:calls", f"{key}:fails", f"{key}:open"],
            args=[
                1 if ok else 0,
                int(c.window_s * 1000),
                c.min_calls,
                c.failure_rate,
                int(c.cooldown_s * 1000),
            ],
        )
        return bool(int(opened))


class MemoryCircuitBreaker:
    """The same semantics in one process, for unit tests."""

    def __init__(
        self, config: CircuitBreakerConfig, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._config = config
        self._clock = clock
        self._windows: dict[str, tuple[float, int, int]] = {}
        self._open_until: dict[str, float] = {}
        self._lock = asyncio.Lock()

    async def is_open(self, key: str) -> bool:
        return self._open_until.get(key, 0.0) > self._clock()

    async def record(self, key: str, *, ok: bool) -> bool:
        async with self._lock:
            now, c = self._clock(), self._config
            started, calls, fails = self._windows.get(key, (now, 0, 0))
            if now - started >= c.window_s:
                started, calls, fails = now, 0, 0
            calls, fails = calls + 1, fails + (0 if ok else 1)
            if calls >= c.min_calls and fails / calls >= c.failure_rate:
                self._open_until[key] = now + c.cooldown_s
                self._windows.pop(key, None)
                return True
            self._windows[key] = (started, calls, fails)
            return False
