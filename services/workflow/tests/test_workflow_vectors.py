"""The workflow worker refuses to start on an embedding-model mismatch (SPEC-12 R12-3)."""

from __future__ import annotations

import pytest
from lanyard_workflow import vectors
from py_common.llm import EmbeddingModelMismatch
from py_common.llm.embeddings import EmbeddingStamp
from py_common.vectors import QdrantSettings
from qdrant_client import AsyncQdrantClient, models


async def _collection_with_stamp(client: AsyncQdrantClient, stamp: EmbeddingStamp) -> None:
    await client.create_collection(
        "policies__lumio__v1",
        vectors_config={"dense": models.VectorParams(size=8, distance=models.Distance.COSINE)},
        metadata=stamp.as_metadata(),
    )
    await client.update_collection_aliases(
        change_aliases_operations=[
            models.CreateAliasOperation(
                create_alias=models.CreateAlias(
                    collection_name="policies__lumio__v1", alias_name="policies__lumio"
                )
            )
        ]
    )


@pytest.fixture
def memory_qdrant(monkeypatch: pytest.MonkeyPatch) -> AsyncQdrantClient:
    client = AsyncQdrantClient(":memory:")
    monkeypatch.setattr(vectors, "qdrant_client", lambda access, settings=None: client)
    return client


async def test_a_collection_from_another_embedding_model_stops_the_worker(
    memory_qdrant: AsyncQdrantClient,
) -> None:
    await _collection_with_stamp(
        memory_qdrant, EmbeddingStamp("openai", "text-embedding-3-small", 1536)
    )
    with pytest.raises(EmbeddingModelMismatch, match="text-embedding-3-small"):
        await vectors.check_embedding_stamps()


async def test_a_matching_collection_lets_the_worker_start(
    memory_qdrant: AsyncQdrantClient,
) -> None:
    await _collection_with_stamp(memory_qdrant, vectors.configured_stamp())
    await vectors.check_embedding_stamps()


async def test_an_unreachable_qdrant_is_not_a_mismatch() -> None:
    await vectors.check_embedding_stamps(QdrantSettings(url="http://127.0.0.1:9", timeout_s=1))
