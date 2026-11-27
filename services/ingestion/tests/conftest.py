"""Fixtures for the ingestion integration tests: a real Postgres (migrated, row-level security,
the `lanyard_ingestion` role) and a real Qdrant server with write and read-only keys, both from
the images the local stack runs. Unit tests use none of these."""

from __future__ import annotations

import os
import re
import time
import urllib.request
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass

import pytest
from ingestion_testkit import (
    ADMIN,
    ADMIN_PASSWORD,
    INGESTION_PASSWORD,
    READ_KEY,
    REPO_ROOT,
    TENANT,
    WRITE_KEY,
    PgEnv,
    QdrantServer,
)
from py_common.db import Database
from py_common.vectors import qdrant_client
from qdrant_client import AsyncQdrantClient
from sqlalchemy import URL, create_engine, text

os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")

TEMPLATE = "ingestion_template"


def compose_image(name: str) -> str:
    compose = (REPO_ROOT / "deploy" / "compose" / "infra.yml").read_text(encoding="utf-8")
    match = re.search(rf"image:\s*(\S*{re.escape(name)}\S*)", compose)
    if match is None:
        raise RuntimeError(f"no {name} image in deploy/compose/infra.yml")
    return match.group(1)


@dataclass(frozen=True)
class PgServer:
    host: str
    port: int

    def url(self, database: str, user: str = ADMIN, password: str = ADMIN_PASSWORD) -> URL:
        return URL.create("postgresql+psycopg", user, password, self.host, self.port, database)


@pytest.fixture(scope="session")
def pg_server() -> Iterator[PgServer]:
    from lanyard_db.migrate import migrate_to, set_role_passwords
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer(
        compose_image("postgres"),
        username=ADMIN,
        password=ADMIN_PASSWORD,
        dbname="postgres",
        driver="psycopg",
    ) as container:
        server = PgServer(container.get_container_host_ip(), int(container.get_exposed_port(5432)))
        root = create_engine(server.url("postgres"), isolation_level="AUTOCOMMIT")
        with root.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{TEMPLATE}"'))
        template = create_engine(server.url(TEMPLATE))
        with template.begin() as conn:
            migrate_to(conn, "head")
            set_role_passwords(
                conn,
                {
                    "lanyard_api": "test-api-password",
                    "lanyard_workflow": "test-workflow-password",
                    "lanyard_ingestion": INGESTION_PASSWORD,
                },
            )
            conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
            conn.execute(
                text("INSERT INTO tenants VALUES (:t, 'TalentBridge', 'TB')"), {"t": TENANT}
            )
            for client, name, country in (
                ("lumio", "Lumio", "LK"),
                ("northbank", "Northbank Financial", "GB"),
                ("orbit", "Orbit Telecom", "LK"),
            ):
                conn.execute(
                    text(
                        "INSERT INTO clients (tenant_id, id, name, country, auto_approval, "
                        "automation_enabled, settings, settings_version) "
                        "VALUES (:t, :id, :name, :country, false, true, '{}'::jsonb, 1)"
                    ),
                    {"t": TENANT, "id": client, "name": name, "country": country},
                )
        template.dispose()
        root.dispose()
        yield server


@pytest.fixture
async def pg(pg_server: PgServer) -> AsyncIterator[PgEnv]:
    name = f"ing_{uuid.uuid4().hex[:12]}"
    root = create_engine(pg_server.url("postgres"), isolation_level="AUTOCOMMIT")
    with root.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}" TEMPLATE "{TEMPLATE}"'))
    admin = create_engine(pg_server.url(name))
    url = pg_server.url(name, "lanyard_ingestion", INGESTION_PASSWORD)
    db = Database(url, pool_size=4)
    try:
        yield PgEnv(admin, db, url)
    finally:
        await db.dispose()
        admin.dispose()
        with root.connect() as conn:
            conn.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        root.dispose()


@pytest.fixture(scope="session")
def qdrant_server() -> Iterator[QdrantServer]:
    from testcontainers.core.container import DockerContainer

    container = (
        DockerContainer(compose_image("qdrant/qdrant"))
        .with_env("QDRANT__SERVICE__API_KEY", WRITE_KEY)
        .with_env("QDRANT__SERVICE__READ_ONLY_API_KEY", READ_KEY)
        .with_env("QDRANT__TELEMETRY_DISABLED", "true")
        .with_exposed_ports(6333)
    )
    with container:
        url = f"http://{container.get_container_host_ip()}:{container.get_exposed_port(6333)}"
        deadline = time.monotonic() + 90
        while True:
            try:
                with urllib.request.urlopen(f"{url}/readyz", timeout=2) as response:  # noqa: S310
                    if response.status == 200:
                        break
            except OSError:
                pass
            if time.monotonic() > deadline:
                raise TimeoutError("Qdrant did not become ready")
            time.sleep(0.5)
        yield QdrantServer(url)


@pytest.fixture
async def qdrant(qdrant_server: QdrantServer) -> AsyncIterator[AsyncQdrantClient]:
    """A write-key client on an empty server (every collection is deleted after the test)."""
    client = qdrant_client("write", qdrant_server.settings())
    yield client
    for collection in (await client.get_collections()).collections:
        await client.delete_collection(collection.name)
    await client.close()
