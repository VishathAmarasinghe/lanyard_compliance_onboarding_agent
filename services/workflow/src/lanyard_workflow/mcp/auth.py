"""How a connection signs in on every request (SPEC-32 section 1; Loopwix `auth-retry.ts`).

| Sign-in      | Sent as                                                                |
| ------------ | ---------------------------------------------------------------------- |
| none         | nothing                                                                |
| bearer       | `Authorization: Bearer <token>` (sealed by the API)                    |
| api_key      | `<header>: <prefix><key>` (sealed by the API)                          |
| headers      | each named header and its sealed value                                 |
| secret_ref   | `Authorization: Bearer <secret://name>` from the secret store          |
| oauth        | `Authorization: Bearer <access token>`, refreshed (`OAuthAuth`)        |

OAuth refresh: before expiry (a minute early) and once on a 401. The refresh holds the
connection's row lock, so two processes never spend a rotating refresh token twice: the second
one waits, sees the fresh token the first one stored, and uses it. A refresh the authorization
server refuses marks the connection **Needs sign-in**; a person signs in again.
"""

from __future__ import annotations

import base64
import json
import logging
import time
import uuid
from collections.abc import AsyncGenerator, Callable
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import quote

import httpx2
from py_common.db import Database

from lanyard_workflow.mcp import registry, sealing
from lanyard_workflow.mcp.registry import Connection
from lanyard_workflow.mcp.settings import McpSettings
from lanyard_workflow.mcp.transport import AuthFailed, McpError, ServerUnreachable
from lanyard_workflow.mcp.urlguard import UrlRefused, check_url, guarded_transport

log = logging.getLogger(__name__)

REFRESH_EARLY_S = 60


class NeedsSignIn(AuthFailed):
    """The OAuth sign-in expired and could not be renewed; a person must sign in again."""


class SecretsUnavailable(McpError):  # noqa: N818 - reads as a state
    """The connection's secret cannot be opened (no key, or a secret reference not found)."""


@dataclass(frozen=True)
class OAuthTokens:
    access_token: str
    refresh_token: str | None = None
    expires_at: float | None = None
    scope: str | None = None

    def fresh(self, now: float) -> bool:
        return self.expires_at is None or self.expires_at - REFRESH_EARLY_S > now

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, raw: str) -> OAuthTokens:
        data = json.loads(raw)
        return cls(
            access_token=str(data["access_token"]),
            refresh_token=data.get("refresh_token"),
            expires_at=float(data["expires_at"]) if data.get("expires_at") is not None else None,
            scope=data.get("scope"),
        )

    @classmethod
    def from_response(
        cls, body: dict[str, Any], *, previous: OAuthTokens | None = None
    ) -> OAuthTokens:
        if not isinstance(body.get("access_token"), str) or not body["access_token"]:
            raise ValueError("the token response has no access_token")
        expires_in = body.get("expires_in")
        expires_at = (
            time.time() + float(expires_in) if isinstance(expires_in, int | float) else None
        )
        return cls(
            access_token=body["access_token"],
            # RFC 6749 section 6: a refresh may omit the refresh token (no rotation).
            refresh_token=body.get("refresh_token")
            or (previous.refresh_token if previous else None),
            expires_at=expires_at,
            scope=body.get("scope") or (previous.scope if previous else None),
        )


@dataclass(frozen=True)
class Credentials:
    headers: dict[str, str]
    auth: httpx2.Auth | None = None


def client_auth(
    data: dict[str, str], *, client_id: str, client_secret: str | None, method: str | None
) -> tuple[dict[str, str], dict[str, str]]:
    """The token request's client authentication (RFC 6749 section 2.3.1)."""
    headers = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
    data = {**data, "client_id": client_id}
    if client_secret:
        if method == "client_secret_post":
            data["client_secret"] = client_secret
        else:
            pair = f"{quote(client_id, safe='')}:{quote(client_secret, safe='')}"
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
    return data, headers


