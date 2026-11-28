"""`resolve_client`, `resolve_institution` and the university list (SPEC-13 commit 4)."""

from __future__ import annotations

import pytest
import resolver_fixtures
from lanyard_contracts.knowledge import EntityKind
from lanyard_resolvers import (
    EntityResolver,
    MatchMethod,
    ResolutionStatus,
    match_university,
    normalise_name,
)
from qdrant_client import AsyncQdrantClient
from search_testkit import TENANT, HashDense, HashSparse

# The fixtures live in a module, not a conftest (one conftest per tools tree for mypy).
entity_server = resolver_fixtures.entity_server
entities = resolver_fixtures.entities


def test_normalise_name() -> None:
    assert normalise_name("The University of Moratuwa.") == "university of moratuwa"
    assert normalise_name("  UNIVERSITY   of  Moratuwa ") == "university of moratuwa"
    assert normalise_name("Université") == "universite"


def test_match_university_is_exact_only() -> None:
    found = match_university("the university of moratuwa")
    assert found is not None and found.id == "university-of-moratuwa" and found.recognised
    assert match_university("UoM") is not None
    assert match_university("University of Moratuwaa") is None  # a near miss is for a person


def _resolver(client: AsyncQdrantClient, *, dense: HashDense | None = None) -> EntityResolver:
    return EntityResolver(client, dense=dense or HashDense(), sparse=HashSparse())


@pytest.mark.integration
async def test_exact_and_alternative_names(entities: AsyncQdrantClient) -> None:
    resolver = _resolver(entities)
    found = await resolver.resolve_client(TENANT, "northbank")
    assert found.status is ResolutionStatus.MATCHED
    assert found.entity_id == "northbank" and found.method is MatchMethod.EXACT
    uni = await resolver.resolve_institution(TENANT, "UoM")
    assert uni.entity_id == "university-of-moratuwa"
    assert uni.entity is not None and uni.entity.recognised


@pytest.mark.integration
async def test_fuzzy_match_when_clearly_ahead(entities: AsyncQdrantClient) -> None:
    found = await _resolver(entities).resolve_client(TENANT, "Northbank Financial Ltd")
    assert found.status is ResolutionStatus.MATCHED
    assert found.entity_id == "northbank"
    assert found.method in {MatchMethod.FUZZY, MatchMethod.SEARCH}


@pytest.mark.integration
async def test_unknown_names_are_not_guessed(entities: AsyncQdrantClient) -> None:
    resolver = _resolver(entities)
    missing = await resolver.resolve_client(TENANT, "Acme Widgets")
    assert missing.status in {ResolutionStatus.NOT_FOUND, ResolutionStatus.AMBIGUOUS}
    assert missing.entity is None
    empty = await resolver.resolve_client(TENANT, "   ")
    assert empty.status is ResolutionStatus.NOT_FOUND


@pytest.mark.integration
async def test_ambiguous_names_list_candidates(entities: AsyncQdrantClient) -> None:
    found = await _resolver(entities).resolve_institution(TENANT, "University")
    assert found.status is ResolutionStatus.AMBIGUOUS
    assert {c.entity_id for c in found.candidates} >= {
        "university-of-moratuwa",
        "university-of-colombo",
    }


@pytest.mark.integration
async def test_embeddings_down_never_matches_on_bm25_alone(entities: AsyncQdrantClient) -> None:
    dense = HashDense(fail=True)
    found = await _resolver(entities, dense=dense).resolve_client(TENANT, "Telecom operator")
    assert found.status is not ResolutionStatus.MATCHED or found.method is not MatchMethod.SEARCH
    assert found.degraded or found.method is not MatchMethod.SEARCH


@pytest.mark.integration
async def test_another_tenants_entities_are_invisible(entities: AsyncQdrantClient) -> None:
    found = await _resolver(entities).resolve(
        "otheragency", EntityKind.CLIENT, "Northbank Financial"
    )
    assert found.status is ResolutionStatus.NOT_FOUND
