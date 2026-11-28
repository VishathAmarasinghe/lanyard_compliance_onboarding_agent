"""Database connection settings, read from the environment (`.env` locally, SOPS on the VM).

Migrations and the seed run as the admin role. Each service connects with its own role
(architecture sections 7 and 20); the role names are fixed by the migrations, and `make migrate`
sets their passwords from the environment.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy import URL

SERVICE_ROLES: dict[str, str] = {
    "lanyard_api": "POSTGRES_API",
    "lanyard_workflow": "POSTGRES_WORKFLOW",
    "lanyard_ingestion": "POSTGRES_INGESTION",
    "lanyard_mcp": "POSTGRES_MCP",
    "lanyard_prompts": "POSTGRES_PROMPTS",
    "lanyard_prompt_watchdog": "POSTGRES_PROMPT_WATCHDOG",
    "lanyard_readonly": "POSTGRES_READONLY",
}
"""Login role name to the prefix of its `*_USER` and `*_PASSWORD` environment variables."""

OPTIONAL_ROLES: frozenset[str] = frozenset(
    {"lanyard_mcp", "lanyard_prompts", "lanyard_prompt_watchdog", "lanyard_readonly"}
)
"""Roles of optional services (the read-only MCP server, SPEC-19 R19-5; CI's prompt promotion
and the prompt watchdog, SPEC-22; the database UI's read-only role, SPEC-25 R25-5): without a
password in the environment they are left without one, and so cannot log in."""


class SettingsMissingError(RuntimeError):
    """A required environment variable is not set."""


def _require(env: Mapping[str, str], name: str) -> str:
    value = env.get(name)
    if not value:
        raise SettingsMissingError(f"{name} is not set; copy .env.example to .env")
    return value


@dataclass(frozen=True)
class DatabaseSettings:
    """Where the database is and how the admin role logs in."""

    host: str
    port: int
    database: str
    admin_user: str
    admin_password: str

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> DatabaseSettings:
        env = os.environ if env is None else env
        return cls(
            host=env.get("POSTGRES_HOST", "127.0.0.1"),
            port=int(env.get("POSTGRES_HOST_PORT", "5433")),
            database=_require(env, "POSTGRES_DB"),
            admin_user=_require(env, "POSTGRES_ADMIN_USER"),
            admin_password=_require(env, "POSTGRES_ADMIN_PASSWORD"),
        )

    def url(self, user: str | None = None, password: str | None = None) -> URL:
        """A psycopg URL for the admin role, or for another role when given."""
        return URL.create(
            "postgresql+psycopg",
            username=user or self.admin_user,
            password=password if user else self.admin_password,
            host=self.host,
            port=self.port,
            database=self.database,
        )


def service_role_passwords(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Each service role's password from the environment, checking its user name matches."""
    env = os.environ if env is None else env
    passwords: dict[str, str] = {}
    for role, prefix in SERVICE_ROLES.items():
        user = env.get(f"{prefix}_USER", role)
        if user != role:
            raise SettingsMissingError(
                f"{prefix}_USER is {user!r}, but the migrations create the role {role!r}"
            )
        if role in OPTIONAL_ROLES and not env.get(f"{prefix}_PASSWORD"):
            continue
        passwords[role] = _require(env, f"{prefix}_PASSWORD")
    return passwords
