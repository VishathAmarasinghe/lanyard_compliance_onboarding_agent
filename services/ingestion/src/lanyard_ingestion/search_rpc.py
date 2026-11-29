"""Admin requests to the ingestion worker over `rpc.knowledge` (SPEC-20 R20-3, R20-4, ADR-0040).

Four operations, all asked by the API and answered at once:

- `search`: the admin test search. A `KnowledgeSearchRequest` is answered with the agent's own
  search for that scope (ranked chunks and their scores), so a compliance lead sees exactly what
  the agent would see. Only active versions are searched.
- `activate`: switch a policy version on or off. The search filters on each chunk's `active`
  payload flag, so the flag is changed in the live Qdrant collection and in the registry
  together. Only a version in the scope's live collection can be switched; an older version that
  was superseded is not in it, and must be uploaded again to become current.
- `content`: a policy version's indexed text, chunk by chunk in document order, as the search
  sees it (the admin's "indexed text" view of a policy). Read from the version's own collection,
  so it works for active and inactive versions alike.
- `delete`: delete a policy version that is switched off and that no case decision relied on
  (migration 0015). `app.delete_knowledge_document` checks the rules, deletes the registry row,
  queues the original file for the retention sweep and writes the audit entry. In the same
  transaction, under the scope's build lock, the version's chunks are deleted from every
  collection version of its scope. A refusal is a normal reply (`deleted: false` with a reason),
  so the API can answer 404 or 409.

The ingestion worker answers because it alone holds the Qdrant write key (section 12). The
read-only Lanyard MCP server (SPEC-19 R19-5) may also send `search`; `activate`, `content` and
`delete` are answered only for a request whose broker-checked sender is the API's user.
"""

from __future__ import annotations

import json
import uuid
from contextlib import AsyncExitStack
from typing import Any

from lanyard_contracts.api import KnowledgeChunkView, KnowledgeSearchRequest
from lanyard_search_policy.admin import admin_search_request
from lanyard_search_policy.encoders import Bm25QueryEncoder
from lanyard_search_policy.reranker import HttpReranker
from lanyard_search_policy.search import PolicySearch
from lanyard_search_policy.settings import SearchSettings
from py_common.db import Database
from py_common.messaging.rpc import RpcRequestError, current_sender
from pydantic import BaseModel, Field, ValidationError
from qdrant_client import AsyncQdrantClient, models
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from lanyard_ingestion.collections import parse_versioned, policy_alias
from lanyard_ingestion.registry import lock_scope
from lanyard_ingestion.runtime import Runtime

QUEUE = "rpc.knowledge"
ADMIN_SENDERS = frozenset({"lanyard_api"})
"""Broker users that may switch a policy version on or off (the API, for an admin)."""


class ActivateRequest(BaseModel):
    document_id: uuid.UUID
    active: bool


class ContentRequest(BaseModel):
    document_id: uuid.UUID


class DeleteRequest(BaseModel):
    document_id: uuid.UUID
    actor: str = Field(min_length=1, max_length=100)


REFUSALS = {"P0002": "not_found", "55006": "not_allowed", "23503": "in_use"}
"""SQLSTATEs `app.delete_knowledge_document` raises for a refusal, and the reply's reason."""


def refusal_of(error: DBAPIError) -> tuple[str, str] | None:
    """The reason and message of a refusal by the delete function, or None for any other error."""
    original = error.orig
    reason = REFUSALS.get(str(getattr(original, "sqlstate", "") or ""))
    if reason is None:
        return None
    diag = getattr(original, "diag", None)
    message = str(getattr(diag, "message_primary", "") or "this version cannot be deleted")
    return reason, message[:300]


CONTENT_PAGE = 256
"""Points fetched per scroll call; a policy is a few dozen chunks."""


