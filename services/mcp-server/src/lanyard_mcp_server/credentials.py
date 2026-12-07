"""Bearer tokens and the client each one is scoped to (SPEC-19 R19-5).

A caller's token names exactly one client of one tenant: every tool answers for that client only.
The running server reads tokens issued in the app from the database (`tokens.DbTokens`,
SPEC-32). `Credentials` is a fixed set of `client_id:token` pairs for tests: only their SHA-256
hashes are kept in memory, and a presented token is compared in constant time.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass

_CLIENT = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
MIN_TOKEN_LENGTH = 16


class CredentialError(ValueError):
    """The token configuration is malformed (never names a token)."""


@dataclass(frozen=True)
class Caller:
    """Who is asking: a tenant and the one client the token is scoped to."""

    tenant_id: str
    client_id: str


def _digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


class Credentials:
    def __init__(self, tenant_id: str, pairs: dict[str, str]) -> None:
        if not _CLIENT.match(tenant_id):
            raise CredentialError("the tenant ID is not valid")
        self._tenant = tenant_id
        self._by_digest: list[tuple[bytes, str]] = []
        for client, token in pairs.items():
            if not _CLIENT.match(client):
                raise CredentialError(f"client ID {client!r} is not valid")
            if len(token) < MIN_TOKEN_LENGTH:
                raise CredentialError(f"the token for {client} is shorter than {MIN_TOKEN_LENGTH}")
            self._by_digest.append((_digest(token), client))
        digests = [d for d, _ in self._by_digest]
        if len(set(digests)) != len(digests):
            raise CredentialError("two clients share a token")

    @classmethod
    def parse(cls, tenant_id: str, text: str) -> Credentials:
        """`client:token,client:token` (whitespace around items is ignored)."""
        pairs: dict[str, str] = {}
        for item in (part.strip() for part in text.split(",")):
            if not item:
                continue
            client, sep, token = item.partition(":")
            if not sep:
                raise CredentialError("each item must be client_id:token")
            if client.strip() in pairs:
                raise CredentialError(f"client {client.strip()} appears twice")
            pairs[client.strip()] = token.strip()
        return cls(tenant_id, pairs)

    def __len__(self) -> int:
        return len(self._by_digest)

    def resolve(self, token: str) -> Caller | None:
        """The caller for a presented token, or None. Checks every entry (constant work)."""
        given = _digest(token)
        found: str | None = None
        for digest, client in self._by_digest:
            if hmac.compare_digest(given, digest):
                found = client
        return Caller(self._tenant, found) if found else None
