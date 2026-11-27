"""Shared helpers and server handles for the platform tests (imported by conftest and tests)."""

from __future__ import annotations

import base64
import json
import re
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import URL

REPO_ROOT = Path(__file__).resolve().parents[3]
ADMIN = "lanyard_admin"
ADMIN_PASSWORD = "test-admin-password"  # noqa: S105 - throwaway test containers
ROLE_PASSWORDS = {
    "lanyard_api": "test-api-password",
    "lanyard_workflow": "test-workflow-password",
    "lanyard_ingestion": "test-ingestion-password",
}
TEST_RETRY_DELAYS_MS = (200, 200, 200)


def compose_image(name: str) -> str:
    """The image the local stack runs for a service, so tests use the same version."""
    compose = (REPO_ROOT / "deploy" / "compose" / "infra.yml").read_text(encoding="utf-8")
    match = re.search(rf"image:\s*(\S*{re.escape(name)}\S*)", compose)
    if match is None:
        raise RuntimeError(f"no {name} image in deploy/compose/infra.yml")
    return match.group(1)


def wait_until(check: Any, timeout: float = 90.0, what: str = "service") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if check():
                return
        except Exception:  # noqa: S110 - still starting; retry until the deadline
            pass
        time.sleep(0.5)
    raise TimeoutError(f"{what} did not become ready in {timeout}s")


@dataclass(frozen=True)
class PostgresServer:
    host: str
    port: int

    def url(self, database: str, user: str = ADMIN, password: str = ADMIN_PASSWORD) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=user,
            password=password,
            host=self.host,
            port=self.port,
            database=database,
        )


@dataclass(frozen=True)
class MigratedDatabase:
    server: PostgresServer
    name: str

    def admin_url(self) -> URL:
        return self.server.url(self.name)

    def role_url(self, role: str) -> URL:
        return self.server.url(self.name, role, ROLE_PASSWORDS[role])


@dataclass(frozen=True)
class RabbitServer:
    host: str
    amqp_port: int
    http_port: int

    def api(self, method: str, path: str, body: Any = None) -> Any:
        request = urllib.request.Request(
            f"http://{self.host}:{self.http_port}/api{path}",
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={
                "content-type": "application/json",
                "authorization": "Basic "
                + base64.b64encode(f"{ADMIN}:{ADMIN_PASSWORD}".encode()).decode(),
            },
        )
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
            payload = response.read()
        return json.loads(payload) if payload else None

    def amqp_url(self, vhost: str) -> str:
        return f"amqp://{ADMIN}:{ADMIN_PASSWORD}@{self.host}:{self.amqp_port}/{vhost}"


@dataclass(frozen=True)
class S3Server:
    endpoint: str


def exposed_port(container: Any, port: int) -> int:
    """The host port for a container port, waiting until Docker has published it."""
    found: list[int] = []

    def published() -> bool:
        found.append(int(container.get_exposed_port(port)))
        return True

    wait_until(published, timeout=60, what=f"port {port}")
    return found[-1]
