"""The collection template, versions, the alias swap, scope isolation and the embedding stamp
(SPEC-12 commit 1, R12-3, acceptance 1 and 3). Qdrant runs in-process (`:memory:`); the
integration tests repeat the important cases against the real server."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from ingestion_testkit import DIMS, STAMP
from lanyard_ingestion.collections import (
    DENSE,
    SPARSE,
    CollectionScopeError,
    CollectionTemplate,
    ScopedCollections,
    entity_collections,
    parse_versioned,
    policy_alias,
    policy_collections,
    versioned_name,
)
from py_common.llm import EmbeddingModelMismatch
from py_common.llm.embeddings import EmbeddingStamp
from py_common.vectors import verify_embedding_stamps
from qdrant_client import AsyncQdrantClient, models

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect:UserWarning")


@pytest.fixture
async def qdrant() -> AsyncIterator[AsyncQdrantClient]:
    client = AsyncQdrantClient(":memory:")
    yield client
    await client.close()


def _point(n: int, client: str = "lumio") -> models.PointStruct:
    return models.PointStruct(
        id=n,
        vector={DENSE: [0.1] * DIMS, SPARSE: models.SparseVector(indices=[n], values=[1.0])},
        payload={"client": client},
    )


async def test_the_template_has_a_named_dense_vector_bm25_with_idf_and_the_stamp(
    qdrant: AsyncQdrantClient,
) -> None:
    scoped = ScopedCollections.for_policies(qdrant, CollectionTemplate(STAMP), "northbank")
    name, version = await scoped.create_next()
    assert (name, version) == ("policies__northbank__v1", 1)

    info = await qdrant.get_collection(name)
    vectors = info.config.params.vectors
    assert isinstance(vectors, dict)
    assert vectors[DENSE].size == DIMS
    assert vectors[DENSE].distance is models.Distance.COSINE
    sparse = info.config.params.sparse_vectors
    assert sparse is not None
    assert sparse[SPARSE].modifier is models.Modifier.IDF
    metadata = info.config.metadata or {}
    assert EmbeddingStamp.from_metadata(metadata) == STAMP
    assert metadata["lanyard_alias"] == "policies__northbank"
    assert metadata["lanyard_scope"] == "northbank"
    assert metadata["lanyard_version"] == 1


async def test_a_rebuild_makes_version_2_and_moves_the_alias_in_one_step(
    qdrant: AsyncQdrantClient,
) -> None:
    scoped = ScopedCollections.for_policies(qdrant, CollectionTemplate(STAMP), "lumio")
    first, _ = await scoped.create_next()
    await scoped.upsert(first, [_point(1)])
    assert await scoped.swap(first) is None
    assert await scoped.active() == first

    second, version = await scoped.create_next()
    await scoped.upsert(second, [_point(1), _point(2)])
    assert version == 2
    assert await scoped.swap(second) == first
    assert await scoped.active() == second
    assert (await qdrant.count("policies__lumio")).count == 2  # the alias reads version 2

    assert await scoped.prune(keep=0) == [first]
    assert await scoped.versions() == [2]


async def test_versions_keep_counting_after_old_ones_are_pruned(qdrant: AsyncQdrantClient) -> None:
    scoped = ScopedCollections.for_policies(qdrant, CollectionTemplate(STAMP), "orbit")
    for _ in range(3):
        name, _ = await scoped.create_next()
        await scoped.swap(name)
    await scoped.prune(keep=1)
    assert await scoped.versions() == [2, 3]
    assert (await scoped.create_next())[1] == 4


async def test_a_job_for_one_client_cannot_touch_another_clients_collection(
    qdrant: AsyncQdrantClient,
) -> None:
    template = CollectionTemplate(STAMP)
    northbank = policy_collections(qdrant, template)("northbank")
    target, _ = await northbank.create_next()

    lumio = policy_collections(qdrant, template)("lumio")
    for name in (target, "policies__northbank", "policies__shared__v1", "entities__clients"):
        with pytest.raises(CollectionScopeError):
            await lumio.upsert(name, [_point(1)])
    with pytest.raises(CollectionScopeError):
        await lumio.swap(target)
    with pytest.raises(CollectionScopeError):
        await lumio.drop(target)
    assert (await qdrant.count(target)).count == 0


async def test_the_live_collection_is_never_dropped(qdrant: AsyncQdrantClient) -> None:
    scoped = ScopedCollections.for_policies(qdrant, CollectionTemplate(STAMP), "lumio")
    name, _ = await scoped.create_next()
    await scoped.swap(name)
    with pytest.raises(CollectionScopeError, match="live"):
        await scoped.drop(name)
    assert await scoped.prune(keep=0) == []


@pytest.mark.parametrize("scope", ["Lumio", "lumio__v2", "../x", "", "a b"])
def test_invalid_scopes_are_refused(scope: str) -> None:
    with pytest.raises(CollectionScopeError):
        policy_alias(scope)


def test_entity_factory_accepts_only_the_two_entity_aliases(qdrant: AsyncQdrantClient) -> None:
    factory = entity_collections(qdrant, CollectionTemplate(STAMP))
    assert factory("entities__clients").kind == "entities"
    with pytest.raises(CollectionScopeError):
        factory("policies__lumio")


def test_versioned_names_round_trip() -> None:
    assert versioned_name("policies__shared", 12) == "policies__shared__v12"
    assert parse_versioned("policies__shared__v12") == ("policies__shared", 12)
    assert parse_versioned("policies__shared") is None
    with pytest.raises(ValueError, match="start at 1"):
        versioned_name("policies__shared", 0)


async def test_a_worker_with_a_different_embedding_model_refuses_to_start(
    qdrant: AsyncQdrantClient,
) -> None:
    assert await verify_embedding_stamps(qdrant, STAMP) == []  # nothing indexed yet: fine
    scoped = ScopedCollections.for_policies(qdrant, CollectionTemplate(STAMP), "lumio")
    name, _ = await scoped.create_next()
    await scoped.swap(name)
    assert await verify_embedding_stamps(qdrant, STAMP) == ["policies__lumio"]

    smaller = EmbeddingStamp("openai", "text-embedding-3-small", DIMS)
    with pytest.raises(EmbeddingModelMismatch, match="text-embedding-3-small"):
        await verify_embedding_stamps(qdrant, smaller)
    resized = EmbeddingStamp("openai", "text-embedding-3-large", 1024)
    with pytest.raises(EmbeddingModelMismatch, match="1024 dims"):
        await verify_embedding_stamps(qdrant, resized)


async def test_a_collection_without_a_stamp_is_a_mismatch(qdrant: AsyncQdrantClient) -> None:
    await qdrant.create_collection(
        "policies__lumio__v1",
        vectors_config={DENSE: models.VectorParams(size=DIMS, distance=models.Distance.COSINE)},
    )
    await qdrant.update_collection_aliases(
        change_aliases_operations=[
            models.CreateAliasOperation(
                create_alias=models.CreateAlias(
                    collection_name="policies__lumio__v1", alias_name="policies__lumio"
                )
            )
        ]
    )
    with pytest.raises(EmbeddingModelMismatch, match="no embedding stamp"):
        await verify_embedding_stamps(qdrant, STAMP)
