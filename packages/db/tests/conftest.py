"""Fixtures for the database tests.

Integration tests (marked `integration`) run against a real Postgres started by Testcontainers,
with the same image as the local stack (deploy/compose/infra.yml). Each test gets a fresh
database on that server, so tests never see each other's rows.
"""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from lanyard_db.migrate import migrate_to, set_role_passwords
from lanyard_db.settings import DatabaseSettings
from sqlalchemy import Engine, create_engine, text

REPO_ROOT = Path(__file__).resolve().parents[3]
ADMIN_PASSWORD = "test-admin-password"  # noqa: S105 - a throwaway test container
ROLE_PASSWORDS = {
    "lanyard_api": "test-api-password",
    "lanyard_workflow": "test-workflow-password",
    "lanyard_ingestion": "test-ingestion-password",
    "lanyard_mcp": "test-mcp-password",
    "lanyard_prompts": "test-prompts-password",
    "lanyard_prompt_watchdog": "test-prompt-watchdog-password",
    "lanyard_readonly": "test-readonly-password",
}

# The fixtures stop their containers themselves, so the Ryuk reaper (which only cleans up after a
# crashed run) is off: on Docker Desktop it cannot mount the per-user socket, and it starts flakily.
os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")


def postgres_image() -> str:
    """The Postgres image the local stack runs, so tests use the same server version."""
    compose = (REPO_ROOT / "deploy" / "compose" / "infra.yml").read_text(encoding="utf-8")
    match = re.search(r"image:\s*(postgres:\S+)", compose)
    if match is None:
        raise RuntimeError("no postgres image in deploy/compose/infra.yml")
    return match.group(1)


@pytest.fixture(scope="session")
def pg_server() -> Iterator[DatabaseSettings]:
    """One Postgres server for the whole session (admin login on the `postgres` database)."""
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer(
        postgres_image(),
        username="lanyard_admin",
        password=ADMIN_PASSWORD,
        dbname="postgres",
        driver="psycopg",
    ) as container:
        yield DatabaseSettings(
            host=container.get_container_host_ip(),
            port=int(container.get_exposed_port(5432)),
            database="postgres",
            admin_user="lanyard_admin",
            admin_password=ADMIN_PASSWORD,
        )


@pytest.fixture
def empty_database(pg_server: DatabaseSettings) -> Iterator[DatabaseSettings]:
    """A brand-new, empty database; dropped after the test."""
    name = f"test_{uuid.uuid4().hex[:12]}"
    server = create_engine(pg_server.url(), isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    settings = DatabaseSettings(
        host=pg_server.host,
        port=pg_server.port,
        database=name,
        admin_user=pg_server.admin_user,
        admin_password=pg_server.admin_password,
    )
    try:
        yield settings
    finally:
        with server.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        server.dispose()


@pytest.fixture
def migrated_database(empty_database: DatabaseSettings) -> DatabaseSettings:
    """A database at the latest revision, with the service role passwords set."""
    engine = create_engine(empty_database.url())
    with engine.begin() as connection:
        migrate_to(connection, "head")
        set_role_passwords(connection, ROLE_PASSWORDS)
    engine.dispose()
    return empty_database


@pytest.fixture
def connect(migrated_database: DatabaseSettings) -> Iterator[Callable[..., Engine]]:
    """Open an engine as the admin role, or as a service role: `connect("lanyard_api")`."""
    engines: list[Engine] = []

    def _connect(role: str | None = None, **kwargs: Any) -> Engine:
        if role is None:
            engine = create_engine(migrated_database.url(), **kwargs)
        else:
            engine = create_engine(migrated_database.url(role, ROLE_PASSWORDS[role]), **kwargs)
        engines.append(engine)
        return engine

    yield _connect
    for engine in engines:
        engine.dispose()
