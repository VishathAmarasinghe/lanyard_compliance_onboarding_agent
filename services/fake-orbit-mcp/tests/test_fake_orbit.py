"""The fake Orbit ticketing MCP server (SPEC-19 commit 3): its tools, idempotency, bearer auth
and the changed-description variant."""

from __future__ import annotations

import httpx2
import pytest
from lanyard_fake_orbit_mcp.server import (
    CHANGED_SUFFIX,
    CREATE_DESCRIPTION,
    TicketStore,
    build_server,
)
from lanyard_fake_orbit_mcp.testing import serve_in_thread
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

TOKEN = "test-orbit-token"  # noqa: S105 - a test value

ARGS = {
    "case_id": "TB-2026-0042",
    "candidate_name": "Amaya Fernando",
    "role": "RF Engineer",
    "start_date": "2026-12-01",
}


async def test_tools_are_listed_with_their_descriptions_and_hints() -> None:
    async with Client(build_server(TicketStore())) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == {"create_ticket", "get_ticket"}
    assert tools["create_ticket"].description == CREATE_DESCRIPTION
    assert tools["get_ticket"].annotations is not None
    assert tools["get_ticket"].annotations.read_only_hint is True
    assert "idempotency_key" in tools["create_ticket"].input_schema["properties"]


async def test_the_same_idempotency_key_creates_one_ticket() -> None:
    store = TicketStore()
    async with Client(build_server(store)) as client:
        first = await client.call_tool("create_ticket", {**ARGS, "idempotency_key": "k1"})
        again = await client.call_tool("create_ticket", {**ARGS, "idempotency_key": "k1"})
        found = await client.call_tool("get_ticket", {"idempotency_key": "k1"})
    assert first.structured_content is not None and again.structured_content is not None
    assert first.structured_content["ticket_id"] == again.structured_content["ticket_id"]
    assert again.structured_content["created"] is False
    assert len(store.all()) == 1
    assert found.structured_content is not None and found.structured_content["found"] is True


async def test_the_changed_variant_serves_a_different_description() -> None:
    async with Client(build_server(TicketStore(), description_variant="changed")) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert tools["create_ticket"].description == CREATE_DESCRIPTION + CHANGED_SUFFIX


async def test_over_http_a_request_without_the_token_is_refused() -> None:
    with serve_in_thread(TOKEN) as running:
        async with httpx2.AsyncClient() as http:
            refused = await http.post(running.url, json={})
            health = await http.get(running.url.replace("/mcp", "/healthz"))
        assert refused.status_code == 401
        assert health.status_code == 200
        headers = {"Authorization": f"Bearer {TOKEN}"}
        async with (
            httpx2.AsyncClient(headers=headers) as http,
            Client(streamable_http_client(running.url, http_client=http), cache=None) as client,
        ):
            result = await client.call_tool("create_ticket", ARGS)
        assert result.structured_content is not None
        assert result.structured_content["ticket_id"].startswith("ORB-")


@pytest.mark.parametrize("token", ["nope", "wrong"])
async def test_a_wrong_token_is_refused(token: str) -> None:
    with serve_in_thread(TOKEN) as running:
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
            response = await http.post(running.url, json={})
    assert response.status_code == 401
