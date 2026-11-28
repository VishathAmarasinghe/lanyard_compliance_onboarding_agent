"""Request and reply over RabbitMQ (ADR-0040) on a real broker with the real topology.

The server answers on an `rpc.*` queue; the client waits on direct reply-to. The sender the
handler sees is the broker user the request declared, which RabbitMQ checks, so it can gate an
operation to one caller (SPEC-19 R19-5: the MCP server may search, never switch a policy).
"""

from __future__ import annotations

import json

import pytest
from py_common.messaging.connection import connect
from py_common.messaging.rpc import RpcClient, RpcError, RpcRequestError, RpcServer, current_sender

pytestmark = pytest.mark.integration

QUEUE = "rpc.knowledge"
ADMIN = "lanyard_admin"


async def test_a_request_is_answered_once_with_the_senders_name(rabbit_vhost: str) -> None:
    seen: list[tuple[str, str | None]] = []

    async def handler(tenant: str, body: bytes) -> bytes:
        message = json.loads(body)
        seen.append((tenant, current_sender()))
        if message.get("op") == "bad":
            raise RpcRequestError("unknown operation")
        return json.dumps({"echo": message, "sender": current_sender()}).encode()

    server_connection = await connect(rabbit_vhost, name="rpc-server-test")
    client_connection = await connect(rabbit_vhost, name="rpc-client-test")
    try:
        server = RpcServer(
            name="knowledge",
            queue=QUEUE,
            handler=handler,
            channel=await server_connection.channel(),
        )
        await server.start()
        anonymous = RpcClient(client_connection, timeout_s=5)
        answer = await anonymous.request(QUEUE, "talentbridge", {"op": "search"})
        assert answer == {"echo": {"op": "search"}, "sender": None}

        named = RpcClient(client_connection, user=ADMIN, timeout_s=5)
        assert (await named.request(QUEUE, "talentbridge", {"op": "x"}))["sender"] == ADMIN

        with pytest.raises(RpcError) as refused:
            await named.request(QUEUE, "talentbridge", {"op": "bad"})
        assert refused.value.code == "bad_request"
        assert seen == [("talentbridge", None), ("talentbridge", ADMIN), ("talentbridge", ADMIN)]
        await server.stop()
    finally:
        await client_connection.close()
        await server_connection.close()


async def test_nobody_answering_is_a_timeout(rabbit_vhost: str) -> None:
    connection = await connect(rabbit_vhost, name="rpc-timeout-test")
    try:
        client = RpcClient(connection, timeout_s=0.5)
        with pytest.raises(RpcError) as timed_out:
            await client.request("rpc.mcp.discover", "talentbridge", {})
        assert timed_out.value.code == "timeout"
    finally:
        await connection.close()


async def test_the_broker_refuses_a_forged_sender(rabbit_vhost: str) -> None:
    seen: list[str | None] = []

    async def handler(tenant: str, body: bytes) -> bytes:
        seen.append(current_sender())
        return b"{}"

    server_connection = await connect(rabbit_vhost, name="rpc-server-forged")
    client_connection = await connect(rabbit_vhost, name="rpc-client-forged")
    try:
        server = RpcServer(
            name="knowledge",
            queue=QUEUE,
            handler=handler,
            channel=await server_connection.channel(),
        )
        await server.start()
        forged = RpcClient(client_connection, user="lanyard_api", timeout_s=1)
        with pytest.raises(Exception):  # noqa: B017 - the channel closes or the answer never comes
            await forged.request(QUEUE, "talentbridge", {"op": "activate"})
        assert "lanyard_api" not in seen
        await server.stop()
    finally:
        await client_connection.close()
        await server_connection.close()
