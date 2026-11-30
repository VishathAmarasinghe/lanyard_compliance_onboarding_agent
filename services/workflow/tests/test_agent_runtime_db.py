"""The agent runtime's database lookups against real Postgres (found broken 2026-11-30).

`find_past_placement` failed on every call in production: psycopg could not type the untyped
`:placement IS NULL` parameter, so each run that used it went to Needs review as TOOL_OUTAGE.
A fake cannot catch that, so these run the real SQL.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from lanyard_workflow.agent.runtime import DbClientDirectory, DbPastPlacements
from sqlalchemy import text
from workflow_testkit import TENANT

if TYPE_CHECKING:
    from conftest import Env

pytestmark = pytest.mark.integration


def _execute(env: Env, sql: str, **params: Any) -> None:
    with env.admin.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
        conn.execute(text(sql), {"t": TENANT, **params})


def _placement(env: Env, ref: str, candidate: uuid.UUID, start: date) -> uuid.UUID:
    placement = uuid.uuid4()
    _execute(
        env,
        "INSERT INTO placements (id, tenant_id, external_ref, candidate_id, client_id, role, "
        "contract_type, country, start_date) VALUES (:id, :t, :ref, :c, 'orbit', "
        "'RF Engineer', 'contractor', 'LK', :start)",
        id=placement,
        ref=ref,
        c=candidate,
        start=start,
    )
    return placement


def _facts(candidate: uuid.UUID, placement: uuid.UUID | None) -> Any:
    return SimpleNamespace(
        tenant_id=TENANT,
        client_id="orbit",
        candidate=SimpleNamespace(candidate_id=candidate),
        placement=SimpleNamespace(placement_id=placement) if placement else None,
    )


async def test_past_placements_are_found_with_and_without_a_current_placement(env: Env) -> None:
    candidate = uuid.uuid4()
    _execute(
        env,
        "INSERT INTO candidates (id, tenant_id, external_ref, full_name, email) "
        "VALUES (:id, :t, 'CA-88', 'Amaya Fernando', 'amaya.fernando@example.test')",
        id=candidate,
    )
    old = date.today() - timedelta(days=400)
    _placement(env, "PL-87", candidate, old)
    current = _placement(env, "PL-88", candidate, date.today() + timedelta(days=10))
    past = DbPastPlacements(env.db)

    with_current = await past.lookup(_facts(candidate, current))
    assert [p.placement_ref for p in with_current] == ["PL-87"]
    assert with_current[0].same_candidate_record

    without = await past.lookup(_facts(candidate, None))
    assert [p.placement_ref for p in without] == ["PL-88", "PL-87"]


async def test_the_client_directory_reads_the_clients_table(env: Env) -> None:
    rows = await DbClientDirectory(env.db).clients(TENANT)
    assert {r[0] for r in rows} == {"lumio", "northbank", "orbit"}
    assert ("orbit", "Orbit", "LK") in rows
