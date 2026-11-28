"""Query encoders: the same two vector spaces the ingestion worker indexed (SPEC-12).

Dense: OpenAI `text-embedding-3-large` through the model layer's `EmbeddingsClient`, so queries
and chunks share one space (the workflow refuses to start on a stamp mismatch, R12-3). An outage
raises `EmbeddingsUnavailable`, and search falls back to BM25 alone (R13-1).

Sparse: FastEmbed `Qdrant/bm25` in query mode (`query_embed`), which weighs each query term once;
Qdrant applies the collection's IDF at query time.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Protocol

from qdrant_client import models

BM25_MODEL = "Qdrant/bm25"


class DenseQueryEncoder(Protocol):
    async def aembed_query(self, text: str) -> list[float]: ...


class SparseQueryEncoder(Protocol):
    async def encode_query(self, text: str) -> models.SparseVector: ...


class Bm25QueryEncoder:
    """FastEmbed BM25 for queries, loaded once per process and run in a worker thread."""

    def __init__(self, *, cache_dir: Path | None = None) -> None:
        self._cache_dir = cache_dir
        self._model: Any = None

    def _load(self) -> Any:
        if self._model is None:
            from fastembed import SparseTextEmbedding

            self._model = SparseTextEmbedding(
                BM25_MODEL, cache_dir=str(self._cache_dir) if self._cache_dir else None
            )
        return self._model

    def _encode_sync(self, text: str) -> models.SparseVector:
        embedding = next(iter(self._load().query_embed(text)))
        return models.SparseVector(
            indices=embedding.indices.tolist(), values=embedding.values.tolist()
        )

    async def encode_query(self, text: str) -> models.SparseVector:
        return await asyncio.to_thread(self._encode_sync, text)
