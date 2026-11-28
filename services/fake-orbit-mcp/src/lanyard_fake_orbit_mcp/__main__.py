"""`python -m lanyard_fake_orbit_mcp`: serve the fake Orbit ticketing MCP server."""

from __future__ import annotations

import logging

import uvicorn
from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from lanyard_fake_orbit_mcp.server import TicketStore, build_app


class FakeOrbitSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    host: str = Field(default="0.0.0.0", validation_alias=AliasChoices("FAKE_ORBIT_HOST"))  # noqa: S104 - container port
    port: int = Field(default=8090, validation_alias=AliasChoices("FAKE_ORBIT_PORT"))
    token: SecretStr = Field(validation_alias=AliasChoices("FAKE_ORBIT_TOKEN"))
    description_variant: str = Field(
        default="original", validation_alias=AliasChoices("FAKE_ORBIT_DESCRIPTION_VARIANT")
    )
    allowed_hosts: str = Field(
        default="localhost:*,127.0.0.1:*,fake-orbit-mcp:*",
        validation_alias=AliasChoices("FAKE_ORBIT_ALLOWED_HOSTS"),
    )


def main() -> None:
    settings = FakeOrbitSettings()  # type: ignore[call-arg]  # token comes from the environment
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    app = build_app(
        TicketStore(),
        token=settings.token.get_secret_value(),
        description_variant=settings.description_variant,
        allowed_hosts=[h.strip() for h in settings.allowed_hosts.split(",") if h.strip()],
    )
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