class CredentialStore:
    """Opens a connection's sealed secrets and keeps its OAuth tokens fresh."""

    def __init__(
        self,
        db: Database,
        settings: McpSettings,
        *,
        secrets: Callable[[str], str] | None = None,
    ) -> None:
        self._db = db
        self.settings = settings
        self._secrets = secrets or self._resolve
        self._key: bytes | None = None

    def _resolve(self, reference: str) -> str:
        from lanyard_workflow.actions.settings import resolve_secret

        return resolve_secret(reference, self.settings.secrets_dir)

    def key(self) -> bytes:
        if self._key is None:
            try:
                raw = self._secrets(self.settings.token_key)
            except LookupError:
                raise sealing.TokenKeyMissing("MCP_TOKEN_KEY is not in the secret store") from None
            if self.settings.production and raw.strip() == sealing.EXAMPLE_KEY:
                raise sealing.TokenKeyMissing("the example MCP token key is refused in production")
            self._key = sealing.token_key(raw)
        return self._key

    # ------------------------------------------------------------------------- secrets

    def bundle(self, connection: Connection) -> dict[str, Any]:
        """What the admin pasted, opened: `token`, `value`, `headers` or `client_secret`."""
        if not connection.secret_sealed:
            return {}
        try:
            plain = sealing.open_sealed(
                connection.secret_sealed,
                self.key(),
                connection.tenant_id,
                connection.id,
                "secret",
            )
        except sealing.SealedSecretError as error:
            raise SecretsUnavailable(f"the connection's secret cannot be opened: {error}") from None
        data = json.loads(plain)
        return data if isinstance(data, dict) else {}

    def seal(self, connection: Connection, plaintext: str, purpose: sealing.Purpose) -> str:
        return sealing.seal(plaintext, self.key(), connection.tenant_id, connection.id, purpose)

    def open(self, connection: Connection, sealed: str, purpose: sealing.Purpose) -> str:
        try:
            return sealing.open_sealed(
                sealed, self.key(), connection.tenant_id, connection.id, purpose
            )
        except sealing.SealedSecretError as error:
            raise SecretsUnavailable(f"a sealed value cannot be opened: {error}") from None

    async def credentials(self, connection: Connection) -> Credentials:
        kind = connection.auth_kind
        config = connection.auth_config
        if kind == "none":
            return Credentials(headers={})
        if kind == "secret_ref":
            if not connection.credential_ref:
                raise SecretsUnavailable("the connection names no secret reference")
            try:
                token = self._secrets(connection.credential_ref)
            except LookupError as error:
                raise SecretsUnavailable(str(error)) from None
            return Credentials(headers={"Authorization": f"Bearer {token}"})
        if kind == "oauth":
            return Credentials(
                headers={}, auth=OAuthAuth(self, connection.tenant_id, connection.id)
            )
        bundle = self.bundle(connection)
        if kind == "bearer":
            bearer = bundle.get("token")
            if not isinstance(bearer, str) or not bearer:
                raise SecretsUnavailable("the connection has no bearer token")
            return Credentials(headers={"Authorization": f"Bearer {bearer}"})
        if kind == "api_key":
            value = bundle.get("value")
            if not isinstance(value, str) or not value:
                raise SecretsUnavailable("the connection has no API key")
            header = str(config.get("header") or "X-API-Key")
            prefix = str(config.get("prefix") or "")
            return Credentials(headers={header: f"{prefix}{value}"})
        if kind == "headers":
            values = bundle.get("headers")
            names = [str(n) for n in config.get("header_names") or []]
            if not isinstance(values, dict):
                raise SecretsUnavailable("the connection has no header values")
            return Credentials(headers={n: str(values[n]) for n in names if n in values})
        raise SecretsUnavailable(f"unknown sign-in kind {kind}")

    # ------------------------------------------------------------------------ OAuth

    def http(self, timeout_s: float | None = None) -> httpx2.AsyncClient:
        """A client for the authorization server: the same guarded transport as MCP."""
        return httpx2.AsyncClient(
            transport=guarded_transport(
                proxy=self.settings.https_proxy, private_hosts=self.settings.private_hosts
            ),
            timeout=httpx2.Timeout(timeout_s or self.settings.timeout_s, connect=5.0),
            trust_env=False,
            follow_redirects=False,
        )

    async def guard(self, url: str) -> None:
        try:
            await check_url(
                url,
                production=self.settings.production,
                private_hosts=self.settings.private_hosts,
                proxied=bool(self.settings.https_proxy),
            )
        except UrlRefused as error:
            raise ServerUnreachable(str(error)) from None

    def tokens_of(self, connection: Connection) -> OAuthTokens | None:
        if not connection.oauth_tokens_sealed:
            return None
        return OAuthTokens.from_json(
            self.open(connection, connection.oauth_tokens_sealed, "tokens")
        )

    def oauth_client(self, connection: Connection) -> tuple[str, str | None]:
        """The OAuth client ID and secret: the admin's, or the dynamically registered one."""
        config = connection.auth_config
        sealed_client = config.get("client_sealed")
        if isinstance(sealed_client, str) and sealed_client:
            data = json.loads(self.open(connection, sealed_client, "client"))
            return str(data["client_id"]), data.get("client_secret")
        client_id = config.get("client_id")
        if not isinstance(client_id, str) or not client_id:
            raise NeedsSignIn("the connection has no OAuth client; sign in again")
        secret = self.bundle(connection).get("client_secret")
        return client_id, secret if isinstance(secret, str) and secret else None

    async def access_token(self, tenant: str, connection_id: uuid.UUID) -> str:
        async with self._db.transaction(tenant) as conn:
            connection = await registry.load_connection(conn, connection_id)
        tokens = self.tokens_of(connection)
        if tokens is None:
            raise NeedsSignIn("the connection is not signed in")
        if tokens.fresh(time.time()):
            return tokens.access_token
        return await self.refresh(tenant, connection_id, stale=tokens.access_token)

    async def refresh(self, tenant: str, connection_id: uuid.UUID, *, stale: str | None) -> str:
        """Refresh under the connection's row lock. When another process already replaced the
        `stale` token, its fresh token is used and nothing is spent. A refusal marks the
        connection Needs sign-in (in its own transaction, so the mark survives the error)."""
        refused: str | None = None
        async with self._db.transaction(tenant) as conn:
            connection = await registry.load_connection(conn, connection_id, lock=True)
            tokens = self.tokens_of(connection)
            if tokens is None:
                refused = "The connection is not signed in; sign in."
            elif tokens.access_token != stale and tokens.fresh(time.time()):
                return tokens.access_token
            elif not tokens.refresh_token:
                refused = "The sign-in expired; sign in again."
            else:
                refused, fresh = await self._exchange_refresh(connection, tokens)
                if fresh is not None:
                    await store_tokens(conn, self, connection, fresh)
                    log.info("MCP OAuth token refreshed", extra={"connection": connection.name})
                    return fresh.access_token
        async with self._db.transaction(tenant) as conn:
            await registry.mark_state(conn, connection_id, "needs_sign_in", refused)
        raise NeedsSignIn(refused or "the sign-in could not be renewed")

    async def _exchange_refresh(
        self, connection: Connection, tokens: OAuthTokens
    ) -> tuple[str | None, OAuthTokens | None]:
        endpoint = connection.auth_config.get("token_endpoint")
        if not isinstance(endpoint, str) or not tokens.refresh_token:
            return "The connection has no token endpoint; sign in again.", None
        await self.guard(endpoint)
        client_id, client_secret = self.oauth_client(connection)
        data, headers = client_auth(
            {"grant_type": "refresh_token", "refresh_token": tokens.refresh_token},
            client_id=client_id,
            client_secret=client_secret,
            method=connection.auth_config.get("token_endpoint_auth_method"),
        )
        resource = connection.auth_config.get("resource")
        if isinstance(resource, str) and resource:
            data["resource"] = resource
        try:
            async with self.http() as http:
                response = await http.post(endpoint, data=data, headers=headers)
        except httpx2.HTTPError as error:
            # Not the sign-in's fault: the server is away. Nothing is marked.
            raise ServerUnreachable(
                f"the authorization server did not answer: {type(error).__name__}"
            ) from None
        if response.status_code != 200:
            return (
                f"The sign-in could not be renewed ({response.status_code}); sign in again.",
                None,
            )
        try:
            return None, OAuthTokens.from_response(response.json(), previous=tokens)
        except ValueError:
            return "The sign-in answer was not valid; sign in again.", None


