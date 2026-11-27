"""Dense and sparse vectors for one batch of texts (architecture section 12, step 5).

Dense: OpenAI `text-embedding-3-large` through the model layer's `EmbeddingsClient` (rate
limited, costed, stamped). Sparse: FastEmbed `Qdrant/bm25`, which gives term frequencies with
BM25 length normalisation; the collection's IDF modifier supplies the inverse document
frequency at query time, so the index never needs rebuilding as documents are added.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from qdrant_client import models

BM25_MODEL = "Qdrant/bm25"


class DenseEncoder(Protocol):
    async def aembed_documents(self, texts: list[str]) -> list[list[float]]: ...


class SparseEncoder(Protocol):
    async def encode(self, texts: list[str]) -> list[models.SparseVector]: ...


class Bm25Encoder:
    """FastEmbed BM25, loaded once per process and run in a worker thread."""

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

    def _encode_sync(self, texts: list[str]) -> list[models.SparseVector]:
        return [
            models.SparseVector(indices=e.indices.tolist(), values=e.values.tolist())
            for e in self._load().embed(texts)
        ]

    async def encode(self, texts: list[str]) -> list[models.SparseVector]:
        return await asyncio.to_thread(self._encode_sync, texts)


@dataclass(frozen=True)
class Vectors:
    dense: list[float]
    sparse: models.SparseVector


async def encode(texts: list[str], dense: DenseEncoder, sparse: SparseEncoder) -> list[Vectors]:
    """Both vectors for each text; dense and sparse run at the same time."""
    if not texts:
        return []
    dense_vectors, sparse_vectors = await asyncio.gather(
        dense.aembed_documents(texts), sparse.encode(texts)
    )
    if len(dense_vectors) != len(texts) or len(sparse_vectors) != len(texts):
        raise RuntimeError("encoder returned a different number of vectors than texts")
    return [Vectors(d, s) for d, s in zip(dense_vectors, sparse_vectors, strict=True)]
