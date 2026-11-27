"""Settings from the environment (pydantic-settings): `.env` locally, SOPS on the VM.

Every service has its own credentials for each store (architecture sections 7 and 20), so the
credentials are read per role: `postgres_url("WORKFLOW")` uses `POSTGRES_WORKFLOW_USER` and
`POSTGRES_WORKFLOW_PASSWORD`. Hosts and ports default to the local stack's published ports;
in containers, compose sets `POSTGRES_HOST=postgres` and the internal ports.
"""

from __future__ import annotations

from typing import Literal

import yarl
from lanyard_contracts.common import TenantId
from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

_IGNORE_EXTRA = SettingsConfigDict(extra="ignore", case_sensitive=False)


class ServiceSettings(BaseSettings):
    """Who this process is: name, environment, log level and the tenants it serves."""

    model_config = SettingsConfigDict(env_prefix="LANYARD_", extra="ignore")

    service_name: str = "lanyard"
    environment: Literal["local", "test", "production"] = "local"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    tenants: str = Field(default="talentbridge", description="Comma-separated tenant IDs")

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    def tenant_ids(self) -> list[TenantId]:
        return [tenant.strip() for tenant in self.tenants.split(",") if tenant.strip()]


class PostgresSettings(BaseSettings):
    """Where Postgres is. Credentials come from `RoleCredentials`."""

    model_config = SettingsConfigDict(env_prefix="POSTGRES_", extra="ignore")

    host: str = "127.0.0.1"
    port: int = Field(
        default=5433, validation_alias=AliasChoices("POSTGRES_PORT", "POSTGRES_HOST_PORT")
    )
    db: str = "lanyard"
    pool_size: int = Field(default=5, ge=1, le=50)


class RabbitMQSettings(BaseSettings):
    """Where RabbitMQ is and how this process consumes."""

    model_config = SettingsConfigDict(env_prefix="RABBITMQ_", extra="ignore")

    host: str = "127.0.0.1"
    port: int = Field(
        default=5672, validation_alias=AliasChoices("RABBITMQ_PORT", "RABBITMQ_AMQP_HOST_PORT")
    )
    vhost: str = "lanyard"
    prefetch: int = Field(default=1, ge=1, le=500)


class S3Settings(BaseSettings):
    """Where the object store is, and the two bucket names."""

    model_config = SettingsConfigDict(env_prefix="S3_", extra="ignore")

    endpoint: str = "http://127.0.0.1:8333"
    region: str = "us-east-1"
    bucket_quarantine: str = "quarantine"
    bucket_clean: str = "clean"


class RoleCredentials(BaseSettings):
    """A user and password read with a role prefix, e.g. `RoleCredentials(_env_prefix=...)`."""

    model_config = _IGNORE_EXTRA

    user: str | None = None
    password: SecretStr


class S3Credentials(BaseSettings):
    """An S3 access key pair read with a role prefix (`S3_WORKFLOW_` and so on)."""

    model_config = _IGNORE_EXTRA

    access_key: SecretStr
    secret_key: SecretStr


def postgres_url(role: str, settings: PostgresSettings | None = None) -> URL:
    """The psycopg URL for a database role (`API`, `WORKFLOW`, `INGESTION`)."""
    settings = settings or PostgresSettings()
    credentials = RoleCredentials(_env_prefix=f"POSTGRES_{role.upper()}_")  # type: ignore[call-arg]
    return URL.create(
        "postgresql+psycopg",
        username=credentials.user or f"lanyard_{role.lower()}",
        password=credentials.password.get_secret_value(),
        host=settings.host,
        port=settings.port,
        database=settings.db,
    )


def rabbitmq_url(role: str, settings: RabbitMQSettings | None = None) -> str:
    """The AMQP URL for a broker user; users are `lanyard_<role>` (deploy/rabbitmq/init.sh)."""
    settings = settings or RabbitMQSettings()
    credentials = RoleCredentials(_env_prefix=f"RABBITMQ_{role.upper()}_")  # type: ignore[call-arg]
    url = yarl.URL.build(
        scheme="amqp",
        user=credentials.user or f"lanyard_{role.lower()}",
        password=credentials.password.get_secret_value(),
        host=settings.host,
        port=settings.port,
        path=f"/{settings.vhost}",
    )
    return str(url)


def s3_credentials(role: str) -> S3Credentials:
    """The S3 identity for a service (`API`, `SCAN`, `WORKFLOW`, `INGESTION`)."""
    return S3Credentials(_env_prefix=f"S3_{role.upper()}_")  # type: ignore[call-arg]
