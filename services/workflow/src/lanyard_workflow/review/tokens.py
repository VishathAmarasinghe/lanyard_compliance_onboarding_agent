"""Sign-off token primitives (SPEC-18 commit 4): signing, hashing and the link.

Kept free of the workflow's heavier modules, so the action runner can render a link at send time.
"""

from __future__ import annotations

import hashlib
import hmac
import uuid

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

TOKEN_NAMESPACE = uuid.UUID("9b0e2f4c-6a1d-4e8b-b3c7-5d2f1a0e9c48")
LINK_PLACEHOLDER = "{signoff_link}"
DEFAULT_TTL_HOURS = 72


class SignoffSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    secret_ref: str = Field(
        default="secret://signoff-link", validation_alias=AliasChoices("SIGNOFF_LINK_SECRET")
    )
    """Shared by the workflow, the action runner and the API (a secret reference)."""

    base_url: str = Field(
        default="http://localhost:3000", validation_alias=AliasChoices("SIGNOFF_BASE_URL")
    )
    """Where client HR opens the link: the web app's `/signoff/<token>` page."""


def signoff_secret(settings: SignoffSettings | None = None) -> str:
    from lanyard_workflow.actions.settings import resolve_secret

    chosen = settings or SignoffSettings()
    return resolve_secret(chosen.secret_ref)


def token_id_for(case_id: str, version: int) -> uuid.UUID:
    """One token per time the case enters Client sign-off (its version then)."""
    return uuid.uuid5(TOKEN_NAMESPACE, f"{case_id}:signoff:v{version}")


def sign_token(token_id: uuid.UUID, secret: str) -> str:
    body = token_id.hex
    mac = hmac.new(secret.encode(), f"signoff:{body}".encode(), hashlib.sha256).hexdigest()
    return f"{body}.{mac[:32]}"


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def verify_token(token: str, secret: str) -> uuid.UUID | None:
    """The token ID when the signature is right, else None (constant-time compare)."""
    body, _, mac = token.partition(".")
    try:
        token_id = uuid.UUID(hex=body)
    except ValueError:
        return None
    expected = sign_token(token_id, secret).partition(".")[2]
    return token_id if hmac.compare_digest(mac, expected) else None


def signoff_link(token_id: uuid.UUID, *, secret: str, base_url: str) -> str:
    return f"{base_url.rstrip('/')}/signoff/{sign_token(token_id, secret)}"
