"""Fixtures for the platform tests.

Integration tests (marked `integration`) run against real Postgres, RabbitMQ and SeaweedFS
containers started by Testcontainers, with the same images as the local stack
(deploy/compose/infra.yml). Each test gets a fresh database and a fresh RabbitMQ vhost loaded
with the real topology from deploy/rabbitmq/generate_definitions.py, with short retry delays.
"""

from __future__ import annotations

import importlib.util
import json
import os
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from platform_testkit import (
    ADMIN,
    ADMIN_PASSWORD,
    REPO_ROOT,
    ROLE_PASSWORDS,
    TEST_RETRY_DELAYS_MS,
    MigratedDatabase,
    PostgresServer,
    RabbitServer,
    S3Server,
    compose_image,
    exposed_port,
    wait_until,
)
from sqlalchemy import create_engine, text

# The fixtures stop their containers themselves, so the Ryuk reaper (which only cleans up after a
# crashed run) is off: on Docker Desktop it cannot mount the per-user socket, and it starts flakily.
os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")


# --------------------------------------------------------------------------------- postgres


@pytest.fixture(scope="session")
def pg_server() -> Iterator[PostgresServer]:
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer(
        compose_image("postgres"),
        username=ADMIN,
        password=ADMIN_PASSWORD,
        dbname="postgres",
        driver="psycopg",
    ) as container:
        yield PostgresServer(
            container.get_container_host_ip(), int(container.get_exposed_port(5432))
        )


@pytest.fixture
def database(pg_server: PostgresServer) -> Iterator[MigratedDatabase]:
    """A fresh database at the latest migration, with TalentBridge and a second tenant."""
    from lanyard_db.migrate import migrate_to, set_role_passwords

    name = f"test_{uuid.uuid4().hex[:12]}"
    server = create_engine(pg_server.url("postgres"), isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    db = MigratedDatabase(pg_server, name)
    engine = create_engine(db.admin_url())
    with engine.begin() as connection:
        migrate_to(connection, "head")
        set_role_passwords(connection, ROLE_PASSWORDS)
        connection.execute(
            text(
                "INSERT INTO tenants VALUES ('talentbridge', 'TalentBridge', 'TB'), "
                "('rival', 'Rival Staffing', 'RS')"
            )
        )
    engine.dispose()
    try:
        yield db
    finally:
        with server.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        server.dispose()


# --------------------------------------------------------------------------------- rabbitmq


def _definitions(vhost: str) -> dict[str, Any]:
    """The real topology, with short retry delays and the vhost renamed for one test."""
    path = REPO_ROOT / "deploy" / "rabbitmq" / "generate_definitions.py"
    spec = importlib.util.spec_from_file_location("generate_definitions", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    setattr(module, "RETRY_DELAYS_MS", TEST_RETRY_DELAYS_MS)  # noqa: B010 - patch a loaded script
    rendered = json.dumps(module.build()).replace('"vhost": "lanyard"', f'"vhost": "{vhost}"')
    definitions: dict[str, Any] = json.loads(rendered)
    definitions["vhosts"] = [{"name": vhost, "metadata": {"default_queue_type": "quorum"}}]
    return definitions


@pytest.fixture(scope="session")
def rabbit_server() -> Iterator[RabbitServer]:
    from testcontainers.core.container import DockerContainer

    container = (
        DockerContainer(compose_image("rabbitmq"))
        .with_env("RABBITMQ_DEFAULT_USER", ADMIN)
        .with_env("RABBITMQ_DEFAULT_PASS", ADMIN_PASSWORD)
        .with_exposed_ports(5672, 15672)
    )
    with container:
        server = RabbitServer(
            container.get_container_host_ip(),
            exposed_port(container, 5672),
            exposed_port(container, 15672),
        )
        wait_until(lambda: server.api("GET", "/overview") is not None, what="RabbitMQ")
        wait_until(lambda: server.api("GET", "/health/checks/alarms") is not None, what="RabbitMQ")
        yield server


@pytest.fixture
def rabbit_vhost(rabbit_server: RabbitServer) -> Iterator[str]:
    """A fresh vhost with the full topology; yields its AMQP URL for the admin user."""
    vhost = f"t_{uuid.uuid4().hex[:10]}"
    rabbit_server.api("POST", "/definitions", _definitions(vhost))
    rabbit_server.api(
        "PUT", f"/permissions/{vhost}/{ADMIN}", {"configure": ".*", "write": ".*", "read": ".*"}
    )
    try:
        yield rabbit_server.amqp_url(vhost)
    finally:
        rabbit_server.api("DELETE", f"/vhosts/{vhost}")


# -------------------------------------------------------------------------------- seaweedfs


@pytest.fixture(scope="session")
def s3_server() -> Iterator[S3Server]:
    from testcontainers.core.container import DockerContainer

    container = (
        DockerContainer(compose_image("seaweedfs"))
        .with_command("server -dir=/data -ip.bind=0.0.0.0 -s3 -s3.port=8333")
        .with_exposed_ports(8333)
    )
    with container:
        port = exposed_port(container, 8333)
        endpoint = f"http://{container.get_container_host_ip()}:{port}"

        def ready() -> bool:
            try:
                urllib.request.urlopen(endpoint, timeout=2)
            except urllib.error.HTTPError:
                return True  # any S3 answer, even an error, means it is up
            return True

        wait_until(ready, what="SeaweedFS")
        yield S3Server(endpoint)


# -------------------------------------------------------------------------------- valkey


@pytest.fixture(scope="session")
def valkey_server() -> Iterator[tuple[str, int]]:
    """A throwaway Valkey (same image as the stack), default user, no persistence."""
    from testcontainers.core.container import DockerContainer
    from valkey import Valkey

    container = (
        DockerContainer(compose_image("valkey"))
        .with_command("valkey-server --save '' --appendonly no")
        .with_exposed_ports(6379)
    )
    with container:
        host, port = container.get_container_host_ip(), exposed_port(container, 6379)
        wait_until(lambda: Valkey(host=host, port=port).ping(), what="Valkey")
        yield host, port
