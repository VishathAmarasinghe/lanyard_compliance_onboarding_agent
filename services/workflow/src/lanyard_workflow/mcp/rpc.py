"""MCP tool discovery for admins (SPEC-20 commit 3): `rpc.mcp.discover`.

The API's `POST /admin/mcp/{id}/discover` publishes `{"connection_id": "<uuid>"}` to this request
and reply queue (ADR-0040). The action runner, the only process that talks to client systems,
lists the server's tools, stores each description by hash and disables any grant whose pinned
description changed, then answers with what it found for the admin to review. The descriptions
are untrusted data: returned to be shown, never followed.
"""

from __future__ import annotations

import re
import uuid

from lanyard_contracts.api import McpDiscoverResponse, McpToolDescription
from py_common.messaging.rpc import RpcRequestError
from pydantic import BaseModel, ValidationError

from lanyard_workflow.mcp.gateway import McpGateway
from lanyard_workflow.mcp.registry import ConnectionNotFound
from lanyard_workflow.mcp.transport import McpError

QUEUE = "rpc.mcp.discover"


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
            tools = await self._gateway.discover(tenant, request.connection_id)
        except ConnectionNotFound:
            raise RpcRequestError("no such MCP connection") from None
        except McpError as error:
            raise RpcRequestError(f"the MCP server could not be listed: {error}") from None
        response = McpDiscoverResponse(
            connection_id=request.connection_id,
            tools=[
                McpToolDescription(
                    name=t.name,
                    description=t.description,
                    description_sha256=t.description_sha256,
                    read_only=t.read_only,
                )
                for t in tools
                if _valid_name(t.name)
            ],
        )
        return response.model_dump_json().encode()


def _valid_name(name: str) -> bool:
    return re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", name) is not None
