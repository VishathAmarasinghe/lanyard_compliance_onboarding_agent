"""The mailbox an admin connected in Settings → Email, as the action runner sends from it
(SPEC-28, ADR-0045).

The API stores the connection in `mailbox_connections` with the refresh token sealed by
AES-256-GCM (`v1.<base64url(iv ‖ ciphertext ‖ tag)>`, the tenant and row bound as additional
data). The action runner opens it with the same key (`MAILBOX_TOKEN_KEY`), and its access tokens
are refreshed for the `gmail.send` scope only. It may change one thing on the row: mark it
`needs_reconnect` when Google refuses the token.

Choosing who sends:

- a connected mailbox that may send: Gmail, from that address;
- a mailbox that needs reconnecting, or one that may not send: refused (dead-lettered for a
  person), never redirected elsewhere;
- no mailbox: `None`, and the adapter decides (`auto` sends to Mailpit; `gmail` refuses).
"""

from __future__ import annotations

import base64
import binascii
import logging
import re
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from py_common.db import Database
from sqlalchemy import text

log = logging.getLogger(__name__)

SCOPE_GMAIL_SEND = "https://www.googleapis.com/auth/gmail.send"
NEEDS_RECONNECT_REASON = (
    "Google no longer accepts Lanyard's access to this mailbox. Reconnect it to resume email."
)
_IV_BYTES = 12
_TAG_BYTES = 16
_BASE64 = re.compile(r"^[A-Za-z0-9+/_-]+={0,2}$")


class SealedTokenError(ValueError):
    """The sealed token does not open with this key, tenant and row."""


class MailboxUnavailable(Exception):  # noqa: N818 - reads as a state
    """A mailbox is connected but cannot send now; the message says what a person should do."""


def token_key(secret: str) -> bytes:
    """The 32-byte key from the secret store (base64 or base64url)."""
    value = secret.strip()
    if not _BASE64.match(value):
        raise ValueError("the mailbox token key is not base64")
    try:
        key = base64.b64decode(value.replace("-", "+").replace("_", "/"), validate=True)
    except binascii.Error as error:
        raise ValueError("the mailbox token key is not base64") from error
    if len(key) != 32:
        raise ValueError("the mailbox token key must be 32 bytes")
    return key


def seal_context(tenant_id: str, connection_id: UUID | str) -> bytes:
    return f"lanyard.mailbox.v1|{tenant_id}|{connection_id}".encode()


def open_sealed(sealed: str, key: bytes, tenant_id: str, connection_id: UUID | str) -> str:
    version, _, payload = sealed.partition(".")
    if version != "v1" or not payload or "." in payload:
        raise SealedTokenError("not a sealed mailbox token")
    try:
        data = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
    except (binascii.Error, ValueError) as error:
        raise SealedTokenError("not a sealed mailbox token") from error
    if len(data) <= _IV_BYTES + _TAG_BYTES:
        raise SealedTokenError("sealed token too short")
    try:
        plain = AESGCM(key).decrypt(
            data[:_IV_BYTES], data[_IV_BYTES:], seal_context(tenant_id, connection_id)
        )
    except InvalidTag:
        raise SealedTokenError("the sealed token does not open with this key and row") from None
    return plain.decode()


@dataclass(frozen=True)
class ConnectedMailbox:
    """A mailbox that may send now."""

    connection_id: UUID
    address: str
    refresh_token: str


class Mailboxes(Protocol):
    """What the email adapter needs from the connected mailbox (tests pass a fake)."""

    async def sender(self, tenant_id: str) -> ConnectedMailbox | None: ...

    async def needs_reconnect(self, tenant_id: str, connection_id: UUID) -> None: ...


class MailboxStore:
    """The connected mailbox in Postgres (the workflow role: read, and mark needs reconnect)."""

    def __init__(self, db: Database, key: bytes) -> None:
        self.db = db
        self.key = key

    async def sender(self, tenant_id: str) -> ConnectedMailbox | None:
        async with self.db.transaction(tenant_id) as conn:
            row = (
                (
                    await conn.execute(
                        text(
                            "SELECT id, email_address, status, scopes, refresh_token_sealed "
                            "FROM mailbox_connections WHERE status <> 'disconnected'"
                        )
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            return None
        if row["status"] != "connected" or row["refresh_token_sealed"] is None:
            raise MailboxUnavailable(
                "the compliance mailbox needs reconnecting in Settings → Email"
            )
        if SCOPE_GMAIL_SEND not in (row["scopes"] or []):
            raise MailboxUnavailable(
                "the connected mailbox was not allowed to send email; reconnect it in "
                "Settings → Email and allow sending"
            )
        try:
            token = open_sealed(row["refresh_token_sealed"], self.key, tenant_id, row["id"])
        except SealedTokenError:
            log.error("the stored mailbox token does not open with the configured key")
            await self.needs_reconnect(tenant_id, row["id"])
            raise MailboxUnavailable(
                "the stored mailbox sign-in cannot be read; reconnect it in Settings → Email"
            ) from None
        return ConnectedMailbox(
            connection_id=row["id"], address=row["email_address"], refresh_token=token
        )

    async def needs_reconnect(self, tenant_id: str, connection_id: UUID) -> None:
        async with self.db.transaction(tenant_id) as conn:
            await conn.execute(
                text(
                    "UPDATE mailbox_connections SET status = 'needs_reconnect', "
                    "last_error = :reason, last_checked_at = now(), updated_at = now() "
                    "WHERE id = :id AND status = 'connected'"
                ),
                {"id": connection_id, "reason": NEEDS_RECONNECT_REASON},
            )
        log.warning("mailbox needs reconnecting: Google refused the stored sign-in")