def chunk_views(payloads: list[dict[str, Any]]) -> list[KnowledgeChunkView]:
    """The chunks of one document as views, in document order (by chunk index)."""
    views = [
        KnowledgeChunkView(
            index=int(p.get("chunk_index", 0)),
            section_path=[str(s)[:200] for s in (p.get("section_path") or []) if str(s).strip()],
            clause=str(p["clause"])[:100] if p.get("clause") else None,
            page=int(p["page"]) if p.get("page") else None,
            text=str(p.get("text") or "").strip()[:20_000] or "(empty chunk)",
        )
        for p in payloads
    ]
    return sorted(views, key=lambda v: v.index)


class KnowledgeRpc:
    def __init__(
        self,
        search: PolicySearch,
        qdrant: AsyncQdrantClient,
        db: Database,
        *,
        admin_senders: frozenset[str] = ADMIN_SENDERS,
    ) -> None:
        self._search = search
        self._qdrant = qdrant
        self._db = db
        self._admin_senders = admin_senders

    async def __call__(self, tenant: str, body: bytes) -> bytes:
        try:
            message: Any = json.loads(body)
        except ValueError:
            raise RpcRequestError("the request is not JSON") from None
        op = message.get("op") if isinstance(message, dict) else None
        if op == "search":
            return await self.search(tenant, message.get("request"))
        if op == "activate":
            if current_sender() not in self._admin_senders:
                raise RpcRequestError("only the API may switch a policy version on or off")
            return await self.activate(tenant, message)
        if op == "content":
            if current_sender() not in self._admin_senders:
                raise RpcRequestError("only the API may read a policy's indexed text")
            return await self.content(tenant, message)
        if op == "delete":
            if current_sender() not in self._admin_senders:
                raise RpcRequestError("only the API may delete a policy version")
            return await self.delete(tenant, message)
        raise RpcRequestError("unknown operation")

    async def delete(self, tenant: str, raw: object) -> bytes:
        try:
            request = DeleteRequest.model_validate(raw)
        except ValidationError:
            raise RpcRequestError("delete needs a document_id and an actor") from None
        document_id = str(request.document_id)
        try:
            async with self._db.transaction(tenant) as conn:
                row = (
                    await conn.execute(
                        text("SELECT scope FROM knowledge_documents WHERE id = :id"),
                        {"id": request.document_id},
                    )
                ).first()
                if row is None:
                    return _refused(document_id, "not_found", "no such policy version")
                alias = policy_alias(str(row.scope))
                # The lock an ingestion build of this scope holds: a build never copies a version
                # that is being deleted, and a delete never races an alias swap.
                await lock_scope(conn, tenant, alias)
                await conn.execute(
                    text("SELECT app.delete_knowledge_document(:id, :actor)"),
                    {"id": request.document_id, "actor": request.actor},
                )
                collections = await self._versions_of(alias)
                selector = models.FilterSelector(
                    filter=models.Filter(
                        must=[
                            models.FieldCondition(
                                key="document_id", match=models.MatchValue(value=document_id)
                            ),
                            models.FieldCondition(
                                key="tenant_id", match=models.MatchValue(value=tenant)
                            ),
                        ]
                    )
                )
                for name in collections:
                    await self._qdrant.delete(
                        collection_name=name, points_selector=selector, wait=True
                    )
        except DBAPIError as error:
            refusal = refusal_of(error)
            if refusal is None:
                raise
            return _refused(document_id, *refusal)
        return json.dumps(
            {"document_id": document_id, "deleted": True, "collections": collections}
        ).encode()

    async def _versions_of(self, alias: str) -> list[str]:
        """Every physical collection of one alias: the live one and the retired ones."""
        response = await self._qdrant.get_collections()
        names = []
        for found in response.collections:
            parsed = parse_versioned(found.name)
            if parsed is not None and parsed[0] == alias:
                names.append(found.name)
        return sorted(names)

    async def content(self, tenant: str, raw: object) -> bytes:
        try:
            request = ContentRequest.model_validate(raw)
        except ValidationError:
            raise RpcRequestError("content needs a document_id") from None
        async with self._db.transaction(tenant) as conn:
            row = (
                await conn.execute(
                    text("SELECT id, status, collection FROM knowledge_documents WHERE id = :id"),
                    {"id": request.document_id},
                )
            ).first()
        if row is None:
            raise RpcRequestError("no such policy version")
        if row.status != "ready" or not row.collection:
            return json.dumps({"chunks": []}).encode()
        payloads: list[dict[str, Any]] = []
        offset: Any = None
        selector = models.Filter(
            must=[
                models.FieldCondition(
                    key="document_id", match=models.MatchValue(value=str(row.id))
                ),
                models.FieldCondition(key="tenant_id", match=models.MatchValue(value=tenant)),
            ]
        )
        while True:
            points, offset = await self._qdrant.scroll(
                collection_name=row.collection,
                scroll_filter=selector,
                limit=CONTENT_PAGE,
                offset=offset,
                with_payload=True,
                with_vectors=False,
            )
            payloads.extend(dict(p.payload or {}) for p in points)
            if offset is None:
                break
        views = chunk_views(payloads)
        return json.dumps({"chunks": [v.model_dump(mode="json") for v in views]}).encode()

    async def search(self, tenant: str, raw: object) -> bytes:
        try:
            request = KnowledgeSearchRequest.model_validate(raw)
        except ValidationError as error:
            raise RpcRequestError(
                f"invalid search request: {error.error_count()} problem(s)"
            ) from None
        result = await admin_search_request(self._search, tenant, request)
        return result.to_response().model_dump_json().encode()

    async def activate(self, tenant: str, raw: object) -> bytes:
        try:
            request = ActivateRequest.model_validate(raw)
        except ValidationError:
            raise RpcRequestError("activate needs a document_id and active") from None
        async with self._db.transaction(tenant) as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT id, scope, status, collection, active FROM knowledge_documents "
                        "WHERE id = :id FOR UPDATE"
                    ),
                    {"id": request.document_id},
                )
            ).first()
            if row is None:
                raise RpcRequestError("no such policy version")
            if row.status != "ready" or not row.collection:
                raise RpcRequestError("this version is not ingested yet")
            parsed = parse_versioned(row.collection)
            live = await self._live(parsed[0]) if parsed else None
            if live != row.collection:
                raise RpcRequestError(
                    "this version is not in the live index (a newer upload replaced it); "
                    "upload it again to make it current"
                )
            await self._qdrant.set_payload(
                collection_name=row.collection,
                payload={"active": request.active},
                points=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="document_id", match=models.MatchValue(value=str(row.id))
                        )
                    ]
                ),
                wait=True,
            )
            await conn.execute(
                text(
                    "UPDATE knowledge_documents SET active = :a, updated_at = now() WHERE id = :id"
                ),
                {"a": request.active, "id": row.id},
            )
        return json.dumps({"document_id": str(row.id), "active": request.active}).encode()

    async def _live(self, alias: str) -> str | None:
        response = await self._qdrant.get_aliases()
        for found in response.aliases:
            if found.alias_name == alias:
                return str(found.collection_name)
        return None


def _refused(document_id: str, reason: str, message: str) -> bytes:
    return json.dumps(
        {"document_id": document_id, "deleted": False, "reason": reason, "message": message}
    ).encode()


async def open_knowledge_rpc(runtime: Runtime, stack: AsyncExitStack) -> KnowledgeRpc:
    settings = SearchSettings()
    reranker = HttpReranker(settings.model_server_url, timeout_s=settings.rerank_timeout_s)
    stack.push_async_callback(reranker.aclose)
    search = PolicySearch(
        runtime.qdrant,
        dense=runtime.layer.embeddings(),
        sparse=Bm25QueryEncoder(cache_dir=settings.fastembed_cache_dir),
        reranker=reranker,
        settings=settings,
    )
    return KnowledgeRpc(search, runtime.qdrant, runtime.db)
