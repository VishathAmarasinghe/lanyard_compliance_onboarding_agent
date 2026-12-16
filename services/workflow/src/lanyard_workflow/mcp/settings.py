"""Settings every process that talks to MCP servers shares (SPEC-32, ADR-0050).

The action runner (discovery, sign-in, mapped write actions), the case lanes (the agent's read
tools) and the knowledge role (the copilot's read tools, the AI review) read the same values.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class McpSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", frozen=True)

    environment: str = Field(default="local", validation_alias=AliasChoices("LANYARD_ENVIRONMENT"))
    """`production` refuses plain HTTP servers (the URL guard)."""

    https_proxy: str | None = Field(default=None, validation_alias=AliasChoices("MCP_HTTPS_PROXY"))
    """Squid's MCP port (any public host on 443, private ranges denied). Unset on a laptop:
    the guard then connects only to the address it checked (no DNS rebinding)."""

    allow_private_hosts_csv: str = Field(
        default="", validation_alias=AliasChoices("MCP_ALLOW_PRIVATE_HOSTS")
    )
    """Named internal hosts allowed outside production (the fake Orbit server), comma-separated."""

    token_key: str = Field(
        default="secret://mcp-token-key", validation_alias=AliasChoices("MCP_TOKEN_KEY")
    )
    """The 32-byte key that seals a connection's secrets and OAuth tokens."""

    timeout_s: float = Field(
        default=15.0,
        gt=0,
        le=120,
        validation_alias=AliasChoices("MCP_TIMEOUT_S", "ACTIONS_MCP_TIMEOUT_S"),
    )
    """Listing a server and the default per call (a tool's own timeout wins)."""

    retries: int = Field(default=2, ge=0, le=5, validation_alias=AliasChoices("MCP_RETRIES"))
    backoff_s: float = Field(
        default=0.5, ge=0, le=10, validation_alias=AliasChoices("MCP_BACKOFF_S")
    )

    pin_cache_s: float = Field(
        default=60.0, ge=0, le=600, validation_alias=AliasChoices("MCP_PIN_CACHE_S")
    )
    """How long a live listing that confirmed a pin is reused before the next call lists again."""

    resync_hours: float = Field(
        default=6.0, gt=0, le=168, validation_alias=AliasChoices("MCP_RESYNC_HOURS")
    )
    resync_check_s: float = Field(
        default=600.0, ge=10, le=86_400, validation_alias=AliasChoices("MCP_RESYNC_CHECK_S")
    )

    max_result_chars: int = Field(
        default=20_000, ge=1000, le=200_000, validation_alias=AliasChoices("MCP_MAX_RESULT_CHARS")
    )
    max_response_bytes: int = Field(
        default=2_000_000, ge=10_000, validation_alias=AliasChoices("MCP_MAX_RESPONSE_BYTES")
    )
    case_call_budget: int = Field(
        default=10, ge=0, le=100, validation_alias=AliasChoices("MCP_CASE_CALL_BUDGET")
    )
    """Outside read-tool calls one agent run or copilot turn may make."""

    oauth_redirect_ttl_s: int = Field(
        default=600, ge=60, le=3600, validation_alias=AliasChoices("MCP_OAUTH_FLOW_TTL_S")
    )
    oauth_client_name: str = Field(
        default="Lanyard", validation_alias=AliasChoices("MCP_OAUTH_CLIENT_NAME")
    )

    secrets_dir: Path = Field(
        default=Path("/run/secrets"), validation_alias=AliasChoices("SECRETS_DIR")
    )

    @property
    def production(self) -> bool:
        return self.environment.strip().lower() == "production"

    @property
    def private_hosts(self) -> frozenset[str]:
        """Never in production: there, every host must be public."""
        if self.production:
            return frozenset()
        return frozenset(
            h.strip().lower() for h in self.allow_private_hosts_csv.split(",") if h.strip()
        )