async def store_tokens(
    conn: Any, store: CredentialStore, connection: Connection, tokens: OAuthTokens
) -> None:
    from datetime import UTC, datetime

    from sqlalchemy import text

    await conn.execute(
        text(
            """
            UPDATE mcp_connections
               SET oauth_tokens_sealed = :sealed, oauth_expires_at = :expires,
                   updated_at = now()
             WHERE id = :c
            """
        ),
        {
            "c": connection.id,
            "sealed": store.seal(connection, tokens.to_json(), "tokens"),
            "expires": datetime.fromtimestamp(tokens.expires_at, UTC)
            if tokens.expires_at
            else None,
        },
    )


class OAuthAuth(httpx2.Auth):
    """Bearer from the stored tokens; a 401 refreshes once and repeats the request."""

    requires_response_body = False

    def __init__(self, store: CredentialStore, tenant: str, connection_id: uuid.UUID) -> None:
        self._store = store
        self._tenant = tenant
        self._connection = connection_id

    async def async_auth_flow(
        self, request: httpx2.Request
    ) -> AsyncGenerator[httpx2.Request, httpx2.Response]:
        token = await self._store.access_token(self._tenant, self._connection)
        request.headers["Authorization"] = f"Bearer {token}"
        response = yield request
        if response.status_code == 401:
            token = await self._store.refresh(self._tenant, self._connection, stale=token)
            request.headers["Authorization"] = f"Bearer {token}"
            yield request


__all__ = [
    "CredentialStore",
    "Credentials",
    "NeedsSignIn",
    "OAuthAuth",
    "OAuthTokens",
    "SecretsUnavailable",
    "client_auth",
    "store_tokens",
]
