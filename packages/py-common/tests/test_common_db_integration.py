"""Tenant-scoped transactions against a real Postgres (SPEC-04 acceptance; needs Docker)."""

from __future__ import annotations

import asyncio

import pytest
from platform_testkit import MigratedDatabase
from py_common.db import Database, MissingTenantError, tenant_context
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.integration


def test_transactions_are_limited_to_their_tenant(database: MigratedDatabase) -> None:
    async def scenario() -> None:
        db = Database(database.role_url("lanyard_workflow"))
        try:
            for tenant, case_id in (("talentbridge", "TB-2026-0001"), ("rival", "RS-2026-0001")):
                async with db.transaction(tenant) as conn:
                    await conn.execute(
                        text("INSERT INTO cases (id, tenant_id, triage) VALUES (:id, :t, true)"),
                        {"id": case_id, "t": tenant},
                    )
            async with db.transaction("talentbridge") as conn:
                seen = (await conn.execute(text("SELECT id FROM cases"))).scalars().all()
            assert seen == ["TB-2026-0001"]
            with tenant_context("rival"):
                async with db.transaction() as conn:
                    seen = (await conn.execute(text("SELECT id FROM cases"))).scalars().all()
            assert seen == ["RS-2026-0001"]
        finally:
            await db.dispose()

    asyncio.run(scenario())


def test_a_database_call_without_a_tenant_raises(database: MigratedDatabase) -> None:
    async def scenario() -> None:
        db = Database(database.role_url("lanyard_workflow"))
        try:
            with pytest.raises(MissingTenantError):
                async with db.transaction():
                    pass
        finally:
            await db.dispose()

    asyncio.run(scenario())


def test_the_tenant_setting_does_not_leak_between_transactions(database: MigratedDatabase) -> None:
    async def scenario() -> None:
        db = Database(database.role_url("lanyard_workflow"), pool_size=1)
        try:
            async with db.transaction("talentbridge") as conn:
                await conn.execute(text("SELECT 1"))
            async with db.transaction("rival") as conn:
                tenant = (await conn.execute(text("SELECT app.tenant_id()"))).scalar()
            assert tenant == "rival"
        finally:
            await db.dispose()

    asyncio.run(scenario())


def test_a_write_for_another_tenant_is_refused(database: MigratedDatabase) -> None:
    async def scenario() -> None:
        db = Database(database.role_url("lanyard_workflow"))
        try:
            with pytest.raises(DBAPIError, match="row-level security"):
                async with db.transaction("talentbridge") as conn:
                    await conn.execute(
                        text(
                            "INSERT INTO cases (id, tenant_id, triage) "
                            "VALUES ('RS-2026-0002', 'rival', true)"
                        )
                    )
        finally:
            await db.dispose()

    asyncio.run(scenario())
