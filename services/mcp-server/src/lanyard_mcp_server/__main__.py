"""`python -m lanyard_mcp_server`: serve the read-only Lanyard MCP server (SPEC-19 R19-5)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from typing import Any

import uvicorn
from py_common.db import Database
from py_common.log import configure_logging
from py_common.messaging.connection import connect
from py_common.messaging.rpc import RpcClient
from py_common.settings import ServiceSettings, postgres_url, rabbitmq_url
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from lanyard_mcp_server.cases import CaseReader
from lanyard_mcp_server.policy import PolicyLookup
from lanyard_mcp_server.server import build_app
from lanyard_mcp_server.tokens import DbTokens

log = logging.getLogger("lanyard_mcp_server")


class McpServerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MCP_SERVER_", extra="ignore")

    host: str = "0.0.0.0"  # noqa: S104 - container port
    port: int = 8095
    tenant: str = "talentbridge"
    token_cache_s: float = Field(default=60.0, ge=1, le=600)
    """How long a token's answer is cached; a revoke also clears it at once (NOTIFY)."""
    allowed_hosts: str = "localhost:*,127.0.0.1:*,mcp-server:*"
    rpc_timeout_s: float = Field(default=10.0, gt=0, le=60)
    policy_lookup: bool = True
    """Answer `policy_lookup` over `rpc.knowledge`; needs `RABBITMQ_MCP_PASSWORD`."""
    db_pool_size: int = Field(default=4, ge=1, le=50)


class LazyRpc:
    """Connects to the broker on first use and again after a lost connection."""

    def __init__(self, url: str, timeout_s: float) -> None:
        self._url = url
        self._timeout_s = timeout_s
        self._client: RpcClient | None = None
        self._connection: Any = None
        self._lock = asyncio.Lock()

    async def request(self, queue: str, tenant: str, body: Any) -> Any:
        async with self._lock:
            if self._client is None or self._connection is None or self._connection.is_closed:
                self._connection = await connect(self._url, name="mcp-server")
                self._client = RpcClient(
                    self._connection, user="lanyard_mcp", timeout_s=self._timeout_s
                )
            client = self._client
        return await client.request(queue, tenant, body)

    async def aclose(self) -> None:
        if self._connection is not None:
            await self._connection.close()


@contextlib.asynccontextmanager
async def _runtime(settings: McpServerSettings) -> AsyncIterator[tuple[Database, LazyRpc | None]]:
    db = Database(postgres_url("MCP"), pool_size=settings.db_pool_size)
    rpc = LazyRpc(rabbitmq_url("mcp"), settings.rpc_timeout_s) if settings.policy_lookup else None
    try:
        yield db, rpc
    finally:
        if rpc is not None:
            await rpc.aclose()
        await db.dispose()


async def serve() -> None:
    settings = McpServerSettings()
    service = ServiceSettings(service_name="mcp-server")
    configure_logging(service.service_name, service.log_level)
    async with _runtime(settings) as (db, rpc):
        # Tokens are issued and revoked in the app (SPEC-32); only their hashes are stored.
        tokens = DbTokens(db, settings.tenant, cache_s=settings.token_cache_s)
        stop = asyncio.Event()
        listener = asyncio.create_task(
            tokens.listen(
                postgres_url("MCP")
                .set(drivername="postgresql")
                .render_as_string(hide_password=False),
                stop,
            )
        )
        app = build_app(
            CaseReader(db),
            PolicyLookup(rpc),
            tokens,
            allowed_hosts=[h.strip() for h in settings.allowed_hosts.split(",") if h.strip()],
        )
        config = uvicorn.Config(
            app, host=settings.host, port=settings.port, log_level="info", access_log=False
        )
        try:
            await uvicorn.Server(config).serve()
        finally:
            stop.set()
            listener.cancel()


def main() -> None:
    asyncio.run(serve())


if __name__ == "__main__":
    main()
