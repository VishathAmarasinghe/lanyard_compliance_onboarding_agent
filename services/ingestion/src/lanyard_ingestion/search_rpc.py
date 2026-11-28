"""Admin requests to the ingestion worker over `rpc.knowledge` (SPEC-20 R20-3, R20-4, ADR-0040).

Two operations, both asked by the API and answered at once:

- `search`: the admin test search. A `KnowledgeSearchRequest` is answered with the agent's own
  search for that scope (ranked chunks and their scores), so a compliance lead sees exactly what
  the agent would see. Only active versions are searched.
- `activate`: switch a policy version on or off. The search filters on each chunk's `active`
  payload flag, so the flag is changed in the live Qdrant collection and in the registry
  together. Only a version in the scope's live collection can be switched; an older version that
  was superseded is not in it, and must be uploaded again to become current.

The ingestion worker answers because it alone holds the Qdrant write key (section 12). The
read-only Lanyard MCP server (SPEC-19 R19-5) may also send `search`; `activate` is answered only
for a request whose broker-checked sender is the API's user.
"""

from __future__ import annotations

import json
import uuid
from contextlib import AsyncExitStack
from typing import Any

from lanyard_contracts.api import KnowledgeSearchRequest
from lanyard_search_policy.admin import admin_search_request
from lanyard_search_policy.encoders import Bm25QueryEncoder
from lanyard_search_policy.reranker import HttpReranker
from lanyard_search_policy.search import PolicySearch
from lanyard_search_policy.settings import SearchSettings
from py_common.db import Database
from py_common.messaging.rpc import RpcRequestError, current_sender
from pydantic import BaseModel, ValidationError
from qdrant_client import AsyncQdrantClient, models
from sqlalchemy import text

from lanyard_ingestion.collections import parse_versioned
from lanyard_ingestion.runtime import Runtime

QUEUE = "rpc.knowledge"
ADMIN_SENDERS = frozenset({"lanyard_api"})
"""Broker users that may switch a policy version on or off (the API, for an admin)."""


class ActivateRequest(BaseModel):
    document_id: uuid.UUID
    active: bool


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
        raise RpcRequestError("unknown operation")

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
