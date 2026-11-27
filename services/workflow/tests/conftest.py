"""Fixtures for the workflow tests: a real Postgres (Testcontainers, the stack's image), migrated
once into a template database with the checkpoint tables, cloned fresh for every test."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass

import pytest
from lanyard_workflow import checkpoints
from py_common.db import Database
from sqlalchemy import URL, Engine, create_engine, text
from workflow_testkit import ADMIN, ADMIN_PASSWORD, ROLE_PASSWORDS, Seed, compose_image, seed

os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")

TEMPLATE = "workflow_template"


@dataclass(frozen=True)
class Server:
    host: str
    port: int

    def url(self, database: str, user: str = ADMIN, password: str = ADMIN_PASSWORD) -> URL:
        return URL.create("postgresql+psycopg", user, password, self.host, self.port, database)


@pytest.fixture(scope="session")
def server() -> Iterator[Server]:
    from lanyard_db.migrate import migrate_to, set_role_passwords
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer(
        compose_image("postgres"),
        username=ADMIN,
        password=ADMIN_PASSWORD,
        dbname="postgres",
        driver="psycopg",
    ) as container:
        found = Server(container.get_container_host_ip(), int(container.get_exposed_port(5432)))
        root = create_engine(found.url("postgres"), isolation_level="AUTOCOMMIT")
        with root.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{TEMPLATE}"'))
        template = create_engine(found.url(TEMPLATE))
        with template.begin() as conn:
            migrate_to(conn, "head")
            set_role_passwords(conn, ROLE_PASSWORDS)
        template.dispose()
        import asyncio

        asyncio.run(
            checkpoints.setup(
                found.url(TEMPLATE)
                .set(drivername="postgresql")
                .render_as_string(hide_password=False)
            )
        )
        root.dispose()
        yield found


@dataclass
class Env:
    server: Server
    name: str
    admin: Engine
    db: Database
    seed: Seed

    def workflow_conninfo(self) -> str:
        url = self.server.url(self.name, "lanyard_workflow", ROLE_PASSWORDS["lanyard_workflow"])
        return url.set(drivername="postgresql").render_as_string(hide_password=False)


@pytest.fixture
async def env(server: Server) -> AsyncIterator[Env]:
    name = f"wf_{uuid.uuid4().hex[:12]}"
    root = create_engine(server.url("postgres"), isolation_level="AUTOCOMMIT")
    with root.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}" TEMPLATE "{TEMPLATE}"'))
    admin = create_engine(server.url(name))
    db = Database(
        server.url(name, "lanyard_workflow", ROLE_PASSWORDS["lanyard_workflow"]), pool_size=10
    )
    try:
        yield Env(server, name, admin, db, seed(admin))
    finally:
        await db.dispose()
        admin.dispose()
        with root.connect() as conn:
            conn.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        root.dispose()
