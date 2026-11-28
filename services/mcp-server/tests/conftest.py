"""Fixtures for the MCP server tests: a real Postgres (Testcontainers, the stack's image) at the
latest migration, with two clients' cases, and the server running on a free local port."""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlalchemy import URL, create_engine, text

os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")

REPO_ROOT = Path(__file__).resolve().parents[3]
ADMIN = "lanyard_admin"
ADMIN_PASSWORD = "test-admin-password"  # noqa: S105 - throwaway test container
MCP_PASSWORD = "test-mcp-password"  # noqa: S105 - throwaway test container
TENANT = "talentbridge"


def compose_image(name: str) -> str:
    compose = (REPO_ROOT / "deploy" / "compose" / "infra.yml").read_text(encoding="utf-8")
    match = re.search(rf"image:\s*(\S*{re.escape(name)}\S*)", compose)
    assert match is not None
    return match.group(1)


@dataclass(frozen=True)
class Server:
    host: str
    port: int

    def url(self, database: str, user: str = ADMIN, password: str = ADMIN_PASSWORD) -> URL:
        return URL.create("postgresql+psycopg", user, password, self.host, self.port, database)


@pytest.fixture(scope="session")
def pg() -> Iterator[Server]:
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer(
        compose_image("postgres"),
        username=ADMIN,
        password=ADMIN_PASSWORD,
        dbname="postgres",
        driver="psycopg",
    ) as container:
        yield Server(container.get_container_host_ip(), int(container.get_exposed_port(5432)))


SEED = """
INSERT INTO tenants VALUES ('talentbridge', 'TalentBridge', 'TB');
INSERT INTO clients (tenant_id, id, name, country, auto_approval, automation_enabled, settings,
                     settings_version)
VALUES ('talentbridge', 'northbank', 'Northbank Financial', 'GB', false, true, '{}', 1),
       ('talentbridge', 'orbit', 'Orbit Telecom', 'LK', false, true, '{}', 1);
INSERT INTO candidates (id, tenant_id, external_ref, full_name) VALUES
  ('00000000-0000-7000-8000-000000000001', 'talentbridge', 'C-1', 'Priya Shah'),
  ('00000000-0000-7000-8000-000000000002', 'talentbridge', 'C-2', 'Nimal Perera'),
  ('00000000-0000-7000-8000-000000000003', 'talentbridge', 'C-3', 'Priya Fernando');
INSERT INTO placements (id, tenant_id, external_ref, candidate_id, client_id, role,
                        contract_type, country, start_date) VALUES
  ('00000000-0000-7000-8000-0000000000a1', 'talentbridge', 'P-1',
   '00000000-0000-7000-8000-000000000001', 'northbank', 'Analyst', 'permanent', 'GB',
   '2026-12-14'),
  ('00000000-0000-7000-8000-0000000000a2', 'talentbridge', 'P-2',
   '00000000-0000-7000-8000-000000000002', 'orbit', 'RF Engineer', 'contractor', 'LK',
   '2026-12-07'),
  ('00000000-0000-7000-8000-0000000000a3', 'talentbridge', 'P-3',
   '00000000-0000-7000-8000-000000000003', 'orbit', 'Tester', 'contractor', 'LK',
   '2026-12-21');
INSERT INTO cases (id, tenant_id, client_id, candidate_id, placement_id, start_date, state)
VALUES
  ('TB-2026-0101', 'talentbridge', 'northbank', '00000000-0000-7000-8000-000000000001',
   '00000000-0000-7000-8000-0000000000a1', '2026-12-14', 'needs_review'),
  ('TB-2026-0102', 'talentbridge', 'orbit', '00000000-0000-7000-8000-000000000002',
   '00000000-0000-7000-8000-0000000000a2', '2026-12-07', 'waiting_on_candidate'),
  ('TB-2026-0103', 'talentbridge', 'orbit', '00000000-0000-7000-8000-000000000003',
   '00000000-0000-7000-8000-0000000000a3', '2026-12-21', 'needs_review');
INSERT INTO decisions (tenant_id, case_id, case_version, final_route, reasons, items) VALUES
  ('talentbridge', 'TB-2026-0101', 1, 'needs_review',
   '[{"code": "RTW_CHECK_NOT_RECORDED",
      "text": "No right-to-work check is recorded for share code W12345678 (SPECIMEN)."}]',
   '[{"requirement_id": "uk.rtw", "status": "uncertain"},
     {"requirement_id": "agency.photo_id", "status": "satisfied"}]'),
  ('talentbridge', 'TB-2026-0102', 1, 'waiting_on_candidate', '[]',
   '[{"requirement_id": "orbit.police_clearance", "status": "missing"}]'),
  ('talentbridge', 'TB-2026-0103', 1, 'needs_review',
   '[{"code": "NAME_MISMATCH", "text": "Names differ between NIC and contract."}]', '[]');
"""


@pytest.fixture
def database(pg: Server) -> Iterator[URL]:
    """A fresh migrated, seeded database; yields the URL for the `lanyard_mcp` role."""
    from lanyard_db.migrate import migrate_to, set_role_passwords

    name = f"mcp_{uuid.uuid4().hex[:12]}"
    root = create_engine(pg.url("postgres"), isolation_level="AUTOCOMMIT")
    with root.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    admin = create_engine(pg.url(name))
    with admin.begin() as conn:
        migrate_to(conn, "head")
        set_role_passwords(conn, {"lanyard_mcp": MCP_PASSWORD})
        for statement in SEED.split(";\n"):
            if statement.strip():
                conn.execute(text(statement))
    admin.dispose()
    try:
        yield pg.url(name, "lanyard_mcp", MCP_PASSWORD).set(drivername="postgresql+psycopg")
    finally:
        with root.connect() as conn:
            conn.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        root.dispose()


@pytest.fixture
async def mcp_db(database: URL) -> AsyncIterator[object]:
    from py_common.db import Database

    db = Database(database, pool_size=2)
    try:
        yield db
    finally:
        await db.dispose()
