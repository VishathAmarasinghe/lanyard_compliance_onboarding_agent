"""Client tokens from the database (SPEC-32 section 9).

An admin issues a token for one client in *Admin → MCP → Outside assistants*; the database keeps
only its SHA-256 hash. The server checks a presented token's hash with
`app.mcp_token_lookup(tenant, hash)`, a function its database role may run but whose table it
cannot read. Answers are cached for `MCP_SERVER_TOKEN_CACHE_S` (60 s by default), so a revoke
takes effect within that time even if no notice arrives; a revoke also announces the hash on
`lanyard_mcp_tokens`, and a listener drops it from the cache at once.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import time
from collections import OrderedDict
from collections.abc import Callable

from py_common.db import Database
from sqlalchemy import text

from lanyard_mcp_server.credentials import Caller

log = logging.getLogger(__name__)

CHANNEL = "lanyard_mcp_tokens"
MAX_ENTRIES = 2000
MISS_TTL_S = 5.0


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class DbTokens:
    """Resolves a bearer token to its client through the database, with a short cache."""

    def __init__(
        self,
        db: Database,
        tenant_id: str,
        *,
        cache_s: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._db = db
        self._tenant = tenant_id
        self._cache_s = cache_s
        self._clock = clock
        self._cache: OrderedDict[str, tuple[float, Caller | None]] = OrderedDict()

    def forget(self, digest: str) -> None:
        self._cache.pop(digest, None)

    async def resolve(self, token: str) -> Caller | None:
        if len(token) < 20:
            return None
        digest = token_hash(token)
        now = self._clock()
        cached = self._cache.get(digest)
        if cached is not None and cached[0] > now:
            return cached[1]
        async with self._db.transaction(self._tenant) as conn:
            row = (
                await conn.execute(
                    text("SELECT client_id FROM app.mcp_token_lookup(:t, :h)"),
                    {"t": self._tenant, "h": digest},
                )
            ).first()
        caller = Caller(self._tenant, str(row.client_id)) if row is not None else None
        self._cache[digest] = (now + (self._cache_s if caller else MISS_TTL_S), caller)
        self._cache.move_to_end(digest)
        while len(self._cache) > MAX_ENTRIES:
            self._cache.popitem(last=False)
        return caller

    async def listen(self, dsn: str, stop: asyncio.Event) -> None:
        """Drop revoked tokens from the cache as soon as the database announces them."""
        import psycopg

        while not stop.is_set():
            try:
                async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
                    await conn.execute(f"LISTEN {CHANNEL}")
                    async for notice in conn.notifies():
                        self.forget(notice.payload)
                        if stop.is_set():
                            break
            except Exception as error:
                log.warning("token notices unavailable: %s", type(error).__name__)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=10)


__all__ = ["CHANNEL", "DbTokens", "token_hash"]
