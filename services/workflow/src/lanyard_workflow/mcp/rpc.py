"""The API's MCP requests, answered by the action runner over request/reply queues (ADR-0040,
SPEC-32): the action runner is the process that holds MCP credentials and talks to servers.

- `rpc.mcp.discover` `{"connection_id"}`: list the server's tools now and store what changed;
  answers `McpDiscoverResponse` (with the plain reason when the server could not be listed).
- `rpc.mcp.oauth` `McpOAuthStart | McpOAuthFinish`: start a sign-in (answers the authorization
  URL) or finish one from the callback (answers which connection signed in, then lists its
  tools).

Server text is untrusted data: stored and shown, never followed.
"""

from __future__ import annotations

import logging
import uuid
from typing import Annotated

from lanyard_contracts.mcp import (
    McpConnectionState,
    McpDiscoverResponse,
    McpOAuthFinish,
    McpOAuthResult,
    McpOAuthStart,
)
from py_common.messaging.rpc import RpcRequestError
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from lanyard_workflow.mcp.gateway import McpGateway
from lanyard_workflow.mcp.oauth import OAuthFlow, SignInError
from lanyard_workflow.mcp.registry import ConnectionNotFound
from lanyard_workflow.mcp.sealing import TokenKeyMissing
from lanyard_workflow.mcp.transport import McpError

log = logging.getLogger(__name__)

QUEUE = "rpc.mcp.discover"
OAUTH_QUEUE = "rpc.mcp.oauth"


class DiscoverRequest(BaseModel):
    connection_id: uuid.UUID


class DiscoverRpc:
    def __init__(self, gateway: McpGateway) -> None:
        self._gateway = gateway

    async def __call__(self, tenant: str, body: bytes) -> bytes:
        try:
            request = DiscoverRequest.model_validate_json(body)
        except ValidationError:
            raise RpcRequestError("the request needs a connection_id") from None
        try:
            outcome = await self._gateway.discover(tenant, request.connection_id)
        except ConnectionNotFound:
            raise RpcRequestError("no such MCP connection") from None
        except TokenKeyMissing:
            raise RpcRequestError(
                "MCP secrets cannot be opened: MCP_TOKEN_KEY is not set on the server"
            ) from None
        sync = outcome.sync
        response = McpDiscoverResponse(
            connection_id=outcome.connection_id,
            state=McpConnectionState(outcome.state),
            tools_found=sync.found,
            new=len(sync.new),
            changed=len(sync.changed),
            removed=len(sync.removed),
            review_requested=outcome.review_requested,
            error=outcome.error,
        )
        return response.model_dump_json().encode()


_OAUTH = TypeAdapter(Annotated[McpOAuthStart | McpOAuthFinish, Field(discriminator="op")])


class OAuthRpc:
    def __init__(self, flow: OAuthFlow, gateway: McpGateway) -> None:
        self._flow = flow
        self._gateway = gateway

    async def __call__(self, tenant: str, body: bytes) -> bytes:
        try:
            request = _OAUTH.validate_json(body)
        except ValidationError:
            raise RpcRequestError("the request is not a sign-in start or finish") from None
        try:
            if isinstance(request, McpOAuthStart):
                url = await self._flow.start(
                    tenant, request.connection_id, request.redirect_uri, request.user_id
                )
                result = McpOAuthResult(
                    connection_id=request.connection_id, ok=True, authorization_url=url
                )
            else:
                connection_id = await self._flow.finish(
                    tenant,
                    state=request.state,
                    code=request.code,
                    error=request.error,
                    iss=request.iss,
                    user_id=request.user_id,
                )
                ok = request.error is None
                if ok:
                    # Signed in: list the tools now, so the admin sees them on return.
                    try:
                        await self._gateway.discover(tenant, connection_id)
                    except McpError as error:  # pragma: no cover - discover marks the state
                        log.warning("discovery after sign-in failed", extra={"error": str(error)})
                result = McpOAuthResult(
                    connection_id=connection_id,
                    ok=ok,
                    error=None if ok else "The sign-in was cancelled or refused.",
                )
        except ConnectionNotFound:
            raise RpcRequestError("no such MCP connection") from None
        except TokenKeyMissing:
            raise RpcRequestError(
                "MCP secrets cannot be sealed: MCP_TOKEN_KEY is not set on the server"
            ) from None
        except (SignInError, McpError) as error:
            result = McpOAuthResult(ok=False, error=str(error)[:500])
        return result.model_dump_json().encode()


def _valid_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


__all__ = ["OAUTH_QUEUE", "QUEUE", "DiscoverRpc", "OAuthRpc"]
