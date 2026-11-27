"""Tenant-scoped database transactions (architecture section 16).

Every transaction runs `SET LOCAL app.tenant_id` (and `app.user_id` when there is a user), so
row-level security limits it to one tenant. There is no way to get a connection without a
tenant: `Database.transaction()` raises `MissingTenantError` before touching the database.

    db = Database(postgres_url("WORKFLOW"))
    async with db.transaction("talentbridge") as conn:
        await conn.execute(text("SELECT ..."))

    with tenant_context("talentbridge"):          # or bind the tenant for a whole task
        async with db.transaction() as conn: ...
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from uuid import UUID

from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

_TENANT = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
_tenant: ContextVar[str | None] = ContextVar("lanyard_tenant", default=None)
_user: ContextVar[str | None] = ContextVar("lanyard_user", default=None)


class MissingTenantError(RuntimeError):
    """A database call was made without a tenant context."""


@contextmanager
def tenant_context(tenant_id: str, user_id: UUID | str | None = None) -> Iterator[None]:
    """Bind a tenant (and optionally a user) to database calls made inside the block."""
    tenant_token = _tenant.set(_checked(tenant_id))
    user_token = _user.set(str(user_id) if user_id is not None else None)
    try:
        yield
    finally:
        _user.reset(user_token)
        _tenant.reset(tenant_token)


def current_tenant() -> str:
    """The tenant bound by `tenant_context`; raises `MissingTenantError` if there is none."""
    tenant = _tenant.get()
    if tenant is None:
        raise MissingTenantError("no tenant context: use tenant_context() or pass tenant_id")
    return tenant


def _checked(tenant_id: str) -> str:
    if not isinstance(tenant_id, str) or not _TENANT.match(tenant_id):
        raise MissingTenantError(f"invalid tenant id {tenant_id!r}")
    return tenant_id


class Database:
    """An async engine whose only door is a tenant-scoped transaction."""

    def __init__(self, url: URL | str, *, pool_size: int = 5, echo: bool = False) -> None:
        self._engine: AsyncEngine = create_async_engine(
            url, pool_size=pool_size, pool_pre_ping=True, echo=echo
        )

    @asynccontextmanager
    async def transaction(
        self, tenant_id: str | None = None, *, user_id: UUID | str | None = None
    ) -> AsyncIterator[AsyncConnection]:
        """A transaction with `app.tenant_id` set; commits on success, rolls back on error."""
        tenant = _checked(tenant_id) if tenant_id is not None else current_tenant()
        user = str(user_id) if user_id is not None else _user.get()
        async with self._engine.begin() as connection:
            await connection.execute(
                text("SELECT set_config('app.tenant_id', :tenant, true)"), {"tenant": tenant}
            )
            if user is not None:
                await connection.execute(
                    text("SELECT set_config('app.user_id', :user, true)"), {"user": user}
                )
            yield connection

    async def dispose(self) -> None:
        await self._engine.dispose()
