"""Client tokens from the database (SPEC-32 section 9): a token issued in the app answers for
its client only; a revoked one stops at once when the server hears the notice, and within the
cache time when it does not."""

from __future__ import annotations

import asyncio
import hashlib

import pytest
from conftest import ADMIN, ADMIN_PASSWORD
from lanyard_mcp_server.tokens import DbTokens
from py_common.db import Database
from sqlalchemy import URL, create_engine, text

pytestmark = pytest.mark.integration

TOKEN = "lny_specimen_synthetic_token_for_orbit_0001"  # noqa: S105 - a synthetic test value


def _admin(database: URL) -> URL:
    return database.set(username=ADMIN, password=ADMIN_PASSWORD)


def _issue(database: URL, token: str, client: str = "orbit") -> None:
    engine = create_engine(_admin(database))
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO mcp_client_tokens (tenant_id, client_id, label, token_sha256) "
                "VALUES ('talentbridge', :c, 'Orbit assistant', :h)"
            ),
            {"c": client, "h": hashlib.sha256(token.encode()).hexdigest()},
        )
    engine.dispose()


def _revoke(database: URL, token: str) -> None:
    engine = create_engine(_admin(database))
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE mcp_client_tokens SET revoked_at = now() WHERE token_sha256 = :h"),
            {"h": hashlib.sha256(token.encode()).hexdigest()},
        )
    engine.dispose()


async def test_an_issued_token_names_its_client_and_a_revoke_stops_it(
    database: URL, mcp_db: Database
) -> None:
    _issue(database, TOKEN)
    tokens = DbTokens(mcp_db, "talentbridge", cache_s=60)
    caller = await tokens.resolve(TOKEN)
    assert caller is not None and caller.client_id == "orbit"
    assert await tokens.resolve("lny_not_a_token_anyone_was_given") is None
    assert await tokens.resolve(TOKEN + "x") is None

    stop = asyncio.Event()
    dsn = database.set(drivername="postgresql").render_as_string(hide_password=False)
    listener = asyncio.create_task(tokens.listen(dsn, stop))
    await asyncio.sleep(0.5)
    _revoke(database, TOKEN)
    for _ in range(50):
        if await tokens.resolve(TOKEN) is None:
            break
        await asyncio.sleep(0.1)
    assert await tokens.resolve(TOKEN) is None
    stop.set()
    listener.cancel()


async def test_without_a_notice_the_cache_time_limits_a_revoked_token(
    database: URL, mcp_db: Database
) -> None:
    _issue(database, TOKEN)
    now = [0.0]
    tokens = DbTokens(mcp_db, "talentbridge", cache_s=60, clock=lambda: now[0])
    assert await tokens.resolve(TOKEN) is not None
    _revoke(database, TOKEN)
    assert await tokens.resolve(TOKEN) is not None  # still cached
    now[0] = 61.0
    assert await tokens.resolve(TOKEN) is None


async def test_another_tenants_token_is_refused(database: URL, mcp_db: Database) -> None:
    _issue(database, TOKEN)
    assert await DbTokens(mcp_db, "other-tenant").resolve(TOKEN) is None
