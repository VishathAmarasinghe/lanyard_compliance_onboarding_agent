"""Action runner settings (`ACTIONS_*`, plus the shared email, sheet and Slack settings).

Every one is in `.env.example` with a safe dummy value. Credentials are references
(`secret://<name>`), resolved from the secret store at run time, never written here.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_REFERENCE = re.compile(r"^secret://([a-z0-9][a-z0-9_-]{0,62})$")


class SecretNotFound(LookupError):  # noqa: N818 - reads as a state
    """A `secret://` reference that is neither in the secret store nor in the environment."""


def resolve_secret(reference: str, secrets_dir: Path | None = None) -> str:
    """`secret://<name>`: the file `<SECRETS_DIR>/<name>` (Docker secrets), or for local runs
    the environment variable `LANYARD_SECRET_<NAME>` (the same rule as the API)."""
    match = _REFERENCE.match(reference.strip())
    if match is None:
        raise SecretNotFound("a secret reference looks like secret://<name>")
    name = match.group(1)
    from_env = os.environ.get(f"LANYARD_SECRET_{name.upper().replace('-', '_')}")
    if from_env:
        return from_env
    folder = secrets_dir or Path(os.environ.get("SECRETS_DIR", "/run/secrets"))
    try:
        return (folder / name).read_text(encoding="utf-8").strip()
    except OSError:
        raise SecretNotFound(f"secret {name} is not in the secret store") from None


class ActionSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    prefetch: int = Field(default=4, ge=1, le=64, validation_alias=AliasChoices("ACTIONS_PREFETCH"))

    # ------------------------------------------------------------------------------ email
    email_transport: Literal["smtp", "gmail", "auto"] = Field(
        default="smtp", validation_alias=AliasChoices("ACTIONS_EMAIL_TRANSPORT")
    )
    """smtp: Mailpit locally and in tests; gmail: the mailbox connected in Settings → Email
    (SPEC-28); auto: the connected mailbox when there is one, Mailpit when there is none."""

    smtp_host: str = Field(default="127.0.0.1", validation_alias=AliasChoices("ACTIONS_SMTP_HOST"))
    smtp_port: int = Field(
        default=1025, validation_alias=AliasChoices("ACTIONS_SMTP_PORT", "MAILPIT_SMTP_HOST_PORT")
    )
    smtp_timeout_s: float = Field(
        default=20.0, gt=0, validation_alias=AliasChoices("ACTIONS_SMTP_TIMEOUT_S")
    )
    mailbox: str = Field(
        default="compliance@example.test",
        validation_alias=AliasChoices("GMAIL_MAILBOX", "ACTIONS_FROM_ADDRESS"),
    )
    """The From address for SMTP (Mailpit); Gmail sends from the connected mailbox."""

    from_name: str = Field(
        default="TalentBridge Compliance", validation_alias=AliasChoices("ACTIONS_FROM_NAME")
    )
    message_id_domain: str = Field(
        default="lanyard.example.test", validation_alias=AliasChoices("ACTIONS_MESSAGE_ID_DOMAIN")
    )
    google_oauth_client_id: str = Field(
        default="", validation_alias=AliasChoices("GOOGLE_OAUTH_CLIENT_ID")
    )
    """Lanyard's OAuth client, the one the admin connected the mailbox through (ADR-0045)."""

    google_oauth_client_secret: str = Field(
        default="secret://google-oauth-client",
        validation_alias=AliasChoices("GOOGLE_OAUTH_CLIENT_SECRET"),
    )
    mailbox_token_key: str = Field(
        default="secret://mailbox-token-key", validation_alias=AliasChoices("MAILBOX_TOKEN_KEY")
    )
    """Opens the refresh token the API sealed (AES-256-GCM, 32 bytes, base64)."""

    # ------------------------------------------------------------------------------ sheet
    sheet_backend: Literal["xlsx", "google"] = Field(
        default="xlsx", validation_alias=AliasChoices("SHEET_BACKEND")
    )
    """Overrides the client's setting: CI and tests always use the XLSX backend (ADR-0033)."""

    xlsx_dir: Path = Field(
        default=Path("/tmp/lanyard-sheets"),  # noqa: S108 - a tmpfs in the container
        validation_alias=AliasChoices("ACTIONS_XLSX_DIR"),
    )
    google_credentials: str = Field(
        default="secret://google-sheets", validation_alias=AliasChoices("GOOGLE_SHEETS_CREDENTIALS")
    )
    sheets_timeout_s: float = Field(
        default=20.0, gt=0, validation_alias=AliasChoices("ACTIONS_SHEETS_TIMEOUT_S")
    )

    # ------------------------------------------------------------------------------ Slack
    slack_webhook_url: str = Field(
        default="http://localhost:9/slack-disabled",
        validation_alias=AliasChoices("SLACK_WEBHOOK_URL"),
    )
    slack_mode: Literal["webhook", "log"] = Field(
        default="log", validation_alias=AliasChoices("ACTIONS_SLACK_MODE")
    )
    """log: Slack is faked locally (the masked message is logged); webhook for the demo."""

    slack_timeout_s: float = Field(
        default=10.0, gt=0, validation_alias=AliasChoices("ACTIONS_SLACK_TIMEOUT_S")
    )
    coordinator_slack_channel: str = Field(
        default="#lanyard-coordinators",
        validation_alias=AliasChoices("ACTIONS_COORDINATOR_CHANNEL"),
    )
    """Where security alerts go (an infected file, R15-1)."""

    secrets_dir: Path = Field(
        default=Path("/run/secrets"), validation_alias=AliasChoices("SECRETS_DIR")
    )

    # ------------------------------------------------------------------------------ MCP
    mcp_timeout_s: float = Field(
        default=10.0, gt=0, le=120, validation_alias=AliasChoices("ACTIONS_MCP_TIMEOUT_S")
    )
    """Each MCP call to a client's system (SPEC-19 R19-3)."""
