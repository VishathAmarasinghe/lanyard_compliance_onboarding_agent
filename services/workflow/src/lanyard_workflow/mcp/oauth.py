"""OAuth sign-in for an MCP connection, per the MCP authorization specification (SPEC-32
section 1, R32-2; Loopwix `oauth.ts`).

Start (an admin clicks *Sign in*; the API asks over `rpc.mcp.oauth`):

1. ask the server unauthenticated and read `WWW-Authenticate` (resource metadata, scope);
2. discover the protected-resource metadata (header, path-based, then root well-known URL) and
   check its `resource` names this server (RFC 8707);
3. read the authorization server's metadata and check its issuer (RFC 8414);
4. use the admin's client ID and secret, or register dynamically when the server allows it
   (RFC 7591); a registered client is sealed;
5. PKCE (S256) and a random state: the state's hash and the sealed verifier are stored for ten
   minutes, used once;
6. answer with the authorization URL for the admin's browser.

Finish (the authorization server redirects to `/v1/admin/mcp/oauth/callback`; the API passes the
code and state on): find the flow by the state's hash, check the issuer (RFC 9207), exchange the
code with the verifier, seal the tokens, mark the connection signed in.

Every URL the metadata names is checked by the URL guard before it is fetched: metadata from an
outside server must not point Lanyard at an internal address. The SDK's discovery helpers are
reused; the flow is split across two requests, so its state lives in Postgres.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx2
from mcp.client.auth import PKCEParameters
from mcp.client.auth.utils import (
    build_oauth_authorization_server_metadata_discovery_urls,
    build_protected_resource_metadata_discovery_urls,
    extract_resource_metadata_from_www_auth,
    extract_scope_from_www_auth,
    get_client_metadata_scopes,
    handle_auth_metadata_response,
    handle_protected_resource_response,
    validate_metadata_issuer,
)
from mcp.shared.auth import (
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthMetadata,
    ProtectedResourceMetadata,
)
from mcp.shared.auth_utils import check_resource_allowed, resource_url_from_server_url
from py_common.db import Database
from py_common.masking import mask
from sqlalchemy import text

from lanyard_workflow.mcp import registry
from lanyard_workflow.mcp.auth import CredentialStore, OAuthTokens, client_auth, store_tokens
from lanyard_workflow.mcp.transport import McpError, ServerUnreachable

log = logging.getLogger(__name__)

MAX_METADATA_BYTES = 256_000
_PROBE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "lanyard", "version": "1"},
    },
}


class SignInError(McpError):
    """The sign-in could not start or finish; the message is for the admin, in plain words."""


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


class OAuthFlow:
    def __init__(self, db: Database, store: CredentialStore) -> None:
        self._db = db
        self._store = store

    async def _get(self, http: httpx2.AsyncClient, url: str) -> httpx2.Response:
        await self._store.guard(url)
        try:
            response = await http.get(
                url, headers={"Accept": "application/json", "MCP-Protocol-Version": "2025-11-25"}
            )
        except httpx2.HTTPError as error:
            raise ServerUnreachable(f"{url} did not answer: {type(error).__name__}") from None
        if len(response.content) > MAX_METADATA_BYTES:
            raise SignInError("The server's sign-in metadata is too large.")
        return response

    # ------------------------------------------------------------------------- start

    async def start(
        self,
        tenant: str,
        connection_id: uuid.UUID,
        redirect_uri: str,
        user_id: uuid.UUID | None,
    ) -> str:
        async with self._db.transaction(tenant) as conn:
            connection = await registry.load_connection(conn, connection_id)
        if connection.auth_kind != "oauth":
            raise SignInError("This connection does not sign in with OAuth.")
        if connection.status == "disabled":
            raise SignInError("The connection is disabled; enable it first.")
        config = dict(connection.auth_config)
        server_url = connection.url
        await self._store.guard(server_url)
        async with self._store.http() as http:
            # 1. The server's challenge.
            www_url: str | None = None
            www_scope: str | None = None
            try:
                probe = await http.post(
                    server_url,
                    json=_PROBE,
                    headers={"Accept": "application/json, text/event-stream"},
                )
            except httpx2.HTTPError as error:
                raise ServerUnreachable(
                    f"the server did not answer: {type(error).__name__}"
                ) from None
            if probe.status_code in (401, 403):
                www_url = extract_resource_metadata_from_www_auth(probe)
                www_scope = extract_scope_from_www_auth(probe)
            # 2. Protected-resource metadata.
            prm: ProtectedResourceMetadata | None = None
            for url in build_protected_resource_metadata_discovery_urls(www_url, server_url):
                found = await handle_protected_resource_response(await self._get(http, url))
                if found is not None:
                    prm = found
                    break
            resource = resource_url_from_server_url(server_url)
            if prm is not None:
                if prm.resource and not check_resource_allowed(
                    requested_resource=resource, configured_resource=str(prm.resource)
                ):
                    raise SignInError(
                        "The server's sign-in metadata names another server; it is not trusted."
                    )
                if prm.resource:
                    resource = str(prm.resource)
            auth_server = str(prm.authorization_servers[0]) if prm is not None else None
            # 3. Authorization-server metadata.
            asm: OAuthMetadata | None = None
            for url in build_oauth_authorization_server_metadata_discovery_urls(
                auth_server, server_url
            ):
                ok, metadata = await handle_auth_metadata_response(await self._get(http, url))
                if not ok:
                    break
                if metadata is not None:
                    asm = metadata
                    break
            if asm is None:
                raise SignInError(
                    "The server does not publish where to sign in (no OAuth metadata)."
                )
            expected_issuer = auth_server or _origin(server_url)
            try:
                validate_metadata_issuer(asm, expected_issuer)
            except Exception:
                if auth_server is not None or str(asm.issuer).rstrip("/") != expected_issuer.rstrip(
                    "/"
                ):
                    raise SignInError(
                        "The sign-in server's metadata names another issuer."
                    ) from None
            for named in (
                asm.authorization_endpoint,
                asm.token_endpoint,
                asm.registration_endpoint,
            ):
                if named is not None:
                    await self._store.guard(str(named))
            if (
                asm.code_challenge_methods_supported
                and "S256" not in asm.code_challenge_methods_supported
            ):
                raise SignInError("The sign-in server does not support PKCE (S256).")
            scopes = config.get("scopes") or get_client_metadata_scopes(
                www_scope, prm, asm, ["authorization_code", "refresh_token"]
            )
            # 4. The OAuth client: the admin's, or registered now.
            client_metadata = OAuthClientMetadata(
                redirect_uris=[redirect_uri],  # type: ignore[list-item]
                token_endpoint_auth_method="none",  # noqa: S106 - a public client
                grant_types=["authorization_code", "refresh_token"],
                response_types=["code"],
                client_name=self._store.settings.oauth_client_name,
                scope=scopes or None,
            )
            client_id = config.get("client_id")
            method: str | None = None
            if not client_id:
                if asm.registration_endpoint is None:
                    raise SignInError(
                        "The sign-in server does not let Lanyard register itself; add a client "
                        "ID (and secret) to the connection's sign-in."
                    )
                registration = await http.post(
                    str(asm.registration_endpoint),
                    json=client_metadata.model_dump(by_alias=True, mode="json", exclude_none=True),
                    headers={"Content-Type": "application/json", "Accept": "application/json"},
                )
                if registration.status_code not in (200, 201):
                    status = registration.status_code
                    raise SignInError(
                        f"The sign-in server refused Lanyard's registration ({status})."
                    )
                body = registration.json()
                if isinstance(body, dict):
                    body.pop("issuer", None)
                info = OAuthClientInformationFull.model_validate(body)
                method = info.token_endpoint_auth_method
                config["client_sealed"] = self._store.seal(
                    connection,
                    json.dumps({"client_id": info.client_id, "client_secret": info.client_secret}),
                    "client",
                )
                config["registered"] = True
                client_id = info.client_id
            else:
                secret = self._store.bundle(connection).get("client_secret")
                method = "client_secret_basic" if secret else "none"
                config.pop("client_sealed", None)
                config["registered"] = False
            # 5. PKCE and state.
            pkce = PKCEParameters.generate()
            state = secrets.token_urlsafe(32)
            include_resource = prm is not None
            params = {
                "response_type": "code",
                "client_id": str(client_id),
                "redirect_uri": redirect_uri,
                "state": state,
                "code_challenge": pkce.code_challenge,
                "code_challenge_method": "S256",
            }
            if include_resource:
                params["resource"] = resource
            if scopes:
                params["scope"] = scopes
                if "offline_access" in scopes.split():
                    params["prompt"] = "consent"
        config.update(
            {
                "authorization_server": str(asm.issuer),
                "issuer": str(asm.issuer),
                "iss_supported": bool(asm.authorization_response_iss_parameter_supported),
                "authorization_endpoint": str(asm.authorization_endpoint),
                "token_endpoint": str(asm.token_endpoint),
                "token_endpoint_auth_method": method,
                "resource": resource if include_resource else None,
                "granted_scopes": scopes,
            }
        )
        settings = self._store.settings
        async with self._db.transaction(tenant) as conn:
            await conn.execute(
                text(
                    "UPDATE mcp_connections SET auth_config = CAST(:config AS jsonb), "
                    "updated_at = now() WHERE id = :c"
                ),
                {"c": connection.id, "config": json.dumps(config)},
            )
            await conn.execute(
                text(
                    "DELETE FROM mcp_oauth_flows WHERE connection_id = :c "
                    "AND (used_at IS NOT NULL OR expires_at < now())"
                ),
                {"c": connection.id},
            )
            await conn.execute(
                text(
                    """
                    INSERT INTO mcp_oauth_flows (tenant_id, connection_id, state_sha256,
                                                 verifier_sealed, redirect_uri, started_by,
                                                 expires_at)
                    VALUES (:t, :c, :state, :verifier, :redirect, :user, :expires)
                    """
                ),
                {
                    "t": tenant,
                    "c": connection.id,
                    "state": _sha(state),
                    "verifier": self._store.seal(connection, pkce.code_verifier, "verifier"),
                    "redirect": redirect_uri,
                    "user": user_id,
                    "expires": datetime.now(UTC) + timedelta(seconds=settings.oauth_redirect_ttl_s),
                },
            )
        endpoint = str(asm.authorization_endpoint)
        joiner = "&" if "?" in endpoint else "?"
        return f"{endpoint}{joiner}{urlencode(params)}"

    # ------------------------------------------------------------------------ finish

    async def finish(
        self,
        tenant: str,
        *,
        state: str,
        code: str | None,
        error: str | None,
        iss: str | None,
        user_id: uuid.UUID | None = None,
    ) -> uuid.UUID:
        async with self._db.transaction(tenant) as conn:
            flow = (
                await conn.execute(
                    text(
                        """
                        UPDATE mcp_oauth_flows SET used_at = now()
                         WHERE state_sha256 = :s AND used_at IS NULL AND expires_at > now()
                        RETURNING connection_id, verifier_sealed, redirect_uri, started_by
                        """
                    ),
                    {"s": _sha(state)},
                )
            ).first()
            if flow is None:
                raise SignInError("This sign-in link expired or was already used; start again.")
            if (
                user_id is not None
                and flow.started_by is not None
                and str(flow.started_by) != str(user_id)
            ):
                raise SignInError("Another admin started this sign-in; start your own.")
            connection = await registry.load_connection(conn, uuid.UUID(str(flow.connection_id)))
        if error:
            async with self._db.transaction(tenant) as conn:
                await registry.mark_state(
                    conn,
                    connection.id,
                    "needs_sign_in",
                    f"The sign-in was not completed: {mask(error)[:200]}",
                )
            return connection.id
        if not code:
            raise SignInError("The sign-in returned no code; start again.")
        config = connection.auth_config
        issuer = config.get("issuer")
        if iss is not None and isinstance(issuer, str) and iss.rstrip("/") != issuer.rstrip("/"):
            raise SignInError("The sign-in answer came from another server; it was refused.")
        if iss is None and config.get("iss_supported"):
            raise SignInError("The sign-in answer did not say which server sent it; refused.")
        endpoint = config.get("token_endpoint")
        if not isinstance(endpoint, str):
            raise SignInError("The connection lost its sign-in settings; start again.")
        verifier = self._store.open(connection, flow.verifier_sealed, "verifier")
        client_id, client_secret = self._store.oauth_client(connection)
        data, headers = client_auth(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": flow.redirect_uri,
                "code_verifier": verifier,
            },
            client_id=client_id,
            client_secret=client_secret,
            method=config.get("token_endpoint_auth_method"),
        )
        resource = config.get("resource")
        if isinstance(resource, str) and resource:
            data["resource"] = resource
        await self._store.guard(endpoint)
        try:
            async with self._store.http() as http:
                response = await http.post(endpoint, data=data, headers=headers)
        except httpx2.HTTPError as error:
            raise ServerUnreachable(
                f"the sign-in server did not answer: {type(error).__name__}"
            ) from None
        if response.status_code not in (200, 201):
            async with self._db.transaction(tenant) as conn:
                await registry.mark_state(
                    conn,
                    connection.id,
                    "needs_sign_in",
                    f"The sign-in server refused the code ({response.status_code}).",
                )
            raise SignInError(f"The sign-in server refused the code ({response.status_code}).")
        try:
            body: Any = response.json()
            tokens = OAuthTokens.from_response(body if isinstance(body, dict) else {})
        except ValueError:
            raise SignInError("The sign-in server's answer was not valid.") from None
        async with self._db.transaction(tenant) as conn:
            await store_tokens(conn, self._store, connection, tokens)
            await conn.execute(
                text(
                    """
                    UPDATE mcp_connections
                       SET oauth_signed_in_at = now(), last_error = NULL,
                           status = CASE WHEN status = 'disabled' THEN status ELSE 'connected' END,
                           last_checked_at = now()
                     WHERE id = :c
                    """
                ),
                {"c": connection.id},
            )
        log.info("MCP connection signed in", extra={"connection": connection.name})
        return connection.id


__all__ = ["OAuthFlow", "SignInError"]
