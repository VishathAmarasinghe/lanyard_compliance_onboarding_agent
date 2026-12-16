"""Sealed MCP secrets (SPEC-32 section 1; the SPEC-28 pattern, ADR-0045).

AES-256-GCM with the 32-byte `MCP_TOKEN_KEY`. The sealed form is `v1.<base64url(iv ‖ ciphertext ‖
tag)>`, the layout the API's `TokenSealer` writes. The additional data binds the tenant, the
connection and what the secret is for, so a value copied to another row, tenant or purpose does
not open:

    lanyard.mcp.v1|<tenant>|<connection id>|<purpose>

Purposes: `secret` (what an admin pasted: a token, a key, header values, an OAuth client
secret; sealed by the API), `tokens` (OAuth tokens), `client` (a dynamically registered OAuth
client) and `verifier` (a sign-in's PKCE verifier), sealed here.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
from typing import Literal
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

Purpose = Literal["secret", "tokens", "client", "verifier"]

EXAMPLE_KEY = "bG9jYWwtZHVtbXktbWNwLXRva2VuLWtleS0zMmJ5dGU="
"""The public example key in `.env.example`: refused in production."""

_IV_BYTES = 12
_TAG_BYTES = 16
_BASE64 = re.compile(r"^[A-Za-z0-9+/_-]+={0,2}$")


class SealedSecretError(ValueError):
    """The sealed value does not open with this key, tenant, connection and purpose."""


class TokenKeyMissing(RuntimeError):  # noqa: N818 - reads as a state
    """`MCP_TOKEN_KEY` is not set or not 32 bytes: secrets cannot be opened or sealed."""


def token_key(secret: str) -> bytes:
    value = secret.strip()
    if not _BASE64.match(value):
        raise TokenKeyMissing("the MCP token key is not base64")
    try:
        key = base64.b64decode(value.replace("-", "+").replace("_", "/"), validate=True)
    except binascii.Error as error:
        raise TokenKeyMissing("the MCP token key is not base64") from error
    if len(key) != 32:
        raise TokenKeyMissing("the MCP token key must be 32 bytes (openssl rand -base64 32)")
    return key


def context(tenant_id: str, connection_id: UUID | str, purpose: Purpose) -> bytes:
    return f"lanyard.mcp.v1|{tenant_id}|{connection_id}|{purpose}".encode()


def seal(
    plaintext: str, key: bytes, tenant_id: str, connection_id: UUID | str, purpose: Purpose
) -> str:
    iv = os.urandom(_IV_BYTES)
    body = AESGCM(key).encrypt(
        iv, plaintext.encode("utf-8"), context(tenant_id, connection_id, purpose)
    )
    return "v1." + base64.urlsafe_b64encode(iv + body).decode().rstrip("=")


def open_sealed(
    sealed: str, key: bytes, tenant_id: str, connection_id: UUID | str, purpose: Purpose
) -> str:
    version, _, payload = sealed.partition(".")
    if version != "v1" or not payload:
        raise SealedSecretError("not a sealed MCP secret")
    try:
        data = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
    except (binascii.Error, ValueError) as error:
        raise SealedSecretError("not a sealed MCP secret") from error
    if len(data) <= _IV_BYTES + _TAG_BYTES:
        raise SealedSecretError("sealed secret too short")
    try:
        plain = AESGCM(key).decrypt(
            data[:_IV_BYTES], data[_IV_BYTES:], context(tenant_id, connection_id, purpose)
        )
    except InvalidTag:
        # Wrong key, wrong row, tenant or purpose, or a changed byte: never say which.
        raise SealedSecretError("the sealed secret does not open with this key and row") from None
    return plain.decode("utf-8")


__all__ = [
    "EXAMPLE_KEY",
    "Purpose",
    "SealedSecretError",
    "TokenKeyMissing",
    "context",
    "open_sealed",
    "seal",
    "token_key",
]
