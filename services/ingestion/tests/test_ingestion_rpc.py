"""The knowledge RPC only lets the API switch policy versions (SPEC-19 R19-5, ADR-0040)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, cast

import pytest
from lanyard_ingestion.search_rpc import KnowledgeRpc, chunk_views
from py_common.messaging import rpc as rpc_module
from py_common.messaging.rpc import RpcRequestError


def _rpc() -> KnowledgeRpc:
    return KnowledgeRpc(cast(Any, None), cast(Any, None), cast(Any, None))


async def test_activate_is_refused_without_the_apis_sender() -> None:
    body = json.dumps(
        {"op": "activate", "document_id": "0192f5f8-0000-7000-8000-000000000001", "active": True}
    ).encode()
    for sender in (None, "lanyard_mcp"):
        token = rpc_module._sender.set(sender)
        try:
            with pytest.raises(RpcRequestError, match="only the API"):
                await _rpc()("talentbridge", body)
        finally:
            rpc_module._sender.reset(token)


async def test_an_unknown_operation_is_a_bad_request() -> None:
    with pytest.raises(RpcRequestError, match="unknown operation"):
        await _rpc()("talentbridge", b'{"op": "drop"}')


async def test_content_is_refused_without_the_apis_sender() -> None:
    """A policy's indexed text is for the admin screen only (read through the API)."""
    body = json.dumps(
        {"op": "content", "document_id": "0192f5f8-0000-7000-8000-000000000001"}
    ).encode()
    for sender in (None, "lanyard_mcp"):
        token = rpc_module._sender.set(sender)
        try:
            with pytest.raises(RpcRequestError, match="only the API"):
                await _rpc()("talentbridge", body)
        finally:
            rpc_module._sender.reset(token)


def test_chunk_views_come_back_in_document_order_and_clean() -> None:
    views = chunk_views(
        [
            {"chunk_index": 2, "text": "  Third.  ", "section_path": ["B", " "], "page": 3},
            {"chunk_index": 0, "text": "First.", "clause": "1.1", "page": None},
            {"chunk_index": 1, "text": "", "section_path": None},
        ]
    )
    assert [v.index for v in views] == [0, 1, 2]
    assert views[0].clause == "1.1" and views[0].page is None
    assert views[1].text == "(empty chunk)" and views[1].section_path == []
    assert views[2].text == "Third." and views[2].section_path == ["B"] and views[2].page == 3


# Deleting a policy version (migration 0015). The database function is tested in
# packages/db/tests/test_db_knowledge.py; here, the worker's part: the lock, the call, the chunks
# removed from every collection version of the scope (and no other), and refusals as replies.

DOC = "0192f5f8-0000-7000-8000-000000000009"


class _Row:
    scope = "lumio"


class _Result:
    def __init__(self, row: object) -> None:
        self._row = row

    def first(self) -> object:
        return self._row


class _RefusalError(Exception):
    sqlstate = "23503"

    class diag:  # noqa: N801 - psycopg's attribute name
        message_primary = "case decisions relied on this version (2 agent runs)"


class _Conn:
    def __init__(self, found: bool, refuse: bool) -> None:
        self.found = found
        self.refuse = refuse
        self.statements: list[str] = []

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> _Result:
        sql = str(statement)
        self.statements.append(sql)
        if "delete_knowledge_document" in sql and self.refuse:
            from sqlalchemy.exc import DBAPIError

            raise DBAPIError(sql, params, _RefusalError())
        return _Result(_Row() if self.found else None)


class _Db:
    def __init__(self, conn: _Conn) -> None:
        self.conn = conn

    def transaction(self, tenant: str) -> Any:
        conn = self.conn

        class _Tx:
            async def __aenter__(self) -> _Conn:
                return conn

            async def __aexit__(self, *exc: object) -> None:
                return None

        return _Tx()


class _Qdrant:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    async def get_collections(self) -> Any:
        names = (
            "policies__lumio__v2",
            "policies__lumio__v1",
            "policies__orbit__v1",
            "policies__shared__v3",
        )
        return SimpleNamespace(collections=[SimpleNamespace(name=n) for n in names])

    async def delete(self, *, collection_name: str, points_selector: Any, wait: bool) -> None:
        self.deleted.append(collection_name)


async def _delete(conn: _Conn, qdrant: _Qdrant) -> dict[str, Any]:
    rpc = KnowledgeRpc(cast(Any, None), cast(Any, qdrant), cast(Any, _Db(conn)))
    token = rpc_module._sender.set("lanyard_api")
    try:
        body = json.dumps({"op": "delete", "document_id": DOC, "actor": "user-1"}).encode()
        return cast(dict[str, Any], json.loads(await rpc("talentbridge", body)))
    finally:
        rpc_module._sender.reset(token)


async def test_delete_locks_the_scope_and_clears_every_version_of_its_collection() -> None:
    conn, qdrant = _Conn(found=True, refuse=False), _Qdrant()
    reply = await _delete(conn, qdrant)
    assert reply == {
        "document_id": DOC,
        "deleted": True,
        "collections": ["policies__lumio__v1", "policies__lumio__v2"],
    }
    assert qdrant.deleted == ["policies__lumio__v1", "policies__lumio__v2"]
    assert any("pg_advisory_xact_lock" in s for s in conn.statements)
    lock = next(i for i, s in enumerate(conn.statements) if "pg_advisory_xact_lock" in s)
    call = next(i for i, s in enumerate(conn.statements) if "delete_knowledge_document" in s)
    assert lock < call


async def test_a_refused_or_unknown_version_is_a_reply_and_nothing_is_removed() -> None:
    qdrant = _Qdrant()
    reply = await _delete(_Conn(found=True, refuse=True), qdrant)
    assert reply["deleted"] is False and reply["reason"] == "in_use"
    assert "2 agent runs" in reply["message"]
    missing = await _delete(_Conn(found=False, refuse=False), qdrant)
    assert missing["deleted"] is False and missing["reason"] == "not_found"
    assert qdrant.deleted == []


async def test_delete_is_refused_without_the_apis_sender() -> None:
    body = json.dumps({"op": "delete", "document_id": DOC, "actor": "user-1"}).encode()
    for sender in (None, "lanyard_mcp"):
        token = rpc_module._sender.set(sender)
        try:
            with pytest.raises(RpcRequestError, match="only the API"):
                await _rpc()("talentbridge", body)
        finally:
            rpc_module._sender.reset(token)
