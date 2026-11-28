"""The read-only Lanyard MCP server (SPEC-19 R19-5): exactly the read-only tools, every answer
scoped to the client the bearer token names, nothing for another client's case, masked text and
no write path."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from typing import Any

import httpx2
import pytest
import uvicorn
from lanyard_mcp_server.cases import CaseReader
from lanyard_mcp_server.credentials import Caller, CredentialError, Credentials
from lanyard_mcp_server.policy import PolicyLookup
from lanyard_mcp_server.server import build_app
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from py_common.db import Database
from sqlalchemy import URL, text
from sqlalchemy.exc import DBAPIError

NORTHBANK_TOKEN = "northbank-token-0123456789"  # noqa: S105 - test values
ORBIT_TOKEN = "orbit-token-0123456789abcdef"  # noqa: S105
TOKENS = f"northbank:{NORTHBANK_TOKEN}, orbit:{ORBIT_TOKEN}"
NORTHBANK = Caller("talentbridge", "northbank")
ORBIT = Caller("talentbridge", "orbit")


class FakeKnowledge:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []

    async def request(self, queue: str, tenant: str, body: Any) -> Any:
        self.calls.append((queue, tenant, body))
        return {
            "no_rule_found": False,
            "chunks": [
                {
                    "chunk_id": "c1",
                    "scope": "northbank",
                    "document_title": "Northbank onboarding policy",
                    "document_version": "1.0",
                    "section_path": ["Right to work", "Checks"],
                    "clause": "4.2",
                    "page": 3,
                    "effective_date": "2026-01-01",
                    "text": "Record the online check result. Contact hr@northbank.example.test.",
                    "score": 0.91,
                }
            ],
        }


# ------------------------------------------------------------------------------- credentials


def test_each_token_names_one_client() -> None:
    creds = Credentials.parse("talentbridge", TOKENS)
    assert creds.resolve(NORTHBANK_TOKEN) == NORTHBANK
    assert creds.resolve(ORBIT_TOKEN) == ORBIT
    assert creds.resolve("not-a-token-at-all-0000") is None
    assert creds.resolve("") is None


@pytest.mark.parametrize(
    "text_value",
    ["northbank", "northbank:short", "Bad Client:0123456789abcdefgh", "a:0123456789abcdef,a:x"],
)
def test_a_malformed_token_list_is_refused(text_value: str) -> None:
    with pytest.raises(CredentialError):
        Credentials.parse("talentbridge", text_value)


def test_two_clients_cannot_share_a_token() -> None:
    with pytest.raises(CredentialError, match="share"):
        Credentials.parse("talentbridge", f"a:{ORBIT_TOKEN},b:{ORBIT_TOKEN}")


async def test_policy_lookup_searches_the_callers_client_and_masks_text() -> None:
    knowledge = FakeKnowledge()
    answer = await PolicyLookup(knowledge).lookup(NORTHBANK, "How is right to work checked?")
    assert knowledge.calls == [
        (
            "rpc.knowledge",
            "talentbridge",
            {
                "op": "search",
                "request": {"scope": "northbank", "query": "How is right to work checked?"},
            },
        )
    ]
    passage = answer["passages"][0]
    assert passage["section"] == "Right to work > Checks" and passage["clause"] == "4.2"
    assert "hr@northbank" not in passage["text"]
    assert (await PolicyLookup(None).lookup(NORTHBANK, "q"))["available"] is False


# ------------------------------------------------------------------------------- database


@pytest.mark.integration
async def test_the_reader_sees_only_the_callers_client(mcp_db: Database) -> None:
    reader = CaseReader(mcp_db)
    priya = await reader.by_id(NORTHBANK, "TB-2026-0101")
    assert priya is not None
    assert priya["state_label"] == "Needs review"
    assert priya["blocking"][0]["code"] == "RTW_CHECK_NOT_RECORDED"
    assert "W12345678" not in priya["blocking"][0]["text"]
    assert priya["open_items"] == [{"requirement_id": "uk.rtw", "status": "uncertain"}]
    # Another client's case does not exist for this caller, by ID or by name.
    assert await reader.by_id(NORTHBANK, "TB-2026-0102") is None
    assert [c["case_id"] for c in await reader.by_name(NORTHBANK, "Priya")] == ["TB-2026-0101"]
    assert [c["case_id"] for c in await reader.by_name(ORBIT, "Priya")] == ["TB-2026-0103"]
    assert [c["case_id"] for c in await reader.needing_review(ORBIT)] == ["TB-2026-0103"]
    # A name fragment with LIKE wildcards matches literally.
    assert await reader.by_name(ORBIT, "%") == []


@pytest.mark.integration
async def test_the_reader_cannot_write(mcp_db: Database) -> None:
    with pytest.raises(DBAPIError):
        async with mcp_db.transaction("talentbridge") as conn:
            await conn.execute(text("UPDATE cases SET state = 'ready'"))


# ------------------------------------------------------------------------------- over HTTP


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _serve(database: URL, knowledge: FakeKnowledge) -> Iterator[str]:
    port = _free_port()
    db = Database(database, pool_size=2)
    app = build_app(
        CaseReader(db), PolicyLookup(knowledge), Credentials.parse("talentbridge", TOKENS)
    )
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "the MCP server did not start"
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@pytest.fixture
def running(database: URL) -> Iterator[tuple[str, FakeKnowledge]]:
    knowledge = FakeKnowledge()
    for url in _serve(database, knowledge):
        yield url, knowledge


async def _call(url: str, token: str, tool: str, args: dict[str, Any]) -> Any:
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http,
        Client(streamable_http_client(url, http_client=http), cache=None) as client,
    ):
        return await client.call_tool(tool, args)


@pytest.mark.integration
async def test_a_client_lists_exactly_the_read_only_tools(
    running: tuple[str, FakeKnowledge],
) -> None:
    url, _ = running
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {NORTHBANK_TOKEN}"}) as http,
        Client(streamable_http_client(url, http_client=http), cache=None) as client,
    ):
        tools = (await client.list_tools()).tools
    assert {t.name for t in tools} == {"case_status", "cases_needing_review", "policy_lookup"}
    for tool in tools:
        assert tool.annotations is not None and tool.annotations.read_only_hint is True


@pytest.mark.integration
async def test_another_clients_case_returns_nothing(running: tuple[str, FakeKnowledge]) -> None:
    url, knowledge = running
    own = await _call(url, NORTHBANK_TOKEN, "case_status", {"candidate_name": "Priya"})
    assert own.structured_content is not None
    assert own.structured_content["found"] is True
    assert own.structured_content["case"]["case_id"] == "TB-2026-0101"
    assert own.structured_content["case"]["next_step"].startswith("A coordinator")

    other = await _call(url, NORTHBANK_TOKEN, "case_status", {"case_id": "TB-2026-0102"})
    assert other.structured_content == {"found": False, "case": None}

    queue = await _call(url, ORBIT_TOKEN, "cases_needing_review", {})
    assert queue.structured_content is not None
    assert [c["case_id"] for c in queue.structured_content["cases"]] == ["TB-2026-0103"]

    await _call(url, ORBIT_TOKEN, "policy_lookup", {"question": "Police clearance age?"})
    assert knowledge.calls[-1][2]["request"]["scope"] == "orbit"


@pytest.mark.integration
async def test_a_request_without_a_valid_token_is_refused(
    running: tuple[str, FakeKnowledge],
) -> None:
    url, _ = running
    async with httpx2.AsyncClient() as http:
        missing = await http.post(url, json={})
        wrong = await http.post(url, json={}, headers={"Authorization": "Bearer nope-nope-nope"})
        health = await http.get(url.replace("/mcp", "/healthz"))
    assert missing.status_code == 401 and wrong.status_code == 401
    assert health.status_code == 200
