"""Build a production `PolicySearch`: Qdrant with the read-only key, the model-layer embeddings
for queries, FastEmbed BM25 and the model server's reranker."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from py_common.vectors import QdrantSettings, qdrant_client

from lanyard_search_policy.encoders import Bm25QueryEncoder, DenseQueryEncoder
from lanyard_search_policy.reranker import HttpReranker
from lanyard_search_policy.search import PolicySearch
from lanyard_search_policy.settings import SearchSettings


@asynccontextmanager
async def open_policy_search(
    dense: DenseQueryEncoder,
    *,
    settings: SearchSettings | None = None,
    qdrant_settings: QdrantSettings | None = None,
) -> AsyncIterator[PolicySearch]:
    """`dense` is `ModelLayer.embeddings()`: queries share the index's vector space (R12-3)."""
    settings = settings or SearchSettings()
    client = qdrant_client("read", qdrant_settings)
    reranker = HttpReranker(settings.model_server_url, timeout_s=settings.rerank_timeout_s)
    try:
        yield PolicySearch(
            client,
            dense=dense,
            sparse=Bm25QueryEncoder(cache_dir=settings.fastembed_cache_dir),
            reranker=reranker,
            settings=settings,
        )
    finally:
        await reranker.aclose()
        await client.close()
