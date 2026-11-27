"""The Valkey client the model layer's shared limiter and circuit breaker use.

Each service has its own ACL user (`lanyard_workflow`, `lanyard_ingestion`, ...) with its
password in `VALKEY_<ROLE>_PASSWORD` (deploy/compose/infra.yml).
"""

from __future__ import annotations

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from valkey.asyncio import Valkey


class ValkeyLocation(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="VALKEY_", extra="ignore")

    host: str = "127.0.0.1"
    port: int = Field(
        default=6379, validation_alias=AliasChoices("VALKEY_PORT", "VALKEY_HOST_PORT")
    )


class _Password(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    password: SecretStr


def valkey_client(role: str, location: ValkeyLocation | None = None) -> Valkey:
    """An asyncio Valkey client for a service's ACL user (`WORKFLOW`, `INGESTION`, ...)."""
    location = location or ValkeyLocation()
    secret = _Password(_env_prefix=f"VALKEY_{role.upper()}_")  # type: ignore[call-arg]
    return Valkey(
        host=location.host,
        port=location.port,
        username=f"lanyard_{role.lower()}",
        password=secret.password.get_secret_value(),
        decode_responses=False,
    )
